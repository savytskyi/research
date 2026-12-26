"""Completed sessions, plus an optional intraday futures snapshot window."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from exchange_calendars import get_calendar

from backend.markets.pricing.cme_calendar import is_session as energy_session

DAY = timedelta(days=1)


@lru_cache(maxsize=32)
def decade_calendar(name, decade):
    return get_calendar(name, start=f"{decade - 1}-12-01", end=f"{decade + 10}-01-31")


def exchange_calendar(name, year):
    # Building a calendar evaluates its holiday rules, at the same cost for one year or ten.
    return decade_calendar(name, year - year % 10)


@lru_cache(maxsize=64)
def year_sessions(name, year):
    labels = exchange_calendar(name, year).sessions_in_range(
        date(year, 1, 1), date(year, 12, 31)
    )
    return tuple(label.date() for label in labels)


@dataclass(frozen=True)
class Sessions:
    calendar: str
    timezone: str = "America/New_York"
    grace_minutes: int = 30
    capture_start: time | None = None
    capture_end: time | None = None
    publication_ends: date | None = None

    @property
    def annual_sessions(self):
        return 365 if self.calendar == "24/7" else 252

    @lru_cache(maxsize=1024)
    def bounds(self, day):
        if self.calendar == "24/7":
            opening = datetime.combine(day, time(), UTC)
            return opening, opening + DAY
        if self.calendar == "cme_energy" and not energy_session(day):
            return None
        cal = exchange_calendar(
            "NYMEX" if self.calendar == "cme_energy" else self.calendar, day.year
        )
        if not cal.is_session(day):
            return None
        return cal.session_open(day).to_pydatetime(), cal.session_close(
            day
        ).to_pydatetime()

    def dates(self, first, last):
        return list(self._dates(first, last))

    @lru_cache(maxsize=128)
    def _dates(self, first, last):
        # Listings sharing a session policy use the same grid in a monitor
        # request. Share the immutable grid across those listings.
        if first > last:
            return ()
        if self.calendar == "24/7":
            return tuple(
                first + offset * DAY for offset in range((last - first).days + 1)
            )
        name = "NYMEX" if self.calendar == "cme_energy" else self.calendar
        days = []
        for year in range(first.year, last.year + 1):
            sessions = year_sessions(name, year)
            days.extend(
                sessions[bisect_left(sessions, first) : bisect_right(sessions, last)]
            )
        if self.calendar == "cme_energy":
            return tuple(day for day in days if energy_session(day))
        return tuple(days)

    def due_at(self, day):
        if self.capture_start is not None:
            window = self.capture_bounds(day)
            return window[0] if window else None
        bounds = self.bounds(day)
        return bounds[1] + timedelta(minutes=self.grace_minutes) if bounds else None

    def latest(self, now):
        day = now.astimezone(ZoneInfo(self.timezone)).date()
        if self.publication_ends:
            day = min(day, self.publication_ends - DAY)
        while not ((due := self.due_at(day)) and due <= now):
            day -= DAY
        return day

    @lru_cache(maxsize=256)
    def next_due(self, day):
        day += DAY
        while (due := self.due_at(day)) is None:
            day += DAY
        return day, due

    def capture_bounds(self, day):
        if self.capture_start is None or not (bounds := self.bounds(day)):
            return None
        zone = ZoneInfo(self.timezone)
        start = datetime.combine(day, self.capture_start, zone)
        end = datetime.combine(day, self.capture_end, zone)
        finish = min(end, bounds[1])
        return max(bounds[0], min(start, finish - (end - start))), finish

    def captures(self, day, now):
        bounds = self.capture_bounds(day)
        return bool(bounds and bounds[0] <= now < bounds[1])
