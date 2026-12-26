"""Asian petroleum observation records and local evidence identity."""

import calendar
from datetime import date, datetime, timezone
import hashlib
import math

from backend.common import file_lock


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha(content):
    return hashlib.sha256(content).hexdigest()


def locked(root):
    return file_lock.locked(root, "asian_oil")


def row_key(r):
    return tuple(
        r[k]
        for k in ("source", "country", "product", "metric", "scope", "unit", "period")
    ) + (r.get("period_kind", "month"),)


def record(
    source,
    country,
    product,
    metric,
    period,
    value,
    original_unit,
    definition,
    *,
    scope=None,
    status="reported",
    **metadata,
):
    scale, unit = {
        "TMT": (1, "kt"),
        "Thousand Metric Tonnes": (1, "kt"),
        "MMT": (1, "Mt"),
        "million tons": (1, "Mt"),
        "kl": (1, "m3 oil"),
        "%": (1, "%"),
        "천Bbl": (1, "kb"),
    }[original_unit]
    if source == "PPAC" and original_unit == "MMT":
        scale, unit = 1000, "kt"
    if value is not None and (not math.isfinite(value) or value < 0):
        raise ValueError("Invalid petroleum quantity")
    year, month = map(int, period.split("-"))
    date(year, month, 1)
    if date(year, month, 1) > date.today():
        raise ValueError("Future observation")
    return dict(
        source=source,
        country=country,
        product=product,
        metric=metric,
        scope=scope or source.lower() + ":" + metric,
        unit=unit,
        title=f"{product.replace('_', ' ').title()} · {metric.replace('_', ' ')}",
        period=period,
        period_start=period + "-01",
        period_end=f"{period}-{calendar.monthrange(year, month)[1]}",
        value=None if value is None else value * scale,
        original_value=value,
        original_unit=original_unit,
        definition=definition,
        status=status,
        **metadata,
    )
