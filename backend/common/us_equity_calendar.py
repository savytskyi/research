"""US equity exchange sessions shared by price and publisher calendars."""

from functools import lru_cache

from exchange_calendars import get_calendar


@lru_cache(maxsize=32)
def calendar(year):
    return get_calendar("XNYS", start=f"{year - 1}-12-01", end=f"{year + 1}-12-31")


def us_equity_hours(day):
    cal = calendar(day.year)
    if not cal.is_session(day):
        return ()
    return tuple(
        value.to_pydatetime()
        for value in (cal.session_open(day), cal.session_close(day))
    )
