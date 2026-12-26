"""Persistence of raw IBKR futures-options captures in options.duckdb (docs/storage.md), futures identities also in ibkr.duckdb.

``OptionsStore`` no longer owns a connection. Every operation opens a short read or transaction through the storage
layer (``storage.for_root(root)``) and closes it at the end, so other processes (API, importer, analytics) can open
the database between operations:

    store = OptionsStore(root=root)                  # or OptionsStore(<root>/data/options/options.sqlite3)
    with store.read() as con:                        # options.duckdb, read-only (an options.duck.Connection)
        rows = con.execute('SELECT ... WHERE run_id = ?', [run_id]).fetchall()
    with store.write(priority='urgent') as con:      # ONE transaction on options.duckdb; rollback on exception
        con.execute('UPDATE ...')
    with store.read('ibkr') as con: ...              # ibkr.duckdb (futures bars, curves); see options.storage_map
    with store.analytics(['options', 'ibkr']) as con: ...   # cross-database, read-only (options.main.x, ibkr.main.y)
    store.storage                                    # the storage.Storage of the root (ingest.stream, checkpoints)

Constructor argument (a legacy SQLite path, kept so callers, ``--db`` options and OPTIONS_DB keep working; no SQLite
file is ever opened):
  * ``<root>/data/options/options.sqlite3`` (``default_path(root)``) or ``<root>/data/db/options.duckdb`` -> ``<root>``;
  * an existing directory or a path without suffix -> that directory is the application root;
  * ``':memory:'`` -> a private temporary root, deleted by ``close()`` or when the store is garbage-collected;
  * any other file path ``<dir>/<name>.<ext>`` -> the dedicated root ``<dir>/<name>/`` (e.g. the collector host's
    ``data/ibkr_sync/collector.sqlite3`` -> ``data/ibkr_sync/collector/data/db/options.duckdb``), so stores of two
    different paths never share data.
Only the production root (the checkout, or SR_STORAGE_ROOT) honours SR_STORAGE_DIR / SR_STORAGE_DB_* (docs/storage.md).

Schema: storage/schema/options/* and storage/schema/ibkr/futures, versioned and checksummed by storage.migrations.
That replaces the former SCHEMA_VERSION / MIGRATIONS registry of this module: an applied step unknown to the code (a
rollback below the database's schema) or a changed applied step is refused before any job touches the data.

Write priorities: live captures use ``urgent`` (non-recoverable), recoverable backfills ``bulk``, the rest ``normal``.
"""

import itertools
import json
import logging
import os
import shutil
import tempfile
import weakref
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa

import backend.storage as storage
from backend.markets.instruments import (
    futures_multiplier_conflict,
    futures_option_multiplier,
    multiplier_conflict,
)
from backend.storage import LockTimeout
from backend.storage.config import production_root

from .duck import Connection, quote
from .storage_map import IBKR, OPTIONS
from .values import oi_trading_date

log = logging.getLogger("options.store")
QUOTE_COLUMNS = (
    "bid",
    "ask",
    "last",
    "close",
    "mark_price",
    "bid_size",
    "ask_size",
    "volume",
    "open_interest",
)
LEGACY_RELATIVE = Path("data/options/options.sqlite3")
JSON_COLUMNS = (
    "raw",
    "missing",
    "error_codes",
    "details",
    "config",
    "context",
    "selected_futures",
    "summary",
)
FUTURE_COLUMNS = (
    "con_id",
    "symbol",
    "local_symbol",
    "exchange",
    "currency",
    "contract_month",
    "last_trade_date",
    "real_expiration_date",
    "last_trade_time",
    "time_zone",
    "multiplier",
    "trading_class",
    "details",
    "first_seen_at",
    "last_seen_at",
)
OPTION_COLUMNS = (
    "con_id",
    "underlying_con_id",
    "expiry_id",
    "symbol",
    "local_symbol",
    "trading_class",
    "exchange",
    "currency",
    "expiry",
    "strike",
    "right",
    "multiplier",
    "underlying_month",
    "last_trade_time",
    "time_zone",
    "details",
    "first_seen_at",
    "last_seen_at",
)
OPTION_UPDATED = (
    "local_symbol",
    "exchange",
    "multiplier",
    "last_trade_time",
    "time_zone",
    "details",
    "last_seen_at",
    "metadata_observed_at",
)


# A terminal collector status can arrive several batches before its rows.
PUBLISHED_RUN_SQL = """(
    NOT EXISTS (SELECT 1 FROM ibkr_run_sources src WHERE src.run_id = r.id)
    OR EXISTS (SELECT 1 FROM ibkr_ingest_runs done WHERE done.run_id = r.id
        AND json_extract_string(done.marker, '$.status') = r.status
        AND json_extract_string(done.marker, '$.finished_at') IS NOT DISTINCT FROM r.finished_at)
)"""

