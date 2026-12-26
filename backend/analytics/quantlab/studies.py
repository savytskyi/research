"""Descriptive historical studies and a single-position, close-to-close simulation."""

from bisect import bisect_left, bisect_right
from datetime import date, timedelta
import math
from statistics import fmean, median, variance

import numpy as np

from backend.analytics.events.reactions.study import correlation
from backend.analytics.inventory_intel.seasonal import rank_percentile
from backend.analytics.positioning_research.stats import (
    independent_count,
    mean_hac,
    p_normal,
)

from backend.markets.pricing.bar_editions import day_cutoff

from .dated_prices import DatedPrices, outcome as outcome
from .futures_roll import DELIVERY_MONTHS

HORIZONS = (1, 3, 5, 10, 20)
LAGS = (-5, -3, -1, 0, 1, 3, 5)
MIN_DISJOINT = 10
PERCENTILE_LOOKBACK_DAYS = 1095


def stats(values):
    return dict(
        n=len(values),
        mean=fmean(values) if values else None,
        median=median(values) if values else None,
        win=100 * sum(v > 0 for v in values) / len(values) if values else None,
    )


def price_coverage(prices, start, end, rate=False):
    dated = isinstance(prices, DatedPrices)
    cutoff = day_cutoff(end) if dated else None
    indices = range(
        bisect_left(prices.sessions, start), bisect_right(prices.sessions, end)
    )
    valid = []
    non_positive = unverified_contracts = missing_roll_closes = 0
    market = prices.market if dated else None
    for i in indices:
        day = prices.sessions[i]
        if dated:
            contract = prices.contract_at(i, cutoff)
            mark = prices.close(contract, day, cutoff)
            if market is not None:
                unverified_contracts += contract is None
                if i and contract is not None:
                    previous = prices.contract_at(i - 1, cutoff)
                    if previous is not None and previous != contract:
                        outgoing = prices.close(previous, day, cutoff)
                        missing_roll_closes += any(
                            close is None or not math.isfinite(close)
                            for close in (outgoing, mark)
                        )
        else:
            mark = prices.price[i]
        if mark is not None and math.isfinite(mark):
            if rate or mark > 0:
                valid.append(prices.sessions[i])
            else:
                non_positive += 1
    return dict(
        first=valid[0] if valid else None,
        last=valid[-1] if valid else None,
        observed=len(valid),
        expected=len(indices),
        **({"non_positive_prices": non_positive} if non_positive else {}),
        **(
            {"unverified_contract_sessions": unverified_contracts}
            if unverified_contracts
            else {}
        ),
        **(
            {"missing_roll_close_sessions": missing_roll_closes}
            if missing_roll_closes
            else {}
        ),
        **(
            {"unsupported_contract_schedule": True}
            if market is not None and market not in DELIVERY_MONTHS
            else {}
        ),
        **({"availability_required": True} if dated and indices else {}),
    )


def score_signals(raw, mode):
    """Rank against 26 or more distinct dates in the preceding 1,095 days.

    Include the date exactly 1,095 days before the signal and exclude the signal
    date itself. The last supplied value on each date represents that date.
    """
    grouped = {}
    for day, value in raw:
        grouped[day] = value
    history = sorted(grouped.items())
    dates = [d for d, _ in history]
    for i, (day, value) in enumerate(history):
        if mode == "threshold":
            yield day, value, value
        else:
            lower = str(
                date.fromisoformat(day) - timedelta(days=PERCENTILE_LOOKBACK_DAYS)
            )
            earlier = [v for _, v in history[bisect_left(dates, lower) : i]]
            if len(earlier) >= 26:
                yield day, value, rank_percentile(earlier, value)


def compare(value, op, threshold):
    return value <= threshold if op == "below" else value >= threshold


def entries(prices, scored, start, end):
    by_entry = {}
    for day, value, score in scored:
        if not start <= day <= end or (i := prices.first_after(day)) is None:
            continue
        execution = prices.sessions[i]
        if (
            execution <= end
            and (date.fromisoformat(execution) - date.fromisoformat(day)).days <= 7
        ):
            by_entry[i] = (day, value, score)
    return by_entry


def return_sample(prices, candidates, op, threshold, horizon, end):
    """Complete outcomes indexed by the actual entry session."""
    return [
        (i, compare(score, op, threshold), result)
        for i, (_, _, score) in sorted(candidates.items())
        if (result := outcome(prices, i, horizon, end)) is not None
    ]


def mean_effect(difference, contributions, horizon):
    """Newey–West interval on session-spaced, centered influence contributions."""
    lag = max(5, 2 * horizon - 1)
    effect = dict(mean_difference=difference, ci95=None, p=None, lag_sessions=lag)
    if contributions is not None and (estimate := mean_hac(contributions, lag)):
        se = estimate[1]
        if math.isfinite(se) and se > 0:
            effect.update(
                ci95=[difference - 1.96 * se, difference + 1.96 * se],
                p=p_normal(difference / se),
            )
    return effect


