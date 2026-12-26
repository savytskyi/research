"""Publisher calendars. Scheduled times are rules, not observations; config overrides correct them."""

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common.cot import instants
from backend.common.federal_calendar import is_holiday, next_business_day
from backend.common.paths import ROOT


def weekly_release(reference, release, overrides=None):
    """(scheduled_at UTC, basis) for a weekly report on `reference` (week ending).

    Default: release['weekday'] after the week ending at hour:minute local time. A federal holiday
    between the Monday and the release day delays it one business day to holiday_hour:minute
    (EIA's practice: Wednesday 10:30 ET becomes Thursday 11:00 ET).
    """
    key = reference.isoformat()
    if overrides and key in overrides:
        value = datetime.fromisoformat(overrides[key])
        if value.tzinfo is None:
            raise ValueError(f"schedule override for {key} needs a UTC offset")
        return value.astimezone(timezone.utc), "override"
    zone = ZoneInfo(release["timezone"])
    monday = reference + timedelta(days=(0 - reference.weekday()) % 7 or 7)
    day = monday + timedelta(days=release["weekday"])
    hour, minute, basis = release["hour"], release["minute"], "rule"
    if release.get("delay_for_holidays", True) and any(
        is_holiday(monday + timedelta(days=i)) for i in range(release["weekday"] + 1)
    ):
        day += timedelta(days=1)
        while is_holiday(day) or day.weekday() >= 5:
            day += timedelta(days=1)
        hour, minute, basis = (
            release["holiday_hour"],
            release["holiday_minute"],
            "holiday_rule",
        )
    return datetime.combine(day, time(hour, minute), zone).astimezone(
        timezone.utc
    ), basis


def weekly_instants(rule, days, zone):
    """Apply configured weekly rules to candidate nominal release days."""
    if rule.get("cot"):
        return list(instants(days, rule["cot"] == "ICE"))
    result = []
    for day in days:
        if day.weekday() != rule["weekday"]:
            continue
        clock = rule["time"]
        overrides = rule.get("reference_overrides")
        if overrides:
            previous_friday = day - timedelta(days=(day.weekday() - 4) % 7 or 7)
            override = overrides.get(previous_friday.isoformat())
            if override:
                result.append(datetime.fromisoformat(override).astimezone(timezone.utc))
                continue
        monday = day - timedelta(days=day.weekday())
        if rule.get("holiday_delay") and any(
            is_holiday(monday + timedelta(days=i)) for i in range(day.weekday() + 1)
        ):
            day, clock = next_business_day(day), rule.get("holiday_time", clock)
        result.append(
            datetime.combine(day, time.fromisoformat(clock), zone).astimezone(
                timezone.utc
            )
        )
    return result


@lru_cache(maxsize=8)
def _wngsr_calendar(path, stamp):
    return json.loads(path.read_text(encoding="utf-8"))["types"]["eia_wngsr"]


def wngsr_calendar(root=ROOT):
    """Publisher exceptions keyed by the Friday observation date."""
    path = Path(root) / "config/events.json"
    if not path.exists():
        path = ROOT / "config/events.json"
    return _wngsr_calendar(path, path.stat().st_mtime_ns)


def wngsr_release(reference, root=ROOT):
    cfg = wngsr_calendar(root)
    return weekly_release(reference, cfg["release"], cfg["schedule_overrides"])


def wngsr_override_reference(released, root=ROOT):
    cfg = wngsr_calendar(root)
    zone = ZoneInfo(cfg["release"]["timezone"])
    return next(
        (
            date.fromisoformat(reference)
            for reference, instant in cfg["schedule_overrides"].items()
            if datetime.fromisoformat(instant).astimezone(zone).date() == released
        ),
        None,
    )
