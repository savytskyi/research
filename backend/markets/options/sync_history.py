"""Options snapshot sync history for the dashboard's Options Flow -> Data & Sync section.

Every attempt to collect a CL options snapshot is appended to state/options_sync_history.jsonl, whether it reached
TWS or not:

  scheduled   sync_options.py --job snapshot --if-due (the scheduler's options source, inside a window)
  manual      the dashboard's "Sync options now" button (POST /api/options/sync, OPTIONS_SYNC_TRIGGER=manual)
  cli         sync_options.py --job snapshot run by hand
  skipped     the scheduler did not start the job: its TCP preflight found TWS unreachable (orchestration/ibkr_preflight.py)

'not_due' calls (outside a window, or the window already has its snapshot) are not attempts and are not logged.
A snapshot in progress is marked by state/options_sync_running.json (pid + start), removed when it finishes.

    python -m backend.markets.options.sync_history status     # JSON envelope for /api/options/sync-status
"""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import duckdb

from backend.storage import LockTimeout
from backend.common.paths import ROOT

HISTORY = "state/options_sync_history.jsonl"
RUNNING = "state/options_sync_running.json"
TRIGGER_ENV = "OPTIONS_SYNC_TRIGGER"
LOCAL_TIMEZONE = "Europe/Ljubljana"
MAX_ATTEMPTS = 300
COVERAGE_DAYS = 120


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def append(root, entry):
    """Append one attempt (best effort: a history write never fails a collection)."""
    path = Path(root) / HISTORY
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            handle.write(
                json.dumps(
                    {"at": now_iso(), **entry}, default=str, separators=(",", ":")
                )
                + "\n"
            )
    except OSError:
        pass


def mark_running(root, trigger):
    path = Path(root) / RUNNING
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(dict(pid=os.getpid(), trigger=trigger, started_at=now_iso()))
        )
    except OSError:
        pass


def clear_running(root):
    try:
        (Path(root) / RUNNING).unlink()
    except OSError:
        pass


def running(root):
    """The snapshot in progress ({pid, trigger, started_at}) or None; a marker whose process is gone is ignored."""
    try:
        state = json.loads((Path(root) / RUNNING).read_text())
        os.kill(int(state["pid"]), 0)
        return state
    except (OSError, ValueError, KeyError, TypeError):
        return None


def summary_entry(summary, trigger):
    """History entry from a run_pipeline summary."""
    c = (summary.get("stages") or {}).get("collection") or {}
    return dict(
        trigger=trigger,
        status=summary.get("status"),
        run_id=summary.get("run_id"),
        trading_date=summary.get("trading_date"),
        window=summary.get("window"),
        started_at=summary.get("started_at"),
        contracts=c.get("contracts_requested"),
        complete=c.get("complete_count"),
        partial=c.get("partial_count"),
        failed=c.get("failed_count"),
        duration_seconds=c.get("duration_seconds"),
        error=summary.get("error") or c.get("error"),
        **{
            k: summary[k]
            for k in ("scheduled_at", "market_data_wait_seconds", "blocked_by")
            if summary.get(k) is not None
        },
        **(
            {
                "start_delay_seconds": round(
                    (
                        datetime.fromisoformat(summary["started_at"])
                        - datetime.fromisoformat(summary["scheduled_at"])
                    ).total_seconds()
                )
            }
            if summary.get("scheduled_at") and summary.get("started_at")
            else {}
        ),
    )


def read_attempts(root, limit=MAX_ATTEMPTS):
    path = Path(root) / HISTORY
    if not path.exists():
        return []
    out = []
    for line in path.read_text().splitlines()[-limit * 2 :]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out[-limit:][::-1]


