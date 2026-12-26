"""Calculations of the research tools on dated values. Definitions follow docs/financial-conventions.md."""

from bisect import bisect_left
from datetime import date, timedelta
from math import isfinite, log, sqrt
from statistics import StatisticsError, correlation, fmean, stdev

from backend.common.stats import midpoint_percentile, spearman
from backend.common.seasonal_dates import shift_year

PERIODS = {"daily": 252, "weekly": 52, "monthly": 12, "quarterly": 4, "annual": 1}


def finite(points):
    return [(d, float(v)) for d, v in points if v is not None and isfinite(v)]


def window(points, start=None, end=None):
    return [
        (d, v)
        for d, v in points
        if (not start or d[:10] >= start) and (not end or d[:10] <= end)
    ]


def nearest(days, target, tolerance):
    at = bisect_left(days, target)
    candidates = [days[i] for i in (at - 1, at) if 0 <= i < len(days)]
    best = min(candidates, key=lambda d: abs((d - target).days), default=None)
    return best if best and abs((best - target).days) <= tolerance else None


def seasonal(points, frequency, years=5):
    """The latest value against the observation closest to the same calendar date in each prior year."""
    values = {date.fromisoformat(d[:10]): v for d, v in finite(points)}
    if not values or frequency not in ("daily", "weekly", "monthly", "quarterly"):
        return None
    days = sorted(values)
    latest = days[-1]
    tolerance = {"daily": 4, "weekly": 4, "monthly": 15, "quarterly": 45}[frequency]
    matched = []
    for back in range(1, years + 1):
        found = nearest(days, shift_year(latest, back), tolerance)
        if found:
            matched.append((found, values[found]))
    if not matched:
        return None
    sample = [v for _, v in matched]
    mean = fmean(sample)
    return {
        "date": latest.isoformat(),
        "value": values[latest],
        "years_requested": years,
        "years_found": len(matched),
        "matched_observations": [
            {"date": d.isoformat(), "value": v} for d, v in matched
        ],
        "seasonal_average": mean,
        "seasonal_minimum": min(sample),
        "seasonal_maximum": max(sample),
        "difference": values[latest] - mean,
        "difference_percent": 100 * (values[latest] - mean) / mean if mean else None,
        "method": "Mean of the observation nearest the same calendar date in each prior year. The latest value is excluded.",
    }


def distribution(points):
    """Where the latest value sits in the sample, which includes it."""
    sample = finite(points)
    if not sample:
        return None
    values = [v for _, v in sample]
    latest = values[-1]
    deviation = stdev(values) if len(values) > 1 else None
    low, high = min(sample, key=lambda p: p[1]), max(sample, key=lambda p: p[1])
    return {
        "observations": len(values),
        "first_date": sample[0][0],
        "latest_date": sample[-1][0],
        "latest": latest,
        "mean": fmean(values),
        "median": sorted(values)[len(values) // 2]
        if len(values) % 2
        else fmean(sorted(values)[len(values) // 2 - 1 : len(values) // 2 + 1]),
        "standard_deviation": deviation,
        "z_score": (latest - fmean(values)) / deviation if deviation else None,
        "percentile": midpoint_percentile(latest, values),
        "minimum": {"date": low[0], "value": low[1]},
        "maximum": {"date": high[0], "value": high[1]},
        "method": "Midpoint empirical percentile (half weight for ties) and sample z-score. The latest value is in the sample.",
    }


def changes(points, frequency):
    sample = finite(points)
    if len(sample) < 2:
        return None
    latest_day, latest = sample[-1]
    result = {
        "previous": {
            "date": sample[-2][0],
            "value": sample[-2][1],
            "change": latest - sample[-2][1],
        }
    }
    values = {date.fromisoformat(d[:10]): v for d, v in sample}
    days = sorted(values)
    tolerance = {"daily": 4, "weekly": 4, "monthly": 15, "quarterly": 45}.get(
        frequency, 5
    )
    before = nearest(
        days, shift_year(date.fromisoformat(latest_day[:10]), 1), tolerance
    )
    if before:
        base = values[before]
        result["year_ago"] = {
            "date": before.isoformat(),
            "value": base,
            "change": latest - base,
            "change_percent": 100 * (latest / base - 1) if base else None,
        }
    return result


def realized_volatility(returns, periods):
    """Annualized sample deviation of log returns, in percent."""
    sample = [log(1 + r) for r in returns if r is not None and r > -1]
    return 100 * stdev(sample) * sqrt(periods) if len(sample) > 1 else None


def aligned_changes(series, transform):
    """Changes between consecutive dates that every series observed.

    ``series`` maps a name to ``[(date, value, segment)]``. A change is only taken within one segment, so a break in a
    chained price never becomes a return. ``transform``: return, change or level, for all series or per name.
    """
    kinds = (
        transform if isinstance(transform, dict) else dict.fromkeys(series, transform)
    )
    maps = {
        name: {d[:10]: (v, segment) for d, v, segment in points if v is not None}
        for name, points in series.items()
    }
    common = sorted(set.intersection(*(set(m) for m in maps.values()))) if maps else []
    if set(kinds.values()) == {"level"}:
        return (
            common,
            {n: [(d, m[d][0]) for d in common] for n, m in maps.items()},
            common,
        )
    out, used = {name: [] for name in maps}, []
    for before, day in zip(common, common[1:]):
        row = {}
        for name, values in maps.items():
            (a, first), (b, second) = values[before], values[day]
            if kinds[name] == "return":
                if first != second or a <= 0 or b <= 0:
                    break
                row[name] = b / a - 1
            else:
                row[name] = b if kinds[name] == "level" else b - a
        else:
            used.append(day)
            for name, value in row.items():
                out[name].append((day, value))
    return used, out, common


def correlations(columns):
    names = list(columns)
    rows = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            xs, ys = [v for _, v in columns[a]], [v for _, v in columns[b]]
            try:
                pearson = correlation(xs, ys) if len(xs) >= 3 else None
            except StatisticsError:
                pearson = None
            rows.append(
                {
                    "a": a,
                    "b": b,
                    "pearson": pearson,
                    "spearman": spearman(xs, ys),
                    "observations": len(xs),
                }
            )
    return rows


def days_between(first, last):
    return (date.fromisoformat(last[:10]) - date.fromisoformat(first[:10])).days + 1


def missing_dates(days, first=None, last=None):
    if not days:
        return []
    have = set(days)
    start = date.fromisoformat(first or min(have))
    span = (date.fromisoformat(last or max(have)) - start).days + 1
    wanted = ((start + timedelta(days=i)).isoformat() for i in range(span))
    return [d for d in wanted if d not in have]
