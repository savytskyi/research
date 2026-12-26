"""CME energy session arithmetic for event reactions. Every instant is UTC; wall times are New York.

A Globex trading date runs from 18:00 New York on the previous evening to 17:00; weekends and CME
exchange holidays (pricing/cme_calendar.py) roll forward to the next session, so trades on a
holiday's abbreviated session count toward the following trading date. NYMEX energy settles at
14:30 New York.
"""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from backend.markets.instruments import NYMEX_ENERGY_CLOSE
from backend.markets.pricing import cme_calendar

NEW_YORK = ZoneInfo("America/New_York")
ROLLOVER = time(cme_calendar.SESSION_ROLLOVER_HOUR)
SESSION_END = time(17, 0)
SETTLEMENT = NYMEX_ENERGY_CLOSE


def utc(moment):
    if moment.tzinfo is None:
        raise ValueError(
            f"naive datetime {moment!r}: event times must carry a time zone"
        )
    return moment.astimezone(timezone.utc)


def wall(day, clock):
    """UTC instant of a New York wall-clock time on ``day`` (DST-aware)."""
    return datetime.combine(day, clock, NEW_YORK).astimezone(timezone.utc)


def trading_session(at):
    """CME trading date that an instant belongs to."""
    local = utc(at).astimezone(NEW_YORK)
    day = local.date() + timedelta(days=1) if local.time() >= ROLLOVER else local.date()
    return cme_calendar.next_session(day)


def settlement_at(session, clock=SETTLEMENT):
    return wall(session, clock)


def session_end(session):
    return wall(session, SESSION_END)


def next_session(session):
    return cme_calendar.next_session(session + timedelta(days=1))


def first_settlement_after(at, clock=SETTLEMENT):
    """The first settlement strictly after ``at``. An event after 14:30 (API at 16:30) settles next session."""
    session = trading_session(at)
    if settlement_at(session, clock) <= utc(at):
        session = next_session(session)
    return session


def is_holiday_session(at):
    """True when the instant falls on a CME holiday's abbreviated (or closed) trading day."""
    return cme_calendar.holiday(utc(at).astimezone(NEW_YORK).date()) is not None


def parse_clock(text):
    hour, minute = (int(part) for part in str(text).split(":"))
    return time(hour, minute)
