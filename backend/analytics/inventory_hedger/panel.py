"""Weekly point-in-time panels.

Decision panel (prediction tests). One decision day D per week: every Friday. At D the study may use
  * the newest WPSR week whose release instant is no later than 14:30 New York on D (the CL settlement time);
  * the newest NYMEX WTI COT report whose (conservative) availability day is on or before D;
  * CL settlements of the last session on or before D;
  * Brent - WTI spot on the last day on or before D - 10 calendar days.
Entry is the settlement of the first CL session strictly after D. Outcome over h sessions = sum of the daily returns of
sessions entry+1 .. entry+h (outright: tradable log returns of the held contract; spreads: same-contract spread changes
per barrel of front notional). A window touching a missing return (the 2024 gap) is dropped.

Measurement panel (lead-lag). One row per WPSR week ending Friday F: the inventory surprise of that week, and CL / spread
changes over windows defined relative to F and to that week's release session R (the first session whose settlement is
after the release instant).

Features (all point in time):
  crude_sa, cush_sa   stocks vs the prior-5-year same-week mean, % (seasonally adjusted level)
  crude_d4, cush_d4   4-week change of that deviation, percentage points (speed of normalization)
  s12, s13            held CL1-CL2 / CL1-CL3 spread, % of front price (positive = backwardation)
  s13_d4              20-session change of s13, percentage points
  brent_wti           Brent - WTI spot, USD/bbl (lagged 10 days)
  pmpu, sd, mm        NYMEX WTI net position % OI, 3-year z-score (positioning_research method)
  hedge               producers/merchants + swap dealers combined net % OI, 3-year z (observable commercial footprint)
  scarcity            mean(-z crude_sa, -z cush_sa, z s13), each an expanding-window z (>= 156 weeks; 2012 onward)
  scarcity_long       mean(-z crude_sa, z s13) (no Cushing; 1990s onward)
  curve_resid         s13 minus its expanding-window fit on crude_sa and cush_sa (curve tighter than stocks imply > 0)
"""

from bisect import bisect_right
from itertools import accumulate
from datetime import date, datetime, time, timedelta

import numpy as np

from . import data as D

Z_WINDOW = 156
Z_MIN = 104
RESID_MIN = 156
COT_CATS = ("pmpu", "sd", "mm")
HORIZONS = (5, 10, 20, 40)
HORIZON_LABELS = {5: "1w", 10: "2w", 20: "4w", 40: "8w"}
OUTCOMES = ("cl", "sp12", "sp13")
OUTCOME_LABELS = dict(
    cl="CL outright (roll-adjusted)",
    sp12="CL1-CL2 spread (long front)",
    sp13="CL1-CL3 spread (long front)",
)
FEATURES = (
    "crude_sa",
    "cush_sa",
    "crude_d4",
    "cush_d4",
    "s12",
    "s13",
    "s13_d4",
    "brent_wti",
    "pmpu",
    "sd",
    "mm",
    "hedge",
    "scarcity",
    "scarcity_long",
    "curve_resid",
)


def _expanding_z(values, i, min_n=Z_WINDOW):
    """z-score of values[i] against every earlier-or-current value (point in time), once ``min_n`` exist."""
    return _trail_z(values, i, window=i + 1, min_n=min_n)


def _trail_z(values, i, window=Z_WINDOW, min_n=Z_MIN):
    v = values[i]
    if v is None or not np.isfinite(v):
        return None
    w = np.asarray(
        [
            x
            for x in values[max(0, i - window + 1) : i + 1]
            if x is not None and np.isfinite(x)
        ],
        float,
    )
    if len(w) < min_n:
        return None
    sd = w.std(ddof=1)
    return float((v - w.mean()) / sd) if sd > 0 else None


def _mean_or_none(parts):
    return None if any(p is None for p in parts) else float(np.mean(parts))


def cot_series(rows):
    """[(available, position date, {cat: net % OI, 'hedge': ...}, {cat: z})] in report order."""
    nets = {
        c: [(r[c][0] - r[c][1]) / r["oi"] if r.get("oi") else None for r in rows]
        for c in COT_CATS
    }
    nets["hedge"] = [
        nets["pmpu"][i] + nets["sd"][i]
        if nets["pmpu"][i] is not None and nets["sd"][i] is not None
        else None
        for i in range(len(rows))
    ]
    out = []
    for i, r in enumerate(rows):
        from backend.common.cot import week

        start = max(0, i - Z_WINDOW + 1)
        while (week(r["date"]) - week(rows[start]["date"])).days >= Z_WINDOW * 7:
            start += 1
        z = {c: _trail_z(nets[c], i, i - start + 1) for c in nets}
        out.append((r["available"], r["date"], {c: nets[c][i] for c in nets}, z))
    return out