def conditional_comparison(sample, horizon):
    selected = [(i, value) for i, match, value in sample if match]
    others = [(i, value) for i, match, value in sample if not match]
    overlap = dict(
        eligible=independent_count([i for i, _, _ in sample], horizon),
        matched=independent_count([i for i, _ in selected], horizon),
        nonmatched=independent_count([i for i, _ in others], horizon),
    )
    matched, nonmatched = (
        [value for _, value in selected],
        [value for _, value in others],
    )
    difference = fmean(matched) - fmean(nonmatched) if matched and nonmatched else None
    standardized, contributions = None, None
    if len(matched) >= 2 and len(nonmatched) >= 2:
        pooled = (
            (len(matched) - 1) * variance(matched)
            + (len(nonmatched) - 1) * variance(nonmatched)
        ) / (len(sample) - 2)
        if pooled > 0:
            standardized = difference / math.sqrt(pooled)
    if min(overlap["matched"], overlap["nonmatched"]) >= MIN_DISJOINT:
        first = sample[0][0]
        size = sample[-1][0] - first + 1
        contributions = np.zeros(size)
        matched_mean, nonmatched_mean = fmean(matched), fmean(nonmatched)
        for i, value in selected:
            contributions[i - first] = (value - matched_mean) * size / len(selected)
        for i, value in others:
            contributions[i - first] = -(value - nonmatched_mean) * size / len(others)
    effect = mean_effect(difference, contributions, horizon)
    effect["standardized_mean_difference"] = standardized
    return dict(nonmatched=stats(nonmatched), overlap=overlap, effect=effect)


def conditional(prices, candidates, op, threshold, horizon, end):
    sample = return_sample(prices, candidates, op, threshold, horizon, end)
    rows = []
    for i, selected, result in sample:
        if selected:
            day, value, score = candidates[i]
            rows.append(
                dict(
                    signal=day,
                    value=value,
                    score=score,
                    entry=prices.sessions[i],
                    exit=prices.sessions[i + horizon],
                    result=result,
                )
            )
    comparison = conditional_comparison(sample, horizon)
    return dict(
        summary=stats([r["result"] for r in rows]),
        baseline=stats([value for _, _, value in sample]),
        matched=sum(
            compare(score, op, threshold) for _, _, score in candidates.values()
        ),
        nonoverlap=comparison["overlap"]["matched"],
        rows=rows,
        **comparison,
    )


def strategy(
    prices,
    candidates,
    op,
    threshold,
    horizon,
    end,
    side,
    bps,
    exit_op,
    exit_threshold,
    *,
    start=None,
    planned_close=None,
):
    dated = isinstance(prices, DatedPrices)
    if dated:
        prices = prices.as_traded(end)
    days = prices.sessions
    stop = bisect_right(days, end)
    lower = bisect_left(days, start) if start is not None else 0
    first_price = next(
        (i for i in range(lower, stop) if math.isfinite(prices.price[i])), stop
    )
    first = (
        first_price
        if start is not None
        else next((i for i in candidates if i >= first_price), stop)
    )
    if dated:
        # A later usable settlement cannot erase an earlier attempted entry.
        first_match = next(
            (
                i
                for i, (_, _, score) in sorted(candidates.items())
                if lower <= i < stop and compare(score, op, threshold)
            ),
            stop,
        )
        first = min(first, first_match)
    result = _simulate(
        prices,
        candidates,
        op,
        threshold,
        horizon,
        side,
        bps,
        exit_op,
        exit_threshold,
        first,
        stop,
        liquidate=bool(stop and days[stop - 1] == planned_close),
    )
    benchmark = None
    if len(result["curve"]) >= 2:
        last = first + len(result["curve"]) - 1
        passive = _simulate(
            prices,
            {first: (days[first], 0, 0)},
            "above",
            0,
            last - first,
            "long",
            bps,
            None,
            0,
            first,
            last + 1,
        )
        if passive["status"] == "complete":
            benchmark = dict(
                name="Passive long",
                start=days[first],
                end=days[last],
                status="complete",
                cumulative=passive["cumulative"],
                excess=result["cumulative"] - passive["cumulative"]
                if result["status"] == "complete"
                else None,
                drawdown=passive["drawdown"],
                curve=passive["curve"],
            )
    return dict(**result, benchmark=benchmark)


