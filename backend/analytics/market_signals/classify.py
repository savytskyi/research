"""Direction, significance, impact, freshness, reliability and confidence rules.

Statistical significance (how unusual an observation is against its own history)
is kept separate from estimated market impact (how much it plausibly matters for
the oil balance). Directions are fundamental classifications of one metric with
an explicit rationale. They are not price forecasts, and an ambiguous relationship
is labelled unknown rather than guessed.
"""

from calendar import monthrange
from datetime import date
import math

from .stats import period_end, z_score_to_rarity

DIRECTIONS = ("bullish", "bearish", "mixed", "neutral", "unknown")
BASELINE_CONFIDENCE = {
    "consensus": 1.0,
    "modeled": 0.9,
    "seasonal": 0.85,
    "previous_period": 0.7,
}
DEFAULT_STALE_DAYS = {
    "daily": 10,
    "weekly": 21,
    "monthly": 120,
    "quarterly": 200,
    "annual": 550,
}


def anomaly(record, profile):
    """Primary anomaly z of the observation's change and the method that produced it."""
    seasonal = record["seasonal_change"]
    if profile.seasonal_change and seasonal.get("z") is not None:
        return seasonal["z"], "seasonal_change_z"
    changes = record["change_distribution"]
    if changes.get("robust_z") is not None:
        return changes["robust_z"], "robust_change_z"
    if changes.get("z") is not None:
        return changes["z"], "change_z"
    return None, None


def statistical(record, profile):
    z, method = anomaly(record, profile)
    change_score = z_score_to_rarity(z)
    level = record["level_distribution"]
    rarity = abs(level["percentile"] - 50) * 2 if level.get("available") else None
    parts = [
        s
        for s in (
            change_score,
            None if rarity is None else profile.rarity_weight * rarity,
        )
        if s is not None
    ]
    return dict(
        anomaly_z=z,
        anomaly_method=method,
        change_score=change_score,
        rarity_score=rarity,
        rarity_weight=profile.rarity_weight,
        score=max(parts) if parts else None,
    )


def fmt_number(value, signed=False):
    """User-facing number: thousands separators, no scientific notation (3 significant digits below 1)."""
    magnitude = abs(value)
    if magnitude >= 100:
        text = f"{value:,.0f}"
    elif magnitude >= 1:
        text = f"{value:,.2f}"
    elif magnitude < 1e-6:
        text = "0"
    else:
        text = f"{value:.{min(6, 2 - math.floor(math.log10(magnitude)))}f}".rstrip(
            "0"
        ).rstrip(".")
    return f"+{text}" if signed and value > 0 and text != "0" else text


def _signed(value, positive, negative):
    return positive if value > 0 else negative


