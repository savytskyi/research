"""Cross-country overview rankings: cohort rules and the exact-date YoY / trailing 5-year rank of a history.

Cohort rows are stored per generation (energy_overview_groups, energy/generation.py); ranks are computed from a
cohort's histories when read (energy/catalog.py overview_cohort)."""

from bisect import bisect_left, bisect_right, insort
from datetime import date

from .time import prior_year

METRICS = ("production", "consumption", "imports", "exports", "stocks", "rig_count")
COHORT_FIELDS = (
    "source",
    "commodity",
    "product",
    "metric",
    "frequency",
    "unit",
    "scope",
    "facility",
    "origin_country",
    "destination_country",
)
PERCENTILE_MINIMUM = {"monthly": 48, "weekly": 208, "daily": 1460}


def _cutoff(value):
    d = date.fromisoformat(value)
    try:
        return d.replace(year=d.year - 5)
    except ValueError:
        return date(d.year - 5, 2, 28)


def _rank_points(points, frequency):
    """Precompute the browser Overview's exact-date YoY and trailing 5Y rank."""
    values = {p["date"]: p["value"] for p in points}
    valid = [p for p in points if p["value"] is not None]
    result = {}
    window, ordered = [], []
    minimum = PERCENTILE_MINIMUM.get(frequency)
    first = date.fromisoformat(valid[0]["date"]) if valid else None
    for point in valid:
        value = point["value"]
        cutoff = _cutoff(point["date"])
        while window and date.fromisoformat(window[0][0]) < cutoff:
            _, old = window.pop(0)
            ordered.pop(bisect_left(ordered, old))
        percentile = None
        if minimum and first <= cutoff and len(window) >= minimum:
            below = bisect_left(ordered, value)
            equal = bisect_right(ordered, value) - below
            percentile = 100 * (below + equal / 2) / len(window)
        previous = values.get(prior_year(point["date"], frequency))
        growth = (
            100 * (value - previous) / abs(previous)
            if previous not in (None, 0)
            else None
        )
        result[point["date"]] = {
            "value": value,
            "growth": growth,
            "percentile": percentile,
            "revision_id": point["revision_id"],
        }
        window.append((point["date"], value))
        insort(ordered, value)
    return result
