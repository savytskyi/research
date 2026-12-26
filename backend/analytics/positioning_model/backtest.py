"""Walk-forward estimation of weekly managed-money position changes, baselines and out-of-sample evaluation.

For every position date t, at the end of that day:
  * the training sample is every earlier week whose report had been published by then (estimated calendar release, or
    the end of a shutdown catch-up), the last ``train_weeks`` of them; nothing published later is used
  * features are prices up to t's session and positions published by then (features.py)
  * each model is refitted (the nonlinear candidate every ``refit_every`` weeks) and predicts the week's change
  * uncertainty bands are empirical quantiles of the primary model's own earlier out-of-sample errors that had been
    observed by then (the last ``band_residuals``)

The estimate for an unpublished week is a nowcast of a position change that has already happened but is not yet
reported. It is not a forecast of prices, and weekly COT managed money is an imperfect proxy for CTA trading.
"""

import math

import numpy as np

from . import estimators, features as feat

MODELS = (
    "ridge",
    "zero",
    "persistence",
    "linear_weekly",
    "linear_momentum",
    "ridge_expanding",
    "boosted",
)
BASELINES = ("zero", "persistence", "linear_weekly", "linear_momentum")
VOL_ORDER = {"low vol": 0, "medium vol": 1, "high vol": 2}


def _quantile(xs, q):
    return float(np.quantile(np.asarray(xs, float), q)) if xs else None


def walk_forward(rows, cfg):
    names = feat.feature_names(cfg)
    mom = [i for i, n in enumerate(names) if n.startswith("z")]
    F = [feat.features(rows, t, cfg) for t in range(len(rows))]
    eligible = [t for t in range(len(rows)) if F[t] and rows[t]["change"] is not None]
    preds = {m: {} for m in MODELS}
    fits = {}
    boosted, boosted_age = None, None
    nl = cfg["nonlinear"]
    Xall = np.array(
        [
            [F[t]["values"][n] for n in names] if F[t] else [np.nan] * len(names)
            for t in range(len(rows))
        ]
    )
    yall = np.array(
        [
            rows[t]["change"] if rows[t]["change"] is not None else np.nan
            for t in range(len(rows))
        ]
    )
    wall = np.array(
        [
            rows[t]["weekly_return"] if rows[t]["weekly_return"] is not None else np.nan
            for t in range(len(rows))
        ]
    )
    elig = np.array(eligible, int)
    published = np.array(
        [feat.change_available(rows, t) or "9999-12-31" for t in range(len(rows))]
    )
    decisions = np.array([row["date"] for row in rows])
    avail = published[elig]

    def fit_ridge(indices):
        return estimators.choose_ridge(
            Xall[indices],
            yall[indices],
            cfg["lambdas"],
            cfg["inner_validation_weeks"],
            published=published[indices],
            decisions=decisions[indices],
        )

    for t in range(len(rows)):
        if not F[t]:
            continue
        day = rows[t]["date"]
        train = elig[(elig < t) & (avail <= day)]
        if len(train) < cfg["min_train_weeks"]:
            continue
        window = train[-cfg["train_weeks"] :]
        X, y, x = Xall[window], yall[window], Xall[t]
        ridge = fit_ridge(window)
        preds["ridge"][t] = float(ridge.predict(x[None, :])[0])
        fits[t] = ridge
        preds["zero"][t] = 0.0
        preds["persistence"][t] = float(F[t]["values"]["last_change"])
        wr = wall[window]
        if not np.isnan(wall[t]) and not np.isnan(wr).any():
            lw = estimators.Ridge(0).fit(wr[:, None], y)
            preds["linear_weekly"][t] = float(lw.predict(np.array([[wall[t]]]))[0])
        lm = estimators.Ridge(0).fit(X[:, mom], y)
        preds["linear_momentum"][t] = float(lm.predict(x[None, mom])[0])
        preds["ridge_expanding"][t] = float(fit_ridge(train).predict(x[None, :])[0])
        if boosted is None or boosted_age >= nl["refit_every"]:
            boosted = estimators.Stumps(
                nl["rounds"], nl["learning_rate"], nl["min_leaf"]
            ).fit(X, y)
            boosted_age = 0
        boosted_age += 1
        preds["boosted"][t] = float(boosted.predict(x[None, :])[0])
    return F, preds, fits


