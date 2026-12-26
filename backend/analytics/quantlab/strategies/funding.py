"""Recorded funding settlements of perpetual futures.

The holder of a long position pays ``rate`` of the position value at each settlement and a
short position receives it. A negative rate reverses this. The recorded rate is charged at
its own timestamp. Settlements that were not stored are never assumed to be zero.
"""

from dataclasses import dataclass

import numpy as np

import backend.storage as storage
from backend.markets.crypto import store as crypto_store

from ..signals.timeline import HOUR, SECOND, Intervals

# These adapters collect hourly settlements. Binance can change cadence by instrument,
# and its historical funding endpoint does not include the interval.
FIXED_INTERVAL = {"kraken": HOUR, "hyperliquid": HOUR}


@dataclass(frozen=True)
class Funding:
    """Settlements in time order and the time spans with verified coverage."""

    time: np.ndarray
    rate: np.ndarray
    mark: np.ndarray  # NaN where the venue published none
    coverage: Intervals

    def between(self, after, until):
        """Settlements in (after, until]."""
        return range(*np.searchsorted(self.time, (after, until), "right").tolist())

    def covers(self, start, end):
        """Whether every settlement in (start, end] is stored."""
        return bool(self.coverage.between(int(start) + 1, int(end) + 1) == end - start)


def settlements(time, rate, mark, *, fixed_interval=None, interval_hours=None):
    time = np.asarray(time, np.int64)
    if fixed_interval is not None:
        # A recorded settlement certifies the interval up to the two adjacent due
        # instants, excluding each due instant until its own settlement is recorded.
        coverage = Intervals(
            (stamp - fixed_interval + 1, stamp + fixed_interval)
            for stamp in time.tolist()
            if stamp % fixed_interval == 0
        )
    else:
        # A recorded interval certifies only the lead-up to that settlement. A gap
        # between timestamps is never evidence of a change in cadence.
        hours = interval_hours if interval_hours is not None else (None for _ in time)
        coverage = Intervals(
            (stamp - int(interval * HOUR) + 1, stamp + 1)
            for stamp, interval in zip(time.tolist(), hours, strict=True)
            if interval is not None and np.isfinite(interval) and interval > 0
        )
    return Funding(time, np.asarray(rate, float), np.asarray(mark, float), coverage)


def load(root, instrument, start, end, as_of):
    """Stored settlements around a range. Venue times differ from the hour by milliseconds."""
    exchange = instrument.split(":", 1)[0]
    margin = 24 * HOUR
    with crypto_store.existing(storage.for_root(root).database_for(exchange)) as con:
        rows = (
            con.execute(
                """SELECT (time_ms + 500) // 1000 AS second, funding::DOUBLE, mark::DOUBLE,
                          funding_interval_hours::DOUBLE
                FROM crypto_observations
                WHERE instrument=? AND feed='funding' AND funding IS NOT NULL
                  AND time_ms BETWEEN ? AND ? AND received_ns<=?
                QUALIFY row_number() OVER (PARTITION BY second ORDER BY received_ns DESC)=1
                ORDER BY second""",
                [instrument, (start - margin) // 1_000_000, (min(end, as_of) + margin) // 1_000_000, as_of],
            ).fetchall()
            if con is not None
            else []
        )  # fmt: skip
    time, rate, mark, hours = zip(*rows) if rows else ((), (), (), ())
    mark = [np.nan if value is None else value for value in mark]
    return settlements(
        np.array(time, np.int64) * SECOND,
        rate,
        mark,
        fixed_interval=FIXED_INTERVAL.get(exchange),
        interval_hours=hours,
    )
