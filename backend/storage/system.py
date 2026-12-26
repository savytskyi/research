"""Operational state in system.sqlite: sync runs, per-source status and scheduler job history.

There are no atomic transactions across database files. The rule that keeps them consistent:

1. observations and their ingest checkpoint commit together in the *domain* database (storage.ingest);
2. ``system.sqlite`` is written before (``start_run``) and after (``finish_run``) that commit and is advisory;
3. after a crash, ``reconcile`` marks runs whose process is gone as ``interrupted`` and copies every domain
   checkpoint into ``source_status`` — the checkpoint, not the run log, is the truth about progress.

So a crash between (1) and (2) can leave a run "running" or a status stale, never data without its checkpoint.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import socket
import uuid

from backend.common.common import LOGS, utc_now

SYSTEM = "system"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_run_id():
    return uuid.uuid4().hex


def start_run(
    storage,
    source,
    dataset,
    database_name=None,
    mode="incremental",
    rows_before=None,
    run_id=None,
):
    run_id = run_id or new_run_id()
    with storage.write(SYSTEM) as con:
        con.execute(
            "INSERT INTO sync_runs (run_id, source, dataset, database_name, mode, status, started_at, "
            "rows_before, pid, host) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                source,
                dataset,
                database_name,
                mode,
                "running",
                now(),
                rows_before,
                os.getpid(),
                socket.gethostname(),
            ),
        )
        _status(con, source, dataset, database_name, attempt=True)
    return run_id


def finish_run(
    storage,
    run_id,
    status,
    new_rows=0,
    revised_rows=0,
    rows_after=None,
    batches=0,
    note=None,
    error=None,
):
    if status not in ("success", "partial", "failed", "skipped"):
        raise ValueError(f"invalid final status {status!r}")
    with storage.write(SYSTEM) as con:
        row = con.execute(
            "SELECT source, dataset, database_name FROM sync_runs WHERE run_id = ?",
            (run_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown run {run_id}")
        con.execute(
            "UPDATE sync_runs SET status = ?, finished_at = ?, new_rows = ?, revised_rows = ?, rows_after = ?, "
            "batches = ?, note = ?, error = ? WHERE run_id = ?",
            (
                status,
                now(),
                int(new_rows),
                int(revised_rows),
                rows_after,
                int(batches),
                note,
                (str(error)[:4000] if error else None),
                run_id,
            ),
        )
        _status(
            con,
            row["source"],
            row["dataset"],
            row["database_name"],
            result=status,
            error=error,
        )


def _status(
    con, source, dataset, database_name, attempt=False, result=None, error=None
):
    t = now()
    con.execute(
        "INSERT INTO source_status (source, dataset, database_name, updated_at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (source, dataset) DO NOTHING",
        (source, dataset, database_name, t),
    )
    if attempt:
        con.execute(
            "UPDATE source_status SET last_attempt_at = ?, updated_at = ? WHERE source = ? AND dataset = ?",
            (t, t, source, dataset),
        )
    if result in ("success", "partial"):
        con.execute(
            "UPDATE source_status SET last_success_at = ?, last_status = ?, last_error = ?, "
            "consecutive_failures = 0, updated_at = ? WHERE source = ? AND dataset = ?",
            (t, result, (str(error)[:4000] if error else None), t, source, dataset),
        )
    elif result in ("failed", "interrupted"):
        con.execute(
            "UPDATE source_status SET last_status = ?, last_error = ?, "
            "consecutive_failures = consecutive_failures + 1, updated_at = ? WHERE source = ? AND dataset = ?",
            (result, (str(error)[:4000] if error else None), t, source, dataset),
        )
    elif result == "skipped":
        con.execute(
            "UPDATE source_status SET last_status = ?, updated_at = ? WHERE source = ? AND dataset = ?",
            (result, t, source, dataset),
        )


def record_outcome(con, source, dataset, outcome, error=None, database_name=None):
    """Update source_status inside the caller's system.sqlite transaction (outcome None = attempt only)."""
    _status(
        con, source, dataset, database_name, attempt=True, result=outcome, error=error
    )


