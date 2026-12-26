"""Descriptive statistics for market reactions."""

import math
import statistics

PERCENTILES = (5, 10, 25, 50, 75, 90, 95)


def percentile(ordered, q):
    """Linear interpolation between closest ranks (numpy's default)."""
    if not ordered:
        return None
    position = (len(ordered) - 1) * q / 100
    low = math.floor(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def sample_level(n, cfg):
    if n == 0:
        return "none"
    if n < cfg["min_sample"]:
        return "insufficient"
    return "small" if n < cfg["warn_sample"] else "ok"


def summarize(values, cfg, win="up"):
    """Summary of reactions; statistics are withheld below min_sample."""
    values = [v for v in values if v is not None and math.isfinite(v)]
    n = len(values)
    level = sample_level(n, cfg)
    result = dict(n=n, sample=level)
    if level in ("none", "insufficient"):
        return result
    ordered = sorted(values)
    mean = statistics.fmean(values)
    std = statistics.stdev(values) if n > 1 else None
    se = std / math.sqrt(n) if std else None
    wins = sum(1 for v in values if (v > 0 if win == "up" else v < 0))
    result.update(
        median=_r(statistics.median(values)),
        mean=_r(mean),
        std=_r(std),
        se=_r(se),
        t_stat=_r(mean / se) if se else None,
        win_rate=_r(100.0 * wins / n),
        wins=wins,
        zero=sum(1 for v in values if v == 0),
        min=_r(ordered[0]),
        max=_r(ordered[-1]),
        percentiles={f"p{q}": _r(percentile(ordered, q)) for q in PERCENTILES},
    )
    return result


def _r(value, digits=6):
    return None if value is None else round(value, digits)
