"""Price rows, recorded reach and per-column averages for crypto depth views."""

from dataclasses import dataclass
from math import ceil, floor

import numpy as np

from backend.markets.book_analytics import Top
from backend.markets.crypto.model import HOUR
from backend.markets.crypto.order_book import price_tick

# Keep a thin book from stretching the default view far past the traded range.
MIN_PAD = 0.02
CADENCE_STEPS = (5000, 10_000, 15_000, 20_000, 30_000, 60_000)


@dataclass(frozen=True)
class Grid:
    """Evenly spaced price rows. `low` and `step` locate row centers.

    With a unit, every row holds the same number of price increments. Rows of
    uneven tick counts would draw bands that are absent from the book.
    """

    low: float
    step: float
    rows: int
    unit: float | None = None
    first: int = 0
    stride: int = 1

    @classmethod
    def fit(cls, low, high, rows, unit=None):
        if not unit:
            return cls(low, (high - low) / (rows - 1), rows)
        first, last = floor(low / unit + 0.5), floor(high / unit + 0.5)
        # A flat or very tight range still needs a drawable axis.
        if last - first < 2:
            first, last = first - 1, last + 1
        count = last - first + 1
        stride = max(1, ceil(count / rows))
        return cls(
            (first + (stride - 1) / 2) * unit,
            stride * unit,
            ceil(count / stride),
            unit,
            first,
            stride,
        )

    @property
    def bounds(self):
        if self.unit:
            return self.low - self.step / 2, self.low + (self.rows - 0.5) * self.step
        return self.low, self.low + (self.rows - 1) * self.step

    def sql(self, price):
        """Row expression. Callers must still discard rows outside the grid."""
        if self.unit:
            return (
                f"floor((floor({price} / {self.unit!r} + 0.5) - {self.first})"
                f" / {self.stride})::BIGINT"
            )
        return f"floor(({price} - {self.low!r}) / {self.step!r} + 0.5)::BIGINT"

    def row(self, price):
        if self.unit:
            bins = np.floor(price / self.unit + 0.5)
            return np.floor((bins - self.first) / self.stride).astype(np.int64)
        return np.floor((price - self.low) / self.step + 0.5).astype(np.int64)


def tick_size(item, bid, ask):
    """Native increment, including venues whose increment follows the price."""
    tick = price_tick(item, Top(bid, None, ask, None))
    return float(tick) if tick else None


def sample_array(con):
    """Time-ordered books as time, farthest bid, best bid, best ask, farthest ask."""
    columns = con.execute(
        "SELECT time_ms, bid_low, bid, ask, ask_high FROM samples ORDER BY time_ms"
    ).fetchnumpy()
    return np.column_stack(
        [
            np.asarray(columns[name], dtype=np.float64)
            for name in ("time_ms", "bid_low", "bid", "ask", "ask_high")
        ]
    )


def cadence_step(times, view):
    """Widen short-view columns to the cadence at which books were recorded.

    A five-second column cannot be filled by a feed that arrives every eighteen
    seconds. Real outages stay visible because only observed columns are drawn.
    """
    span = view.end - view.start
    limit = max(view.step, span // 120)
    steps = [step for step in CADENCE_STEPS if view.step <= step <= limit]
    if len(times) < 2 or not steps:
        return view.step

    def filled(step):
        return len(np.unique((times - view.start) // step)) * step / span

    target = 0.9 * filled(CADENCE_STEPS[-1])
    return next((step for step in steps if filled(step) >= target), steps[-1])


def recorded_reach(samples):
    """Typical distance from midprice to the farthest retained level on each side."""
    if not len(samples):
        return None
    mid = (samples[:, 2] + samples[:, 3]) / 2
    distances = [mid - samples[:, 1], samples[:, 4] - mid]
    return dict(
        samples=len(samples),
        price=[float(np.median(side)) for side in distances],
        bps=[float(np.median(side / mid)) * 1e4 for side in distances],
        max_bps=[float(np.max(side / mid)) * 1e4 for side in distances],
    )


def default_range(samples, trades):
    """Frame the price path plus the recorded reach around it."""
    low, high = trades
    if not len(samples):
        return low, high
    mid = (samples[:, 2] + samples[:, 3]) / 2
    path = [
        min(mid.min(), low if low is not None else np.inf),
        max(mid.max(), high if high is not None else -np.inf),
    ]
    limit = max(path[1] - path[0], MIN_PAD * float(np.median(mid)))
    # Frame what is recorded now. Older books of the window can be far thinner.
    recent = samples[samples[:, 0] > samples[-1, 0] - HOUR]
    pads = [min(limit, reach) for reach in recorded_reach(recent)["price"]]
    recorded = [
        min(samples[:, 1].min(), path[0]),
        max(samples[:, 4].max(), path[1]),
    ]
    return (
        float(max(path[0] - pads[0], recorded[0])),
        float(min(path[1] + pads[1], recorded[1])),
    )


def column_reach(samples, view):
    """Lowest and highest recorded price of each observed column."""
    if not len(samples):
        return []
    cols = ((samples[:, 0] - view.origin) // view.step).astype(np.int64)
    present, starts = np.unique(cols, return_index=True)
    lows = np.minimum.reduceat(samples[:, 1], starts)
    highs = np.maximum.reduceat(samples[:, 4], starts)
    return [
        [int(col), float(low), float(high)]
        for col, low, high in zip(present, lows, highs)
    ]


def row_exposure(samples, view, grid, cols):
    """Count the books in each column whose recorded range reached each row."""
    counts = np.zeros((2, cols, grid.rows + 1), dtype=np.int32)
    col = ((samples[:, 0] - view.origin) // view.step).astype(np.int64)
    for side, (near, far) in enumerate(((1, 2), (3, 4))):
        first, last = grid.row(samples[:, near]), grid.row(samples[:, far])
        seen = (last >= 0) & (first < grid.rows) & (col >= 0) & (col < cols)
        np.add.at(counts[side], (col[seen], first[seen].clip(0)), 1)
        np.add.at(counts[side], (col[seen], last[seen].clip(max=grid.rows - 1) + 1), -1)
    return counts.cumsum(axis=2)[:, :, :-1].transpose(0, 2, 1)


def level_exposure(samples, view, keys, prices, unit):
    """Count the books whose recorded range contained each (column, side) price."""

    def bins(values):
        return np.floor(values / unit + 0.5) if unit else values

    result = np.zeros(len(keys), dtype=np.int64)
    col = ((samples[:, 0] - view.origin) // view.step).astype(np.int64)
    prices = bins(prices)
    order = np.argsort(keys, kind="stable")
    edges = np.flatnonzero(np.diff(keys[order])) + 1
    for group in np.split(order, edges) if len(order) else ():
        key = keys[group[0]]
        books = slice(*np.searchsorted(col, [key // 2, key // 2 + 1]))
        near, far = (1, 2) if key % 2 == 0 else (3, 4)
        lows = np.sort(bins(samples[books, near]))
        highs = np.sort(bins(samples[books, far]))
        result[group] = np.searchsorted(
            lows, prices[group], side="right"
        ) - np.searchsorted(highs, prices[group], side="left")
    return result
