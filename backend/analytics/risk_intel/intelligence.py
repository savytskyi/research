"""Portfolio-aware intelligence: which market developments matter for the exposure actually held.

Each rule pairs one exposure shape of the manual book (short calls, short puts, net delta, short vega, near-expiry short
options) with the market evidence that bears on it, and explains why the combination matters. Rules describe risk;
they never recommend, size or time a transaction, and they never assume a position that is not in the book.

Market evidence comes only from existing engines (risk_intel/context.py), CFTC positioning and the options-market
summary. A driver is listed with its source, date and link so it can be checked.

Severity (ordering only, not a probability):
  high    the exposure is near the money / near expiry AND at least two drivers point against it
  medium  at least one driver points against it, or a scheduled high-impact catalyst falls before its expiry
  low     the exposure exists, no current driver points against it (kept so the book's shape is always explained)
"""

from datetime import datetime, timedelta, timezone

from backend.markets.instruments import FUTURES

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
CAVEAT = (
    "Portfolio-aware notes combine your recorded positions with published market evidence. They describe how the "
    "current exposure would be affected and why; they are not trade recommendations, and scenario P/L is a model "
    "estimate under stated assumptions, not a forecast or a guaranteed outcome."
)


def _driver(key, text, link, date=None, source=None):
    return dict(key=key, text=text, link=link, date=date, source=source)


def drivers(positioning, vol, ctx, cfg):
    """Upside, downside and volatility drivers from the evidence that is available right now."""
    up, down, vol_up, vol_down = [], [], [], []
    ms = (ctx or {}).get("market_structure")
    if ms and ms.get("reading", {}).get("reading") in ("bullish", "bearish"):
        r = ms["reading"]
        d = _driver(
            "market_structure",
            f"Market Structure reads the listed curve {r['reading']} ({r.get('state')}, {r.get('front')})",
            "/market-structure",
            r.get("date"),
            "Market Structure",
        )
        (up if r["reading"] == "bullish" else down).append(d)
    inv = (ctx or {}).get("inventory")
    if inv and inv.get("outcome") in ("tightening", "loosening"):
        d = _driver(
            "inventory",
            f"Inventory Intelligence: {inv['outcome']} ({inv.get('explanation')})",
            "/inventories",
            inv.get("latest_weekly_period"),
            "Inventory Intelligence",
        )
        (up if inv["outcome"] == "tightening" else down).append(d)
    sd = (ctx or {}).get("supply_demand")
    if sd and sd.get("direction") in ("tightening", "loosening"):
        d = _driver(
            "supply_demand",
            f"EIA STEO implied world balance {sd['direction']} against the prior three months "
            f"(current state: {sd.get('state')})",
            "/supply-demand",
            (sd.get("release") or {}).get("released"),
            "Supply & Demand Intelligence",
        )
        (up if sd["direction"] == "tightening" else down).append(d)
    gulf = (ctx or {}).get("gulf")
    if gulf and gulf.get("active_storms"):
        names = ", ".join(s["name"] or "?" for s in gulf["active_storms"])
        up.append(
            _driver(
                "gulf_storm",
                f"Active Atlantic storm(s) tracked for the Gulf of America: {names}",
                "/physical",
                gulf.get("fetched_at", "")[:10],
                "NHC / BSEE",
            )
        )
    if (
        positioning
        and positioning.get("status") == "ok"
        and not positioning.get("stale")
    ):
        state = positioning["crowding"]["state"]
        if state in ("extended_short", "leaning_short"):
            up.append(
                _driver(
                    "positioning",
                    f"{positioning['crowding']['text']} Short covering can accelerate rallies.",
                    "/cot/wti/managed-money",
                    positioning["date"],
                    "CFTC",
                )
            )
        if state in ("extended_long", "leaning_long"):
            down.append(
                _driver(
                    "positioning",
                    f"{positioning['crowding']['text']} Long liquidation can accelerate sell-offs.",
                    "/cot/wti/managed-money",
                    positioning["date"],
                    "CFTC",
                )
            )
    if vol and vol.get("focus") and not vol.get("stale"):
        skew = vol["focus"].get("skew") or {}
        rr = skew.get("riskReversal")
        if rr is not None and skew.get("status") == "ok":
            if rr > 0:
                up.append(
                    _driver(
                        "skew",
                        f"25-delta risk reversal {rr:+.1f} vol pts on {vol['focus']['contract']}: calls price "
                        "richer than puts (the options market pays up for upside)",
                        "/options-flow/volatility",
                        vol.get("trading_date"),
                        "IBKR CL options",
                    )
                )
            elif rr < -2:
                down.append(
                    _driver(
                        "skew",
                        f"25-delta risk reversal {rr:+.1f} vol pts on {vol['focus']['contract']}: puts price "
                        "richer than calls (downside protection bid)",
                        "/options-flow/volatility",
                        vol.get("trading_date"),
                        "IBKR CL options",
                    )
                )
        change = (vol.get("iv_changes") or {}).get("atm30_w1")
        if change and change["value"] >= 3:
            vol_up.append(
                _driver(
                    "iv_rising",
                    f"30-day ATM IV {change['value']:+.1f} pts since {change['base_date']}",
                    "/options-flow/volatility",
                    vol.get("trading_date"),
                    "IBKR CL options",
                )
            )
        elif change and change["value"] <= -3:
            vol_down.append(
                _driver(
                    "iv_falling",
                    f"30-day ATM IV {change['value']:+.1f} pts since {change['base_date']}",
                    "/options-flow/volatility",
                    vol.get("trading_date"),
                    "IBKR CL options",
                )
            )
        ivrv = vol.get("iv_rv") or {}
        spread = (
            ivrv.get("settlement")
            if ivrv.get("settlement") is not None
            else ivrv.get("proxy")
        )
        if spread is not None and spread < 0:
            basis = (
                "CL settlements"
                if ivrv.get("settlement") is not None
                else "EIA spot proxy"
            )
            vol_up.append(
                _driver(
                    "iv_below_rv",
                    f"30-day ATM IV is {abs(spread):.1f} pts below 20-session realized volatility ({basis})",
                    "/options-flow/volatility",
                    vol.get("trading_date"),
                    "IBKR CL options",
                )
            )
        for w in (vol.get("iv_rank") or {}).get("windows") or []:
            if (
                w.get("status") == "ok"
                and w.get("percentile") is not None
                and w["percentile"] <= 20
            ):
                vol_up.append(
                    _driver(
                        "iv_low_rank",
                        f"30-day ATM IV at the {w['percentile']:.0f}th percentile ({w['label']}): "
                        "volatility is low against its own history",
                        "/options-flow/volatility",
                        vol.get("trading_date"),
                        "IBKR CL options",
                    )
                )
                break
    ovx = (vol or {}).get("ovx") or {}
    w1 = (ovx.get("changes") or {}).get("w1")
    if ovx.get("status") == "available" and w1 and w1["value"] >= 5:
        vol_up.append(
            _driver(
                "ovx_rising",
                f"OVX (USO options, proxy) {w1['value']:+.1f} pts since {w1['base_date']}",
                "/options-flow/volatility",
                ovx.get("date"),
                "Cboe",
            )
        )
    return dict(up=up, down=down, vol_up=vol_up, vol_down=vol_down)


