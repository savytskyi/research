"""Server side of IBKR ingestion: batches POSTed by the collector host to /api/ibkr/import.

    python -m backend.markets.options.ingest import  < batch.json    # one batch from stdin -> JSON envelope on stdout
    python -m backend.markets.options.ingest status                  # ingest health (GET /api/ibkr/status)
    python -m backend.markets.options.ingest analyze                 # imported futures curves -> /pricing, then gamma / volatility
                                                     # for runs that arrived complete
    python -m backend.markets.options.ingest publish-curves          # imported futures curves -> pricing store + republish only

The dashboard server (frontend/server/operations/ibkrIngest.ts) authenticates the request and pipes the body here. A batch
is validated and written in one transaction per database. Rows
are matched by natural keys (ibkr_wire.event_key) and upserted, so a resent or overlapping batch changes nothing
(``unchanged``). A row that cannot be applied (unknown kind/column, missing reference, conflicting identity)
rejects the whole batch with HTTP 422 and the list of offending rows; a locked/busy database answers 503 so the
client retries later.

Analytics are not run inside the request: a run whose ``run_complete`` marker arrives is queued in
``ibkr_ingest_runs`` and ``analyze`` (spawned by the server after the response, or run by hand) catalogues it,
builds its gamma caches and volatility points, exactly as options.pipeline does after a local collection.

Wire schema 2 adds listed futures curves (``futures_run``, ``futures_curve``; pricing/curve_sync.py). They are
stored in ibkr.duckdb; ``analyze`` first publishes them into the pricing store and republishes /pricing.
Schema-1 batches (older collectors) are accepted unchanged.
"""

import argparse
import fcntl
import json
import logging
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb

from backend.common.common import utc_now
from backend.common.data_providers import enabled
from backend.common.paths import ROOT
from backend.markets.instruments import futures_option_multiplier, multiplier_conflict
from backend.markets.pricing.contract_editions import observation_instant
from backend.storage import LockTimeout, ingest

from .analytics.snapshots import invalidate_catalog
from .duck import quote
from .ibkr_wire import (
    CURVE_KINDS,
    SCHEMA_FIELDS,
    SCHEMA_REQUIRED,
    SUPPORTED_SCHEMAS,
    canonical,
    event_key,
    run_key,
)
from .storage_map import IBKR, OPTIONS
from .store import (
    PUBLISHED_RUN_SQL,
    OptionsStore,
    _cell,
    _sighting,
    default_path,
    freeze_observation_terms,
    metadata_is_stale,
    now_iso,
    publish_expiry_terms,
    registered,
    table_types,
    typed_table,
    upsert_futures_rows,
)
from .store import exists as store_exists
from .values import oi_trading_date

MAX_ROWS = 5000
MAX_VALUE_LENGTH = 1_000_000
USABLE = ("ok", "partial")
log = logging.getLogger("options.ingest")


class IngestError(Exception):
    def __init__(self, status, message, rejected=None, **extra):
        super().__init__(message)
        self.status, self.rejected, self.extra = status, rejected or [], extra


class RowError(Exception):
    pass


def db_path(root=ROOT):
    return Path(os.environ.get("OPTIONS_DB") or default_path(root))


def _scalar(value):
    if value is None or isinstance(value, str):
        return value is None or len(value) <= MAX_VALUE_LENGTH
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return (
            -(2**63) <= value < 2**63
        )  # BIGINT; a larger int would raise OverflowError on write
    return isinstance(value, float) and math.isfinite(value)


def validate_row(row, schema=1):
    if not isinstance(row, dict) or set(row) - {"kind", "key", "data"}:
        raise RowError('a row is {"kind", "key", "data"}')
    kind, key, data = row.get("kind"), row.get("key"), row.get("data")
    fields, required = SCHEMA_FIELDS[schema], SCHEMA_REQUIRED[schema]
    if kind not in fields:
        later = [str(n) for n in SUPPORTED_SCHEMAS if kind in SCHEMA_FIELDS[n]]
        raise RowError(
            f"unknown kind: {kind!r}"
            + (f" (needs wire schema {later[0]}, batch is {schema})" if later else "")
        )
    if not isinstance(data, dict):
        raise RowError("data must be an object")
    unknown = sorted(set(data) - set(fields[kind]))
    if unknown:  # not part of the batch's wire schema: a client bug, never a newer collector (it projects)
        raise RowError(
            f"unknown {kind} field(s) for wire schema {schema}: {', '.join(unknown[:10])}"
        )
    missing = [name for name in required[kind] if data.get(name) is None]
    if missing:
        raise RowError(f"missing {kind} field(s): {', '.join(missing)}")
    bad = [name for name, value in data.items() if not _scalar(value)]
    if bad:
        raise RowError(f"non-scalar or non-finite value(s): {', '.join(bad[:10])}")
    if key != event_key(kind, data):
        raise RowError(
            f"key {key!r} does not match its data ({event_key(kind, data)!r})"
        )
    return kind, data


# Upserts ---------------------------------------------------------------------------------------
def _seen(current, new):
    """Identity rows keep the earliest first sighting and the latest last sighting across hosts."""
    merged = dict(new)
    for name, newest in (("first_seen_at", False), ("last_seen_at", True)):
        if name in new:
            merged[name] = _sighting(current.get(name), new[name], newest)
    return merged


