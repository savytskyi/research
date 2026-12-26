"""Weekly rows: CFTC managed-money reports (and the projected weekly finals not yet reported) with price-momentum features at
each position date, plus what was published by each prediction instant.

Momentum (horizons in CL sessions, ``cfg['horizons']``, default 5, 10, 20, 60, 120), at the last price session on or
before the position date:

  r_n        cumulative log return over the last n sessions
  z_n        volatility-normalized momentum: r_n / (sigma_vol * sqrt(n)), sigma_vol = sample sd of the last
             ``vol_window`` daily log returns (default 60). Not capped: no trigger level is assumed.
  direction  mean over horizons of sign(r_n), from -1 (every horizon down) to +1 (every horizon up)
  strength   mean over horizons of |z_n|
  vol        sigma over ``vol_window`` sessions, and ``vol_short`` / ``vol_long`` (20 / 252) for the vol shock and regime

Position state uses only reports published by the prediction instant (the end of the position date): normally the
previous week's report, published the Friday before; during the 2013, 2018-19 and 2025 shutdowns the last report
published before the catch-up (common.cot.CFTC_DELAYS).
"""

from datetime import date
from backend.common.cot import (
    next_position,
    weekly_rows,
    week,
    scheduled,
    adjacent,
    START,
)
import math
from pathlib import Path

from backend.storage.path_io import read_data_rows

CONTRACT_BARRELS = 1000


def load_reports(root, dataset):
    """COT rows (risk_intel.positioning.load_reports) with the publication day used here and the parsed contract size.

    A report whose contract unit is not 1,000 barrels is an error: the million-barrel conversion assumes it."""
    from backend.analytics.risk_intel.positioning import load_reports as load
    from backend.analytics.trading_signals.reconstruct import cftc_available

    path = Path(root) / dataset
    rows = weekly_rows(load(path))
    units = {}
    for r in read_data_rows(path):
        units[r["observation_date"]] = r.get("unit") or ""
    for r in rows:
        unit = units.get(r["date"], "")
        if "1,000 BARRELS" not in unit.upper():
            raise ValueError(
                f"{dataset} {r['date']}: contract unit {unit!r} is not 1,000 barrels"
            )
        if not (r["release"] or r["estimated_release_date"]):
            r["estimated_release_date"] = (
                scheduled(date.fromisoformat(r["date"])).date().isoformat()
            )
        r["available"], r["delay_note"] = cftc_available(r)

    return rows


def sign(x):
    return 0 if x is None or x == 0 else (1 if x > 0 else -1)


def price_features(prices, day, cfg):
    """Momentum and volatility at the last session on or before ``day``, or None when the window is incomplete."""
    i = prices.session_on_or_before(day, cfg["price_max_lag_days"])
    if i is None:
        return None
    horizons, vw = cfg["horizons"], cfg["vol_window"]
    vol = prices.sd(i, vw)
    if vol is None or vol <= 0:
        return None
    out = dict(
        session=prices.sessions[i],
        session_index=i,
        vol=vol,
        vol_short=prices.sd(i, cfg["vol_short"]),
        vol_long=prices.sd(i, cfg["vol_long"]),
        spot_sessions=prices.spot_count(i, max(max(horizons), vw)),
    )
    for n in horizons:
        r = prices.cumulative(i, n)
        if r is None:
            return None
        out[f"r{n}"] = r
        out[f"z{n}"] = r / (vol * math.sqrt(n))
    out["direction"] = sum(sign(out[f"r{n}"]) for n in horizons) / len(horizons)
    out["strength"] = sum(abs(out[f"z{n}"]) for n in horizons) / len(horizons)
    return out


def projected_dates(last_report, last_session):
    """Scheduled weekly finals after the last report up to the last price session: weeks whose positions exist but are not published."""
    out, d = [], next_position(date.fromisoformat(last_report), weekly=True)
    while d.isoformat() <= last_session:
        out.append(d.isoformat())
        d = next_position(d, weekly=True)
    return out


