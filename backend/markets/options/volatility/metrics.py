"""Trading volatility metrics: realized vol, constant-maturity IV, IV rank/percentile, vol-of-vol.

Pure and deterministic (no database, files or clock), like calculator.py. Every result is a dict
with a ``status``; a value exists only when ``status == 'ok'``. Insufficient or broken history
gives ``value = None`` and says why, never a zero.

Conventions
-----------
Realized volatility (RVn): n daily log returns of ONE dated futures contract's final
settlements, ``r_t = ln(S_t / S_{t-1})``; sample standard deviation (mean removed, n - 1),
annualized with sqrt(252) trading days, in percent:

    RVn = 100 * sqrt(252) * stdev(r_{t-n+1} .. r_t)

The n returns need n + 1 settlements on consecutive CME settlement sessions (pricing.cme_calendar):
a missing session breaks the window instead of silently becoming a multi-day return. Returns never
cross a roll: a contract's own settlements are used, whatever its rank on each date. This is the
same convention as the RV20 in pricing/contracts.py.

Implied volatility is annualized over calendar time (ACT/365 in calculator.py). The two
annualizations are each the market convention for their measure; IV - RV compares them as is.
"""

from datetime import date, timedelta
import math
import statistics

from backend.common.stats import midpoint_percentile

from backend.markets.pricing.cme_calendar import previous_session

TRADING_DAYS_PER_YEAR = 252
OK = "ok"
INSUFFICIENT = "insufficient_history"


def _day(value):
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _usable(value):
    return value is not None and math.isfinite(value)


def annualize(daily_sd, trading_days=TRADING_DAYS_PER_YEAR):
    """Daily standard deviation (decimal) -> annualized percent."""
    return 100.0 * daily_sd * math.sqrt(trading_days)


def consecutive_tail(series, previous=previous_session):
    """Longest tail of ``[(date, value)]`` (sorted, unique dates) on consecutive sessions with usable values."""
    tail = []
    for day, value in reversed(series):
        if not _usable(value) or (tail and previous(_day(tail[0][0])) != _day(day)):
            break
        tail.insert(0, (day, value))
    return tail


# Realized volatility ---------------------------------------------------------------------------
def realized_volatility(
    series,
    window,
    *,
    as_of=None,
    trading_days=TRADING_DAYS_PER_YEAR,
    previous=previous_session,
):
    """RV over ``window`` returns of one contract's settlements ``[(date, price)]``.

    ``as_of`` (a trading date): only settlements strictly before it are used, i.e. what was known
    while that date traded, and the last one must be the previous session (else ``stale``).
    """
    result = dict(
        window=window,
        value=None,
        required=window + 1,
        observations=0,
        start=None,
        end=None,
    )
    rows = sorted(((_day(d), p) for d, p in series), key=lambda r: r[0])
    if as_of is not None:
        as_of = _day(as_of)
        rows = [r for r in rows if r[0] < as_of]
    if not rows:
        return dict(result, status="no_settlements")
    result["end"] = rows[-1][0].isoformat()
    if as_of is not None and rows[-1][0] != previous(as_of):
        return dict(result, status="stale", expected=previous(as_of).isoformat())
    if any(p is not None and p <= 0 for _, p in rows[-window - 1 :]):
        return dict(result, status="non_positive_price")
    tail = consecutive_tail(rows, previous)
    result["observations"] = len(tail)
    if len(tail) < window + 1:
        # Enough rows but not on consecutive sessions -> a gap, else simply too little history.
        status = "gap" if len(rows) >= window + 1 else INSUFFICIENT
        return dict(
            result, status=status, start=tail[0][0].isoformat() if tail else None
        )
    window_rows = tail[-window - 1 :]
    returns = [math.log(b / a) for (_, a), (_, b) in zip(window_rows, window_rows[1:])]
    sd = statistics.stdev(returns) if len(returns) > 1 else None
    if sd is None:
        return dict(result, status=INSUFFICIENT)
    return dict(
        result,
        status=OK,
        value=annualize(sd, trading_days),
        start=window_rows[0][0].isoformat(),
    )


def realized_set(series, windows, **kw):
    return {f"rv{w}": realized_volatility(series, w, **kw) for w in windows}


def iv_minus_rv(iv, rv):
    """(spread, ratio) in vol points / multiple; None unless both are usable (ratio needs RV > 0)."""
    if not (_usable(iv) and _usable(rv)):
        return None, None
    return iv - rv, (iv / rv if rv > 0 else None)