def _cols(names):
    return ",".join(quote(n) for n in names)


def _upsert(db, table, where, values, merge=None, pk="id"):
    """Insert, update or leave a row matched by ``where``. Returns (outcome, primary key)."""
    condition = " AND ".join(f"{quote(k)} = ?" for k in where)
    existing = db.execute(
        f"SELECT * FROM {table} WHERE {condition}", tuple(where.values())
    ).fetchone()
    if existing is None:
        return _insert(db, table, {**where, **values}, pk=pk)
    current = dict(existing)
    new = merge(current, values) if merge else values
    changed = {k: v for k, v in new.items() if current.get(k) != v}
    if changed:
        db.execute(
            f"UPDATE {table} SET {','.join(f'{quote(k)} = ?' for k in changed)} WHERE {condition}",
            (*changed.values(), *where.values()),
        )
    return ("updated" if changed else "unchanged"), current[pk]


def _insert(db, table, row, pk="id"):
    key = db.execute(
        f"INSERT INTO {table}({_cols(row)}) VALUES ({','.join('?' * len(row))}) RETURNING {quote(pk)}",
        tuple(row.values()),
    ).fetchone()[0]
    return "inserted", key


def _typed(db, table, data):
    """``data`` with every value converted to its column's type; a value that cannot be is this row's error."""
    types = table_types(db, table)
    out = {}
    for name, value in data.items():
        if name not in types:
            raise RowError(f"{table} has no column {name}")
        try:
            out[name] = _cell(types[name], value, name)
        except (TypeError, ValueError, OverflowError) as exc:
            raise RowError(
                f"{name}: {value!r} is not a valid {types[name]} ({exc})"
            ) from exc
    return out


