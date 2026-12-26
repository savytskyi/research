"""The inventory-hedger study: relationships, lead-lag, regimes, scarcity and pre-registered predictive tests.

Everything here reads the panels from ``panel.py``; nothing is fitted on data after the decision it is used for, except
the in-sample tests, which are labelled as such and are only one of several required checks.
"""

import math

import numpy as np

from backend.analytics.positioning_research import stats as st
from . import panel as P

ERAS = (
    ("1986-2005", "1986-01-01", "2005-12-31"),
    ("2006-2015", "2006-01-01", "2015-12-31"),
    ("2016-2026", "2016-01-01", "2026-12-31"),
)
ERA_NOTES = {
    "1986-2005": "pit-dominated CL; WTI landlocked, Cushing capacity ~20-45 mb",
    "2006-2015": "Globex side-by-side (Sept 2006); index and swap-dealer growth; Cushing build-out; US export ban",
    "2016-2026": "US crude exports (ban lifted Dec 2015); Gulf Coast pricing links; 2020 storage crisis",
}
MIN_TRAIN = 156
MIN_ERA = 104
Q_SUPPORT = 0.10
REG_WINDOW, REG_MIN = 520, 260
COSTS = dict(
    base=dict(
        cl=dict(trade=0.0125, roll=0.015),
        sp=dict(trade=0.015, roll=0.03),
        label="Outright: 1 tick + $2.50/contract per side, roll as a 1-tick calendar spread. Spread: 1 tick on the "
        "spread + two legs of fees per side; a roll re-trades both legs (2 spreads).",
    ),
    stress=dict(
        cl=dict(trade=0.0325, roll=0.035),
        sp=dict(trade=0.035, roll=0.07),
        label="3 ticks instead of 1",
    ),
)
CORE_CHECKS = (
    "insample_fdr",
    "controls",
    "oos_cw",
    "oos_fdr",
    "oos_net",
    "oos_stress",
    "eras",
    "ex_crisis",
)
CHECK_LABELS = dict(
    insample_fdr="In-sample q ≤ 0.10 (Benjamini-Hochberg over every test)",
    controls="Survives seasonality, era (liquidity), momentum, volatility and curve controls (p ≤ 0.05, same sign)",
    oos_cw="Walk-forward forecasts beat the expanding historical mean (Clark-West p ≤ 0.05, out-of-sample R² > 0)",
    oos_fdr="Walk-forward Clark-West q ≤ 0.10 (Benjamini-Hochberg over every test)",
    oos_net="Walk-forward position P&L positive after base costs (one-sided p ≤ 0.05)",
    oos_stress="Walk-forward P&L still positive at stress costs",
    eras="Same sign in every era with ≥ 104 decisions (at least two eras)",
    ex_crisis="Same sign and p ≤ 0.10 without 2008 and 2020",
)
CURVE_FEATURES = {"s12", "s13", "s13_d4", "scarcity", "scarcity_long", "curve_resid"}
FEATURE_LABELS = dict(
    crude_sa="US commercial crude vs 5-year seasonal norm (%)",
    cush_sa="Cushing stocks vs 5-year seasonal norm (%)",
    crude_d4="4-week change in crude seasonal deviation (pp)",
    cush_d4="4-week change in Cushing seasonal deviation (pp)",
    s12="CL1-CL2 spread (% of front; + = backwardation)",
    s13="CL1-CL3 spread (% of front; + = backwardation)",
    s13_d4="4-week change in CL1-CL3 spread (pp)",
    brent_wti="Brent - WTI spot (USD/bbl, lagged 10 days)",
    pmpu="Producer/merchant net % OI (3y z)",
    sd="Swap dealer net % OI (3y z)",
    mm="Managed money net % OI (3y z)",
    hedge="Commercial footprint: PMPU + swap dealer net % OI (3y z)",
    scarcity="Scarcity index: −z crude, −z Cushing, +z CL1-CL3",
    scarcity_long="Scarcity (no Cushing): −z crude, +z CL1-CL3",
    curve_resid="Curve vs stocks residual (CL1-CL3 tighter than inventories imply > 0)",
)
MODELS = [(f,) for f in P.FEATURES] + [
    ("scarcity", "hedge"),
    ("scarcity", "mm"),
    ("curve_resid", "mm"),
]
EXPECTED = dict(  # a-priori sign from the theory of storage / hedging pressure, for display only (tests are two-sided)
    crude_sa="storage: high stocks → contango; carry earned by hedged storage",
    s13="backwardation → positive roll yield",
    hedge="hedging pressure: heavier commercial shorts → risk premium to longs (Keynes/Hirshleifer)",
    scarcity="scarcity → positive futures risk premium (Gorton-Hayashi-Rouwenhorst)",
)


def model_id(m, o, h):
    return f"{'+'.join(m)}.{o}@{h}"


def lag_for(h):
    return h // 5 + 1


