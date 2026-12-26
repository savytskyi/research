"""The positioning predictability study: hypotheses, in-sample tests, controls, regimes,
walk-forward out-of-sample validation with simulated execution, multiple-testing correction and classification.

Every threshold below was fixed before any result was seen and is not tuned: 3-year trailing window, extremes at the
90th/10th trailing percentile, neutral 25th-75th, eras of five years, training minimum 156 matured decisions.
"""

import math

import numpy as np

from . import stats as st
from .data import CATEGORIES, CATEGORY_LABELS, MARKET_LABELS
from .features import CONTINUOUS, DIVERGENCES, HORIZONS

HIGH, LOW, NEUTRAL = 90.0, 10.0, (25.0, 75.0)
ERAS = (
    ("2006-2010", "2006-01-01", "2010-12-31"),
    ("2011-2015", "2011-01-01", "2015-12-31"),
    ("2016-2020", "2016-01-01", "2020-12-31"),
    ("2021-2026", "2021-01-01", "2026-12-31"),
)
MIN_TRAIN = 156  # matured decisions before the first out-of-sample decision
MIN_TRAIN_EVENTS = 8  # independent training events before an extreme bucket may trade
BOOT_REPS = 2000
COSTS = dict(
    base=dict(
        trade=0.0125,
        roll=0.015,
        label="1 tick slippage + $2.50/contract fees per side; roll 1 tick + fees",
    ),
    stress=dict(
        trade=0.0325,
        roll=0.035,
        label="3 ticks slippage + fees per side; roll 3 ticks + fees",
    ),
)
Q_SUPPORT = 0.10
# A relationship is "supported" only if every one of these holds (fixed before the results were seen).
CORE_CHECKS = (
    "insample_fdr",
    "controls",
    "oos_net",
    "oos_fdr",
    "oos_stress",
    "eras",
    "ex_crisis",
)
CHECK_LABELS = dict(
    insample_fdr="In-sample q ≤ 0.10 (Benjamini-Hochberg over every test)",
    insample_raw="In-sample p ≤ 0.05 before correction",
    controls="Survives momentum, term-structure and volatility controls (p ≤ 0.05, same sign)",
    oos_net="Walk-forward strategy profitable after base costs (one-sided p ≤ 0.05)",
    oos_fdr="Walk-forward result q ≤ 0.10 across every test",
    oos_stress="Walk-forward net return still positive at stress costs",
    eras="Same sign in at least 3 of 4 five-year eras",
    ex_crisis="Holds without 2008 and 2020 (p ≤ 0.05, same sign)",
    oos_forecast="Walk-forward forecast beats the historical mean (Clark-West p ≤ 0.05)",
)
QUINTILE_CUTS = (
    -0.8416,
    -0.2533,
    0.2533,
    0.8416,
)  # standard-normal quintiles for z-type features (fixed, PIT)
FEATURE_LABELS = dict(
    z="Net % OI level (3y z-score)",
    d1z="1-week change in net % OI",
    d4z="4-week change in net % OI",
    long_z="Gross longs % OI (3y z)",
    short_z="Gross shorts % OI (3y z)",
    mm_pmpu="Divergence: Managed Money vs Producers (z_MM + z_PMPU)",
    mm_sd="Divergence: Managed Money vs Swap Dealers (z_MM + z_SD)",
    mm_oth="Divergence: Managed Money vs Other Reportables (z_MM − z_OTH)",
    wti_brent="Divergence: Managed Money WTI vs Brent (z_WTI − z_Brent)",
)