def residual_bands(rows, preds, cfg):
    """{t: {level: (lo, hi)}} from errors of earlier weeks observed by t's date (empirical, possibly asymmetric)."""
    done = sorted(t for t in preds if rows[t]["change"] is not None)
    out = {}
    for t in sorted(preds):
        day = rows[t]["date"]
        errs = [
            rows[s]["change"] - preds[s]
            for s in done
            if s < t and (at := feat.change_available(rows, s)) and at <= day
        ][-cfg["band_residuals"] :]
        if len(errs) < cfg["min_band_residuals"]:
            continue
        out[t] = {
            str(c): (_quantile(errs, (1 - c) / 2), _quantile(errs, (1 + c) / 2))
            for c in cfg["bands"]
        }
    return out


def level_estimates(rows, F, pred, bands):
    """{t: (estimated net, steps, {level: (lo, hi)})}: the newest published net plus the estimated changes of every week
    since, each estimated at its own date. Bands widen with sqrt(steps) (independent weekly errors, an approximation)."""
    out = {}
    for t, f in enumerate(F):
        if not f or t not in pred:
            continue
        k = f["known"]
        steps = list(range(k + 1, t + 1))
        if any(j not in pred for j in steps):
            continue
        est = rows[k]["net"] + sum(pred[j] for j in steps)
        b = bands.get(t)
        scale = math.sqrt(len(steps))
        lv = (
            {c: (est + lo * scale, est + hi * scale) for c, (lo, hi) in b.items()}
            if b
            else None
        )
        out[t] = (est, len(steps), lv)
    return out


# Evaluation ------------------------------------------------------------------------------------------------------------
def scores(y, yhat):
    y, yhat = np.asarray(y, float), np.asarray(yhat, float)
    if len(y) == 0:
        return None
    e = y - yhat
    sse, sst = float(e @ e), float(y @ y)
    moving = (y != 0) & (yhat != 0)
    corr = (
        float(np.corrcoef(y, yhat)[0, 1])
        if len(y) > 2 and yhat.std() > 0 and y.std() > 0
        else None
    )
    return dict(
        n=int(len(y)),
        rmse=math.sqrt(sse / len(y)),
        mae=float(np.abs(e).mean()),
        r2_vs_unchanged=1 - sse / sst if sst > 0 else None,
        directional_accuracy=float((np.sign(y[moving]) == np.sign(yhat[moving])).mean())
        if moving.any()
        else None,
        directional_n=int(moving.sum()),
        correlation=corr,
        bias=float(e.mean()),
    )


def diebold_mariano(e_a, e_b, lag=4):
    """DM test on squared errors (a minus b), Newey-West variance with ``lag`` lags. Negative stat: a is better."""
    d = np.asarray(e_a, float) ** 2 - np.asarray(e_b, float) ** 2
    n = len(d)
    if n < 20:
        return None
    m = d.mean()
    u = d - m
    var = u @ u / n
    for k in range(1, lag + 1):
        var += 2 * (1 - k / (lag + 1)) * (u[k:] @ u[:-k]) / n
    if var <= 0:
        return None
    stat = m / math.sqrt(var / n)
    return dict(
        stat=float(stat),
        p=float(math.erfc(abs(stat) / math.sqrt(2))),
        mean_loss_difference=float(m),
        n=n,
    )


def oos_weeks(rows, preds, models):
    """Reported weeks with a change and a prediction from every listed model (one common evaluation sample)."""
    return [
        t
        for t in sorted(preds[models[0]])
        if rows[t]["change"] is not None and all(t in preds[m] for m in models)
    ]


