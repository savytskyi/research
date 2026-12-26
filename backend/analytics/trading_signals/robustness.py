"""Robustness of the historical outcome statistics (Phase C2). Descriptive only.

Event clusters. Onsets of one rule whose forward windows overlap (an onset entering fewer than h sessions after the
previous onset) form one cluster: one independent event. Every statistic below weights each onset by 1 / cluster size,
so a cluster counts once however often the rule re-triggered inside it.

Intervals and p-values. Two resampling schemes, both against the rule's own baseline (every decided session with a
complete outcome):
  cluster     resample clusters with replacement; the baseline mean is redrawn by a circular block bootstrap of the
              baseline sessions in time order (block = h sessions), so overlapping baseline windows are not treated as
              independent
  year block  resample calendar years of clusters (volatility regimes persist across adjacent episodes); the baseline
              is redrawn the same way
The 95% interval is the percentile interval of excess* = event mean* − baseline mean*; the two-sided p-value is
2 · min(P(excess* ≤ 0), P(excess* ≥ 0)). ``p`` is the larger of the two schemes.

Multiple testing. Benjamini-Hochberg q-values over every test that was looked at: all rules with at least
MIN_CLUSTERS clusters × horizons 5, 10, 20, 40 × the measures of ``measures`` (``family='primary'``), and separately
over the tail-risk study (``family='tail'``).

Sensitivity. Excluding 2008 and 2020 (any window touching either year, events and baseline alike); entry-date periods
pre-2015, 2015-2019 and 2021-2024 (prices end 2024-04-05); and removing the single cluster whose removal moves the
excess furthest toward zero.

Tail-risk study. Forward realized volatility, path excursions in % and USD/bbl, probabilities of ±$3/$5/$10 moves (at
the horizon and touched along the path), returns beyond the baseline's 5th/10th and 90th/95th percentiles, weighted
quantiles, and for the OVX rule implied (OVX at entry) against subsequent realized volatility. The OVX comparison is a
volatility measurement, not an executable options trade: OVX is a USO options index, not CL options, and an
implied-minus-realized gap ignores premium, skew, hedging costs, path and margin.
"""

import math

import numpy as np
from .outcomes import stable_seed

HORIZONS = (5, 10, 20, 40)
PRIMARY_HORIZON = 20
MIN_CLUSTERS = 10
MIN_PERIOD_CLUSTERS = 5
BOOTSTRAP = 2000
CRISIS_YEARS = ("2008", "2020")
PERIODS = (
    ("2005-01-01", "2014-12-31", "pre-2015"),
    ("2015-01-01", "2019-12-31", "2015–2019"),
    ("2021-01-01", "2024-12-31", "2021–2024"),
)
USD_LEVELS = (3, 5, 10)
CONTEXT_MEASURES = ("ovx_entry", "price_entry")  # described, not tested
FDR = 0.10
PRIORITY = (
    "vol.ovx_elevated_proxy",
    "pos.mm_net_extreme_long",
    "sd.production_surge_unexpected",
    "ms.cl1_cl2_backwardation_strengthening",
)


# Clusters --------------------------------------------------------------------------------------------------------------
def clusters(indices, h):
    """[[entry index, ...], ...]: onsets in time order, a new cluster when an onset enters h or more sessions after the
    previous onset."""
    out = []
    for i in sorted(set(indices)):
        if out and i - out[-1][-1] < h:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def measures(direction):
    """[(name, label, value(row))] tested for a rule: its directional return when it has a direction, and realized vol."""
    out = []
    if direction in ("bullish", "bearish"):
        sign = 1 if direction == "bullish" else -1
        out.append(
            (
                "ret_dir",
                "return in the rule direction (%)",
                lambda r, s=sign: s * r["ret"],
            )
        )
    out.append(
        ("rv", "forward realized volatility (vol points)", lambda r: r.get("rv"))
    )
    return out


def primary_measure(direction):
    return "ret_dir" if direction in ("bullish", "bearish") else "rv"