@contextmanager
def tracked_run(storage, source, dataset, mode="incremental"):
    """``with tracked_run(st, 'cftc', 'cftc.disaggregated') as run: ...`` — records success or failure.

    ``run`` is a dict: set ``run['new_rows']``/``['revised_rows']``/``['batches']``/``['note']``/``['status']``.
    """
    database_name = storage.route(dataset)
    run = {
        "run_id": start_run(storage, source, dataset, database_name, mode),
        "new_rows": 0,
        "revised_rows": 0,
        "batches": 0,
        "note": None,
        "status": "success",
    }
    try:
        yield run
    except BaseException as exc:
        finish_run(
            storage,
            run["run_id"],
            "failed",
            run["new_rows"],
            run["revised_rows"],
            batches=run["batches"],
            note=run["note"],
            error=f"{type(exc).__name__}: {exc}",
        )
        raise
    finish_run(
        storage,
        run["run_id"],
        run["status"],
        run["new_rows"],
        run["revised_rows"],
        batches=run["batches"],
        note=run["note"],
    )


def _alive(pid, host):
    if host and host != socket.gethostname():
        return True  # cannot tell; leave other hosts' runs alone
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, TypeError, ValueError):
        return True
    return True


def reconcile(storage, databases=None):
    """Repair operational state after interruptions; returns a summary. Safe to run at any time."""
    from . import ingest

    summary = {"interrupted_runs": [], "checkpoints": 0, "unavailable": {}}
    with storage.write(SYSTEM) as con:
        for row in con.execute(
            "SELECT run_id, source, dataset, database_name, pid, host FROM sync_runs "
            "WHERE status = 'running'"
        ).fetchall():
            if row["pid"] == os.getpid() or _alive(row["pid"], row["host"]):
                continue
            con.execute(
                "UPDATE sync_runs SET status = 'interrupted', finished_at = ?, "
                "error = coalesce(error, 'process ended before the run finished') WHERE run_id = ?",
                (now(), row["run_id"]),
            )
            _status(
                con,
                row["source"],
                row["dataset"],
                row["database_name"],
                result="interrupted",
                error="process ended before the run finished",
            )
            summary["interrupted_runs"].append(row["run_id"])
    names = databases or [
        n for n, d in storage.databases.items() if d.engine == "duckdb"
    ]
    found = []
    for name in names:
        db = storage.database(name)
        if not db.path.exists():
            continue
        try:
            with db.read() as dcon:
                found += [(name, c) for c in ingest.checkpoints(dcon)]
        except (
            Exception
        ) as exc:  # a busy or broken database must not stop reconciling the others
            summary["unavailable"][name] = f"{type(exc).__name__}: {exc}"
    with storage.write(SYSTEM) as con:
        for name, cp in found:
            source = (
                cp.dataset.split(".")[0]
                if not cp.dataset.startswith(("clean.", "derived."))
                else cp.dataset.split(".")[1]
            )
            dataset = cp.dataset if not cp.scope else f"{cp.dataset}#{cp.scope}"
            con.execute(
                "INSERT INTO source_status (source, dataset, database_name, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (source, dataset) DO NOTHING",
                (source, dataset, name, now()),
            )
            con.execute(
                "UPDATE source_status SET database_name = ?, rows_committed = ?, checkpoint = ?, "
                "checkpoint_at = ?, updated_at = ? WHERE source = ? AND dataset = ?",
                (
                    name,
                    cp.rows_committed,
                    json.dumps(cp.cursor, default=str),
                    str(cp.updated_at),
                    now(),
                    source,
                    dataset,
                ),
            )
            summary["checkpoints"] += 1
    return summary


def source_status(storage):
    with storage.read(SYSTEM) as con:
        return [
            dict(r)
            for r in con.execute(
                "SELECT * FROM source_status ORDER BY source, dataset"
            ).fetchall()
        ]