# Constant-maturity implied volatility -----------------------------------------------------------
def constant_maturity(points, target_days, *, min_dte=0.0, max_flat_days=0.0):
    """Interpolate annualized vols ``[(dte_days, vol_pct)]`` to ``target_days``, linear in total variance.

        w(t) = sigma(t)^2 * t,   w(T) = w1 + (w2 - w1) * (T - t1) / (t2 - t1),   sigma(T) = sqrt(w(T) / T)

    Points under ``min_dte`` (noisy near expiry) are ignored. With no expiry on one side the nearest
    vol is held flat, only within ``max_flat_days`` of the target (flagged); farther is unavailable.
    """
    eligible = sorted(
        (t, v)
        for t, v in points
        if _usable(t) and _usable(v) and v > 0 and t >= min_dte
    )
    result = dict(days=target_days, value=None, legs=[], flags=[])
    if not eligible:
        return dict(result, status="no_eligible_expiry")
    below = [p for p in eligible if p[0] <= target_days]
    above = [p for p in eligible if p[0] >= target_days]
    if below and above:
        (t1, v1), (t2, v2) = below[-1], above[0]
        if t1 == t2:
            return dict(result, status=OK, value=v1, legs=[t1])
        w1, w2 = (v1 / 100) ** 2 * t1, (v2 / 100) ** 2 * t2
        w = w1 + (w2 - w1) * (target_days - t1) / (t2 - t1)
        if w <= 0:
            return dict(result, status="negative_variance", legs=[t1, t2])
        return dict(
            result, status=OK, value=100.0 * math.sqrt(w / target_days), legs=[t1, t2]
        )
    t, v = above[0] if above else below[-1]
    if abs(t - target_days) > max_flat_days:
        return dict(result, status="not_bracketed", legs=[t])
    return dict(
        result,
        status=OK,
        value=v,
        legs=[t],
        flags=["flat_short_end" if above else "flat_long_end"],
    )


# IV rank and percentile ----------------------------------------------------------------------------
def relative_range(current, low, high):
    """Position within the observed range, as a percentage."""
    return 100 * (current - low) / (high - low) if high > low else None


def rank_and_percentile(history, *, as_of, days=None, min_observations=1):
    """IV rank and percentile of the value on ``as_of`` within a trailing window of daily ``[(date, iv)]``.

    window   (as_of - days, as_of], calendar days; ``days=None`` = all available history.
    rank       = 100 * (current - min) / (max - min)
    percentile = 100 * (count(v < current) + 0.5 * count(v == current)) / n   (current included,
                 average ties: the pricing/contracts.py convention)
    Fewer than ``min_observations`` usable values in the window -> ``insufficient_history``.
    """
    as_of = _day(as_of)
    start = as_of - timedelta(days=days) if days else None
    window = [
        (_day(d), v)
        for d, v in history
        if _usable(v) and _day(d) <= as_of and (start is None or _day(d) > start)
    ]
    current = next((v for d, v in window if d == as_of), None)
    result = dict(
        days=days,
        observations=len(window),
        required=min_observations,
        current=current,
        start=min(d for d, _ in window).isoformat() if window else None,
        end=as_of.isoformat(),
        rank=None,
        percentile=None,
        min=None,
        max=None,
    )
    if current is None:
        return dict(result, status="no_current_value")
    if len(window) < min_observations:
        return dict(result, status=INSUFFICIENT)
    values = [v for _, v in window]
    low, high = min(values), max(values)
    percentile = midpoint_percentile(current, values)
    rank = relative_range(current, low, high)
    return dict(
        result,
        status=OK if rank is not None else "flat_history",
        rank=rank,
        percentile=percentile,
        min=low,
        max=high,
    )


# Vol-of-vol -------------------------------------------------------------------------------------
def vol_of_vol(
    history,
    window=20,
    *,
    as_of=None,
    trading_days=TRADING_DAYS_PER_YEAR,
    previous=previous_session,
):
    """Historical vol-of-vol of a daily IV series ``[(date, iv_pct)]`` over ``window`` daily changes.

    value  = 100 * sqrt(252) * stdev(ln(IV_t / IV_{t-1}))   annualized percent (like RV, applied to IV)
    points = stdev(IV_t - IV_{t-1})                         typical daily move, vol points
    Needs ``window + 1`` values on consecutive sessions ending at ``as_of`` (default: the last date).
    """
    rows = sorted(((_day(d), v) for d, v in history), key=lambda r: r[0])
    if as_of is not None:
        rows = [r for r in rows if r[0] <= _day(as_of)]
    result = dict(
        window=window,
        value=None,
        points=None,
        required=window + 1,
        observations=0,
        start=None,
        end=rows[-1][0].isoformat() if rows else None,
    )
    if as_of is not None and (not rows or rows[-1][0] != _day(as_of)):
        return dict(result, status="no_current_value")
    tail = consecutive_tail(
        [(d, v if _usable(v) and v > 0 else None) for d, v in rows], previous
    )
    result["observations"] = len(tail)
    if len(tail) < window + 1:
        return dict(result, status=INSUFFICIENT if len(rows) < window + 1 else "gap")
    tail = tail[-window - 1 :]
    logs = [math.log(b / a) for (_, a), (_, b) in zip(tail, tail[1:])]
    points = [b - a for (_, a), (_, b) in zip(tail, tail[1:])]
    return dict(
        result,
        status=OK,
        value=annualize(statistics.stdev(logs), trading_days),
        points=statistics.stdev(points),
        start=tail[0][0].isoformat(),
    )