# Hypotheses -----------------------------------------------------------------------------------------------------------
def hypotheses(markets):
    out = []
    for m in markets:
        for c in CATEGORIES:
            for f in CONTINUOUS:
                out.append(
                    dict(
                        id=f"{m}.{c}.{f}",
                        market=m,
                        group=c,
                        feature=f"{c}.{f}",
                        pct=None,
                        kind="continuous",
                        timing="own",
                        label=f"{MARKET_LABELS[m]} {CATEGORY_LABELS[c]}: {FEATURE_LABELS[f]}",
                    )
                )
            for side in ("high", "low"):
                out.append(
                    dict(
                        id=f"{m}.{c}.extreme_{side}",
                        market=m,
                        group=c,
                        feature=f"{c}.z",
                        pct=f"{c}.pct",
                        kind=f"extreme_{side}",
                        timing="own",
                        label=f"{MARKET_LABELS[m]} {CATEGORY_LABELS[c]}: net % OI {'above the 90th' if side == 'high' else 'below the 10th'} 3y percentile",
                    )
                )
        divs = DIVERGENCES + (
            ("wti_brent",) if m == "wti" and "brent" in markets else ()
        )
        for d in divs:
            timing = "x" if d == "wti_brent" else "own"
            out.append(
                dict(
                    id=f"{m}.div.{d}",
                    market=m,
                    group="div",
                    feature=f"div.{d}",
                    pct=None,
                    kind="continuous",
                    timing=timing,
                    label=f"{MARKET_LABELS[m]} {FEATURE_LABELS[d]}",
                )
            )
            for side in ("high", "low"):
                out.append(
                    dict(
                        id=f"{m}.div.{d}.extreme_{side}",
                        market=m,
                        group="div",
                        feature=f"div.{d}",
                        pct=f"div.{d}.pct",
                        kind=f"extreme_{side}",
                        timing=timing,
                        label=f"{MARKET_LABELS[m]} {FEATURE_LABELS[d]} {'above the 90th' if side == 'high' else 'below the 10th'} percentile",
                    )
                )
    return out


# Samples --------------------------------------------------------------------------------------------------------------
CONTROL_KEYS = ("mom1", "mom4", "mom12", "term", "vol")


def sample(panel, hyp, h):
    """Time-ordered arrays for one hypothesis and horizon (decisions with a feature and a complete outcome)."""
    rows = []
    for r in panel[hyp["market"]]:
        x = r["features"].get(hyp["feature"])
        pct = r["features"].get(hyp["pct"]) if hyp["pct"] else None
        if x is None or (hyp["pct"] and pct is None):
            continue
        o = r["out_x" if hyp["timing"] == "x" else "out"][h]
        if o is None:
            continue
        ctl = r["controls_x" if hyp["timing"] == "x" else "controls"]
        entry = r["entry_x" if hyp["timing"] == "x" else "entry"]
        rows.append((r, x, pct, o, ctl, entry))
    if not rows:
        return None
    rows.sort(key=lambda row: row[5])
    s = dict(
        date=[r[0]["date"] for r in rows],
        available=[r[0]["available"] for r in rows],
        x=np.array([r[1] for r in rows], float),
        pct=np.array([np.nan if r[2] is None else r[2] for r in rows], float),
        y=np.array([r[3][0] for r in rows]),
        mae=np.array([r[3][1] for r in rows]),
        mfe=np.array([r[3][2] for r in rows]),
        entry=np.array([r[5] for r in rows], int),
    )
    ctl = np.full((len(rows), len(CONTROL_KEYS)), np.nan)
    vol_high = np.full(len(rows), np.nan)
    for i, r in enumerate(rows):
        c = r[4]
        if c:
            ctl[i] = [np.nan if c[k] is None else c[k] for k in CONTROL_KEYS]
            vol_high[i] = np.nan if c["vol_high"] is None else float(c["vol_high"])
    s["controls"], s["vol_high"] = ctl, vol_high
    s["session"] = [r[4]["session"] if r[4] else None for r in rows]
    return s


def lag_for(h):
    return h // 5 + 1


