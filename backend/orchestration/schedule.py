"""Release instants of the schedule rules in config/data_sources.json.

Rules describe when a publisher normally releases new data, not when it did:
the scheduler checks the data itself after each instant and retries until the
release arrives (orchestration/source_status.py). Kinds:

  weekly    weekday (Monday=0) at time in timezone; holiday_delay moves the release one
            business day later when a U.S. federal holiday falls between Monday and the
            release day (EIA, CFTC practice), optionally to holiday_time
  daily     every day (or the listed weekdays) at time
  monthly   day of month (clamped to the month's end, moved to Monday from a weekend)
            at time; skip_months lists months without a release
  windows   start of each [start, end] window on the listed weekdays (options collection); skip_holidays 'cme' drops CME holidays
  interval  every `hours` after the previous successful run; no fixed instants. With "align": true the next run is
            the first multiple of `hours` (from 00:00 UTC) after the previous one, so delays never accumulate
  none      not scheduled (frozen or manual)
"""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.common.publisher_calendar import weekly_instants
from backend.markets.pricing import cme_calendar

WEEKDAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
# Candidate local days examined around `now`; covers a monthly rule with skipped months.
SEARCH_DAYS = 100


def _zone(rule):
    return ZoneInfo(rule.get("timezone", "UTC"))


def _at(day, clock, zone):
    return datetime.combine(day, time.fromisoformat(clock), zone).astimezone(
        timezone.utc
    )


def _window_specs(rule):
    """(start, end, zone) per window of a windows rule: [start, end] uses the rule's timezone, [start, end, tz]
    its own (a fixed local wall-clock time beside exchange-time windows)."""
    default = _zone(rule)
    return [
        (w[0], w[1], ZoneInfo(w[2]) if len(w) > 2 and w[2] else default)
        for w in rule["windows"]
    ]


def _month_day(year, month, day):
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    result = date(year, month, min(day, last))
    while result.weekday() >= 5:
        result += timedelta(days=1)
    return result


def instants(rule, around):
    """Scheduled instants (UTC) whose local day lies within SEARCH_DAYS of ``around``."""
    kind = rule.get("kind")
    zone = _zone(rule)
    local = around.astimezone(zone).date()
    days = [
        local + timedelta(days=offset)
        for offset in range(-SEARCH_DAYS, SEARCH_DAYS + 1)
    ]
    result = []
    if kind == "weekly":
        result = weekly_instants(rule, days, zone)
    elif kind == "daily":
        weekdays = set(rule.get("weekdays", range(7)))
        result = [
            _at(day, rule["time"], zone) for day in days if day.weekday() in weekdays
        ]
    elif kind == "monthly":
        months = sorted({(day.year, day.month) for day in days})
        skip = set(rule.get("skip_months", ()))
        result = [
            _at(_month_day(year, month, rule["day"]), rule["time"], zone)
            for year, month in months
            if month not in skip
        ]
    elif kind == "windows":
        weekdays = set(rule.get("weekdays", range(7)))
        # "skip_holidays": "cme" -> no window on a CME exchange holiday (as options/pipeline.py window_instants).
        closed = (
            (lambda day: cme_calendar.holiday(day) is not None)
            if rule.get("skip_holidays") == "cme"
            else (lambda day: False)
        )
        result = []
        for start, _, wzone in _window_specs(rule):
            wlocal = around.astimezone(wzone).date()
            result += [
                _at(day, start, wzone)
                for day in (
                    wlocal + timedelta(days=o)
                    for o in range(-SEARCH_DAYS, SEARCH_DAYS + 1)
                )
                if day.weekday() in weekdays and not closed(day)
            ]
    return sorted(result)


def previous_release(rule, now):
    """The latest scheduled instant at or before ``now`` (None for interval/none rules)."""
    past = [instant for instant in instants(rule, now) if instant <= now]
    return past[-1] if past else None


def next_release(rule, now):
    """The first scheduled instant after ``now`` (None for interval/none rules)."""
    future = [instant for instant in instants(rule, now) if instant > now]
    return future[0] if future else None


def window_end(rule, start):
    """End (UTC) of the window that starts at ``start`` for a windows rule."""
    for begin, end, zone in _window_specs(rule):
        local = start.astimezone(zone)
        if local.time() == time.fromisoformat(begin):
            return _at(local.date(), end, zone)
    raise ValueError(f"{start.isoformat()} is not a window start")


def describe(rule):
    """Short machine-rule text shown next to the publisher's release description."""
    kind = rule.get("kind")
    tz = rule.get("timezone", "UTC")
    if rule.get("cot") == "CFTC":
        return "Wednesday and Friday 15:30 America/New_York, subject to CFTC calendar"
    if kind == "weekly":
        text = f"{WEEKDAYS[rule['weekday']]} {rule['time']} {tz}"
        return text + (
            ", +1 business day after a U.S. federal holiday"
            if rule.get("holiday_delay")
            else ""
        )
    if kind == "daily":
        days = rule.get("weekdays")
        which = (
            "weekdays"
            if days == [0, 1, 2, 3, 4]
            else "daily"
            if not days
            else ", ".join(WEEKDAYS[d][:3] for d in days)
        )
        return f"{which} {rule['time']} {tz}"
    if kind == "monthly":
        skip = rule.get("skip_months")
        return (
            f"monthly on day {rule['day']} {rule['time']} {tz} (weekend: next Monday)"
            + (f"; no release in month {', '.join(map(str, skip))}" if skip else "")
        )
    if kind == "windows":
        return "weekdays " + ", ".join(
            f"{w[0]}-{w[1]}" + (f" {w[2]}" if len(w) > 2 and w[2] else f" {tz}")
            for w in rule["windows"]
        )
    if kind == "interval":
        return f"every {rule['hours']} h" + (
            " (aligned to the clock)" if rule.get("align") else ""
        )
    return "not scheduled"


def interval_next(rule, reference):
    """When an interval rule is next due after ``reference``: ``hours`` later, or with ``align`` the first multiple of
    ``hours`` since 00:00 UTC after it (15 minutes: :00, :15, :30, :45), so run and tick latency never accumulate."""
    period = timedelta(hours=rule["hours"])
    if not rule.get("align"):
        return reference + period
    epoch = datetime(2000, 1, 1, tzinfo=timezone.utc) + timedelta(
        minutes=rule.get("offset_minutes", 0)
    )
    return epoch + period * ((reference - epoch) // period + 1)
