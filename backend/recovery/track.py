"""Collector-side API: record failed and successful report collection as recovery tasks.

Collectors call these with a report identity. Calls never raise: recovery tracking must not
break a collection run. Only reports that are actually missing should be recorded; callers
decide that (OPEC: an expected vintage past its release window; other sources: the
scheduler's overdue / repeatedly failing state).

    record_failure(root, source='opec', report='momr', period='2026-10', stage='download', error=exc, url=...)
    record_success(root, source='opec', report='momr', period='2026-10')
"""

from datetime import datetime, timezone
import sys
import traceback

from backend.recovery.registry import (
    classify,
    load_config,
    report_spec,
    stage_for,
    tracking_spec,
)
from backend.recovery.store import Store, utc_now
from backend.common.paths import ROOT

# The page shows these states as "the operator is handling it"; a collector failure only logs an event.
OPERATOR_STATES = (
    "pending_upload",
    "processing",
    "validation_failed",
    "processing_failed",
)
ESCALATE_AFTER = 2


def _warn(what):
    print(
        f"Recovery tracking skipped ({what}): {traceback.format_exc(limit=1).strip().splitlines()[-1]}",
        file=sys.stderr,
        flush=True,
    )


def _spec(config, source, report):
    spec = report_spec(config, source, report)
    if spec:
        return spec, True
    spec = tracking_spec(config, source)
    if spec:
        return {**spec, "report": report}, False
    raise KeyError(f"{source}/{report} is not configured in config/recovery.json")


def _failure(
    store,
    config,
    *,
    source,
    report,
    period,
    stage,
    error,
    http_status=None,
    url=None,
    escalate=False,
    origin="collector",
    report_name=None,
    at=None,
):
    spec, upload = _spec(config, source, report)
    reason = (
        error
        if isinstance(error, str) and error in _reason_codes()
        else classify(error, http_status)
    )
    message = str(error)[:4000]
    now = at or utc_now()
    task = store.open_task(source, report, period)
    with store.transaction():
        if task is None:
            status = (
                "validation_failed"
                if stage in ("parsing", "validation")
                else "pending_download"
                if escalate and upload
                else "download_failed"
            )
            task = store.create(
                source=source,
                source_name=spec["source_name"],
                report=report,
                report_name=report_name or spec["name"],
                period=period,
                origin=origin,
                upload_supported=upload,
                status=status,
                official_url=spec.get("official_url"),
                download_url=url,
                stage=stage,
                reason=reason,
                detail=message,
                http_status=http_status,
                at=now,
            )
        else:
            attempts = task["attempts"] + 1
            status = task["status"]
            if status == "download_failed" and stage in ("parsing", "validation"):
                status = "validation_failed"
            elif (
                status == "download_failed"
                and upload
                and (escalate or attempts >= ESCALATE_AFTER)
            ):
                status = "pending_download"
            task = store.update(
                task["id"],
                status=status,
                stage=stage,
                reason=reason,
                detail=message,
                http_status=http_status,
                attempts=attempts,
                last_attempted_at=now,
                updated_at=now,
                download_url=url or task["download_url"],
                first_failed_at=task["first_failed_at"] or now,
            )
        store.event(
            task["id"],
            "failure",
            stage=stage,
            reason=reason,
            message=message,
            at=now,
            data={"url": url, "http_status": http_status, "origin": origin},
        )
    return task


def _reason_codes():
    from backend.recovery.registry import REASONS

    return REASONS


def _success(
    store, *, source, report, period, message=None, at=None, resolution="automatic"
):
    task = store.open_task(source, report, period)
    if task is None or task["status"] == "processing":
        return task  # an upload in flight finishes (or fails) on its own; its result is checked against the archive
    now = at or utc_now()
    with store.transaction():
        task = store.update(
            task["id"],
            status="completed",
            resolution=resolution,
            resolved_at=now,
            updated_at=now,
        )
        store.event(
            task["id"],
            "resolved",
            message=message or "Collected by the automatic sync",
            at=now,
        )
    return task


def record_failure(root=ROOT, **kwargs):
    try:
        with Store(root) as store:
            return _failure(store, load_config(root), **kwargs)
    except Exception:
        _warn("failure")
        return None


def record_success(root=ROOT, **kwargs):
    try:
        with Store(root) as store:
            return _success(store, **kwargs)
    except Exception:
        _warn("success")
        return None


# ---------------------------------------------------------------------------- source-level tracking
def _parse(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def reconcile_sources(root, report, now=None):
    """Failure tracking for file sources without a report-level adapter, from the source status report.

    A task is opened only when a job failure persists: the release is overdue/missed, or the scheduler
    already retried it (attempts >= 2) in this cycle. Late publication without a job failure is not a
    failure. One open task per source; it is resolved when the source is current again.
    """
    try:
        config = load_config(root)
        tracked = {spec["source"]: spec for spec in config["tracking"]}
        stamp = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        with Store(root) as store:
            for item in report.get("sources", []):
                if item["id"] not in tracked or item.get("health") in (
                    "frozen",
                    "disabled",
                    "credentials",
                    "planned_offline",
                    "access_restricted",
                    "provider_unavailable",
                    "capacity_deferred",
                ):
                    continue
                failure = item.get("last_failure")
                last_success = _parse(item.get("last_success"))
                failing = bool(failure) and (
                    last_success is None
                    or (_parse(failure.get("at")) or last_success) > last_success
                )
                memory = item.get("scheduler") or {}
                persistent = (
                    item.get("health") in ("overdue", "missed")
                    or memory.get("attempts", 0) >= ESCALATE_AFTER
                )
                schedule = item.get("schedule") or {}
                period = (
                    schedule.get("expected_from") or schedule.get("cycle") or stamp
                )[:10]
                existing = [
                    t for t in store.open_tasks(item["id"], origin="source_status")
                ]
                if failing and persistent and not item.get("running"):
                    task = existing[0] if existing else None
                    if task and task["period"] != period:
                        store.update(
                            task["id"],
                            period=period,
                            task_key=f"{item['id']}|release|{period}",
                        )
                    attempted = memory.get("last_attempt_at") or failure.get("at")
                    if task and task["last_attempted_at"] == attempted:
                        continue  # nothing new since the last tick
                    _failure(
                        store,
                        config,
                        source=item["id"],
                        report="release",
                        period=period,
                        stage=stage_for(failure.get("reason")),
                        error=failure.get("reason") or "collection failed",
                        origin="source_status",
                        report_name=f"{tracked[item['id']]['name']} release",
                        at=attempted,
                        escalate=item.get("health") in ("overdue", "missed"),
                    )
                elif not failing and item.get("health") == "current":
                    for task in existing:
                        _success(
                            store,
                            source=task["source"],
                            report=task["report"],
                            period=task["period"],
                            message="Source is current again",
                            at=stamp,
                        )
    except Exception:
        _warn("source status")
