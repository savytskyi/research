"""Outcome analysis of reconstructed signal events against roll-adjusted CL returns (Phase C). Descriptive only.

Events. An event is an onset: the first research day a rule becomes ``active`` (``confirmed`` basis) or holds its
activation (``activated`` basis: active or awaiting confirmation) after its last decided state did not. Unknown days are
skipped when looking back, so a data gap inside an episode does not create a second onset.

Timing. A rule evaluated on day D (23:59:59 UTC) is entered at the settlement of the first CL session strictly after D,
so no outcome uses a price the evaluation could have seen. Outcomes compound the roll-adjusted daily returns of
trading_signals.clprices over the next h sessions (h = 1, 5, 10, 20, 40); windows with a missing return are dropped.

Per event and horizon:
  return            simple return over h sessions (%)
  up / down         maximum favourable and adverse cumulative return along the settlement path (≥ 0 / ≤ 0, %); for a
                    bearish rule favourable is ``-down``. Settlement closes only, not intraday extremes
  rv                realized volatility of the h daily log returns, annualized (%), h ≥ 5
  tail_up / _down   log return beyond ±2 σ√h, σ = sd of the 60 daily log returns up to entry (trailing, point in time)
  jump              at least one daily move ≥ 3 σ inside the window
  vol_ratio         rv / trailing 20-session realized volatility at entry (> 1.25 expansion, < 0.8 compression)
  rv_minus_ovx      rv − OVX at entry (implied-vs-realized gap; OVX is a USO proxy)
  usd               same-contract USD/bbl change over h sessions (one barrel held through the rolls), with
  usd_up / usd_down its largest rise and fall along the settlement path, and the entry settlement ``price``

Dependence. Onsets of one rule within h sessions overlap. Every statistic with an interval uses the *independent* set:
onsets taken in time order, each at least h sessions after the previous one kept. Means and medians get 95% bootstrap
intervals (fixed seeds); hit rates get Wilson intervals. The baseline is every session in the rule's decidable window
(state not unknown) with a complete outcome; ``p_random`` is the share of 4,000 random draws of the same size from the
baseline whose mean is at least as far from the baseline mean as the events' (overlap in the baseline makes it
optimistic; treat it as a screen).

Nothing here is a forecast. With 32 rules × 5 horizons × several measures, some in-sample differences will look
significant by chance alone.
"""

from bisect import bisect_right
import hashlib
import math

import numpy as np

HORIZONS = (1, 5, 10, 20, 40)
PRIMARY_HORIZON = 20
TAIL_SIGMA, JUMP_SIGMA, SIGMA_WINDOW, RV_WINDOW = 2.0, 3.0, 60, 20
EXPANSION, COMPRESSION = 1.25, 0.8
ERAS = (
    ("2005-01-01", "2011-12-31"),
    ("2012-01-01", "2017-12-31"),
    ("2018-01-01", "2024-12-31"),
)
BOOTSTRAP, RANDOM_DRAWS = 2000, 4000
MIN_DESCRIBE, MIN_ADEQUATE = 10, 30
HOLDING = ("active", "pending_confirmation", "expired")


def stable_seed(*parts):
    return int(hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:8], 16)


