"""Risk dashboard tables: largest directional exposures, nonlinear concentrations, expirations, catalysts.

All exposures are the model (Black-76) figures attached by risk_intel/book.py, in CL-equivalent contracts
(1 CL = 1,000 bbl; 1 MCL = 100 bbl = 0.1 CL) and USD. IBKR Greeks are shown next to them in the contract table.
"""

from datetime import datetime, timedelta, timezone

from .intelligence import _catalysts


def _row(p):
    e = p["model"]["exposure"] if p["priced"] else {}
    return dict(
        id=p["id"],
        label=p["label"],
        underlying=p["underlying"],
        future_code=p["future_code"],
        quantity=p["quantity"],
        multiplier=p["multiplier"],
        right=p["right"],
        strike=p["strike"],
        expiry=p["expiry"],
        dte=p["dte"],
        cl_delta=e.get("cl_delta"),
        cl_gamma=e.get("cl_gamma"),
        theta_usd=e.get("theta_usd"),
        vega_usd=e.get("vega_usd"),
        moneyness_pct=p.get("moneyness_pct"),
        sigma_distance=p.get("sigma_distance"),
        stale=p["stale"],
    )


def build(book, ctx, cfg, now=None):
    now = now or datetime.now(timezone.utc)
    icfg = cfg["intelligence"]
    active = [p for p in book["positions"] if not p["expired"]]
    priced = [p for p in active if p["priced"]]
    by_future = {}
    for p in priced:
        f = by_future.setdefault(
            p["future_code"],
            dict(
                future_code=p["future_code"],
                underlying=p["underlying"],
                future_expiry=p["future_expiry"],
                forward=p["forward"],
                cl_delta=0.0,
                cl_gamma=0.0,
                theta_usd=0.0,
                vega_usd=0.0,
                positions=0,
            ),
        )
        e = p["model"]["exposure"]
        f["cl_delta"] += e["cl_delta"]
        f["cl_gamma"] += e["cl_gamma"]
        f["theta_usd"] += e["theta_usd"] or 0.0
        f["vega_usd"] += e["vega_usd"] or 0.0
        f["positions"] += 1
    options = [p for p in priced if p["instrument_type"] == "OPTION"]
    strikes = {}
    for p in options:
        key = (p["future_code"], p["right"], p["strike"])
        s = strikes.setdefault(
            key,
            dict(
                future_code=p["future_code"],
                right=p["right"],
                strike=p["strike"],
                expiries=set(),
                quantity=0,
                cl_gamma=0.0,
                vega_usd=0.0,
                sigma_distance=p.get("sigma_distance"),
                moneyness_pct=p.get("moneyness_pct"),
            ),
        )
        s["expiries"].add(p["expiry"])
        s["quantity"] += p["quantity"] * p["multiplier"] / book["cl_equivalent_barrels"]
        s["cl_gamma"] += p["model"]["exposure"]["cl_gamma"]
        s["vega_usd"] += p["model"]["exposure"]["vega_usd"] or 0.0
    concentrations = sorted(
        (
            {**s, "expiries": sorted(s["expiries"]), "cl_quantity": s.pop("quantity")}
            for s in strikes.values()
        ),
        key=lambda s: s["cl_gamma"],
    )
    expiring = sorted(
        [
            _row(p)
            | dict(
                instrument_type=p["instrument_type"],
                expires_at=p["expires_at"],
                itm=None
                if p["instrument_type"] == "FUTURE" or p["forward"] is None
                else (
                    p["forward"] > p["strike"]
                    if p["right"] == "C"
                    else p["forward"] < p["strike"]
                ),
                settlement=(
                    "CL options: exercise/assignment into futures; MCL option settlement must be checked against the exact trading class"
                    if p["instrument_type"] == "OPTION"
                    else (
                        "Physically delivered (NYMEX CL)"
                        if p["underlying"] == "CL"
                        else "Cash-settled (NYMEX MCL)"
                    )
                ),
            )
            for p in active
            if p["dte"] is not None and p["dte"] <= 45
        ],
        key=lambda r: r["dte"],
    )
    last = max(
        (datetime.fromisoformat(p["expires_at"]) for p in active if p["expires_at"]),
        default=now,
    )
    horizon = min(last, now + timedelta(days=icfg["catalyst_days"] * 2))
    catalysts = _catalysts(
        ctx, now, horizon, levels=("high_impact", "notable", "routine")
    )
    nearest = sorted(
        (p for p in active if p["expires_at"] and p["instrument_type"] == "OPTION"),
        key=lambda p: p["expires_at"],
    )
    for c in catalysts:
        moment = c["at"] if "T" in c["at"] else f"{c['at']}T23:59:00+00:00"
        at = datetime.fromisoformat(moment.replace("Z", "+00:00"))
        c["before_expiry_of"] = [
            p["label"] for p in nearest if datetime.fromisoformat(p["expires_at"]) >= at
        ][:4]
    return dict(
        directional=sorted(
            (_row(p) for p in priced), key=lambda r: -abs(r["cl_delta"] or 0)
        )[:10],
        by_future=sorted(by_future.values(), key=lambda f: f["future_expiry"]),
        nonlinear=[
            _row(p)
            for p in sorted(options, key=lambda p: p["model"]["exposure"]["cl_gamma"])
        ][:10],
        strike_concentrations=concentrations[:12],
        expirations=expiring,
        catalysts=catalysts,
    )
