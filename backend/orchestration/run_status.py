"""Publish the progress, step results and outcome of tier runs: state/sync_status.json and its companions."""

from dataclasses import asdict
import json
import os

from backend.common.common import atomic_write_json, utc_now
from backend.common.redaction import redact_sensitive_text as redact
from backend.orchestration.run_locks import (
    flock,
    sync_progress_path,
    sync_status_path,
    tier_running,
)
from backend.orchestration.step_execution import StepRecord
from backend.orchestration.tiers import TIERS


def progress_steps(plan, records, current, previous, *, finished):
    """Report each planned or recorded step with timing from the previous run."""
    details = previous.get("step_details", {})

    def expected(key):
        last = details.get(key) or {}
        return last.get("duration_seconds") if last.get("started_at") else None

    steps = []
    for key in dict.fromkeys([*plan, *records]):
        record = records.get(key)
        item = {"step": key, "expected_seconds": expected(key)}
        if record:
            item.update(
                status=record.status,
                started_at=record.started_at,
                finished_at=record.finished_at,
                duration_seconds=record.duration_seconds,
                rows=record.rows,
                reason=record.reason,
            )
        elif not finished and current and current[0] == key:
            item.update(
                status="running",
                started_at=current[1],
                timeout_seconds=current[2],
            )
        else:
            item["status"] = "not_run" if finished else "pending"
        steps.append(item)
    return steps


def merge_step_results(previous, records, finished_at):
    """Apply this run's step outcomes while retaining results from other tiers.

    Steps are recorded as they finish and again when the run ends, so a result another run recorded
    later for the same step is kept."""
    recorded = previous.get("step_details", {})
    records = {
        key: r
        for key, r in records.items()
        if (r.finished_at or finished_at)
        >= ((recorded.get(key) or {}).get("finished_at") or "")
    }
    # Exit codes of steps that actually ran (preflight refusals never started).
    codes = {
        key: r.exit for key, r in records.items() if r.started_at and r.exit is not None
    }
    steps = {**previous.get("steps", {}), **codes}
    # Per step: when it last exited 0, so the UI can say how long a source has failed.
    last_success = dict(previous.get("last_success", {}))
    last_success.update(
        {
            key: r.finished_at or finished_at
            for key, r in records.items()
            if r.status == "ok"
        }
    )
    details = dict(previous.get("step_details", {}))
    for key, record in records.items():
        # Preflight skips have no start time. Date the decision so a
        # later crashed run cannot inherit this result on adoption.
        details[key] = asdict(record)
        if not record.finished_at:
            details[key]["finished_at"] = finished_at
    return steps, last_success, details


# Set by orchestration/scheduler.py: focused runs skip the provider health report (minutes of
# work, inside the tier lock); the scheduler rebuilds it once afterwards (orchestration/health.py).
DEFER_HEALTH_ENV = "SR_DEFER_HEALTH_REPORT"


def write_provider_health(root, status):
    """reports/provider_health.json for a merged sync status."""
    from backend.markets.energy.health_report import write_health_report

    # Collection recency is judged against the oldest latest-run start across
    # tiers, i.e. the start of the most recent complete cycle of collection.
    tiers = status.get("tiers") or {}
    starts = [item["started_at"] for item in tiers.values() if item.get("started_at")]
    cycle_start = min(starts) if set(TIERS) <= set(tiers) else status.get("started_at")
    return write_health_report(root, {**status, "started_at": cycle_start})


def write_progress(run, finished_at=None):
    """state/sync_progress_<tier>.json: every planned step with its state and the duration it took last
    time, so the dashboard can show percent done and an ETA while the tier runs. Never fails the run."""
    if not run.started_at:
        return
    progress = {
        "tier": run.tier.name,
        "description": run.tier.description,
        "focused": run.tier.focused,
        "pid": os.getpid(),
        "started_at": run.started_at,
        "finished_at": finished_at,
        "updated_at": utc_now(),
        "steps": progress_steps(
            run.plan,
            run.records,
            run.current,
            run.previous,
            finished=bool(finished_at),
        ),
    }
    path = sync_progress_path(run.tier.run_name)
    try:
        atomic_write_json(progress, path)
    except OSError as exc:
        print(f"Sync progress not written: {redact(exc)}", flush=True)