def _fridays(first, last):
    """Every Friday from ``first`` to ``last``, then ``last`` itself when it is not a Friday (the current state; its
    outcomes are not yet known, so it never enters a test)."""
    d = date.fromisoformat(first)
    d += timedelta(days=(4 - d.weekday()) % 7)
    end = date.fromisoformat(last)
    while d <= end:
        yield d
        d += timedelta(days=7)
    if end.weekday() != 4:
        yield end


def build(prices, curve, inventories, release, cot_rows, brent_wti, first="1986-01-03"):
    """(decision panel dict of arrays, measurement panel dict of arrays, weekly series for charts)."""
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    seas = {k: D.seasonal(v) for k, v in inventories.items()}
    releases = {p: release(p) for source in seas.values() for p in source}
    timelines = {
        k: sorted((releases[p], p) for p in source) for k, source in seas.items()
    }
    rel = {k: [at for at, _ in items] for k, items in timelines.items()}
    inv_periods = {
        k: list(accumulate((p for _, p in items), max))
        for k, items in timelines.items()
    }
    cot = sorted(cot_series(cot_rows), key=lambda row: (row[0], row[1]))
    cot_avail = [c[0] for c in cot]
    bw_days = [d for d, _ in brent_wti]
    sess = prices.sessions
    n_s = len(sess)
    s12, s13 = curve[2]["level"], curve[3]["level"]
    s16 = curve[6]["level"]
    cum = {
        o: np.concatenate([[0.0], np.nancumsum(r[1:])])
        for o, r in (
            ("cl", prices.trade_ret),
            ("sp12", curve[2]["ret"]),
            ("sp13", curve[3]["ret"]),
        )
    }
    bad = {
        o: np.cumsum(np.concatenate([[0], np.isnan(r[1:]).astype(int)]))
        for o, r in (
            ("cl", prices.trade_ret),
            ("sp12", curve[2]["ret"]),
            ("sp13", curve[3]["ret"]),
        )
    }

    def fwd(o, e, h):
        if e is None or e + h >= n_s or bad[o][e + h] - bad[o][e] != 0:
            return np.nan
        return float(cum[o][e + h] - cum[o][e])

    def info_sum(i, n):
        if i is None or i - n + 1 < 1:
            return None
        w = prices.info_ret[i - n + 1 : i + 1]
        return None if np.isnan(w).any() else float(w.sum())

    def info_sd(i, n):
        if i is None or i - n + 1 < 1:
            return None
        w = prices.info_ret[i - n + 1 : i + 1]
        return None if np.isnan(w).any() else float(w.std(ddof=1) * np.sqrt(252))

    rows = []
    last_day = sess[-1]
    for fri in _fridays(first, last_day):
        dstr = fri.isoformat()
        cutoff = datetime.combine(fri, time(14, 30), ny)  # the CL settlement time on D
        i0 = prices.last_on_or_before(dstr)
        e = prices.first_after(dstr)
        if i0 is None:
            continue
        r = dict(date=dstr, i0=i0, entry=e, cutoff=cutoff)
        for k in seas:
            j = bisect_right(rel[k], cutoff) - 1
            if j < 0:
                r[f"{k}_week"] = None
                continue
            p = inv_periods[k][j]
            r[f"{k}_week"] = p
            r[f"{k}_row"] = seas[k][p]
        j = bisect_right(cot_avail, dstr) - 1
        r["cot"] = cot[j] if j >= 0 else None
        cut = (fri - timedelta(days=D.SPOT_LAG_DAYS)).isoformat()
        j = bisect_right(bw_days, cut) - 1
        r["brent_wti"] = (
            brent_wti[j][1]
            if j >= 0
            and (date.fromisoformat(cut) - date.fromisoformat(bw_days[j])).days <= 7
            else None
        )
        r["s12"] = None if np.isnan(s12[i0]) else float(s12[i0])
        r["s13"] = None if np.isnan(s13[i0]) else float(s13[i0])
        r["s16"] = None if np.isnan(s16[i0]) else float(s16[i0])
        r["s13_d4"] = (
            (r["s13"] - float(s13[i0 - 20]))
            if r["s13"] is not None and i0 >= 20 and not np.isnan(s13[i0 - 20])
            else None
        )
        r["mom12"], r["vol20"] = info_sum(i0, 60), info_sd(i0, 20)
        r["y"] = {o: {h: fwd(o, e, h) for h in HORIZONS} for o in OUTCOMES}
        rows.append(r)

    n = len(rows)
    F = {f: [None] * n for f in FEATURES}
    for t, r in enumerate(rows):
        for k in ("crude", "cush"):
            row = r.get(f"{k}_row")
            F[f"{k}_sa"][t] = row.get("dev_pct") if row else None
        F["s12"][t], F["s13"][t], F["s13_d4"][t], F["brent_wti"][t] = (
            r["s12"],
            r["s13"],
            r["s13_d4"],
            r["brent_wti"],
        )
        c = r["cot"]
        for cat in COT_CATS + ("hedge",):
            F[cat][t] = c[3][cat] if c else None
    # 4-week change of the seasonal deviation: the WPSR week four weeks before the current one
    for k in ("crude", "cush"):
        dev = {p: row.get("dev_pct") for p, row in seas[k].items()}
        for t, r in enumerate(rows):
            p = r.get(f"{k}_week")
            if p and dev.get(p) is not None:
                q = (date.fromisoformat(p) - timedelta(days=28)).isoformat()
                if dev.get(q) is not None and releases[q] <= r["cutoff"]:
                    F[f"{k}_d4"][t] = dev[p] - dev[q]
    # Scarcity components: expanding-window z (all history to date, at least 3 years), so the index reads against the
    # whole record rather than the last three years (the components are already seasonal deviations).
    zc = [_expanding_z(F["crude_sa"], t) for t in range(n)]
    zk = [_expanding_z(F["cush_sa"], t) for t in range(n)]
    zs = [_expanding_z(F["s13"], t) for t in range(n)]
    for t in range(n):
        F["scarcity"][t] = _mean_or_none(
            [
                None if zc[t] is None else -zc[t],
                None if zk[t] is None else -zk[t],
                zs[t],
            ]
        )
        F["scarcity_long"][t] = _mean_or_none(
            [None if zc[t] is None else -zc[t], zs[t]]
        )
    # Curve residual: expanding OLS of s13 on (crude_sa, cush_sa) over weeks up to and including t (no outcomes used).
    X, Y = [], []
    for t in range(n):
        a, b, s = F["crude_sa"][t], F["cush_sa"][t], F["s13"][t]
        if None in (a, b, s):
            continue
        X.append((1.0, a, b))
        Y.append(s)
        if len(Y) >= RESID_MIN:
            beta = np.linalg.lstsq(np.asarray(X), np.asarray(Y), rcond=None)[0]
            F["curve_resid"][t] = float(s - np.dot(beta, (1.0, a, b)))

    panel = dict(
        date=[r["date"] for r in rows],
        i0=np.array([r["i0"] for r in rows]),
        entry=np.array([-1 if r["entry"] is None else r["entry"] for r in rows]),
        X={
            f: np.array([np.nan if v is None else v for v in F[f]], float)
            for f in FEATURES
        },
        Y={
            o: {h: np.array([r["y"][o][h] for r in rows], float) for h in HORIZONS}
            for o in OUTCOMES
        },
        mom12=np.array(
            [np.nan if r["mom12"] is None else r["mom12"] for r in rows], float
        ),
        vol20=np.array(
            [np.nan if r["vol20"] is None else r["vol20"] for r in rows], float
        ),
        s16=np.array([np.nan if r["s16"] is None else r["s16"] for r in rows], float),
        crude_week=[r.get("crude_week") for r in rows],
        cush_week=[r.get("cush_week") for r in rows],
        cot_date=[r["cot"][1] if r["cot"] else None for r in rows],
        cot_net={
            c: np.array([r["cot"][2][c] if r["cot"] else np.nan for r in rows], float)
            for c in COT_CATS + ("hedge",)
        },
        crude_dev_mb=np.array(
            [(r.get("crude_row") or {}).get("dev", np.nan) / 1000.0 for r in rows],
            float,
        ),
        cush_dev_mb=np.array(
            [(r.get("cush_row") or {}).get("dev", np.nan) / 1000.0 for r in rows], float
        ),
        cush_level_mb=np.array(
            [(r.get("cush_row") or {}).get("value", np.nan) / 1000.0 for r in rows],
            float,
        ),
        crude_level_mb=np.array(
            [(r.get("crude_row") or {}).get("value", np.nan) / 1000.0 for r in rows],
            float,
        ),
        price=np.array([prices.price[r["i0"]] for r in rows], float),
        cot_ret=_cot_returns(prices, [r["cot"][1] if r["cot"] else None for r in rows]),
    )
    return panel, measurement(prices, curve, seas, release)