def block_for(h):
    return max(4, 2 * (h // 5))


def era_index(dates):
    out = np.full(len(dates), -1)
    for k, (_, a, b) in enumerate(ERAS):
        for i, d in enumerate(dates):
            if a <= d <= b:
                out[i] = k
    return out


def masks(s, kind):
    """(event mask, neutral mask) for an extreme hypothesis."""
    pct = s["pct"]
    ev = pct >= HIGH if kind == "extreme_high" else pct <= LOW
    neutral = (pct >= NEUTRAL[0]) & (pct <= NEUTRAL[1])
    return ev, neutral


def regime_masks(s):
    ctl = s["controls"]
    eras = era_index(s["date"])
    out = {name: eras == k for k, (name, _, _) in enumerate(ERAS)}
    out["High volatility"] = s["vol_high"] == 1
    out["Low volatility"] = s["vol_high"] == 0
    out["Uptrend (12w momentum > 0)"] = ctl[:, 2] > 0
    out["Downtrend (12w momentum < 0)"] = ctl[:, 2] < 0
    out["Backwardation"] = ctl[:, 3] > 0
    out["Contango"] = ctl[:, 3] < 0
    return out


# In-sample ------------------------------------------------------------------------------------------------------------
def bucket_stats(s, mask, h):
    y = s["y"][mask]
    n = int(mask.sum())
    if n == 0:
        return dict(n=0)
    entries = s["entry"][mask]
    n_ind = st.independent_count(entries.tolist(), h)
    hits = float((y > 0).mean())
    lo, hi = st.wilson(round(hits * n_ind), n_ind)
    ci = st.bootstrap_mean(y, block_for(h), BOOT_REPS) if n >= 5 else None
    return dict(
        n=n,
        n_indep=n_ind,
        mean=float(y.mean()),
        median=float(np.median(y)),
        hit=hits,
        hit_ci=[lo, hi],
        mean_ci=list(ci) if ci else None,
        mae_mean=float(s["mae"][mask].mean()),
        mae_worst=float(s["mae"][mask].min()),
        mfe_mean=float(s["mfe"][mask].mean()),
        sd=float(y.std(ddof=1)) if n > 1 else None,
    )


def test_continuous(s, h):
    x, y = s["x"], s["y"]
    if np.ptp(x) == 0 or np.ptp(y) == 0:
        return None
    xs = (x - x.mean()) / x.std(ddof=1)
    r = st.ols_hac(y, xs, lag_for(h))
    if r is None or r["p"][1] is None:
        return None
    k = h // 5
    p_off, b_off = [], []
    for off in range(k):  # non-overlapping subsamples, one per offset
        rr = st.ols_hac(y[off::k], xs[off::k], 1)
        if rr and rr["p"][1] is not None:
            p_off.append(rr["p"][1])
            b_off.append(float(rr["beta"][1]))
    p_non = float(np.median(p_off)) if p_off else None
    out = dict(
        n=len(y),
        n_indep=len(y) // k,
        slope=float(r["beta"][1]),
        t_hac=float(r["t"][1]),
        p_hac=r["p"][1],
        p_nonoverlap=p_non,
        slope_nonoverlap=float(np.mean(b_off)) if b_off else None,
        ic=st.spearman(x, y),
        r2=float(1 - (r["resid"] ** 2).sum() / ((y - y.mean()) ** 2).sum()),
    )
    out["p"] = max(out["p_hac"], p_non) if p_non is not None else out["p_hac"]
    out["effect"] = out["slope"]  # log return per 1 sd of the feature
    # Controls: momentum (1, 4, 12 weeks), term structure and 20-session volatility
    ok = ~np.isnan(s["controls"]).any(1)
    if ok.sum() >= 60:
        X = np.column_stack([xs[ok], s["controls"][ok]])
        rc = st.ols_hac(y[ok], X, lag_for(h))
        if rc:
            out["controls"] = dict(
                n=int(ok.sum()),
                coef=float(rc["beta"][1]),
                t=float(rc["t"][1]),
                p=rc["p"][1],
                coefs={
                    k_: dict(coef=float(rc["beta"][j + 2]), t=float(rc["t"][j + 2]))
                    for j, k_ in enumerate(CONTROL_KEYS)
                },
            )
    # Quintile description by fixed PIT cutoffs (z-type features)
    edges = (-np.inf,) + QUINTILE_CUTS + (np.inf,)
    out["quintiles"] = []
    for q in range(5):
        m = (x > edges[q]) & (x <= edges[q + 1])
        b = bucket_stats(s, m, h)
        b["range"] = [
            None if not np.isfinite(edges[q]) else edges[q],
            None if not np.isfinite(edges[q + 1]) else edges[q + 1],
        ]
        out["quintiles"].append(b)
    # Regimes
    out["regimes"] = {}
    for name, m in regime_masks(s).items():
        if m.sum() >= 40:
            rr = st.ols_hac(y[m], xs[m], lag_for(h))
            if rr:
                out["regimes"][name] = dict(
                    n=int(m.sum()), slope=float(rr["beta"][1]), t=float(rr["t"][1])
                )
    return out


def test_extreme(s, h, kind):
    ev, neutral = masks(s, kind)
    if ev.sum() < 5 or neutral.sum() < 20:
        return dict(n=int(ev.sum()), insufficient=True)
    y = s["y"]
    sub = ev | neutral
    r = st.ols_hac(y[sub], ev[sub].astype(float), lag_for(h))
    boot = st.bootstrap_diff(y, ev, neutral, block_for(h), BOOT_REPS)
    boot_all = st.bootstrap_diff(
        y, ev, np.ones(len(y), bool), block_for(h), BOOT_REPS, seed=9
    )
    ev_s, neu_s = bucket_stats(s, ev, h), bucket_stats(s, neutral, h)
    out = dict(
        n=int(ev.sum()),
        n_indep=ev_s["n_indep"],
        diff_neutral=float(y[ev].mean() - y[neutral].mean()),
        diff_all=float(y[ev].mean() - y.mean()),
        p_hac=r["p"][1] if r else None,
        ci_neutral=list(boot[:2]) if boot else None,
        p_boot=boot[2] if boot else None,
        ci_all=list(boot_all[:2]) if boot_all else None,
        p_boot_all=boot_all[2] if boot_all else None,
        event=ev_s,
        neutral=neu_s,
    )
    ps = [p for p in (out["p_hac"], out["p_boot"]) if p is not None]
    out["p"] = max(ps) if ps else None
    out["effect"] = out["diff_neutral"]
    # Hit rate against the neutral hit rate, on independent events
    k = round(ev_s["hit"] * ev_s["n_indep"])
    out["hit_p"] = st.binom_p(k, ev_s["n_indep"], min(max(neu_s["hit"], 0.01), 0.99))
    ok = sub & ~np.isnan(s["controls"]).any(1)
    if ok.sum() >= 60 and (ev & ok).sum() >= 5:
        X = np.column_stack([ev[ok].astype(float), s["controls"][ok]])
        rc = st.ols_hac(y[ok], X, lag_for(h))
        if rc:
            out["controls"] = dict(
                n=int(ok.sum()),
                coef=float(rc["beta"][1]),
                t=float(rc["t"][1]),
                p=rc["p"][1],
            )
    out["regimes"] = {}
    for name, m in regime_masks(s).items():
        e, n_ = ev & m, neutral & m
        if e.sum() >= 3 and n_.sum() >= 10:
            out["regimes"][name] = dict(
                n=int(e.sum()),
                n_indep=st.independent_count(s["entry"][e].tolist(), h),
                diff=float(y[e].mean() - y[n_].mean()),
            )
    return out


def ex_crisis(s, h, kind):
    """Effect and HAC p without decisions whose outcome window starts in 2008 or 2020."""
    keep = np.array([d[:4] not in ("2008", "2020") for d in s["date"]])
    y, x = s["y"][keep], s["x"][keep]
    if kind == "continuous":
        if len(y) < 60 or np.ptp(x) == 0 or np.ptp(y) == 0:
            return None
        r = st.ols_hac(y, (x - x.mean()) / x.std(ddof=1), lag_for(h))
        return (
            dict(n=int(len(y)), effect=float(r["beta"][1]), p=r["p"][1]) if r else None
        )
    ev, neutral = masks(dict(pct=s["pct"][keep]), kind)
    if ev.sum() < 5 or neutral.sum() < 20:
        return None
    sub = ev | neutral
    r = st.ols_hac(y[sub], ev[sub].astype(float), lag_for(h))
    return (
        dict(
            n=int(ev.sum()), effect=float(y[ev].mean() - y[neutral].mean()), p=r["p"][1]
        )
        if r
        else None
    )


# Walk-forward and execution --------------------------------------------------------------------------------------------
def walk_forward(s, h, kind):
    """Out-of-sample positions in [-1, 1] per decision, trained only on decisions matured by each decision day."""
    n = len(s["y"])
    pos = np.full(n, np.nan)
    pred = np.full(n, np.nan)
    bench = np.full(n, np.nan)
    sess = [None if v is None else v for v in s["session"]]
    entry, y, x = s["entry"], s["y"], s["x"]
    exit_ = entry + h
    # prefix sums: decisions are in time order and exits are monotone in entries
    for j in range(n):
        if sess[j] is None:
            continue
        known = (
            entry[j] - 1
        )  # the close of the last session on or before the decision day (entry is the next session)
        m = int(np.searchsorted(exit_, known, side="right"))  # rows 0..m-1 have matured
        if m < MIN_TRAIN:
            continue
        ytr = y[:m]
        if kind == "continuous":
            xtr = x[:m]
            vx = xtr.var()
            if vx <= 0:
                continue
            b = ((xtr - xtr.mean()) * (ytr - ytr.mean())).mean() / vx
            a = ytr.mean() - b * xtr.mean()
            pred[j], bench[j] = a + b * x[j], ytr.mean()
            pos[j] = (
                math.copysign(1, b) * float(np.clip(x[j], -1, 1)) if b != 0 else 0.0
            )
        else:
            ev, _ = masks(dict(pct=s["pct"][:m]), kind)
            in_ev = (
                (s["pct"][j] >= HIGH)
                if kind == "extreme_high"
                else (s["pct"][j] <= LOW)
            )
            pos[j] = 0.0
            if (
                in_ev
                and ev.sum()
                and st.independent_count(entry[:m][ev].tolist(), h) >= MIN_TRAIN_EVENTS
            ):
                diff = ytr[ev].mean() - ytr.mean()
                pos[j] = float(np.sign(diff))
    return pos, pred, bench


def futures_turnover(position, opened, roll):
    """At a roll close, only exposure carried through the close uses a spread."""
    previous = np.concatenate(([0.0], position[:-1]))
    carried = position - opened
    outright = np.where(
        roll, np.abs(previous - carried) + np.abs(opened), np.abs(position - previous)
    )
    return outright, np.where(roll, np.abs(carried), 0.0)


def futures_costs(prices, position, opened, cost):
    """Convert dollar costs to returns only where there is turnover."""
    outright, rolled = futures_turnover(position, opened, prices.roll)
    costs = np.divide(
        outright * cost["trade"] + rolled * cost["roll"],
        prices.price,
        out=np.zeros_like(position),
        where=(outright != 0) | (rolled != 0),
    )
    return outright, costs


def simulation_price_issue(prices, returns, active):
    """The normalized simulation needs real marks and returns for every exposed tranche."""
    marks = active.copy()
    marks[1:] |= active[:-1]
    unavailable = (marks & (~np.isfinite(prices.price) | (prices.price <= 0))).copy()
    unavailable[1:] |= active[:-1] & ~np.isfinite(returns[1:])
    if unavailable.any():
        i = int(np.argmax(unavailable))
        day = prices.sessions[i]
        if prices.price[i] <= 0:
            return f"Percentage simulation requires positive futures prices ({day})."
        return f"Missing futures mark or return for an open tranche ({day})."
    return None


def simulate(prices, s, pos, h, cost):
    """Daily P&L of 1/K overlapping tranches (K = h/5), each opened at its entry settlement and held h sessions."""
    n_sess = len(prices.sessions)
    K = h // 5
    P = np.zeros(n_sess)
    opened = np.zeros(n_sess)
    active = np.zeros(n_sess, dtype=bool)
    tranche = []
    for j in np.where(~np.isnan(pos))[0]:
        e = int(s["entry"][j])
        if pos[j] != 0:
            weight = pos[j] / K
            P[e : e + h] += weight
            opened[e] += weight
            active[e : e + h] = True
        tranche.append((e, pos[j]))
    if not tranche:
        return None
    first = tranche[0][0]
    last = max(e for e, _ in tranche) + h
    if reason := simulation_price_issue(prices, prices.trade_ret, active):
        return dict(reason=reason)
    simple = np.expm1(prices.trade_ret)
    gross = np.zeros(n_sess)
    gross[1:] = P[:-1] * np.where(active[:-1], simple[1:], 0.0)
    dP, costs = futures_costs(prices, P, opened, cost)
    span = slice(first, min(last + 1, n_sess))
    g, c = gross[span], costs[span]
    net = g - c
    days = prices.sessions[span]
    ret_cl = simple[span]
    lag = max(5, h)
    mh = st.mean_hac(net, lag)
    alpha = st.ols_hac(net, ret_cl, lag) if np.isfinite(ret_cl).all() else None
    ann = 252

    def sharpe(v):
        sd = v.std(ddof=1)
        return float(v.mean() / sd * math.sqrt(ann)) if sd > 0 else None

    eq_net, eq_gross = np.cumsum(net), np.cumsum(g)
    trades = [(e, p_) for e, p_ in tranche if p_ != 0]
    tr_ret = []
    price = prices.price
    for (
        e,
        p_,
    ) in (
        trades
    ):  # per-tranche net return (entry and exit costs, rolls inside the window)
        win = slice(e + 1, e + h + 1)
        rr = float(
            p_ * simple[win].sum()
            - abs(p_)
            * (
                cost["trade"] * (1 / price[e] + 1 / price[e + h])
                + (
                    prices.roll[e + 1 : e + h].astype(float)
                    * cost["roll"]
                    / price[e + 1 : e + h]
                ).sum()
            )
        )
        tr_ret.append(rr)
    years = len(net) / ann
    return dict(
        first=days[0],
        last=days[-1],
        sessions=len(net),
        active_share=float((np.abs(P[span]) > 0).mean()),
        ann_return_gross=float(g.mean() * ann),
        ann_return_net=float(net.mean() * ann),
        ann_vol=float(net.std(ddof=1) * math.sqrt(ann)),
        sharpe_gross=sharpe(g),
        sharpe_net=sharpe(net),
        max_dd_net=st.max_drawdown(eq_net),
        total_cost=float(c.sum()),
        turnover_per_year=float(dP[span].sum() / years) if years else None,
        t_net=mh[2] if mh else None,
        p_net=mh[3] if mh else None,
        alpha_ann=float(alpha["beta"][0] * ann) if alpha else None,
        alpha_t=float(alpha["t"][0]) if alpha else None,
        beta=float(alpha["beta"][1]) if alpha else None,
        trades=len(trades),
        trade_hit=float(np.mean([r_ > 0 for r_ in tr_ret])) if tr_ret else None,
        trade_mean=float(np.mean(tr_ret)) if tr_ret else None,
        curve=dict(days=days, net=eq_net, gross=eq_gross),
    )


def oos_stats(s, pos, pred, bench, h, kind):
    ok = ~np.isnan(pos)
    if ok.sum() < 20:
        return None
    y = s["y"][ok]
    out = dict(
        first=s["date"][int(np.argmax(ok))],
        n=int(ok.sum()),
        active=int((pos[ok] != 0).sum()),
    )
    if kind == "continuous":
        e_m, e_b = y - pred[ok], y - bench[ok]
        bench_sse = float((e_b**2).sum())
        out["r2_oos"] = float(1 - (e_m**2).sum() / bench_sse) if bench_sse > 0 else None
        cw = st.clark_west(y, bench[ok], pred[ok], lag_for(h))
        out["cw_t"], out["cw_p"] = cw if cw else (None, None)
    pr = pos[ok] * y
    act = pos[ok] != 0
    out["decision_mean"] = float(pr[act].mean()) if act.any() else None
    out["decision_hit"] = float((pr[act] > 0).mean()) if act.any() else None
    # sign stability of the trained direction across the OOS period
    signs = np.sign(pos[ok][act]) if kind != "continuous" else None
    if signs is not None and len(signs):
        out["long_share"] = float((signs > 0).mean())
    return out


# Contemporaneous versus predictive -------------------------------------------------------------------------------------
def lead_lag(panel, market, group):
    rows = panel[market]

    def corr(xkey, ykey):
        xs, ys = [], []
        for r in rows:
            x = r["features"].get(xkey)
            yv = (
                r[ykey]
                if ykey in ("week_ret", "next_week_ret")
                else (r["out"][5][0] if r["out"][5] else None)
            )
            if x is not None and yv is not None:
                xs.append(x)
                ys.append(yv)
        if len(xs) < 30:
            return None
        xs_, ys_ = np.array(xs), np.array(ys)
        if np.ptp(xs_) == 0 or np.ptp(ys_) == 0:
            return None
        rr = st.ols_hac(ys_, (xs_ - xs_.mean()) / xs_.std(ddof=1), 2)
        return dict(
            n=len(xs),
            corr=st.pearson(xs_, ys_),
            t=float(rr["t"][1]) if rr else None,
            p=rr["p"][1] if rr else None,
        )

    out = {}
    for f in ("d1_raw", "z"):
        key = f"{group}.{f}"
        out[f] = dict(
            contemporaneous=corr(key, "week_ret"),
            naive_next_week=corr(key, "next_week_ret"),
            tradable_1w=corr(key, "trade"),
        )
    return out


# Orchestration --------------------------------------------------------------------------------------------------------
def run(panel, prices, markets, log=print):
    hyps = hypotheses(markets)
    tests = []
    for hyp in hyps:
        for h in HORIZONS:
            s = sample(panel, hyp, h)
            if s is None or len(s["y"]) < 60:
                continue
            res = (
                test_continuous(s, h)
                if hyp["kind"] == "continuous"
                else test_extreme(s, h, hyp["kind"])
            )
            if res is None or res.get("insufficient"):
                tests.append(
                    dict(
                        id=f"{hyp['id']}@{h}",
                        hyp=hyp["id"],
                        h=h,
                        insufficient=True,
                        n=res.get("n") if res else 0,
                    )
                )
                continue
            res["ex_crisis"] = ex_crisis(s, h, hyp["kind"])
            pos, pred, bench = walk_forward(s, h, hyp["kind"])
            oos = oos_stats(s, pos, pred, bench, h, hyp["kind"])
            sims = (
                {k: simulate(prices, s, pos, h, c) for k, c in COSTS.items()}
                if oos
                else {}
            )
            simulation_reason = (sims.get("base") or {}).get("reason")
            if simulation_reason:
                sims = {}
            # era sign agreement with the full-sample effect
            eras = {
                k: v for k, v in res["regimes"].items() if k in {e[0] for e in ERAS}
            }
            vals = [v["slope"] if "slope" in v else v["diff"] for v in eras.values()]
            agree = sum(1 for v in vals if np.sign(v) == np.sign(res["effect"]))
            tests.append(
                dict(
                    id=f"{hyp['id']}@{h}",
                    hyp=hyp["id"],
                    h=h,
                    insample=res,
                    oos=oos,
                    sim=sims,
                    simulation_reason=simulation_reason,
                    eras_agree=agree,
                    eras_n=len(vals),
                    first=s["date"][0],
                    last=s["date"][-1],
                )
            )
        log(f"{hyp['id']}: done")
    classify(tests)
    return hyps, tests


def classify(tests):
    """BH (and Holm) across every evaluable test, in-sample and out-of-sample separately, then the fixed criteria."""
    ev = [t for t in tests if not t.get("insufficient")]
    q_is = st.bh([t["insample"]["p"] for t in ev])
    holm_is = st.holm([t["insample"]["p"] for t in ev])
    p_oos = []
    for t in ev:
        sim = t["sim"].get("base") if t["sim"] else None
        p = sim["p_net"] if sim and sim["p_net"] is not None else None
        # one-sided in the profitable direction: a significantly losing strategy is not evidence of an edge
        if p is not None:
            p = p / 2 if sim["t_net"] > 0 else 1 - p / 2
        p_oos.append(p)
    q_oos = st.bh(p_oos)
    for t, q, hq, po, qo in zip(ev, q_is, holm_is, p_oos, q_oos):
        ins, sim = t["insample"], (t["sim"] or {}).get("base")
        ctl = ins.get("controls")
        checks = dict(
            insample_fdr=q is not None and q <= Q_SUPPORT,
            insample_raw=ins["p"] is not None and ins["p"] <= 0.05,
            controls=bool(
                ctl
                and ctl["p"] is not None
                and ctl["p"] <= 0.05
                and np.sign(ctl["coef"]) == np.sign(ins["effect"])
            ),
            oos_net=bool(sim and po is not None and po <= 0.05),
            oos_fdr=qo is not None and qo <= Q_SUPPORT,
            oos_stress=bool(
                t["sim"].get("stress")
                and (t["sim"]["stress"]["ann_return_net"] or 0) > 0
            )
            if t["sim"]
            else False,
            eras=t["eras_n"] >= 3 and t["eras_agree"] >= 3,
            ex_crisis=bool(
                ins.get("ex_crisis")
                and ins["ex_crisis"]["p"] is not None
                and ins["ex_crisis"]["p"] <= 0.05
                and np.sign(ins["ex_crisis"]["effect"]) == np.sign(ins["effect"])
            ),
        )
        if t["oos"] and "cw_p" in t["oos"]:
            checks["oos_forecast"] = (
                t["oos"]["cw_p"] is not None and t["oos"]["cw_p"] <= 0.05
            )
        t.update(q=q, holm=hq, p_oos=po, q_oos=qo, checks=checks)
        core = CORE_CHECKS
        if all(checks[k] for k in core):
            t["status"] = "supported"
        elif checks["insample_raw"] or checks["oos_net"]:
            t["status"] = "fragile"
        else:
            t["status"] = "rejected"
        t["passed"] = sum(1 for v in checks.values() if v)
    for t in tests:
        if t.get("insufficient"):
            t["status"] = "insufficient"


def baseline(panel, prices):
    """Historical unconditional forward returns: every WTI decision, and every CL session."""
    out = {}
    for h in HORIZONS:
        ys = np.array([r["out"][h][0] for r in panel["wti"] if r["out"][h]])
        maes = np.array([r["out"][h][1] for r in panel["wti"] if r["out"][h]])
        sess = [prices.forward(i, h) for i in range(len(prices.sessions))]
        ya = np.array([v[0] for v in sess if v])
        mh = st.mean_hac(ys, lag_for(h))
        out[h] = dict(
            n=len(ys),
            n_indep=len(ys) // (h // 5),
            mean=float(ys.mean()) if len(ys) else None,
            median=float(np.median(ys)) if len(ys) else None,
            hit=float((ys > 0).mean()) if len(ys) else None,
            mean_ci=st.bootstrap_mean(ys, block_for(h), BOOT_REPS),
            p_mean=mh[3] if mh else None,
            mae_mean=float(maes.mean()) if len(maes) else None,
            quantiles=st.quantiles(ys),
            all_sessions=dict(
                n=len(ya),
                mean=float(ya.mean()) if len(ya) else None,
                median=float(np.median(ya)) if len(ya) else None,
                hit=float((ya > 0).mean()) if len(ya) else None,
            ),
        )
    return out


def distributions(panel, markets):
    """Conditional forward-return distributions by percentile bucket, per market, group and horizon (for the chart)."""
    out = {}
    groups = [(m, c, f"{c}.pct") for m in markets for c in CATEGORIES]
    groups += [(m, f"div.{d}", f"div.{d}.pct") for m in markets for d in DIVERGENCES]
    if "brent" in markets:
        groups.append(("wti", "div.wti_brent", "div.wti_brent.pct"))
    for m, g, pkey in groups:
        timing = "x" if g == "div.wti_brent" else "own"
        for h in HORIZONS:
            ys, ps = [], []
            for r in panel[m]:
                o = r["out_x" if timing == "x" else "out"][h]
                p = r["features"].get(pkey)
                if o and p is not None:
                    ys.append(o[0])
                    ps.append(p)
            if len(ys) < 60:
                continue
            ys, ps = np.array(ys), np.array(ps)
            edges = np.linspace(*np.percentile(ys, [1, 99]), 25)

            def bucket(mask):
                y = ys[mask]
                if not len(y):
                    return dict(n=0)
                hist = np.histogram(np.clip(y, edges[0], edges[-1]), bins=edges)[0]
                return dict(
                    n=int(len(y)),
                    mean=float(y.mean()),
                    median=float(np.median(y)),
                    hit=float((y > 0).mean()),
                    quantiles=st.quantiles(y),
                    hist=(hist / len(y)).round(4).tolist(),
                )

            out[f"{m}.{g}@{h}"] = dict(
                edges=edges.round(5).tolist(),
                low=bucket(ps <= LOW),
                neutral=bucket((ps >= NEUTRAL[0]) & (ps <= NEUTRAL[1])),
                high=bucket(ps >= HIGH),
                all=bucket(np.ones(len(ys), bool)),
            )
    return out