def evaluate(rows, preds, models, primary, cfg):
    weeks = oos_weeks(rows, preds, models)
    y = [rows[t]["change"] for t in weeks]
    table = {m: scores(y, [preds[m][t] for t in weeks]) for m in models}
    errors = {m: [rows[t]["change"] - preds[m][t] for t in weeks] for m in models}
    dm = {
        m: diebold_mariano(errors[primary], errors[m], cfg["dm_lag"])
        for m in models
        if m != primary
    }
    return weeks, table, dm, errors


def coverage(rows, weeks, pred, bands):
    out = {}
    for c in next(iter(bands.values()), {}):
        inside = [
            bands[t][c][0] <= rows[t]["change"] - pred[t] <= bands[t][c][1]
            for t in weeks
            if t in bands
        ]
        out[c] = dict(
            nominal=float(c),
            observed=sum(inside) / len(inside) if inside else None,
            n=len(inside),
        )
    return out


def multiweek(rows, weeks, pred, spans=(4, 13)):
    """Rolling k-week sums of estimated vs actual changes (non-overlapping blocks of consecutive OOS weeks)."""
    out = []
    for k in spans:
        ys, hs = [], []
        for i in range(0, len(weeks) - k + 1, k):
            block = weeks[i : i + k]
            if block[-1] - block[0] != k - 1:
                continue
            ys.append(sum(rows[t]["change"] for t in block))
            hs.append(sum(pred[t] for t in block))
        s = scores(ys, hs)
        if s:
            out.append(dict(weeks=k, **s))
    return out


def regime_table(rows, weeks, preds):
    """Out-of-sample scores by realized-volatility tercile, long-trend sign, large-move weeks, period and price basis.
    Tercile cut points come from the evaluation sample itself: a descriptive split, not a model input."""
    vols = [rows[t]["price"]["vol"] for t in weeks]
    cut = (_quantile(vols, 1 / 3), _quantile(vols, 2 / 3)) if vols else (None, None)
    hmax = (
        max(int(k[1:]) for k in rows[weeks[0]]["price"] if k.startswith("z"))
        if weeks
        else 120
    )

    def groups(t):
        p = rows[t]["price"]
        vol = "low" if p["vol"] <= cut[0] else "high" if p["vol"] > cut[1] else "medium"
        wr = rows[t]["weekly_return"]
        big = wr is not None and abs(wr) > p["vol"] * math.sqrt(5)
        y = int(rows[t]["date"][:4])
        period = (
            "2009–2014"
            if y <= 2014
            else "2015–2019"
            if y <= 2019
            else "2020–2022"
            if y <= 2022
            else "2023–present"
        )
        return [
            ("volatility", f"{vol} vol"),
            ("trend", f"{hmax}-session trend {'up' if p[f'r{hmax}'] > 0 else 'down'}"),
            ("move", "move > 1 weekly sd" if big else "move ≤ 1 weekly sd"),
            ("period", period),
            (
                "price_basis",
                "any spot-filled session" if p["spot_sessions"] else "CL futures only",
            ),
        ]

    buckets = {}
    for t in weeks:
        for g, b in groups(t):
            buckets.setdefault((g, b), []).append(t)
    out = []
    order = ("volatility", "trend", "move", "period", "price_basis")
    for (g, b), ts in sorted(
        buckets.items(),
        key=lambda kv: (order.index(kv[0][0]), VOL_ORDER.get(kv[0][1], 0), kv[0][1]),
    ):
        y = [rows[t]["change"] for t in ts]
        row = dict(group=g, bucket=b, n=len(ts))
        for m in ("ridge", "linear_weekly", "linear_momentum"):
            s = scores(y, [preds[m][t] for t in ts])
            row[m] = dict(
                rmse=s["rmse"],
                r2_vs_unchanged=s["r2_vs_unchanged"],
                directional_accuracy=s["directional_accuracy"],
            )
        row["rmse_unchanged"] = scores(y, [0.0] * len(y))["rmse"]
        out.append(row)
    cuts = dict(
        vol_low_max=cut[0] and cut[0] * math.sqrt(252) * 100,
        vol_high_min=cut[1] and cut[1] * math.sqrt(252) * 100,
    )
    return out, cuts


