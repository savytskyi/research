"""Read Depth Archive market depth for charts, order book views and QuantLab (docs/market-depth.md).

Every function resolves data through the market_depth catalog (``market_depth.depth_import.register``): only current
recordings whose raw Parquet was verified are read, and callers never handle file paths.

    from market_depth import api
    api.recordings(root)                                        # registered recordings (DataFrame)
    api.instruments(root, symbol='CLF7')                        # instruments with time ranges
    api.events(root, alias='CLF7', start_ns=a, end_ns=b, types=['TRADE'])   # Arrow table
    api.trades(root, alias=..., start_ns=..., end_ns=...)
    api.depth(root, alias=..., start_ns=..., end_ns=...)         # MBP levels and MBO order events
    api.bars(root, alias=..., start_ns=..., end_ns=..., interval_seconds=60)   # OHLCV from canonical trades
    api.withheld_windows(root, alias=...)                       # gaps the canonical selection withholds
    api.liquidity(root, 'coverage_daily', symbol='CLF7')     # the published liquidity catalog
    api.book(root, alias=..., at_ns=...)                        # replayed order book (Depth Archive replay code)

Events keep the raw columns exactly (``sequence``, ``offset``, ``timestamp_ns``, order ids, prices in ticks, sizes,
flags; ``raw_record`` with ``include_raw=True``) plus ``source``, the recording they came from. Canonical mode (the
default) returns only the sequence spans of the current publication, so overlapping captures never duplicate an
event, and drops rows inside withheld windows (``withheld='flag'`` keeps them with a ``withheld`` column instead).
``canonical=False`` reads every verified raw event of every current recording, as recorded.
"""

from contextlib import closing
import json
import os

import duckdb
import pyarrow as pa

import backend.storage as storage
from backend.markets.market_depth.depth_import import (
    DATABASE,
    EVENTS,
    INSTRUMENTS,
    RECORDINGS,
    CatalogError,
    current_publication,
    file_identity,
    file_sha256,
    host_config,
)

from .archive_paths import archive_file, archive_path, open_archive_file

TRADE_TYPES = ("TRADE", "DIRECT_TRADE")
DEPTH_TYPES = ("DEPTH", "MBO_SEND", "MBO_REPLACE", "MBO_CANCEL", "ICEBERG")
LIQUIDITY_TABLES = (
    "recording_segments",
    "coverage_gaps",
    "coverage_daily",
)


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


def _lit(value):
    return "'" + str(value).replace("'", "''") + "'"


def _catalog(root, sql, params=()):
    with storage.for_root(root).read(DATABASE) as con:
        return con.execute(sql, list(params)).df()


def recordings(root, *, current=True):
    """Registered recordings with status, rows, checksums, time range and verification."""
    where = "WHERE current" if current else ""
    return _catalog(
        root,
        f"SELECT * EXCLUDE (coverage, verified_file_identity) FROM {RECORDINGS} {where} ORDER BY source, artifact",
    )


def instruments(root, *, alias=None, symbol=None, current=True):
    """Instruments per recording (alias, symbol, exchange, type, rows, time range, trading dates)."""
    clauses, params = [], []
    if current:
        clauses.append("r.current")
    for column, value in (("alias", alias), ("symbol", symbol)):
        if value is not None:
            clauses.append(f"i.{column} = ?")
            params.append(value)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return _catalog(
        root,
        f"""SELECT i.*, r.status, r.verification FROM {INSTRUMENTS} i
                              JOIN {RECORDINGS} r USING (source, artifact) {where}
                              ORDER BY i.alias, i.min_timestamp_ns, i.source""",
        params,
    )


def _selected(con, alias, start_ns, end_ns, sources, canonical):
    """Imported, current recordings overlapping the request: (source, canonical spans JSON, withheld JSON)."""
    clauses = [
        "r.current",
        "r.imported_rows IS NOT NULL",
        "r.imported_output_sha256 IS NOT DISTINCT FROM r.output_sha256",
    ]
    params = []
    if canonical:
        clauses.append("r.canonical_spans IS NOT NULL")
    if start_ns is not None:
        clauses.append("(r.max_timestamp_ns IS NULL OR r.max_timestamp_ns >= ?)")
        params.append(int(start_ns))
    if end_ns is not None:
        clauses.append("(r.min_timestamp_ns IS NULL OR r.min_timestamp_ns < ?)")
        params.append(int(end_ns))
    if alias is not None:
        clauses.append(
            f"EXISTS (SELECT 1 FROM {INSTRUMENTS} i WHERE i.source = r.source "
            "AND i.artifact = r.artifact AND i.alias = ?)"
        )
        params.append(alias)
    if sources:
        clauses.append("r.source IN (" + ", ".join("?" for _ in sources) + ")")
        params.extend(sources)
    return con.execute(
        f"""SELECT source, canonical_spans, withheld FROM {RECORDINGS} r
                           WHERE {" AND ".join(clauses)} ORDER BY min_timestamp_ns, source""",
        params,
    ).fetchall()


