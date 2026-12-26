"""Same-period forecast revisions, balance changes and source disagreements."""

from backend.collectors.opec.build import forecast_revisions

from backend.collectors.steo.units import WORLD_FLOWS, flow_points, demand_period
from backend.analytics.assessment.calculations import finite


def compare_revisions(current, previous, label):
    """Align definitions/periods, never subtract mismatched horizons."""
    old = {p["period"]: p for p in previous}
    rows = []
    for p in current:
        before = old.get(p["period"])
        if before is None:
            continue
        value = p.get("value")
        prior = before.get("value")
        rows.append(
            dict(
                series=label,
                period=p["period"],
                current=value,
                previous=prior,
                revision=value - prior if finite(value) and finite(prior) else None,
                current_status=p.get("status"),
                previous_status=before.get("status"),
            )
        )
    return rows


def _steo_flow(payload, code):
    return flow_points(
        payload.get("curves", {}).get(code, []),
        payload.get("series", {}).get(code, {}),
    )


def steo_analysis(current, previous, month):
    output = []
    exclusions = []

    current_flows = {code: _steo_flow(current, code) for code in WORLD_FLOWS}
    prior_flows = {code: _steo_flow(previous or {}, code) for code in WORLD_FLOWS}

    def compatible(code):
        a = current.get("series", {}).get(code, {})
        b = (previous or {}).get("series", {}).get(code, {})
        return bool(
            current_flows[code]
            and prior_flows[code]
            and a.get("definition")
            and a.get("definition") == b.get("definition")
        )

    for code, label in [
        ("papr_world", "World total liquids production"),
        ("patc_world", "World total liquids consumption"),
    ]:
        if not compatible(code):
            exclusions.append(
                dict(
                    series=code,
                    reason="Previous release absent or definition/unit differs; no revision calculated",
                )
            )
            continue
        rows = compare_revisions(
            current_flows[code],
            prior_flows[code],
            label,
        )
        output.extend([r for r in rows if r["period"] >= month])
    a, b = ({p["period"]: p for p in current_flows[code]} for code in WORLD_FLOWS)
    before_a, before_b = (
        {p["period"]: p for p in prior_flows[code]} for code in WORLD_FLOWS
    )
    balances = []
    for period in sorted(set(a) & set(b)):
        if period < month:
            continue
        x, y = a[period].get("value"), b[period].get("value")
        pa, pb = (
            before_a.get(period, {}).get("value"),
            before_b.get(period, {}).get("value"),
        )
        balance = x - y if finite(x) and finite(y) else None
        prior = (
            pa - pb
            if all(compatible(code) for code in WORLD_FLOWS)
            and finite(pa)
            and finite(pb)
            else None
        )
        balances.append(
            dict(
                period=period,
                supply=x,
                consumption=y,
                implied_balance=balance,
                previous_balance=prior,
                revision=balance - prior
                if balance is not None and prior is not None
                else None,
                direction="bullish"
                if balance is not None and balance <= -0.25
                else "bearish"
                if balance is not None and balance >= 0.25
                else "neutral",
                classification="modeled estimate/forecast, not an observed daily balance",
            )
        )
    return dict(
        revisions=output,
        balances=balances,
        exclusions=exclusions,
        method="Compare the identical definition and target month across preserved releases; supply minus consumption in mb/d. Forecast context is independent of observed-fundamental votes.",
    )


def opec_analysis(current, previous):
    rows = []
    for r in forecast_revisions(current, previous):
        if r.get("unit") != "mb/d":
            continue
        if r["region"] not in ("Total World", "World", "World total"):
            continue
        prior = r["previous"]
        value = r.get("value")
        rows.append(
            dict(
                definition=r["definition"],
                region=r["region"],
                period=r["period"],
                unit=r["unit"],
                current=value,
                previous=prior,
                revision=r["revision"],
                basis="previous preserved report"
                if prior is not None
                else "no eligible previous-month observation",
            )
        )
    production = [
        r
        for r in current.get("production", [])
        if r.get("basis") == "secondary"
        and r.get("unit") == "tb/d"
        and r.get("quantity") == "crude_production"
    ]
    by_country = {}
    for r in production:
        if (
            r["country"] not in by_country
            or r["period"] > by_country[r["country"]]["period"]
        ):
            by_country[r["country"]] = r
    return dict(
        revisions=rows,
        production_changes=[
            dict(
                country=r["country"],
                period=r["period"],
                current=r.get("value"),
                recent_change=r.get("change"),
                unit=r["unit"],
            )
            for r in by_country.values()
        ],
        method="Forecast revisions require identical definition/region/period/unit. Secondary-source crude production is separate from direct communications, capacity and targets.",
    )


def disagreements(steo, opec):
    """Demand forecasts only: definitions and units must be explicitly compatible.

    OPEC quarters are compared to the calendar-day weighted monthly mean of the same STEO
    quarter. Annual means require all twelve monthly values. No partial periods.
    """
    values = {p["period"]: p["value"] for p in _steo_flow(steo, "patc_world")}
    if (
        not values
        and steo.get("series", {}).get("patc_world", {}).get("unit") != "mb/d"
    ):
        return []
    rows = []
    for r in opec.get("forecasts", []):
        if (
            r.get("definition") != "world_oil_demand"
            or r.get("region") != "Total World"
            or r.get("unit") != "mb/d"
        ):
            continue
        period = r["period"]
        months, b = demand_period(values, period)
        if not months:
            continue
        a = r.get("value")
        rows.append(
            dict(
                period=period,
                opec=a,
                steo=b,
                difference=a - b if finite(a) and b is not None else None,
                unit="mb/d",
                explanation="World petroleum demand forecasts; source methodologies differ. Periods match exactly. Source freshness is applied separately; stale-source differences are historical context only.",
            )
        )
    return rows
