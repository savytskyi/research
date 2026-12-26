"""Private host hours for the read-only TWS connection."""

from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common.common import read_json
from backend.common.paths import ROOT

FILE = "config/ibkr_availability.local.json"
CLOSED = "Outside the configured IBKR connection window"


def connection_window(root=ROOT, now=None):
    """The current or next permitted interval as aware UTC instants."""
    spec = read_json(Path(root) / FILE)
    if not spec:
        return None
    now = now or datetime.now(UTC)
    zone = ZoneInfo(spec["timezone"])
    first, last = time.fromisoformat(spec["start"]), time.fromisoformat(spec["end"])
    weekdays = set(spec.get("weekdays", range(7)))
    if first >= last or not weekdays or not weekdays <= set(range(7)):
        raise ValueError("Invalid IBKR connection window")
    day = now.astimezone(zone).date()
    for offset in range(8):
        candidate = day + timedelta(days=offset)
        if candidate.weekday() not in weekdays:
            continue
        end = datetime.combine(candidate, last, zone).astimezone(UTC)
        if now < end:
            start = datetime.combine(candidate, first, zone).astimezone(UTC)
            return start, end


def availability_status(root=ROOT, now=None):
    now = now or datetime.now(UTC)
    window = connection_window(root, now)
    if window is None:
        return {}
    start, end = window
    return dict(
        expected_offline=now < start,
        available_from=start.isoformat(),
        available_until=end.isoformat(),
    )


def reachability(root=ROOT, now=None):
    state = read_json(Path(root) / "state/ibkr_tws.json")
    if state is None:
        return None
    status = availability_status(root, now)
    if status.get("expected_offline"):
        state.update(reachable=None, unreachable_since=None, detail=CLOSED)
    return {**state, **status}