def _withheld_sql(windows):
    if not windows:
        return "FALSE"
    terms = [
        f"(alias = {_lit(w['alias'])} AND sequence >= {int(w['start_sequence'])} "
        f"AND sequence < {int(w['stop_sequence'])} AND timestamp_ns >= {int(w['start_ns'])} "
        f"AND timestamp_ns < {int(w['end_ns'])})"
        for w in windows
    ]
    return "(" + " OR ".join(terms) + ")"


def _filters(alias, start_ns, end_ns, types):
    filters = []
    if alias is not None:
        filters.append(f"alias = {_lit(alias)}")
    if start_ns is not None:
        filters.append(f"timestamp_ns >= {int(start_ns)}")
    if end_ns is not None:
        filters.append(f"timestamp_ns < {int(end_ns)}")
    if types:
        filters.append("type IN (" + ", ".join(_lit(t) for t in types) + ")")
    return filters


def _projection(columns, include_raw):
    if columns:
        return ", ".join(_q(c) for c in columns if c not in ("source", "provisional"))
    return "* EXCLUDE (source)" if include_raw else "* EXCLUDE (source, raw_record)"


def events(
    root,
    *,
    alias=None,
    start_ns=None,
    end_ns=None,
    types=None,
    columns=None,
    canonical=True,
    withheld="drop",
    include_raw=False,
    sources=None,
    limit=None,
    config=None,
    include_live=None,
):
    """Raw events in ``[start_ns, end_ns)`` as one Arrow table ordered by (timestamp_ns, source, sequence).

    Reads the verified imported recordings even when the archive is unmounted.
    The legacy ``provisional`` column is always false. ``config`` and
    ``include_live`` are accepted for older callers.
    """
    if withheld not in ("drop", "flag"):
        raise ValueError("withheld must be 'drop' or 'flag'")
    # Carry the sort keys through reconciliation even for narrow projections.
    extra = [
        key for key in ("timestamp_ns", "sequence") if columns and key not in columns
    ]
    projection = _projection([*columns, *extra] if columns else None, include_raw)
    order = " ORDER BY timestamp_ns, source, sequence"
    limit = int(limit) if limit else None
    if limit is not None and limit < 0:
        raise ValueError("limit must be nonnegative")
    cap = f" LIMIT {limit}" if limit is not None else ""
    st = storage.for_root(root)
    with st.read(DATABASE) as con:
        chosen = _selected(con, alias, start_ns, end_ns, sources, canonical)
        parts = _event_parts(
            chosen, alias, start_ns, end_ns, types, projection, canonical, withheld
        )
        if not parts:
            return pa.table({})
        sql = " UNION ALL BY NAME ".join(f"({part})" for part in parts)
        return con.sql(sql + order + cap).to_arrow_table().drop(extra)


def _event_parts(
    chosen, alias, start_ns, end_ns, types, projection, canonical, withheld
):
    parts = []
    for source, spans, windows in chosen:
        filters = [
            f"source = {_lit(source)}",
            *_filters(alias, start_ns, end_ns, types),
        ]
        if canonical:
            spans = json.loads(spans)
            if not spans:
                continue
            filters.append(
                "("
                + " OR ".join(
                    f"(sequence >= {int(a)} AND sequence < {int(b)})" for a, b in spans
                )
                + ")"
            )
        mark = _withheld_sql(json.loads(windows) if canonical and windows else [])
        if canonical and withheld == "drop":
            filters.append(f"NOT {mark}")
        flag = f", {mark} AS withheld" if canonical and withheld == "flag" else ""
        parts.append(
            f"SELECT source, FALSE AS provisional, {projection}{flag} FROM {EVENTS} "
            f"WHERE {' AND '.join(filters)}"
        )
    return parts


def trades(root, **kwargs):
    """Trade prints (TRADE, DIRECT_TRADE) with aggressor side and order ids."""
    return events(root, types=list(TRADE_TYPES), **kwargs)


MAX_BAR_WINDOW_SECONDS = 7 * 86400
MAX_BAR_BUCKETS = 10_000


