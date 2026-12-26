"""STEO-specific interpretation of monthly petroleum flow inputs."""

import re
from calendar import monthrange
from datetime import date

from backend.markets.energy.units import UNITS, canonical_unit, convert

WORLD_FLOWS = ("papr_world", "patc_world")
# These are flow series. Inventory levels and prices retain their own units.
FLOW_CODE = re.compile(r"(?:papr_|patc|t3b_papr_|copr|copc_|cops_|t3_stchange_)")
BARREL_UNITS = {
    "million barrels per day": "mb/d",
    "thousand barrels per day": "kb/d",
    "barrels per day": "bbl/day",
    "million barrels per month": "mb/month",
    "thousand barrels per month": "kb/month",
    "barrels per month": "bbl/month",
    "million barrels": "million bbl",
    "thousand barrels": "thousand bbl",
    "barrels": "bbl",
    "mb/d": "mb/d",
    "kb/d": "kb/d",
    "bbl/d": "bbl/day",
    "bbl/day": "bbl/day",
    "mb/month": "mb/month",
    "kb/month": "kb/month",
    "bbl/month": "bbl/month",
}
MONTHLY_UNITS = {"mb/month": "mb", "kb/month": "kb", "bbl/month": "bbl"}
VOLUME_UNITS = {"million bbl": "mb", "thousand bbl": "kb"}


def flow_rate(value, meta, period, target="mb/d"):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", period):
        raise ValueError("STEO flow needs a YYYY-MM period")
    year, month = map(int, period.split("-"))
    date(year, month, 1)
    unit = meta.get("unit")
    if unit in MONTHLY_UNITS:
        unit = MONTHLY_UNITS[unit]
    else:
        unit = canonical_unit(VOLUME_UNITS.get(unit, unit))
        if UNITS[unit][0] == "liquid_volume" and meta.get("frequency") != "monthly":
            raise ValueError("STEO volume requires verified monthly flow metadata")
    days = None
    if UNITS[unit][0] == "liquid_volume":
        context = meta.get("context") or ""
        if re.search(
            r"end.of.period|stocks|inventories", context, re.I
        ) and not re.search(r"withdrawals", context, re.I):
            raise ValueError("STEO inventory levels cannot be interpreted as flows")
        days = monthrange(year, month)[1]
    return convert(value, unit, target, days=days).value


def flow_points(points, meta, target="mb/d", *, include_previous=False):
    """Withhold points whose input dimension, units or period cannot be verified."""
    rows = []
    for point in points:
        try:
            value = flow_rate(point["value"], meta, point["period"], target)
        except (ValueError, TypeError):
            continue
        if value is None:
            continue
        row = {**point, "value": value}
        if include_previous and point.get("previous") is not None:
            # Prepared revisions use the current point's units. Older pages
            # only established that contract for unconverted daily-rate inputs.
            previous = None
            if UNITS.get(meta.get("unit"), (None,))[0] == "liquid_rate":
                try:
                    previous = flow_rate(
                        point["previous"], meta, point["period"], target
                    )
                except (ValueError, TypeError):
                    pass
            row["previous"] = previous
        rows.append(row)
    return rows


def demand_period(values, period):
    """Calendar-day weighted rate for a complete MOMR year or quarter."""
    match = re.fullmatch(r"([0-9]{4})(?:-Q([1-4]))?", period)
    if not match:
        return [], None
    year, quarter = match.groups()
    end = int(quarter) * 3 if quarter else 12
    months = range(end - 2 if quarter else 1, end + 1)
    keys = [f"{year}-{m:02d}" for m in months]
    if any(values.get(k) is None for k in keys):
        return keys, None
    days = [monthrange(int(year), m)[1] for m in months]
    return keys, sum(values[k] * d for k, d in zip(keys, days, strict=True)) / sum(days)