def era_index(dates):
    out = np.full(len(dates), -1)
    for k, (_, a, b) in enumerate(ERAS):
        for i, d in enumerate(dates):
            if a <= d <= b:
                out[i] = k
    return out


# HAC with covariance --------------------------------------------------------------------------------------------------
def ols_cov(y, X, lag):
    """Retain the hedger study's minimum sample and pseudoinverse policy."""
    return st.ols_hac(y, X, lag, minimum_extra=12, allow_singular=True)


def wald_p(r, idx):
    """p of the joint HAC Wald test beta[idx] = 0 (chi-square, len(idx) df; closed forms for 1 and 2 df)."""
    b = r["beta"][idx]
    V = r["cov"][np.ix_(idx, idx)]
    try:
        W = float(b @ np.linalg.solve(V, b))
    except np.linalg.LinAlgError:
        return None
    if len(idx) == 1:
        return st.p_normal(math.sqrt(max(W, 0)))
    if len(idx) == 2:
        return float(math.exp(-W / 2))
    return None


# 1. Contemporaneous relationships -------------------------------------------------------------------------------------
def storage_curve(panel):
    """The 'supply of storage' relationship: CL1-CL3 (and CL1-CL2) by decile of seasonally adjusted stocks."""
    out = {}
    X, eras = panel["X"], era_index(panel["date"])
    for inv in ("crude_sa", "cush_sa"):
        x = X[inv]
        res = {}
        for sp in ("s12", "s13"):
            y = X[sp]
            ok = ~np.isnan(x) & ~np.isnan(y)
            xs, ys = x[ok], y[ok]
            edges = np.percentile(xs, np.linspace(0, 100, 11))
            bins = []
            for q in range(10):
                m = (xs >= edges[q]) & (
                    (xs <= edges[q + 1]) if q == 9 else (xs < edges[q + 1])
                )
                if m.sum():
                    bins.append(
                        dict(
                            lo=float(edges[q]),
                            hi=float(edges[q + 1]),
                            x_mean=float(xs[m].mean()),
                            n=int(m.sum()),
                            mean=float(ys[m].mean()),
                            median=float(np.median(ys[m])),
                            p25=float(np.percentile(ys[m], 25)),
                            p75=float(np.percentile(ys[m], 75)),
                            backwardation_share=float((ys[m] > 0).mean()),
                        )
                    )
            by_era = {}
            for k, (name, _, _) in enumerate(ERAS):
                m = ok & (eras == k)
                if m.sum() >= 52:
                    r = ols_cov(y[m], x[m], 26)
                    by_era[name] = dict(
                        n=int(m.sum()),
                        spearman=st.spearman(x[m], y[m]),
                        slope=float(r["beta"][1]) if r else None,
                        t=float(r["t"][1]) if r else None,
                    )
            r = ols_cov(ys, xs, 26)
            res[sp] = dict(
                n=int(ok.sum()),
                first=panel["date"][int(np.argmax(ok))],
                spearman=st.spearman(xs, ys),
                slope=float(r["beta"][1]) if r else None,
                t=float(r["t"][1]) if r else None,
                r2=r["r2"] if r else None,
                bins=bins,
                eras=by_era,
            )
        out[inv] = res
    # CL1-CL6 (IBKR span only): descriptive correlations, no inference
    ok = ~np.isnan(panel["s16"])
    d16 = {}
    for inv in ("crude_sa", "cush_sa"):
        m = ok & ~np.isnan(X[inv])
        d16[inv] = dict(
            n=int(m.sum()),
            spearman=st.spearman(X[inv][m], panel["s16"][m]),
            pearson=st.pearson(X[inv][m], panel["s16"][m]),
        )
    m = ok & ~np.isnan(X["s13"])
    d16["s13"] = dict(n=int(m.sum()), pearson=st.pearson(X["s13"][m], panel["s16"][m]))
    if ok.any():
        d16["first"], d16["last"] = (
            panel["date"][int(np.argmax(ok))],
            panel["date"][len(ok) - 1 - int(np.argmax(ok[::-1]))],
        )
    out["cl1_cl6"] = d16
    return out


