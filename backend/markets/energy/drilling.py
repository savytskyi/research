"""Coverage-aware analytical means; these are not BH's official monthly counts.

Holiday reports belong to the Friday reporting slot in their ISO week. This
assignment affects aggregation only: source observation/publication dates stay
unchanged. No imputation, zero filling, or calendar-day weighting is performed.
"""

from datetime import date, timedelta
from math import isfinite
from backend.markets.energy.time import shift


def weekly_months(points, *, today=None):
    today = today or date.today().isoformat()
    slots = {}
    for point in points:
        actual = date.fromisoformat(point["date"])
        friday = (actual + timedelta(days=4 - actual.weekday())).isoformat()
        slots.setdefault(friday, []).append(point)
    if not slots:
        return []
    start, end = min(slots)[:7] + "-01", max(slots)[:7] + "-01"
    result = []
    while start <= end:
        next_month = shift(start, "monthly")
        first = date.fromisoformat(start)
        friday = first + timedelta(days=(4 - first.weekday()) % 7)
        expected = []
        while friday.isoformat() < next_month:
            expected.append(friday.isoformat())
            friday += timedelta(days=7)
        groups = [slots.get(slot, []) for slot in expected]
        reports = [group[0] if len(group) == 1 else None for group in groups]
        issues = [
            slot
            for slot, group in zip(expected, groups)
            if len(group) > 1
            or any(date.fromisoformat(p["date"]).weekday() > 4 for p in group)
        ]
        valid = [
            p is not None
            and slot not in issues
            and isinstance(p.get("value"), (int, float))
            and isfinite(p["value"])
            for slot, p in zip(expected, reports)
        ]
        values = [p["value"] for p, ok in zip(reports, valid) if ok]
        prefix = 0
        for ok in valid:
            if not ok:
                break
            prefix += 1
        complete = all(valid) and next_month <= today
        result.append(
            dict(
                date=start,
                value=sum(values) / len(values) if values else None,
                status="complete" if complete else "partial",
                reported=len(values),
                expected=len(expected),
                reporting_dates=[p["date"] for group in groups for p in group],
                ambiguous_slots=issues,
                reporting_slots=expected,
                values=[p["value"] if ok else None for p, ok in zip(reports, valid)],
                prefix=prefix,
            )
        )
        start = next_month
    return result


def monthly_change(months, steps=1):
    """Full vs full, otherwise equal leading report counts; gaps fail closed."""
    if not months:
        return None
    current = months[-1]
    previous = next(
        (p for p in months if p["date"] == shift(current["date"], "monthly", -steps)),
        None,
    )
    if previous is None or current["ambiguous_slots"] or previous["ambiguous_slots"]:
        return None
    if current["status"] == previous["status"] == "complete":
        return dict(
            change=current["value"] - previous["value"],
            basis="complete months",
            reports=None,
        )
    # A missing interior observation is not month-to-date coverage.
    if (
        current["prefix"] != current["reported"]
        or previous["prefix"] != previous["reported"]
    ):
        return None
    count = min(current["prefix"], previous["prefix"])
    if not count:
        return None
    a, b = current["values"][:count], previous["values"][:count]
    return dict(
        change=(sum(a) - sum(b)) / count,
        basis="matched leading reporting weeks",
        reports=count,
    )