def _catalysts(ctx, now, until, levels=("high_impact", "notable")):
    cal = (ctx or {}).get("catalysts") or {}
    out = []
    for c in cal.get("items", []):
        moment = c.get("at") or c.get("date")
        if not moment or (c.get("importance") or {}).get("level") not in levels:
            continue
        at = (
            datetime.fromisoformat(moment.replace("Z", "+00:00"))
            if "T" in moment
            else datetime.fromisoformat(moment).replace(tzinfo=timezone.utc)
        )
        if now <= at <= until:
            out.append(
                dict(
                    id=c["id"],
                    title=c["short"] or c["title"],
                    at=moment,
                    level=c["importance"]["level"],
                    confirmation=c.get("confirmation"),
                    link="/catalysts",
                )
            )
    return out


def _scenario(standard, scenario_id):
    for family in standard.values():
        for s in family:
            if s["id"] == scenario_id:
                return dict(
                    id=s["id"],
                    label=s["label"],
                    pnl_usd=s["pnl_usd"],
                    complete=s["coverage"]["complete"],
                )
    return None


def _fmt_strikes(rows):
    return ", ".join(f"{p['label']} ({p['quantity']:+d})" for p in rows[:4]) + (
        " …" if len(rows) > 4 else ""
    )


def _near(p, sigma):
    return p.get("sigma_distance") is not None and abs(p["sigma_distance"]) <= sigma


def _severity(near, n_drivers, catalysts):
    if near and n_drivers >= 2:
        return "high"
    if n_drivers >= 1 or catalysts:
        return "medium"
    return "low"


