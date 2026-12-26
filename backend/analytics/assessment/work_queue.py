"""Pending assessment work: coalesced, persistent, and guaranteed to be processed (SYNC_TIERS.md "Assessment lane").

assessment/prepare.py reads every prepared dataset. Runs the scheduler launches no longer run it
inline (which held their tier, and the time-sensitive jobs queued behind it, for up to the stage timeout plus the wait for the
shared stage lock). Instead a run that would have run it *requests* it here, after its own collection and stages have
committed their data, and the scheduler runs one assessment in its own lane (``sync_fast.py --lane=assessment``) when
the pending work becomes due:

- Requests persist in state/assessment_pending.json (atomic replace, under a lock), so they survive scheduler restarts.
- An assessment clears only the requests made before it started (it read their data); requests made while it ran stay
  pending for the next one. A failed or timed-out assessment clears nothing.
- Coalescing: an ordinary request is due ORDINARY_GAP after the previous assessment *started* (start to start), so
  any number of requests within that window produce one run. A request from a source marked ``"assessment_priority"``
  in config/data_sources.json (EIA weekly, OPEC, CFTC/ICE COT) does not wait for that window.
- Pending work never needs another source update to become due: the scheduler checks it every tick.

Maximum delay from a request to the start of the assessment that covers it (queue delay): ORDINARY_GAP for ordinary
requests, the remainder of a running assessment (up to its stage timeout) for priority ones, plus one scheduler
tick. Processing then takes at most the stage timeout; publication is the successful end of that run. A run
that fails or times out is retried FAILURE_RETRY after it ended, so a persistently failing assessment keeps its pending
requests (and their age is visible in state/scheduler.json ``assessment``) instead of silently dropping them.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
from backend.common.file_lock import exclusive

PENDING = "state/assessment_pending.json"
STEP = "assessment/prepare.py"
LANE = "assessment"
# Set by the scheduler on the runs it launches: their assessment stage becomes a request (orchestration/runner.py).
DEFER_ENV = "SR_ASSESSMENT_DEFER"
ORDINARY_GAP = timedelta(minutes=90)
FAILURE_RETRY = timedelta(minutes=30)
# A scheduled run can take more than two hours after verifying all petroleum slices.
TIMEOUT_SECONDS = 9000
# Recover attempts whose runner exited before recording an outcome.
RUNNING_STALE = timedelta(seconds=TIMEOUT_SECONDS, minutes=15)
MAX_REQUESTS = 200
SCHEMA = 1


def _now(now=None):
    return now or datetime.now(timezone.utc)


def _iso(value):
    return (
        value.astimezone(timezone.utc).isoformat(timespec="microseconds")
        if value
        else None
    )


def _time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _path(root):
    """state/assessment_pending.json, or beside an overridden sync status file (tests, isolated runs)."""
    override = os.environ.get("SR_ASSESSMENT_PENDING_PATH")
    if override:
        return Path(override)
    status = os.environ.get("SR_SYNC_STATUS_PATH")
    return (
        Path(status).with_name("assessment_pending.json")
        if status
        else Path(root) / PENDING
    )


def _locked(root):
    return exclusive(_path(root).with_suffix(".lock"))


def read(root):
    """The pending state: {'requests': [...], 'last_attempt': {...} | None}. Unreadable or foreign files read as
    empty requests, never as an error that stops a run."""
    try:
        state = json.loads(_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": SCHEMA, "requests": [], "last_attempt": None}
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        return {"schema": SCHEMA, "requests": [], "last_attempt": None}
    state.setdefault("requests", [])
    state.setdefault("last_attempt", None)
    return state


def _write(root, state):
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def request(root, *, sources, run, now=None):
    """Record that ``sources`` (collected by ``run``) changed assessment inputs; call after their data is committed."""
    at = _iso(_now(now))
    with _locked(root):
        state = read(root)
        requests = state["requests"]
        requests.append(
            dict(at=at, last_at=at, sources=sorted(set(sources)), runs=[run])
        )
        while len(requests) > MAX_REQUESTS:
            # Merge the two oldest: due from the earlier one, cleared only once the later one is covered.
            first, second = requests.pop(0), requests.pop(0)
            requests.insert(
                0,
                dict(
                    at=min(first["at"], second["at"]),
                    last_at=max(first["last_at"], second["last_at"]),
                    sources=sorted(set(first["sources"]) | set(second["sources"])),
                    runs=sorted(
                        set(first.get("runs", [])) | set(second.get("runs", []))
                    )[:20],
                ),
            )
        _write(root, state)
        return state


def started(root, *, run, now=None):
    """An assessment starts now (inside the stage lock). Returns its start time, the key for finished()."""
    at = _now(now)
    with _locked(root):
        state = read(root)
        state["last_attempt"] = dict(
            started_at=_iso(at),
            finished_at=None,
            status="running",
            run=run,
            pid=os.getpid(),
        )
        _write(root, state)
    return at


def finished(root, started_at, status, now=None):
    """Record the outcome; on success drop exactly the requests made before ``started_at``."""
    with _locked(root):
        state = read(root)
        start = _iso(started_at)
        attempt = state.get("last_attempt") or {}
        if attempt.get("started_at") == start or not attempt:
            attempt = dict(
                attempt, started_at=start, finished_at=_iso(_now(now)), status=status
            )
            state["last_attempt"] = attempt
        if status == "ok":
            state["requests"] = [
                r
                for r in state["requests"]
                if (_time(r.get("last_at")) or _now(now)) > started_at
            ]
            state["last_success"] = dict(started_at=start, finished_at=_iso(_now(now)))
        _write(root, state)
        return state


def due_at(state, priority=(), now=None):
    """When the pending requests should start an assessment (None: nothing pending, or one is running)."""
    now = _now(now)
    requests = state.get("requests") or []
    if not requests:
        return None
    first = min(_time(r["at"]) or now for r in requests)
    attempt = state.get("last_attempt") or {}
    start, end = _time(attempt.get("started_at")), _time(attempt.get("finished_at"))
    status = attempt.get("status")
    if status == "running":
        if start and now - start < RUNNING_STALE:
            return None  # one is running (scheduler lane or a manual tier run); its end decides
        status, end = "failed", start + RUNNING_STALE if start else None
    if start is None:
        return first
    urgent = any(set(r.get("sources", [])) & set(priority) for r in requests)
    due = start + (timedelta(0) if urgent else ORDINARY_GAP)
    if status != "ok":
        due = max(due, (end or start) + FAILURE_RETRY)
    return max(first, due)


def summary(state, priority=(), now=None):
    """What state/scheduler.json shows about pending assessment work."""
    now = _now(now)
    requests = state.get("requests") or []
    first = min((_time(r["at"]) for r in requests if _time(r["at"])), default=None)
    due = due_at(state, priority, now)
    return dict(
        pending=len(requests),
        pending_since=_iso(first),
        pending_age_minutes=round((now - first).total_seconds() / 60)
        if first
        else None,
        sources=sorted({s for r in requests for s in r.get("sources", [])}),
        priority=sorted(
            {s for r in requests for s in r.get("sources", [])} & set(priority)
        ),
        due_at=_iso(due),
        last_attempt=state.get("last_attempt"),
        last_success=state.get("last_success"),
    )