# Per-session outcomes -----------------------------------------------------------------------------------------------
class Outcomes:
    """Outcome of an entry at every CL session (index into ContinuousCL.days)."""

    def __init__(self, cl, ovx=()):
        self.cl = cl
        ovx = sorted(ovx)
        self._ovx_dates, self._ovx_values = [d for d, _ in ovx], [v for _, v in ovx]
        n = len(cl.days)
        self.sigma = [cl.trailing_sd(i, SIGMA_WINDOW) for i in range(n)]
        self.rv20 = [
            (s * math.sqrt(252) * 100)
            if (s := cl.trailing_sd(i, RV_WINDOW)) is not None
            else None
            for i in range(n)
        ]
        self.by_h = {h: [self._one(i, h) for i in range(n)] for h in HORIZONS}
        self.regimes = [self._regime(i) for i in range(n)]

    def ovx_at(self, day):
        i = bisect_right(self._ovx_dates, day)  # the close on or before ``day``
        return self._ovx_values[i - 1] if i else None

    def _one(self, i, h):
        path, dollars = self.cl.path(i, h), self.cl.usd_path(i, h)
        if path is None or dollars is None:
            return None
        cum, total, up, down = 0.0, 0.0, 0.0, 0.0
        for x in path:
            cum += x
            up, down = max(up, math.expm1(cum)), min(down, math.expm1(cum))
        total = cum
        sigma = self.sigma[i]
        rv = (float(np.std(path, ddof=1)) * math.sqrt(252) * 100) if h >= 5 else None
        usd, usd_up, usd_down = 0.0, 0.0, 0.0
        for x in dollars:
            usd += x
            usd_up, usd_down = max(usd_up, usd), min(usd_down, usd)
        out = dict(
            ret=math.expm1(total) * 100,
            up=up * 100,
            down=down * 100,
            rv=rv,
            usd=usd,
            usd_up=usd_up,
            usd_down=usd_down,
            price=self.cl.prices[i],
        )
        if sigma:
            band = TAIL_SIGMA * sigma * math.sqrt(h)
            out.update(
                tail_up=total >= band,
                tail_down=total <= -band,
                jump=max(abs(x) for x in path) >= JUMP_SIGMA * sigma,
            )
        if rv is not None and self.rv20[i]:
            out["vol_ratio"] = rv / self.rv20[i]
        ovx = self.ovx_at(self.cl.days[i])
        if rv is not None and ovx is not None:
            out.update(rv_minus_ovx=rv - ovx, ovx=ovx)
        return out

    def _regime(self, i):
        trend = self.cl.trend(i, 200)
        history = [v for v in self.rv20[max(0, i - 251) : i + 1] if v is not None]
        spread = self.cl.spread(self.cl.days[i])
        return dict(
            trend=None if trend is None else "uptrend" if trend > 0 else "downtrend",
            vol=None
            if self.rv20[i] is None or len(history) < 126
            else "high_vol"
            if self.rv20[i] > float(np.median(history))
            else "low_vol",
            curve=None
            if spread is None
            else "backwardation"
            if spread > 0
            else "contango",
        )


# Events ---------------------------------------------------------------------------------------------------------------
def onsets(states, basis):
    """[(day, state)] onsets from ordered [(day, state)] research days."""
    hold = ("active", "expired") if basis == "confirmed" else HOLDING
    out, last = [], None
    for day, state in states:
        if state == "unknown":
            continue
        now = state in hold and (basis != "confirmed" or state == "active")
        if now and not last:
            out.append((day, state))
        last = state in hold
    return out


def independent(indices, h):
    kept, last = [], None
    for i in sorted(indices):
        if last is None or i - last >= h:
            kept.append(i)
            last = i
    return kept


# Statistics -----------------------------------------------------------------------------------------------------------
def describe(values):
    if not values:
        return dict(n=0)
    a = np.asarray(values, dtype=float)
    q = np.quantile(a, [0.05, 0.25, 0.5, 0.75, 0.95])
    return dict(
        n=int(a.size),
        mean=float(a.mean()),
        median=float(q[2]),
        sd=float(a.std(ddof=1)) if a.size > 1 else None,
        p05=float(q[0]),
        p25=float(q[1]),
        p75=float(q[3]),
        p95=float(q[4]),
    )


def bootstrap(values, seed, stat=np.mean):
    if len(values) < MIN_DESCRIBE:
        return None
    a = np.asarray(values, dtype=float)
    rng = np.random.default_rng(seed)
    draws = stat(a[rng.integers(0, a.size, size=(BOOTSTRAP, a.size))], axis=1)
    lo, hi = np.quantile(draws, [0.025, 0.975])
    return [float(lo), float(hi)]


def wilson(k, n, z=1.96):
    if not n:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [centre - half, centre + half]