def _cot_returns(prices, cot_dates):
    """CL log return (information series) from the previous row's report date to this row's, NaN when unknown."""
    from backend.common.cot import adjacent

    out = np.full(len(cot_dates), np.nan)
    for t in range(1, len(cot_dates)):
        a, b = cot_dates[t - 1], cot_dates[t]
        if not a or not b or not adjacent(a, b):
            continue
        i, j = prices.last_on_or_before(a), prices.last_on_or_before(b)
        if i is not None and j is not None and j > i:
            w = prices.info_ret[i + 1 : j + 1]
            if not np.isnan(w).any():
                out[t] = float(w.sum())
    return out


def measurement(prices, curve, seas, release):
    """Per WPSR week: surprise (seasonal change, mb) and CL / spread changes in windows around F and the release."""
    sess = prices.sessions
    from zoneinfo import ZoneInfo

    ny = ZoneInfo("America/New_York")
    series = dict(cl=prices.trade_ret, sp12=curve[2]["ret"], sp13=curve[3]["ret"])
    lv = dict(s12=curve[2]["level"], s13=curve[3]["level"])

    def window(o, a, b):
        """Sum of returns of sessions a+1 .. b (indices), NaN if any missing."""
        if a is None or b is None or not 0 <= a < b < len(sess):
            return np.nan
        w = series[o][a + 1 : b + 1]
        return float(w.sum()) if not np.isnan(w).any() else np.nan

    weeks = sorted(set(seas["crude"]) | set(seas["cush"]))
    out = dict(
        week=[],
        release_day=[],
        surprise={k: [] for k in seas},
        dev={k: [] for k in seas},
        win={},
        level={k: [] for k in lv},
    )
    keys = ("week", "pre", "rel", "post")
    for o in series:
        for kk in keys:
            out["win"][f"{o}.{kk}"] = []
    for p in weeks:
        f = p
        i_f = prices.last_on_or_before(f)
        i_prev = prices.last_on_or_before(
            (date.fromisoformat(f) - timedelta(days=7)).isoformat()
        )
        r_inst = release(p)
        # release session: first session whose 14:30 NY settlement is after the release instant
        r_local = r_inst.astimezone(ny)
        r_day = r_local.date().isoformat()
        i_r = prices.index.get(r_day) if r_local.time() < time(14, 30) else None
        if i_r is None:
            i_r = prices.first_after(r_day)
        i_next = prices.last_on_or_before(
            (date.fromisoformat(f) + timedelta(days=7)).isoformat()
        )
        out["week"].append(p)
        out["release_day"].append(sess[i_r] if i_r is not None else None)
        for k in seas:
            row = seas[k].get(p, {})
            out["surprise"][k].append(
                row.get("surprise", np.nan) / 1000.0
                if row.get("surprise") is not None
                else np.nan
            )
            out["dev"][k].append(
                row.get("dev_pct") if row.get("dev_pct") is not None else np.nan
            )
        for o in series:
            out["win"][f"{o}.week"].append(window(o, i_prev, i_f))
            out["win"][f"{o}.pre"].append(window(o, i_f, None if not i_r else i_r - 1))
            out["win"][f"{o}.rel"].append(window(o, None if not i_r else i_r - 1, i_r))
            nxt = (
                i_next
                if i_next is not None and i_r is not None and i_next > i_r
                else None
            )
            out["win"][f"{o}.post"].append(window(o, i_r, nxt))
        for k in lv:
            out["level"][k].append(
                float(lv[k][i_f])
                if i_f is not None and not np.isnan(lv[k][i_f])
                else np.nan
            )
    for k in seas:
        out["surprise"][k] = np.array(out["surprise"][k], float)
        out["dev"][k] = np.array(out["dev"][k], float)
    out["win"] = {k: np.array(v, float) for k, v in out["win"].items()}
    out["level"] = {k: np.array(v, float) for k, v in out["level"].items()}
    return out