# Resampling ------------------------------------------------------------------------------------------------------------
def block_means(values, block, draws, rng):
    """Means of ``draws`` circular block-bootstrap resamples of the time-ordered ``values``."""
    a = np.asarray(values, dtype=float)
    n = a.size
    if n == 0:
        return None
    block = max(1, min(block, n))
    k = int(math.ceil(n / block))
    wrapped = np.concatenate([[0.0], np.cumsum(np.concatenate([a, a[: block - 1]]))])
    sums = (
        wrapped[block : block + n] - wrapped[:n]
    )  # circular block sums starting at each session
    starts = rng.integers(0, n, size=(draws, k))
    return sums[starts].sum(axis=1) / (k * block)


def _interval(excess):
    lo, hi = np.quantile(excess, [0.025, 0.975])
    p = 2 * min(float(np.mean(excess <= 0)), float(np.mean(excess >= 0)))
    return [float(lo), float(hi)], max(min(p, 1.0), 1 / (len(excess) + 1))


def wilson(k, n, z=1.96):
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return centre - half, centre + half


def binomial_p(k, n, p0):
    """Exact two-sided binomial p-value of k successes in n trials against rate p0 (probabilities ≤ the observed)."""
    if n == 0 or p0 <= 0 or p0 >= 1:
        return None
    pmf = [math.comb(n, j) * p0**j * (1 - p0) ** (n - j) for j in range(n + 1)]
    return min(1.0, sum(x for x in pmf if x <= pmf[k] * (1 + 1e-9)))


def bh(pvalues):
    """Benjamini-Hochberg q-values (same order; None stays None)."""
    pairs = sorted((p, k) for k, p in enumerate(pvalues) if p is not None)
    m, out, running = len(pairs), [None] * len(pvalues), 1.0
    for rank in range(m, 0, -1):
        p, k = pairs[rank - 1]
        running = min(running, p * m / rank)
        out[k] = running
    return out


def weighted_quantiles(values, weights, qs=(0.05, 0.25, 0.5, 0.75, 0.95)):
    if not values:
        return None
    order = np.argsort(values)
    v, w = (
        np.asarray(values, dtype=float)[order],
        np.asarray(weights, dtype=float)[order],
    )
    cum = (np.cumsum(w) - 0.5 * w) / w.sum()
    return {f"p{int(q * 100):02d}": float(np.interp(q, cum, v)) for q in qs}


