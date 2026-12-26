"""State of each scheduled options snapshot slot, from the evidence the collectors already record.

    upcoming    the window has not opened yet
    open        the window is open and no collection is running or has qualified yet (pending; the scheduler may
                still start or retry one before the window closes)
    running     a snapshot that started inside the window is in progress (a 'running' run row, or the live
                options_sync_running.json marker)
    completed   a usable full-chain run (ok/partial) started inside the window, as pipeline.window_snapshot: the
                same rule the scheduler's --if-due check uses, so a manual run in a window also fills its slot
    failed      the window has closed; attempts were made inside it but none qualified (failed/aborted run rows,
                connection errors, IBKR market-data lines busy, TWS unreachable at the scheduler preflight)
    missed      the window has closed with no attempt recorded at all (e.g. the scheduler lane was busy)

A slot is never 'missed' or 'failed' while its window is open. Evidence: option_snapshot_runs, the attempt log
state/options_sync_history.jsonl and the running marker (options/sync_history.py). Nothing here writes anything.
"""

from datetime import datetime, timedelta, timezone

from .pipeline import window_snapshot
from .values import iso as db_iso

STALE_RUNNING = timedelta(
    hours=6
)  # a 'running' row older than this is a dead process (store.stale_run_hours)
ATTEMPT_FINISH_GRACE = timedelta(
    minutes=10
)  # an attempt logged only by its finish time may end just after the window
TWS_ERRORS = (
    "ConnectionError",
    "ConnectionRefused",
    "Socket disconnect",
    "not connected",
    "TWS unreachable",
    "unreachable",
    "TimeoutError",
)


def _parse(value):
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment):
    return (
        moment.astimezone(timezone.utc).isoformat(timespec="seconds")
        if moment
        else None
    )


def failure_kind(attempt):
    """'tws' (TWS/Gateway not reachable or the session dropped), 'lines_busy' (IBKR market-data lines held by
    another job) or 'collection' (reached TWS, data not usable)."""
    error = str(attempt.get("error") or "")
    if attempt.get("status") == "skipped" or any(e in error for e in TWS_ERRORS):
        return "tws"
    if attempt.get("blocked_by") or "market-data lines" in error:
        return "lines_busy"
    return "collection"


def _in_window(attempt, start, end):
    started = _parse(attempt.get("started_at"))
    if started:
        return start <= started < end
    at = _parse(attempt.get("at"))  # connection errors are logged only when they end
    return bool(at and start <= at < end + ATTEMPT_FINISH_GRACE)


def classify(db, symbol, window, now, attempts=(), running=None):
    """One slot ({name, start, end} UTC ISO) -> dict(window, status, ...). ``attempts``: options sync history
    entries (any order); ``running``: the live running marker ({pid, trigger, started_at}) or None."""
    start, end = _parse(window["start"]), _parse(window["end"])
    out = dict(window, status=None)
    mine = [a for a in attempts if _in_window(a, start, end)]
    by_run = {a["run_id"]: a for a in mine if a.get("run_id")}
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT id, started_at, finished_at, status, contracts_requested, complete_count, partial_count, failed_count, "
            "oi_coverage, iv_coverage, error FROM option_snapshot_runs WHERE symbol = ? AND started_at >= ? "
            "AND started_at < ? ORDER BY started_at",
            (symbol, db_iso(start), db_iso(end)),
        )
    ]
    hit = window_snapshot(db, symbol, start, end)
    if hit:
        row = next((r for r in rows if r["id"] == hit["id"]), dict(hit))
        attempt = by_run.get(hit["id"]) or {}
        return dict(
            out,
            status="completed",
            run_id=hit["id"],
            run_status=hit["status"],
            trigger=attempt.get("trigger"),
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            contracts=row.get("contracts_requested"),
            complete=row.get("complete_count"),
            partial=row.get("partial_count"),
            failed=row.get("failed_count"),
            oi_coverage=row.get("oi_coverage"),
            iv_coverage=row.get("iv_coverage"),
            start_delay_seconds=round(
                (_parse(row["started_at"]) - start).total_seconds()
            ),
        )
    live = [
        r
        for r in rows
        if r["status"] == "running" and now - _parse(r["started_at"]) < STALE_RUNNING
    ]
    marker = _parse((running or {}).get("started_at"))
    if live or (marker and start <= marker < end):
        r = live[-1] if live else None
        return dict(
            out,
            status="running",
            run_id=r and r["id"],
            trigger=(running or {}).get("trigger"),
            started_at=r["started_at"] if r else _iso(marker),
        )
    failures = [
        dict(
            run_id=r["id"],
            started_at=r["started_at"],
            status=r["status"],
            error=r["error"],
            kind=failure_kind(by_run.get(r["id"]) or r),
        )
        for r in rows
        if r["status"] != "running"
    ]
    seen = {f["run_id"] for f in failures}
    failures += [
        dict(
            run_id=a.get("run_id"),
            started_at=a.get("started_at") or a.get("at"),
            status=a.get("status"),
            error=a.get("error"),
            trigger=a.get("trigger"),
            kind=failure_kind(a),
        )
        for a in mine
        if a.get("run_id") not in seen and a.get("status") not in ("ok", "partial")
    ]
    failures.sort(key=lambda f: f["started_at"] or "")
    if now < start:
        return dict(out, status="upcoming")
    if now < end:
        return dict(out, status="open", attempts=failures)
    if failures:
        return dict(out, status="failed", attempts=failures)
    return dict(out, status="missed")


def classify_all(db, symbol, windows, now, attempts=(), running=None):
    return [classify(db, symbol, w, now, attempts, running) for w in windows]