# Mutable CL terms may only be read from the matching capture, with a timely witness.
CAPTURE_TERMS_SQL = """CROSS JOIN LATERAL (
    SELECT CASE WHEN json_extract_string(o.contract_terms, '$.captured_at') = o.captured_at
        AND TRY_CAST(json_extract_string(o.contract_terms, '$.option_available_at') AS TIMESTAMPTZ)
            <= TRY_CAST(o.captured_at AS TIMESTAMPTZ)
        AND try_cast(coalesce(json_extract_string(o.contract_terms, '$.priceMagnifier'), '1') AS DOUBLE) = 1
        THEN o.contract_terms END AS details, c.symbol
) t """

# c is a stored option, e its expiry, and f the future behind that expiry.
_OPTION_UNDERLYING_ID = (
    "json_extract_string(try_cast(c.details AS JSON), '$.underConId')"
)
# Older captures omit underConId or use zero. An asserted ID must be an
# integer: casting first would also turn malformed values into missing evidence
# and round fractional IDs to a potentially valid contract.
OPTION_UNDERLYING_MATCH = f"""
    e.underlying_con_id = f.con_id AND c.underlying_con_id = e.underlying_con_id
    AND c.trading_class = e.trading_class
    AND c.expiry = e.expiry AND c.symbol = f.symbol AND c.currency = f.currency
    AND f.sec_type = 'FUT' AND try_cast(c.details AS JSON) IS NOT NULL
    AND CASE
        WHEN {_OPTION_UNDERLYING_ID} IS NULL OR {_OPTION_UNDERLYING_ID} = '0'
            THEN c.underlying_con_id
        WHEN regexp_full_match({_OPTION_UNDERLYING_ID}, '[0-9]+')
            THEN try_cast({_OPTION_UNDERLYING_ID} AS BIGINT)
    END = f.con_id
"""
EXPIRY_CONTRACT_TERMS_SQL = f"""
    SELECT CASE WHEN count(DISTINCT c.multiplier) = 1
                     AND bool_and(isfinite(c.multiplier) AND c.multiplier > 0)
                THEN min(c.multiplier) END AS multiplier,
           count(c.multiplier) > 0 AS has_multiplier,
           CASE WHEN count(DISTINCT nullif(c.exchange, '')) = 1
                THEN min(nullif(c.exchange, '')) END AS exchange
    FROM option_contracts c WHERE c.expiry_id = e.id AND ({OPTION_UNDERLYING_MATCH})
"""


def publish_expiry_terms(con, expiry_ids):
    """Derive shared terms from the current, qualified contract rows in the same transaction."""
    if not expiry_ids:
        return
    con.execute(
        f"""
        UPDATE option_expiries SET multiplier = terms.multiplier, exchange = coalesce(terms.exchange, '')
        FROM (
            SELECT e.id, t.multiplier, t.exchange
            FROM option_expiries e
            LEFT JOIN futures_contracts f ON f.con_id = e.underlying_con_id
            CROSS JOIN LATERAL ({EXPIRY_CONTRACT_TERMS_SQL}) t
            WHERE e.id IN (SELECT unnest(?::BIGINT[]))
        ) terms
        WHERE option_expiries.id = terms.id
          AND (option_expiries.multiplier IS DISTINCT FROM terms.multiplier
               OR option_expiries.exchange IS DISTINCT FROM coalesce(terms.exchange, ''))
        """,
        (list(expiry_ids),),
    )