def positioning_attribution(cot_rows, prices, curve, seas):
    """How much of the weekly change in each category's net position lines up with inventories and the curve, beyond price.

    One row per NYMEX WTI COT report in the next reporting week: the change in net % OI (pp) regressed on the CL
    log return between the two position-date closes, the change in the crude and Cushing seasonal deviations
    between the WPSR weeks ending the Friday before each position date, and the change in CL1-CL3 between the closes.
    R² with price alone vs price + physical; the physical block's evidence (smallest of three p, Bonferroni x3).
    These are contemporaneous attributions, not forecasts. Levels are reported too, with 52-lag HAC (persistent series).
    """
    from datetime import date, timedelta
    from backend.common.cot import adjacent

    s13 = curve[3]["level"]
    rows = []
    for r in cot_rows:
        d = r["date"]
        i = prices.last_on_or_before(d)
        fri = (
            date.fromisoformat(d)
            - timedelta(days=(date.fromisoformat(d).weekday() - 4) % 7)
        ).isoformat()
        rows.append(
            dict(
                date=d,
                i=i,
                net={c: (r[c][0] - r[c][1]) / r["oi"] for c in P.COT_CATS},
                crude=seas["crude"].get(fri, {}).get("dev_pct"),
                cush=seas["cush"].get(fri, {}).get("dev_pct"),
                s13=None if i is None or np.isnan(s13[i]) else float(s13[i]),
                lp=None if i is None else prices.price[i],
            )
        )
    for r in rows:
        r["net"]["hedge"] = r["net"]["pmpu"] + r["net"]["sd"]
    Y = {c: [] for c in P.COT_CATS + ("hedge",)}
    Xr, Xp, dates = [], [], []
    for a, b in zip(rows, rows[1:]):
        if not adjacent(a["date"], b["date"]) or a["i"] is None or b["i"] is None:
            continue
        w = prices.info_ret[a["i"] + 1 : b["i"] + 1]
        vals = (a["crude"], b["crude"], a["cush"], b["cush"], a["s13"], b["s13"])
        if np.isnan(w).any() or any(v is None for v in vals):
            continue
        Xr.append(float(w.sum()))
        Xp.append(
            (
                b["crude"] - a["crude"],
                b["cush"] - a["cush"],
                100 * (b["s13"] - a["s13"]),
            )
        )
        dates.append(b["date"])
        for c in Y:
            Y[c].append(100 * (b["net"][c] - a["net"][c]))
    Xr, Xp = np.array(Xr), np.array(Xp)
    names = ("cl_return", "d_crude_sa", "d_cush_sa", "d_s13")
    changes = {}
    for c, y in Y.items():
        y = np.array(y)
        r_price = ols_cov(y, Xr, 4)
        r_phys = ols_cov(y, Xp, 4)
        r_full = ols_cov(y, np.column_stack([Xr, Xp]), 4)
        if not (r_price and r_full and r_phys):
            continue
        changes[c] = dict(
            n=int(len(y)),
            first=dates[0],
            last=dates[-1],
            r2_price=r_price["r2"],
            r2_physical=r_phys["r2"],
            r2_full=r_full["r2"],
            physical_p=float(min(1.0, 3 * min(r_full["p"][2:5]))),
            coefs={
                k: dict(coef=float(r_full["beta"][j + 1]), t=float(r_full["t"][j + 1]))
                for j, k in enumerate(names)
            },
        )
    levels = {}
    ok_rows = [
        r
        for r in rows
        if None not in (r["crude"], r["cush"], r["s13"], r["lp"]) and r["lp"] > 0
    ]
    Xl = np.array(
        [(r["crude"], r["cush"], 100 * r["s13"], math.log(r["lp"])) for r in ok_rows]
    )
    for c in ("pmpu", "sd", "hedge", "mm"):
        y = np.array([100 * r["net"][c] for r in ok_rows])
        r = ols_cov(y, Xl, 52) if len(y) > 100 else None
        if r:
            levels[c] = dict(
                n=int(len(y)),
                first=ok_rows[0]["date"],
                r2=r["r2"],
                coefs={
                    k: dict(coef=float(r["beta"][j + 1]), t=float(r["t"][j + 1]))
                    for j, k in enumerate(
                        ("crude_sa", "cush_sa", "s13_pct", "log_price")
                    )
                },
            )
    return dict(changes=changes, levels=levels)


def inferred_hedge(panel):
    """Inferred (not observed) storage-hedge proxy and how it lines up with the observable commercial short.

    Proxy: Cushing stocks above their 5-year seasonal norm (mb) in weeks when CL1-CL3 is in contango, else 0. The idea is
    Bouchouev's: barrels stored for carry are sold forward, so carry-motivated storage implies a short futures hedge of
    roughly that size somewhere in the commercial categories. The proxy is an inference about a latent quantity; the
    COT categories mix producers, refiners, merchants and swap-dealer intermediation, so only their co-movement is shown.
    """
    X = panel["X"]
    dev = panel["cush_dev_mb"]
    contango = X["s13"] < 0
    proxy = np.where(
        np.isnan(dev) | np.isnan(X["s13"]),
        np.nan,
        np.where(contango, np.maximum(dev, 0), 0.0),
    )
    out = dict(series=proxy)
    # Commercial net short in contracts-equivalent mb would need OI; use % OI and the proxy's z instead.
    for c in ("pmpu", "sd", "hedge"):
        y = panel["cot_net"][c]
        ok = ~np.isnan(proxy) & ~np.isnan(y)
        if ok.sum() > 100:
            yy, xx = y[ok], proxy[ok]
            from backend.common.cot import adjacent

            def differences(lag):
                indices = [
                    i
                    for i in range(lag, len(y))
                    if ok[i]
                    and ok[i - lag]
                    and adjacent(panel["cot_date"][i - lag], panel["cot_date"][i], lag)
                ]
                end = np.asarray(indices, dtype=int)
                return y[end] - y[end - lag], proxy[end] - proxy[end - lag]

            d1y, d1x = differences(1)
            d13y, d13x = differences(13)
            r13 = ols_cov(100 * d13y, d13x, 13)
            out[c] = dict(
                n=int(ok.sum()),
                level_corr=st.pearson(xx, yy),
                change_corr=st.pearson(d1x, d1y),
                change13_corr=st.pearson(d13x, d13y),
                change13_slope=float(r13["beta"][1]) if r13 else None,
                change13_t=float(r13["t"][1]) if r13 else None,
            )
    return out


