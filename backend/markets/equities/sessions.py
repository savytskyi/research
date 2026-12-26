"""US stock/ETF regular-session validation. Index schedules depend on the publisher."""

from datetime import timedelta
from zoneinfo import ZoneInfo

from backend.common.us_equity_calendar import (
    calendar as calendar,
    us_equity_hours as us_equity_hours,
)

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)

PUBLICATION_GRACE = timedelta(minutes=30)
US_LISTINGS = {"XNYS", "XNAS", "ARCX", "BATS", "XASE"}


def regular_hours(item, day):
    if item.kind == "index" or item.venue not in US_LISTINGS:
        return None
    return us_equity_hours(day)


def session_dates(window):
    day = window.start
    while day < window.end:
        yield day
        day += DAY


def gaps(item, series, window, bars, now):
    """Report absent expected slots separately from the archived provider observations."""
    if series.interval == "1m" and series.session != "regular":
        return {}
    days = {at.date() for at in bars} if series.interval == "1d" else set()
    missing_days = 0
    missing_minutes = 0
    for day in session_dates(window):
        hours = regular_hours(item, day)
        if not hours:
            continue
        opening, closing = hours
        if series.interval == "1d":
            missing_days += int(day not in days)
        else:
            stop = min(closing, now - PUBLICATION_GRACE)
            slots = max(0, (stop - opening) // MINUTE)
            missing_minutes += sum(
                opening + i * MINUTE not in bars for i in range(slots)
            )
    return {
        key: missing
        for key, missing in (
            ("missing_sessions", missing_days),
            ("missing_minutes", missing_minutes),
        )
        if missing
    }


def latest_daily_session(now, *, completed=False):
    zone = ZoneInfo("America/New_York")
    day = now.astimezone(zone).date()
    if not completed:
        day -= DAY
    while True:
        cal = calendar(day.year)
        if (
            cal.is_session(day)
            and cal.session_close(day).to_pydatetime() + PUBLICATION_GRACE <= now
        ):
            return day
        day -= DAY
