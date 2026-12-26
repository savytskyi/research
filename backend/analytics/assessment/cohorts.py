"""Matched geography cohorts with invariant members and native units."""

import calendar
from datetime import date
from backend.analytics.assessment.audit import period_end, previous_period
from backend.analytics.assessment.calculations import finite


def daily_rate(points, unit, metric, frequency):
    """Month quantities become native-unit/day rates; never assume oil density."""
    if (
        frequency != "monthly"
        or metric
        not in ("production", "consumption", "imports", "exports", "throughput")
        or unit not in ("kt", "Mt", "tonnes", "kg", "m3", "m3 oil", "kb")
    ):
        return points, unit, None
    values = [
        dict(
            p,
            value=p["value"]
            / calendar.monthrange(int(p["date"][:4]), int(p["date"][5:7]))[1]
            if finite(p.get("value"))
            else None,
        )
        for p in points
    ]
    return (
        values,
        unit + "/day",
        "Monthly native quantity / actual days in that month; no mass-to-barrel or density conversion.",
    )


def matched_cohort(members, as_of, minimum_coverage=0.75):
    """Select newest observed period; match current/prior reporters once.

    No search backward for a more convenient directional month. Exactly the
    same reporters are required in every historical summed point. Others remain
    explicit missing members and reduce coverage. No changing-country sums.
    """
    if not members:
        return dict(
            points=[],
            member_ids=[],
            expected_members=0,
            matched_members=0,
            coverage=0,
            period=None,
            excluded=[],
            definition="No members",
        )
    signature = {
        (m["meta"]["metric"], m["meta"]["product"], m["meta"]["frequency"], m["unit"])
        for m in members
    }
    if len(signature) != 1:
        raise ValueError("Cohort definitions or units differ")
    countries = [m["meta"].get("country") for m in members]
    if any(c is None for c in countries) or len(countries) != len(set(countries)):
        raise ValueError(
            "A cohort requires one non-overlapping national series per country"
        )
    frequency = members[0]["meta"]["frequency"]
    maps = {
        m["meta"]["id"]: {
            p["date"]: p
            for p in m["points"]
            if period_end(p["date"], frequency) <= as_of
        }
        for m in members
    }
    periods = sorted({d for values in maps.values() for d in values})
    latest = periods[-1] if periods else None
    previous = (
        previous_period(date.fromisoformat(latest), frequency).isoformat()
        if latest
        else None
    )
    included = [
        m
        for m in members
        if latest
        and all(
            finite(maps[m["meta"]["id"]].get(d, {}).get("value"))
            for d in (latest, previous)
        )
    ]
    ids = [m["meta"]["id"] for m in included]
    expected = len(members)
    coverage = len(ids) / expected
    points = []
    for d in periods:
        values = [maps[sid].get(d, {}).get("value") for sid in ids]
        value = sum(values) if values and all(finite(v) for v in values) else None
        points.append(dict(date=d, value=value))
    return dict(
        points=points,
        member_ids=ids,
        expected_members=expected,
        matched_members=len(ids),
        coverage=coverage,
        period=latest,
        minimum_coverage=minimum_coverage,
        coverage_sufficient=coverage >= minimum_coverage,
        countries=[m["meta"]["country"] for m in included],
        excluded=[
            dict(
                id=m["meta"]["id"],
                country=m["meta"]["country"],
                reason="Missing current or preceding period",
            )
            for m in members
            if m["meta"]["id"] not in ids
        ],
        definition=(
            "Fixed matched reporters at latest completed observed period; every historical total uses "
            "exactly those reporters. Missing components produce null totals. No regional aggregates, "
            "estimates, price data, density conversions or changing-membership sums."
        ),
    )