class Importer:
    """Applies validated rows in one database. Observations are buffered and merged set-based
    before any other kind and at the end of the batch."""

    def __init__(self, db, origin=None):
        self.db, self.origin = db, origin
        self.runs = {}
        self.ready = set()
        self.futures = []  # future rows, copied into ibkr.duckdb after the batch commits
        self.pending = []  # buffered observations: (index, key, run_id, option_con_id, quote_id, data)
        self.option_ids = {}
        self.expiry_declarations = {}
        self.accepted_expiries = set()
        self.last_run_key = None
        self.counts = {}  # kind -> {inserted, updated, unchanged}
        self.broken = None  # a DuckDB error aborted the transaction

    def run_id(self, key, required=True):
        if key not in self.runs:
            row = self.db.execute(
                "SELECT run_id FROM ibkr_run_sources WHERE source_key = ?", (key,)
            ).fetchone()
            self.runs[key] = row[0] if row else None
        if self.runs[key] is None and required:
            raise RowError(f"unknown run {key!r} (its run row has not been imported)")
        return self.runs[key]

    def option_id(self, con_id):
        if con_id not in self.option_ids:
            row = self.db.execute(
                "SELECT id FROM option_contracts WHERE con_id = ?", (con_id,)
            ).fetchone()
            if row is None:
                raise RowError(f"unknown option contract conId {con_id}")
            self.option_ids[con_id] = row[0]
        return self.option_ids[con_id]

    def apply(self, kind, data, index=None, key=None):
        """The outcome ('inserted' | 'updated' | 'unchanged'), or None for a buffered observation."""
        if kind == "observation":
            return self._observation(dict(data), index, key)
        return getattr(self, f"_{kind}")(dict(data))

    def _count(self, kind, outcome, n=1):
        entry = self.counts.setdefault(kind, dict(inserted=0, updated=0, unchanged=0))
        entry[outcome] += n

    def _future(self, d):
        row = _typed(self.db, "futures_contracts", d)
        outcome = upsert_futures_rows(self.db, [row])[0]
        self.futures.append(row)
        return outcome

    def _option_expiry(self, d):
        where = {k: d[k] for k in ("underlying_con_id", "trading_class", "expiry")}
        existing = self.db.execute(
            "SELECT id FROM option_expiries WHERE underlying_con_id = ? AND trading_class = ? AND expiry = ?",
            tuple(where.values()),
        ).fetchone()
        # The wire catalog may span batches. Only the identity is needed to attach a later option.
        if existing is None:
            outcome, expiry_id = _insert(
                self.db,
                "option_expiries",
                dict(
                    where,
                    exchange="",
                    first_seen_at="",
                    last_seen_at="",
                ),
            )
        else:
            outcome, expiry_id = "unchanged", existing[0]
        if d.get("declared_strike_count") is not None:
            self.expiry_declarations[expiry_id] = d["declared_strike_count"]
        return outcome

    def _publish_expiries(self):
        if not self.accepted_expiries:
            return
        publish_expiry_terms(self.db, self.accepted_expiries)
        self.db.execute(
            """
            UPDATE option_expiries
            SET first_seen_at = least(nullif(option_expiries.first_seen_at, ''), terms.first_seen_at),
                last_seen_at = greatest(nullif(option_expiries.last_seen_at, ''), terms.last_seen_at)
            FROM (
                SELECT expiry_id, min(first_seen_at) AS first_seen_at, max(last_seen_at) AS last_seen_at
                FROM option_contracts WHERE expiry_id IN (SELECT unnest(?::BIGINT[]))
                GROUP BY expiry_id
            ) terms
            WHERE option_expiries.id = terms.expiry_id
            """,
            (list(self.accepted_expiries),),
        )
        for expiry_id in self.accepted_expiries & self.expiry_declarations.keys():
            self.db.execute(
                "UPDATE option_expiries SET declared_strike_count = ? WHERE id = ?",
                (self.expiry_declarations.pop(expiry_id), expiry_id),
            )
        self.accepted_expiries.clear()

    def _option_contract(self, d):
        identity = tuple(
            d[k]
            for k in ("underlying_con_id", "trading_class", "expiry", "strike", "right")
        )
        existing = self.db.execute(
            "SELECT underlying_con_id, trading_class, expiry, strike, c.right, metadata_observed_at, symbol FROM option_contracts c "
            "WHERE con_id = ?",
            (d["con_id"],),
        ).fetchone()
        if existing and tuple(existing)[:5] != identity:
            raise RowError(
                f"conId {d['con_id']} identity changed from {tuple(existing)[:5]} to {identity}"
            )
        if existing is None:
            other = self.db.execute(
                "SELECT con_id FROM option_contracts c WHERE underlying_con_id = ? AND "
                "trading_class = ? AND expiry = ? AND strike = ? AND c.right = ?",
                identity,
            ).fetchone()
            if other is not None:
                raise RowError(
                    f"identity conflict: {identity} belongs to conId {other[0]}"
                )
        expiry = self.db.execute(
            "SELECT id FROM option_expiries WHERE underlying_con_id = ? AND trading_class = ? "
            "AND expiry = ?",
            identity[:3],
        ).fetchone()
        if expiry is None:
            raise RowError(f"unknown option expiry {identity[:3]}")
        d["expiry_id"] = expiry[0]
        observed = observation_instant(d.get("last_seen_at"))

        stale = existing is not None and metadata_is_stale(existing, observed)
        if not stale and (
            warning := multiplier_conflict(
                _cell("DOUBLE", d.get("multiplier"), "multiplier"),
                futures_option_multiplier(
                    d.get("symbol", existing["symbol"] if existing else None),
                    d["trading_class"],
                ),
            )
        ):
            raise RowError(f"option conId {d['con_id']}: {warning}")

        def merge(current, new):
            if stale:
                new = {
                    key: new[key]
                    for key in ("first_seen_at", "last_seen_at")
                    if key in new
                }
            return _seen(current, new)

        d["metadata_observed_at"] = observed
        outcome, _ = _upsert(
            self.db, "option_contracts", {"con_id": d.pop("con_id")}, d, merge
        )
        if not stale:
            self.accepted_expiries.add(expiry[0])
        return outcome

    def _withdraw(self, run_id):
        """An added quote or observation invalidates the previously validated count."""
        self.db.execute("DELETE FROM ibkr_ingest_runs WHERE run_id = ?", (run_id,))
        self.ready.discard(run_id)
        invalidate_catalog(self.db, (run_id,))

    def _run(self, d):
        key = run_key(d["symbol"], d["started_at"])
        run_id = self.run_id(key, required=False)
        if run_id is None:
            # A run stored without a source entry (collected on this host) is adopted by its natural key, never
            # duplicated.
            row = self.db.execute(
                "SELECT id FROM option_snapshot_runs r WHERE symbol = ? AND started_at = ? AND NOT "
                "EXISTS (SELECT 1 FROM ibkr_run_sources s WHERE s.run_id = r.id) ORDER BY id LIMIT 1",
                (d["symbol"], d["started_at"]),
            ).fetchone()
            run_id = row and row[0]
        if d.get("trading_date") and "oi_trading_date" not in d:
            d["oi_trading_date"] = oi_trading_date(
                d["trading_date"]
            )  # derived, never observed (migration 015)
        if run_id is None:
            outcome, run_id = _insert(self.db, "option_snapshot_runs", d)
        else:
            outcome = _upsert(self.db, "option_snapshot_runs", {"id": run_id}, d)[0]
        self.db.execute(
            "INSERT OR IGNORE INTO ibkr_run_sources(source_key, run_id) VALUES (?, ?)",
            (key, run_id),
        )
        if outcome != "unchanged":
            invalidate_catalog(self.db, (run_id,))
        self.runs[key] = run_id
        self.last_run_key = key
        return outcome

    def _sourced(self, table, run_id, source_id, values):
        """Upsert a quote / event by (run, collector row id). A row of the same run stored without a source entry
        and with that id (both hosts once held one copied database file) is adopted instead of duplicated."""
        row = self.db.execute(
            "SELECT row_id FROM ibkr_row_sources WHERE table_name = ? AND run_id = ? AND source_id = ?",
            (table, run_id, source_id),
        ).fetchone()
        if row is None:
            row = self.db.execute(
                f"SELECT id FROM {table} t WHERE id = ? AND run_id = ? AND NOT EXISTS (SELECT 1 FROM "
                "ibkr_row_sources s WHERE s.table_name = ? AND s.row_id = t.id)",
                (source_id, run_id, table),
            ).fetchone()
        if row is None:
            outcome, row_id = _insert(self.db, table, {"run_id": run_id, **values})
        else:
            row_id = row[0]
            outcome = _upsert(self.db, table, {"id": row_id}, values)[0]
        self.db.execute(
            "INSERT OR IGNORE INTO ibkr_row_sources(table_name, run_id, source_id, row_id) VALUES (?, ?, ?, ?)",
            (table, run_id, source_id, row_id),
        )
        return outcome

    def _underlying_quote(self, d):
        run_id, source_id = self.run_id(d.pop("run_key")), d.pop("source_id")
        at = d.get("captured_at")
        if at:
            self.db.execute(
                "UPDATE futures_contracts SET last_seen_at = ? WHERE con_id = ? AND last_seen_at < ?",
                (at, d["future_con_id"], at),
            )
        outcome = self._sourced("option_underlying_quotes", run_id, source_id, d)
        if outcome == "inserted":
            self._withdraw(run_id)
        return outcome

    def _observation(self, d, index, key):
        """Resolve the run and the underlying quote now (errors belong to this row); merge later, set-based."""
        run_id = self.run_id(d.pop("run_key"))
        con_id = d.pop("option_con_id")
        quote_source = d.pop("underlying_quote_source_id", None)
        d["underlying_quote_id"] = None
        if quote_source is not None:
            row = self.db.execute(
                "SELECT row_id FROM ibkr_row_sources WHERE table_name = 'option_underlying_quotes' "
                "AND run_id = ? AND source_id = ?",
                (run_id, quote_source),
            ).fetchone()
            if row is None:
                raise RowError(f"unknown underlying quote {quote_source} of the run")
            d["underlying_quote_id"] = row[0]
        d = _typed(self.db, "option_observations", d)
        d["run_id"] = run_id
        self.pending.append((index, key, con_id, d))
        return None

    def flush(self, rejected):
        """Merge the buffered observations: unknown option conIds are rejected per row, the rest is upserted by
        (run_id, option_contract_id) in one statement per field set (absent wire fields stay unchanged)."""
        self._publish_expiries()
        pending, self.pending = self.pending, []
        if not pending:
            return
        unknown = sorted(
            {con_id for _, _, con_id, _ in pending if con_id not in self.option_ids}
        )
        if unknown:
            for start in range(0, len(unknown), 1000):
                part = unknown[start : start + 1000]
                self.option_ids.update(
                    {
                        r[0]: r[1]
                        for r in self.db.execute(
                            f"SELECT con_id, id FROM option_contracts WHERE con_id IN ({','.join('?' * len(part))})",
                            part,
                        )
                    }
                )
        groups = {}
        for index, key, con_id, d in pending:
            option_id = self.option_ids.get(con_id)
            if option_id is None:
                rejected.append(
                    dict(
                        index=index,
                        key=key,
                        error=f"unknown option contract conId {con_id}",
                    )
                )
                continue
            d["option_contract_id"] = option_id
            groups.setdefault((d["run_id"], tuple(sorted(d))), []).append(
                dict(d, _index=index, _key=key)
            )
        if rejected:
            return  # the batch is rolled back: nothing to merge
        for (_, columns), rows in groups.items():
            try:
                self._merge(columns, rows)
            except DATA_ERRORS as exc:  # aborts the transaction: reject the group's rows, apply nothing more
                self.broken = exc
                rejected.extend(
                    dict(
                        index=r.pop("_index", None),
                        key=r.pop("_key", None),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    for r in rows
                )
                return

    def _merge(self, columns, rows):
        result = ingest.upsert(
            self.db.raw,
            "option_observations",
            typed_table(self.db, "option_observations", rows, columns),
            keys=["run_id", "option_contract_id"],
        )
        if result.inserted:
            self._withdraw(rows[0]["run_id"])
        elif result.updated:
            invalidate_catalog(self.db, (rows[0]["run_id"],))
        if "captured_at" in columns:
            with registered(
                self.db,
                typed_table(
                    self.db,
                    "option_observations",
                    rows,
                    ["run_id", "option_contract_id", "captured_at"],
                ),
            ) as batch:
                freeze_observation_terms(self.db, batch)
        self._count("observation", "inserted", result.inserted)
        self._count("observation", "updated", result.updated)
        self._count(
            "observation", "unchanged", result.unchanged + result.duplicates_dropped
        )
        # Identities are not re-sent per run (ibkr_wire.UNHASHED): this run's sightings move their last_seen_at.
        data = typed_table(
            self.db, "option_observations", rows, ["option_contract_id", "captured_at"]
        )
        with registered(self.db, data) as view:
            self.db.execute(
                f"UPDATE option_contracts c SET last_seen_at = s.at FROM (SELECT option_contract_id, "
                f"MAX(captured_at) AS at FROM {view} WHERE captured_at IS NOT NULL GROUP BY option_contract_id) s "
                "WHERE c.id = s.option_contract_id AND c.last_seen_at < s.at"
            )
            self.db.execute(
                f"UPDATE option_expiries e SET last_seen_at = s.at FROM (SELECT c.expiry_id, MAX(v.captured_at) AS at "
                f"FROM {view} v JOIN option_contracts c ON c.id = v.option_contract_id WHERE v.captured_at IS NOT "
                "NULL GROUP BY c.expiry_id) s WHERE e.id = s.expiry_id AND e.last_seen_at < s.at"
            )

    def _run_event(self, d):
        return self._sourced(
            "option_run_events", self.run_id(d.pop("run_key")), d.pop("source_id"), d
        )

    def _futures_curve(self, d):
        from backend.markets.pricing.curve_sync import CurveError, apply_curve

        try:
            return apply_curve(self.db, d, self.origin)
        except CurveError as exc:
            raise RowError(str(exc)) from exc

    def _futures_run(self, d):
        from backend.markets.pricing.curve_sync import CurveError, apply_run

        try:
            return apply_run(self.db, d, self.origin)
        except CurveError as exc:
            raise RowError(str(exc)) from exc

    def _run_complete(self, d):
        """Every row of the run precedes this marker: verify the counts, then queue the run for analytics."""
        run_id = self.run_id(d["run_key"])
        run = self.db.execute(
            "SELECT status, finished_at FROM option_snapshot_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if (run["status"], run["finished_at"]) != (d["status"], d.get("finished_at")):
            raise RowError(
                f"run status {tuple(run)} differs from the marker ({d['status']}, {d.get('finished_at')})"
            )
        for table, field, exact in (
            ("option_observations", "observations", True),
            ("option_underlying_quotes", "underlying_quotes", True),
            ("option_run_events", "run_events", False),
        ):
            have = self.db.execute(
                f"SELECT COUNT(*) FROM {table} WHERE run_id = ?", (run_id,)
            ).fetchone()[0]
            if have < d[field] or (exact and have != d[field]):
                raise RowError(
                    f"run incomplete: {have} {field} stored, {d[field]} sent"
                )
        marker = canonical(d)
        previous = self.db.execute(
            "SELECT marker FROM ibkr_ingest_runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if previous and previous[0] == marker:
            return (
                "unchanged"  # a resent marker never queues the run for analytics again
            )
        self.db.execute(
            "INSERT INTO ibkr_ingest_runs(run_id, source_key, marker, completed_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(run_id) DO UPDATE SET marker = excluded.marker, completed_at = excluded.completed_at, "
            "analyzed_at = NULL, analysis_status = NULL, analysis_error = NULL",
            (run_id, d["run_key"], marker, now_iso()),
        )
        invalidate_catalog(self.db, (run_id,))
        if d["status"] in USABLE:
            self.ready.add(run_id)
        self.last_run_key = d["run_key"]
        return "updated" if previous else "inserted"


class _Rejected(Exception):
    """Roll back the current transaction after validation or rejection."""


# Deterministic row failures: retrying the row can never succeed.
ROW_ERRORS = (RowError, KeyError, TypeError, ValueError, OverflowError)
# Errors DuckDB raises for a bad row; they abort the transaction, so later rows are only validated, not applied.
DATA_ERRORS = (
    duckdb.ConstraintException,
    duckdb.ConversionException,
    duckdb.InvalidInputException,
    duckdb.OutOfRangeException,
    duckdb.TypeMismatchException,
)
CHECKPOINT = "options.ibkr_ingest"
CURVE_CHECKPOINT = "ibkr.futures_ingest"


def _rejection(index, key, exc):
    return dict(
        index=index,
        key=key,
        error=str(exc) if isinstance(exc, RowError) else f"{type(exc).__name__}: {exc}",
    )


def _write_rows(store, database, rows, origin, rejected, *, validate_only=False):
    """Apply one database's rows, keeping curve rows as options observation flush boundaries."""
    row_errors = []
    received = 0
    try:
        with store.write(
            database, priority="urgent", mark=None if validate_only else "data"
        ) as db:
            importer = Importer(db, origin)
            for index, key, kind, data in rows:
                applies = (kind in CURVE_KINDS) == (database == IBKR)
                if kind != "observation" and importer.pending:
                    importer.flush(row_errors)
                    if importer.broken is not None:
                        break
                if not applies:
                    continue
                received += 1
                try:
                    outcome = importer.apply(kind, data, index, key)
                except ROW_ERRORS as exc:
                    row_errors.append(_rejection(index, key, exc))
                    continue
                except DATA_ERRORS as exc:
                    importer.broken = exc
                    row_errors.append(_rejection(index, key, exc))
                    break
                if outcome is not None:
                    importer._count(kind, outcome)
            if importer.broken is None:
                importer.flush(row_errors)
            if validate_only or rejected or row_errors:
                raise _Rejected()
            written = sum(
                v["inserted"] + v["updated"] for v in importer.counts.values()
            )
            if written:
                ingest.set_checkpoint(
                    db.raw,
                    CURVE_CHECKPOINT if database == IBKR else CHECKPOINT,
                    dict(
                        last_run_key=importer.last_run_key,
                        received_at=now_iso(),
                        rows=received,
                    ),
                    scope=origin or "",
                    rows=written,
                    mode="incremental",
                )
    except _Rejected:
        rejected.extend(row_errors)
    return importer


def import_batch(store, payload):
    """Write the batch with at most one urgent transaction open at a time.

    Each database commits its checkpoint with its rows. Mixed batches validate options
    in a rolled-back transaction before writing curves, then commit options last.
    The client can retry a partial commit because upserts use natural keys.
    """
    started = time.monotonic()
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        raise IngestError(
            400, 'body must be {"schema": 1, "origin": "...", "rows": [...]}'
        )
    schema = payload.get("schema")
    if isinstance(schema, bool) or schema not in SUPPORTED_SCHEMAS:
        raise IngestError(
            400,
            f"unsupported wire schema {payload.get('schema')!r}; this dashboard accepts "
            f"{', '.join(map(str, SUPPORTED_SCHEMAS))}",
            supported_schemas=list(SUPPORTED_SCHEMAS),
        )
    origin = payload.get("origin")
    origin = str(origin)[:200] if origin is not None else None
    rows = payload["rows"]
    if not rows:
        raise IngestError(400, "empty batch")
    if len(rows) > MAX_ROWS:
        raise IngestError(413, f"batch of {len(rows)} rows exceeds {MAX_ROWS}")
    rejected, validated = [], []
    for index, row in enumerate(rows):
        key = row.get("key") if isinstance(row, dict) else None
        try:
            kind, data = validate_row(row, schema)
        except ROW_ERRORS as exc:
            rejected.append(_rejection(index, key, exc))
        else:
            validated.append((index, key, kind, data))

    curves = any(kind in CURVE_KINDS for _, _, kind, _ in validated)
    options = any(kind not in CURVE_KINDS for _, _, kind, _ in validated)
    options_importer = curve_importer = None
    try:
        if options and curves:
            _write_rows(store, OPTIONS, validated, origin, rejected, validate_only=True)
        if curves:
            curve_importer = _write_rows(store, IBKR, validated, origin, rejected)
        if options and (not curves or not rejected):
            options_importer = _write_rows(store, OPTIONS, validated, origin, rejected)
            if curves and rejected:
                # The options data changed after validation. The curves are already durable.
                raise duckdb.TransactionException(
                    f"options changed during import: {rejected[0]['error']}"
                )
    except (
        LockTimeout,
        duckdb.IOException,
        duckdb.TransactionException,
    ) as exc:  # busy / disk: retry later
        _record(
            store,
            origin,
            "error",
            len(rows),
            dict(inserted=0, updated=0, unchanged=0),
            started,
            f"{type(exc).__name__}: {exc}",
        )
        raise IngestError(503, f"database unavailable: {exc}") from exc
    if rejected:
        rejected.sort(key=lambda row: row["index"])
        message = f"{len(rejected)} of {len(rows)} rows rejected; nothing was written"
        _record(
            store,
            origin,
            "rejected",
            len(rows),
            dict(inserted=0, updated=0, unchanged=0),
            started,
            f"{message}: {rejected[0]['error']}",
        )
        raise IngestError(
            422, message, rejected
        )  # every row, so the client parks them all in one round
    if options_importer and options_importer.futures:
        try:  # best effort, idempotent and ordered by the source observation
            store.copy_futures_to_ibkr(
                options_importer.futures, received_at=observation_instant(utc_now())
            )
        except Exception as exc:
            log.warning("futures identities not copied to ibkr.duckdb: %s", exc)
    kinds = {}
    if options_importer:
        kinds.update(options_importer.counts)
    if curve_importer:
        kinds.update(curve_importer.counts)
    counts = {
        name: sum(v[name] for v in kinds.values())
        for name in ("inserted", "updated", "unchanged")
    }
    duration_ms = _record(store, origin, "ok", len(rows), counts, started)
    from backend.markets.pricing.curve_sync import pending_publish

    with store.read() as db:
        pending = _pending_analysis(db)
    with store.read(IBKR) as fdb:
        curves_pending = pending_publish(fdb)
    return dict(
        received=len(rows),
        **counts,
        kinds=kinds,
        runs_ready=len(options_importer.ready) if options_importer else 0,
        runs_pending_analysis=pending,
        curves_pending_publish=curves_pending,
        duration_ms=duration_ms,
    )


def _pending_analysis(db):
    """Complete runs not analyzed yet, including any an interrupted analyze left behind (retried on every import)."""
    return db.execute(
        "SELECT COUNT(*) FROM ibkr_ingest_runs i JOIN option_snapshot_runs r ON r.id = i.run_id "
        f"WHERE {PUBLISHED_RUN_SQL} AND i.analyzed_at IS NULL AND r.status IN ('ok', 'partial')"
    ).fetchone()[0]


def _record(store, origin, status, received, counts, started, error=None):
    duration_ms = int((time.monotonic() - started) * 1000)
    try:
        with store.write() as db:
            db.execute(
                "INSERT INTO ibkr_ingest_batches(received_at, origin, status, received, inserted, updated, "
                "unchanged, duration_ms, error) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    now_iso(),
                    origin,
                    status,
                    received,
                    counts["inserted"],
                    counts["updated"],
                    counts["unchanged"],
                    duration_ms,
                    error,
                ),
            )
    except Exception as exc:  # bookkeeping never turns an accepted batch into a failure
        log.warning("Could not record ingest batch: %s", exc)
    log.info(
        "ibkr ingest origin=%s status=%s received=%s inserted=%s updated=%s unchanged=%s duration_ms=%s%s",
        origin,
        status,
        received,
        counts["inserted"],
        counts["updated"],
        counts["unchanged"],
        duration_ms,
        f" error={error}" if error else "",
    )
    return duration_ms


# Status ----------------------------------------------------------------------------------------
def status(store):
    since = (
        (datetime.now(timezone.utc) - timedelta(days=1))
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )
    with store.read() as db:
        last_ok = db.row(
            "SELECT received_at, origin, received, inserted, updated, unchanged, duration_ms FROM "
            "ibkr_ingest_batches WHERE status = 'ok' ORDER BY id DESC LIMIT 1"
        )
        last_failure = db.row(
            "SELECT received_at, origin, status, error FROM ibkr_ingest_batches WHERE status != 'ok' "
            "ORDER BY id DESC LIMIT 1"
        )
        day = db.row(
            "SELECT COUNT(*) AS batches, IFNULL(SUM(received), 0) AS rows, IFNULL(SUM(inserted), 0) AS inserted, "
            "IFNULL(SUM(updated), 0) AS updated, IFNULL(SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), 0) "
            "AS failed FROM ibkr_ingest_batches WHERE received_at >= ?",
            (since,),
        )
        day = {k: int(v) for k, v in day.items()}
        latest_run = db.row(
            "SELECT r.id AS run_id, r.symbol, r.started_at, r.status, i.completed_at, i.analyzed_at, "
            "i.analysis_status, i.analysis_error FROM ibkr_ingest_runs i JOIN option_snapshot_runs r "
            "ON r.id = i.run_id ORDER BY r.started_at DESC LIMIT 1"
        )
        pending = _pending_analysis(db)
    from backend.markets.pricing.curve_sync import status as curve_status

    from .collection_status import collection_status

    try:
        collection = collection_status(store)
    except Exception as exc:  # the legacy ingest status stays available
        collection = dict(error=f"{type(exc).__name__}: {exc}")
    with store.read(IBKR) as fdb:
        curves = curve_status(fdb)
    return dict(
        last_success=last_ok,
        last_failure=last_failure,
        last_24h=day,
        latest_imported_run=latest_run,
        runs_pending_analysis=pending,
        futures_curves=curves,
        collection=collection,
        checked_at=now_iso(),
    )


# Analytics -------------------------------------------------------------------------------------
def _unavailable_gateway(*_args, **_kwargs):
    raise RuntimeError("analytics of an imported run never contact IBKR")


def analyze(store, config, root=ROOT, limit=None):
    """Gamma (full-chain runs) and volatility for every complete imported run not analyzed yet, oldest first."""
    from .analytics.gamma_store import run_scope
    from .pipeline import gamma_stage, volatility_stage

    def pending():
        """Re-queried after every run, so runs that arrive while this analyze is working are picked up too."""
        while limit is None or len(results) < limit:
            with store.read() as db:
                row = db.row(
                    "SELECT r.* FROM ibkr_ingest_runs i JOIN option_snapshot_runs r ON r.id = i.run_id "
                    f"WHERE {PUBLISHED_RUN_SQL} AND i.analyzed_at IS NULL ORDER BY r.started_at LIMIT 1"
                )
            if row is None:
                return
            yield row

    results = []
    for run in pending():
        outcome = dict(
            run_id=run["id"],
            symbol=run["symbol"],
            started_at=run["started_at"],
            stages={},
        )
        if run["status"] not in USABLE or run["symbol"] not in config["underlyings"]:
            outcome["status"] = "skipped"
            _finish_analysis(
                store,
                run["id"],
                "skipped",
                f"run status {run['status']}"
                if run["status"] not in USABLE
                else f"{run['symbol']} is not configured",
            )
            results.append(outcome)
            continue
        full_chain = run_scope(run)["full_chain"]
        errors = []
        stages = [
            (
                "volatility",
                lambda: volatility_stage(
                    _unavailable_gateway, store, config, run["symbol"], run["id"], root
                ),
            )
        ]
        if full_chain:
            stages.insert(
                0,
                (
                    "gamma",
                    lambda: gamma_stage(store, config, run["symbol"], run["id"], root),
                ),
            )
        for name, stage in stages:
            if name == "volatility":
                with store.read() as db:
                    done = db.scalar(
                        "SELECT 1 FROM analytics_runs WHERE module = 'volatility' AND snapshot_run_id = ? "
                        "AND status IN ('ok', 'partial') LIMIT 1",
                        (run["id"],),
                    )
                if done:
                    outcome["stages"][name] = dict(
                        status="skipped", reason="already calculated for this snapshot"
                    )
                    continue
            try:
                result = stage()
            except (
                Exception
            ) as exc:  # the snapshot stays stored and usable; caches rebuild lazily
                log.exception(
                    "%s analytics failed for imported run %s", name, run["id"]
                )
                result = dict(status="failed", error=f"{type(exc).__name__}: {exc}")
            outcome["stages"][name] = {
                k: result.get(k)
                for k in ("status", "error", "reason", "as_of", "points")
                if result.get(k) is not None
            }
            if result.get("status") not in ("ok", "partial", "skipped"):
                errors.append(f"{name}: {result.get('error') or result.get('status')}")
        outcome["status"] = "partial" if errors else "ok"
        _finish_analysis(store, run["id"], outcome["status"], "; ".join(errors) or None)
        if full_chain:
            _pipeline_state(store, root, run)
        results.append(outcome)
    return dict(status="ok", analyzed=len(results), runs=results)


def _finish_analysis(store, run_id, status, error):
    with store.write() as db:
        db.execute(
            "UPDATE ibkr_ingest_runs SET analyzed_at = ?, analysis_status = ?, analysis_error = ? WHERE run_id = ?",
            (now_iso(), status, error, run_id),
        )


def _pipeline_state(store, root, run):
    """Advance state/options_pipeline_<SYMBOL>.json (the data-sources freshness probe) to an imported full-chain
    run, as a local pipeline run would; an older backfilled run never moves it backwards."""
    path = Path(root) / "state" / f"options_pipeline_{run['symbol']}.json"
    try:
        state = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        state = {}
    previous = (state.get("last_success") or {}).get("started_at") or ""
    if run["started_at"] <= previous:
        return
    with store.read() as db:
        as_of = db.scalar(
            "SELECT MAX(captured_at) FROM option_observations WHERE run_id = ?",
            (run["id"],),
        )
    entry = dict(
        status=run["status"],
        started_at=run["started_at"],
        finished_at=run["finished_at"],
        run_id=run["id"],
        trading_date=run["trading_date"],
        as_of=as_of,
        error=None,
        window=None,
        source="ibkr_import",
    )
    attempt = (state.get("last_attempt") or {}).get("started_at") or ""
    state = dict(
        last_attempt=entry
        if run["started_at"] > attempt
        else state.get("last_attempt"),
        last_success=entry,
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2, default=str))
        tmp.replace(path)
    except OSError as exc:
        log.warning("Could not write %s: %s", path, exc)


# CLI -------------------------------------------------------------------------------------------
def _envelope(ok, status=200, data=None, error=None, rejected=None, **extra):
    body = (
        dict(ok=True, data=data)
        if ok
        else dict(ok=False, status=status, error=error, **extra)
    )
    if rejected:
        body["rejected"] = rejected
    return json.dumps(body, default=str)


def main(argv=None, root=ROOT, stdin=None):
    parser = argparse.ArgumentParser(description="IBKR ingestion on the dashboard host")
    parser.add_argument(
        "action", choices=("import", "status", "analyze", "publish-curves")
    )
    parser.add_argument(
        "--db",
        help="legacy options database path naming the storage root (default OPTIONS_DB or "
        "data/options/options.sqlite3 = this checkout; see options/store.py)",
    )
    parser.add_argument("--limit", type=int, help="analyze: at most N runs")
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    path = Path(args.db) if args.db else db_path(root)
    if args.action == "import":
        if not enabled("ibkr", root):
            print(
                _envelope(
                    False,
                    409,
                    error="IBKR collection is disabled in Data Sources settings",
                )
            )
            return 0
        try:
            payload = json.loads((stdin or sys.stdin).read())
        except ValueError as exc:
            print(_envelope(False, 400, error=f"body is not valid JSON: {exc}"))
            return 0
        try:
            store = OptionsStore(path)
        except (LockTimeout, duckdb.IOException) as exc:
            print(_envelope(False, 503, error=f"database unavailable: {exc}"))
            return 0
        try:
            print(_envelope(True, data=import_batch(store, payload)))
        except IngestError as exc:
            print(
                _envelope(
                    False,
                    exc.status,
                    error=str(exc),
                    rejected=exc.rejected,
                    **exc.extra,
                )
            )
        finally:
            store.close()
        return 0
    if args.action == "status":
        if not store_exists(path):
            print(
                _envelope(
                    True, data=dict(database=None, note="no options database yet")
                )
            )
            return 0
        store = OptionsStore(path)
        try:
            print(_envelope(True, data=status(store)))
        finally:
            store.close()
        return 0
    lock_path = Path(root) / "state" / "ibkr_ingest_analyze.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as lock:
        # Wait for a running analyze instead of exiting: it may already have looked for pending runs before this
        # import committed, and this process then picks them up.
        deadline = time.monotonic() + 900
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    print(
                        _envelope(
                            True,
                            data=dict(
                                status="busy", reason="another analyze is still running"
                            ),
                        )
                    )
                    return 75
                time.sleep(1)
        store = OptionsStore(path)
        try:
            curves = _publish_curves(store, root)
            if args.action == "publish-curves":
                print(_envelope(True, data=dict(curves=curves)))
                return 0
            config = json.loads((Path(root) / "config/options.json").read_text())
            print(
                _envelope(
                    True,
                    data=dict(
                        analyze(store, config, root, limit=args.limit), curves=curves
                    ),
                )
            )
        finally:
            store.close()
    return 0


def _publish_curves(store, root):
    """Imported futures curves into the pricing store; a failure never blocks the options analytics."""
    from backend.markets.pricing.curve_sync import publish_imported

    try:
        return publish_imported(store, root)
    except Exception as exc:
        log.exception("publishing imported futures curves failed")
        return dict(status="failed", error=f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