class Comparison:
    """Event clusters against the baseline for one rule, horizon and per-session value."""

    def __init__(self, days, rows, event_idx, base_idx, h, value, seed, kind="mean"):
        self.days, self.h, self.seed, self.kind = days, h, seed, kind
        ok = lambda i: rows[i] is not None and value(rows[i]) is not None
        self.base = [i for i in base_idx if ok(i)]
        self.base_values = [float(value(rows[i])) for i in self.base]
        self.clusters = [
            [i for i in c if ok(i)]
            for c in clusters([i for i in event_idx if rows[i] is not None], h)
        ]
        self.clusters = [c for c in self.clusters if c]
        self.value = lambda i: float(value(rows[i]))
        self.rows = rows

    def cluster_values(self, cl=None):
        return [
            float(np.mean([self.value(i) for i in c]))
            for c in (self.clusters if cl is None else cl)
        ]

    def result(self, cl=None, base=None, years=True):
        cl = self.clusters if cl is None else cl
        base_values = self.base_values if base is None else base
        vals = self.cluster_values(cl)
        out = dict(
            n_clusters=len(cl),
            n_onsets=sum(len(c) for c in cl),
            n_baseline=len(base_values),
        )
        if not vals or not base_values:
            return dict(
                out,
                event=float(np.mean(vals)) if vals else None,
                baseline=float(np.mean(base_values)) if base_values else None,
                excess=None,
                ci=None,
                p=None,
            )
        ev, bm = float(np.mean(vals)), float(np.mean(base_values))
        out.update(
            event=ev,
            baseline=bm,
            excess=ev - bm,
            ci=None,
            p=None,
            ci_year=None,
            p_year=None,
            p_cluster=None,
        )
        if len(cl) < MIN_PERIOD_CLUSTERS:
            return out
        if self.kind == "rate":
            # A share of clusters: the bootstrap degenerates when no (or every) cluster has the outcome, so use a Wilson
            # interval on the cluster count and an exact binomial test against the baseline rate.
            n = len(cl)
            k = int(round(ev * n))
            lo, hi = wilson(k, n)
            out.update(
                ci=[lo - bm, hi - bm], p=binomial_p(k, n, bm), method="wilson_binomial"
            )
            return out
        rng = np.random.default_rng(self.seed + len(cl) + len(base_values))
        base_draws = block_means(base_values, self.h, BOOTSTRAP, rng)
        a = np.asarray(vals)
        ev_draws = a[rng.integers(0, a.size, size=(BOOTSTRAP, a.size))].mean(axis=1)
        out["ci"], out["p_cluster"] = _interval(ev_draws - base_draws)
        out["p"] = out["p_cluster"]
        if years:
            by_year = {}
            for c, v in zip(cl, vals):
                by_year.setdefault(self.days[c[0]][:4], []).append(v)
            groups = list(by_year.values())
            out["n_years"] = len(groups)
            if len(groups) >= MIN_PERIOD_CLUSTERS:
                picks = rng.integers(0, len(groups), size=(BOOTSTRAP, len(groups)))
                sums, counts = (
                    np.array([sum(g) for g in groups]),
                    np.array([len(g) for g in groups]),
                )
                out["ci_year"], out["p_year"] = _interval(
                    sums[picks].sum(axis=1) / counts[picks].sum(axis=1) - base_draws
                )
                out["p"] = max(out["p_cluster"], out["p_year"])
        return out

    # Sensitivity -----------------------------------------------------------------------------------------------------
    def _touches(self, i, years):
        end = min(i + self.h, len(self.days) - 1)
        return any(self.days[i][:4] <= y <= self.days[end][:4] for y in years)

    def excluding(self, years=CRISIS_YEARS):
        cl = [c for c in self.clusters if not any(self._touches(i, years) for i in c)]
        base = [
            v
            for i, v in zip(self.base, self.base_values)
            if not self._touches(i, years)
        ]
        return self.result(cl, base, years=False)

    def period(self, start, end):
        cl = [
            c
            for c in self.clusters
            if c[-1] + self.h < len(self.days)
            and start <= self.days[c[0]]
            and self.days[c[-1] + self.h] <= end
        ]
        base = [
            v
            for i, v in zip(self.base, self.base_values)
            if i + self.h < len(self.days)
            and start <= self.days[i]
            and self.days[i + self.h] <= end
        ]
        return self.result(cl, base, years=False)

    def leave_one_out(self, full):
        """The cluster whose removal moves the excess furthest toward zero, and the result without it."""
        if full.get("excess") is None or len(self.clusters) < MIN_PERIOD_CLUSTERS + 1:
            return None
        vals, bm = self.cluster_values(), full["baseline"]
        n, total, sign = len(vals), sum(vals), 1 if full["excess"] >= 0 else -1
        k = min(range(n), key=lambda j: sign * ((total - vals[j]) / (n - 1) - bm))
        rest = self.clusters[:k] + self.clusters[k + 1 :]
        without = self.result(rest, years=False)
        c = self.clusters[k]
        return dict(
            removed=dict(first=self.days[c[0]], onsets=len(c), value=vals[k]),
            **without,
            sign_survives=without["excess"] is not None
            and (without["excess"] >= 0) == (full["excess"] >= 0),
            ci_survives=excludes_zero(without.get("ci"))
            and (without["excess"] >= 0) == (full["excess"] >= 0),
        )

    def weights(self):
        """[(entry index, weight)] with weight 1 / cluster size."""
        return [(i, 1 / len(c)) for c in self.clusters for i in c]


def excludes_zero(ci):
    return bool(ci) and (ci[0] > 0 or ci[1] < 0)