def dump(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def now_iso():
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def default_path(root):
    """The legacy locator of a root's options database. Not a file any more: ``OptionsStore(default_path(root))``
    opens ``root``'s options.duckdb; kept because CLIs and other modules pass it around (``--db``, OPTIONS_DB)."""
    return Path(root) / LEGACY_RELATIVE


def storage_root(path):
    """Application root of a legacy options database path (see the module docstring); None for ':memory:'."""
    if str(path) == ":memory:":
        return None
    path = Path(os.path.abspath(Path(path).expanduser()))
    if path.parts[-3:] == LEGACY_RELATIVE.parts:
        return path.parents[2]
    if (
        path.suffix == ".duckdb"
        and path.parent.name == "db"
        and path.parent.parent.name == "data"
    ):
        return path.parents[2]
    if path.is_dir() or not path.suffix:
        return path
    return path.with_suffix("")


def database_path(path, database=OPTIONS):
    """The DuckDB file behind a legacy path (for messages and size reports); nothing is opened or created."""
    return storage.for_root(storage_root(path)).database(database).path


def exists(path, database=OPTIONS):
    """Whether the database behind a legacy path exists (nothing is created)."""
    return str(path) != ":memory:" and database_path(path, database).exists()


@contextmanager
def read_existing(path, database=OPTIONS):
    """A read-only Connection to the database behind a legacy path, or None when it does not exist yet (a reader
    never creates a database)."""
    if not exists(path, database):
        yield None
        return
    with storage.for_root(storage_root(path)).read(database) as raw:
        yield Connection(raw)


# Arrow batches typed by the target table, so NULL, NaN and 0 survive exactly and mixed int/float columns load.


def _raw(con):
    return con.raw if isinstance(con, Connection) else con


def table_types(con, table):
    """Resolve the target through DuckDB's active catalog and schema search path."""
    rows = _raw(con).execute(f"DESCRIBE SELECT * FROM {quote(table)}").fetchall()
    return {row[0]: row[1] for row in rows}


def _cell(kind, value, column):
    if value is None:
        return None
    if kind == "DOUBLE":
        return float(value)
    if kind in ("BIGINT", "INTEGER"):
        return int(value)
    if kind == "BOOLEAN":
        return bool(value)
    if isinstance(value, str):
        return value
    return (
        dump(value)
        if column in JSON_COLUMNS or isinstance(value, (dict, list, tuple))
        else str(value)
    )


_ARROW = {
    "DOUBLE": pa.float64(),
    "BIGINT": pa.int64(),
    "INTEGER": pa.int64(),
    "BOOLEAN": pa.bool_(),
}


def typed_table(con, table, rows, columns):
    """pyarrow Table of ``rows`` (dicts) restricted to ``columns``, each value converted to the column's type."""
    types = table_types(con, table)
    arrays = [
        pa.array(
            [_cell(types[c], r.get(c), c) for r in rows],
            _ARROW.get(types[c], pa.string()),
        )
        for c in columns
    ]
    return pa.Table.from_arrays(arrays, names=list(columns))


_views = itertools.count(1)


@contextmanager
def registered(con, data):
    """Register an Arrow table under a unique view name for the block."""
    raw = _raw(con)
    name = f"_batch_{next(_views)}"
    raw.register(name, data)
    try:
        yield name
    except BaseException:
        try:
            raw.unregister(name)
        except Exception:  # an aborted transaction: the connection is closed by the storage layer anyway
            pass
        raise
    raw.unregister(name)


def upsert_rows(con, table, rows, keys, columns, update=None):
    """Set-based ``INSERT ... ON CONFLICT (keys) DO UPDATE SET <update> = excluded.<update>`` of dict rows (the last
    row of a duplicated key wins). ``update`` defaults to every non-key column; ``()`` inserts new keys only."""
    if not rows:
        return
    columns = list(columns)
    update = [c for c in columns if c not in keys] if update is None else list(update)
    data = typed_table(con, table, rows, columns).append_column(
        "_ord", pa.array(range(len(rows)), type=pa.int64())
    )
    col_list = ", ".join(quote(c) for c in columns)
    key_list = ", ".join(quote(k) for k in keys)
    action = (
        (
            "DO UPDATE SET "
            + ", ".join(f"{quote(c)} = excluded.{quote(c)}" for c in update)
        )
        if update
        else "DO NOTHING"
    )
    with registered(con, data) as view:
        _raw(con).execute(
            f"INSERT INTO {table} ({col_list}) SELECT {col_list} FROM {view} QUALIFY row_number() OVER (PARTITION BY {key_list} ORDER BY _ord DESC) = 1 "
            f"ON CONFLICT ({key_list}) {action}"
        ).fetchall()


def _sighting(current, incoming, newest):
    """Keep sighting bounds without comparing ISO strings with different offsets."""
    from backend.markets.pricing.contract_editions import observation_instant

    old, new = observation_instant(current), observation_instant(incoming)
    if new is not None and (old is None or (new > old if newest else new < old)):
        return incoming
    return current or incoming


def metadata_is_stale(current, observed_at):
    from backend.markets.pricing.contract_editions import observation_instant

    previous = current["metadata_observed_at"]
    return previous is not None and (
        (at := observation_instant(observed_at)) is None or at < previous
    )


def _merge_future(current, incoming, observed_at):
    from backend.markets.pricing.contract_editions import FIELDS, qualified_terms

    if current is None:
        return {**incoming, "metadata_observed_at": observed_at}
    previous = current["metadata_observed_at"]
    if (
        observed_at is not None
        and observed_at == previous
        and any(current[key] != incoming[key] for key in (*FIELDS, "sec_type"))
    ):
        raise ValueError(
            f"conflicting futures metadata for conId {incoming['con_id']} at {observed_at.isoformat()}"
        )
    current_qualified = qualified_terms(current)
    incoming_qualified = qualified_terms(incoming)
    publish = observed_at is not None and (
        (incoming_qualified and not current_qualified)
        or (
            incoming_qualified == current_qualified
            and (previous is None or observed_at > previous)
        )
    )
    result = dict(incoming if publish else current)
    result["metadata_observed_at"] = observed_at if publish else previous
    result["first_seen_at"] = _sighting(
        current["first_seen_at"], incoming["first_seen_at"], False
    )
    result["last_seen_at"] = _sighting(
        current["last_seen_at"], incoming["last_seen_at"], True
    )
    return result


def upsert_futures_rows(con, rows, *, archive=False, received_at=None):
    """Publish dated futures metadata in one store, keeping IBKR editions when requested."""
    from backend.markets.pricing.contract_editions import FIELDS, observation_instant

    columns = (*FUTURE_COLUMNS, "sec_type", "metadata_observed_at")
    ids = list({row["con_id"] for row in rows})
    current = {
        row["con_id"]: row
        for row in con.rows(
            "SELECT * FROM futures_contracts WHERE con_id IN (SELECT unnest(?::BIGINT[]))",
            [ids],
        )
    }
    outcomes, changed = [], {}
    for row in rows:
        con_id = row["con_id"]
        old = current.get(con_id)
        incoming = {
            "details": "{}",
            "sec_type": "FUT",
            **(old or {}),
            **row,
            "first_seen_at": row.get("first_seen_at") or "",
            "last_seen_at": row.get("last_seen_at") or "",
        }
        observed = (
            observation_instant(row["metadata_observed_at"])
            if "metadata_observed_at" in row
            else observation_instant(row.get("last_seen_at"))
        )
        warning = (
            futures_multiplier_conflict(
                incoming.get("symbol"), incoming.get("multiplier")
            )
            if incoming["sec_type"] == "FUT"
            else None
        )
        if warning:
            log.warning(
                "Rejected %s future conId %s observed at %s: %s",
                incoming["symbol"],
                con_id,
                observed,
                warning,
            )
        if (
            archive
            and observed is not None
            and incoming["sec_type"] == "FUT"
            and all(field in row for field in FIELDS)
        ):
            _archive_future(con, incoming, FIELDS, observed, received_at)
        # Conflicting submissions are evidence only, even when the conId is new.
        merged = old if warning else _merge_future(old, incoming, observed)
        if merged == old:
            outcomes.append("unchanged")
        else:
            outcomes.append("inserted" if old is None else "updated")
            changed[con_id] = current[con_id] = merged
    upsert_rows(con, "futures_contracts", changed.values(), ["con_id"], columns)
    return outcomes


def _archive_future(con, row, fields, observed_at, received_at):
    con_id = row["con_id"]
    field_list = ", ".join(fields)
    editions = con.rows(
        f"""SELECT id, {field_list} FROM futures_contract_editions
            WHERE con_id = ? AND coalesce(observed_at, available_at) = ?
            UNION ALL
            SELECT 0, {field_list} FROM futures_contract_baseline b
            WHERE con_id = ? AND available_at = ?
                AND NOT EXISTS (SELECT 1 FROM futures_contract_editions e WHERE e.con_id = b.con_id)""",
        [con_id, observed_at, con_id, observed_at],
    )
    terms = tuple(row[field] for field in fields)
    # Rejected size evidence does not make an otherwise valid observation ambiguous.
    rejected = bool(futures_multiplier_conflict(row["symbol"], row["multiplier"]))
    peers = [
        edition
        for edition in editions
        if bool(futures_multiplier_conflict(edition["symbol"], edition["multiplier"]))
        == rejected
    ]
    if any(tuple(edition[field] for field in fields) != terms for edition in peers):
        raise ValueError(
            f"conflicting futures metadata for conId {con_id} at {observed_at.isoformat()}"
        )
    if any(edition["id"] for edition in peers):
        return
    con.execute(
        f"""INSERT INTO futures_contract_editions (con_id, available_at, {field_list})
            SELECT * FROM futures_contract_baseline b
            WHERE con_id = ? AND NOT EXISTS (
                SELECT 1 FROM futures_contract_editions e WHERE e.con_id = b.con_id)""",
        [con_id],
    )
    if not peers:
        con.execute(
            f"""INSERT INTO futures_contract_editions (con_id, available_at, observed_at, {field_list})
                VALUES ({", ".join("?" for _ in range(len(fields) + 3))})""",
            [con_id, max(received_at or observed_at, observed_at), observed_at, *terms],
        )


class OptionsStore:
    def __init__(self, path=None, *, root=None, storage_obj=None):
        self.path = Path(path) if path is not None and str(path) != ":memory:" else None
        self._tmp = None
        if storage_obj is not None:
            self.storage = storage_obj
        else:
            if root is None:
                root = storage_root(path) if path is not None else production_root()
            if root is None:  # ':memory:'
                self._tmp = tempfile.mkdtemp(prefix="options-store-")
                self._cleanup = weakref.finalize(self, shutil.rmtree, self._tmp, True)
                root = self._tmp
            self.storage = storage.for_root(root)
        self.root = Path(self.storage.root)
        # Create / migrate both databases now (as the SQLite store did when it was opened): readers see empty tables.
        # Production databases are only checked here: their migrations are the explicit `python -m backend.storage migrate`.
        for database in (OPTIONS, IBKR):
            self.storage.database(database).prepare()

    # Connections ------------------------------------------------------------------------------------------------
    @contextmanager
    def read(self, database=OPTIONS):
        with self.storage.read(database) as raw:
            yield Connection(raw)

    @contextmanager
    def write(self, database=OPTIONS, priority="normal", heavy=False, mark="data"):
        """``mark='derived'`` for writes of rebuildable caches (storage.engine.Database.write)."""
        with self.storage.write(
            database, priority=priority, heavy=heavy, mark=mark
        ) as raw:
            yield Connection(raw)

    @contextmanager
    def analytics(self, databases=(OPTIONS, IBKR), heavy=False):
        """Cross-database read-only DuckDB (tables as options.main.x / ibkr.main.y), see storage.Storage.analytics."""
        with self.storage.analytics(list(databases), heavy=heavy) as raw:
            yield Connection(raw)

    @contextmanager
    def combined(self, databases=(OPTIONS, IBKR)):
        """One read-only connection over several databases: unqualified table names resolve in ``databases`` order
        (``futures_contracts`` -> the options copy), so readers that used to join across the single SQLite file keep
        their SQL. Holds a shared lock on each database for the block: keep it short."""
        with self.storage.analytics(list(databases)) as raw:
            raw.execute(
                "SET search_path = '" + ",".join(f"{d}.main" for d in databases) + "'"
            )
            yield Connection(raw)

    def database_path(self, database=OPTIONS):
        return self.storage.database(database).path

    def exists(self):
        return self.database_path().exists()

    def close(self):
        """Release this process's connections to the store's databases (idle write leases and read snapshots are
        otherwise closed automatically when idle or at exit); a ':memory:' store deletes its temporary root."""
        self.storage.release()
        if self._tmp is not None:
            self._cleanup()

    @property
    def observation_columns(self):
        with self.read() as con:
            return [c for c in con.columns("option_observations") if c != "id"]

    # Static identities -------------------------------------------------------
    def upsert_futures(self, futures, seen_at, priority="urgent"):
        """Futures identities into options.duckdb (option underlyings) and ibkr.duckdb (instrument metadata). The
        ibkr copy is best effort: a busy ibkr database never fails a capture; the next upsert reconciles it."""
        rows = [
            dict(
                con_id=f.con_id,
                symbol=f.symbol,
                local_symbol=f.local_symbol,
                exchange=f.exchange,
                currency=f.currency,
                contract_month=f.contract_month,
                last_trade_date=f.last_trade_date,
                real_expiration_date=f.real_expiration_date,
                last_trade_time=f.last_trade_time,
                time_zone=f.time_zone,
                multiplier=f.multiplier,
                trading_class=f.trading_class,
                details=dump(f.details),
                first_seen_at=seen_at,
                last_seen_at=seen_at,
            )
            for f in futures
        ]
        if not rows:
            return
        with self.write(priority=priority) as con:
            upsert_futures_rows(con, rows)
        try:
            self.copy_futures_to_ibkr(rows, priority=priority)
        except (LockTimeout, OSError) as exc:
            log.warning(
                "futures identities not copied to ibkr.duckdb (reconciled by the next upsert): %s",
                exc,
            )

    def copy_futures_to_ibkr(self, rows, priority="urgent", received_at=None):
        """Copy the observed editions and reconcile any newer current rows after a missed copy."""
        from backend.markets.pricing.contract_editions import observation_instant

        latest = {}
        for row in rows:
            con_id = row["con_id"]
            at = observation_instant(row.get("last_seen_at"))
            if con_id not in latest or (
                at is not None and (latest[con_id] is None or at > latest[con_id])
            ):
                latest[con_id] = at
        with self.read() as con:
            current = con.rows(
                """SELECT * FROM futures_contracts WHERE metadata_observed_at IS NOT NULL
                   AND con_id IN (SELECT unnest(?::BIGINT[]))""",
                [list(latest)],
            )
        reconcile = [
            row
            for row in current
            if (at := latest[row["con_id"]]) is None or row["metadata_observed_at"] > at
        ]
        with self.write(IBKR, priority=priority) as con:
            upsert_futures_rows(con, rows, archive=True, received_at=received_at)
            if reconcile:
                upsert_futures_rows(
                    con,
                    reconcile,
                    archive=True,
                    received_at=received_at or datetime.now(timezone.utc),
                )

    def upsert_option_contracts(self, groups, declared_strikes, seen_at):
        """groups: {(underlying_con_id, trading_class, expiry): [OptionContract]}.

        Returns ({con_id: row id}, [(contract, reason)]) — a conflicting identity is skipped, not fatal. One
        transaction; the contracts of each group are written set-based."""
        from backend.markets.pricing.contract_editions import observation_instant

        observed = observation_instant(seen_at)
        ids, rejected = {}, []
        expiry_ids = []
        with self.write(priority="urgent") as con:
            for key, contracts in groups.items():
                underlying, trading_class, expiry = key
                rejected_before = len(rejected)
                candidates = []
                for contract in contracts:
                    if contract.expiry_key == key:
                        candidates.append(contract)
                    else:
                        rejected.append(
                            (contract, f"contract does not belong to expiry {key}")
                        )
                accepted = _accept_contracts(con, candidates, rejected)
                if not accepted:
                    continue
                marks = ", ".join("?" * len(accepted))
                existing = {
                    row["con_id"]: row
                    for row in con.rows(
                        f"SELECT con_id, id, metadata_observed_at FROM option_contracts WHERE con_id IN ({marks})",
                        [c.con_id for c in accepted],
                    )
                }
                writable = []
                for contract in accepted:
                    prior = existing.get(contract.con_id)
                    if prior is not None and metadata_is_stale(prior, observed):
                        ids[contract.con_id] = prior["id"]
                    else:
                        writable.append(contract)
                if not writable:
                    continue
                expiry_id = con.execute(
                    "INSERT INTO option_expiries(underlying_con_id,trading_class,expiry,exchange,"
                    "declared_strike_count,first_seen_at,last_seen_at) VALUES (?,?,?,'',?,?,?) "
                    "ON CONFLICT(underlying_con_id,trading_class,expiry) DO UPDATE SET "
                    "declared_strike_count=COALESCE(excluded.declared_strike_count,option_expiries.declared_strike_count),"
                    "last_seen_at=excluded.last_seen_at RETURNING id",
                    (
                        underlying,
                        trading_class,
                        expiry,
                        declared_strikes.get((trading_class, expiry))
                        if len(rejected) == rejected_before
                        else None,
                        seen_at,
                        seen_at,
                    ),
                ).fetchone()[0]
                expiry_ids.append(expiry_id)
                rows = [
                    dict(
                        con_id=c.con_id,
                        underlying_con_id=c.underlying_con_id,
                        expiry_id=expiry_id,
                        symbol=c.symbol,
                        local_symbol=c.local_symbol,
                        trading_class=c.trading_class,
                        exchange=c.exchange,
                        currency=c.currency,
                        expiry=c.expiry,
                        strike=c.strike,
                        right=c.right,
                        multiplier=c.multiplier,
                        underlying_month=c.underlying_month,
                        last_trade_time=c.last_trade_time,
                        time_zone=c.time_zone,
                        details=dump(c.details),
                        first_seen_at=seen_at,
                        last_seen_at=seen_at,
                        metadata_observed_at=observed,
                    )
                    for c in writable
                ]
                upsert_rows(
                    con,
                    "option_contracts",
                    rows,
                    ["con_id"],
                    (*OPTION_COLUMNS, "metadata_observed_at"),
                    update=OPTION_UPDATED,
                )
                ids.update(
                    con.execute(
                        f"SELECT con_id, id FROM option_contracts WHERE con_id IN ({marks})",
                        [c.con_id for c in accepted],
                    )
                )
            publish_expiry_terms(con, expiry_ids)
        return ids, rejected

    # Runs ------------------------------------------------------------------
    def abort_stale_runs(self, symbol, older_than_hours):
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=older_than_hours)
        ).isoformat()
        with self.write(priority="urgent") as con:
            return con.execute(
                "UPDATE option_snapshot_runs SET status='aborted', finished_at=?, error=COALESCE(error,'run did not finish') "
                "WHERE status='running' AND symbol=? AND started_at<?",
                (now_iso(), symbol, cutoff),
            ).rowcount

    def revalidate_runs(self, min_data_share, symbol=None):
        """Apply the minimum data-share rule to stored usable runs: an 'ok'/'partial' run where fewer than
        ``min_data_share`` of the requested contracts returned market data becomes 'failed' (runs stored
        before the rule existed, or under a looser policy). Returns the ids of the runs changed."""
        sql = (
            "SELECT id, contracts_requested, complete_count, partial_count FROM option_snapshot_runs "
            "WHERE status IN ('ok','partial') AND contracts_requested > 0"
        )
        params = []
        if symbol is not None:
            sql += " AND symbol = ?"
            params.append(symbol)
        changed = []
        with self.read() as con:
            rows = con.execute(sql + " ORDER BY id", params).fetchall()
        for row in rows:
            share = ((row["complete_count"] or 0) + (row["partial_count"] or 0)) / row[
                "contracts_requested"
            ]
            if share >= min_data_share:
                continue
            reason = (
                f"revalidated: only {share:.1%} of {row['contracts_requested']} requested contracts returned "
                f"market data (minimum {min_data_share:.0%})"
            )
            with self.write(priority="urgent") as con:
                con.execute(
                    "UPDATE option_snapshot_runs SET status='failed', error=? WHERE id=?",
                    (reason, row["id"]),
                )
                _event(
                    con,
                    row["id"],
                    "validate",
                    "error",
                    f"failed: {reason}",
                    context=dict(
                        data_share=round(share, 4), min_data_share=min_data_share
                    ),
                )
            changed.append(row["id"])
        return changed

    def start_run(
        self,
        symbol,
        exchange,
        started_at,
        trading_date,
        config,
        account_mode,
        market_data_type,
    ):
        with self.write(priority="urgent") as con:
            return con.execute(
                "INSERT INTO option_snapshot_runs(symbol,exchange,started_at,trading_date,oi_trading_date,status,config,"
                "account_mode,market_data_type) VALUES (?,?,?,?,?,?,?,?,?) RETURNING id",
                (
                    symbol,
                    exchange,
                    started_at,
                    trading_date,
                    oi_trading_date(trading_date),
                    "running",
                    dump(config),
                    account_mode,
                    market_data_type,
                ),
            ).fetchone()[0]

    def update_run(self, run_id, **fields):
        if not fields:
            return
        for key in ("selected_futures",):
            if key in fields and not isinstance(fields[key], str):
                fields[key] = dump(fields[key])
        assignments = ",".join(f"{quote(k)}=?" for k in fields)
        with self.write(priority="urgent") as con:
            con.execute(
                f"UPDATE option_snapshot_runs SET {assignments} WHERE id=?",
                (*fields.values(), run_id),
            )

    def event(
        self, run_id, stage, level, message, con_id=None, code=None, context=None
    ):
        with self.write(priority="urgent") as con:
            _event(con, run_id, stage, level, message, con_id, code, context)

    # Observations ----------------------------------------------------------
    def insert_underlying_quote(
        self, run_id, future_con_id, captured_at, quote_values, raw
    ):
        with self.write(priority="urgent") as con:
            return con.execute(
                f"INSERT INTO option_underlying_quotes(run_id,future_con_id,captured_at,market_data_type,"
                f"{','.join(quote(c) for c in QUOTE_COLUMNS)},raw) VALUES ({','.join('?' * (len(QUOTE_COLUMNS) + 5))}) "
                "RETURNING id",
                (
                    run_id,
                    future_con_id,
                    captured_at,
                    quote_values.get("market_data_type"),
                    *(quote_values.get(c) for c in QUOTE_COLUMNS),
                    dump(raw or {}),
                ),
            ).fetchone()[0]

    def save_observations(self, rows):
        """Upsert one batch atomically and set-based. A retry within the same run replaces the earlier attempt only
        when it is better (complete > partial with a bid/ask > partial without > failed; within each, a row with open
        interest beats one without) or the earlier one failed: a retry that again misses the quote never trades
        away greeks/OI already captured (only the attempt count changes)."""
        if not rows:
            return
        with self.write(priority="urgent") as con:
            merge_observations(con, rows)

    def near_money_quotes(self, run_id, band):
        """(rows with a bid and ask, rows) among the run's options with market data struck within ``band``
        (fraction) of their future's price at capture."""
        with self.read() as con:
            return near_money_quotes(con, run_id, band)

    def run_statistics(self, run_id):
        with self.read() as con:
            return run_statistics(con, run_id)


