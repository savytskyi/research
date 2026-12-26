"""Newey–West OLS with Bartlett weights and a finite-sample covariance correction."""

import math

import numpy as np


def p_normal(t):
    """Two-sided p-value of a z/t statistic under the normal approximation."""
    if t is None or not np.isfinite(t):
        return None
    return float(math.erfc(abs(t) / math.sqrt(2)))


def ols_hac(y, X, lag, *, minimum_extra=10, allow_singular=False):
    """OLS of y on [1, X] with Newey-West (Bartlett) standard errors. Use a pseudoinverse only for studies that explicitly permit singular designs."""
    y = np.asarray(y, float)
    X = np.asarray(X, float)
    if X.ndim == 1:
        X = X[:, None]
    n, k = X.shape
    if n < k + minimum_extra:
        return None
    Z = np.column_stack([np.ones(n), X])
    ZtZ = Z.T @ Z
    try:
        inv = np.linalg.pinv(ZtZ) if allow_singular else np.linalg.inv(ZtZ)
    except np.linalg.LinAlgError:
        return None
    beta = inv @ Z.T @ y
    u = y - Z @ beta
    g = Z * u[:, None]
    S = g.T @ g
    for L in range(1, min(lag, n - 1) + 1):
        w = 1 - L / (lag + 1)
        G = g[L:].T @ g[:-L]
        S += w * (G + G.T)
    cov = inv @ S @ inv * n / (n - k - 1)
    se = np.sqrt(np.maximum(np.diag(cov), 0))
    t = np.where(se > 0, beta / np.where(se > 0, se, 1), np.nan)
    tss = ((y - y.mean()) ** 2).sum()
    return dict(
        beta=beta,
        se=se,
        cov=cov,
        t=t,
        p=[p_normal(x) for x in t],
        n=n,
        resid=u,
        r2=float(1 - (u**2).sum() / tss) if tss > 0 else None,
    )