class BarRequestError(ValueError):
    """The requested range cannot produce valid bounded bars."""


def _bar_step(start_ns, end_ns, interval_seconds):
    if not isinstance(interval_seconds, int) or not 1 <= interval_seconds <= 86400:
        raise BarRequestError("Bar interval must be an integer from 1 to 86400 seconds")
    if not -(2**63) <= start_ns < end_ns < 2**63:
        raise BarRequestError(
            "Choose a positive bar window within the 64-bit timestamp range"
        )
    if end_ns - start_ns > MAX_BAR_WINDOW_SECONDS * 1_000_000_000:
        raise BarRequestError("Choose a bar window of at most seven days")
    step = interval_seconds * 1_000_000_000
    if (end_ns - 1) // step - start_ns // step + 1 > MAX_BAR_BUCKETS:
        raise BarRequestError(
            f"Choose an interval with at most {MAX_BAR_BUCKETS:,} bars"
        )
    if start_ns // step * step < -(2**63):
        raise BarRequestError("The opening bar is outside the 64-bit timestamp range")
    return step


def _bar_totals(con, prints, alias, end_ns, step):
    # Resolve lifecycle metadata from the same recording and sequence, including
    # definitions before the window and before the first retained canonical span.
    return con.sql(f"""
        WITH prints AS ({prints}),
        lifecycle AS (
            SELECT source, sequence, CASE WHEN tag = 0 THEN pips END AS pips,
                   CASE WHEN tag = 0 THEN coalesce(size_multiplier, 1) END AS multiplier
            FROM {EVENTS}
            WHERE alias = {_lit(alias)} AND timestamp_ns < {end_ns} AND tag IN (0, 14)
        ),
        observed AS (
            SELECT ((t.timestamp_ns::HUGEINT - ((t.timestamp_ns % {step} + {step}) % {step})) // {step}
                    * {step})::BIGINT AS bucket_ns, t.source,
                   struct_pack(stamp := t.timestamp_ns, source := t.source, seq := t.sequence) AS event_key, t.price_ticks,
                   t.quantity, d.pips, d.multiplier
            FROM prints t ASOF LEFT JOIN lifecycle d
                ON t.source = d.source AND t.sequence >= d.sequence
        )
        SELECT bucket_ns,
               min(event_key) AS first_key, max(event_key) AS last_key,
               arg_min(price_ticks, event_key) AS open_ticks,
               arg_max(price_ticks, event_key) AS close_ticks,
               min(price_ticks) AS low_ticks, max(price_ticks) AS high_ticks,
               sum(quantity / multiplier) AS volume, count(*) AS prints,
               min(pips) AS min_pips, max(pips) AS max_pips,
               min(multiplier) AS min_multiplier, max(multiplier) AS max_multiplier,
               count(*) FILTER (WHERE pips IS NULL OR NOT isfinite(pips) OR pips <= 0
                   OR multiplier IS NULL OR NOT isfinite(multiplier) OR multiplier <= 0) AS invalid
        FROM observed GROUP BY bucket_ns
    """).to_arrow_table()


def bars(root, *, alias, start_ns, end_ns, interval_seconds=60, config=None):
    """Aggregate canonical trades by epoch-aligned interval.

    Each print uses its recording's active instrument definition. A window
    with missing definitions or incompatible units among its prints is rejected.
    """
    step = _bar_step(start_ns, end_ns, interval_seconds)
    st = storage.for_root(root)
    projection = "timestamp_ns, sequence, price_ticks, quantity"
    valid = "isfinite(price_ticks) AND quantity > 0"
    with st.read(DATABASE) as con:
        chosen = _selected(con, alias, start_ns, end_ns, None, True)
        parts = _event_parts(
            chosen, alias, start_ns, end_ns, TRADE_TYPES, projection, True, "drop"
        )
        if not parts:
            return pa.table({"bucket_ns": pa.array([], pa.int64())}), None
        prints = " UNION ALL ".join(parts)
        partial = _bar_totals(
            con, f"SELECT * FROM ({prints}) WHERE {valid}", alias, end_ns, step
        )

    if not partial.num_rows:
        return pa.table({"bucket_ns": pa.array([], pa.int64())}), None
    with closing(duckdb.connect()) as con:
        con.register("partial", partial)
        ((low, high, min_size, max_size, invalid),) = con.execute("""
            SELECT min(min_pips), max(max_pips), min(min_multiplier), max(max_multiplier), sum(invalid)
            FROM partial
        """).fetchall()
        if invalid:
            raise BarRequestError(
                "Bar window contains trades without verified instrument units"
            )
        if low != high or min_size != max_size:
            raise BarRequestError(
                "Bar window contains incompatible price or quantity units"
            )
        table = con.sql("""
            SELECT bucket_ns, arg_min(open_ticks, first_key) AS open_ticks,
                   max(high_ticks) AS high_ticks, min(low_ticks) AS low_ticks,
                   arg_max(close_ticks, last_key) AS close_ticks,
                   sum(volume) AS volume, sum(prints)::BIGINT AS prints
            FROM partial GROUP BY bucket_ns ORDER BY bucket_ns
        """).to_arrow_table()
    return table, low