# Tests per rule --------------------------------------------------------------------------------------------------------
def rule_tests(oc, sid, direction, event_idx, base_idx):
    """{h: {measure: result}} with sensitivity analyses at every horizon."""
    days = oc.cl.days
    out = {}
    for h in HORIZONS:
        rows = oc.by_h[h]
        out[h] = {}
        for name, label, value in measures(direction):
            cmp = Comparison(
                days, rows, event_idx, base_idx, h, value, stable_seed(sid, h, name)
            )
            full = cmp.result()
            full.update(
                measure=name,
                label=label,
                h=h,
                excluding_2008_2020=cmp.excluding(),
                periods=[
                    dict(label=lab, start=a, end=b, **cmp.period(a, b))
                    for a, b, lab in PERIODS
                ],
                leave_one_out=cmp.leave_one_out(full),
                cluster_list=[
                    dict(first=days[c[0]], last=days[c[-1]], onsets=len(c), value=v)
                    for c, v in zip(cmp.clusters, cmp.cluster_values())
                ]
                if h == PRIMARY_HORIZON
                else None,
            )
            out[h][name] = full
    return out


def apply_fdr(tests_by_rule, key="q"):
    """Benjamini-Hochberg over every (rule, horizon, measure) test of rules with enough clusters; writes ``key`` and
    ``q_primary`` (the family of 20-session primary measures only)."""
    flat = [
        (sid, h, m)
        for sid, by_h in tests_by_rule.items()
        for h, ms in by_h.items()
        for m in ms
        if ms[m]["n_clusters"] >= MIN_CLUSTERS and ms[m].get("p") is not None
    ]
    for (sid, h, m), q in zip(
        flat, bh([tests_by_rule[sid][h][m]["p"] for sid, h, m in flat])
    ):
        tests_by_rule[sid][h][m][key] = q
    return len(flat)


def apply_fdr_primary(tests_by_rule, primary):
    flat = [
        (sid, primary[sid])
        for sid in tests_by_rule
        if tests_by_rule[sid][PRIMARY_HORIZON][primary[sid]]["n_clusters"]
        >= MIN_CLUSTERS
        and tests_by_rule[sid][PRIMARY_HORIZON][primary[sid]].get("p") is not None
    ]
    for (sid, m), q in zip(
        flat, bh([tests_by_rule[sid][PRIMARY_HORIZON][m]["p"] for sid, m in flat])
    ):
        tests_by_rule[sid][PRIMARY_HORIZON][m]["q_primary"] = q
    return len(flat)


def verdict(tests, direction):
    """Robustness checks of the primary 20-session measure: [(check, passed or None, detail)] and a summary."""
    name = primary_measure(direction)
    t = tests[PRIMARY_HORIZON][name]
    checks = []

    def add(key, label, passed, detail):
        checks.append(dict(key=key, label=label, passed=passed, detail=detail))

    enough = t["n_clusters"] >= MIN_CLUSTERS
    add(
        "sample",
        f"≥ {MIN_CLUSTERS} independent events (clusters)",
        enough,
        f"{t['n_clusters']} clusters from {t['n_onsets']} onsets",
    )
    if not enough or t.get("excess") is None:
        return dict(
            measure=name, checks=checks, passed=0, applicable=1, robust=False, sign=None
        )
    sign = 1 if t["excess"] >= 0 else -1
    same = lambda r: (
        r is not None
        and r.get("excess") is not None
        and (r["excess"] >= 0) == (sign > 0)
    )
    q = t.get("q")
    add(
        "fdr",
        f"Benjamini-Hochberg q ≤ {FDR} (all tests)",
        q is not None and q <= FDR,
        f"q = {q:.3f}" if q is not None else "no p-value",
    )
    add(
        "cluster_ci",
        "Cluster-bootstrap 95% interval excludes the baseline",
        excludes_zero(t["ci"]),
        _fmt_ci(t["ci"]),
    )
    add(
        "year_ci",
        "Year-block 95% interval excludes the baseline",
        excludes_zero(t.get("ci_year")) if t.get("ci_year") else None,
        _fmt_ci(t.get("ci_year"))
        if t.get("ci_year")
        else f"{t.get('n_years', 0)} years (needs {MIN_PERIOD_CLUSTERS})",
    )
    ex = t["excluding_2008_2020"]
    add(
        "ex_crisis",
        "Same sign excluding 2008 and 2020",
        same(ex) if ex["n_clusters"] >= MIN_PERIOD_CLUSTERS else None,
        f"{ex['n_clusters']} clusters, excess {_fmt(ex.get('excess'))} {_fmt_ci(ex.get('ci'))}",
    )
    loo = t["leave_one_out"]
    add(
        "loo",
        "Interval still excludes the baseline without the most influential event",
        loo["ci_survives"] if loo else None,
        f"without {loo['removed']['first']}: excess {_fmt(loo.get('excess'))} {_fmt_ci(loo.get('ci'))}"
        if loo
        else "too few clusters",
    )
    usable = [
        p
        for p in t["periods"]
        if p["n_clusters"] >= MIN_PERIOD_CLUSTERS and p.get("excess") is not None
    ]
    add(
        "periods",
        "Same sign in every period with ≥ 5 clusters (pre-2015, 2015–19, 2021–24)",
        all(same(p) for p in usable) if len(usable) >= 2 else None,
        ", ".join(
            f"{p['label']} {_fmt(p['excess'])} (n {p['n_clusters']})"
            for p in t["periods"]
            if p["n_clusters"]
        )
        or "none",
    )
    hs = [
        tests[h][name]
        for h in HORIZONS
        if h != PRIMARY_HORIZON and tests[h][name].get("excess") is not None
    ]
    add(
        "horizons",
        "Same sign at 5, 10 and 40 sessions",
        all(same(x) for x in hs) if hs else None,
        ", ".join(f"{x['h']}: {_fmt(x['excess'])}" for x in hs),
    )
    applicable = [c for c in checks if c["passed"] is not None]
    passed = sum(1 for c in applicable if c["passed"])
    core = all(
        next(c for c in checks if c["key"] == k)["passed"]
        for k in ("fdr", "cluster_ci")
    )
    robust = core and all(
        c["passed"] is not False
        for c in checks
        if c["key"] in ("ex_crisis", "loo", "periods")
    )
    return dict(
        measure=name,
        checks=checks,
        passed=passed,
        applicable=len(applicable),
        robust=robust,
        sign=sign,
        excess=t["excess"],
        ci=t["ci"],
        q=q,
        q_primary=t.get("q_primary"),
        p=t.get("p"),
    )