def random_p(event_values, baseline_values, seed):
    if len(event_values) < MIN_DESCRIBE or len(baseline_values) < 4 * len(event_values):
        return None
    b = np.asarray(baseline_values, dtype=float)
    rng = np.random.default_rng(seed)
    means = b[rng.integers(0, b.size, size=(RANDOM_DRAWS, len(event_values)))].mean(
        axis=1
    )
    gap = abs(float(np.mean(event_values)) - float(b.mean()))
    return float(np.mean(np.abs(means - b.mean()) >= gap))


def rate(flags):
    flags = [f for f in flags if f is not None]
    return dict(n=len(flags), rate=sum(flags) / len(flags) if flags else None)


def histogram(values, edges):
    counts = (
        np.histogram(np.clip(values, edges[0], edges[-1]), bins=edges)[0]
        if values
        else np.zeros(len(edges) - 1)
    )
    total = max(1, len(values))
    return [float(c) / total for c in counts]


RETURN_EDGES = [-30 + 2.5 * k for k in range(25)]
RV_EDGES = [0, 10, 15, 20, 25, 30, 35, 40, 50, 60, 80, 120]


def sample_warning(n):
    if n == 0:
        return "none"
    if n < MIN_DESCRIBE:
        return "too_few"
    return "small" if n < MIN_ADEQUATE else "adequate"