def build(book, standard, positioning, vol, ctx, cfg, now=None):
    now = now or datetime.now(timezone.utc)
    icfg = cfg["intelligence"]
    active = [p for p in book["positions"] if not p["expired"]]
    if not active:
        return dict(
            status="no_positions",
            items=[],
            drivers=drivers(positioning, vol, ctx, cfg),
            caveat=CAVEAT,
            text="No active positions are recorded in the manual portfolio; nothing is inferred.",
        )
    d = drivers(positioning, vol, ctx, cfg)
    opts = [p for p in active if p["instrument_type"] == "OPTION" and p["priced"]]
    short_calls = sorted(
        [p for p in opts if p["right"] == "C" and p["quantity"] < 0],
        key=lambda p: p["strike"],
    )
    short_puts = sorted(
        [p for p in opts if p["right"] == "P" and p["quantity"] < 0],
        key=lambda p: -p["strike"],
    )
    sigma = icfg["near_money_sigma"]
    items = []

    def add(item):
        item.setdefault("positions", [])
        items.append(item)

    def catalysts_before(rows):
        if not rows:
            return []
        last = max(
            datetime.fromisoformat(p["expires_at"]) for p in rows if p["expires_at"]
        )
        horizon = min(last, now + timedelta(days=icfg["catalyst_days"]))
        return _catalysts(ctx, now, horizon)

    if short_calls:
        gamma = sum(p["model"]["exposure"]["cl_gamma"] for p in short_calls)
        near = [p for p in short_calls if _near(p, sigma)]
        cats = catalysts_before(short_calls)
        sc = _scenario(standard, "price_+10")
        add(
            dict(
                id="short_call_upside",
                severity=_severity(bool(near), len(d["up"]), cats),
                title="Upside risk against short calls",
                exposure=f"Short calls {_fmt_strikes(short_calls)}: {gamma:+.2f} CL-equivalent gamma per +$1"
                + (f"; {len(near)} within {sigma:g}σ of the money" if near else ""),
                market=d["up"],
                catalysts=cats,
                scenario=sc,
                why=(
                    "Short calls lose at an increasing rate as CL rallies: delta turns more negative with every dollar "
                    "(negative gamma), and an upside disruption usually lifts call implied volatility at the same time, "
                    "so price and vega losses add up. "
                    + (
                        "The listed drivers point toward that upside. "
                        if d["up"]
                        else "No current driver points to upside; the exposure is shown so its shape stays visible. "
                    )
                ),
                positions=[p["id"] for p in short_calls],
            )
        )
    if short_puts:
        gamma = sum(p["model"]["exposure"]["cl_gamma"] for p in short_puts)
        near = [p for p in short_puts if _near(p, sigma)]
        cats = catalysts_before(short_puts)
        add(
            dict(
                id="short_put_downside",
                severity=_severity(bool(near), len(d["down"]), cats),
                title="Downside risk against short puts",
                exposure=f"Short puts {_fmt_strikes(short_puts)}: {gamma:+.2f} CL-equivalent gamma per +$1"
                + (f"; {len(near)} within {sigma:g}σ of the money" if near else ""),
                market=d["down"],
                catalysts=cats,
                scenario=_scenario(standard, "price_-10"),
                why=(
                    "Short puts gain delta as CL falls, so losses accelerate on a sell-off; demand disappointments and "
                    "risk-off moves typically steepen put skew and raise implied volatility, adding vega losses. "
                    + (
                        "The listed drivers point toward that downside. "
                        if d["down"]
                        else "No current driver points to downside; the exposure is shown so its shape stays visible. "
                    )
                ),
                positions=[p["id"] for p in short_puts],
            )
        )
    net_delta = sum(p["model"]["exposure"]["cl_delta"] for p in active if p["priced"])
    if abs(net_delta) >= 0.5:
        barrels = net_delta * book.get(
            "cl_equivalent_barrels", FUTURES["CL"].multiplier
        )
        against = d["down"] if net_delta > 0 else d["up"]
        same_side = (
            positioning
            and positioning.get("status") == "ok"
            and positioning["crowding"]["state"]
            == ("extended_long" if net_delta > 0 else "extended_short")
        )
        add(
            dict(
                id="net_delta",
                severity="medium" if against or same_side else "low",
                title=f"Net {'long' if net_delta > 0 else 'short'} directional exposure",
                exposure=f"{net_delta:+.2f} CL-equivalent delta ({barrels:+,.0f} bbl): about "
                f"{abs(barrels):,.0f} USD per $1 move before gamma",
                market=against
                + (
                    [
                        _driver(
                            "crowding",
                            "Your net delta sits on the same side as extended managed-money "
                            "positioning",
                            "/cot/wti/managed-money",
                            positioning["date"],
                            "CFTC",
                        )
                    ]
                    if same_side
                    else []
                ),
                catalysts=[],
                scenario=_scenario(
                    standard, "price_-5" if net_delta > 0 else "price_+5"
                ),
                why=(
                    "Directional exposure is the first-order driver of P/L. Evidence pointing the other way, or crowded "
                    "positioning on the same side, raises the chance of a fast adverse move."
                ),
            )
        )
    vega = sum((p["model"]["exposure"]["vega_usd"] or 0.0) for p in opts)
    if opts and vega < 0:
        cats = catalysts_before(opts)
        add(
            dict(
                id="short_vega",
                severity=_severity(False, len(d["vol_up"]), cats)
                if d["vol_up"] or cats
                else "low",
                title="Short volatility exposure",
                exposure=f"Net vega {vega:+,.0f} USD per +1 vol point",
                market=d["vol_up"],
                catalysts=cats,
                scenario=_scenario(standard, "vol_+10"),
                why=(
                    "A short-vega book loses when implied volatility rises, independent of direction. Scheduled releases "
                    "and supply shocks are the usual triggers; low IV against realized volatility leaves less cushion."
                ),
            )
        )
    elif opts and vega > 0 and d["vol_down"]:
        add(
            dict(
                id="long_vega",
                severity="low",
                title="Long volatility exposure while IV falls",
                exposure=f"Net vega {vega:+,.0f} USD per +1 vol point",
                market=d["vol_down"],
                catalysts=[],
                scenario=_scenario(standard, "vol_-10"),
                why="Falling implied volatility and time decay both reduce the value of long options.",
            )
        )
    soon = [
        p
        for p in opts
        if p["quantity"] < 0
        and p["dte"] is not None
        and p["dte"] <= icfg["expiry_days"]
        and p.get("moneyness_pct") is not None
        and abs(p["moneyness_pct"]) <= icfg["pin_band_pct"]
    ]
    if soon:
        add(
            dict(
                id="expiry_pin",
                severity="high" if any(p["dte"] <= 3 for p in soon) else "medium",
                title="Short options close to the money near expiry",
                exposure=f"{_fmt_strikes(soon)} expire within {icfg['expiry_days']} days within ±{icfg['pin_band_pct']:g}% of the futures price",
                market=[],
                catalysts=catalysts_before(soon),
                scenario=None,
                why=(
                    "Gamma of near-expiry options near the strike is extreme: small moves swing delta from 0 to ±1. CL and "
                    "MCL options exercise into the underlying futures contract, so an in-the-money short option at expiry "
                    "can become a futures position (and CL futures are physically delivered at their own expiry). "
                    "Exercise and assignment are not modelled beyond intrinsic value."
                ),
                positions=[p["id"] for p in soon],
            )
        )
    for s in standard["price"]:
        if (
            s["convexity_gap_usd"] is not None
            and abs(s["price"]) >= 10
            and abs(s["convexity_gap_usd"])
            > icfg["convexity_gap_share"]
            * max(abs(s["approximations"]["delta_only"]), 1.0)
        ):
            add(
                dict(
                    id=f"convexity_{s['id']}",
                    severity="low",
                    title=f"Delta-only view misstates {s['label']}",
                    exposure=f"Full revaluation {s['pnl_usd']:+,.0f} USD vs delta-only {s['approximations']['delta_only']:+,.0f} USD",
                    market=[],
                    catalysts=[],
                    scenario=dict(
                        id=s["id"],
                        label=s["label"],
                        pnl_usd=s["pnl_usd"],
                        complete=s["coverage"]["complete"],
                    ),
                    why="Option exposure is nonlinear: a static delta estimate ignores how delta changes as the price moves.",
                )
            )
    q = book["quality"]
    problems = []
    if q["unpriced"]:
        problems.append(
            f"{len(q['unpriced'])} position(s) could not be repriced and are excluded from scenarios"
        )
    if q.get("exposure_complete") is False and not q["unpriced"]:
        problems.append(
            "IBKR exposure totals omit missing Greeks even where model repricing is available"
        )
    if q["stale"]:
        problems.append(
            f"{len(q['stale'])} position(s) use market data more than {q['stale_after_sessions']} trading session(s) old"
        )
    if vol and vol.get("stale"):
        problems.append(
            f"volatility snapshot is {vol.get('sessions_behind')} trading sessions old ({vol.get('trading_date')})"
        )
    if problems:
        add(
            dict(
                id="data_quality",
                severity="medium",
                title="Risk figures are incomplete or stale",
                exposure="; ".join(problems) + ".",
                market=[],
                catalysts=[],
                scenario=None,
                why="Stale or missing option data makes every figure on this screen less reliable; nothing is filled in.",
            )
        )
    items.sort(key=lambda i: SEVERITY_ORDER[i["severity"]])
    return dict(status="ok", items=items, drivers=d, caveat=CAVEAT)
