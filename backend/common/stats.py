"""Shared empirical ranks, rank correlation and block-bootstrap helpers.

Quantiles and min/max range ranks are distinct statistics.
"""

from bisect import bisect_left, bisect_right
import math
from statistics import StatisticsError, correlation


def midpoint_percentile(value, sample, minimum=1, *, ordered=False):
    """Percentage below value, with half weight for ties. Works for out-of-sample values."""
    n = len(sample)
    if value is None or n < minimum or not n:
        return None
    if ordered:
        below = bisect_left(sample, value)
        ties = bisect_right(sample, value) - below
    else:
        below = sum(x < value for x in sample)
        ties = sum(x == value for x in sample)
    return 100 * (below + 0.5 * ties) / n


def quantile(ordered, q):
    """Linear-interpolation quantile of a sorted list (numpy's default method)."""
    if not ordered:
        return None
    position = (len(ordered) - 1) * q
    low = int(position)
    if low + 1 >= len(ordered):
        return ordered[low]
    return ordered[low] + (position - low) * (ordered[low + 1] - ordered[low])


def in_sample_rank_percentile(value, sample):
    """One-based average tie rank divided by n, as in pandas rank(pct=True)."""
    midpoint = midpoint_percentile(value, sample)
    return None if midpoint is None else midpoint + 50 / len(sample)


def spearman(xs, ys, *, minimum=3):
    """Rank correlation with average ties; None on short, mismatched or constant inputs."""
    if len(xs) < minimum or len(xs) != len(ys):
        return None
    try:
        # Python 3.12+ ranks both inputs with average ties, then computes Pearson correlation.
        return correlation(xs, ys, method="ranked")
    except StatisticsError:  # Constant series have no rank correlation.
        return None


def block_indices(n, block, reps, rng):
    """Circular moving-block bootstrap index matrix (reps x n)."""
    import numpy as np

    block = max(1, min(block, n))
    nb = math.ceil(n / block)
    starts = rng.integers(0, n, size=(reps, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]) % n
    return idx.reshape(reps, -1)[:, :n]


def bootstrap_mean(x, block, reps=2000, seed=11):
    """Circular block-bootstrap 95% confidence interval for the sample mean."""
    import numpy as np

    x = np.asarray(x, float)
    if len(x) < 5:
        return None
    rng = np.random.default_rng(seed)
    idx = block_indices(len(x), block, reps, rng)
    m = x[idx].mean(1)
    lo, hi = np.percentile(m, [2.5, 97.5])
    return float(lo), float(hi)
