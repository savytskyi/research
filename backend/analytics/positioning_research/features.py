"""Point-in-time positioning features, controls and forward outcomes, one row per COT decision.

For report i of a market, every statistic uses only reports 0..i (all published by report i's availability day):
  net_oi    (long - short) / open interest
  z         z-score of net_oi over the trailing WINDOW reports (min MIN_HISTORY)
  pct       percentile of net_oi in the same window (share strictly below + half the ties, current included)
  d1z       1-week change of net_oi / trailing sd of 1-week changes (only when the reports are 6-8 days apart)
  d4z       4-week change of net_oi / trailing sd of 4-week changes (only when 26-30 days apart)
  long_z    z-score of gross long / OI;   short_z  z-score of gross short / OI
Divergences (z-scores of the same report date):
  mm_pmpu   z_mm + z_pmpu: ~0 when producers mirror managed money; > 0 when funds are longer than producers are short
  mm_sd     z_mm + z_sd: same with swap dealers as the counterparty
  mm_oth    z_mm - z_oth: the two speculative groups disagree
  wti_brent z_mm(WTI) - z_mm(Brent): managed money relatively longer in WTI than in Brent
Divergence percentiles are taken over the divergence's own trailing window, so they are point in time too.

Timing: decision day D = the report's availability day (data.availability). Entry = the CL settlement of the first
session strictly after D (CFTC publishes at 15:30 New York, after the 14:30 settlement). Forward return over h sessions
= sum of tradable log returns of sessions entry+1 .. entry+h. Controls are read at the last session on or before D.
"""

from datetime import date
from backend.common.cot import week, START

import numpy as np

from .data import CATEGORIES

WINDOW = 156  # 3 years of weekly reports
MIN_HISTORY = 104  # 2 years before any statistic is defined
HORIZONS = (5, 10, 20, 40)  # CL sessions: 1, 2, 4 and 8 weeks
HORIZON_LABELS = {5: "1w", 10: "2w", 20: "4w", 40: "8w"}
CONTINUOUS = ("z", "d1z", "d4z", "long_z", "short_z")
DIVERGENCES = ("mm_pmpu", "mm_sd", "mm_oth")


def _days(a, b):
    if date.fromisoformat(b) >= START:
        return (week(b) - week(a)).days
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def window_starts(dates):
    weeks = list(map(week, dates))
    start = 0
    for d in weeks:
        while (d - weeks[start]).days >= WINDOW * 7:
            start += 1
        yield start


def _trail(values, i, start=0):
    lo = max(start, i - WINDOW + 1)
    w = np.asarray(
        [v for v in values[lo : i + 1] if v is not None and np.isfinite(v)], float
    )
    return w


def _z(values, i, start=0):
    v = values[i]
    if v is None:
        return None
    w = _trail(values, i, start)
    if len(w) < MIN_HISTORY:
        return None
    sd = w.std(ddof=1)
    return float((v - w.mean()) / sd) if sd > 0 else None


def _pct(values, i, start=0):
    v = values[i]
    if v is None:
        return None
    w = _trail(values, i, start)
    if len(w) < MIN_HISTORY:
        return None
    return float(((w < v).sum() + 0.5 * (w == v).sum()) / len(w) * 100.0)


def _scaled_change(values, i, lag, dates, lo, hi, start=0):
    """Change over ``lag`` reports scaled by the trailing sd of such changes, if the reports are lo..hi days apart."""

    def change(k):
        if k - lag < 0 or values[k] is None or values[k - lag] is None:
            return None
        return (
            values[k] - values[k - lag]
            if lo <= _days(dates[k - lag], dates[k]) <= hi
            else None
        )

    c = change(i)
    if c is None:
        return None
    hist = [change(k) for k in range(max(lag, start, i - WINDOW + 1), i + 1)]
    w = np.asarray([x for x in hist if x is not None], float)
    if len(w) < MIN_HISTORY:
        return None
    sd = w.std(ddof=1)
    return float(c / sd) if sd > 0 else None


def market_features(rows):
    """{position date: {feature key: value}} for one market's reports; keys like 'mm.z', 'sd.pct', 'div.mm_pmpu'."""
    dates = [r["date"] for r in rows]
    starts = list(window_starts(dates))
    out = {d: {} for d in dates}
    zs = {}
    for c in CATEGORIES:
        net = [(r[c][0] - r[c][1]) / r["oi"] for r in rows]
        lo = [r[c][0] / r["oi"] for r in rows]
        sh = [r[c][1] / r["oi"] for r in rows]
        zs[c] = []
        for i, d in enumerate(dates):
            f = out[d]
            f[f"{c}.net_oi"] = net[i]
            f[f"{c}.z"] = _z(net, i, starts[i])
            f[f"{c}.pct"] = _pct(net, i, starts[i])
            f[f"{c}.d1z"] = _scaled_change(net, i, 1, dates, 6, 8, starts[i])
            f[f"{c}.d4z"] = _scaled_change(net, i, 4, dates, 26, 30, starts[i])
            f[f"{c}.long_z"] = _z(lo, i, starts[i])
            f[f"{c}.short_z"] = _z(sh, i, starts[i])
            f[f"{c}.d1_raw"] = (
                net[i] - net[i - 1] if i and 6 <= _days(dates[i - 1], d) <= 8 else None
            )
            zs[c].append(f[f"{c}.z"])
    combos = dict(
        mm_pmpu=lambda i: _sum(zs["mm"][i], zs["pmpu"][i]),
        mm_sd=lambda i: _sum(zs["mm"][i], zs["sd"][i]),
        mm_oth=lambda i: _sum(
            zs["mm"][i], None if zs["oth"][i] is None else -zs["oth"][i]
        ),
    )
    for name, fn in combos.items():
        series = [fn(i) for i in range(len(dates))]
        for i, d in enumerate(dates):
            out[d][f"div.{name}"] = series[i]
            out[d][f"div.{name}.pct"] = _pct(series, i, starts[i])
    return out