def previous_status():
    try:
        return json.loads(sync_status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_status(status):
    atomic_write_json(status, sync_status_path())


def _running(run, previous, add=None, remove=None):
    # A tier whose lock is free is not running (its process died without finishing).
    running = {
        name: started
        for name, started in (previous.get("running") or {}).items()
        if name != remove and tier_running(name)
    }
    if add:
        running[add] = run.started_at
    return running


def write_started(run):
    with flock("sync_status"):
        previous = run.previous = previous_status()
        running = _running(run, previous, add=run.tier.run_name)
        # finished_at=None until the run completes: a run that dies part-way stays visible
        # as unfinished instead of the previous run's status reading as current.
        write_status(
            {
                **previous,
                "previous_started_at": previous.get("started_at"),
                "last_success": previous.get("last_success", {}),
                "tier": run.tier.name,
                "started_at": run.started_at,
                "finished_at": None,
                "in_progress": True,
                "running": running,
            }
        )
    run.plan = run.planned_steps()
    write_progress(run)


def record_step(run, key):
    """Publish one finished step now: a long run must not hide it until its last stage ends."""
    if not run.started_at:
        return
    try:
        with flock("sync_status"):
            previous = previous_status()
            steps, last_success, details = merge_step_results(
                previous, {key: run.records[key]}, utc_now()
            )
            write_status(
                {
                    **previous,
                    "steps": steps,
                    "last_success": last_success,
                    "step_details": details,
                }
            )
    except OSError as exc:
        print(f"Step result not written yet: {redact(exc)}", flush=True)


def write_finished(run, *, interrupted=False):
    with flock("sync_status"):
        previous = previous_status()
        finished_at = utc_now()
        write_progress(run, finished_at=finished_at)
        steps, last_success, details = merge_step_results(
            previous,
            run.records,
            finished_at,
        )
        providers = {**previous.get("providers", {}), **run.providers}
        running = _running(run, previous, remove=run.tier.run_name)
        summary = dict(
            started_at=run.started_at,
            finished_at=finished_at,
            failed=len(run.failures()),
            ok=sum(r.status == "ok" for r in run.records.values()),
            skipped=sum(r.status == "skipped" for r in run.records.values()),
        )
        tiers = dict(previous.get("tiers", {}))
        focused_runs = dict(previous.get("focused_runs", {}))
        if run.tier.focused:
            # A focused run is independent of the last full refresh. Keep
            # its own results for the scheduler when lanes share a stage.
            focused_runs[run.tier.run_name] = {
                **summary,
                "pid": os.getpid(),
                "exit": None if interrupted else int(bool(summary["failed"])),
                "steps": sorted(run.records),
                "step_details": {
                    key: {
                        **asdict(record),
                        "finished_at": record.finished_at or finished_at,
                    }
                    for key, record in run.records.items()
                },
            }
        elif not interrupted:
            for name in (run.tier.name, *run.tier.locks):
                tiers[name] = summary
        status = {
            "tier": run.tier.name,
            "started_at": run.started_at,
            "finished_at": finished_at,
            "in_progress": bool(running),
            "interrupted": interrupted,
            "running": running,
            "steps": steps,
            "last_success": last_success,
            "step_details": details,
            "providers": providers,
            "tiers": tiers,
            "focused_runs": focused_runs,
            "reporting_warnings": run.reporting_warnings,
            "failed": [
                {"step": key, "exit": code}
                for key, code in run.failures() + run.carried_failures(previous)
            ],
            "skipped": run.skipped_model_steps,
            "model_requested": run.tier.model,
            "model_built": run.model_built,
        }
        write_status(status)
    return status


def publish_provider_health(run, root, status):
    """Rebuild the health report from the written ``status``; a failure is added to it as a failed step."""
    if run.tier.focused and os.environ.get(DEFER_HEALTH_ENV) == "1":
        print(
            "Provider health report deferred to the scheduler (orchestration/health.py)."
        )
        return
    try:
        write_provider_health(root, status)
    except Exception as exc:
        detail = "Provider health report unavailable: " + redact(exc)
        run.reporting_warnings.append(detail)
        run.records["reports/provider_health.json"] = StepRecord(
            "reports/provider_health.json",
            run.tier.name,
            "failed",
            exit=1,
            reason=detail,
        )
        failure = {"step": "reports/provider_health.json", "exit": 1}
        with flock("sync_status"):
            current = previous_status() or status
            failed = list(current.get("failed") or [])
            if failure not in failed:
                failed.append(failure)
            current["failed"] = failed
            warnings = list(current.get("reporting_warnings") or [])
            if detail not in warnings:
                warnings.append(detail)
            current["reporting_warnings"] = warnings
            write_status(current)
        print(detail)