def coverage(db_path, days=COVERAGE_DAYS):
    """Per trading date: snapshot runs (with status and start time), usable runs and observation counts."""
    from .store import read_existing

    since = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
    with read_existing(db_path) as db:
        if db is None:
            return []
        rows = db.execute(
            """
            SELECT r.id, r.trading_date, r.started_at, r.finished_at, r.status, r.error, r.contracts_requested,
                   (SELECT count(*) FROM option_observations o WHERE o.run_id = r.id) AS observations,
                   (SELECT count(*) FROM option_observations o WHERE o.run_id = r.id AND o.status = 'complete') AS complete
            FROM option_snapshot_runs r WHERE r.symbol = 'CL' AND r.trading_date >= ? ORDER BY r.started_at""",
            (since,),
        ).fetchall()
    days_out = {}
    for r in rows:
        d = days_out.setdefault(
            r["trading_date"],
            dict(date=r["trading_date"], runs=[], usable=0, observations=0),
        )
        usable = r["status"] in ("ok", "partial") and r["observations"] > 0
        d["runs"].append(
            dict(
                id=r["id"],
                started_at=r["started_at"],
                finished_at=r["finished_at"],
                status=r["status"],
                usable=usable,
                observations=r["observations"],
                complete=r["complete"],
                contracts_requested=r["contracts_requested"],
                error=r["error"],
            )
        )
        d["usable"] += usable
        d["observations"] += r["observations"]
    return sorted(days_out.values(), key=lambda d: d["date"], reverse=True)


def evidence(root):
    """(attempts, running marker) from the options sync history files under ``root``; empty when unreadable."""
    if root is None:
        return [], None
    try:
        return read_attempts(root), running(root)
    except OSError:
        return [], None


def schedule(root, now=None):
    """Configured windows and the next window starts (UTC), each window in its own zone."""
    from .pipeline import schedule_settings, window_instants

    config = json.loads((Path(root) / "config/options.json").read_text())
    settings = schedule_settings(config)
    now = now or datetime.now(timezone.utc)
    upcoming = [
        dict(
            name=w["name"],
            start=w["start"].isoformat(),
            end=w["end"].isoformat(),
            timezone=w["timezone"],
        )
        for w in window_instants(settings, now, back_days=0, ahead_days=8)
        if w["end"] > now
    ][:6]
    windows = [
        dict(
            name=w["name"],
            start=w["start"],
            end=w["end"],
            timezone=w.get("timezone") or settings["timezone"],
        )
        for w in settings["windows"]
    ]
    return dict(weekdays=list(settings["weekdays"]), windows=windows, upcoming=upcoming)


def slots(root, db_path, attempts, marker, now=None, days=2):
    """Scheduled slots of the last ``days`` exchange dates with windows (today first), each with its state
    (options/slot_status.py): upcoming, open, running, completed, failed or missed."""
    from .pipeline import schedule_settings, window_instants
    from .slot_status import classify_all

    config = json.loads((Path(root) / "config/options.json").read_text())
    settings = schedule_settings(config)
    now = now or datetime.now(timezone.utc)
    windows = window_instants(settings, now, back_days=7, ahead_days=0)
    zone = ZoneInfo(settings["timezone"])
    since = (settings.get("cadence") or {}).get(
        "since"
    ) or ""  # days collected under an earlier schedule are not judged
    dates = sorted(
        {
            d
            for w in windows
            if (d := w["start"].astimezone(zone).date().isoformat()) >= since
        }
    )[-days:]
    chosen = [
        dict(
            name=w["name"],
            start=w["start"].isoformat(timespec="seconds"),
            end=w["end"].isoformat(timespec="seconds"),
            date=w["start"].astimezone(zone).date().isoformat(),
        )
        for w in windows
        if w["start"].astimezone(zone).date().isoformat() in dates
    ]
    from .store import read_existing

    with read_existing(db_path) as db:
        if db is None:
            return []
        out = classify_all(db, "CL", chosen, now, attempts, marker)
    return sorted(out, key=lambda w: w["start"], reverse=True)


QUALITY_CACHE = "state/options_quote_quality.json"
QUALITY_RUNS = (
    20  # newest usable runs annotated with all-listed / active-market quote coverage
)


