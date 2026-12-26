"""Historical signal and forecast ledger (research.duckdb, DuckDB schema ``assessment_ledger``).

Formerly data/derived/oil_market/ledger.sqlite3; schema storage/schema/research/assessment_ledger/0001_ledger.sql.
One row set per saved assessment, in publication order: the overall/market verdicts, every
dimension, every voting evidence row (with its values, period, revision and input hash) and
every STEO/OPEC forecast figure. It is a derived index of the immutable saved assessments,
so it can always be rebuilt exactly (`--rebuild`). Designed for backtesting (what was
believed at each publication versus what happened later) and revision analysis (the same
evidence period valued differently by successive assessments).

Each assessment is indexed in one transaction (all of its rows or none), so an interrupted catch-up resumes where
it stopped and re-running it adds nothing. A full rebuild replaces all ledger rows in a single transaction.
"""

import json
from datetime import datetime, timezone

import pyarrow as pa

import backend.storage as storage  # noqa: E402

DATABASE = "research"
SCHEMA = "assessment_ledger"  # DuckDB schema in research.duckdb
TABLES = (
    "changes",
    "forecasts",
    "evidence_signals",
    "dimension_signals",
    "assessments",
)
COLUMNS = dict(
    assessments=(
        "seq",
        "assessment_id",
        "sha256",
        "as_of",
        "previous_assessment_id",
        "methodology_version",
        "git_commit",
        "code_sha256",
        "policy_sha256",
        "catalog_published_at",
        "revision_watermark",
        "marker_basis",
        "overall_direction",
        "overall_confidence",
        "overall_state",
        "market_direction",
        "market_confidence",
        "market_relationship",
        "change_count",
        "error_count",
        "indexed_at",
    ),
    dimension_signals=(
        "assessment_id",
        "dimension",
        "kind",
        "direction",
        "confidence",
        "state",
        "regime",
        "eligible_inputs",
        "expected_inputs",
    ),
    evidence_signals=(
        "assessment_id",
        "dimension",
        "evidence_id",
        "source",
        "source_series_id",
        "title",
        "unit",
        "frequency",
        "role",
        "family",
        "rule",
        "eligible",
        "direction",
        "reason",
        "freshness",
        "period",
        "reported_period",
        "current",
        "recent_change",
        "recent_pct",
        "percentile",
        "coverage",
        "input_sha256",
        "revision_id",
        "raw_sha256",
    ),
    forecasts=(
        "assessment_id",
        "source",
        "kind",
        "item",
        "period",
        "metric",
        "value",
        "unit",
        "direction",
        "vintage_sha256",
    ),
    changes=(
        "assessment_id",
        "position",
        "dimension",
        "input",
        "revision_changed",
        "before",
        "after",
    ),
)


def path(root):
    """The database file holding the ledger (research.duckdb of ``root``)."""
    return storage.for_root(root).database(DATABASE).path


def connect(root):
    """The Storage of ``root``: open ``.read('research')`` / ``.write('research')`` per operation; ledger tables are
    ``assessment_ledger.<table>``."""
    return storage.for_root(root)


INTEGERS = {
    "seq",
    "revision_watermark",
    "change_count",
    "error_count",
    "eligible_inputs",
    "expected_inputs",
    "eligible",
    "revision_id",
    "position",
    "revision_changed",
}
DOUBLES = {"current", "recent_change", "recent_pct", "percentile", "coverage", "value"}


def _column(name, values):
    """Arrow column typed as the ledger column (TEXT columns store text, as SQLite's TEXT affinity did)."""
    if name in DOUBLES:
        return pa.array(values, type=pa.float64())
    if name in INTEGERS:
        return pa.array(
            [None if v is None else int(v) for v in values], type=pa.int64()
        )
    return pa.array(
        [
            None
            if v is None
            else v
            if isinstance(v, str)
            else _text(v)
            if isinstance(v, (dict, list))
            else str(v)
            for v in values
        ],
        type=pa.string(),
    )


def table_data(table, rows):
    """Convert tuples in COLUMNS[table] order to typed Arrow data."""
    names = COLUMNS[table]
    return pa.Table.from_arrays(
        [_column(n, [row[i] for row in rows]) for i, n in enumerate(names)],
        names=list(names),
    )


def _insert(con, table, data):
    if not data.num_rows:
        return
    view = f"_ledger_{table}"
    con.register(view, data)
    try:
        cols = ", ".join(f'"{n}"' for n in data.column_names)
        con.execute(f"INSERT INTO {SCHEMA}.{table} ({cols}) SELECT {cols} FROM {view}")
    finally:
        con.unregister(view)