def depth(root, **kwargs):
    """Order book changes: MBP levels (DEPTH) and MBO order events (send, replace, cancel, iceberg)."""
    return events(root, types=list(DEPTH_TYPES), **kwargs)


def withheld_windows(root, *, alias=None):
    """Windows the current publication withholds from canonical data, with their reason and conflicts."""
    rows = []
    with storage.for_root(root).read(DATABASE) as con:
        for source, artifact, windows in con.execute(
            f"SELECT source, artifact, withheld FROM {RECORDINGS} WHERE current AND withheld IS NOT NULL "
            "ORDER BY source"
        ).fetchall():
            for window in json.loads(windows):
                if alias is None or window["alias"] == alias:
                    rows.append(dict(source=source, artifact=artifact, **window))
    return rows


def publication(root):
    """The latest registered producer publication, or None."""
    with storage.for_root(root).read(DATABASE) as con:
        df = current_publication(con).df()
    return None if df.empty else df.iloc[0].to_dict()


def liquidity(root, table, *, config=None, **equals):
    """Rows of one table of the published liquidity catalog, filtered by column equality."""
    if table not in LIQUIDITY_TABLES:
        raise ValueError(
            f"unknown liquidity table {table!r}; one of {LIQUIDITY_TABLES}"
        )
    return _liquidity(root, publication(root), table, config, equals)


def _liquidity(root, current, table, config, equals):
    if current is None or not current.get("liquidity"):
        raise LookupError("no published Depth Archive liquidity catalog is registered")
    config = config or host_config(root)
    run = archive_path(config.data_root, current["liquidity"])
    path = archive_file(run, "liquidity.duckdb")
    # The producer's published run is immutable; open it read-only and resolve its relative Parquet views.
    with closing(duckdb.connect(str(path), read_only=True)) as con:
        con.execute("SET file_search_path = ?", [str(run)])
        known = {row[0] for row in con.execute(f"DESCRIBE {_q(table)}").fetchall()}
        unknown = set(equals) - known
        if unknown:
            raise ValueError(f"{table} has no columns {sorted(unknown)}")
        where = " AND ".join(f"{_q(c)} = ?" for c in equals)
        return con.sql(
            f"SELECT * FROM {_q(table)}" + (f" WHERE {where}" if where else ""),
            params=list(equals.values()),
        ).to_arrow_table()


def book(root, *, alias, at_ns, levels=20, config=None):
    """Replay the verified canonical recording that covers the requested instant."""
    from .session_snapshot import book_at

    config = config or host_config(root)
    with storage.for_root(root).read(DATABASE) as con:
        current = publication(root)
        sources = [
            row[0] for row in _selected(con, alias, at_ns, int(at_ns) + 1, None, True)
        ]
        rows = (
            con.execute(
                f"SELECT artifact, verified_file_identity, verified_sha256 FROM {RECORDINGS} "
                "WHERE current AND verification = ? AND source = ?",
                ["verified", sources[-1]],
            ).fetchall()
            if sources
            else []
        )
    if not rows:
        raise LookupError(f"no verified canonical recording of {alias} covers {at_ns}")
    artifact, identity, digest = rows[-1]
    path = archive_file(config.data_root, artifact)
    try:
        # The registered publication pins the coverage used by this recording.
        gaps = _liquidity(
            root,
            current,
            "coverage_gaps",
            config,
            dict(source=sources[-1], alias=alias),
        ).to_pylist()
    except (LookupError, FileNotFoundError):
        gaps = None
    with open_archive_file(path) as stream:
        opened = file_identity(os.fstat(stream.fileno()))
        if opened != identity:
            if digest is None or file_sha256(stream) != digest:
                raise CatalogError("Raw Parquet differs from the committed recording")
            stream.seek(0)
        result = book_at(stream, alias, int(at_ns), int(levels), gaps)
        if file_identity(os.fstat(stream.fileno())) != opened:
            raise CatalogError("Raw Parquet changed during replay")
        return result