def _fmt(x):
    return "—" if x is None else f"{x:+.2f}"


def _fmt_ci(ci):
    return f"[{ci[0]:+.2f}, {ci[1]:+.2f}]" if ci else ""


# Tail-risk study ---------------------------------------------------------------------------------------------------------
def tail_measures():
    """[(name, label, value(row), kind)]; kind 'mean' or 'rate'."""
    out = [
        ("rv", "forward realized volatility (%)", lambda r: r.get("rv"), "mean"),
        ("abs_ret", "absolute return (%)", lambda r: abs(r["ret"]), "mean"),
        ("ret", "return (%)", lambda r: r["ret"], "mean"),
        ("usd", "change (USD/bbl)", lambda r: r["usd"], "mean"),
        ("mfe_pct", "largest rise along the path (%)", lambda r: r["up"], "mean"),
        ("mae_pct", "largest fall along the path (%)", lambda r: -r["down"], "mean"),
        (
            "mfe_usd",
            "largest rise along the path (USD/bbl)",
            lambda r: r["usd_up"],
            "mean",
        ),
        (
            "mae_usd",
            "largest fall along the path (USD/bbl)",
            lambda r: -r["usd_down"],
            "mean",
        ),
    ]
    for x in USD_LEVELS:
        out += [
            (
                f"end_abs_{x}",
                f"move of ≥ ${x} either way at the horizon",
                lambda r, x=x: float(abs(r["usd"]) >= x),
                "rate",
            ),
            (
                f"touch_up_{x}",
                f"rise of ≥ ${x} touched",
                lambda r, x=x: float(r["usd_up"] >= x),
                "rate",
            ),
            (
                f"touch_down_{x}",
                f"fall of ≥ ${x} touched",
                lambda r, x=x: float(r["usd_down"] <= -x),
                "rate",
            ),
        ]
    return out


