"""Classify the macro backdrop from prepared financial series."""

from backend.markets.macro_market.us_data import BOARD

from .market_state_evidence import (
    RULES,
    dimension,
    fmt,
    missing,
    observation,
    series_points,
    session_change,
    trailing_percentile,
)

MACRO = (
    (
        "usd",
        "DTWEXBGS",
        "broad_usd_index_daily",
        "Broad trade-weighted US dollar",
        "index",
    ),
    ("real_yield", "DFII10", "real_yield_10y_daily", "10-year TIPS real yield", "%"),
    ("vix", "VIXCLS", "vix_daily", "VIX", "index"),
    (
        "hy_spread",
        "BAMLH0A0HYM2",
        "hy_oas_daily",
        "US high-yield option-adjusted spread",
        "%",
    ),
    ("spx", "SP500", "sp500_daily", "S&P 500", "index"),
)


def macro_signal(key, current, change, change_pct, pct):
    rules = RULES["macro"]
    if key == "vix":
        return (
            "risk_off"
            if pct is not None and pct >= rules["vix_risk_off_percentile"]
            else "risk_on"
            if pct is not None and pct <= rules["vix_risk_on_percentile"]
            else "neutral"
            if pct is not None
            else None
        )
    if key == "hy_spread":
        if pct is None and change is None:
            return None
        if (pct is not None and pct >= rules["hy_risk_off_percentile"]) or (
            change is not None and change >= rules["hy_widening_pp"]
        ):
            return "risk_off"
        return (
            "risk_on"
            if pct is not None and pct <= rules["hy_risk_on_percentile"]
            else "neutral"
        )
    if key == "spx":
        return (
            None
            if change_pct is None
            else "risk_off"
            if change_pct <= rules["spx_risk_off_pct"]
            else "risk_on"
            if change_pct >= rules["spx_risk_on_pct"]
            else "neutral"
        )
    if key == "usd":
        return (
            None
            if change_pct is None
            else "tightening"
            if change_pct >= rules["usd_tightening_pct"]
            else "easing"
            if change_pct <= -rules["usd_tightening_pct"]
            else "stable"
        )
    if key == "real_yield":
        return (
            None
            if change is None
            else "tightening"
            if change >= rules["real_yield_tightening_pp"]
            else "easing"
            if change <= -rules["real_yield_tightening_pp"]
            else "stable"
        )


def macro_source(code):
    """The Board publishes the dollar and real-yield inputs; the others need an entitled source."""
    return BOARD if code in ("DTWEXBGS", "DFII10") else None


def macro_label(code):
    return (
        f"{BOARD} {code}"
        if macro_source(code)
        else f"{code} (entitled source required)"
    )


