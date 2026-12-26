"""Pure statistics for Market Structure. Inputs are [(date, value, extra)] observations sorted by date.

Nothing here fills a missing price, joins two bases or infers a contract. Every function returns a reason when
it cannot produce a value.
"""

from datetime import date, timedelta
from functools import lru_cache
import math
import statistics

from backend.analytics.rank_stats import spearman as spearman
from backend.common.stats import midpoint_percentile, quantile

percentile = midpoint_percentile


def day(value):
    """ISO date; a monthly period (YYYY-MM) is its first day."""
    return value if isinstance(value, date) else _parse(str(value)[:10])


@lru_cache(maxsize=65536)
def _parse(text):
    return date.fromisoformat(text + "-01" if len(text) == 7 else text)


def valid(points):
    return [p for p in points if p["value"] is not None and math.isfinite(p["value"])]


def previous_change(points, gap_days):
    """Change against the previous valid observation (the prior session). Flags a gap and a leg change (roll)."""
    pts = valid(points)
    if len(pts) < 2:
        return dict(
            value=None,
            baseline_date=None,
            roll=False,
            reason="Fewer than two observations",
        )
    now, before = pts[-1], pts[-2]
    gap = (day(now["date"]) - day(before["date"])).days
    if gap > gap_days:
        return dict(
            value=None,
            baseline_date=before["date"],
            roll=False,
            reason=f"Previous observation is {gap} days earlier (limit {gap_days})",
        )
    return dict(
        value=now["value"] - before["value"],
        baseline_date=before["date"],
        roll=now.get("legs") is not None and now.get("legs") != before.get("legs"),
        reason=None,
    )


def baseline_on_or_before(points, target, tolerance_days):
    """Latest valid observation on or before ``target`` and no more than ``tolerance_days`` earlier."""
    for p in reversed(valid(points)):
        d = day(p["date"])
        if d <= target:
            return p if (target - d).days <= tolerance_days else None
    return None


def calendar_change(points, days, tolerance_days):
    """Change over a calendar window (one week = 7 days); the baseline is the nearest prior observation within
    the tolerance, as the contract curve's 1W change does."""
    pts = valid(points)
    if not pts:
        return dict(
            value=None, baseline_date=None, roll=False, reason="No observations"
        )
    now = pts[-1]
    target = day(now["date"]) - timedelta(days=days)
    base = baseline_on_or_before(pts[:-1], target, tolerance_days)
    if base is None:
        return dict(
            value=None,
            baseline_date=None,
            target_date=target.isoformat(),
            roll=False,
            reason=f"No observation within {tolerance_days} days before {target.isoformat()}",
        )
    return dict(
        value=now["value"] - base["value"],
        baseline_date=base["date"],
        target_date=target.isoformat(),
        roll=now.get("legs") is not None and now.get("legs") != base.get("legs"),
        reason=None,
    )


def window(points, end, years):
    """Valid values in the trailing window ending at ``end`` (inclusive); ``years=None`` = full history."""
    end = day(end)
    start = None if years is None else end - timedelta(days=round(365.25 * years))
    return [
        p["value"]
        for p in valid(points)
        if day(p["date"]) <= end and (start is None or day(p["date"]) > start)
    ]


def same_season(points, end, years, window_days):
    """Values within ``window_days`` of the same calendar day in the trailing ``years`` (None = all) ending at ``end``."""
    end = day(end)
    start = None if years is None else end - timedelta(days=round(365.25 * years))
    target = end.timetuple().tm_yday
    out = []
    for p in valid(points):
        d = day(p["date"])
        if d > end or (start is not None and d <= start):
            continue
        gap = abs(d.timetuple().tm_yday - target)
        if min(gap, 365 - gap) <= window_days:
            out.append(p["value"])
    return out


def describe(values):
    if not values:
        return None
    ordered = sorted(values)
    return dict(
        n=len(ordered),
        min=ordered[0],
        p10=quantile(ordered, 0.1),
        p25=quantile(ordered, 0.25),
        median=quantile(ordered, 0.5),
        p75=quantile(ordered, 0.75),
        p90=quantile(ordered, 0.9),
        max=ordered[-1],
        mean=statistics.fmean(ordered),
        std=statistics.stdev(ordered) if len(ordered) > 1 else None,
    )


def histogram(values, bins):
    if len(values) < 2:
        return []
    low, high = min(values), max(values)
    if high == low:
        return [dict(low=low, high=high, count=len(values))]
    width = (high - low) / bins
    counts = [0] * bins
    for v in values:
        counts[min(int((v - low) / width), bins - 1)] += 1
    return [
        dict(low=low + i * width, high=low + (i + 1) * width, count=c)
        for i, c in enumerate(counts)
    ]


