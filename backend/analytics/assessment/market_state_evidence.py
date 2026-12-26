"""Shared market-state thresholds, observations and time-series utilities."""

import math
from datetime import date

from backend.analytics.assessment.calculations import (
    finite,
    percentile,
)
from backend.markets.pricing.curve_regime import (
    CURVE_RULES,
)

NAMES = ("curve", "products", "options", "volatility", "macro")


TITLES = dict(
    curve="Futures curve",
    products="Refined products",
    options="Options positioning",
    volatility="Volatility regime",
    macro="Macro backdrop",
)


RULES = dict(
    curve=CURVE_RULES,
    products=dict(
        families={
            "Gasoline": ["RB crack", "gasoline stocks", "gasoline supplied"],
            "Distillate": ["HO crack", "distillate stocks", "distillate supplied"],
        },
        crack_basis="listed front-rank crack when its percentile is available, else the NYH spot crack; never both",
        context=["refinery utilization"],
        important_change_pct={"crack": 10, "stocks": 3, "flow": 3},
        important_change_utilization_pp=2,
        regimes={
            "bullish": "tight",
            "bearish": "loose",
            "conflicting evidence": "mixed",
            "balanced / below thresholds": "balanced",
            "insufficient evidence": "insufficient evidence",
        },
    ),
    options=dict(
        stale_after_days=3,
        minimum_coverage=0.95,
        put_call_oi_put_heavy=1.2,
        put_call_oi_call_heavy=0.8,
        important_oi_change_pct=5,
        near_flip_pct=2,
        focus="first monthly option expiry with >= 7 days to "
        "expiry and a completed snapshot, in futures order",
        movers=["oi_increase", "oi_decrease", "volume_spike"],
    ),
    volatility=dict(
        stale_after_days=3,
        regime_percentiles={
            "suppressed": "<= 20",
            "normal": "20-80",
            "elevated": ">= 80",
            "extreme": ">= 95",
        },
        percentile_basis="30-day constant-maturity CL ATM IV, 1-year window (all-history window when the "
        "1-year sample is short); OVX trailing 1826-day percentile only as a labelled fallback",
        ovx_minimum_sessions=252,
        ovx_stale_after_days=7,
        iv_rv_rich_points=5,
        skew_points=2,
        term_flat_points=2,
        important_iv_change_points=3,
    ),
    macro=dict(
        stale_after_days=7,
        stale_after_days_by_series={"DTWEXBGS": 14},  # released weekly with a lag
        change_sessions=20,
        percentile_lookback_days=1826,
        percentile_minimum_sessions=252,
        vix_risk_off_percentile=80,
        vix_risk_on_percentile=20,
        hy_risk_off_percentile=80,
        hy_risk_on_percentile=20,
        hy_widening_pp=0.50,
        spx_risk_off_pct=-5,
        spx_risk_on_pct=3,
        usd_tightening_pct=2,
        real_yield_tightening_pp=0.25,
        minimum_risk_indicators=2,
    ),
)


def age_days(as_of, period):
    return None if not period else (as_of - date.fromisoformat(str(period)[:10])).days


def freshness_label(age, limit):
    return (
        "missing"
        if age is None
        else "future"
        if age < 0
        else "stale"
        if age > limit
        else "fresh"
    )


def observation(
    id,
    title,
    value,
    unit,
    period,
    as_of,
    stale_after,
    *,
    source,
    role="supporting",
    label=None,
    direction="neutral",
    reason=None,
    **extra,
):
    """One explainable observation. Missing values are explicit, never zero."""
    usable = finite(value)
    age = age_days(as_of, period) if usable else None
    status = freshness_label(age, stale_after)
    return dict(
        id=id,
        title=title,
        source=source,
        current=value if usable else None,
        unit=unit,
        period=str(period)[:10] if period and usable else None,
        age_days=age,
        stale_after_days=stale_after,
        freshness=status,
        role=role,
        label=label,
        direction=direction,
        eligible=status == "fresh" and role == "classification",
        reason=reason
        or (
            "Unavailable"
            if not usable
            else "Stale: excluded from classification"
            if status != "fresh" and role == "classification"
            else "Rule applied"
        ),
        **extra,
    )


