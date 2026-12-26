"""UTC nanosecond time arithmetic, trading closures and observed intervals."""

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import re
from zoneinfo import ZoneInfo

import numpy as np

from backend.markets.market_depth.coverage import intersect, merge, subtract
from backend.markets.pricing import cme_calendar

NEW_YORK = ZoneInfo("America/New_York")
SECOND = 1_000_000_000
MINUTE = 60 * SECOND
HOUR = 60 * MINUTE
DAY = 24 * HOUR
TIMEFRAMES = {
    "1m": MINUTE,
    "5m": 5 * MINUTE,
    "15m": 15 * MINUTE,
    "30m": 30 * MINUTE,
    "1h": HOUR,
    "2h": 2 * HOUR,
    "4h": 4 * HOUR,
    "1d": DAY,
    "1w": 7 * DAY,
}
UNITS = {"s": SECOND, "m": MINUTE, "h": HOUR, "d": DAY}


def nanoseconds(value):
    """An aware datetime, an ISO timestamp with an offset, or a UTC date."""
    if isinstance(value, str):
        value = (
            datetime.combine(date.fromisoformat(value), time.min, timezone.utc)
            if len(value) == 10
            else datetime.fromisoformat(value.replace("Z", "+00:00"))
        )
    if value.tzinfo is None:
        raise ValueError("Timestamps need a UTC offset")
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86_400 + delta.seconds) * SECOND + delta.microseconds * 1000


def iso(stamp):
    stamp = int(stamp)
    text = datetime.fromtimestamp(stamp // SECOND, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    fraction = stamp % SECOND
    return f"{text}.{fraction:09d}Z" if fraction else text + "Z"


def duration(text):
    """Parse an elapsed time such as ``90s``, ``15m``, ``4h`` or ``2d``."""
    match = re.fullmatch(r"([1-9]\d{0,5})([smhd])", str(text))
    if not match:
        raise ValueError(f"Invalid duration: {text}")
    return int(match[1]) * UNITS[match[2]]


def new_york(day, hour, minute=0):
    return nanoseconds(datetime.combine(day, time(hour, minute), NEW_YORK))


class Intervals:
    """Sorted, disjoint half-open intervals with vectorized measure queries."""

    def __init__(self, pairs=()):
        self.pairs = merge((int(start), int(end)) for start, end in pairs)
        table = np.array(self.pairs, dtype=np.int64).reshape(-1, 2)
        self.starts, self.ends = table[:, 0], table[:, 1]
        self._before = np.concatenate([[0], np.cumsum(self.ends - self.starts)])

    def _measure(self, at):
        if not self.pairs:
            return np.zeros_like(at)
        index = np.searchsorted(self.starts, at, "right") - 1
        held = np.maximum(index, 0)
        inside = np.minimum(at, self.ends[held]) - self.starts[held]
        return np.where(index >= 0, self._before[held] + inside, 0)

    def between(self, start, end):
        """Covered nanoseconds inside each [start, end)."""
        return self._measure(np.asarray(end, np.int64)) - self._measure(
            np.asarray(start, np.int64)
        )

    def contains(self, at):
        at = np.asarray(at, np.int64)
        if not self.pairs:
            return np.zeros(at.shape, bool)
        index = np.searchsorted(self.starts, at, "right") - 1
        return (index >= 0) & (at < self.ends[np.maximum(index, 0)])

    def leave(self, at):
        """Move instants inside an interval to its end."""
        at = np.asarray(at, np.int64)
        if not self.pairs:
            return at
        index = np.maximum(np.searchsorted(self.starts, at, "right") - 1, 0)
        return np.where(self.contains(at), self.ends[index], at)

    def without(self, other):
        return Intervals(subtract(self.pairs, other.pairs))

    def within(self, start, end):
        return Intervals(intersect(self.pairs, [(int(start), int(end))]))


@lru_cache(maxsize=4096)
def _closure(day):
    """The regular Globex closure that starts on one New York date, including holidays."""
    holiday = cme_calendar.holiday(day)
    following = day + timedelta(days=1)
    pairs = []
    if day.weekday() == 5:
        pairs.append((new_york(day, 0), new_york(following, 0)))
    elif day.weekday() == 6:
        pairs.append((new_york(day, 0), new_york(day, 18)))
    elif holiday in cme_calendar.FULL_CLOSURE:
        pairs.append((new_york(day, 0), new_york(day, 18)))
    elif holiday:
        pairs.append((new_york(day, 13, 30), new_york(day, 18)))
    else:
        pairs.append((new_york(day, 17), new_york(day, 18)))
    if day.weekday() == 4 or cme_calendar.holiday(following) in (
        cme_calendar.FULL_CLOSURE
    ):
        pairs.append((new_york(day, 17), new_york(following, 0)))
    return tuple(pairs)


def globex_closures(start, end):
    """Scheduled closures, with the energy holiday approximation in cme_calendar.

    Early closes that an exchange announces separately remain unobserved open time.
    """
    day = datetime.fromtimestamp(start // SECOND, NEW_YORK).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end // SECOND, NEW_YORK).date() + timedelta(days=1)
    pairs = []
    while day <= last:
        pairs.extend(_closure(day))
        day += timedelta(days=1)
    return Intervals(pairs)


def session_closes(start, end):
    """17:00 New York on every settlement date after ``start``, up to ``end``."""
    day = datetime.fromtimestamp(start // SECOND, NEW_YORK).date()
    closes = []
    while (close := new_york(day, 17)) <= end:
        if close > start and cme_calendar.is_session(day):
            closes.append(close)
        day += timedelta(days=1)
    return np.array(closes, np.int64)
