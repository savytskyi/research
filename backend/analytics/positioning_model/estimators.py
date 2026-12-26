# fmt: off
"""Estimators fitted inside each walk-forward window. All standardize with the training window's own mean and sd.

  Ridge          closed form on standardized features, penalty lambda * n * I (lambda chosen per window, ``choose_ridge``)
  Linear (OLS)   Ridge with lambda = 0 (pseudo-inverse), used for the linear baselines
  Stumps         gradient-boosted depth-1 regression trees (the nonlinear candidate), squared loss
"""
# fmt: on

import numpy as np


class Standardizer:
    def __init__(self, X):
        self.mean = X.mean(axis=0)
        sd = X.std(axis=0, ddof=1) if len(X) > 1 else np.ones(X.shape[1])
        self.sd = np.where(sd > 0, sd, 1.0)

    def __call__(self, X):
        return (X - self.mean) / self.sd


class Ridge:
    def __init__(self, lam=0.0):
        self.lam = lam

    def fit(self, X, y):
        X, y = np.asarray(X, float), np.asarray(y, float)
        self.scale = Standardizer(X)
        Z = self.scale(X)
        self.intercept = float(y.mean())
        A = Z.T @ Z + self.lam * len(y) * np.eye(Z.shape[1])
        b = Z.T @ (y - self.intercept)
        self.coef = np.linalg.solve(A, b) if self.lam > 0 else np.linalg.pinv(A) @ b
        return self

    def predict(self, X):
        return self.scale(np.asarray(X, float)) @ self.coef + self.intercept

    def contributions(self, x):
        """Per-feature contribution (in target units) to the prediction for one row; they sum with the intercept."""
        return self.scale(np.asarray(x, float)[None, :])[0] * self.coef


def choose_ridge(X, y, lambdas, holdout, *, published=None, decisions=None):
    """Penalty with the lowest squared error on the last ``holdout`` rows when fitted on the rows before them (a time-
    ordered split inside the training window), then refitted on the whole window."""
    X, y = np.asarray(X, float), np.asarray(y, float)
    best, best_err = lambdas[0], None
    if holdout > 0 and len(y) > holdout + X.shape[1] + 2:
        Xa, ya, Xb, yb = X[:-holdout], y[:-holdout], X[-holdout:], y[-holdout:]
        if published is not None:
            # Freeze the inner fit at the first validation decision.
            known = published[:-holdout] <= decisions[-holdout]
            Xa, ya = Xa[known], ya[known]
            if len(ya) <= X.shape[1] + 2:
                return Ridge(best).fit(X, y)
        scale = Standardizer(Xa)
        Za, Zb = scale(Xa), scale(Xb)
        mu = ya.mean()
        G, g = Za.T @ Za, Za.T @ (ya - mu)
        eye = np.eye(G.shape[0])
        for lam in lambdas:  # same arithmetic as Ridge(lam).fit(Xa, ya), sharing the Gram matrix across penalties
            coef = (
                np.linalg.solve(G + lam * len(ya) * eye, g)
                if lam > 0
                else np.linalg.pinv(G) @ g
            )
            err = float(np.mean((Zb @ coef + mu - yb) ** 2))
            if best_err is None or err < best_err:
                best, best_err = lam, err
    return Ridge(best).fit(X, y)


class Stumps:
    """Gradient boosting with depth-1 trees. Splits are searched over every feature at once on presorted columns."""

    def __init__(self, rounds=150, learning_rate=0.05, min_leaf=20):
        self.rounds, self.lr, self.min_leaf = rounds, learning_rate, min_leaf

    def fit(self, X, y):
        X, y = np.asarray(X, float), np.asarray(y, float)
        n, p = X.shape
        self.base = float(y.mean())
        resid = y - self.base
        order = np.argsort(X, axis=0, kind="stable")
        xs = np.take_along_axis(X, order, axis=0)
        self.trees = []
        left_n = np.arange(1, n + 1)[:, None].astype(float)
        valid = np.zeros((n, p), bool)
        valid[self.min_leaf - 1 : n - self.min_leaf] = True
        valid &= np.vstack(
            [xs[1:] != xs[:-1], np.zeros((1, p), bool)]
        )  # split only between distinct values
        if not valid.any():
            return self
        for _ in range(self.rounds):
            rs = resid[order]
            cs = np.cumsum(rs, axis=0)
            total = cs[-1]
            gain = cs**2 / left_n + (total - cs) ** 2 / np.maximum(n - left_n, 1)
            gain = np.where(valid, gain, -np.inf)
            k = int(np.argmax(gain))
            i, j = divmod(k, p)
            thr = (xs[i, j] + xs[i + 1, j]) / 2
            lv = cs[i, j] / (i + 1)
            rv = (total[j] - cs[i, j]) / (n - i - 1)
            self.trees.append((j, thr, self.lr * lv, self.lr * rv))
            resid = resid - np.where(X[:, j] <= thr, self.lr * lv, self.lr * rv)
        return self

    def predict(self, X):
        X = np.asarray(X, float)
        out = np.full(len(X), self.base)
        for j, thr, lv, rv in self.trees:
            out += np.where(X[:, j] <= thr, lv, rv)
        return out
