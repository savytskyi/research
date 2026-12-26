"""Classify options positioning and volatility from prepared inputs."""

from backend.analytics.assessment.calculations import (
    finite,
)
from backend.common.volatility import EXTERNAL_BENCHMARK, MARKET_OPTIONS_IV

from .market_state_evidence import (
    RULES,
    dimension,
    fmt,
    missing,
    observation,
    series_points,
    trailing_percentile,
    witnessed_by,
)

GAMMA_REGIME_LABELS = dict(
    positive_proxy="Positive signed-GEX proxy",
    near_zero="Near-zero signed-GEX proxy",
    negative_proxy="Negative signed-GEX proxy",
)


def put_call_label(ratio):
    rules = RULES["options"]
    if not finite(ratio):
        return None
    return (
        "put-heavy"
        if ratio >= rules["put_call_oi_put_heavy"]
        else "call-heavy"
        if ratio <= rules["put_call_oi_call_heavy"]
        else "balanced"
    )


def options_dimension(payload, as_of):
    """payload: frozen outputs of the existing options analytics (gamma-contracts, gamma-flip-history,
    overview and movers of the focus expiry) or {'status': 'unavailable', 'reason': ...}."""
    rules = RULES["options"]
    limit = rules["stale_after_days"]
    payload = payload or {}
    definitions = payload.get("definitions") or {}
    limitations = [
        "Signed GEX is a sign convention (calls +, puts −). Open interest has no side, so this is NOT dealer gamma or dealer positioning.",
        "The gamma flip proxy is the price where the summed signed-GEX proxy of a static-IV profile crosses zero; it is not a dealer gamma flip.",
        "Walls are descriptive concentrations of gross gamma; nothing here claims price cannot pass a level.",
        "Put/call ratios and OI changes describe listed activity, not who bought or sold.",
    ]
    rows, changes, gaps, drivers = [], [], [], []
    contracts = payload.get("contracts") or {}
    front = next(
        (r for r in contracts.get("contracts") or [] if r.get("status") == "ok"), None
    )
    snapshot = ((contracts.get("quality") or {}).get("snapshot")) or {}
    if (
        not witnessed_by(snapshot.get("captured_at"), as_of)
        or (snapshot.get("trading_date") or "9999") > as_of.isoformat()
    ):
        front = None
    if payload.get("status") == "unavailable":
        gaps.append(
            missing("Options analytics", payload.get("reason") or "Unavailable")
        )
    if front is None:
        gaps.append(
            missing(
                "Gamma regime",
                contracts.get("reason")
                or "No futures contract with options in a completed full-chain snapshot",
            )
        )
    else:
        coverage = (front.get("coverage") or {}).get("exposure_coverage")
        period, stamp = snapshot.get("trading_date"), snapshot.get("captured_at")
        common = dict(
            source=f"Options analytics · {front['contract']} ({front.get('contract_rank_label')})",
            observed_at=stamp,
            input_key="options/analytics",
            chart="/options/gamma",
        )
        regime_row = observation(
            "options/gamma_regime",
            "Gamma regime (signed-GEX proxy)",
            front.get("signed_gex_ratio"),
            "ratio",
            period,
            as_of,
            limit,
            role="classification",
            label=front.get("gamma_regime"),
            note=definitions.get("gamma_regime")
            or "near_zero when |signed| <= neutral ratio x gross",
            coverage=coverage,
            **common,
        )
        rows.append(regime_row)
        if regime_row["eligible"]:
            drivers.append(regime_row["id"])
        flip = front.get("gamma_flip_proxy")
        rows.append(
            observation(
                "options/gamma_flip",
                "Gamma flip proxy",
                flip,
                "USD/barrel",
                period,
                as_of,
                limit,
                label=None
                if not finite(flip)
                or not finite(front.get("distance_to_gamma_flip_pct"))
                else "near"
                if abs(front["distance_to_gamma_flip_pct"]) <= rules["near_flip_pct"]
                else "distant",
                distance=front.get("distance_to_gamma_flip"),
                distance_pct=front.get("distance_to_gamma_flip_pct"),
                crossings=front.get("gamma_flip_crossings"),
                future_price=front.get("future_price"),
                note=definitions.get("gamma_flip_proxy"),
                **common,
            )
        )
        if not finite(flip):
            gaps.append(
                missing(
                    "Gamma flip proxy",
                    f"No signed-GEX zero crossing in the profile range ({front.get('gamma_flip_status')})",
                )
            )
        for key, title in (
            ("call_wall", "Call gamma wall"),
            ("put_wall", "Put gamma wall"),
            ("gross_wall", "Gross gamma wall"),
        ):
            wall = front.get(key) or {}
            rows.append(
                observation(
                    "options/" + key,
                    title,
                    wall.get("strike"),
                    "strike",
                    period,
                    as_of,
                    limit,
                    distance_pct=wall.get("distance_pct"),
                    share=wall.get("share"),
                    neighbourhood_share=wall.get("neighbourhood_share"),
                    label=None
                    if not wall
                    else f"{fmt(wall.get('distance_pct'), 1)}% from F, {fmt(100 * (wall.get('share') or 0), 0)}% of side gross",
                    **common,
                )
            )
        if coverage is not None and coverage < rules["minimum_coverage"]:
            gaps.append(
                missing(
                    "Gamma coverage",
                    f"{coverage:.1%} of options have exposure ({rules['minimum_coverage']:.0%} required for medium confidence)",
                )
            )
        absent = [
            m.get("contract")
            for m in (contracts.get("quality") or {}).get("missing_contracts") or []
        ]
        if absent:
            gaps.append(
                missing(
                    "Gamma for later contracts",
                    f"No options in the snapshot for {', '.join(absent)}",
                )
            )
    history = [
        p
        for p in ((payload.get("flip_history") or {}).get("points") or [])
        if (p.get("trading_date") or "9999") <= as_of.isoformat()
        and ("captured_at" not in p or witnessed_by(p["captured_at"], as_of))
    ]
    if len(history) >= 2:
        a, b = history[-2], history[-1]
        if a.get("gamma_regime") != b.get("gamma_regime"):
            changes.append(
                dict(
                    evidence="options/gamma_regime",
                    text=f"Gamma regime proxy changed from {a.get('gamma_regime')} to {b.get('gamma_regime')} ({a['trading_date']} → {b['trading_date']})",
                )
            )
        if (
            finite(a.get("gamma_flip_proxy"))
            and finite(b.get("gamma_flip_proxy"))
            and a.get("contract") == b.get("contract")
        ):
            changes.append(
                dict(
                    evidence="options/gamma_flip",
                    change=b["gamma_flip_proxy"] - a["gamma_flip_proxy"],
                    text=f"Gamma flip proxy moved {fmt(b['gamma_flip_proxy'] - a['gamma_flip_proxy'])} USD/bbl ({a['trading_date']} → {b['trading_date']})",
                )
            )
        if a.get("contract") != b.get("contract"):
            changes.append(
                dict(
                    evidence="options/gamma_regime",
                    text=f"Front contract rolled from {a.get('contract')} to {b.get('contract')}",
                )
            )
    else:
        gaps.append(
            missing(
                "Gamma regime change", f"{len(history)} rank-1 snapshots; two required"
            )
        )
    overview = payload.get("overview") or {}
    focus = payload.get("focus") or {}
    summary = overview.get("summary") or {}
    current = ((overview.get("snapshots") or {}).get("current") or {}).get(
        "snapshot"
    ) or {}
    if (
        not witnessed_by(current.get("captured_at"), as_of)
        or (current.get("trading_date") or "9999") > as_of.isoformat()
    ):
        overview = {}
    if overview.get("status") == "ok":
        common = dict(
            source=f"Options analytics · {focus.get('future')} {focus.get('trading_class')} {focus.get('expiry')}",
            observed_at=current.get("captured_at"),
            input_key="options/analytics",
            chart="/options/flow",
        )
        period = current.get("trading_date")
        for key, title in (
            ("put_call_oi_ratio", "Put/call open interest"),
            ("put_call_volume_ratio", "Put/call volume"),
        ):
            rows.append(
                observation(
                    "options/" + key,
                    title,
                    summary.get(key),
                    "ratio",
                    period,
                    as_of,
                    limit,
                    label=put_call_label(summary.get(key)),
                    **common,
                )
            )
        delta = overview.get("changes") or {}
        if delta:
            for key, title in (
                ("total_oi", "Total OI"),
                ("call_oi", "Call OI"),
                ("put_oi", "Put OI"),
            ):
                base = (overview.get("comparison") or {}).get(key)
                change = delta.get(key)
                pct = (
                    100 * change / base
                    if finite(change) and finite(base) and base
                    else None
                )
                rows.append(
                    observation(
                        "options/" + key + "_change",
                        title + " change vs previous session",
                        change,
                        "contracts",
                        period,
                        as_of,
                        limit,
                        change_pct=pct,
                        label=None if pct is None else f"{fmt(pct, 1)}%",
                        **common,
                    )
                )
                if pct is not None and abs(pct) >= rules["important_oi_change_pct"]:
                    changes.append(
                        dict(
                            evidence="options/" + key + "_change",
                            change=change,
                            text=f"{title} {'rose' if change > 0 else 'fell'} {fmt(abs(pct), 1)}% vs the previous session ({focus.get('expiry')})",
                        )
                    )
        else:
            gaps.append(
                missing(
                    "OI changes",
                    "; ".join(overview.get("warnings") or [])
                    or "No previous-session snapshot",
                )
            )
    else:
        gaps.append(
            missing(
                "Put/call and OI changes",
                overview.get("reason")
                or focus.get("reason")
                or "No focus expiry snapshot",
            )
        )
    movers = payload.get("movers") if overview.get("status") == "ok" else None
    for metric, ranking in ((movers or {}).get("rankings") or {}).items():
        if ranking.get("status") != "ok":
            gaps.append(
                missing(
                    ranking.get("label", metric),
                    str(ranking.get("status") or "unavailable").replace("_", " "),
                )
            )
            continue
        for r in ranking["rows"][:3]:
            changes.append(
                dict(
                    evidence="options/movers",
                    metric=metric,
                    text=f"{ranking['label']}: {fmt(r.get('strike'))}{(' ' + r['right']) if r.get('right') else ''} ({fmt(r.get('rank_value'), 0)})",
                )
            )
    regime = front.get("gamma_regime") if front and rows[0]["eligible"] else None
    reasons = []
    if front and rows[0]["freshness"] != "fresh":
        reasons.append(f"gamma snapshot is {rows[0]['age_days']} days old")
    if any(g["evidence"] == "Gamma coverage" for g in gaps):
        reasons.append("gamma coverage below minimum")
    if any(g["evidence"] == "Gamma for later contracts" for g in gaps):
        reasons.append("later contracts missing from the gamma snapshot")
    if overview.get("status") != "ok":
        reasons.append("put/call and OI change evidence unavailable")
    pc = next((r for r in rows if r["id"] == "options/put_call_oi_ratio"), None)
    basis = (
        "No current gamma regime"
        if regime is None
        else f"{GAMMA_REGIME_LABELS.get(regime, regime)}: signed/gross ratio {fmt(front.get('signed_gex_ratio'))} on {front['contract']}"
        + (
            f"; flip proxy {fmt(front.get('gamma_flip_proxy'))} ({fmt(front.get('distance_to_gamma_flip_pct'), 1)}% from F)"
            if finite(front.get("gamma_flip_proxy"))
            else ""
        )
        + (
            f"; put/call OI {fmt(pc['current'])} ({pc['label']})"
            if pc and pc["current"] is not None
            else ""
        )
        + "."
    )
    return dimension(
        "options",
        regime=regime,
        regime_label=GAMMA_REGIME_LABELS.get(regime),
        direction="not_directional",
        confidence="low" if reasons else "medium",
        confidence_reasons=reasons,
        basis=basis,
        drivers=drivers,
        evidence=rows,
        changes=changes,
        missing=gaps,
        as_of=as_of,
        focus=focus,
        scenario=contracts.get("scenario") if front else None,
        scope="CL options on NYMEX futures: gamma regime/walls/flip proxy from the latest full-chain snapshot; put/call and OI changes on the focus monthly expiry",
        limitations=limitations,
    )


