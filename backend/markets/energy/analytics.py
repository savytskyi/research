"""Strict period matching and explicit source preference; never bridge gaps."""

from .time import shift, prior_year
from datetime import date

from backend.common.seasonal_dates import shift_year
from backend.common.stats import midpoint_percentile

# Retained archives of retired collectors never outrank a live series of the same definition.
RETIRED_SOURCES = frozenset({"FRED"})


def percentile_5y(points, frequency):
    minimum = {"daily": 1460, "weekly": 208, "monthly": 48}.get(frequency)
    valid = [p for p in points if p["value"] is not None]
    if minimum is None or not valid:
        return None
    last = valid[-1]
    end = date.fromisoformat(last["date"])
    cutoff = shift_year(end, 5).isoformat()
    values = [p["value"] for p in valid if cutoff <= p["date"] < last["date"]]
    if valid[0]["date"] > cutoff or len(values) < minimum:
        return None
    return midpoint_percentile(last["value"], values)


def summary(points, frequency, *, cot=False):
    if cot and frequency == "weekly":
        from backend.common.cot import START, final, week, weekly_rows

        if points and points[-1]["date"] >= START.isoformat():
            # Match prior weeks by calendar slot, retaining the actual date for display.
            slots = weekly_rows(points, live=True)
            result = summary(
                [dict(p, date=week(p["date"]).isoformat()) for p in slots], frequency
            )
            if result:
                latest = next(p for p in reversed(slots) if p["value"] is not None)
                result["latest_date"] = latest["date"]
                if not final(latest["date"]):
                    result.update(previous_change=None, previous_pct=None)
            return result
    values = {p["date"]: p["value"] for p in points}
    valid = [p for p in points if p["value"] is not None]
    if not valid:
        return None
    latest = valid[-1]
    date, value = latest["date"], latest["value"]
    previous = values.get(shift(date, frequency, -1))
    year = values.get(prior_year(date, frequency))
    seasonal = [values.get(prior_year(date, frequency, n)) for n in range(1, 6)]
    complete = all(v is not None for v in seasonal)
    average = sum(seasonal) / 5 if complete else None
    return dict(
        latest_date=date,
        latest_value=value,
        percentile_5y=percentile_5y(points, frequency),
        previous_change=value - previous if previous is not None else None,
        previous_pct=(value - previous) / abs(previous) * 100 if previous else None,
        yoy_pct=(value - year) / abs(year) * 100 if year else None,
        yoy_basis="52 weeks"
        if frequency == "weekly"
        else "same calendar period last year",
        seasonal_average=average,
        seasonal_min=min(seasonal) if complete else None,
        seasonal_max=max(seasonal) if complete else None,
        seasonal_difference=value - average if average is not None else None,
        seasonal_years=sum(v is not None for v in seasonal),
    )


def comparable_key(series):
    return tuple(
        series.get(k)
        for k in (
            "country",
            "region",
            "commodity",
            "product",
            "metric",
            "frequency",
            "unit",
            "origin_country",
            "destination_country",
            "facility",
            "scope",
        )
    )


def preferred_series(series):
    """Rank whole, definition-compatible series. Never splice observation sources."""
    groups = {}
    for item in series:
        groups.setdefault(comparable_key(item), []).append(item)
    return {
        min(
            items,
            key=lambda s: (
                s["source"] in RETIRED_SOURCES,
                s.get("priority", 100),
                s["source"],
                s["id"],
            ),
        )["id"]
        for items in groups.values()
    }


def derive_pair(left, right, operation):
    """Explicitly selected inputs only; matching geography/product/frequency/unit.

    Returns sparse points with input revision lineage. No automatic demand/crude
    balance: total liquids consumption and crude production are not interchangeable.
    """
    keys = (
        "country",
        "region",
        "commodity",
        "product",
        "frequency",
        "unit",
        "origin_country",
        "destination_country",
        "facility",
        "scope",
    )
    if any(left["meta"].get(k) != right["meta"].get(k) for k in keys):
        raise ValueError("Derived inputs have incompatible definitions")
    allowed = {
        "net_imports": ("imports", "exports"),
        "net_exports": ("exports", "imports"),
        "utilization": ("throughput", "capacity"),
        "production_consumption_ratio": ("production", "consumption"),
    }
    if (
        operation not in allowed
        or (left["meta"]["metric"], right["meta"]["metric"]) != allowed[operation]
    ):
        raise ValueError("Unsupported derivation or incorrect input metrics")
    other = {p["date"]: p for p in right["points"]}
    result = []
    for a in left["points"]:
        b = other.get(a["date"])
        if not b or a["value"] is None or b["value"] is None:
            continue
        if operation in ("net_imports", "net_exports"):
            value = a["value"] - b["value"]
        else:
            if b["value"] == 0:
                continue
            value = a["value"] / b["value"] * (100 if operation == "utilization" else 1)
        result.append(
            dict(
                date=a["date"],
                value=value,
                input_revisions=[a["revision_id"], b["revision_id"]],
            )
        )
    return result
