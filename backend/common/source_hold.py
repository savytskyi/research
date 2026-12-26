"""Collector-reported holds: "the source is known to be unavailable until X; do not relaunch me before then".

A collector that has *confirmed* an upstream condition (OPEC's 403 discovery block, the Census API's Cloudflare IP
block, NGA's planned-maintenance page) writes ``state/source_holds/<source id>.json``. The scheduler
(orchestration/source_status.py ``evaluate``) then waits for the hold instead of relaunching the source, and with it
the source's tier stages (assessment, energy sync), on its ordinary 15 min .. 4 h failure backoff.

A hold delays the next *automatic* attempt. The attempt remains in source diagnostics, and the hold's
``kind`` and ``reason`` are shown with the decision. A manual run from the /data-sources page
ignores it, and the collector clears it after its next success. Holds are capped at MAX_HOLD from when they were
set, so a stale file can never silence a source for longer.

Kinds (FAILURE_KINDS) name why the source is unavailable, so the page and the audit do not lump everything
under a generic collection error.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import json

HOLD_DIR = "state/source_holds"
MAX_HOLD = timedelta(days=7)
FAILURE_KINDS = (
    "upstream_outage",
    "access_restricted",
    "manual_import",  # collected only from a file a person downloads and imports
    "rate_limited",
    "network",
    "parser_change",
    "timeout",
    "dependency",
    "market_closed",
    "software_regression",
)


def _path(root, source_id):
    return Path(root) / HOLD_DIR / f"{source_id}.json"


def _time(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def set_hold(root, source_id, until, *, kind, reason, now=None):
    """Hold automatic runs of ``source_id`` until ``until`` (capped at now + MAX_HOLD)."""
    if kind not in FAILURE_KINDS:
        raise ValueError(f"Unknown failure kind {kind!r}")
    now = _time(now) or datetime.now(timezone.utc)
    parsed_until = _time(until)
    if parsed_until is None:
        raise ValueError(f"Invalid hold expiry {until!r}")
    until = min(parsed_until, now + MAX_HOLD)
    from backend.common.common import atomic_write_json

    payload = dict(
        source=source_id,
        until=until.isoformat(timespec="seconds"),
        kind=kind,
        reason=str(reason)[:300],
        set_at=now.isoformat(timespec="seconds"),
    )
    path = _path(root, source_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(payload, path)
    return payload


def clear_hold(root, source_id):
    _path(root, source_id).unlink(missing_ok=True)


def read_hold(root, source_id, now=None, *, expired=False):
    """The active hold of ``source_id`` ({until, kind, reason, set_at}), or None (absent, expired or unreadable).

    ``expired`` also returns a hold past its time: its reason stands until the next attempt."""
    try:
        payload = json.loads(_path(root, source_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    now = _time(now) or datetime.now(timezone.utc)
    until, set_at = _time(payload.get("until")), _time(payload.get("set_at"))
    if until is None or set_at is None:
        return None
    until = min(until, set_at + MAX_HOLD)
    if until <= now and not expired:
        return None
    return dict(payload, until=until.isoformat(timespec="seconds"))
