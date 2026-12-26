"""Completed price bars with availability, continuity and contract identity."""

from dataclasses import dataclass, field

import numpy as np

from .timeline import DAY, HOUR, Intervals, session_closes


@dataclass
class Bars:
    """Bars in time order. ``end`` is the source event time.

    ``open`` to ``close`` are raw quotes of ``contract``. Adding ``offset`` gives an
    additive continuous series whose past values never change when a later roll
    happens. ``segment`` changes wherever continuity is unproven: an archive gap,
    or a roll without prices of both contracts at one close.
    """

    start: np.ndarray
    end: np.ndarray
    available: np.ndarray
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    offset: np.ndarray
    segment: np.ndarray
    contract: np.ndarray
    expires: np.ndarray
    timeframe: str
    closed: Intervals
    observed: Intervals | None = None
    provenance: dict = field(default_factory=dict)
    # Session closes of a market that does not follow the Globex calendar.
    sessions: np.ndarray | None = None
    # On a joined roll, the outgoing contract's own opening quote. NaN on other bars.
    roll_open: np.ndarray | None = None

    ROWS = (
        "start end available open high low close volume offset segment contract expires"
    ).split()

    def __len__(self):
        return len(self.start)

    def take(self, index):
        return Bars(
            **{name: getattr(self, name)[index] for name in self.ROWS},
            timeframe=self.timeframe,
            closed=self.closed,
            observed=self.observed,
            provenance=self.provenance,
            sessions=self.sessions,
            roll_open=None if self.roll_open is None else self.roll_open[index],
        )

    def closes(self, start, end):
        """Session closes after ``start`` up to ``end``, or None if the market never closes."""
        if self.sessions is not None:
            first, last = np.searchsorted(self.sessions, (start, end), "right")
            return self.sessions[first:last]
        return session_closes(start, end) if self.closed.pairs else None

    def adjusted(self, name):
        return getattr(self, name) + self.offset

    def missing(self, start, end):
        """Open market time in [start, end) that the source did not observe."""
        elapsed = np.asarray(end, np.int64) - np.asarray(start, np.int64)
        missing = elapsed - self.closed.between(start, end)
        if self.observed is not None:
            missing = missing - self.observed.between(start, end)
        return missing


def next_close(end, step, closed):
    """The close of the next bucket that contains open market time."""
    opening = closed.leave(end)
    return opening // step * step + step


def assemble(rows, step, timeframe, closed, observed, grace, provenance, tolerance=0):
    """Attach continuity to loaded intraday rows. ``observed`` excludes closures.

    ``rows`` maps start, open, high, low, close, volume, available and contract to
    arrays. A roll inside intraday data has no shared close, so it breaks continuity.
    """
    start = rows["start"].astype(np.int64)
    end = start + step
    bars = Bars(
        start=start,
        end=end,
        available=np.maximum(rows["available"].astype(np.int64), end),
        open=rows["open"].astype(float),
        high=rows["high"].astype(float),
        low=rows["low"].astype(float),
        close=rows["close"].astype(float),
        volume=rows["volume"].astype(float),
        offset=np.zeros(len(start)),
        segment=np.zeros(len(start), np.int64),
        contract=np.asarray(rows["contract"], object),
        expires=next_close(end, step, closed) + grace,
        timeframe=timeframe,
        closed=closed,
        observed=observed,
        provenance=provenance,
    )
    if len(bars) > 1:
        gap = bars.missing(end[:-1], start[1:]) > tolerance
        rolled = bars.contract[1:] != bars.contract[:-1]
        bars.segment[1:] = np.cumsum(gap | rolled)
    return bars


def runs(start, step, closed, tolerance):
    """Observed time implied by bars alone. Longer unexplained silence is a gap."""
    if not len(start):
        return Intervals()
    end = start + step
    silent = (start[1:] - end[:-1]) - closed.between(end[:-1], start[1:]) > tolerance
    first = start[np.concatenate([[True], silent])]
    last = end[np.concatenate([silent, [True]])]
    return Intervals(zip(first, last)).without(closed)