def horizon_stats(oc, sid, kind, h, event_idx, base_idx, direction):
    rows = oc.by_h[h]
    ev_all = [i for i in event_idx if rows[i] is not None]
    ev = independent(ev_all, h)
    base = [i for i in base_idx if rows[i] is not None]
    get = lambda idx, k: [rows[i][k] for i in idx if rows[i].get(k) is not None]
    sign = 1 if direction == "bullish" else -1 if direction == "bearish" else None
    out = dict(
        h=h,
        n_events=len(ev_all),
        n_independent=len(ev),
        n_baseline=len(base),
        warning=sample_warning(len(ev)),
    )
    r_ev, r_base = get(ev, "ret"), get(base, "ret")
    seed = stable_seed(sid, kind, h)
    mean_ci = bootstrap(r_ev, seed)
    base_mean = float(np.mean(r_base)) if r_base else None
    out["return"] = dict(
        event=describe(r_ev),
        baseline=describe(r_base),
        all_events_mean=float(np.mean(get(ev_all, "ret"))) if ev_all else None,
        mean_ci=mean_ci,
        median_ci=bootstrap(r_ev, seed + 1, np.median),
        excess=float(np.mean(r_ev)) - base_mean
        if r_ev and base_mean is not None
        else None,
        excess_ci=[mean_ci[0] - base_mean, mean_ci[1] - base_mean]
        if mean_ci and base_mean is not None
        else None,
        p_random=random_p(r_ev, r_base, seed + 2),
    )
    up_ev = [x > 0 for x in r_ev]
    out["up_share"] = dict(
        event=rate(up_ev),
        baseline=rate([x > 0 for x in r_base]),
        ci=wilson(sum(up_ev), len(up_ev)),
    )
    if sign:
        hits = [x * sign > 0 for x in r_ev]
        out["hit_rate"] = dict(
            event=rate(hits),
            ci=wilson(sum(hits), len(hits)),
            baseline=rate([x * sign > 0 for x in r_base]),
        )
        fav, adv = ("up", "down") if sign > 0 else ("down", "up")
        flip = lambda vals: [abs(v) for v in vals]
        out["excursion"] = dict(
            basis="direction of the rule",
            favorable=dict(
                event=describe(flip(get(ev, fav))),
                baseline=describe(flip(get(base, fav))),
            ),
            adverse=dict(
                event=describe(flip(get(ev, adv))),
                baseline=describe(flip(get(base, adv))),
            ),
        )
    else:
        out["excursion"] = dict(
            basis="no direction: largest rise and largest fall",
            up=dict(event=describe(get(ev, "up")), baseline=describe(get(base, "up"))),
            down=dict(
                event=describe([abs(v) for v in get(ev, "down")]),
                baseline=describe([abs(v) for v in get(base, "down")]),
            ),
        )
    out["usd"] = dict(
        basis="USD/bbl, one barrel of the held contract through the rolls",
        change=dict(
            event=describe(get(ev, "usd")), baseline=describe(get(base, "usd"))
        ),
        max_rise=dict(
            event=describe(get(ev, "usd_up")), baseline=describe(get(base, "usd_up"))
        ),
        max_fall=dict(
            event=describe([abs(v) for v in get(ev, "usd_down")]),
            baseline=describe([abs(v) for v in get(base, "usd_down")]),
        ),
        entry_price=dict(
            event=describe(get(ev, "price")), baseline=describe(get(base, "price"))
        ),
    )
    if h >= 5:
        rv_ev, rv_base = get(ev, "rv"), get(base, "rv")
        rv_ci = bootstrap(rv_ev, seed + 3)
        rv_base_mean = float(np.mean(rv_base)) if rv_base else None
        ratio_ev, ratio_base = get(ev, "vol_ratio"), get(base, "vol_ratio")
        out["volatility"] = dict(
            rv=dict(
                event=describe(rv_ev),
                baseline=describe(rv_base),
                mean_ci=rv_ci,
                excess=float(np.mean(rv_ev)) - rv_base_mean
                if rv_ev and rv_base_mean is not None
                else None,
                excess_ci=[rv_ci[0] - rv_base_mean, rv_ci[1] - rv_base_mean]
                if rv_ci and rv_base_mean is not None
                else None,
                p_random=random_p(rv_ev, rv_base, seed + 4),
            ),
            vol_ratio=dict(
                event=describe(ratio_ev),
                baseline=describe(ratio_base),
                expansion=dict(
                    event=rate([x > EXPANSION for x in ratio_ev]),
                    baseline=rate([x > EXPANSION for x in ratio_base]),
                ),
                compression=dict(
                    event=rate([x < COMPRESSION for x in ratio_ev]),
                    baseline=rate([x < COMPRESSION for x in ratio_base]),
                ),
            ),
            rv_minus_ovx=dict(
                event=describe(get(ev, "rv_minus_ovx")),
                baseline=describe(get(base, "rv_minus_ovx")),
            ),
        )
    out["tails"] = {
        k: dict(
            event=rate(get(ev, k)),
            baseline=rate(get(base, k)),
            ci=wilson(sum(get(ev, k)), len(get(ev, k))) if get(ev, k) else None,
        )
        for k in ("tail_up", "tail_down", "jump")
    }
    large_ev = [a or b for a, b in zip(get(ev, "tail_up"), get(ev, "tail_down"))]
    large_base = [a or b for a, b in zip(get(base, "tail_up"), get(base, "tail_down"))]
    out["tails"]["large"] = dict(
        event=rate(large_ev),
        baseline=rate(large_base),
        ci=wilson(sum(large_ev), len(large_ev)) if large_ev else None,
    )
    if h in (5, PRIMARY_HORIZON):
        out["distribution"] = dict(
            return_edges=RETURN_EDGES,
            event=histogram(r_ev, RETURN_EDGES),
            baseline=histogram(r_base, RETURN_EDGES),
        )
        if h == PRIMARY_HORIZON:
            out["rv_distribution"] = dict(
                edges=RV_EDGES,
                event=histogram(get(ev, "rv"), RV_EDGES),
                baseline=histogram(get(base, "rv"), RV_EDGES),
            )
    return out


def primary_effect(stats, direction):
    """(measure, value, ci, p) used for stability and ranking: directional return for bullish/bearish rules, realized
    volatility for risk rules."""
    if direction in ("bullish", "bearish"):
        r = stats["return"]
        sign = 1 if direction == "bullish" else -1
        ci = [sign * x for x in r["excess_ci"]] if r["excess_ci"] else None
        return dict(
            measure="excess return in the rule direction (%)",
            value=sign * r["excess"] if r["excess"] is not None else None,
            ci=sorted(ci) if ci else None,
            p=r["p_random"],
        )
    v = (stats.get("volatility") or {}).get("rv") or {}
    return dict(
        measure="excess forward realized volatility (vol points)",
        value=v.get("excess"),
        ci=v.get("excess_ci"),
        p=v.get("p_random"),
    )


