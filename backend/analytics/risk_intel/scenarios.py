"""Portfolio stress tests by full revaluation (never delta-only).

For every priced, non-expired position (risk_intel/book.py):

    F'   = F + price shock                     (USD/bbl, parallel across every futures month; may be zero or negative)
    T'   = T - days / 365                      (calendar days of decay; at or after expiry -> intrinsic at F')
    vol' = max(vol + vol shock / 100, floor)   (absolute vol points, parallel, sticky-strike)
    P/L  = qty * (V(F', T', vol') - V(F, T, vol)) * multiplier          options, Black-76
    P/L  = qty * price shock * multiplier                                futures

The baseline is the model value at today's inputs, so a zero scenario is exactly 0 P/L, and the gap between the model
value and the quoted mark is reported separately (book ``model_minus_mark_usd``).

For comparison each scenario also shows the static Greek estimates built from the same model's Greeks:
    delta-only       = barrel_delta * dF
    delta-gamma      = delta-only + 0.5 * barrel_gamma * dF^2
    full Greek sum   = delta-gamma + vega_usd * dvol + theta_usd * days
``convexity_gap`` = full revaluation - delta-only: what a delta-only view misses.

Zero and negative prices: futures P/L stays linear in the actual price change. For positive
strikes, the Black-76 call value and delta tend to zero as the futures price tends to zero.
Below zero we use discounted intrinsic with zero gamma. This is a stress convention with
no rebound time value. The legacy price_floored flag identifies prices below one cent.

Every scenario reports coverage: unpriced and expired positions are listed and excluded, never estimated.
"""

from . import pricing
from .book import priced

PRICE_FLOOR = 0.01


def _kind(p):
    return (
        "futures"
        if p["instrument_type"] == "FUTURE"
        else "calls"
        if p["right"] == "C"
        else "puts"
    )


def revalue_position(p, dprice, dvol, days, *, discounting, rate, floor, bump):
    """Scenario value change and post-scenario Greeks of one priced position (see module docstring)."""
    q, mult = p["quantity"], p["multiplier"]
    m = p["model"]
    if p["instrument_type"] == "FUTURE":
        years = m["years"] - days / 365.0 if m["years"] is not None else None
        floored = p["forward"] is not None and p["forward"] + dprice < PRICE_FLOOR
        return dict(
            pnl=q * dprice * mult,
            delta=q * mult,
            gamma=0.0,
            floored=floored,
            expires_in_horizon=years is not None and years <= 0,
        )
    forward = p["forward"] + dprice
    floored = forward < PRICE_FLOOR
    years = m["years"] - days / 365.0
    vol = pricing.shocked_vol(max(m["iv"], floor), dvol, floor)
    greeks = pricing.scenario_greeks(
        forward, p["strike"], years, vol, p["right"], discounting, rate, bump
    )
    if greeks is None:
        return None
    return dict(
        pnl=q * (greeks["value"] - m["value"]) * mult,
        delta=q * greeks["delta"] * mult,
        gamma=q * greeks["gamma"] * mult,
        floored=floored,
        expires_in_horizon=years <= 0,
        vol_floored=max(m["iv"], floor) + dvol / 100.0 < floor,
    )


def _approximations(positions, dprice, dvol, days):
    delta = gamma = vega = theta = 0.0
    for p in positions:
        e = p["model"]["exposure"]
        delta += e["barrel_delta"]
        gamma += e["barrel_gamma"]
        vega += e["vega_usd"] or 0.0
        theta += e["theta_usd"] or 0.0
    delta_only = delta * dprice
    delta_gamma = delta_only + 0.5 * gamma * dprice * dprice
    return dict(
        delta_only=delta_only,
        delta_gamma=delta_gamma,
        greeks=delta_gamma + vega * dvol + theta * days,
    )