def _simulate(
    prices,
    candidates,
    op,
    threshold,
    horizon,
    side,
    bps,
    exit_op,
    exit_threshold,
    first,
    stop,
    *,
    liquidate=False,
):
    # Fully collateralized illustration with daily rebalancing, one position at a time.
    cost = bps / 10_000
    sign = 1 if side == "long" else -1
    curve, trades = [], []
    days = prices.sessions
    net = 1.0
    peak = 1.0
    drawdown = 0.0
    entry = entry_signal = starting_equity = (
        None  # the open position: entry index, its signal, equity at entry
    )
    status = "complete"
    for i in range(first, stop):
        final = liquidate and i == stop - 1
        signal = candidates.get(i)
        if entry is not None:
            daily = prices.trade_ret[i]
            if not math.isfinite(daily) or not prices.price[i] > 0:
                non_positive = getattr(prices, "non_positive", None)
                status = (
                    "non_positive_price"
                    if (non_positive is not None and non_positive[i])
                    or prices.price[i] <= 0
                    else "missing"
                )
                break
            net *= max(0.0, 1 + sign * math.expm1(daily))
            exit_signal = (
                signal and exit_op and compare(signal[2], exit_op, exit_threshold)
            )
            if i - entry >= horizon or exit_signal or net == 0 or final:
                net *= 1 - cost
                trades.append(
                    dict(
                        signal=entry_signal,
                        entry=days[entry],
                        exit=days[i],
                        result=100 * (net / starting_equity - 1),
                    )
                )
                entry = None
            elif prices.roll[i]:
                net *= (1 - cost) ** 2
        elif signal and compare(signal[2], op, threshold) and not final:
            if not prices.price[i] > 0:
                status = "non_positive_price" if prices.price[i] <= 0 else "missing"
                break
            entry, entry_signal, starting_equity = i, signal[0], net
            net *= 1 - cost
        curve.append(dict(date=days[i], value=100 * (net - 1)))
        if net > peak:
            peak = net
        elif peak > 0:
            drawdown = max(drawdown, 100 * (peak - net) / peak)
        if net == 0:
            status = "depleted"
            break
    if status == "complete" and entry is not None:
        status = "open"
    return dict(
        summary=stats([r["result"] for r in trades]),
        rows=trades,
        curve=curve,
        status=status,
        cumulative=curve[-1]["value"] if curve else None,
        drawdown=drawdown if curve else None,
    )


def event_study(prices, releases, start, end):
    rows = []
    for day, basis in releases:
        if not start <= day <= end:
            continue
        before = bisect_left(prices.sessions, day) - 1
        after = prices.first_after(day)
        if before < 0 or after is None:
            continue
        values = {
            str(h): outcome(prices, before, after - before + h - 1, end)
            for h in HORIZONS
        }
        rows.append(dict(date=day, basis=basis, values=values))
    return dict(
        releases=sum(start <= day <= end for day, _ in releases),
        rows=rows,
        horizons=[
            dict(
                horizon=h,
                **stats(
                    [
                        r["values"][str(h)]
                        for r in rows
                        if r["values"][str(h)] is not None
                    ]
                ),
            )
            for h in HORIZONS
        ],
    )


def cross_market(x, y, start, end, window, x_rate=False, y_rate=False):
    # Compare identical date intervals. A weekend is included on both sides, and no null return is filled.
    days = sorted(set(x.sessions) & set(y.sessions))
    days = [d for d in days if start <= d <= end]

    def paired_return(before, after, cutoff):
        pair = []
        for prices, is_rate in ((x, x_rate), (y, y_rate)):
            i, j = prices.index[before], prices.index[after]
            if isinstance(prices, DatedPrices):
                pair.append(outcome(prices, i, j - i, cutoff))
                continue
            value = prices.forward(i, j - i)
            pair.append(
                None
                if value is None
                else 100 * (value[0] if is_rate else math.expm1(value[0]))
            )
        return pair

    intervals = list(zip(days, days[1:]))
    returns = [paired_return(before, after, end) for before, after in intervals]
    pairs = [
        dict(date=d, x=a, y=b)
        for d, (a, b) in zip(days[1:], returns)
        if a is not None and b is not None
    ]
    r, slope, n = correlation(returns)
    fit = []
    if slope is not None:
        xs = [p["x"] for p in pairs]
        intercept = fmean(p["y"] for p in pairs) - slope * fmean(xs)
        fit = [dict(x=v, y=intercept + slope * v) for v in (min(xs), max(xs))]
    rolling = []
    dated = isinstance(x, DatedPrices) or isinstance(y, DatedPrices)
    for i in range(window, len(returns) + 1):
        cutoff = days[i]
        sample = (
            [paired_return(a, b, cutoff) for a, b in intervals[i - window : i]]
            if dated and cutoff != end
            else returns[i - window : i]
        )
        rr, _, count = correlation(sample)
        rolling.append(dict(date=cutoff, value=rr if count == window else None))
    lead = []
    for lag in LAGS:
        rr, _, count = correlation(
            [
                (returns[i][0], returns[i + lag][1])
                for i in range(max(0, -lag), len(returns) - max(0, lag))
            ]
        )
        lead.append(dict(lag=lag, r=rr, n=count))
    return dict(
        r=r,
        slope=slope,
        n=n,
        expected=len(returns),
        pairs=pairs,
        fit=fit,
        rolling=rolling,
        lead=lead,
    )