def macro_dimension(series, as_of):
    """series: {key: daily points} for the small fixed set in MACRO."""
    rules = RULES["macro"]
    rows, changes, gaps = [], [], []
    for key, series_id, _, title, unit in MACRO:
        history = series_points(series.get(key) or [], as_of)
        latest = history[-1] if history else None
        window = session_change(history, rules["change_sessions"])
        pct, n = trailing_percentile(
            history,
            rules["percentile_lookback_days"],
            rules["percentile_minimum_sessions"],
        )
        change = window["change"] if not window["gap"] else None
        change_pct = window.get("pct") if not window["gap"] else None
        signal = macro_signal(key, latest and latest["value"], change, change_pct, pct)
        axis = "financial_conditions" if key in ("usd", "real_yield") else "risk"
        row = observation(
            "macro/" + series_id,
            title,
            latest["value"] if latest else None,
            unit,
            latest["date"] if latest else None,
            as_of,
            rules["stale_after_days_by_series"].get(
                series_id, rules["stale_after_days"]
            ),
            source=macro_label(series_id),
            role="classification",
            label=signal,
            axis=axis,
            percentile=pct,
            percentile_sample=n,
            change_20d=change,
            change_20d_pct=change_pct,
            input_key="macro/" + series_id,
            chart="/energy/macro",
        )
        if signal is None and row["current"] is not None:
            row["eligible"] = False
            row["reason"] = "Change window or percentile sample unavailable"
        rows.append(row)
        if row["current"] is None:
            gaps.append(
                missing(
                    title,
                    f"{BOARD} {series_id}: no observation on or before the assessment date"
                    if macro_source(series_id)
                    else f"{series_id} requires an entitled source. FRED collection has ended.",
                )
            )
        elif row["freshness"] != "fresh":
            gaps.append(
                missing(
                    title,
                    f"Stale: {row['age_days']} days old (limit {row['stale_after_days']})",
                )
            )
        elif signal is None:
            gaps.append(
                missing(
                    title,
                    window.get("reason")
                    or f"{n} observations for the percentile; {rules['percentile_minimum_sessions']} required",
                )
            )
        if row["eligible"] and signal in (
            "risk_off",
            "risk_on",
            "tightening",
            "easing",
        ):
            changes.append(
                dict(
                    evidence=row["id"],
                    text=f"{title}: {signal.replace('_', '-')} ({fmt(latest['value'])} {unit}; 20-session change {fmt(change)}{'' if change_pct is None else f' / {fmt(change_pct, 1)}%'}"
                    f"{'' if pct is None else f'; percentile {pct:.0f}'})",
                )
            )
    risk = [r for r in rows if r["axis"] == "risk" and r["eligible"]]
    off, on = (
        sum(r["label"] == "risk_off" for r in risk),
        sum(r["label"] == "risk_on" for r in risk),
    )
    regime = (
        None
        if len(risk) < rules["minimum_risk_indicators"]
        else "mixed"
        if off and on
        else "risk_off"
        if off >= 2
        else "risk_on"
        if on >= 2
        else "neutral"
    )
    conditions_rows = [
        r for r in rows if r["axis"] == "financial_conditions" and r["eligible"]
    ]
    labels = {r["label"] for r in conditions_rows} - {"stable"}
    conditions = (
        None
        if not conditions_rows
        else "mixed"
        if labels == {"tightening", "easing"}
        else labels.pop()
        if labels
        else "stable"
    )
    drivers = [r["id"] for r in risk if r["label"] in ("risk_off", "risk_on")] + [
        r["id"] for r in conditions_rows if r["label"] in ("tightening", "easing")
    ]
    reasons = []
    if len(risk) < 3:
        reasons.append(f"{len(risk)}/3 risk indicators eligible")
    if regime == "mixed":
        reasons.append("risk indicators disagree")
    if conditions is None:
        reasons.append("dollar and real-yield evidence unavailable")
    label = {
        "risk_off": "Risk-off",
        "risk_on": "Risk-on",
        "mixed": "Mixed risk signals",
        "neutral": "Neutral",
    }.get(regime)
    basis = (
        "Fewer than two eligible risk indicators"
        if regime is None
        else f"{label}: "
        + ", ".join(f"{r['title']} {r['label'].replace('_', '-')}" for r in risk)
        + (f"; financial conditions {conditions}" if conditions else "")
        + "."
    )
    return dimension(
        "macro",
        regime=regime,
        regime_label=None
        if regime is None
        else label + (f" · conditions {conditions}" if conditions else ""),
        direction="not_directional",
        confidence="low" if reasons else "medium",
        confidence_reasons=reasons,
        basis=basis,
        drivers=drivers,
        evidence=rows,
        changes=changes,
        missing=gaps,
        as_of=as_of,
        financial_conditions=conditions,
        scope="Broad dollar, 10-year real yield, VIX, high-yield OAS and S&P 500",
        limitations=[
            "Macro is deliberately small context: no oil direction is inferred and it never changes fundamental votes.",
            "A stronger dollar or higher real yields are commonly cited headwinds for USD-priced crude; the relationship is not stable and carries no weight here.",
        ],
    )
