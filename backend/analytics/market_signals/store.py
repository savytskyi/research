"""Persistence for signal records: research.duckdb, schema ``market_signals`` (storage layer, docs/storage.md).

DuckDB DDL: storage/schema/research/market_signals/ (formerly data/market_signals/signals.sqlite3; that file is never
read). ``SignalStore.db`` is a sqlite3-style handle that holds no connection (market_intelligence/db.py): outside a
transaction each statement opens a short storage connection, and ``with store.db:`` is one research transaction (the
engine commits a whole prepared run in one, so a failed publication leaves the previous result visible).
"""

import json
import os
from pathlib import Path

import pyarrow as pa

import backend.storage as storage
from backend.common.common import utc_now
from backend.analytics.market_intelligence.db import Db, root_from_legacy_path

DEFAULT_PATH = (
    "data/market_signals/signals.sqlite3"  # legacy SQLite location; only selects a root
)
DATABASE = "research"
SCHEMA = "market_signals"
TABLES = (
    "runs",
    "series_state",
    "observation_changes",
    "signals",
    "signal_history",
    "disagreements",
    "external_points",
)

CHANGE_COLUMNS = (
    "run_id",
    "origin",
    "series_key",
    "period",
    "kind",
    "value",
    "previous_value",
    "revision_abs",
    "revision_pct",
    "revision_sigma",
    "material",
    "revision_id",
    "superseded_revision_id",
    "catalog_run_id",
    "detected_at",
)
HISTORY_COLUMNS = (
    "series_key",
    "period",
    "value",
    "change",
    "pct_change",
    "yoy_change",
    "seasonal_deviation",
    "percentile",
    "anomaly_z",
    "statistical_score",
    "direction",
)
SIGNAL_COLUMNS = (
    "id",
    "series_key",
    "period",
    "run_id",
    "is_latest",
    "statistical_score",
    "impact_score",
    "significance",
    "direction",
    "development_status",
    "detected_at",
    "market",
    "profile",
    "record",
    "input_hash",
)
DISAGREEMENT_COLUMNS = (
    "id",
    "run_id",
    "group_key",
    "period",
    "flagged",
    "score",
    "record",
)


def dump(value):
    return json.dumps(
        value, sort_keys=True, allow_nan=False, separators=(",", ":"), default=str
    )


def default_path(root):
    """Legacy SQLite location (MARKET_SIGNALS_DB or <root>/data/market_signals/signals.sqlite3), informational."""
    return Path(os.environ.get("MARKET_SIGNALS_DB") or Path(root) / DEFAULT_PATH)


def resolve_root(root, path=None):
    """Application root of the signal store. ``path`` or else MARKET_SIGNALS_DB (a legacy SQLite path the web server may
    set) selects ``<root>`` only when it is ``<root>/data/market_signals/<file>``; any other path is ignored."""
    for candidate in (path, None if path else os.environ.get("MARKET_SIGNALS_DB")):
        if not candidate:
            continue
        legacy = root_from_legacy_path(candidate, DEFAULT_PATH)
        p = Path(candidate).expanduser()
        if legacy is None and p.parent.parts[-2:] == ("data", "market_signals"):
            legacy = p.parent.parent.parent
        if legacy is not None:
            return Path(legacy)
    return Path(root)


def computed(root):
    """True once a run was recorded (the API answers 503 before the first sync). Never creates the database."""
    st = storage.for_root(resolve_root(root))
    if not st.database(DATABASE).path.exists():
        return False
    with st.read(DATABASE) as con:
        return con.execute(f"SELECT COUNT(*) FROM {SCHEMA}.runs").fetchall()[0][0] > 0