def era_stats(oc, event_idx, base_idx, direction, h=PRIMARY_HORIZON):
    rows, days = oc.by_h[h], oc.cl.days
    out = []
    for start, end in ERAS:
        within = lambda idx: [
            i
            for i in idx
            if start <= days[i] and rows[i] is not None and days[i + h] <= end
        ]
        ev, base = independent(within(event_idx), h), within(base_idx)
        if direction in ("bullish", "bearish"):
            sign = 1 if direction == "bullish" else -1
            val = lambda idx: [sign * rows[i]["ret"] for i in idx]
        else:
            val = lambda idx: [rows[i]["rv"] for i in idx if rows[i]["rv"] is not None]
        e, b = val(ev), val(base)
        out.append(
            dict(
                start=start,
                end=min(end, days[-1]),
                n=len(e),
                n_baseline=len(b),
                event_mean=float(np.mean(e)) if e else None,
                baseline_mean=float(np.mean(b)) if b else None,
                excess=float(np.mean(e) - np.mean(b)) if e and b else None,
            )
        )
    return out


def stability(eras, overall):
    usable = [e for e in eras if e["n"] >= 3 and e["excess"] is not None]
    if overall is None or len(usable) < 2:
        return dict(
            score=None,
            eras_used=len(usable),
            agreeing=None,
            note="Fewer than two eras with three or more independent events.",
        )
    agree = sum(1 for e in usable if (e["excess"] > 0) == (overall > 0))
    return dict(
        score=agree / len(usable),
        eras_used=len(usable),
        agreeing=agree,
        note=f"{agree} of {len(usable)} eras show the same sign as the full sample.",
    )


def regime_stats(oc, event_idx, base_idx, h=PRIMARY_HORIZON):
    rows = oc.by_h[h]
    out = {}
    for key in ("trend", "vol", "curve"):
        groups = {}
        for i in independent([i for i in event_idx if rows[i] is not None], h):
            label = oc.regimes[i][key]
            if label:
                groups.setdefault(label, dict(ev=[], base=[]))["ev"].append(i)
        for i in base_idx:
            label = oc.regimes[i][key]
            if label and rows[i] is not None:
                groups.setdefault(label, dict(ev=[], base=[]))["base"].append(i)
        out[key] = {
            label: dict(
                n=len(g["ev"]),
                n_baseline=len(g["base"]),
                ret=float(np.mean([rows[i]["ret"] for i in g["ev"]]))
                if g["ev"]
                else None,
                ret_baseline=float(np.mean([rows[i]["ret"] for i in g["base"]]))
                if g["base"]
                else None,
                rv=float(np.mean([rows[i]["rv"] for i in g["ev"]]))
                if g["ev"]
                else None,
                rv_baseline=float(np.mean([rows[i]["rv"] for i in g["base"]]))
                if g["base"]
                else None,
            )
            for label, g in sorted(groups.items())
        }
    return out


def event_rows(oc, events, h_independent=PRIMARY_HORIZON):
    """Drill-down rows: [(day, state, entry index)] -> per-event outcomes."""
    kept = set(
        independent(
            [
                i
                for _, _, i in events
                if i is not None and oc.by_h[h_independent][i] is not None
            ],
            h_independent,
        )
    )
    out = []
    for day, state, i in events:
        row = dict(day=day, state=state, entry=None)
        if i is not None:
            cl = oc.cl
            row.update(
                entry=cl.days[i],
                contract=cl.contract[i],
                price=cl.prices[i],
                independent=i in kept,
                regime=oc.regimes[i],
                rv20_trailing=oc.rv20[i],
                ovx=oc.ovx_at(cl.days[i]),
                outcomes={
                    h: (
                        {k: v for k, v in oc.by_h[h][i].items()}
                        if oc.by_h[h][i]
                        else None
                    )
                    for h in HORIZONS
                },
            )
        out.append(row)
    return out