def _sum(a, b):
    return None if a is None or b is None else a + b


def cross_market(wti, brent, wti_rows, brent_rows):
    """WTI-minus-Brent managed-money z divergence on shared reporting weeks, with its own trailing percentile."""
    by_week = {week(d): v for d, v in brent.items()}
    brent = {d: by_week[week(d)] for d in wti if week(d) in by_week}
    shared = [r["date"] for r in wti_rows if r["date"] in brent]
    starts = list(window_starts(shared))
    series = [
        _sum(wti[d]["mm.z"], None if brent[d]["mm.z"] is None else -brent[d]["mm.z"])
        for d in shared
    ]
    return {d: (series[i], _pct(series, i, starts[i])) for i, d in enumerate(shared)}


def controls(prices, day):
    """Momentum, term structure and volatility known at the close of the last session on or before ``day``."""
    i = prices.last_on_or_before(day)
    if i is None:
        return None
    w60 = prices.info_window(i, 60)
    w20 = prices.info_window(i, 20)
    w5 = prices.info_window(i, 5)
    w252 = prices.info_window(i, 252)
    if w60 is None or w20 is None or w5 is None:
        return None
    sd60 = w60.std(ddof=1)
    if sd60 <= 0:
        return None
    vol20 = float(w20.std(ddof=1) * np.sqrt(252))
    vol_hist = None
    if (
        w252 is not None
    ):  # 20-session vol relative to its trailing year (regime split), from info returns only
        roll = np.array(
            [w252[k - 20 : k].std(ddof=1) for k in range(20, 253, 5)]
        ) * np.sqrt(252)
        vol_hist = float(np.median(roll))
    term = prices.term[i]
    if np.isnan(
        term
    ):  # the latest session with ranks within 5 sessions (holiday rows); else unknown
        back = [
            prices.term[k]
            for k in range(max(0, i - 5), i)
            if not np.isnan(prices.term[k])
        ]
        term = back[-1] if back else np.nan
    return dict(
        mom1=float(w5.sum() / (sd60 * np.sqrt(5))),
        mom4=float(w20.sum() / (sd60 * np.sqrt(20))),
        mom12=float(w60.sum() / (sd60 * np.sqrt(60))),
        term=None if np.isnan(term) else float(term),
        vol=vol20,
        vol_high=None if vol_hist is None else vol20 > vol_hist,
        session=prices.sessions[i],
    )


def week_return(prices, a, b):
    """Tradable log return between the last sessions on or before position dates a and b (the report week)."""
    i, j = prices.last_on_or_before(a), prices.last_on_or_before(b)
    if i is None or j is None or j <= i or not prices.window_ok(i, j - i):
        return None
    return float(prices.cum_trade[j] - prices.cum_trade[i])


def build_panel(cot, prices):
    """Decision rows per market: date, available, entry index/date, features, controls, outcomes, week returns."""
    feats = {m: market_features(rows) for m, rows in cot.items()}
    cross = (
        cross_market(feats["wti"], feats["brent"], cot["wti"], cot["brent"])
        if "brent" in cot
        else {}
    )
    brent_avail = {week(r["date"]): r["available"] for r in cot.get("brent", [])}
    panel = {}
    for m, rows in cot.items():
        out = []
        for i, r in enumerate(rows):
            if not r["decision"]:
                continue
            f = dict(feats[m][r["date"]])
            if m == "wti" and r["date"] in cross:
                f["div.wti_brent"], f["div.wti_brent.pct"] = cross[r["date"]]
            elif m == "wti":
                f["div.wti_brent"] = f["div.wti_brent.pct"] = None
            available = r["available"]
            # The cross-market divergence needs both reports: decide when the later one is out.
            avail_x = (
                max(available, brent_avail.get(week(r["date"]), available))
                if m == "wti"
                else available
            )
            row = dict(
                date=r["date"],
                available=available,
                note=r["note"],
                features=f,
                controls=controls(prices, available),
                controls_x=controls(prices, avail_x),
                entry=prices.first_after(available),
                entry_x=prices.first_after(avail_x),
                out={},
                out_x={},
            )
            for h in HORIZONS:
                row["out"][h] = prices.forward(row["entry"], h)
                row["out_x"][h] = prices.forward(row["entry_x"], h)
            prev = rows[i - 1]["date"] if i else None
            row["week_ret"] = (
                week_return(prices, prev, r["date"])
                if prev and 6 <= _days(prev, r["date"]) <= 8
                else None
            )
            out.append(row)
        # Return over the week after the position date up to the next weekly final (for the naive lead-lag check only).
        for k, row in enumerate(out):
            nxt = out[k + 1]["date"] if k + 1 < len(out) else None
            row["next_week_ret"] = (
                week_return(prices, row["date"], nxt)
                if nxt and 6 <= _days(row["date"], nxt) <= 8
                else None
            )
        panel[m] = out
    return panel