def freshness_summary(rows, as_of):
    used = [r for r in rows if r.get("role") in ("classification", "vote")] or rows
    periods = sorted(r["period"] for r in used if r.get("period"))
    statuses = {r.get("freshness") for r in used if r.get("period")}
    status = (
        "missing"
        if not periods
        else "fresh"
        if statuses == {"fresh"} and len(periods) == len(used)
        else "stale"
        if "fresh" not in statuses
        else "partial"
    )
    stamps = sorted(
        r["observed_at"] for r in used if r.get("observed_at") and r.get("period")
    )  # only rows with a value
    return dict(
        as_of=as_of.isoformat(),
        status=status,
        latest_observation=periods[-1] if periods else None,
        oldest_classification_observation=periods[0] if periods else None,
        latest_timestamp=stamps[-1] if stamps else None,
        age_days=age_days(as_of, periods[-1]) if periods else None,
    )


def dimension(
    name,
    *,
    regime,
    regime_label,
    direction,
    confidence,
    confidence_reasons,
    basis,
    drivers,
    evidence,
    changes,
    missing,
    as_of,
    scope,
    limitations,
    state=None,
    **extra,
):
    state = state or (
        "insufficient evidence"
        if regime is None
        else "descriptive regime"
        if direction == "not_directional"
        else "directional evidence"
        if direction in ("bullish", "bearish")
        else "balanced / below thresholds"
    )
    return dict(
        name=name,
        title=TITLES[name],
        kind="market_state",
        regime=regime,
        regime_label=regime_label or "Insufficient evidence",
        direction=direction,
        state=state,
        confidence="insufficient" if regime is None else confidence,
        confidence_reasons=confidence_reasons,
        basis=basis,
        drivers=drivers,
        evidence=evidence,
        important_changes=changes,
        missing_evidence=missing,
        freshness=freshness_summary(evidence, as_of),
        coverage_scope=scope,
        limitations=limitations,
        family_votes=extra.pop("family_votes", {}),
        conflicts=extra.pop("conflicts", []),
        **extra,
    )


def missing(item, reason):
    return dict(evidence=item, reason=reason)


def fmt(value, digits=2):
    return "n/a" if not finite(value) else f"{value:,.{digits}f}"


def clean(value):
    """JSON-safe copy: non-finite floats become null (frozen objects reject NaN)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def witnessed_by(stamp, as_of):
    """Assessment days end in UTC. Never compare a timestamp by its local date prefix."""
    from backend.markets.energy.pit import timestamp

    try:
        return bool(stamp) and timestamp(stamp).date() <= as_of
    except (AttributeError, TypeError, ValueError):
        return False


def series_points(points, as_of):
    return sorted(
        (
            p
            for p in points
            if finite(p.get("value"))
            and p["date"][:10] <= as_of.isoformat()
            and all(
                witnessed_by(p[k], as_of)
                for k in ("observed_at", "captured_at", "available_at", "first_seen_at")
                if k in p
            )
        ),
        key=lambda p: p["date"],
    )


def session_change(history, sessions):
    """Change between the latest observation and the one ``sessions`` observations earlier."""
    if len(history) <= sessions:
        return dict(
            change=None,
            pct=None,
            sessions=sessions,
            comparable=False,
            crosses_roll=False,
            gap=False,
            reason=f"{len(history)} observations; {sessions + 1} required",
        )
    a, b = history[-1 - sessions], history[-1]
    span = (
        date.fromisoformat(b["date"][:10]) - date.fromisoformat(a["date"][:10])
    ).days
    gap = span > math.ceil(sessions * 7 / 5) + 4
    roll = any(p.get("roll") for p in history[-sessions:]) or (
        a.get("legs") and b.get("legs") and a["legs"] != b["legs"]
    )
    reason = (
        "Observation gap: sessions are not consecutive"
        if gap
        else "Crosses a contract roll: legs differ, not like-for-like"
        if roll
        else None
    )
    return dict(
        change=b["value"] - a["value"],
        pct=100 * (b["value"] - a["value"]) / abs(a["value"]) if a["value"] else None,
        sessions=sessions,
        start=a["date"][:10],
        end=b["date"][:10],
        crosses_roll=bool(roll),
        gap=gap,
        comparable=not gap and not roll,
        reason=reason,
    )


def trailing_percentile(history, lookback_days, minimum):
    if not history:
        return None, 0
    end = date.fromisoformat(history[-1]["date"][:10])
    sample = [
        p["value"]
        for p in history
        if (end - date.fromisoformat(p["date"][:10])).days <= lookback_days
    ]
    return percentile(history[-1]["value"], sample, minimum), len(sample)