def trend(points, observations, minimum, max_span_days, t_threshold):
    """Mean change per observation over the last ``observations`` valid values.

    rising / falling when the mean differs from zero with |t| >= threshold, flat otherwise. Spread levels are close to
    a random walk, so a regression of levels on time would call most driftless windows a trend. Changes between
    different legs are left out, and the number of such rolls inside the window is reported."""
    pts = valid(points)[-observations:]
    if len(pts) < minimum:
        return dict(
            direction="insufficient",
            slope=None,
            t=None,
            n=len(pts),
            rolls=0,
            reason=f"{len(pts)} observations (needs {minimum})",
        )
    span = (day(pts[-1]["date"]) - day(pts[0]["date"])).days
    if span > max_span_days:
        return dict(
            direction="insufficient",
            slope=None,
            t=None,
            n=len(pts),
            rolls=0,
            reason=f"Window spans {span} days (limit {max_span_days}): observations are too sparse",
        )
    pairs = list(zip(pts, pts[1:]))
    held = [
        (a, b)
        for a, b in pairs
        if a.get("legs") is None or a.get("legs") == b.get("legs")
    ]
    rolls = len(pairs) - len(held)
    if len(held) < minimum - 1:
        return dict(
            direction="insufficient",
            slope=None,
            t=None,
            n=len(pts),
            rolls=rolls,
            reason=f"{len(held)} changes of the same contracts (needs {minimum - 1})",
        )
    changes = [b["value"] - a["value"] for a, b in held]
    slope = statistics.fmean(changes)
    se = statistics.stdev(changes) / math.sqrt(len(changes))
    # Equal steps leave only rounding noise in the deviation.
    if se <= 1e-12 * max(abs(slope), 1e-300):
        t = math.copysign(math.inf, slope) if slope else 0.0
    else:
        t = slope / se
    direction = (
        "rising" if t >= t_threshold else "falling" if t <= -t_threshold else "flat"
    )
    return dict(
        direction=direction,
        slope=slope,
        t=None if math.isinf(t) else t,
        n=len(pts),
        rolls=rolls,
        start=pts[0]["date"],
        end=pts[-1]["date"],
        reason=None,
    )


def weekly_changes(points, days, tolerance_days):
    """Historical rank or spot changes using the calendar-week baseline."""
    return [
        current["value"] - baseline["value"]
        for current, baseline in weekly_pairs(points, days, tolerance_days)
    ]


def weekly_pairs(points, days, tolerance_days):
    """Valid observations and their latest comparable baseline at or before one calendar week."""

    pts = valid(points)
    dates = [day(p["date"]) for p in pts]
    j = 0
    for i, p in enumerate(pts):
        target = dates[i] - timedelta(days=days)
        while j < i and dates[j] <= target:
            j += 1
        k = j - 1
        if k >= 0 and (target - dates[k]).days <= tolerance_days:
            yield p, pts[k]


def seasonality(points):
    by_month = {}
    for p in valid(points):
        by_month.setdefault(day(p["date"]).month, []).append(p["value"])
    return [dict(month=m, **describe(v)) for m, v in sorted(by_month.items())]


def seasonal_deviation(points, years, min_years, tolerance_days):
    """Each weekly value minus the average of the same calendar week in the prior ``years`` years.

    The same-week match is the observation nearest the same calendar date (± tolerance) in each prior year,
    as Inventory Intelligence aligns weeks. Weeks with fewer than ``min_years`` matches are dropped."""
    pts = valid(points)
    by_day = {day(p["date"]): p["value"] for p in pts}
    days = sorted(by_day)
    output = []
    for d in days:
        matches = []
        for back in range(1, years + 1):
            try:
                anchor = d.replace(year=d.year - back)
            except ValueError:
                anchor = d.replace(year=d.year - back, day=28)
            near = [
                c
                for c in (
                    anchor + timedelta(days=o)
                    for o in range(-tolerance_days, tolerance_days + 1)
                )
                if c in by_day
            ]
            if near:
                matches.append(by_day[min(near, key=lambda c: abs((c - anchor).days))])
        if len(matches) >= min_years:
            output.append(
                dict(date=d.isoformat(), value=by_day[d] - statistics.fmean(matches))
            )
    return output


def rolling_mean(points, weeks):
    pts = valid(points)
    output = []
    for i in range(weeks - 1, len(pts)):
        chunk = pts[i - weeks + 1 : i + 1]
        if (day(chunk[-1]["date"]) - day(chunk[0]["date"])).days <= 7 * weeks:
            output.append(
                dict(
                    date=chunk[-1]["date"],
                    value=statistics.fmean(p["value"] for p in chunk),
                )
            )
    return output


def matched(fundamental, spread, tolerance_days):
    """Pairs (date, fundamental, spread): the spread observation on or before each fundamental date, within the
    tolerance. A weekly inventory dated Friday meets that Friday's (or the latest earlier) settlement."""
    spread_pts = valid(spread)
    pairs, j = [], 0
    for f in valid(fundamental):
        d = day(f["date"])
        while j < len(spread_pts) and day(spread_pts[j]["date"]) <= d:
            j += 1
        if j and (d - day(spread_pts[j - 1]["date"])).days <= tolerance_days:
            pairs.append((f["date"], f["value"], spread_pts[j - 1]["value"]))
    return pairs


def lagged_changes(pairs, lag):
    return [
        (pairs[i][0], pairs[i][1] - pairs[i - lag][1], pairs[i][2] - pairs[i - lag][2])
        for i in range(lag, len(pairs))
        if (day(pairs[i][0]) - day(pairs[i - lag][0])).days <= 7 * lag + 3
    ]
