"""Total resting quantity per price step across the whole tracked book.

The sampled books keep exact levels close to the price, which on a dense book is a
few dollars. This companion feed covers the rest of the range already held in memory.
"""

from math import ceil, floor, log10

LISTINGS = ("binance:spot:BTCUSDT", "binance:spot:ETHUSDT")
BIN_FRACTION = 1e-4
MAX_BINS = 100


def bin_unit(price):
    """Smallest 1, 2 or 5 multiple of a power of ten of at least one basis point."""
    target = price * BIN_FRACTION
    scale = 10.0 ** floor(log10(target))
    unit = next(m for m in (1, 2, 5, 10) if m * scale >= target * (1 - 1e-9)) * scale
    return float(f"{unit:.6g}")


def _totals(side, first, step, count, unit):
    """Dense totals outward from the best price. An observed empty step stays zero."""
    totals = [0.0] * count
    for price, quantity in side.items():
        index = (floor(float(price) / unit + 0.5) - first) * step
        if 0 <= index < count:
            totals[index] += float(quantity)
    return totals


def summarize(book):
    """Bins are centered on multiples of the unit. Partly known bins are left out."""
    bid, ask = map(float, book.best)
    unit = bin_unit((bid + ask) / 2)
    low, high = book.bounds
    low = float(min(book.bids) if low is None else low)
    high = float(max(book.asks) if high is None else high)
    bid_bin, ask_bin = (floor(price / unit + 0.5) for price in (bid, ask))
    bids = min(MAX_BINS, bid_bin - ceil(low / unit + 0.5) + 1)
    asks = min(MAX_BINS, floor(high / unit - 0.5) - ask_bin + 1)
    if bids < 1 or asks < 1:
        return None
    return dict(
        unit=unit,
        bid=bid,
        ask=ask,
        bid_bin=bid_bin,
        bids=_totals(book.bids, bid_bin, -1, bids, unit),
        ask_bin=ask_bin,
        asks=_totals(book.asks, ask_bin, 1, asks, unit),
    )