def stability(rows, weeks, fits, names, sample_every=4, recent_weeks=260):
    """Standardized ridge coefficients through time, their sign agreement and the chosen penalty."""
    ts = [t for t in weeks if t in fits]
    if not ts:
        return dict(path=dict(fields=[], rows=[]), features=[])
    coefs = np.array([fits[t].coef for t in ts])
    lams = [fits[t].lam for t in ts]
    picked = ts[::sample_every] + (
        [] if (len(ts) - 1) % sample_every == 0 else [ts[-1]]
    )
    path = dict(
        fields=["date", "lam"] + list(names),
        rows=[
            [rows[t]["date"], fits[t].lam] + [float(c) for c in fits[t].coef]
            for t in picked
        ],
    )
    out = []
    recent = coefs[-recent_weeks:]
    for j, n in enumerate(names):
        col = coefs[:, j]
        latest = np.sign(col[-1])
        out.append(
            dict(
                feature=n,
                group=feat.feature_group(n),
                latest=float(col[-1]),
                median=float(np.median(col)),
                p10=float(np.quantile(col, 0.1)),
                p90=float(np.quantile(col, 0.9)),
                same_sign_as_latest=float((np.sign(col) == latest).mean())
                if latest
                else None,
                same_sign_recent=float((np.sign(recent[:, j]) == latest).mean())
                if latest
                else None,
            )
        )
    lam_counts = {str(lam): lams.count(lam) for lam in sorted(set(lams))}
    return dict(path=path, features=out, lambda_counts=lam_counts, refits=len(ts))


def rolling_skill(rows, weeks, preds, models, window=52):
    out = []
    for i in range(window, len(weeks) + 1, 4):
        block = weeks[i - window : i]
        if (
            feat.week(rows[block[-1]]["date"]) - feat.week(rows[block[0]]["date"])
        ).days >= window * 7:
            continue
        y = np.array([rows[t]["change"] for t in block], float)
        sst = float(y @ y)
        row = dict(date=rows[block[-1]]["date"])
        for m in models:
            e = y - np.array([preds[m][t] for t in block])
            row[m] = 1 - float(e @ e) / sst if sst > 0 else None
        out.append(row)
    return out


def direction_events(rows, weeks, pred, horizons=(20, 60, 120)):
    """Weeks in which momentum changed sign, against all other evaluated weeks: actual and estimated changes. The flip
    definitions are this model's own lookbacks, not observed CTA rules."""

    def kinds(t):
        p, q = rows[t]["price"], rows[t]["prev_price"]
        out = []
        if q["direction"] <= 0 < p["direction"]:
            out.append(("composite", "up"))
        if q["direction"] >= 0 > p["direction"]:
            out.append(("composite", "down"))
        for n in horizons:
            a, b = feat.sign(q[f"r{n}"]), feat.sign(p[f"r{n}"])
            if a != b and b != 0:
                out.append((f"{n}", "up" if b > 0 else "down"))
        return out

    tagged = {t: kinds(t) for t in weeks}
    out = []
    for signal in ["composite"] + [str(n) for n in horizons]:
        for way in ("up", "down"):
            ts = [t for t in weeks if (signal, way) in tagged[t]]
            others = [t for t in weeks if not any(s == signal for s, _ in tagged[t])]
            if not ts:
                out.append(dict(signal=signal, direction=way, n=0))
                continue
            y = [rows[t]["change"] for t in ts]
            h = [pred[t] for t in ts]
            want = 1 if way == "up" else -1
            out.append(
                dict(
                    signal=signal,
                    direction=way,
                    n=len(ts),
                    mean_actual=float(np.mean(y)),
                    median_actual=float(np.median(y)),
                    mean_estimated=float(np.mean(h)),
                    share_actual_with_flip=float(
                        np.mean([feat.sign(v) == want for v in y])
                    ),
                    share_estimated_with_flip=float(
                        np.mean([feat.sign(v) == want for v in h])
                    ),
                    mean_actual_other_weeks=float(
                        np.mean([rows[t]["change"] for t in others])
                    )
                    if others
                    else None,
                    last=rows[ts[-1]]["date"],
                )
            )
    return out
