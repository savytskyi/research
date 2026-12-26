"""Signal history: one row per live evaluation, one row per signal state, and the exact inputs used.

Database: research.duckdb, DuckDB schema ``trading_signals`` (storage/schema/research/trading_signals/0001_history.sql;
formerly data/trading_signals/history.sqlite3). TRADING_SIGNALS_DB, a former SQLite path, selects the application root
whose research.duckdb is used (``legacy_root``); the SQLite file itself is never opened. Every evaluation stores the
registry it ran with (by digest), the gzip-compressed metric snapshot (values, observation periods, publication
instants, source vintages) and the previous states it started from, so any stored evaluation can be recomputed and
compared (``reproduce``).

History is written forward only, by live evaluations. There is no backfill: a replay (``as_of``) evaluation is never
stored, because the stores it reads mostly hold current-vintage values, and recording them under an earlier date would
claim that revised data was available at the time.

An evaluation whose registry, snapshot and results equal the previous one is not stored again; the previous row's
``last_confirmed_at`` moves forward instead.
"""

import gzip
import json
import os
from pathlib import Path

import backend.storage as storage

from .engine import canonical, sha

DATABASE = "research"
SCHEMA = "trading_signals"  # DuckDB schema in research.duckdb
LEGACY = "data/trading_signals/history.sqlite3"


def legacy_root(path, legacy):
    """Application root named by a former SQLite path.

    ``<root>/<legacy>`` (the old default file, e.g. ``<root>/data/trading_signals/history.sqlite3``) -> ``<root>``;
    any other path is taken as a self-contained storage root in its directory (``/tmp/x/h.sqlite3`` -> ``/tmp/x``,
    whose databases are then ``/tmp/x/data/db/*.duckdb``). The file itself is never opened.
    """
    path = Path(path).expanduser().absolute()
    parts = Path(legacy).parts
    if len(path.parts) > len(parts) and path.parts[-len(parts) :] == parts:
        return path.parents[len(parts) - 1]
    return path.parent


def resolve_root(root, path, env, legacy):
    """(application root, legacy path or None): explicit ``path``, else the ``env`` override, else ``root``."""
    path = path or os.environ.get(env) or None
    return (legacy_root(path, legacy), Path(path)) if path else (Path(root), None)


def rows(cur):
    """All rows of a DuckDB result as dicts (DuckDB has no sqlite3.Row)."""
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def dataset_read(root, dataset):
    """Read connection on the database holding ``dataset`` (routed by config/storage.json), e.g. ``energy.catalog``
    (series, observation_revisions, sync_runs) or ``events`` (events, event_metrics, expectation_entries)."""
    st = storage.for_root(root)
    return st.read(st.route(dataset))


def default_path(root):
    """The former SQLite location (or TRADING_SIGNALS_DB); only used to pick the root, never opened."""
    return Path(os.environ.get("TRADING_SIGNALS_DB") or Path(root) / LEGACY)


