"""CME energy (NYMEX CL/MCL/HO/RB/BZ) exchange holidays: days with no daily settlement.

Use this settlement-date calendar for NYMEX energy and COMEX metals daily roll research.
A shortened trading day with its own settlement counts normally (for example the Friday
after Thanksgiving). See the exchange notices at https://www.cmegroup.com/trading-hours.

Rule-based US exchange holidays (the NYSE observance rules CME follows for energy):
New Year's Day, MLK Day, Presidents Day, Good Friday, Memorial Day, Juneteenth, Independence
Day, Labor Day, Thanksgiving and Christmas. A Saturday holiday is observed on Friday and a Sunday
holiday on Monday, except New Year's Day on a Saturday, which is not observed.

On New Year's Day, Good Friday and Christmas Globex is closed all day. On the other holidays
it trades an abbreviated session that halts at 13:30 New York, with no settlement; trades count
toward the next trading date.
"""

from datetime import date, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from backend.markets.instruments import GLOBEX_ROLLOVER_HOUR_ET

SESSION_ROLLOVER_HOUR = GLOBEX_ROLLOVER_HOUR_ET
HOLIDAY_HALT = time(13, 30)
NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")

FULL_CLOSURE = ("new_year", "good_friday", "christmas")


def easter(year):
    """Gregorian Easter Sunday (anonymous Gregorian algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def nth_weekday(year, month, weekday, n):
    """n-th (1-based) weekday of a month; n=-1 is the last one."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def observed(day):
    return (
        day - timedelta(days=1)
        if day.weekday() == 5
        else day + timedelta(days=1)
        if day.weekday() == 6
        else day
    )


@lru_cache(maxsize=None)
def holidays(year):
    """{date: name} of the year's settlement holidays."""
    days = {
        nth_weekday(year, 1, 0, 3): "mlk",
        nth_weekday(year, 2, 0, 3): "presidents",
        easter(year) - timedelta(days=2): "good_friday",
        nth_weekday(year, 5, 0, -1): "memorial",
        observed(date(year, 7, 4)): "independence",
        nth_weekday(year, 9, 0, 1): "labor",
        nth_weekday(year, 11, 3, 4): "thanksgiving",
        observed(date(year, 12, 25)): "christmas",
    }
    if year >= 2022:
        days[observed(date(year, 6, 19))] = "juneteenth"
    if (
        date(year, 1, 1).weekday() != 5
    ):  # a Saturday New Year's Day is not observed on Friday Dec 31
        days[observed(date(year, 1, 1))] = "new_year"
    return days


def holiday(day):
    """Holiday name, or None. Observed dates never leave their own year."""
    return holidays(day.year).get(day)


def is_session(day):
    """A trading date with a daily settlement."""
    return day.weekday() < 5 and holiday(day) is None


def previous_session(day):
    day -= timedelta(days=1)
    while not is_session(day):
        day -= timedelta(days=1)
    return day


def roll_session(expiry, sessions):
    """Settlement session whose close is the switch, counted back from last trade."""
    day = date.fromisoformat(expiry)
    for _ in range(sessions):
        day = previous_session(day)
    return day.isoformat()


def next_session(day):
    """``day`` itself when it is a session, else the following one."""
    while not is_session(day):
        day += timedelta(days=1)
    return day


def sessions_between(start, end):
    """Count CME settlement sessions strictly after ``start`` through ``end`` (inclusive)."""
    count, day = 0, start
    while day < end:
        day += timedelta(days=1)
        if is_session(day):
            count += 1
    return count


def exchange_date(moment, exchange="NYMEX"):
    """Civil date in the exchange's market timezone, without an evening rollover."""
    return moment.astimezone(
        LONDON if exchange in {"ICE", "ICEEU"} else NEW_YORK
    ).date()


def trading_date(moment, rollover_hour=SESSION_ROLLOVER_HOUR):
    """CME energy session label. Closed sessions roll forward to the next settlement date."""
    local = moment.astimezone(NEW_YORK)
    day = local.date() + timedelta(days=local.hour >= rollover_hour)
    return next_session(day)


def session_gaps(days):
    """Weekday dates between observed bars, classified by the CME settlement calendar."""
    expected, missing = [], []
    for previous, following in zip(days, days[1:]):
        day = date.fromisoformat(previous) + timedelta(days=1)
        end = date.fromisoformat(following)
        while day < end:
            if day.weekday() < 5:
                (expected if holiday(day) else missing).append(day.isoformat())
            day += timedelta(days=1)
    return dict(holidayGaps=expected, missingSessions=missing)


def globex_open(at):
    """CME energy Globex: Sunday 18:00 to Friday 17:00 New York, daily break 17:00-18:00.

    Closed all day on New Year's Day, Good Friday and Christmas (from the previous evening's
    open); halted from 13:30 on the other exchange holidays."""
    local = at.astimezone(NEW_YORK)
    day, hour = local.weekday(), local.hour
    if (
        day == 5
        or (day == 6 and hour < 18)
        or (day == 4 and hour >= 17)
        or (day < 4 and hour == 17)
    ):
        return False
    today, tomorrow = local.date(), local.date() + timedelta(days=1)
    if hour >= 18:
        return holiday(tomorrow) not in FULL_CLOSURE
    name = holiday(today)
    return name is None or (name not in FULL_CLOSURE and local.time() < HOLIDAY_HALT)