def _num(value):
    return (
        float(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


def _text(value):
    return (
        value
        if value is None or isinstance(value, str)
        else json.dumps(value, sort_keys=True)
    )


def forecast_rows(saved):
    """Every numeric figure in the saved forecast analysis, keyed (source, kind, item, period, metric)."""
    versions = (
        (saved.get("provenance") or {}).get("source_versions")
        or saved.get("input_hashes")
        or {}
    )
    rows = {}
    for source, analysis in (saved.get("forecast_analysis") or {}).items():
        if not isinstance(analysis, dict):
            continue
        for kind, items in analysis.items():
            if not isinstance(items, list):
                continue
            for row in items:
                if not isinstance(row, dict):
                    continue
                item = str(
                    row.get("country")
                    or row.get("region")
                    or row.get("series")
                    or row.get("product")
                    or ""
                )
                period = str(row.get("period") or "")
                for metric, value in row.items():
                    if _num(value) is None:
                        continue
                    rows[(source, kind, item, period, metric)] = (
                        _num(value),
                        row.get("unit"),
                        row.get("direction"),
                        versions.get(source),
                    )
    return [(*key, *value) for key, value in sorted(rows.items())]


def rows_for(saved, sha, seq):
    """{table: [tuple, ...]} for one saved assessment (COLUMNS order)."""
    prov = saved.get("provenance") or {}
    marker = prov.get("energy_marker") or {}
    overall, market = saved.get("overall") or {}, saved.get("market_confirmation") or {}
    aid = saved["assessment_id"]
    out = {table: [] for table in COLUMNS}
    out["assessments"].append(
        (
            seq,
            aid,
            sha,
            saved["as_of"],
            saved.get("previous_assessment_id"),
            saved.get("methodology_version"),
            prov.get("git_commit"),
            prov.get("code_sha256"),
            prov.get("policy_sha256")
            or (saved.get("input_hashes") or {}).get("policy"),
            (saved.get("audit") or {}).get("catalog_published_at"),
            marker.get("revision_watermark"),
            marker.get("basis"),
            overall.get("direction"),
            overall.get("confidence"),
            overall.get("state"),
            market.get("direction"),
            market.get("confidence"),
            market.get("relationship"),
            len(saved.get("changes") or []),
            len(saved.get("errors") or []),
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
    )
    for name, dim in (saved.get("dimensions") or {}).items():
        out["dimension_signals"].append(
            (
                aid,
                name,
                dim.get("kind"),
                dim.get("direction"),
                dim.get("confidence"),
                dim.get("state"),
                _text(dim.get("regime")),
                dim.get("eligible_inputs"),
                dim.get("expected_inputs"),
            )
        )
        seen = set()
        for row in dim.get("evidence") or []:
            key = str(row.get("id"))
            if key in seen:
                continue
            seen.add(key)
            out["evidence_signals"].append(
                (
                    aid,
                    name,
                    key,
                    row.get("source"),
                    row.get("source_series_id"),
                    row.get("title"),
                    row.get("unit"),
                    row.get("frequency"),
                    row.get("role"),
                    row.get("family"),
                    _text(row.get("rule")),
                    None
                    if row.get("eligible") is None
                    else int(bool(row.get("eligible"))),
                    row.get("direction"),
                    row.get("reason"),
                    row.get("freshness"),
                    _text(row.get("period")),
                    _text(row.get("reported_period")),
                    _num(row.get("current")),
                    _num(row.get("recent_change")),
                    _num(row.get("recent_pct")),
                    _num(row.get("percentile")),
                    _num(row.get("coverage")),
                    row.get("input_sha256"),
                    row.get("revision_id")
                    if isinstance(row.get("revision_id"), int)
                    else None,
                    row.get("raw_sha256"),
                )
            )
    out["forecasts"] = [(aid, *row) for row in forecast_rows(saved)]
    out["changes"] = [
        (
            aid,
            i,
            c.get("dimension"),
            _text(c.get("input")),
            None
            if c.get("revision_changed") is None
            else int(bool(c["revision_changed"])),
            json.dumps(c.get("before"), sort_keys=True),
            json.dumps(c.get("after"), sort_keys=True),
        )
        for i, c in enumerate(saved.get("changes") or [])
    ]
    return out


def record(root, saved, sha, seq, *, db=None):
    """Index one saved assessment at its history.json position in one transaction. Idempotent.

    ``db``: an open write connection on research.duckdb to join (otherwise one transaction is opened here)."""
    if db is not None:
        return _record(db, saved, sha, seq)
    with connect(root).write(DATABASE) as con:
        return _record(con, saved, sha, seq)


def _record(con, saved, sha, seq):
    if con.execute(
        f"SELECT 1 FROM {SCHEMA}.assessments WHERE assessment_id=?",
        [saved["assessment_id"]],
    ).fetchall():
        return False
    for table, rows in rows_for(saved, sha, seq).items():
        if rows:
            _insert(con, table, table_data(table, rows))
    return True


def indexed_ids(root):
    """Assessment ids in ledger (seq) order."""
    with connect(root).read(DATABASE) as con:
        return [
            r[0]
            for r in con.execute(
                f"SELECT assessment_id FROM {SCHEMA}.assessments ORDER BY seq"
            ).fetchall()
        ]


def clear(root):
    """Remove every ledger row; other components of research.duckdb are untouched."""
    with connect(root).write(DATABASE) as con:
        _clear(con)


def _clear(con):
    for table in TABLES:
        con.execute(f"DELETE FROM {SCHEMA}.{table}")


def replace(con, tables):
    """Replace the ledger with prepared Arrow tables in the caller's write transaction."""
    _clear(con)
    for table, data in tables.items():
        _insert(con, table, data)
