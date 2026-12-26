"""Trading closures and coverage evidence for recorded depth replay."""

from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .book_continuity import (
    CLOSURE as SCHEDULED_CLOSURE,
    OUTAGE,
    QUIET as QUIET_MARKET,
    STALE as INFERRED_STALE,
)
from .history import SECOND

CHICAGO = ZoneInfo("America/Chicago")
SESSION_RULE = "globex_regular_17_00_america_chicago"

CONFIRMED, PROBABLE = "confirmed_outage", "probable_outage"
QUIET, CLOSURE, BOUNDARY = "quiet_market", "scheduled_closure", "recording_boundary"
INFINITY = 2**63 - 1
QUARANTINE = "overlap_quarantine"
# Time that another capture of the same contract supplies instead of this one.
SUPPLIED_ELSEWHERE = frozenset(("alternative_capture", "verified_duplicate"))
OUTAGES = frozenset((CONFIRMED, PROBABLE))
MISSING = OUTAGES | {BOUNDARY, QUARANTINE}


def merge(intervals):
    result = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if result and start <= result[-1][1]:
            result[-1][1] = max(result[-1][1], end)
        else:
            result.append([start, end])
    return [tuple(item) for item in result]


def subtract(intervals, removed):
    removed = merge(removed)
    result = []
    for start, end in merge(intervals):
        index = max(0, bisect_right(removed, (start, INFINITY)) - 1)
        cursor = start
        for low, high in removed[index:]:
            if low >= end:
                break
            if high <= cursor:
                continue
            if low > cursor:
                result.append((cursor, low))
            cursor = max(cursor, high)
        if cursor < end:
            result.append((cursor, end))
    return result


def intersect(intervals, other):
    other = merge(other)
    result = []
    for start, end in merge(intervals):
        index = max(0, bisect_right(other, (start, INFINITY)) - 1)
        for low, high in other[index:]:
            if low >= end:
                break
            low, high = max(low, start), min(high, end)
            if low < high:
                result.append((low, high))
    return result


def total(intervals):
    return sum(end - start for start, end in intervals)


def chicago_ns(day, hour):
    return int(datetime.combine(day, time(hour), CHICAGO).timestamp()) * SECOND


@lru_cache(maxsize=1024)
def globex_breaks(ordinal):
    """Return the regular Globex closures that begin on one Chicago calendar day."""
    day = date.fromordinal(ordinal)
    weekday = day.weekday()
    if weekday < 4:
        return ((chicago_ns(day, 16), chicago_ns(day, 17), "globex_daily_maintenance"),)
    if weekday == 4:
        return (
            (
                chicago_ns(day, 16),
                chicago_ns(day + timedelta(days=2), 17),
                "globex_weekend",
            ),
        )
    return ()


def calendar_closures(start, end, rule):
    """Regular closures intersecting [start, end); holidays and early closes need exchange calendars."""
    if rule != SESSION_RULE or end <= start:
        return []
    first = datetime.fromtimestamp(start // SECOND, CHICAGO).date() - timedelta(days=3)
    last = datetime.fromtimestamp(end // SECOND, CHICAGO).date()
    return [
        (max(low, start), min(high, end), name)
        for ordinal in range(first.toordinal(), last.toordinal() + 1)
        for low, high, name in globex_breaks(ordinal)
        if low < end and high > start
    ]


def withheld_rows(windows):
    """Published windows that another capture supplies, as coverage rows for a replay."""
    return [
        dict(
            start_ns=window["start_ns"],
            end_ns=window["end_ns"],
            reason=window["reason"],
            resume_ns=None,
            confidence=1.0,
            scope="overlap",
        )
        for window in windows
        if window.get("reason") in SUPPLIED_ELSEWHERE
    ]


class AliasCoverage:
    """Per-alias coverage intervals for replay consumers, ordered by start."""

    KIND = {CONFIRMED: "outage", PROBABLE: "outage", CLOSURE: "closed", QUIET: "quiet"}

    def __init__(self, rows):
        intervals = sorted(
            (row["start_ns"], row["end_ns"], self.KIND[row["reason"]])
            for row in rows
            if row["reason"] in self.KIND
        )
        self.intervals = intervals
        self.starts = [start for start, _, _ in intervals]
        self.outages = merge(
            (start, end) for start, end, kind in intervals if kind == "outage"
        )
        self.outage_starts = [start for start, _ in self.outages]
        self.withheld = merge(
            (row["start_ns"], row["end_ns"])
            for row in rows
            if row["reason"] in SUPPLIED_ELSEWHERE
        )
        self.withheld_starts = [start for start, _ in self.withheld]
        self.recoveries = frozenset(
            row["resume_ns"]
            for row in rows
            if row["reason"] in OUTAGES and row["resume_ns"] is not None
        )

    def silence(self, last, resume, stale_ns):
        """Classify a break between market events at `last` and `resume`, or None for no break.

        A detected outage or reconnect is an outage. A silence beyond `stale_ns` is a scheduled
        closure or quiet market when those intervals account for it, and otherwise inferred stale.
        """
        if resume <= last:
            return None
        if resume in self.recoveries or self.outage_between(last, resume):
            return OUTAGE
        start = last + stale_ns
        if resume <= start:
            return None
        covered = Counter()
        for low, high, kind in self.intervals[
            max(0, bisect_right(self.starts, start) - 1) :
        ]:
            if low >= resume:
                break
            covered[kind] += max(0, min(high, resume) - max(low, start))
        if covered["closed"] + covered["quiet"] >= resume - start:
            return SCHEDULED_CLOSURE if covered["closed"] else QUIET_MARKET
        return INFERRED_STALE

    def withheld_from(self, timestamp):
        """Start of the interval that another capture supplies at `timestamp`, or None."""
        index = bisect_right(self.withheld_starts, timestamp) - 1
        if index >= 0 and timestamp < self.withheld[index][1]:
            return self.withheld[index][0]
        return None

    def withheld_after(self, start, end):
        """Start of the first interval supplied by another capture within (start, end)."""
        index = bisect_right(self.withheld_starts, start)
        if index < len(self.withheld) and self.withheld_starts[index] < end:
            return self.withheld_starts[index]
        return None

    def outage_between(self, start, end):
        """True when a detected outage overlaps the open interval (start, end)."""
        if not self.outages or end <= start:
            return False
        index = bisect_left(self.outage_starts, end)
        return index > 0 and self.outages[index - 1][1] > start


EMPTY = AliasCoverage([])