def direction(record, profile, meta, market, scoring):
    """Fundamental direction for one metric. Returns direction, market, basis, rationale, strength_z."""
    neutral_z, directional_z = scoring["neutral_z"], scoring["directional_z"]
    change = (
        record["previous"].get("change")
        if record["previous"].get("available")
        else None
    )
    z, method = anomaly(record, profile)
    result = dict(
        market=market, basis="fundamental", strength_z=z, strength_method=method
    )
    rule = profile.direction

    def out(label, rationale, **extra):
        return dict(result, direction=label, rationale=rationale, **extra)

    if rule == "inventory":
        seasonal = record["seasonal_change"]
        if not seasonal.get("available"):
            return out(
                "unknown",
                "No same-season comparison for this change; raw inventory changes are "
                "seasonal and are not classified on their own.",
            )
        sz = seasonal.get("z")
        deviation = seasonal.get("deviation")
        if (
            deviation is None
            and seasonal.get("sample_mean") is not None
            and change is not None
        ):
            deviation = change - seasonal["sample_mean"]
        if sz is not None and abs(sz) < neutral_z:
            return out(
                "neutral",
                f"Change is within ±{neutral_z}σ of same-season changes in prior years.",
            )
        if deviation is None or deviation == 0:
            return out("neutral", "Change matches the seasonal norm.")
        label = _signed(deviation, "bearish", "bullish")
        noun = (
            "smaller draw / larger build"
            if deviation > 0
            else "larger draw / smaller build"
        )
        rationale = f"{noun.capitalize()} than the same-season norm (deviation {fmt_number(deviation, signed=True)} {meta['unit']})."
        level, seasonal_level = record["level_distribution"], record["seasonal_level"]
        if level.get("available") and seasonal_level.get("available"):
            high = seasonal_level["deviation"] > 0 and level["percentile"] >= 80
            low = seasonal_level["deviation"] < 0 and level["percentile"] <= 20
            if (label == "bullish" and high) or (label == "bearish" and low):
                return out(
                    "mixed",
                    rationale
                    + f" The level is still {'above' if high else 'below'} its 5-year "
                    f"seasonal average and at the {level['percentile']:.0f}th percentile of its window.",
                )
        if sz is None:
            return out(
                label,
                rationale + " No same-season dispersion sample; strength unmeasured.",
                confidence="low",
            )
        return out(label, rationale)
    if rule == "policy":
        return out(
            "unknown",
            "Strategic stock changes follow policy decisions (releases, purchases, exchanges); "
            "their market direction is ambiguous.",
        )
    if rule in ("supply", "demand", "rigs", "curve", "crack"):
        if rule == "rigs" and meta.get("product") != "crude":
            return out(
                "unknown",
                "Only the oil rig count is linked to oil supply; gas/total rigs are not classified.",
            )
        if z is None or change is None:
            return out(
                "unknown",
                "Insufficient history to judge whether the change is meaningful.",
            )
        if abs(z) < directional_z:
            return out(
                "neutral",
                f"Change is within ±{directional_z}σ of comparable historical changes.",
            )
        seasonal = record["seasonal_change"]
        seasonal_basis = rule == "demand" and seasonal.get("deviation") is not None
        signal = seasonal["deviation"] if seasonal_basis else change
        if rule == "supply":
            return out(
                _signed(signal, "bearish", "bullish"),
                f"{'Higher' if signal > 0 else 'Lower'} supply from this producer, all else equal, "
                f"{'loosens' if signal > 0 else 'tightens'} balances. Demand and other producers are not considered.",
            )
        if rule == "demand":
            basis = "the same-season norm" if seasonal_basis else "the previous period"
            return out(
                _signed(signal, "bullish", "bearish"),
                f"Consumption {'above' if signal > 0 else 'below'} {basis}; a demand proxy, not a full balance.",
            )
        if rule == "rigs":
            return out(
                _signed(signal, "bearish", "bullish"),
                "Oil rig additions point to higher future supply (months of lag); a weak, indirect signal.",
                confidence="low",
            )
        if rule == "curve":
            return out(
                _signed(signal, "bullish", "bearish"),
                f"Front-to-back spread {'widened' if signal > 0 else 'narrowed'}: "
                f"{'more backwardation (prompt tightening)' if signal > 0 else 'less backwardation / more contango (prompt loosening)'}.",
                basis="market_implied",
            )
        return out(
            _signed(signal, "bullish", "bearish"),
            f"Crack spread {'widened' if signal > 0 else 'narrowed'}: product prices "
            f"{'strengthened' if signal > 0 else 'weakened'} relative to crude. Classified for refined products only.",
            basis="market_implied",
        )
    if rule == "refining":
        if z is None:
            return out(
                "unknown",
                "Insufficient history to judge whether the change is meaningful.",
            )
        if abs(z) < directional_z:
            return out(
                "neutral",
                f"Change is within ±{directional_z}σ of comparable historical changes.",
            )
        return out(
            "mixed",
            "Refinery runs raise crude demand but add product supply; the net effect is ambiguous.",
        )
    if rule == "trade":
        return out(
            "unknown",
            "Trade flows relocate barrels between markets; one flow does not establish the "
            "direction of the global balance.",
        )
    if rule == "positioning":
        level = record["level_distribution"]
        state = None
        if level.get("available"):
            p = level["percentile"]
            state = (
                "extended_high"
                if p >= 90
                else "extended_low"
                if p <= 10
                else "within_range"
            )
        return out(
            "unknown",
            "Positioning describes speculative/commercial exposure, not physical fundamentals; "
            "extremes can mean momentum or crowding risk.",
            positioning_state=state,
        )
    if rule == "relative":
        return out(
            "unknown",
            "Location/quality differential: relative value between markets, no outright direction.",
        )
    if rule == "price":
        return out("unknown", "A price is the market outcome, not a fundamental input.")
    return out("unknown", "No direction rule for this metric.")


def freshness(meta, period, now, scoring):
    """Age of the observation's reference period against the series' staleness limit."""
    limit = meta.get("stale_after_days") or DEFAULT_STALE_DAYS[meta["frequency"]]
    end = period_end(period, meta["frequency"])
    today = now.date() if hasattr(now, "date") else now
    age = (today - end).days
    if age < -1:
        return dict(
            status="future",
            age_days=age,
            limit_days=limit,
            factor=0.0,
            period_end=end.isoformat(),
        )
    if age <= limit:
        factor = (
            1.0 if age <= limit / 2 else 1.0 - 0.4 * (age - limit / 2) / (limit / 2)
        )
        return dict(
            status="fresh",
            age_days=age,
            limit_days=limit,
            factor=round(factor, 4),
            period_end=end.isoformat(),
        )
    return dict(
        status="stale",
        age_days=age,
        limit_days=limit,
        factor=scoring["stale_freshness"],
        period_end=end.isoformat(),
    )