def vol_regime(pct):
    if pct is None:
        return None
    return (
        "extreme"
        if pct >= 95
        else "elevated"
        if pct >= 80
        else "suppressed"
        if pct <= 20
        else "normal"
    )


def skew_label(rr):
    if not finite(rr):
        return None
    points = RULES["volatility"]["skew_points"]
    return "put skew" if rr <= -points else "call skew" if rr >= points else "balanced"


def volatility_dimension(vol, ovx, as_of):
    """vol: published options/volatility payload; ovx: OVX daily points (benchmark fallback only)."""
    rules = RULES["volatility"]
    limit = rules["stale_after_days"]
    rows, changes, gaps, drivers, reasons = [], [], [], [], []
    metrics = (vol or {}).get("metrics") or {}
    overview = metrics.get("overview") or {}
    period = metrics.get("tradingDate")
    latest = (vol or {}).get("latest") or {}
    if metrics and (
        not period
        or period > as_of.isoformat()
        or not witnessed_by(latest.get("timestamp"), as_of)
    ):
        period, metrics, overview, latest = None, {}, {}, {}
        gaps.append(
            missing(
                "CL options volatility",
                "Volatility evidence is unavailable at the assessment cutoff",
            )
        )
    stamp = latest.get("timestamp")
    common = dict(
        source="CL options volatility",
        observed_at=stamp,
        input_key="volatility/cl",
        chart="/options/volatility",
        volatility_category=MARKET_OPTIONS_IV,
    )
    if not vol:
        gaps.append(missing("CL options volatility", "No published volatility metrics"))
    cm = (metrics.get("constantMaturity") or {}).get("atmIv") or {}
    atm = cm.get("value") if cm.get("status") == "ok" else None
    rows.append(
        observation(
            "volatility/atm_iv_30d",
            "30-day ATM implied volatility",
            atm,
            "vol %",
            period,
            as_of,
            limit,
            flags=cm.get("flags"),
            **common,
        )
    )
    windows = {w["id"]: w for w in (metrics.get("ivRank") or {}).get("windows") or []}
    window = next(
        (windows[k] for k in ("1y", "all") if windows.get(k, {}).get("status") == "ok"),
        None,
    )
    pct = window.get("percentile") if window else None
    rows.append(
        observation(
            "volatility/iv_percentile",
            "ATM IV percentile" + (f" ({window['label']})" if window else ""),
            pct,
            "percentile",
            period,
            as_of,
            limit,
            role="classification",
            label=vol_regime(pct),
            sample=window.get("observations") if window else None,
            **common,
        )
    )
    if window is not None and not rows[1]["eligible"]:
        gaps.append(
            missing(
                "CL IV percentile",
                f"Stale: {rows[1]['age_days']} days old (limit {limit})",
            )
        )
    if window is None:
        w = windows.get("1y") or {}
        gaps.append(
            missing(
                "CL IV percentile",
                f"{w.get('observations', 0)} daily values; {w.get('required', 200)} required (1-year window)",
            )
        )
    basis_source = "CL ATM IV"
    ovx_history = series_points(ovx or [], as_of)
    ovx_pct, ovx_n = trailing_percentile(
        ovx_history, 1826, rules["ovx_minimum_sessions"]
    )
    ovx_row = observation(
        "volatility/ovx",
        "OVX (USO options) benchmark",
        ovx_history[-1]["value"] if ovx_history else None,
        "index",
        ovx_history[-1]["date"] if ovx_history else None,
        as_of,
        rules["ovx_stale_after_days"],
        source="Cboe OVX",
        role="supporting" if rows[1]["eligible"] else "classification",
        percentile=ovx_pct,
        percentile_sample=ovx_n,
        label=vol_regime(ovx_pct),
        input_key="macro/OVXCLS",
        chart="/options/volatility",
        volatility_category=EXTERNAL_BENCHMARK,
        note="External benchmark from USO ETF options, not CL futures options; used for classification only when the CL percentile is unavailable.",
    )
    rows.append(ovx_row)
    regime_row = (
        rows[1]
        if rows[1]["eligible"]
        else ovx_row
        if ovx_row["eligible"] and ovx_pct is not None
        else None
    )
    if regime_row is ovx_row:
        basis_source = "OVX benchmark fallback"
        reasons.append(
            "classified from the OVX benchmark because the CL IV percentile is unavailable or stale"
        )
    elif regime_row is None and ovx_history and ovx_pct is None:
        gaps.append(
            missing(
                "OVX percentile",
                f"{ovx_n} sessions; {rules['ovx_minimum_sessions']} required",
            )
        )
    regime = (
        vol_regime(regime_row["percentile"] if regime_row is ovx_row else pct)
        if regime_row
        else None
    )
    if regime_row:
        drivers.append(regime_row["id"])
    spread = overview.get("ivRvSpread")
    rv = (overview.get("realized") or {}).get(
        f"rv{overview.get('rvReference', 20)}"
    ) or {}
    rows.append(
        observation(
            "volatility/iv_rv",
            f"IV − RV{overview.get('rvReference', 20)}",
            spread,
            "vol points",
            period,
            as_of,
            limit,
            label=None
            if not finite(spread)
            else "implied rich"
            if spread >= rules["iv_rv_rich_points"]
            else "implied cheap"
            if spread <= -rules["iv_rv_rich_points"]
            else "in line",
            realized=rv.get("value"),
            **common,
        )
    )
    if not finite(spread):
        gaps.append(
            missing(
                "IV − RV",
                f"Realized volatility {rv.get('status', 'unavailable')}: {rv.get('observations', 0)} settlements, {rv.get('required', '?')} required",
            )
        )
    skew = overview.get("skew") or {}
    rr = skew.get("riskReversal") if skew.get("status") == "ok" else None
    rows.append(
        observation(
            "volatility/risk_reversal",
            "25-delta risk reversal (separate directional evidence)",
            rr,
            "vol points",
            period,
            as_of,
            limit,
            role="directional_skew",
            label=skew_label(rr),
            butterfly=skew.get("butterfly"),
            note="RR = IV(25d call) − IV(25d put); negative = puts richer. Describes the relative price of protection, not expected direction.",
            **common,
        )
    )
    if rr is None:
        gaps.append(missing("Risk reversal", skew.get("status") or "unavailable"))
    contracts = sorted(
        (
            c
            for c in latest.get("contracts") or []
            if finite(c.get("atmVolatility")) and (c.get("dte") or 0) >= 7
        ),
        key=lambda c: c["rank"],
    )
    if len(contracts) >= 2:
        near, far = contracts[0], contracts[-1]
        slope = far["atmVolatility"] - near["atmVolatility"]
        rows.append(
            observation(
                "volatility/term_structure",
                f"ATM IV term structure ({far['contract']} − {near['contract']})",
                slope,
                "vol points",
                period,
                as_of,
                limit,
                label="front above deferred"
                if slope <= -rules["term_flat_points"]
                else "front below deferred"
                if slope >= rules["term_flat_points"]
                else "flat",
                near=near["atmVolatility"],
                far=far["atmVolatility"],
                note="Front-month crude IV usually exceeds deferred IV; a steep front premium indicates near-term event risk.",
                **common,
            )
        )
    else:
        gaps.append(
            missing(
                "IV term structure",
                "Fewer than two contracts with ≥7 DTE and an ATM IV",
            )
        )
    daily = [
        d
        for d in metrics.get("daily") or []
        if (d.get("tradingDate") or "9999") <= as_of.isoformat()
        and ("timestamp" not in d or witnessed_by(d["timestamp"], as_of))
    ]
    if (
        len(daily) >= 2
        and finite(daily[-1].get("atmIv30d"))
        and finite(daily[-2].get("atmIv30d"))
    ):
        delta = daily[-1]["atmIv30d"] - daily[-2]["atmIv30d"]
        if abs(delta) >= rules["important_iv_change_points"]:
            changes.append(
                dict(
                    evidence="volatility/atm_iv_30d",
                    change=delta,
                    text=f"30-day ATM IV {'rose' if delta > 0 else 'fell'} {fmt(abs(delta), 1)} vol points ({daily[-2]['tradingDate']} → {daily[-1]['tradingDate']})",
                )
            )
        prev_skew = skew_label(daily[-2].get("riskReversal"))
        curr_skew = skew_label(daily[-1].get("riskReversal"))
        if prev_skew is not None and curr_skew is not None and curr_skew != prev_skew:
            changes.append(
                dict(
                    evidence="volatility/risk_reversal",
                    text=f"Skew moved from {prev_skew} to {curr_skew}",
                )
            )
    else:
        gaps.append(
            missing("IV daily change", f"{len(daily)} daily values; two required")
        )
    if overview.get("quality") not in (None, "good"):
        reasons.append(f"focus-expiry quote quality is {overview.get('quality')}")
    if regime_row and regime_row["freshness"] != "fresh":
        reasons.append("stale volatility observation")
    regime_value = regime_row["current"] if regime_row else None
    basis = (
        "No eligible IV percentile"
        if regime is None
        else f"{regime.capitalize()} ({basis_source} percentile {fmt(regime_row['percentile'] if regime_row is ovx_row else pct, 0)}; level {fmt(regime_value if regime_row is ovx_row else atm, 1)})"
        + (f"; skew {skew_label(rr)} (RR {fmt(rr, 1)})" if rr is not None else "")
        + "."
    )
    return dimension(
        "volatility",
        regime=regime,
        regime_label=None if regime is None else regime.capitalize(),
        direction="not_directional",
        confidence="low" if reasons else "medium",
        confidence_reasons=reasons,
        basis=basis,
        drivers=drivers,
        evidence=rows,
        changes=changes,
        missing=gaps,
        as_of=as_of,
        skew=dict(
            label=skew_label(rr),
            risk_reversal=rr,
            note="Separate directional evidence; does not change the regime",
        ),
        scope="CL futures options (ATM IV, IV percentile, IV − RV, 25-delta skew, term structure); OVX as external benchmark",
        limitations=[
            "The regime describes how expensive volatility is versus its own history, not the direction of price.",
            "IV percentiles need a year of daily calculations; before then the OVX benchmark (USO options) is a labelled, lower-confidence fallback.",
            "Skew is reported separately: put or call richness reflects hedging demand, not a forecast.",
        ],
    )