# 2. Lead-lag ----------------------------------------------------------------------------------------------------------
def lead_lag(meas):
    """Does the inventory number lead the spread, or the spread lead the number?"""
    weeks = meas["week"]
    out = {}
    era = era_index(weeks)
    for k in ("crude", "cush"):
        s = meas["surprise"][k]
        res = {}
        for o in ("sp12", "sp13", "cl"):
            w = {kk: meas["win"][f"{o}.{kk}"] for kk in ("week", "pre", "rel", "post")}
            windows = {}
            for kk, v in w.items():
                ok = ~np.isnan(s) & ~np.isnan(v)
                if ok.sum() < 100:
                    continue
                r = ols_cov(v[ok] * 100, s[ok], 2)
                windows[kk] = dict(
                    n=int(ok.sum()),
                    corr=st.pearson(s[ok], v[ok]),
                    slope=float(r["beta"][1]) if r else None,
                    t=float(r["t"][1]) if r else None,
                    p=r["p"][1] if r else None,
                )
            # cross-correlation: corr(surprise_t, change of week t+L), L<0 = spread moved before the measured week
            xc = []
            n_w = len(s)
            for L in range(-4, 5):
                a = s[max(0, -L) : n_w - max(0, L)]
                b = w["week"][max(0, L) : n_w - max(0, -L)]
                ok = ~np.isnan(a) & ~np.isnan(b)
                xc.append(
                    dict(
                        lag=L,
                        n=int(ok.sum()),
                        corr=st.pearson(a[ok], b[ok]) if ok.sum() > 50 else None,
                        se=1 / math.sqrt(ok.sum()) if ok.sum() else None,
                    )
                )
            # Granger-style (weekly): does last week's spread change predict this week's surprise, and vice versa?
            v = w["week"]
            ok = (
                ~np.isnan(s[1:])
                & ~np.isnan(s[:-1])
                & ~np.isnan(v[1:])
                & ~np.isnan(v[:-1])
            )
            g = {}
            if ok.sum() > 100:
                r1 = ols_cov(
                    s[1:][ok], np.column_stack([v[:-1][ok] * 100, s[:-1][ok]]), 2
                )
                r2 = ols_cov(
                    v[1:][ok] * 100, np.column_stack([s[:-1][ok], v[:-1][ok] * 100]), 2
                )
                if r1 and r2:
                    g = dict(
                        n=int(ok.sum()),
                        spread_to_inventory=dict(
                            coef=float(r1["beta"][1]), t=float(r1["t"][1]), p=r1["p"][1]
                        ),
                        inventory_to_spread=dict(
                            coef=float(r2["beta"][1]), t=float(r2["t"][1]), p=r2["p"][1]
                        ),
                    )
            by_era = {}
            for e, (name, _, _) in enumerate(ERAS):
                m = (
                    (era == e)
                    & ~np.isnan(s)
                    & ~np.isnan(w["week"])
                    & ~np.isnan(w["rel"])
                )
                if m.sum() >= 100:
                    by_era[name] = dict(
                        n=int(m.sum()),
                        corr_week=st.pearson(s[m], w["week"][m]),
                        corr_release=st.pearson(s[m], w["rel"][m]),
                    )
            res[o] = dict(windows=windows, cross=xc, granger=g, eras=by_era)
        out[k] = res
    return out


def price_vs_spread(meas, regimes_by_week):
    """Weekly co-movement of the CL1-CL3 spread with the outright price, overall and by regime."""
    cl, sp = meas["win"]["cl.week"], meas["win"]["sp13.week"]
    ok = ~np.isnan(cl) & ~np.isnan(sp)
    out = {}
    groups = {"All weeks": ok}
    reg = np.array([regimes_by_week.get(w) for w in meas["week"]], object)
    for name in REGIMES:
        groups[REGIME_LABELS[name]] = ok & (reg == name)
    for g, m in groups.items():
        if m.sum() < 30:
            continue
        r = ols_cov(sp[m] * 100, cl[m] * 100, 2)
        out[g] = dict(
            n=int(m.sum()),
            corr=st.pearson(cl[m], sp[m]),
            beta=float(r["beta"][1]) if r else None,
            t=float(r["t"][1]) if r else None,
            sd_cl=float(cl[m].std(ddof=1) * 100),
            sd_sp=float(sp[m].std(ddof=1) * 100),
        )
    return out