def tail_study(oc, sid, direction, event_idx, base_idx):
    """{h: {measures, probabilities, quantiles, ovx}}: forward-risk outcomes of the rule's events against its baseline."""
    days = oc.cl.days
    out = {}
    for h in HORIZONS:
        rows = oc.by_h[h]
        base_rets = [rows[i]["ret"] for i in base_idx if rows[i] is not None]
        if not base_rets:
            out[h] = None
            continue
        q = dict(
            zip(
                ("p05", "p10", "p90", "p95"),
                np.quantile(base_rets, [0.05, 0.10, 0.90, 0.95]).tolist(),
            )
        )
        specs = tail_measures() + [
            (
                "below_p05",
                f"return below the baseline 5th percentile ({q['p05']:+.1f}%)",
                lambda r: float(r["ret"] <= q["p05"]),
                "rate",
            ),
            (
                "below_p10",
                f"return below the baseline 10th percentile ({q['p10']:+.1f}%)",
                lambda r: float(r["ret"] <= q["p10"]),
                "rate",
            ),
            (
                "above_p90",
                f"return above the baseline 90th percentile ({q['p90']:+.1f}%)",
                lambda r: float(r["ret"] >= q["p90"]),
                "rate",
            ),
            (
                "above_p95",
                f"return above the baseline 95th percentile ({q['p95']:+.1f}%)",
                lambda r: float(r["ret"] >= q["p95"]),
                "rate",
            ),
        ]
        specs.append(
            (
                "price_entry",
                "entry settlement (USD/bbl; context for the dollar thresholds)",
                lambda r: r.get("price"),
                "mean",
            )
        )
        if h >= 20:
            specs += [
                (
                    "rv_minus_ovx",
                    "realized minus OVX at entry (vol points)",
                    lambda r: r.get("rv_minus_ovx"),
                    "mean",
                ),
                (
                    "rv_over_ovx",
                    "realized / OVX at entry",
                    lambda r: (
                        r["rv"] / r["ovx"]
                        if r.get("ovx") and r.get("rv") is not None
                        else None
                    ),
                    "mean",
                ),
                (
                    "rv_above_ovx",
                    "realized above OVX at entry",
                    lambda r: (
                        float(r["rv"] > r["ovx"])
                        if r.get("ovx") and r.get("rv") is not None
                        else None
                    ),
                    "rate",
                ),
                ("ovx_entry", "OVX at entry", lambda r: r.get("ovx"), "mean"),
            ]
        results = {}
        for name, label, value, kind in specs:
            cmp = Comparison(
                days,
                rows,
                event_idx,
                base_idx,
                h,
                value,
                stable_seed("tail", sid, h, name),
                kind,
            )
            r = cmp.result(years=False)
            results[name] = dict(
                label=label,
                kind=kind,
                **{
                    k: r.get(k)
                    for k in (
                        "n_clusters",
                        "n_onsets",
                        "event",
                        "baseline",
                        "excess",
                        "ci",
                        "p",
                    )
                },
            )
        # Weighted quantiles of the main distributions
        cmp = Comparison(days, rows, event_idx, base_idx, h, lambda r: r["ret"], 0)
        w = cmp.weights()
        quant = {}
        for name, value in (
            ("ret", lambda r: r["ret"]),
            ("usd", lambda r: r["usd"]),
            ("rv", lambda r: r.get("rv")),
            ("mfe_pct", lambda r: r["up"]),
            ("mae_pct", lambda r: -r["down"]),
            ("mfe_usd", lambda r: r["usd_up"]),
            ("mae_usd", lambda r: -r["usd_down"]),
        ):
            ev = [(value(rows[i]), wt) for i, wt in w if value(rows[i]) is not None]
            bv = [
                value(rows[i])
                for i in base_idx
                if rows[i] is not None and value(rows[i]) is not None
            ]
            quant[name] = dict(
                event=weighted_quantiles([v for v, _ in ev], [wt for _, wt in ev])
                if ev
                else None,
                baseline=weighted_quantiles(bv, [1.0] * len(bv)) if bv else None,
            )
        out[h] = dict(
            h=h,
            n_clusters=len(cmp.clusters),
            baseline_return_quantiles=q,
            measures=results,
            quantiles=quant,
        )
    return out