def run(
    book,
    dprice=0.0,
    dvol=0.0,
    days=0.0,
    *,
    scenario_id="custom",
    label=None,
    narrative=None,
    detail=True,
):
    """One scenario over the whole book. P/L in USD; deltas and gammas in CL-equivalent contracts."""
    positions = priced(book)
    cl = book["cl_equivalent_barrels"]
    kw = dict(
        discounting=book["discounting"],
        rate=book["rate"]["rate"],
        floor=book["vol_floor"],
        bump=book.get("delta_bump", 0.05),
    )
    rows, total, delta, gamma = [], 0.0, 0.0, 0.0
    by_kind, by_future, failed = {}, {}, []
    for p in positions:
        result = revalue_position(p, dprice, dvol, days, **kw)
        if result is None:
            failed.append(dict(id=p["id"], label=p["label"], reason="repricing failed"))
            continue
        total += result["pnl"]
        delta += result["delta"]
        gamma += result["gamma"]
        by_kind[_kind(p)] = by_kind.get(_kind(p), 0.0) + result["pnl"]
        key = p["future_code"]
        by_future[key] = by_future.get(key, 0.0) + result["pnl"]
        if detail:
            rows.append(
                dict(
                    id=p["id"],
                    label=p["label"],
                    pnl_usd=result["pnl"],
                    cl_delta_after=result["delta"] / cl,
                    cl_delta_before=p["model"]["exposure"]["cl_delta"],
                    cl_gamma_after=result["gamma"] / cl,
                    expires_in_horizon=result["expires_in_horizon"],
                    price_floored=result["floored"],
                    vol_floored=result.get("vol_floored", False),
                )
            )
    revalued = [p for p in positions if not any(f["id"] == p["id"] for f in failed)]
    base_delta = sum(p["model"]["exposure"]["cl_delta"] for p in revalued)
    base_gamma = sum(p["model"]["exposure"]["cl_gamma"] for p in revalued)
    approx = _approximations(
        revalued,
        dprice,
        dvol,
        days,
    )
    active = [p for p in book["positions"] if not p["expired"]]
    covered = bool(revalued) or not active
    if not covered:
        approx = dict.fromkeys(approx)
    excluded = [
        dict(id=p["id"], label=p["label"], reason=p["unpriced_reason"])
        for p in active
        if not p["priced"]
    ] + failed
    out = dict(
        id=scenario_id,
        label=label or describe(dprice, dvol, days),
        narrative=narrative,
        price=dprice,
        vol=dvol,
        days=days,
        pnl_usd=total if covered else None,
        cl_delta_after=delta / cl if covered else None,
        cl_gamma_after=gamma / cl if covered else None,
        cl_delta_before=base_delta if covered else None,
        cl_gamma_before=base_gamma if covered else None,
        cl_delta_change=delta / cl - base_delta if covered else None,
        approximations=approx,
        convexity_gap_usd=total - approx["delta_only"] if covered else None,
        by_kind=by_kind,
        by_future=[dict(future_code=k, pnl_usd=v) for k, v in by_future.items()],
        expiring=[r["id"] for r in rows if r["expires_in_horizon"]] if detail else None,
        coverage=dict(
            priced=len(positions) - len(failed),
            excluded=excluded,
            active=len(active),
            complete=bool(active) and not excluded,
        ),
    )
    if detail:
        out["positions"] = sorted(rows, key=lambda r: r["pnl_usd"])
    return out


def describe(dprice, dvol, days):
    parts = []
    if dprice:
        parts.append(f"CL {'+' if dprice > 0 else '−'}${abs(dprice):g}")
    if dvol:
        parts.append(f"IV {'+' if dvol > 0 else '−'}{abs(dvol):g} pts")
    if days:
        parts.append(f"{days:g} day{'s' if days != 1 else ''} decay")
    return " · ".join(parts) or "Unchanged"


def standard(book, cfg):
    """The configured scenario families: price-only, volatility-only, time-only and combined."""
    s = cfg["scenarios"]
    price = [run(book, d, 0, 0, scenario_id=f"price_{d:+g}") for d in s["price"]]
    vol = [run(book, 0, v, 0, scenario_id=f"vol_{v:+g}") for v in s["vol"]]
    time = [run(book, 0, 0, d, scenario_id=f"time_{d:g}d") for d in s["days"]]
    combined = [
        run(
            book,
            c["price"],
            c["vol"],
            c["days"],
            scenario_id=c["id"],
            label=c["label"],
            narrative=c["narrative"],
        )
        for c in s["combined"]
    ]
    return dict(price=price, vol=vol, time=time, combined=combined)


def ladder(book, cfg):
    """P/L and CL-equivalent delta across a price-shift grid, at each configured horizon (vol unchanged)."""
    spec = cfg["scenarios"]["ladder"]
    steps, shift = [], spec["min"]
    while shift <= spec["max"] + 1e-9:
        steps.append(round(shift, 6))
        shift += spec["step"]
    points = []
    for d in steps:
        point = dict(shift=d)
        for days in spec["days"]:
            r = run(book, d, 0, days, detail=False)
            point[f"pnl_{days:g}d"] = r["pnl_usd"]
            point[f"delta_{days:g}d"] = r["cl_delta_after"]
            point[f"delta_only_{days:g}d"] = r["approximations"]["delta_only"]
        points.append(point)
    return dict(days=spec["days"], points=points)


def matrix(book, cfg):
    """Price x volatility grid of full-revaluation P/L at one horizon."""
    spec = cfg["scenarios"]["matrix"]
    return dict(
        price=spec["price"],
        vol=spec["vol"],
        days=spec["days"],
        cells=[
            [
                run(book, dp, dv, spec["days"], detail=False)["pnl_usd"]
                for dp in spec["price"]
            ]
            for dv in spec["vol"]
        ],
    )