# 4. Regimes -----------------------------------------------------------------------------------------------------------
REGIMES = ("tight", "excess", "normalizing", "divergent", "neutral")
REGIME_LABELS = dict(
    tight="Tight physical",
    excess="Excess inventories",
    normalizing="Rapid normalization",
    divergent="Stocks and curve disagree",
    neutral="Neutral",
)
REGIME_RULES = dict(
    tight="stocks ≤ 25th percentile of the trailing 10 years (seasonally adjusted) and CL1-CL3 in backwardation",
    excess="stocks ≥ 75th percentile and CL1-CL3 in contango",
    normalizing="8 weeks ago stocks were ≥ 75th (≤ 25th) percentile and the seasonal deviation has since fallen (risen) "
    "by more than 1 trailing sd of 8-week changes; takes precedence",
    divergent="stocks low with contango, or high with backwardation",
    neutral="everything else",
)


def _trail_pct(x, t, window=REG_WINDOW, min_n=REG_MIN):
    v = x[t]
    if np.isnan(v):
        return np.nan
    w = x[max(0, t - window + 1) : t + 1]
    w = w[~np.isnan(w)]
    if len(w) < min_n:
        return np.nan
    return float(((w < v).sum() + 0.5 * (w == v).sum()) / len(w) * 100)


def classify_regimes(panel, inv="crude_sa"):
    x = panel["X"][inv]
    s13 = panel["X"]["s13"]
    n = len(x)
    pct = np.array([_trail_pct(x, t) for t in range(n)])
    d8 = np.full(n, np.nan)
    d8[8:] = x[8:] - x[:-8]
    out = [None] * n
    for t in range(n):
        if np.isnan(pct[t]) or np.isnan(s13[t]):
            continue
        sd8 = d8[max(0, t - REG_WINDOW + 1) : t + 1]
        sd8 = sd8[~np.isnan(sd8)]
        sd8 = sd8.std(ddof=1) if len(sd8) >= REG_MIN else np.nan
        if (
            t >= 8
            and not np.isnan(pct[t - 8])
            and np.isfinite(sd8)
            and not np.isnan(d8[t])
        ):
            if (pct[t - 8] >= 75 and d8[t] <= -sd8) or (
                pct[t - 8] <= 25 and d8[t] >= sd8
            ):
                out[t] = "normalizing"
                continue
        low, high = pct[t] <= 25, pct[t] >= 75
        back = s13[t] > 0
        out[t] = (
            "tight"
            if low and back
            else "excess"
            if high and not back
            else "divergent"
            if (low and not back) or (high and back)
            else "neutral"
        )
    return out, pct


def regime_study(panel, regimes):
    reg = np.array(regimes, object)
    dates = panel["date"]
    out = dict(counts={}, spells={}, outcomes={})
    for name in REGIMES:
        m = reg == name
        out["counts"][name] = int(m.sum())
        lengths, cur = [], 0
        for v in reg:
            if v == name:
                cur += 1
            elif cur:
                lengths.append(cur)
                cur = 0
        if cur:
            lengths.append(cur)
        out["spells"][name] = dict(
            episodes=len(lengths),
            median_weeks=float(np.median(lengths)) if lengths else None,
            longest=int(max(lengths)) if lengths else None,
        )
    classified = np.array([v is not None for v in reg])
    for o in P.OUTCOMES:
        res = {}
        for h in P.HORIZONS:
            y = panel["Y"][o][h]
            okall = classified & ~np.isnan(y)
            base = float(y[okall].mean()) if okall.any() else None
            rows = {}
            for name in REGIMES:
                m = okall & (reg == name)
                if m.sum() < 8:
                    rows[name] = dict(n=int(m.sum()))
                    continue
                mh = st.mean_hac(y[m], lag_for(h))
                dummy = ols_cov(
                    y[okall], (reg[okall] == name).astype(float), lag_for(h)
                )
                n_ind = st.independent_count(panel["entry"][m].tolist(), h)
                rows[name] = dict(
                    n=int(m.sum()),
                    n_indep=n_ind,
                    mean=float(y[m].mean()),
                    median=float(np.median(y[m])),
                    se=mh[1] if mh else None,
                    hit=float((y[m] > 0).mean()),
                    diff_vs_all=float(y[m].mean() - base),
                    p_vs_rest=dummy["p"][1] if dummy else None,
                )
            res[str(h)] = dict(all_mean=base, n_all=int(okall.sum()), regimes=rows)
        out["outcomes"][o] = res
    cells = [
        (o, h, name)
        for o in out["outcomes"]
        for h in out["outcomes"][o]
        for name in REGIMES
        if out["outcomes"][o][h]["regimes"][name].get("p_vs_rest") is not None
    ]
    qs = st.bh(
        [out["outcomes"][o][h]["regimes"][name]["p_vs_rest"] for o, h, name in cells]
    )
    for (o, h, name), q in zip(cells, qs):
        out["outcomes"][o][h]["regimes"][name]["q"] = q
    out["comparisons"] = len(cells)
    out["first"] = next(
        (dates[t] for t, v in enumerate(regimes) if v is not None), None
    )
    return out