def resample(bars, timeframe, step, grace):
    """Aggregate to UTC-aligned buckets. A bucket with unobserved open time is dropped.

    A daily bucket is only meaningful for a market without a session calendar.
    """
    bucket = bars.start // step * step
    if not len(bars):
        return assemble(
            {name: getattr(bars, name) for name in ("start", "available", "open", "high", "low", "close", "volume", "contract")},
            step, timeframe, bars.closed, bars.observed, grace, bars.provenance,
        )  # fmt: skip
    first = np.flatnonzero(
        np.concatenate(
            [
                [True],
                (bucket[1:] != bucket[:-1]) | (bars.contract[1:] != bars.contract[:-1]),
            ]
        )
    )
    last = np.append(first[1:], len(bars)) - 1
    starts = bucket[first]
    complete = (bars.missing(starts, starts + step) == 0) & ~np.isin(
        starts, starts[1:][starts[1:] == starts[:-1]]
    )
    rows = dict(
        start=starts,
        open=bars.open[first],
        high=np.maximum.reduceat(bars.high, first),
        low=np.minimum.reduceat(bars.low, first),
        close=bars.close[last],
        volume=np.add.reduceat(bars.volume, first),
        available=np.maximum.reduceat(bars.available, first),
        contract=bars.contract[first],
    )
    rows = {name: values[complete] for name, values in rows.items()}
    provenance = dict(
        bars.provenance, resampled=True, incomplete_buckets=int((~complete).sum())
    )
    return assemble(
        rows, step, timeframe, bars.closed, bars.observed, grace, provenance
    )


def week_of(stamp):
    """Monday-based week number of the UTC date that holds the instant."""
    return (np.asarray(stamp, np.int64) // DAY + 3) // 7


def weekly(bars, grace):
    """Weekly bars from daily bars. A week missing any scheduled session is dropped.

    Prices are quoted in the contract held at the last session of the week.
    """
    if not len(bars):
        return bars
    week = week_of(bars.end - 1)
    first = np.flatnonzero(np.diff(week, prepend=week[0] - 1))
    last = np.append(first[1:], len(bars)) - 1
    begin, finish = int(bars.start[0]) - DAY, int(bars.end[-1]) + 14 * DAY
    closes = bars.closes(begin, finish)
    if closes is None:
        closes = np.arange(begin // DAY + 1, finish // DAY + 1, dtype=np.int64) * DAY
    held = week_of(closes - 1)
    names, expected = np.unique(held, return_counts=True)
    position = np.searchsorted(names, week[first])
    whole = (last - first + 1 == expected[position]) & (
        bars.segment[first] == bars.segment[last]
    )
    ends = closes[np.append(np.flatnonzero(np.diff(held)), len(held) - 1)]
    following = ends[np.minimum(position + 1, len(ends) - 1)]
    first, last, following = first[whole], last[whole], following[whole]
    shift = bars.offset[last]
    opening = bars.adjusted("open")[first] - shift

    def over(reduce, values):
        # Even results cover [first, last]. The bounds between them are discarded.
        bounds = np.column_stack([first, last + 1]).ravel()
        bounds = bounds[bounds < len(bars)]
        return reduce.reduceat(values, bounds)[::2] if len(bounds) else values[:0]

    broken = np.zeros(len(first), bool)
    broken[1:] = (first[1:] != last[:-1] + 1) | (
        bars.segment[first[1:]] != bars.segment[last[:-1]]
    )
    return Bars(
        start=bars.start[first],
        end=bars.end[last],
        available=over(np.maximum, bars.available),
        open=opening,
        high=over(np.maximum, bars.adjusted("high")) - shift,
        low=over(np.minimum, bars.adjusted("low")) - shift,
        close=bars.close[last],
        volume=over(np.add, bars.volume),
        offset=shift,
        segment=np.cumsum(broken),
        contract=bars.contract[last],
        expires=following + grace,
        timeframe="1w",
        closed=bars.closed,
        observed=bars.observed,
        provenance=dict(
            bars.provenance, resampled=True, incomplete_buckets=int((~whole).sum())
        ),
        sessions=bars.sessions,
    )


def receipt_grace(step, strict, lag=HOUR):
    """Extra validity while a recorded receipt trails the bar close.

    Strict availability follows the collector, so the next bar arrives late, by about
    ``lag`` or one bar. A reconstructed bar is assumed usable at its close.
    """
    return min(max(step, lag), DAY) if strict else 0