def build_rows(reports, prices, cfg):
    """One dict per position date, sorted: reported weeks then projected ones (``reported`` False, no net/change)."""
    rows = []
    for r in reports:
        rows.append(
            dict(
                date=r["date"],
                reported=True,
                available=r["available"],
                delay_note=r["delay_note"],
                net=r["net"],
                long=r["long"],
                short=r["short"],
                open_interest=r["open_interest"],
            )
        )
    if prices.sessions and reports:
        for d in projected_dates(reports[-1]["date"], prices.sessions[-1]):
            rows.append(
                dict(
                    date=d,
                    reported=False,
                    available=None,
                    delay_note=None,
                    net=None,
                    long=None,
                    short=None,
                    open_interest=None,
                )
            )
    max_gap = cfg["max_gap_days"]
    prev = None
    for row in rows:
        row["price"] = price_features(prices, row["date"], cfg)
        weekly = prev is not None and (
            adjacent(prev["date"], row["date"])
            if row["date"] >= START.isoformat()
            else (
                date.fromisoformat(row["date"]) - date.fromisoformat(prev["date"])
            ).days
            <= max_gap
        )
        row["prev_date"] = prev["date"] if weekly else None
        row["change"] = (
            row["net"] - prev["net"]
            if weekly and row["reported"] and prev["net"] is not None
            else None
        )
        p, q = row["price"], prev["price"] if weekly else None
        row["weekly_return"] = None
        if p and q and p["session_index"] > q["session_index"]:
            row["weekly_return"] = prices.cumulative(
                p["session_index"], p["session_index"] - q["session_index"]
            )
        row["prev_price"] = q
        prev = row
    return rows


def known_index(rows, upto, day):
    """Index of the newest reported row before ``upto`` whose report was published on or before ``day``, else None."""
    for j in range(upto - 1, -1, -1):
        r = rows[j]
        if r["reported"] and r["available"] and r["available"] <= day:
            return j
    return None


def change_available(rows, t):
    """A weekly change is known only once both position reports are public."""
    if not t or rows[t]["change"] is None:
        return None
    a, b = rows[t - 1]["available"], rows[t]["available"]
    return max(a, b) if a and b else None


def position_state(rows, k, cfg, day):
    """(net % OI z-score over the trailing ``state_window`` reports up to k, change of report k) — both published."""
    if (
        k is None
        or not rows[k]["open_interest"]
        or rows[k]["open_interest"] <= 0
        or not (at := change_available(rows, k))
        or at > day
    ):
        return None, None
    w = cfg["state_window"]
    hist = [
        r["net"] / r["open_interest"]
        for r in rows[max(0, k - w + 1) : k + 1]
        if r["reported"]
        and (week(rows[k]["date"]) - week(r["date"])).days < 7 * w
        and r["open_interest"]
        and r["open_interest"] > 0
        and r["available"]
        and r["available"] <= day
    ]
    z = None
    if len(hist) >= cfg["state_min"]:
        m = sum(hist) / len(hist)
        sd = math.sqrt(sum((x - m) ** 2 for x in hist) / (len(hist) - 1))
        z = (hist[-1] - m) / sd if sd > 0 else None
    return z, rows[k]["change"]


FEATURE_GROUPS = ("mom", "trend_flip", "vol_shock", "position")


def feature_names(cfg):
    hs = cfg["horizons"]
    return (
        [f"z{n}" for n in hs]
        + [f"z{n}_prev" for n in hs]
        + ["trend_flip", "vol_shock", "position_z", "last_change"]
    )


def feature_group(name):
    if name.startswith("z"):
        return f"mom_{name[1:].split('_')[0]}"
    return {"position_z": "position", "last_change": "position"}.get(name, name)


def features(rows, t, cfg):
    """Feature dict for row ``t`` as known at the end of its position date, or None when an input is missing.

    ``known`` is the newest report published by then; ``anchor_net`` is its net position (the level the estimate adds
    weekly changes to)."""
    row = rows[t]
    p, q = row["price"], row["prev_price"]
    if not p or not q or row["prev_date"] is None:
        return None
    k = known_index(rows, t, row["date"])
    pos_z, last_change = position_state(rows, k, cfg, row["date"])
    if k is None or pos_z is None or last_change is None:
        return None
    out = {}
    for n in cfg["horizons"]:
        out[f"z{n}"] = p[f"z{n}"]
        out[f"z{n}_prev"] = q[f"z{n}"]
    out["trend_flip"] = p["direction"] - q["direction"]
    if not p["vol_short"] or not q["vol_short"]:
        return None
    out["vol_shock"] = (math.log(p["vol_short"]) - math.log(q["vol_short"])) * sign(
        rows[k]["net"]
    )
    out["position_z"] = pos_z
    out["last_change"] = last_change
    return dict(values=out, known=k)