class SignalStore:
    def __init__(self, root, path=None, *, readonly=False):
        self.root = resolve_root(root, path)
        self.path = (
            default_path(self.root) if path is None else Path(path)
        )  # legacy location, informational
        self.storage = storage.for_root(self.root)
        self.db = Db(
            self.storage,
            {t: (DATABASE, SCHEMA) for t in TABLES},
            (DATABASE, SCHEMA),
            readonly=readonly,
        )

    def close(self):
        """Nothing to close: no connection is held between operations."""

    def _insert(self, table, columns, rows, verb="INSERT"):
        """Set-based insert of many rows (tuples in ``columns`` order) in the current transaction; returns rows added.
        NULL, NaN and 0 are kept as given."""
        if not rows:
            return 0
        data = pa.Table.from_pylist([dict(zip(columns, r)) for r in rows])
        cols = ", ".join(f'"{c}"' for c in columns)
        with self.db.connect(DATABASE, write=True) as c:
            c.con.register("_ms_batch", data)
            try:
                result = c.con.execute(
                    f"{verb} INTO {table} ({cols}) SELECT {cols} FROM _ms_batch"
                ).fetchall()
            finally:
                c.con.unregister("_ms_batch")
        return int(result[0][0]) if result else 0

    # ------------------------------------------------------------------ runs
    def last_ok_run(self):
        return self.db.execute(
            "SELECT * FROM runs WHERE status='ok' ORDER BY id DESC LIMIT 1"
        ).fetchone()

    def begin_run(
        self, mode, engine_version, config_digest, previous_watermark, started_at=None
    ):
        with self.db:
            return self.db.execute(
                """INSERT INTO runs (mode, started_at, status, engine_version, config_digest, previous_watermark)
                VALUES (?,?,?,?,?,?) RETURNING id""",
                (
                    mode,
                    started_at or utc_now(),
                    "running",
                    engine_version,
                    config_digest,
                    previous_watermark,
                ),
            ).fetchone()[0]

    def finish_run(self, run, status, **fields):
        fields = dict(fields, finished_at=utc_now(), status=status)
        if isinstance(fields.get("detail"), (dict, list)):
            fields["detail"] = dump(fields["detail"])
        columns = ", ".join(f"{k}=?" for k in fields)
        with self.db:
            self.db.execute(
                f"UPDATE runs SET {columns} WHERE id=?", (*fields.values(), run)
            )

    def reset_derived(self):
        """Full recomputation: drop everything rebuildable from the catalog and pricing files."""
        with self.db:
            self.db.execute("DELETE FROM signals")
            self.db.execute("DELETE FROM signal_history")
            self.db.execute("DELETE FROM disagreements")
            self.db.execute("DELETE FROM series_state")
            # Changes of recovered catalog history (negative revision ids) are not rebuildable from this catalog: kept.
            self.db.execute(
                "DELETE FROM observation_changes WHERE origin='catalog' AND NOT coalesce(revision_id < 0, FALSE)"
            )

    # --------------------------------------------------------------- writes
    def add_changes(self, rows):
        """Insert detected changes; returns the number of new rows. Catalog revisions are unique: one already recorded
        is skipped and the first of duplicates in one batch wins (as with SQLite INSERT OR IGNORE)."""
        if not rows:
            return 0
        return self._insert(
            "observation_changes",
            CHANGE_COLUMNS,
            [tuple(r[c] for c in CHANGE_COLUMNS) for r in rows],
            verb="INSERT OR IGNORE",
        )

    def changes_for(self, series_key):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM observation_changes WHERE series_key=? ORDER BY period, id",
                (series_key,),
            )
        ]

    def write_series(self, state, records, history, *, from_period):
        key = state["series_key"]
        with self.db:
            self.db.execute(
                """INSERT INTO series_state (series_key, origin, source, title, profile, relevance, market,
                last_period, computed_run_id, active, meta) VALUES (?,?,?,?,?,?,?,?,?,1,?) ON CONFLICT(series_key) DO UPDATE
                SET origin=excluded.origin, source=excluded.source, title=excluded.title, profile=excluded.profile,
                relevance=excluded.relevance, market=excluded.market, last_period=excluded.last_period,
                computed_run_id=excluded.computed_run_id, active=1, meta=excluded.meta""",
                (
                    key,
                    state["origin"],
                    state["source"],
                    state["title"],
                    state["profile"],
                    state["relevance"],
                    state["market"],
                    state["last_period"],
                    state["computed_run_id"],
                    dump(state["meta"]),
                ),
            )
            if from_period is not None:
                self.db.execute(
                    "DELETE FROM signal_history WHERE series_key=? AND period>=?",
                    (key, from_period),
                )
                self._insert("signal_history", HISTORY_COLUMNS, history)
            self.db.execute("DELETE FROM signals WHERE series_key=?", (key,))
            self._insert(
                "signals",
                SIGNAL_COLUMNS,
                [
                    tuple(
                        0
                        if c == "is_latest"
                        else dump(r["record"])
                        if c == "record"
                        else r[c]
                        for c in SIGNAL_COLUMNS
                    )
                    for r in records
                ],
            )
            self.db.execute(
                "UPDATE signals SET is_latest=CAST(period=(SELECT MAX(period) FROM signals WHERE series_key=?) "
                "AS INTEGER) WHERE series_key=?",
                (key, key),
            )

    def write_series_batch(self, batches):
        """Set-based write of many evaluated series in the current transaction."""
        if not batches:
            return
        state_rows = []
        hist_deletes = []
        history_rows = []
        signal_keys = []
        signal_rows = []
        for batch in batches:
            state = batch.state
            key = state["series_key"]
            state_rows.append(
                dict(
                    series_key=key,
                    origin=state["origin"],
                    source=state["source"],
                    title=state["title"],
                    profile=state["profile"],
                    relevance=state["relevance"],
                    market=state["market"],
                    last_period=state["last_period"],
                    computed_run_id=state["computed_run_id"],
                    active=1,
                    meta=dump(state["meta"]),
                )
            )
            if batch.from_period is not None:
                hist_deletes.append(dict(series_key=key, from_period=batch.from_period))
                history_rows.extend(batch.history)
            signal_keys.append(key)
            max_period = max((r["period"] for r in batch.records), default=None)
            for r in batch.records:
                signal_rows.append(
                    tuple(
                        int(r["period"] == max_period)
                        if c == "is_latest"
                        else dump(r["record"])
                        if c == "record"
                        else r[c]
                        for c in SIGNAL_COLUMNS
                    )
                )

        states_table = pa.Table.from_pylist(state_rows)
        hist_del_table = pa.Table.from_pylist(hist_deletes) if hist_deletes else None
        with self.db:
            with self.db.connect(DATABASE, write=True) as c:
                c.con.register("_ms_states", states_table)
                if hist_del_table is not None:
                    c.con.register("_ms_hist_del", hist_del_table)
                try:
                    c.con.execute(
                        """INSERT INTO series_state (series_key, origin, source, title, profile, relevance, market,
                        last_period, computed_run_id, active, meta)
                        SELECT series_key, origin, source, title, profile, relevance, market,
                               last_period, computed_run_id, active, meta
                        FROM _ms_states
                        ON CONFLICT(series_key) DO UPDATE SET
                            origin=excluded.origin, source=excluded.source, title=excluded.title,
                            profile=excluded.profile, relevance=excluded.relevance, market=excluded.market,
                            last_period=excluded.last_period, computed_run_id=excluded.computed_run_id,
                            active=1, meta=excluded.meta"""
                    )
                    if hist_del_table is not None:
                        c.con.execute(
                            "DELETE FROM signal_history USING _ms_hist_del d "
                            "WHERE signal_history.series_key = d.series_key "
                            "AND signal_history.period >= d.from_period"
                        )
                    c.con.execute(
                        "DELETE FROM signals WHERE series_key = ANY(?::VARCHAR[])",
                        [signal_keys],
                    )
                finally:
                    if hist_del_table is not None:
                        c.con.unregister("_ms_hist_del")
                    c.con.unregister("_ms_states")
            self._insert("signal_history", HISTORY_COLUMNS, history_rows)
            self._insert("signals", SIGNAL_COLUMNS, signal_rows)

    def deactivate(self, keys):
        with self.db:
            for key in keys:
                self.db.execute(
                    "UPDATE series_state SET active=0 WHERE series_key=?", (key,)
                )
                self.db.execute(
                    "UPDATE signals SET is_latest=0 WHERE series_key=?", (key,)
                )

    def active_series(self):
        return {
            row["series_key"]: json.loads(row["meta"])
            for row in self.db.execute(
                "SELECT series_key, meta FROM series_state WHERE active=1"
            )
        }

    def update_revision_scores(self, rows):
        if not rows:
            return
        data = pa.Table.from_pylist(rows)
        with self.db.connect(DATABASE, write=True) as db:
            db.con.register("_ms_revision_scores", data)
            try:
                db.con.execute("""UPDATE observation_changes AS c
                    SET revision_sigma=s.sigma, material=s.material
                    FROM _ms_revision_scores AS s
                    WHERE c.revision_id=s.id
                    AND (c.revision_sigma IS DISTINCT FROM s.sigma OR c.material<>s.material)""")
            finally:
                db.con.unregister("_ms_revision_scores")

    def flagged_disagreements(self):
        return self.db.execute(
            "SELECT COUNT(*) FROM disagreements WHERE flagged=1"
        ).fetchone()[0]

    def disagreement_groups(self, removed_keys):
        if not removed_keys:
            return set()
        return {
            row["group_key"]
            for row in self.db.execute("SELECT group_key, record FROM disagreements")
            if any(
                member["series_key"] in removed_keys
                for member in json.loads(row["record"])["members"]
            )
        }

    def replace_disagreements(self, run, records, group_keys=None):
        # INSERT OR REPLACE of the SQLite store: an existing id is replaced, the last record of a repeated id wins.
        latest = {
            r["id"]: (
                r["id"],
                run,
                r["group_key"],
                r["period"],
                int(r["flagged"]),
                r["score"],
                dump(r),
            )
            for r in records
        }
        with self.db:
            if group_keys is None:
                self.db.execute("DELETE FROM disagreements")
            elif group_keys:
                self.db.execute(
                    "DELETE FROM disagreements WHERE group_key IN (SELECT unnest(?))",
                    (group_keys,),
                )
            if latest:
                self.db.execute(
                    "DELETE FROM disagreements WHERE id IN (SELECT unnest(?))",
                    (list(latest),),
                )
            self._insert("disagreements", DISAGREEMENT_COLUMNS, list(latest.values()))

    def history_periods(self, key):
        return {
            row[0]
            for row in self.db.execute(
                "SELECT period FROM signal_history WHERE series_key=?", (key,)
            )
        }

    def external_points(self, keys):
        points = {key: {} for key in keys}
        if points:
            for row in self.db.execute(
                "SELECT series_key, period, value FROM external_points "
                "WHERE series_key = ANY(?::VARCHAR[])",
                [list(points)],
            ):
                points[row["series_key"]][row["period"]] = row["value"]
        return points

    def save_external_points(self, key, points, now):
        """Insert new periods; update value/updated_at only where the value changed (NULL vs value is a change)."""
        rows = {p.period: p.value for p in points}
        if not rows:
            return
        with self.db.connect(DATABASE, write=True) as c:
            c.con.execute(
                """INSERT INTO external_points (series_key, period, value, first_seen_at, updated_at)
                SELECT ?, b.period, b.value, ?, ? FROM (SELECT unnest(?) AS period, unnest(?::DOUBLE[]) AS value) b
                ON CONFLICT (series_key, period) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                WHERE external_points.value IS DISTINCT FROM excluded.value""",
                [key, now, now, list(rows), list(rows.values())],
            )