def apply_tail_fdr(studies):
    flat = [
        (sid, h, m)
        for sid, by_h in studies.items()
        for h, st in by_h.items()
        if st
        for m, r in st["measures"].items()
        if r["n_clusters"] >= MIN_CLUSTERS
        and r.get("p") is not None
        and m not in CONTEXT_MEASURES
    ]
    for (sid, h, m), q in zip(
        flat, bh([studies[sid][h]["measures"][m]["p"] for sid, h, m in flat])
    ):
        studies[sid][h]["measures"][m]["q"] = q
    return len(flat)


def horizon_profile(
    study,
    names=(
        "rv",
        "mae_usd",
        "mfe_usd",
        "touch_down_5",
        "touch_up_5",
        "below_p05",
        "above_p95",
    ),
):
    """Per measure: excess at each horizon and the horizons whose interval excludes the baseline."""
    out = {}
    for name in names:
        row = {}
        for h, st in study.items():
            r = st and st["measures"].get(name)
            if r:
                row[h] = dict(
                    excess=r["excess"],
                    ci=r["ci"],
                    q=r.get("q"),
                    event=r["event"],
                    baseline=r["baseline"],
                )
        sig = [h for h, r in row.items() if excludes_zero(r["ci"])]
        signs = {r["excess"] > 0 for r in row.values() if r["excess"] is not None}
        out[name] = dict(
            by_h=row,
            horizons_excluding_baseline=sig,
            differs_across_horizons=bool(sig) and len(sig) < len(row) or len(signs) > 1,
        )
    return out


# Overlap between rules -------------------------------------------------------------------------------------------------
def overlaps(states, holding, days_window=10, min_phi=0.4, min_share=0.5):
    """Pairs of rules whose holding days are correlated (phi on days both are decided) or whose onsets coincide (share
    of one rule's onsets with an onset of the other within ``days_window`` research days)."""
    ids = sorted(states)
    days = sorted({d for sid in ids for d, _ in states[sid]})
    pos = {d: k for k, d in enumerate(days)}
    mats, ons = {}, {}
    for sid in ids:
        a = np.full(len(days), np.nan)
        prev, out = False, []
        for d, st in states[sid]:
            if st == "unknown":
                continue
            now = st in holding
            a[pos[d]] = 1.0 if now else 0.0
            if now and not prev:
                out.append(pos[d])
            prev = now
        mats[sid], ons[sid] = a, np.asarray(out)
    pairs = []
    for x in range(len(ids)):
        for y in range(x + 1, len(ids)):
            a, b = mats[ids[x]], mats[ids[y]]
            both = ~np.isnan(a) & ~np.isnan(b)
            phi = None
            if both.sum() >= 250 and a[both].std() > 0 and b[both].std() > 0:
                phi = float(np.corrcoef(a[both], b[both])[0, 1])
            oa, ob = ons[ids[x]], ons[ids[y]]
            share = lambda p, q: (
                float(np.mean([np.min(np.abs(q - t)) <= days_window for t in p]))
                if p.size and q.size
                else None
            )
            sa, sb = share(oa, ob), share(ob, oa)
            co_active = (
                float(
                    np.mean((a[both] == 1) & (b[both] == 1))
                    / max(1e-9, np.mean(a[both] == 1))
                )
                if both.any() and np.any(a[both] == 1)
                else None
            )
            flagged = (phi is not None and phi >= min_phi) or any(
                s is not None and s >= min_share for s in (sa, sb)
            )
            if flagged:
                pairs.append(
                    dict(
                        a=ids[x],
                        b=ids[y],
                        phi=phi,
                        onset_share_a=sa,
                        onset_share_b=sb,
                        active_share_a=co_active,
                        onsets_a=int(oa.size),
                        onsets_b=int(ob.size),
                    )
                )
    pairs.sort(
        key=lambda p: (
            -max(p["phi"] or 0, p["onset_share_a"] or 0, p["onset_share_b"] or 0)
        )
    )
    return dict(
        pairs=pairs,
        window_days=days_window,
        min_phi=min_phi,
        min_share=min_share,
        note=(
            "phi: correlation of daily holding indicators on days both rules are decided. onset share: share of a "
            f"rule's onsets with an onset of the other within {days_window} research days. Flagged when phi ≥ "
            f"{min_phi} or either share ≥ {min_share}. Overlapping rules are not independent confirmations."
        ),
    )
