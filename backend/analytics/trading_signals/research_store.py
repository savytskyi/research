"""Research database: reconstructed historical evaluations, kept apart from the live signal history.

Database: research.duckdb, DuckDB schema ``signal_research`` (storage/schema/research/trading_signals/0002_research.sql;
formerly data/trading_signals/research.sqlite3). TRADING_SIGNALS_RESEARCH_DB, a former SQLite path, selects the
application root whose research.duckdb is used (``store.legacy_root``); the SQLite file is never opened. The live
history (trading_signals/store.py, schema ``trading_signals``) only accepts live evaluations; reconstructed states
never enter it, and nothing here is read by the Signal Monitor or Market Pulse.

  runs          one row per research build: registry digest, engine version, range, parameters, status
  daily_states  state and strength of every rule on every research day
  snapshots     the reconstructed snapshot, previous states and result digest of every day with an onset, so any
                event can be recomputed with engine.evaluate and compared (``reproduce``)
  events        the full engine record of each rule on its onset days
  artifacts     the analysis (feasibility, outcomes, ranking) as gzip JSON

Only the newest ``KEEP_RUNS`` runs keep their daily states, snapshots and events.

No connection is held between operations. ``write_day`` buffers rows in memory; ``commit`` (and ``finish``) writes
them in one bounded transaction per ``FLUSH_DAYS`` days, as the SQLite version committed them at ``commit``.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import gzip
import json
import os
from pathlib import Path

import pyarrow as pa
import backend.storage as storage
from backend.common.file_lock import try_lock

from .engine import canonical
from .store import resolve_root, rows

RESEARCH_VERSION = "signal_research_v10"
KEEP_RUNS = 2
DATABASE = "research"
SCHEMA = "signal_research"  # DuckDB schema in research.duckdb
LEGACY = "data/trading_signals/research.sqlite3"
FLUSH_DAYS = 500


def obsolete_reason(params):
    if params.get("provenance") == "strict" and params.get("research_version") in (
        None,
        "signal_research_v1",
        "signal_research_v2",
    ):
        return "Obsolete inventory methodology. The first eligible WPSR edition may be missing."
    if params.get("research_version") in (
        None,
        "signal_research_v1",
        "signal_research_v2",
        "signal_research_v3",
    ):
        return "Obsolete STEO replay methodology. Corrected editions may have replaced or hidden eligible releases."
    if params.get("research_version") == "signal_research_v4":
        return "Obsolete STEO balance methodology. Reported signals may include forecast or misdated observations."
    if params.get("research_version") == "signal_research_v5":
        return "Obsolete catalog availability methodology. Rebuild to check when inventory revisions became eligible."
    if params.get("research_version") == "signal_research_v6":
        return "Obsolete STEO flow unit methodology. Rebuild historical runs to verify supply, demand and balance signals."
    if params.get("research_version") == "signal_research_v7":
        return "Obsolete STEO conflict methodology. Rebuild runs that used OECD inventory during recorded edition conflicts."
    if (
        params.get("research_version") == "signal_research_v8"
        and params.get("provenance") == "strict"
    ):
        return "Obsolete strict replay. Rebuild to verify individual metric timestamps and outcome cutoffs."
    if params.get("research_version") == "signal_research_v8":
        return "Obsolete evaluation boundaries. Rebuild to exclude outcomes crossing the evaluation period."
    if params.get("research_version") == "signal_research_v9":
        return "Obsolete COT replay. Rebuild with verified catalog revisions and calendar weeks."
    if params.get("research_version") != RESEARCH_VERSION:
        return "Unknown research methodology. Rebuild with the current version."
    return None


def default_path(root):
    """The former SQLite location (or TRADING_SIGNALS_RESEARCH_DB); only used to pick the root, never opened."""
    return Path(os.environ.get("TRADING_SIGNALS_RESEARCH_DB") or Path(root) / LEGACY)


def _gz(obj):
    return gzip.compress(canonical(obj).encode())


def _ungz(blob):
    return json.loads(gzip.decompress(blob))


class ResearchStore:
    def __init__(self, root, path=None, readonly=False):
        self.root, self.legacy_path = resolve_root(
            root, path, "TRADING_SIGNALS_RESEARCH_DB", LEGACY
        )
        self.storage = storage.for_root(self.root)
        self.path = self.storage.database(DATABASE).path
        if readonly and not self.path.exists():
            raise FileNotFoundError(
                f"{self.path} not found; run python -m backend.analytics.trading_signals.research build"
            )
        self._pending = dict(daily_states=[], snapshots=[], events=[])
        self._pending_days = 0

    @property
    def publication_lock(self):
        return self.root / "state" / "signal_research.lock"

    @contextmanager
    def publisher(self):
        with try_lock(self.publication_lock, blocking=False) as acquired:
            if not acquired:
                raise RuntimeError("signal research publication is already running")
            self._recover_interrupted()
            yield

    def recover_interrupted(self):
        """Reconcile an abandoned publication if its writer no longer owns the lock."""
        with try_lock(self.publication_lock, blocking=False) as acquired:
            if acquired:
                self._recover_interrupted()

    def _recover_interrupted(self):
        if not self.path.exists():
            return
        if not self.has_running():
            return
        with self.storage.write(DATABASE) as con:
            self._fail_runs(
                con,
                "status='running'",
                [],
                datetime.now(timezone.utc).isoformat(),
                "Publication interrupted before completion",
            )

    def publishing(self):
        """Check the writer's lock without creating a file from a read request."""
        try:
            with self.publication_lock.open("rb") as handle:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except FileNotFoundError:
            return False
        except BlockingIOError:
            return True
        return False

    def close(self):
        """Discards rows not committed (as closing an uncommitted SQLite connection did)."""
        self._discard()

    def _discard(self):
        self._pending = dict(daily_states=[], snapshots=[], events=[])
        self._pending_days = 0

    def _query(self, sql, args=()):
        with self.storage.read(DATABASE) as con:
            return rows(con.execute(sql, list(args)))

    def _one(self, sql, args=()):
        found = self._query(sql, args)
        return found[0] if found else None

    # Writes --------------------------------------------------------------------------------------------------------
    def start(self, cfg, digest, engine_version, start, end, params, created_at):
        with self.storage.write(DATABASE) as con:
            con.execute(
                f"INSERT OR IGNORE INTO {SCHEMA}.registries (digest, registry) VALUES (?, ?)",
                [digest, canonical(cfg)],
            )
            return con.execute(
                f"INSERT INTO {SCHEMA}.runs (created_at, mode, engine_version, registry_digest, start_day, end_day, status, "
                "params) VALUES (?, 'research', ?, ?, ?, ?, 'running', ?) RETURNING id",
                [created_at, engine_version, digest, start, end, canonical(params)],
            ).fetchall()[0][0]

    def write_day(self, run_id, day, snapshot, previous, result, onset_ids):
        self._pending["daily_states"] += [
            (run_id, r["id"], day, r["state"], r["strength"]) for r in result["results"]
        ]
        if onset_ids:
            self._pending["snapshots"].append(
                (
                    run_id,
                    day,
                    result["evaluated_at"],
                    result["result_digest"],
                    _gz(snapshot),
                    canonical(previous),
                )
            )
            self._pending["events"] += [
                (run_id, r["id"], day, r["state"], r["transition"], _gz(r))
                for r in result["results"]
                if r["id"] in onset_ids
            ]
        self._pending_days += 1
        if self._pending_days >= FLUSH_DAYS:
            self.commit()

    _SCHEMAS = dict(
        daily_states=[
            ("run_id", "int64"),
            ("signal_id", "string"),
            ("day", "string"),
            ("state", "string"),
            ("strength", "float64"),
        ],
        snapshots=[
            ("run_id", "int64"),
            ("day", "string"),
            ("evaluated_at", "string"),
            ("result_digest", "string"),
            ("snapshot", "binary"),
            ("previous", "string"),
        ],
        events=[
            ("run_id", "int64"),
            ("signal_id", "string"),
            ("day", "string"),
            ("state", "string"),
            ("transition", "string"),
            ("record", "binary"),
        ],
    )

    def _flush(self, con):
        """Insert the buffered rows (Arrow keeps NULL strength NULL and NaN NaN)."""
        for table, items in self._pending.items():
            if not items:
                continue
            fields = self._SCHEMAS[table]
            names = [name for name, _ in fields]
            data = pa.Table.from_arrays(
                [
                    pa.array([row[i] for row in items], type=getattr(pa, kind)())
                    for i, (_, kind) in enumerate(fields)
                ],
                names=names,
            )
            view = f"_research_{table}"
            con.register(view, data)
            try:
                con.execute(
                    f"INSERT INTO {SCHEMA}.{table} ({', '.join(names)}) SELECT {', '.join(names)} FROM {view}"
                )
            finally:
                con.unregister(view)
        self._discard()

    def commit(self):
        if self._pending_days or any(self._pending.values()):
            with self.storage.write(DATABASE) as con:
                self._flush(con)

    def finish(self, run_id, finished_at, summary, artifacts):
        with self.storage.write(DATABASE) as con:
            self._flush(con)
            for name, body in artifacts.items():
                con.execute(
                    f"INSERT OR REPLACE INTO {SCHEMA}.artifacts VALUES (?, ?, ?)",
                    [run_id, name, _gz(body)],
                )
            con.execute(
                f"UPDATE {SCHEMA}.runs SET status='ok', finished_at=?, summary=? WHERE id=?",
                [finished_at, canonical(summary), run_id],
            )
            old = [
                r[0]
                for r in con.execute(
                    f"SELECT id FROM {SCHEMA}.runs WHERE status='ok' ORDER BY id DESC"
                ).fetchall()
            ]
            for rid in old[KEEP_RUNS:]:
                for table in ("daily_states", "snapshots", "events"):
                    con.execute(f"DELETE FROM {SCHEMA}.{table} WHERE run_id=?", [rid])

    def replace_artifacts(self, run_id, artifacts, params):
        """A re-analysis of a stored run: new analysis artifacts and parameters, same states, snapshots and events."""
        with self.storage.write(DATABASE) as con:
            for name, body in artifacts.items():
                con.execute(
                    f"INSERT OR REPLACE INTO {SCHEMA}.artifacts VALUES (?, ?, ?)",
                    [run_id, name, _gz(body)],
                )
            con.execute(
                f"UPDATE {SCHEMA}.runs SET params=? WHERE id=?",
                [canonical(params), run_id],
            )

    def fail(self, run_id, finished_at, error):
        self._discard()
        with self.storage.write(DATABASE) as con:
            self._fail_runs(
                con, "id=? AND status='running'", [run_id], finished_at, error
            )

    @staticmethod
    def _fail_runs(con, predicate, args, finished_at, error):
        for table in ("daily_states", "snapshots", "events", "artifacts"):
            con.execute(
                f"DELETE FROM {SCHEMA}.{table} WHERE run_id IN "
                f"(SELECT id FROM {SCHEMA}.runs WHERE {predicate})",
                args,
            )
        con.execute(
            f"UPDATE {SCHEMA}.runs SET status='error', finished_at=?, summary=? WHERE {predicate}",
            [finished_at, canonical(dict(error=error)), *args],
        )

    # Reads ---------------------------------------------------------------------------------------------------------
    def latest(self, *, include_unpublished=False):
        if include_unpublished:
            return self._one(
                f"SELECT * FROM {SCHEMA}.runs ORDER BY (status = 'ok') DESC, id DESC LIMIT 1"
            )
        return self._one(
            f"SELECT * FROM {SCHEMA}.runs WHERE status='ok' ORDER BY id DESC LIMIT 1"
        )

    def has_running(self):
        return bool(
            self._one(f"SELECT id FROM {SCHEMA}.runs WHERE status='running' LIMIT 1")
        )

    def runs(self, limit=20):
        return self._query(
            f"SELECT id, created_at, finished_at, engine_version, registry_digest, start_day, end_day, status "
            f"FROM {SCHEMA}.runs ORDER BY id DESC LIMIT ?",
            (int(limit),),
        )

    def artifact(self, run_id, name):
        row = self._one(
            f"SELECT body FROM {SCHEMA}.artifacts WHERE run_id=? AND name=?",
            (run_id, name),
        )
        return _ungz(row["body"]) if row else None

    def registry(self, digest):
        row = self._one(
            f"SELECT registry FROM {SCHEMA}.registries WHERE digest=?", (digest,)
        )
        return json.loads(row["registry"]) if row else None

    def states(self, run_id, signal_id, since=None, until=None):
        clauses, args = ["run_id=?", "signal_id=?"], [run_id, signal_id]
        if since:
            clauses.append("day >= ?")
            args.append(since)
        if until:
            clauses.append("day <= ?")
            args.append(until)
        return self._query(
            f"SELECT day, state, strength FROM {SCHEMA}.daily_states WHERE {' AND '.join(clauses)} "
            "ORDER BY day",
            args,
        )

    def event(self, run_id, signal_id, day):
        row = self._one(
            f"SELECT * FROM {SCHEMA}.events WHERE run_id=? AND signal_id=? AND day=?",
            (run_id, signal_id, day),
        )
        return dict(row, record=_ungz(row["record"])) if row else None

    def snapshot(self, run_id, day):
        row = self._one(
            f"SELECT * FROM {SCHEMA}.snapshots WHERE run_id=? AND day=?", (run_id, day)
        )
        return (
            dict(
                row,
                snapshot=_ungz(row["snapshot"]),
                previous=json.loads(row["previous"]),
            )
            if row
            else None
        )