# 6-9. Predictive tests ------------------------------------------------------------------------------------------------
def _controls(panel, idx, model):
    """Control matrix rows idx: month dummies, era dummies, 12w momentum, 20d vol, and CL1-CL2 unless the model is a curve one."""
    months = np.array([int(d[5:7]) for d in panel["date"]])[idx]
    eras = era_index(panel["date"])[idx]
    cols = [(months == mth).astype(float) for mth in range(2, 13)]
    present = sorted(set(eras.tolist()))
    cols += [(eras == e).astype(float) for e in present[1:]]
    cols += [panel["mom12"][idx], panel["vol20"][idx]]
    names = ["m"] * 11 + ["era"] * (len(present) - 1) + ["mom12", "vol20"]
    if not (set(model) & CURVE_FEATURES):
        cols.append(panel["X"]["s12"][idx])
        names.append("s12")
    C = np.column_stack(cols)
    keep = C.std(0) > 0
    return C[:, keep], [n for n, k in zip(names, keep) if k]


def sample(panel, model, o, h):
    Xm = np.column_stack([panel["X"][f] for f in model])
    y = panel["Y"][o][h]
    ok = ~np.isnan(Xm).any(1) & ~np.isnan(y) & (panel["entry"] >= 0)
    idx = np.where(ok)[0]
    return idx, Xm[idx], y[idx]


