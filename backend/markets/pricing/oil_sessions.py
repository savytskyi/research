"""Daily settlement schedules for listed NYMEX oil and ICE Futures Europe Brent/Gasoil.

The ICE dates are from the November 2025 and December 2026 IFEU oil trading
schedules and their Christmas/New Year appendices. See docs/futures-calendars.md.
"""

from datetime import date, datetime, time

from backend.markets.instruments import NYMEX_ENERGY_CLOSE

from . import cme_calendar

ICE_EXCHANGES = {"ICE", "ICEEU"}
ICE_CLOSED = {
    2025: {(1, 1), (4, 18), (12, 25)},
    2026: {(1, 1), (4, 3), (12, 25)},
    2027: {(1, 1), (3, 26)},
}
# Schedule keys A, C and D move Brent's settlement to 18:00 London.
ICE_BRENT_1800 = {
    2025: {(1, 20), (2, 17), (5, 26), (6, 19), (7, 4), (9, 1), (11, 27)},
    2026: {(1, 19), (2, 16), (5, 25), (6, 19), (7, 3), (9, 7), (11, 26)},
    2027: {(1, 18), (2, 15), (5, 31), (6, 18), (7, 5), (9, 6), (11, 25)},
}


def is_session(day, exchange):
    """Whether a new daily settlement is scheduled, or None outside calendar coverage."""
    if exchange == "NYMEX":
        return cme_calendar.is_session(day)
    if exchange in ICE_EXCHANGES and day.year in ICE_CLOSED:
        return day.weekday() < 5 and (day.month, day.day) not in ICE_CLOSED[day.year]
    return None


def session_dates(start, exchanges, step, *, include_start=False):
    """Yield settlement dates shared by all legs, stopping at an unverified date."""
    day = start
    if not include_start:
        day += step
    while True:
        states = [is_session(day, exchange) for exchange in exchanges]
        if None in states:
            return
        if all(states):
            yield day
        day += step


def settlement_end(day, product, exchange):
    """Scheduled pricing window end. Actual publication requires a provider observation."""
    if exchange == "NYMEX":
        # CME's 2025 and 2026 Christmas settlement notices advance the energy pricing window.
        close = (
            time(13, 30)
            if day in {date(2025, 12, 24), date(2026, 12, 24)}
            else NYMEX_ENERGY_CLOSE
        )
        return datetime.combine(day, close, cme_calendar.NEW_YORK)

    holiday = day.month, day.day
    if product == "GASOIL":
        hour = 12 if holiday in {(12, 24), (12, 31)} else 16
    elif holiday == (12, 24):
        hour = 12 if day.year == 2027 else 18
    elif day == date(2027, 12, 31):
        hour = 18
    elif holiday in ICE_BRENT_1800[day.year]:
        return datetime.combine(day, time(18), cme_calendar.LONDON)
    else:
        # ICE's DST notices move Brent to 18:30 London while US and UK clocks
        # are out of step. Gasoil's London settlement remains at 16:30.
        return datetime.combine(
            day, NYMEX_ENERGY_CLOSE, cme_calendar.NEW_YORK
        ).astimezone(cme_calendar.LONDON)
    return datetime.combine(day, time(hour, 30), cme_calendar.LONDON)