def quote_quality(root, db_path, days):
    """Annotate the newest usable runs with options/quote_quality.assess (diagnostic; statuses are never changed).

    A finished run's result cannot change (it depends on that run and earlier ones), so it is cached per run, finish
    time and rule in state/options_quote_quality.json. The run's own validation record supplies whether it was
    interrupted; without one, nothing is excluded."""
    from .quote_quality import RULE, assess

    runs = [r for d in days for r in d["runs"] if r["usable"] and r.get("finished_at")]
    runs = sorted(runs, key=lambda r: r["started_at"], reverse=True)[:QUALITY_RUNS]
    if not runs:
        return
    try:
        policy = json.loads((Path(root) / "config/options.json").read_text())[
            "collection"
        ].get("validation", {})
    except (OSError, ValueError, KeyError):
        policy = {}
    band, minimum = (
        float(policy.get("near_money_pct", 0.05)),
        float(policy.get("min_near_money_quote_share", 0)),
    )
    path = Path(root) / QUALITY_CACHE
    try:
        cache = json.loads(path.read_text())
    except (OSError, ValueError):
        cache = {}
    changed = False
    from .store import read_existing

    try:
        with read_existing(db_path) as db:
            for run in runs:
                key = f"{run['id']}:{run['finished_at']}:{RULE}:{band}:{minimum}"
                if key in cache:
                    run["quote_quality"] = cache[key]
                    continue
                if db is None:
                    return
                event = db.execute(
                    "SELECT context FROM option_run_events WHERE run_id = ? AND stage = 'validate' "
                    "ORDER BY id DESC LIMIT 1",
                    (run["id"],),
                ).fetchone()
                context = json.loads(event[0]) if event else None
                interrupted = (
                    context is None
                    or bool(context.get("session_lost"))
                    or (context.get("uncollected") or 0) > 0
                )
                cache[key] = assess(
                    db,
                    run["id"],
                    band,
                    minimum,
                    interrupted=interrupted,
                    discovery_errors=(context or {}).get("discovery_errors") or (),
                )
                changed = True
                run["quote_quality"] = cache[key]
    except (
        duckdb.Error,
        LockTimeout,
        OSError,
    ):  # diagnostic only: a busy/unreadable database leaves runs unannotated
        return
    if changed:
        keep = {f"{r['id']}:{r['finished_at']}:{RULE}:{band}:{minimum}" for r in runs}
        try:
            from backend.common.common import atomic_write_json

            atomic_write_json({k: v for k, v in cache.items() if k in keep}, path)
        except OSError:
            pass


def status(root=ROOT):
    root = Path(root)
    from .store import default_path

    from .availability import reachability

    tws = reachability(root)
    attempts = read_attempts(root)
    db_path = os.environ.get("OPTIONS_DB") or default_path(root)
    days = coverage(db_path)
    quote_quality(root, db_path, days)
    marker = running(root)
    last_ok = next((a for a in attempts if a.get("status") in ("ok", "partial")), None)
    # Before the history existed (or when a run was not logged) the newest usable stored run still counts.
    stored = next((r for d in days for r in reversed(d["runs"]) if r["usable"]), None)
    if stored and (
        last_ok is None
        or stored["started_at"] > (last_ok.get("started_at") or last_ok["at"])
    ):
        last_ok = dict(
            at=stored["finished_at"] or stored["started_at"],
            started_at=stored["started_at"],
            trigger="stored",
            status=stored["status"],
            run_id=stored["id"],
            complete=stored["complete"],
            contracts=stored["contracts_requested"],
        )
    return dict(
        generated_at=now_iso(),
        local_timezone=LOCAL_TIMEZONE,
        running=marker,
        tws=tws,
        schedule=schedule(root),
        slots=slots(root, db_path, attempts, marker),
        attempts=attempts,
        last_success=last_ok,
        coverage=days,
    )


def main(argv):
    try:
        if (argv[1] if len(argv) > 1 else "status") != "status":
            raise ValueError(
                "usage: python -m backend.markets.options.sync_history status"
            )
        envelope = dict(ok=True, data=status())
    except Exception as error:  # the dashboard shows the message
        envelope = dict(ok=False, status=500, error=f"{type(error).__name__}: {error}")
    sys.stdout.write(json.dumps(envelope, default=str, separators=(",", ":")))


if __name__ == "__main__":
    main(sys.argv)
