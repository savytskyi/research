"""Research calculations shared by capture and the API."""

from collections import defaultdict
from math import exp, pi, sqrt
from statistics import median

from backend.markets.options.analytics.black76 import d1, delta, gamma
from backend.markets.options.analytics.formulas import (
    gross_gamma_exposure,
    interpolate_at,
    mean,
    moneyness_pct,
    put_call_ratio,
    smile_point,
)
from backend.markets.options.volatility.metrics import constant_maturity

DAY = 86_400_000


def model_greeks(row, captured):
    """Undiscounted Black-76 forward Greeks per unit of base, with flat carry."""
    forward, strike, iv = row["forward"], row["strike"], row["iv"]
    years = (row["expiry"] - captured) / (365 * DAY)
    x = d1(forward, strike, years, iv)
    if x is None:
        return dict.fromkeys(("delta", "gamma", "vega", "theta"))
    density = exp(-x * x / 2) / sqrt(2 * pi)
    return {
        "delta": delta(forward, strike, years, iv, row["side"]),
        "gamma": gamma(forward, strike, years, iv),
        "vega": forward * density * sqrt(years) / 100,
        "theta": -forward * density * iv / (2 * sqrt(years) * 365),
    }


def curve(rows, captured):
    groups = defaultdict(list)
    for row in rows:
        groups[row["expiry"]].append(row)
    result = []
    for expiry, chain in sorted(groups.items()):
        forwards = [
            row["forward"] for row in chain if row["forward"] and row["forward"] > 0
        ]
        if not forwards:
            continue
        forward = median(forwards)
        strikes = defaultdict(dict)
        for row in chain:
            if row["iv"] and row["iv"] > 0:
                strikes[row["strike"]][row["side"]] = row["iv"]
        smile = []
        for strike, sides in sorted(strikes.items()):
            iv, _ = smile_point(strike, forward, sides.get("C"), sides.get("P"), 0.01)
            smile.append(
                dict(
                    strike=strike,
                    moneyness=moneyness_pct(strike, forward),
                    call=sides.get("C"),
                    put=sides.get("P"),
                    iv=iv,
                )
            )
        points = [(p["moneyness"], 100 * p["iv"]) for p in smile if p["iv"] is not None]
        atm = interpolate_at(points, 0)
        left, right = interpolate_at(points, -10), interpolate_at(points, 10)
        result.append(
            dict(
                expiry=expiry,
                dte=(expiry - captured) / DAY,
                forward=forward,
                atm=atm,
                skew=None if left is None or right is None else left - right,
                smile=smile,
            )
        )
    return result


def atm30(term):
    return constant_maturity([(r["dte"], r["atm"]) for r in term], 30)["value"]


def positioning(rows, captured, spot, quote_usd):
    """Strike aggregates and strike minimizing aggregate USD intrinsic payout."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["strike"]].append(row)
    strikes = []
    for strike, chain in sorted(groups.items()):
        item = {"strike": strike}
        for right in ("C", "P"):
            selected = [r for r in chain if r["side"] == right]
            for key in ("oi", "volume", "oi_change"):
                values = [r[key] for r in selected if r.get(key) is not None]
                item[key + right] = sum(values) if values else None
            gex = []
            for row in selected:
                fx = 1.0 if row.get("style") == "reversed" else quote_usd
                oi = row["oi"]  # Deribit options report OI in base units.
                if fx is None or fx <= 0 or oi is None or oi < 0:
                    continue
                exposure = gross_gamma_exposure(
                    model_greeks(row, captured)["gamma"], oi, 1, row["forward"]
                )
                if exposure is not None:
                    gex.append(exposure * fx)
            item["gex" + right] = sum(gex) if gex else None
        item["oiUsd"] = (
            sum(v for v in (item["oiC"], item["oiP"]) if v is not None) * spot
            if spot is not None
            and any(item["oi" + side] is not None for side in ("C", "P"))
            else None
        )
        strikes.append(item)
    calls = [
        (r["strike"], r["oi"]) for r in rows if r["side"] == "C" and r["oi"] is not None
    ]
    puts = [
        (r["strike"], r["oi"]) for r in rows if r["side"] == "P" and r["oi"] is not None
    ]
    pain = None
    if sum(q for _, q in calls) > 0 and sum(q for _, q in puts) > 0:
        pain = min(
            groups,
            key=lambda x: (
                sum(max(0, x - k) * q for k, q in calls)
                + sum(max(0, k - x) * q for k, q in puts),
                x,
            ),
        )
    ratios = {}
    for key in ("oi", "volume"):
        call = [r[key + "C"] for r in strikes if r[key + "C"] is not None]
        put = [r[key + "P"] for r in strikes if r[key + "P"] is not None]
        ratios[key] = put_call_ratio(
            sum(put) if put else None, sum(call) if call else None
        )
    return dict(
        strikes=strikes,
        maxPain=pain,
        ratios=ratios,
        oi=mean([r["oi"] for r in rows])[1],
        volume=mean([r["volume"] for r in rows])[1],
    )