def insample(panel, model, o, h, regimes):
    idx, X, y = sample(panel, model, o, h)
    if len(y) < 156:
        return None
    mu, sd = X.mean(0), X.std(0, ddof=1)
    if (sd == 0).any():
        return None
    Xs = (X - mu) / sd
    lag = lag_for(h)
    r = ols_cov(y, Xs, lag)
    if r is None:
        return None
    k = h // 5
    feat_idx = list(range(1, len(model) + 1))
    p_off = []
    for off in range(k):
        rr = ols_cov(y[off::k], Xs[off::k], 1)
        if rr:
            p_off.append(wald_p(rr, feat_idx))
    p_hac = wald_p(r, feat_idx)
    p_non = float(np.median([p for p in p_off if p is not None])) if p_off else None
    dates = [panel["date"][i] for i in idx]
    out = dict(
        n=int(len(y)),
        n_indep=int(len(y) // k),
        first=dates[0],
        last=dates[-1],
        coefs=[float(b) for b in r["beta"][1:]],
        t=[float(x) for x in r["t"][1:]],
        p_hac=p_hac,
        p_nonoverlap=p_non,
        r2=r["r2"],
        ic=st.spearman(X[:, 0], y) if len(model) == 1 else None,
        feature_sd=[float(s) for s in sd],
        y_mean=float(y.mean()),
        y_sd=float(y.std(ddof=1)),
    )
    out["p"] = max(p_hac, p_non) if p_non is not None and p_hac is not None else p_hac
    # Effect: outcome change per 1 sd of the (first) feature, in % of notional
    out["effect"] = float(r["beta"][1])
    # Controls
    C, cnames = _controls(panel, idx, model)
    okc = ~np.isnan(C).any(1)
    if okc.sum() >= 156:
        rc = ols_cov(y[okc], np.column_stack([Xs[okc], C[okc]]), lag)
        if rc:
            out["controls"] = dict(
                n=int(okc.sum()),
                coefs=[float(b) for b in rc["beta"][1 : len(model) + 1]],
                p=wald_p(rc, feat_idx),
                controls=sorted(set(cnames)),
            )
    # Eras (liquidity / market-structure changes)
    eras = era_index(dates)
    out["eras"] = {}
    for e, (name, _, _) in enumerate(ERAS):
        m = eras == e
        if m.sum() >= MIN_ERA:
            rr = ols_cov(y[m], Xs[m], lag)
            if rr:
                out["eras"][name] = dict(
                    n=int(m.sum()), coef=float(rr["beta"][1]), t=float(rr["t"][1])
                )
    # Without 2008 and 2020
    keep = np.array([d[:4] not in ("2008", "2020") for d in dates])
    rr = ols_cov(y[keep], Xs[keep], lag)
    out["ex_crisis"] = (
        dict(n=int(keep.sum()), coef=float(rr["beta"][1]), p=rr["p"][1]) if rr else None
    )
    # Regimes
    reg = np.array([regimes[i] for i in idx], object)
    out["regimes"] = {}
    for name in REGIMES:
        m = reg == name
        if m.sum() >= 40:
            rr = ols_cov(y[m], Xs[m], lag)
            if rr:
                out["regimes"][name] = dict(
                    n=int(m.sum()), coef=float(rr["beta"][1]), t=float(rr["t"][1])
                )
    # Quintiles of the first feature (full-sample cut points: descriptive only)
    if len(model) == 1:
        cuts = np.percentile(X[:, 0], [20, 40, 60, 80])
        q = np.searchsorted(cuts, X[:, 0], side="right")
        out["quintiles"] = []
        for b in range(5):
            m = q == b
            mh = st.mean_hac(y[m], lag) if m.sum() >= 10 else None
            out["quintiles"].append(
                dict(
                    n=int(m.sum()),
                    n_indep=st.independent_count(panel["entry"][idx][m].tolist(), h),
                    x_lo=float(X[m, 0].min()) if m.any() else None,
                    x_hi=float(X[m, 0].max()) if m.any() else None,
                    mean=float(y[m].mean()) if m.any() else None,
                    se=mh[1] if mh else None,
                    hit=float((y[m] > 0).mean()) if m.any() else None,
                )
            )
    return out


def walk_forward(panel, model, o, h):
    """Expanding-window OLS forecasts using only decisions whose outcomes had matured by the decision day.

    Position = clip((forecast - training mean) / training sd of fitted deviations, -1, 1): a tilt that bets only on the
    features' information, not on the unconditional drift."""
    idx, X, y = sample(panel, model, o, h)
    n, k = X.shape
    if n < MIN_TRAIN + 52:
        return None
    entry = panel["entry"][idx]
    exit_ = entry + h
    Z = np.column_stack([np.ones(n), X])
    # prefix sums for fast expanding OLS
    ZZ = np.concatenate(
        [np.zeros((1, k + 1, k + 1)), np.cumsum(Z[:, :, None] * Z[:, None, :], 0)]
    )
    Zy = np.concatenate([np.zeros((1, k + 1)), np.cumsum(Z * y[:, None], 0)])
    pred, bench, pos = np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan)
    for j in range(n):
        m = int(
            np.searchsorted(exit_, entry[j] - 1, side="right")
        )  # outcomes known by the decision close
        m = min(m, j)
        if m < MIN_TRAIN:
            continue
        A = ZZ[m]
        try:
            beta = np.linalg.solve(A + 1e-12 * np.eye(k + 1), Zy[m])
        except np.linalg.LinAlgError:
            continue
        ybar = Zy[m][0] / m
        xbar = A[0, 1:] / m
        covx = A[1:, 1:] / m - np.outer(xbar, xbar)
        b = beta[1:]
        sd_fit = math.sqrt(max(float(b @ covx @ b), 0))
        pred[j] = beta[0] + X[j] @ b
        bench[j] = ybar
        pos[j] = (
            float(np.clip((pred[j] - (beta[0] + xbar @ b)) / sd_fit, -1, 1))
            if sd_fit > 0
            else 0.0
        )
    ok = ~np.isnan(pred)
    if ok.sum() < 52:
        return None
    yo, po, bo = y[ok], pred[ok], bench[ok]
    bench_sse = float(((yo - bo) ** 2).sum())
    out = dict(
        first=panel["date"][idx[ok][0]],
        n=int(ok.sum()),
        n_indep=int(ok.sum() // (h // 5)),
        r2_oos=float(1 - ((yo - po) ** 2).sum() / bench_sse) if bench_sse > 0 else None,
    )
    cw = st.clark_west(yo, bo, po, lag_for(h))
    out["cw_t"], out["cw_p"] = cw if cw else (None, None)
    pr = pos[ok] * yo
    out["decision_mean"] = float(pr.mean())
    act = pos[ok] != 0
    out["decision_hit"] = float((pr[act] > 0).mean()) if act.any() else None
    # direction stability: share of OOS decisions whose fitted slope sign matches the full-sample sign
    return out, idx, pos


def simulate(prices, curve, panel, idx, pos, o, h, cost):
    """Daily P&L of h/5 overlapping weekly tranches entered at the settlement after each decision."""
    if o == "cl":
        raw_returns = prices.trade_ret
        daily = np.expm1(raw_returns)
        c = cost["cl"]
    else:
        raw_returns = daily = curve[2 if o == "sp12" else 3]["ret"]
        c = cost["sp"]
    n_s = len(prices.sessions)
    K = h // 5
    from backend.analytics.positioning_research.study import (
        futures_costs,
        simulation_price_issue,
    )

    Pn = np.zeros(n_s)
    opened = np.zeros(n_s)
    active = np.zeros(n_s, dtype=bool)
    first = None
    for j, p in zip(idx, pos):
        if np.isnan(p):
            continue
        e = int(panel["entry"][j])
        first = e if first is None else first
        weight = p / K
        Pn[e : e + h] += weight
        opened[e] += weight
        if weight:
            active[e : e + h] = True
    if first is None:
        return None
    if reason := simulation_price_issue(prices, raw_returns, active):
        return dict(reason=reason)
    gross = np.zeros(n_s)
    gross[1:] = Pn[:-1] * np.where(active[:-1], daily[1:], 0.0)
    dP, costs = futures_costs(prices, Pn, opened, c)
    last = int(max(panel["entry"][j] for j, p in zip(idx, pos) if not np.isnan(p))) + h
    span = slice(first, min(last + 1, n_s))
    g, cc = gross[span], costs[span]
    net = g - cc
    mh = st.mean_hac(net, max(5, h))
    sd = net.std(ddof=1)
    years = len(net) / 252
    # Keep the final P&L, including exit costs, even in a partial five-session interval.
    samples = [*range(0, len(net) - 1, 5), len(net) - 1]
    return dict(
        first=prices.sessions[first],
        last=prices.sessions[span.stop - 1],
        ann_net=float(net.mean() * 252),
        ann_gross=float(g.mean() * 252),
        sharpe_net=float(net.mean() / sd * math.sqrt(252)) if sd > 0 else None,
        max_dd=st.max_drawdown(np.cumsum(net)),
        t_net=mh[2] if mh else None,
        p_net_one_sided=float(0.5 * math.erfc(mh[2] / math.sqrt(2))) if mh else None,
        turnover_per_year=float(dP[span].sum() / years) if years else None,
        curve=dict(
            days=[prices.sessions[first + i] for i in samples],
            net=np.cumsum(net)[samples],
        ),
    )


def run(panel, prices, curve, regimes, log=print):
    tests = []
    for model in MODELS:
        for o in P.OUTCOMES:
            for h in P.HORIZONS:
                t = dict(id=model_id(model, o, h), model=list(model), outcome=o, h=h)
                t["insample"] = insample(panel, model, o, h, regimes)
                wf = walk_forward(panel, model, o, h)
                if wf:
                    t["oos"], idx, pos = wf
                    t["sim"] = {
                        k: simulate(prices, curve, panel, idx, pos, o, h, COSTS[k])
                        for k in ("base", "stress")
                    }
                    if reason := (t["sim"]["base"] or {}).get("reason"):
                        t["simulation_reason"] = reason
                        t["sim"] = {}
                tests.append(t)
        log(f"tested {'+'.join(model)}")
    ins_q = st.bh([t["insample"]["p"] if t.get("insample") else None for t in tests])
    oos_q = st.bh([t["oos"]["cw_p"] if t.get("oos") else None for t in tests])
    for t, a, b in zip(tests, ins_q, oos_q):
        t["q_insample"], t["q_oos"] = a, b
        t["checks"], t["status"] = classify(t)
    return tests


def classify(t):
    ins, oos, sim = t.get("insample"), t.get("oos"), t.get("sim") or {}
    if not ins:
        return {}, "insufficient"
    sign = np.sign(ins["coefs"][0])
    c = {}
    c["insample_fdr"] = t["q_insample"] is not None and t["q_insample"] <= Q_SUPPORT
    ctl = ins.get("controls")
    c["controls"] = bool(
        ctl
        and ctl["p"] is not None
        and ctl["p"] <= 0.05
        and np.sign(ctl["coefs"][0]) == sign
    )
    c["oos_cw"] = bool(
        oos and oos["cw_p"] is not None and oos["cw_p"] <= 0.05 and oos["r2_oos"] > 0
    )
    c["oos_fdr"] = t["q_oos"] is not None and t["q_oos"] <= Q_SUPPORT
    base, stress = sim.get("base"), sim.get("stress")
    c["oos_net"] = bool(
        base
        and base["p_net_one_sided"] is not None
        and base["p_net_one_sided"] <= 0.05
        and base["ann_net"] > 0
    )
    c["oos_stress"] = bool(stress and stress["ann_net"] > 0)
    eras = ins.get("eras") or {}
    c["eras"] = len(eras) >= 2 and all(
        np.sign(e["coef"]) == sign for e in eras.values()
    )
    ex = ins.get("ex_crisis")
    c["ex_crisis"] = bool(
        ex and np.sign(ex["coef"]) == sign and ex["p"] is not None and ex["p"] <= 0.10
    )
    if all(c.values()):
        status = "supported"
    elif (ins["p"] is not None and ins["p"] <= 0.05) or c["oos_cw"] or c["oos_net"]:
        status = "fragile"
    else:
        status = "not_supported"
    return c, status


def null_calibration(panel, seed=5, shifts=6):
    """Share of univariate in-sample p <= 0.05 / 0.01 when each feature is circularly shifted >= 1 year against outcomes."""
    rng = np.random.default_rng(seed)
    ps = []
    for (f,) in [m for m in MODELS if len(m) == 1]:
        x = panel["X"][f]
        if len(x) <= 104:  # no random shift with 52 observations on each side
            continue
        for o in P.OUTCOMES:
            for h in P.HORIZONS:
                for _ in range(shifts):
                    k = int(rng.integers(52, len(x) - 52))
                    shifted = dict(panel, X=dict(panel["X"], **{f: np.roll(x, k)}))
                    r = insample(shifted, (f,), o, h, [None] * len(x))
                    if r and r["p"] is not None:
                        ps.append(r["p"])
    ps = np.array(ps)
    return dict(
        tests=int(len(ps)),
        share_05=float((ps <= 0.05).mean()) if len(ps) else None,
        share_01=float((ps <= 0.01).mean()) if len(ps) else None,
    )