def _accept_contracts(con, contracts, rejected):
    """The contracts whose conId keeps its stored identity and whose identity no other conId holds (first wins)."""
    if not contracts:
        return []
    marks = ",".join("?" * len(contracts))
    by_con = {
        r[0]: tuple(r[1:])
        for r in con.execute(
            f"SELECT con_id, underlying_con_id, trading_class, expiry, strike, c.right FROM option_contracts c "
            f"WHERE con_id IN ({marks})",
            [c.con_id for c in contracts],
        )
    }
    owners = {}
    for key in {(c.underlying_con_id, c.trading_class, c.expiry) for c in contracts}:
        owners.update(
            {
                (*key, r[1], r[2]): r[0]
                for r in con.execute(
                    "SELECT con_id, strike, c.right FROM option_contracts c WHERE underlying_con_id = ? AND trading_class = ? "
                    "AND expiry = ?",
                    key,
                )
            }
        )
    accepted = {}
    for c in contracts:
        identity = (c.underlying_con_id, c.trading_class, c.expiry, c.strike, c.right)
        existing = by_con.get(c.con_id)
        if existing and existing != identity:
            rejected.append((c, f"conId identity changed from {existing}"))
            continue
        owner = owners.get(identity)
        if owner is not None and owner != c.con_id:
            rejected.append(
                (c, f"identity conflict: {identity} belongs to conId {owner}")
            )
            continue
        warning = multiplier_conflict(
            c.multiplier, futures_option_multiplier(c.symbol, c.trading_class)
        )
        if warning:
            rejected.append((c, warning))
            continue
        by_con[c.con_id] = identity
        owners[identity] = c.con_id
        accepted[c.con_id] = c
    return list(accepted.values())


