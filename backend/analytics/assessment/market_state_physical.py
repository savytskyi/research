"""Classify the futures curve and refined-product markets from prepared inputs."""

from datetime import date

from backend.analytics.assessment.calculations import (
    aggregate,
    finite,
    percentile,
)
from backend.markets.pricing.curve_regime import (
    CURVE_SPREADS,
    curve_regime,
    curve_structure,
)

from .market_state_evidence import (
    RULES,
    age_days,
    dimension,
    fmt,
    freshness_label,
    missing,
    observation,
    series_points,
    session_change,
    trailing_percentile,
    witnessed_by,
)


def curve_dimension(spreads, front, live, as_of):
    """spreads: {key: settlement points with legs/roll}; front: CL1 settlement points;
    live: {'trading_date', 'observed_at', 'prices': {rank: price}} from the canonical live curve or None."""
    rules = RULES["curve"]
    front_history = series_points(front or [], as_of)
    front_on = {p["date"][:10]: p["value"] for p in front_history}
    live_ok = bool(
        live
        and live.get("trading_date")
        and witnessed_by(live.get("observed_at"), as_of)
        and live["trading_date"] <= as_of.isoformat()
        and freshness_label(
            age_days(as_of, live["trading_date"]), rules["live_stale_after_days"]
        )
        == "fresh"
    )
    rows, structures, changes, gaps, drivers = [], {}, [], [], []
    for key, title, months in CURVE_SPREADS:
        history = series_points(spreads.get(key) or [], as_of)
        settle = history[-1] if history else None
        live_value = None
        if (
            live_ok
            and finite(live["prices"].get(1))
            and finite(live["prices"].get(months))
        ):
            live_value = live["prices"][1] - live["prices"][months]
        use_live = live_value is not None and (
            settle is None or live["trading_date"] > settle["date"][:10]
        )
        current = live_value if use_live else settle["value"] if settle else None
        period = (
            live["trading_date"]
            if use_live
            else settle["date"][:10]
            if settle
            else None
        )
        front_price = live["prices"].get(1) if use_live else front_on.get(period)
        structure, slope = curve_structure(current, months, front_price)
        rank, sample = trailing_percentile(
            history,
            rules["percentile_lookback_days"],
            rules["percentile_minimum_sessions"],
        )
        if (
            use_live and rank is not None
        ):  # rank the live value against the settlement sample
            end = date.fromisoformat(history[-1]["date"][:10])
            rank = percentile(
                current,
                [
                    p["value"]
                    for p in history
                    if (end - date.fromisoformat(p["date"][:10])).days
                    <= rules["percentile_lookback_days"]
                ],
                rules["percentile_minimum_sessions"],
            )
        windows = {
            label: session_change(history, n)
            for label, n in rules["change_sessions"].items()
        }
        row = observation(
            "curve/" + key,
            title,
            current,
            "USD/barrel",
            period,
            as_of,
            rules["live_stale_after_days"]
            if use_live
            else rules["settlement_stale_after_days"],
            source="IBKR listed contracts (live mid)"
            if use_live
            else "IBKR listed contracts (settlement)",
            role="classification",
            label=structure,
            direction="bullish"
            if structure == "backwardation"
            else "bearish"
            if structure == "contango"
            else "neutral",
            basis="live" if use_live else "settlement",
            slope_per_month=slope,
            front_price=front_price,
            settlement=settle["value"] if settle else None,
            settlement_date=settle["date"][:10] if settle else None,
            legs=settle.get("legs") if settle else None,
            observed_at=live.get("observed_at") if use_live else None,
            since_settlement=current - settle["value"] if use_live and settle else None,
            percentile=rank,
            percentile_sample=sample,
            percentile_basis=f"Settlements, trailing {rules['percentile_lookback_days']} days, minimum {rules['percentile_minimum_sessions']} sessions; midrank ties",
            changes=windows,
            input_key="pricing/contract_" + key,
            chart="/pricing?series=contract_" + key,
        )
        rows.append(row)
        if row["freshness"] == "fresh":
            structures[key] = structure
            drivers.append(row["id"])
        elif current is None:
            gaps.append(
                missing(
                    title, "No listed-contract value on or before the assessment date"
                )
            )
        else:
            gaps.append(
                missing(
                    title,
                    f"Stale: {row['age_days']} days old (limit {row['stale_after_days']})",
                )
            )
        if current is not None and rank is None:
            gaps.append(
                missing(
                    title + " percentile",
                    f"{sample} settlement sessions; {rules['percentile_minimum_sessions']} required",
                )
            )
        for label, w in windows.items():
            if not w["comparable"]:
                gaps.append(missing(f"{title} {label} change", w["reason"]))
            elif abs(w["change"]) >= rules["important_change_usd"][label]:
                changes.append(
                    dict(
                        evidence=row["id"],
                        window=label,
                        change=w["change"],
                        start=w["start"],
                        end=w["end"],
                        text=f"{title} {'rose' if w['change'] > 0 else 'fell'} {fmt(abs(w['change']))} USD/bbl over {label} ({w['start']} → {w['end']})",
                    )
                )
        w5 = windows["5D"]
        if w5["comparable"]:
            before, _ = curve_structure(
                history[-6]["value"], months, front_on.get(history[-6]["date"][:10])
            )
            if before and structure and before != structure:
                changes.append(
                    dict(
                        evidence=row["id"],
                        window="5D",
                        text=f"{title} moved from {before} to {structure} over 5 sessions",
                    )
                )
    grouped = {}
    for gap in gaps:
        title = next(
            (t for _, t, _ in CURVE_SPREADS if gap["evidence"].startswith(t)), None
        )
        key = (
            gap["evidence"][len(title) :] if title else gap["evidence"],
            gap["reason"],
        )
        grouped.setdefault(key, []).append(title)
    gaps = [
        missing(
            ", ".join(t for t in titles if t) + suffix if titles[0] else suffix, reason
        )
        for (suffix, reason), titles in grouped.items()
    ]
    if not live_ok:
        gaps.append(
            missing(
                "Live curve",
                "No current two-sided live curve for the assessment date; settlements used",
            )
        )
    regime = curve_regime(structures)
    # Steepening/flattening from the longest comparable spread over the configured window.
    trend, trend_basis = None, None
    for key in ("cl1_cl6", "cl1_cl3"):
        row = next(r for r in rows if r["id"] == "curve/" + key)
        w = row["changes"][rules["steepening_window"]]
        if w["comparable"] and row["freshness"] == "fresh":
            delta = w["change"]
            trend = (
                "toward_backwardation"
                if delta >= rules["steepening_threshold_usd"]
                else "toward_contango"
                if delta <= -rules["steepening_threshold_usd"]
                else "stable"
            )
            trend_basis = f"{row['title']} {rules['steepening_window']} change {fmt(delta)} USD/bbl"
            break
    if trend is None:
        gaps.append(
            missing(
                "Steepening / flattening",
                f"No comparable {rules['steepening_window']} change in CL1−CL6 or CL1−CL3",
            )
        )
    shape = (
        None
        if trend is None
        else "stable"
        if trend == "stable"
        else ("steepening" if trend == "toward_backwardation" else "flattening")
        if regime == "backwardation"
        else ("steepening" if trend == "toward_contango" else "flattening")
        if regime == "contango"
        else trend.replace("_", " ")
    )
    direction = (
        "bullish"
        if regime == "backwardation"
        else "bearish"
        if regime == "contango"
        else "neutral"
    )
    reasons = []
    if len(structures) < len(CURVE_SPREADS):
        reasons.append(f"{len(structures)}/{len(CURVE_SPREADS)} spreads fresh")
    if any(r["percentile"] is None for r in rows if r["current"] is not None):
        reasons.append(
            "spread percentiles unavailable: settlement history is shorter than the minimum"
        )
    if trend is None:
        reasons.append("no comparable steepening/flattening window")
    if regime == "mixed":
        reasons.append("spreads disagree on curve shape")
    labels = ", ".join(
        f"{r['title']} {fmt(r['current'])} ({r['label']}{', percentile ' + fmt(r['percentile'], 0) if r['percentile'] is not None else ''})"
        for r in rows
        if r["id"] in drivers
    )
    basis = (
        "Insufficient fresh spreads"
        if regime is None
        else f"{regime.capitalize()}: {labels}."
        + (f" Curve {shape} ({trend_basis})." if shape else "")
    )
    return dimension(
        "curve",
        regime=regime,
        regime_label=None
        if regime is None
        else (
            f"{regime.capitalize()}"
            + (f" · {shape}" if shape and shape != "stable" else "")
        ),
        direction=direction if regime else "neutral",
        confidence="low" if reasons else "medium",
        confidence_reasons=reasons,
        basis=basis,
        drivers=drivers,
        evidence=rows,
        changes=changes,
        missing=gaps,
        as_of=as_of,
        trend=trend,
        shape_change=shape,
        scope="NYMEX WTI listed contracts CL1−CL2, CL1−CL3 and CL1−CL6 (canonical IBKR curve; prior-session settlements and the live mid curve)",
        limitations=[
            "Curve shape is market-implied prompt tightness; it is not a price forecast.",
            "Spread changes across a contract roll compare different legs and are excluded from trend and change evidence.",
            "Archival EIA rank spreads are a different identity and are not mixed into listed-contract percentiles.",
        ],
    )


