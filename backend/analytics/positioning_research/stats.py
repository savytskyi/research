"""Statistics for the positioning study (numpy only): HAC regressions, block bootstrap, intervals, multiple testing."""

import math

import numpy as np

from backend.common.regression import ols_hac as ols_hac, p_normal as p_normal
from backend.common.stats import (
    block_indices as block_indices,
    bootstrap_mean as bootstrap_mean,
    spearman as rank_correlation,
)


def mean_hac(x, lag):
    """Mean with a Newey-West standard error: (mean, se, t, p)."""
    r = (
        ols_hac(np.asarray(x, float), np.zeros((len(x), 0)), lag)
        if len(x) >= 10
        else None
    )
    if r is None:
        return None
    return float(r["beta"][0]), float(r["se"][0]), float(r["t"][0]), r["p"][0]


def bootstrap_diff(y, a, b, block, reps=2000, seed=7):
    """Block-bootstrap distribution of mean(y[a]) - mean(y[b]) over the time-ordered sample (a, b boolean masks).

    Returns (ci_low, ci_high, p two-sided) from the percentile interval and the share of draws on the other side of 0
    (doubled), or None when a group is too small in the draws."""
    y = np.asarray(y, float)
    a, b = np.asarray(a, bool), np.asarray(b, bool)
    rng = np.random.default_rng(seed)
    idx = block_indices(len(y), block, reps, rng)
    ya = y[idx]
    A, B = a[idx], b[idx]
    na, nb = A.sum(1), B.sum(1)
    ok = (na >= 3) & (nb >= 3)
    if ok.mean() < 0.9:
        return None
    ma = (ya * A).sum(1)[ok] / na[ok]
    mb = (ya * B).sum(1)[ok] / nb[ok]
    d = ma - mb
    lo, hi = np.percentile(d, [2.5, 97.5])
    obs = y[a].mean() - y[b].mean()
    # p: how often a re-centred draw is at least as extreme as the observed difference
    centred = d - d.mean()
    p = float((np.abs(centred) >= abs(obs)).mean())
    return float(lo), float(hi), max(p, 1.0 / reps)


def wilson(k, n, z=1.96):
    if n <= 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, c - h), min(1.0, c + h)


def binom_p(k, n, p0=0.5):
    """Two-sided exact binomial test p-value."""
    if n <= 0 or k < 0 or k > n:
        return None
    if p0 <= 0.0:
        return 1.0 if k == 0 else 0.0
    if p0 >= 1.0:
        return 1.0 if k == n else 0.0
    # Compute in log-space so large n (n >= 1030) never overflows int->float in math.comb.
    log_n_fact = math.lgamma(n + 1)
    log_p, log_q = math.log(p0), math.log(1.0 - p0)
    pmf = [
        math.exp(
            log_n_fact
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_q
        )
        for i in range(n + 1)
    ]
    obs = pmf[k]
    return float(min(1.0, sum(x for x in pmf if x <= obs * (1 + 1e-9))))


def bh(pvals):
    """Benjamini-Hochberg q-values (None stays None)."""
    idx = [i for i, p in enumerate(pvals) if p is not None]
    q = [None] * len(pvals)
    if not idx:
        return q
    ps = np.array([pvals[i] for i in idx])
    order = np.argsort(ps)
    m = len(ps)
    ranked = ps[order] * m / (np.arange(m) + 1)
    ranked = np.minimum.accumulate(ranked[::-1])[::-1]
    for j, o in enumerate(order):
        q[idx[o]] = float(min(1.0, ranked[j]))
    return q


def holm(pvals):
    idx = [i for i, p in enumerate(pvals) if p is not None]
    out = [None] * len(pvals)
    if not idx:
        return out
    ps = np.array([pvals[i] for i in idx])
    order = np.argsort(ps)
    m = len(ps)
    adj = np.maximum.accumulate(ps[order] * (m - np.arange(m)))
    for j, o in enumerate(order):
        out[idx[o]] = float(min(1.0, adj[j]))
    return out


def spearman(x, y):
    if len(x) < 10:
        return None
    return rank_correlation(np.asarray(x, float), np.asarray(y, float))


def pearson(x, y):
    x, y = np.asarray(x, float), np.asarray(y, float)
    if len(x) < 10 or x.std() == 0 or y.std() == 0:
        return None
    return float(np.corrcoef(x, y)[0, 1])


def clark_west(y, bench, model, lag):
    """Clark-West (2007) test that the model's MSPE is below the nested benchmark's (one-sided p)."""
    y, bench, model = (np.asarray(v, float) for v in (y, bench, model))
    f = (y - bench) ** 2 - ((y - model) ** 2 - (bench - model) ** 2)
    r = mean_hac(f, lag)
    if r is None:
        return None
    m, se, t, _ = r
    return float(t), float(0.5 * math.erfc(t / math.sqrt(2)))


def max_drawdown(equity):
    """Largest peak-to-trough fall of a cumulative (additive) P&L path, as a positive number."""
    e = np.concatenate([[0.0], np.asarray(equity, float)])
    peak = np.maximum.accumulate(e)
    return float((peak - e).max())


def independent_count(entries, h):
    """Greedy count of events whose forward windows (entry .. entry+h sessions) do not overlap."""
    n, last = 0, None
    for e in sorted(entries):
        if last is None or e >= last + h:
            n += 1
            last = e
    return n


def quantiles(x, qs=(5, 10, 25, 50, 75, 90, 95)):
    x = np.asarray(x, float)
    if len(x) == 0:
        return None
    return {str(q): float(v) for q, v in zip(qs, np.percentile(x, qs))}
