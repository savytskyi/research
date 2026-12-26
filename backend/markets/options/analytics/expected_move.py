"""Shared move measures in underlying price units (before any multiplier)."""

from math import isfinite, sqrt


def implied_move(price, iv, years):
    """Approximate one standard deviation. IV is annualized and expressed as a decimal."""
    if all(v is not None and isfinite(v) and v > 0 for v in (price, iv, years)):
        return price * iv * sqrt(years)
    return None


def nearest_pair(rows, price):
    """Nearest eligible same-strike call and put. Break ties at the lower strike."""
    if price is None or not isfinite(price) or price <= 0:
        return None
    return min(
        (row for row in rows if row.call is not None and row.put is not None),
        key=lambda row: (abs(row.strike - price), row.strike),
        default=None,
    )


def quoted_move(pair, price, flags):
    return dict(
        move=pair.call + pair.put,
        strike=pair.strike,
        distance_pct=100 * abs(pair.strike - price) / price,
        flags=flags,
    )