def choose_crack(listed, spot):
    """One crack vote per product: listed front-rank crack when eligible, else spot. The other is context."""
    candidates = [r for r in (listed, spot) if r is not None]
    chosen = (
        next((r for r in candidates if r["eligible"]), None)
        or next((r for r in candidates if r.get("current") is not None), None)
        or (candidates[0] if candidates else None)
    )
    for row in candidates:
        if row is not chosen:
            own = (
                row.get("reason")
                if row.get("current") is not None and not row.get("eligible")
                else None
            )
            row.update(
                role="context",
                eligible=False,
                direction="neutral",
                reason="Same product crack on another price basis: context only, one crack per product"
                + (f" (not eligible: {own})" if own else ""),
            )
    return chosen


def products_dimension(rows, as_of):
    """rows: calculate() rows tagged with family Gasoline/Distillate (votes) or Refining (context)."""
    rules = RULES["products"]
    assessed = aggregate(rows)
    regime = (
        None
        if assessed["confidence"] == "insufficient"
        else rules["regimes"].get(assessed["direction"])
        if assessed["direction"] != "neutral"
        else rules["regimes"][assessed["state"]]
    )
    eligible = [r for r in rows if r.get("eligible") and r.get("role") == "vote"]
    drivers = [r["id"] for r in eligible if r["direction"] != "neutral"]
    by_product = {
        family: rules["regimes"].get(vote, "balanced")
        if vote != "neutral"
        else (
            "mixed"
            if len(
                {
                    r["direction"]
                    for r in eligible
                    if r["family"] == family and r["direction"] != "neutral"
                }
            )
            > 1
            else "balanced"
        )
        for family, vote in assessed["family_votes"].items()
    }
    for family in rules["families"]:
        by_product.setdefault(family, "insufficient evidence")

    def explain(r):
        detail = (
            f"percentile {r['percentile']:.0f}"
            if r.get("percentile") is not None
            else f"{fmt(r.get('recent_pct'))}% change"
        )
        return f"{r['title']} {r['direction']} ({detail})"

    changes, gaps = [], []
    for r in rows:
        kind = (
            "crack"
            if r.get("rule") == "market"
            else "stocks"
            if r.get("rule") == "stocks"
            else "flow"
        )
        if r.get("trend_conflict"):
            changes.append(
                dict(
                    evidence=r["id"],
                    text=f"{r['title']}: recent change opposes its level signal",
                )
            )
        elif (
            r.get("rule") == "context"
            and finite(r.get("recent_change"))
            and abs(r["recent_change"]) >= rules["important_change_utilization_pp"]
        ):
            changes.append(
                dict(
                    evidence=r["id"],
                    change=r["recent_change"],
                    text=f"{r['title']} changed {fmt(r['recent_change'])} {'percentage points' if r['unit'] == '%' else r['unit']} (four-report means)",
                )
            )
        elif (
            r.get("rule") != "context"
            and finite(r.get("recent_pct"))
            and abs(r["recent_pct"]) >= rules["important_change_pct"][kind]
        ):
            changes.append(
                dict(
                    evidence=r["id"],
                    change=r["recent_pct"],
                    text=f"{r['title']} {'rose' if r['recent_pct'] > 0 else 'fell'} {fmt(abs(r['recent_pct']))}% versus the preceding window",
                )
            )
        if r.get("role") == "vote" and not r.get("eligible"):
            gaps.append(missing(r["title"], r.get("reason")))
        elif (
            r.get("rule") == "market"
            and r.get("role") == "context"
            and "not eligible" in (r.get("reason") or "")
        ):
            gaps.append(
                missing(
                    r["title"],
                    r["reason"].split("(not eligible: ", 1)[1].rstrip(")")
                    + "; the other price basis is used",
                )
            )
    for row in rows:
        row.setdefault("label", row.get("direction"))
    basis = (
        "Insufficient eligible product families"
        if regime is None
        else "; ".join(
            f"{family}: {by_product[family]}" for family in rules["families"]
        )
        + (
            ". Drivers: "
            + "; ".join(explain(r) for r in eligible if r["id"] in drivers)
            if drivers
            else ". No eligible observation crossed its threshold."
        )
    )
    reasons = []
    if assessed["completeness"] < 1:
        reasons.append(
            f"{assessed['eligible_families']}/{assessed['expected_families']} product families eligible"
        )
    for kind in sorted({c["kind"] for c in assessed["conflicts"]}):
        reasons.append(kind)
    excluded = sum(r.get("role") == "vote" and not r.get("eligible") for r in rows)
    if excluded:
        reasons.append(f"{excluded} voting observations excluded")
    return dimension(
        "products",
        regime=regime,
        regime_label=None if regime is None else regime.capitalize(),
        direction=assessed["direction"] if regime else "neutral",
        state=assessed["state"],
        confidence=assessed["confidence"],
        confidence_reasons=reasons,
        basis=basis,
        drivers=drivers,
        evidence=rows,
        changes=changes,
        missing=gaps,
        as_of=as_of,
        by_product=by_product,
        family_votes=assessed["family_votes"],
        conflicts=assessed["conflicts"],
        scope="US gasoline and distillate: front cracks, national stocks and product supplied; refinery utilization as context",
        limitations=[
            "Gasoline and distillate are separate families: a product crack, its stocks and its demand share one vote, so correlated observations cannot multiply a direction.",
            "These EIA observations also appear in the demand/inventories dimensions; products is a separate view and does not feed the overall fundamental direction.",
            "Cracks are gross price proxies: no operating cost, freight or quality adjustment. Refinery utilization is context because it raises product supply and crude demand at once.",
        ],
    )