def _event(con, run_id, stage, level, message, con_id=None, code=None, context=None):
    con.execute(
        "INSERT INTO option_run_events(run_id,recorded_at,stage,level,con_id,code,message,context) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (
            run_id,
            now_iso(),
            stage,
            level,
            con_id,
            code,
            str(message)[:2000],
            dump(context or {}),
        ),
    )


def _count_if(condition):
    return f"SUM(CASE WHEN {condition} THEN 1 ELSE 0 END)"


def near_money_quotes(con, run_id, band):
    row = con.execute(
        f"SELECT COUNT(*) n, {_count_if('o.bid IS NOT NULL AND o.ask IS NOT NULL')} quoted FROM option_observations o "
        "JOIN option_contracts c ON c.id = o.option_contract_id WHERE o.run_id = ? AND o.status != 'failed' "
        "AND o.underlying_price > 0 AND ABS(c.strike / o.underlying_price - 1.0) <= ?",
        (run_id, band),
    ).fetchone()
    return (int(row["quoted"] or 0), int(row["n"] or 0))


def run_statistics(con, run_id):
    greeks = " OR ".join(
        f"({p}_delta IS NOT NULL AND {p}_gamma IS NOT NULL AND {p}_theta IS NOT NULL AND "
        f"{p}_vega IS NOT NULL)"
        for p in ("model", "bid", "ask", "last")
    )

    def status(value):
        return f"status = '{value}'"

    row = con.execute(
        f"SELECT COUNT(*) n, {_count_if(status('complete'))} complete, {_count_if(status('partial'))} partial, "
        f"{_count_if(status('failed'))} failed, "
        f"{_count_if('bid IS NOT NULL AND ask IS NOT NULL')} bid_ask, "
        f"{_count_if('COALESCE(model_iv,bid_iv,ask_iv,last_iv,implied_volatility) IS NOT NULL')} iv, "
        f"{_count_if(greeks)} greeks, {_count_if('open_interest IS NOT NULL')} oi, "
        f"{_count_if('COALESCE(volume, option_volume) IS NOT NULL')} volume "
        "FROM option_observations WHERE run_id=?",
        (run_id,),
    ).fetchone()
    total = int(row["n"] or 0)

    def pct(value):
        return round(100.0 * int(value or 0) / total, 2) if total else None

    return dict(
        complete_count=int(row["complete"] or 0),
        partial_count=int(row["partial"] or 0),
        failed_count=int(row["failed"] or 0),
        bid_ask_coverage=pct(row["bid_ask"]),
        iv_coverage=pct(row["iv"]),
        greeks_coverage=pct(row["greeks"]),
        oi_coverage=pct(row["oi"]),
        volume_coverage=pct(row["volume"]),
    )


