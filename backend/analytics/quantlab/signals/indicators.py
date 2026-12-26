"""Conventional technical indicators on arrays of completed bars.

Every value at index i uses bars up to i. Recursive averages are seeded with the
first observation and withheld until the seed's weight falls below about 0.3%, so
they do not depend on where the loaded history happens to begin.
"""

import numpy as np
import pandas as pd

SETTLE = 6  # e**-6 is 0.25%


def sma(values, period):
    return pd.Series(values).rolling(period).mean().to_numpy()


def _recursive(values, alpha):
    values = np.asarray(values, float)
    result = np.full(len(values), np.nan)
    known = np.flatnonzero(np.isfinite(values))
    if not len(known):
        return result
    first = known[0]
    smooth = pd.Series(values[first:]).ewm(alpha=alpha, adjust=False).mean().to_numpy()
    settled = int(np.ceil(SETTLE / alpha))
    result[first + settled :] = smooth[settled:]
    return result


def ema(values, period):
    return _recursive(values, 2 / (period + 1))


def wilder(values, period):
    return _recursive(values, 1 / period)


def highest(values, period):
    return pd.Series(values).rolling(period).max().to_numpy()


def lowest(values, period):
    return pd.Series(values).rolling(period).min().to_numpy()


def lagged(values, count):
    values = np.asarray(values, float)
    result = np.full(len(values), np.nan)
    if count < len(values):
        result[count:] = values[: len(values) - count]
    return result


def ratio(a, b):
    a, b = np.broadcast_arrays(np.asarray(a, float), np.asarray(b, float))
    return np.divide(a, b, out=np.full(a.shape, np.nan), where=b != 0)


def macd(close, fast, slow, signal):
    line = ema(close, fast) - ema(close, slow)
    trigger = ema(line, signal)
    return line, trigger, line - trigger


def rsi(close, period):
    change = np.diff(close, prepend=np.nan)
    gain = wilder(np.where(np.isnan(change), np.nan, np.maximum(change, 0)), period)
    loss = wilder(np.where(np.isnan(change), np.nan, np.maximum(-change, 0)), period)
    return 100 * ratio(gain, gain + loss)


def true_range(high, low, close):
    before = lagged(close, 1)
    result = np.maximum(high, before) - np.minimum(low, before)
    return result


def atr(high, low, close, period):
    return wilder(true_range(high, low, close), period)


def adx(high, low, close, period):
    """Wilder's ADX with the two directional indicators."""
    up, down = high - lagged(high, 1), lagged(low, 1) - low
    unknown = np.isnan(up)
    plus = np.where(unknown, np.nan, np.where((up > down) & (up > 0), up, 0))
    minus = np.where(unknown, np.nan, np.where((down > up) & (down > 0), down, 0))
    size = atr(high, low, close, period)
    plus_di = 100 * ratio(wilder(plus, period), size)
    minus_di = 100 * ratio(wilder(minus, period), size)
    strength = 100 * ratio(np.abs(plus_di - minus_di), plus_di + minus_di)
    return wilder(strength, period), plus_di, minus_di


def bollinger(close, period, width):
    middle = sma(close, period)
    # The window's own maximum and minimum detect a flat window exactly.
    flat = highest(close, period) == lowest(close, period)
    spread = np.where(flat, 0, pd.Series(close).rolling(period).std(ddof=0).to_numpy())
    return middle - width * spread, middle, middle + width * spread


def stochastic(high, low, close, period, smooth, signal):
    top, bottom = highest(high, period), lowest(low, period)
    k = sma(100 * ratio(close - bottom, top - bottom), smooth)
    return k, sma(k, signal)


def ichimoku(high, low, close, conversion, base, span, displacement):
    """Ichimoku values usable at each bar.

    Charts draw the spans ``displacement`` bars ahead and the lagging line the same
    distance back. The cloud in effect at bar i was therefore computed at
    i - displacement. The lagging comparison is the current close against the close
    ``displacement`` bars earlier. A lagging line read at its plotted position would
    be a future price, so it is not offered.
    """

    def midpoint(period):
        return (highest(high, period) + lowest(low, period)) / 2

    tenkan, kijun = midpoint(conversion), midpoint(base)
    lead_a, lead_b = (tenkan + kijun) / 2, midpoint(span)
    cloud_a, cloud_b = lagged(lead_a, displacement), lagged(lead_b, displacement)
    return dict(
        conversion=tenkan,
        base=kijun,
        cloud_a=cloud_a,
        cloud_b=cloud_b,
        cloud_top=np.maximum(cloud_a, cloud_b),
        cloud_bottom=np.minimum(cloud_a, cloud_b),
        lead_a=lead_a,
        lead_b=lead_b,
        lagging=np.asarray(close, float) - lagged(close, displacement),
    )


def above(a, b):
    """1, 0, or NaN where either side is unknown."""
    a, b = np.broadcast_arrays(np.asarray(a, float), np.asarray(b, float))
    return np.where(np.isnan(a) | np.isnan(b), np.nan, (a > b).astype(float))


def crossed(a, b):
    """1 on the bar where a moves from at or below b to above it."""
    now = above(a, b)
    a, b = np.broadcast_arrays(np.asarray(a, float), np.asarray(b, float))
    before = above(lagged(a, 1), lagged(b, 1))
    unknown = np.isnan(now) | np.isnan(before)
    return np.where(unknown, np.nan, ((now == 1) & (before == 0)).astype(float))


def strictly_below(a, b):
    return above(b, a)