def reliability(meta, quality, revision_profile, record, rule):
    score, reasons = 1.0, []
    status = (quality or {}).get("status")
    if status == "error":
        score *= 0.5
        reasons.append("energy quality checks report an error for this series")
    elif status == "warning":
        score *= 0.85
        reasons.append("energy quality checks report warnings for this series")
    if rule.get("reliability"):
        score *= rule["reliability"]
        reasons.append(rule.get("reliability_note", "source-specific caveat"))
    if revision_profile and revision_profile.get("revised_share", 0) > 0.25:
        score *= 0.85
        reasons.append(
            f"{revision_profile['revised_share']:.0%} of recent periods were revised after first capture"
        )
    if not record["change_distribution"].get("available"):
        score *= 0.8
        reasons.append("change history too short for a dispersion estimate")
    if (meta.get("metadata") or {}).get("archival"):
        score *= 0.8
        reasons.append("archival series: no longer updated")
    return dict(score=round(score, 4), reasons=reasons or ["no reliability caveats"])


def impact(record, profile, meta, relevance, stat, scoring):
    """Estimated market impact: relevance x scale. Physical scale where units allow it."""
    full = scoring["flow_full_scale_kbd"]
    baseline = record.get("primary_baseline") or {}
    delta = baseline.get("deviation_native")
    unit = meta["unit"]
    method, scale, rate = None, None, None
    if profile.impact == "physical_flow" and unit == "kb/d" and delta is not None:
        rate, method = delta, "flow_deviation_kbd"
    elif (
        profile.impact == "physical_stock"
        and unit in ("kb", "mb")
        and delta is not None
    ):
        barrels = delta * (1000 if unit == "mb" else 1)
        d = date.fromisoformat(record["period"])
        days = {"weekly": 7, "daily": 1}.get(meta["frequency"]) or (
            monthrange(d.year, d.month)[1] if meta["frequency"] == "monthly" else None
        )
        if days:
            rate, method = barrels / days, "stock_deviation_as_kbd"
    if rate is not None:
        scale = min(1.0, abs(rate) / full)
    elif profile.impact == "positioning" and stat["score"] is not None:
        scale = (
            0.6 * (stat["rarity_score"] or 0) / 100
            + 0.4 * (stat["change_score"] or 0) / 100
        )
        method = "positioning_extremity"
    elif stat["score"] is not None:
        scale = stat["score"] / 100 * (1.0 if profile.impact == "market_move" else 0.5)
        method = (
            "market_move_rarity"
            if profile.impact == "market_move"
            else "statistical_proxy"
        )
    if scale is None:
        return dict(
            score=None,
            method=None,
            reason="no baseline deviation or statistic available",
        )
    return dict(
        score=round(100 * relevance * scale, 2),
        method=method,
        scale=round(scale, 4),
        rate_kbd=rate,
        full_scale_kbd=full if rate is not None else None,
        baseline_kind=baseline.get("kind"),
    )


def tier(score, fresh_status, scoring):
    if score is None:
        return "insufficient_data"
    tiers = scoring["tiers"]
    label = (
        "high"
        if score >= tiers["high"]
        else "medium"
        if score >= tiers["medium"]
        else "low"
        if score >= tiers["low"]
        else "noise"
    )
    # Stale observations stay visible but never rank above low.
    if fresh_status != "fresh" and label in ("high", "medium"):
        return "low"
    return label


def significance(stat_score, relevance, fresh, reliability_score):
    if stat_score is None:
        return None
    return round(
        stat_score * relevance * fresh["factor"] * (0.5 + 0.5 * reliability_score), 3
    )


def confidence(reliability_score, record, baseline_kind, direction_record):
    reasons = []
    history = 1.0 if record["change_distribution"].get("available") else 0.6
    if history < 1:
        reasons.append("no change-dispersion history")
    base = BASELINE_CONFIDENCE.get(baseline_kind, 0.5)
    reasons.append(f"primary baseline: {baseline_kind or 'none'}")
    if direction_record.get("confidence") == "low":
        base *= 0.8
        reasons.append("weak or unmeasured direction strength")
    value = round(reliability_score * history * base, 4)
    label = "high" if value >= 0.75 else "medium" if value >= 0.5 else "low"
    return dict(score=value, label=label, reasons=reasons)