def recent_runs(storage, limit=100, source=None):
    with storage.read(SYSTEM) as con:
        sql = (
            "SELECT * FROM sync_runs"
            + (" WHERE source = ?" if source else "")
            + " ORDER BY started_at DESC LIMIT ?"
        )
        return [
            dict(r)
            for r in con.execute(
                sql, ((source, limit) if source else (limit,))
            ).fetchall()
        ]


def run_log(storage, sources=(), datasets_=()):
    """Query collector run_log rows from system.sqlite with optional source/dataset filters."""
    if not storage.database(SYSTEM).path.exists():
        return []
    where, params = [], []
    if sources:
        where.append("source IN (" + ", ".join("?" * len(sources)) + ")")
        params += list(sources)
    if datasets_:
        where.append("dataset IN (" + ", ".join("?" * len(datasets_)) + ")")
        params += list(datasets_)
    sql = (
        "SELECT "
        + ", ".join(RUN_LOG_COLUMNS)
        + " FROM run_log"
        + (" WHERE " + " AND ".join(where) if where else "")
    )
    with storage.read(SYSTEM) as con:
        return [
            dict(zip(RUN_LOG_COLUMNS, row))
            for row in con.execute(sql + " ORDER BY id", params).fetchall()
        ]


def record_job(
    storage,
    job,
    status,
    started_at,
    finished_at=None,
    tier=None,
    exit_code=None,
    detail=None,
):
    with storage.write(SYSTEM) as con:
        con.execute(
            "INSERT INTO job_history (job, tier, started_at, finished_at, status, exit_code, detail) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                job,
                tier,
                started_at,
                finished_at,
                status,
                exit_code,
                json.dumps(detail, default=str)
                if isinstance(detail, (dict, list))
                else detail,
            ),
        )


def append_run_log(
    source,
    dataset,
    status,
    rows_before=0,
    rows_after=0,
    new_rows=0,
    revised_rows=0,
    note="",
):
    """Record one collector dataset update in system.sqlite: table run_log (formerly logs/sync_runs.csv) and, in the
    same transaction, the per-source status (last attempt/success/error, consecutive failures)."""
    from backend.storage import for_root

    outcome = RUN_LOG_OUTCOMES.get(str(status).lower())
    with for_root(LOGS.parent).write("system") as con:
        con.execute(
            "INSERT INTO run_log (synced_at_utc, source, dataset, status, rows_before, rows_after, new_rows, "
            "revised_rows, note, run_id, step) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                utc_now(),
                source,
                dataset,
                status,
                int(rows_before or 0),
                int(rows_after or 0),
                int(new_rows or 0),
                int(revised_rows or 0),
                "" if note is None else str(note),
                os.environ.get("SR_RUN_ID") or None,
                os.environ.get("SR_STEP") or None,
            ),
        )
        record_outcome(
            con,
            str(source),
            str(dataset),
            outcome,
            error=(note or status) if outcome == "failed" else None,
        )


# Unknown log statuses count as attempts only.
RUN_LOG_OUTCOMES = {
    "ok": "success",
    "success": "success",
    "partial": "partial",
    "error": "failed",
    "failed": "failed",
    "deferred": "skipped",
    "skipped": "skipped",
}


RUN_LOG_COLUMNS = [
    "synced_at_utc",
    "source",
    "dataset",
    "status",
    "rows_before",
    "rows_after",
    "new_rows",
    "revised_rows",
    "note",
]


def read_run_log(root=None, since=None):
    """The collector run log as a DataFrame with the former sync_runs.csv columns (oldest first)."""
    import pandas as pd
    from backend.storage import for_root

    st = for_root(root or LOGS.parent)
    sql = "SELECT " + ", ".join(RUN_LOG_COLUMNS) + " FROM run_log"
    params = ()
    if since is not None:
        sql += " WHERE synced_at_utc >= ?"
        params = (str(since),)
    with st.read("system") as con:
        rows = con.execute(sql + " ORDER BY id", params).fetchall()
    return pd.DataFrame([tuple(r) for r in rows], columns=RUN_LOG_COLUMNS)