class Store:
    """Live signal history in research.duckdb.

    No connection is held: every read and every ``record`` opens a short connection through the storage layer, so
    ``close`` is a no-op kept for callers. ``readonly`` raises FileNotFoundError when the research database does not
    exist yet (a reader never creates it).
    """

    def __init__(self, root, path=None, readonly=False):
        self.root, self.legacy_path = resolve_root(
            root, path, "TRADING_SIGNALS_DB", LEGACY
        )
        self.storage = storage.for_root(self.root)
        self.path = self.storage.database(DATABASE).path
        if readonly and not self.path.exists():
            raise FileNotFoundError(
                f"{self.path} not found; run python -m backend.analytics.trading_signals.sync"
            )

    def close(self):
        pass

    def _query(self, sql, args=()):
        with self.storage.read(DATABASE) as con:
            return rows(con.execute(sql, list(args)))

    def _one(self, sql, args=()):
        found = self._query(sql, args)
        return found[0] if found else None

    # Reads ---------------------------------------------------------------------------------------------------------
    def latest(self):
        return self._one(f"SELECT * FROM {SCHEMA}.evaluations ORDER BY id DESC LIMIT 1")

    def evaluation(self, eid):
        return self._one(f"SELECT * FROM {SCHEMA}.evaluations WHERE id=?", (int(eid),))

    def states(self, eid):
        return [
            json.loads(r["record"])
            for r in self._query(
                f"SELECT record FROM {SCHEMA}.signal_states WHERE evaluation_id=? ORDER BY position",
                (int(eid),),
            )
        ]

    def previous_states(self):
        """{signal id: lifecycle fields} from the newest evaluation: the starting point of the next one."""
        found = self._query(
            f"SELECT signal_id, state, activated_at, active_since FROM {SCHEMA}.signal_states "
            f"WHERE evaluation_id = (SELECT max(id) FROM {SCHEMA}.evaluations) ORDER BY position"
        )
        return {
            r["signal_id"]: dict(
                state=r["state"],
                activated_at=r["activated_at"],
                active_since=r["active_since"],
            )
            for r in found
        }

    def registry(self, digest):
        row = self._one(
            f"SELECT registry FROM {SCHEMA}.registries WHERE digest=?", (digest,)
        )
        return json.loads(row["registry"]) if row else None

    def snapshot(self, row):
        return json.loads(gzip.decompress(row["snapshot"]))

    def captured_snapshots(self, start, end):
        """Live observations in capture order, bounded by UTC timestamps."""
        return self._query(
            f"SELECT id, captured_at, snapshot FROM {SCHEMA}.evaluations "
            "WHERE mode='live' AND captured_at>=? AND captured_at<? ORDER BY captured_at, id",
            (start, end),
        )

    def span(self):
        """(first evaluated_at, last evaluated_at, number of stored evaluations)."""
        row = self._one(
            f"SELECT min(evaluated_at) AS first, max(evaluated_at) AS last, count(*) AS n "
            f"FROM {SCHEMA}.evaluations"
        )
        return row["first"], row["last"], row["n"]

    def transitions(self, since, kinds=None, signal=None, limit=200):
        clauses, args = ["e.evaluated_at >= ?", "s.transition IS NOT NULL"], [since]
        if kinds:
            clauses.append(f"s.transition IN ({','.join('?' * len(kinds))})")
            args += list(kinds)
        if signal:
            clauses.append("s.signal_id = ?")
            args.append(signal)
        return self._query(
            "SELECT s.signal_id, s.state, s.previous_state, s.transition, s.classification, s.strength, "
            "s.observed_through, e.id AS evaluation_id, e.evaluated_at "
            f"FROM {SCHEMA}.signal_states s JOIN {SCHEMA}.evaluations e ON e.id = s.evaluation_id "
            f"WHERE {' AND '.join(clauses)} ORDER BY e.id DESC, s.signal_id LIMIT ?",
            args + [int(limit)],
        )

    def entry_transitions(self, limit):
        """Newest entry transitions with the preceding decided state for episode counting."""
        return self._query(
            "WITH history AS ("
            "SELECT signal_id, evaluation_id, state, transition, "
            "lag(nullif(state, 'unknown') IGNORE NULLS) OVER "
            "(PARTITION BY signal_id ORDER BY evaluation_id) AS previous_decided_state "
            f"FROM {SCHEMA}.signal_states"
            ") SELECT h.*, e.evaluated_at, e.registry_digest "
            f"FROM history h JOIN {SCHEMA}.evaluations e ON e.id = h.evaluation_id "
            "WHERE h.transition IN ('triggered', 'confirmed', 'candidate') "
            "ORDER BY h.evaluation_id DESC, h.signal_id LIMIT ?",
            (limit,),
        )

    def history(self, signal, limit=100):
        found = self._query(
            "SELECT s.state, s.previous_state, s.transition, s.strength, s.confidence, s.observed_through, "
            "s.activated_at, s.active_since, e.id AS evaluation_id, e.evaluated_at, e.last_confirmed_at, "
            f"e.registry_digest, e.providers FROM {SCHEMA}.signal_states s "
            f"JOIN {SCHEMA}.evaluations e ON e.id = s.evaluation_id "
            "WHERE s.signal_id = ? ORDER BY e.id DESC LIMIT ?",
            (signal, int(limit)),
        )
        for item in found:
            item["providers"] = {
                k: v.get("vintage") for k, v in json.loads(item["providers"]).items()
            }
        return found

    def evaluations(self, limit=50):
        found = self._query(
            "SELECT id, evaluated_at, last_confirmed_at, captured_at, engine_version, registry_digest, snapshot_digest, "
            f"result_digest, summary, providers FROM {SCHEMA}.evaluations ORDER BY id DESC LIMIT ?",
            (int(limit),),
        )
        for item in found:
            item["summary"] = json.loads(item["summary"])["counts"]
            item["providers"] = {
                k: dict(status=v.get("status"), vintage=v.get("vintage"))
                for k, v in json.loads(item["providers"]).items()
            }
        return found

    # Writes --------------------------------------------------------------------------------------------------------
    def record(self, cfg, registry_digest, snapshot, previous, evaluation):
        """Store a live evaluation in one transaction; returns (evaluation id, stored: bool)."""
        if snapshot.get("mode") != "live" or evaluation.get("mode") != "live":
            raise ValueError(
                "only live evaluations are stored; replays would back-date current-vintage data"
            )
        snapshot_digest = sha(snapshot["metrics"])
        with self.storage.write(DATABASE) as con:
            found = rows(
                con.execute(
                    f"SELECT id, registry_digest, snapshot_digest, result_digest "
                    f"FROM {SCHEMA}.evaluations ORDER BY id DESC LIMIT 1"
                )
            )
            latest = found[0] if found else None
            if (
                latest
                and latest["registry_digest"] == registry_digest
                and latest["snapshot_digest"] == snapshot_digest
                and latest["result_digest"] == evaluation["result_digest"]
            ):
                con.execute(
                    f"UPDATE {SCHEMA}.evaluations SET last_confirmed_at=? WHERE id=?",
                    [evaluation["evaluated_at"], latest["id"]],
                )
                return latest["id"], False
            con.execute(
                f"INSERT OR IGNORE INTO {SCHEMA}.registries (digest, engine_version, registry, first_used_at) "
                "VALUES (?,?,?,?)",
                [
                    registry_digest,
                    evaluation["engine_version"],
                    canonical(cfg),
                    evaluation["evaluated_at"],
                ],
            )
            eid = con.execute(
                f"INSERT INTO {SCHEMA}.evaluations (evaluated_at, last_confirmed_at, captured_at, mode, engine_version, "
                "registry_digest, snapshot_digest, result_digest, snapshot, previous, providers, summary) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
                [
                    evaluation["evaluated_at"],
                    evaluation["evaluated_at"],
                    snapshot["captured_at"],
                    "live",
                    evaluation["engine_version"],
                    registry_digest,
                    snapshot_digest,
                    evaluation["result_digest"],
                    gzip.compress(canonical(snapshot).encode()),
                    canonical(previous),
                    canonical(snapshot["providers"]),
                    canonical(evaluation["summary"]),
                ],
            ).fetchall()[0][0]
            states = [
                (
                    eid,
                    r["id"],
                    i,
                    r["state"],
                    r["previous_state"],
                    r["transition"],
                    r["classification"],
                    r["strength"],
                    (r["confidence"] or {}).get("score"),
                    r["activated_at"],
                    r["active_since"],
                    r["observed_through"],
                    canonical(r),
                )
                for i, r in enumerate(evaluation["results"])
            ]
            if states:
                con.executemany(
                    f"INSERT INTO {SCHEMA}.signal_states (evaluation_id, signal_id, position, state, previous_state, "
                    "transition, classification, strength, confidence, activated_at, active_since, observed_through, "
                    "record) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    states,
                )
        return eid, True