def _rank(t):
    return (
        f"(2 * (CASE {t}.status WHEN 'complete' THEN 3 WHEN 'partial' THEN "
        f"(CASE WHEN {t}.bid IS NOT NULL AND {t}.ask IS NOT NULL THEN 2 ELSE 1 END) ELSE 0 END)"
        f" + (CASE WHEN {t}.open_interest IS NOT NULL THEN 1 ELSE 0 END))"
    )


def freeze_observation_terms(con, batch):
    """Attach witnessed catalog terms to incoming captures within the write transaction."""
    con.execute(
        f"""UPDATE option_observations o
            SET contract_terms = witnessed_option_terms(t, o.captured_at)
            FROM {batch} s JOIN option_capture_terms t USING (option_contract_id)
            WHERE o.run_id=s.run_id AND o.option_contract_id=s.option_contract_id
              AND o.captured_at=s.captured_at
              AND json_extract_string(o.contract_terms, '$.captured_at') IS DISTINCT FROM o.captured_at
              AND (o.contract_terms IS NOT NULL OR t.option_at <= try_cast(o.captured_at AS TIMESTAMPTZ))"""
    )


def merge_observations(con, rows):
    """Merge observation dicts into option_observations, set-based (see save_observations). Rows are keyed by
    (run_id, option_contract_id); within the batch the last row of a key wins. An existing row always takes the new
    ``attempts``; its values are replaced only by a better capture (or when it failed), so a failed retry never
    overwrites captured data. Two statements: a per-column CASE inside ON CONFLICT is slow to plan in DuckDB."""
    columns = [c for c in table_types(con, "option_observations") if c != "id"]
    data = typed_table(con, "option_observations", rows, columns).append_column(
        "_ord", pa.array(range(len(rows)), type=pa.int64())
    )
    col_list = ", ".join(quote(c) for c in columns)
    update = ", ".join(
        f"{quote(c)} = excluded.{quote(c)}"
        for c in columns
        if c not in ("run_id", "option_contract_id", "contract_terms")
    )
    raw = _raw(con)
    with registered(con, data) as view:
        batch = (
            f"(SELECT {col_list} FROM {view} "
            "QUALIFY row_number() OVER (PARTITION BY run_id, option_contract_id ORDER BY _ord DESC) = 1)"
        )
        raw.execute(
            f"UPDATE option_observations o SET attempts = s.attempts FROM {batch} s "
            "WHERE o.run_id = s.run_id AND o.option_contract_id = s.option_contract_id"
        ).fetchall()
        raw.execute(
            f"INSERT INTO option_observations ({col_list}) SELECT {', '.join('s.' + quote(c) for c in columns)} "
            f"FROM {batch} s LEFT JOIN option_observations o "
            "ON o.run_id = s.run_id AND o.option_contract_id = s.option_contract_id "
            f"WHERE o.id IS NULL OR o.status = 'failed' OR {_rank('s')} > {_rank('o')} "
            f"ON CONFLICT (run_id, option_contract_id) DO UPDATE SET {update}"
        ).fetchall()
        freeze_observation_terms(con, batch)
