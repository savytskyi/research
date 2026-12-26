"""Shared helpers of the worker operations."""

from datetime import date, datetime, time as clock, timezone
from decimal import Decimal
from math import isfinite

from backend.common.paths import ROOT


MINUTE = 60_000
DAY = 1440 * MINUTE
MAX_CELL = 2_000


class Unavailable(RuntimeError):
    """The data is not installed, not collected or offline."""


def storage():
    from backend.storage import for_root

    return for_root(ROOT)


def plain(value):
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if isfinite(value) else None
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, datetime):
        return (value.astimezone(timezone.utc) if value.tzinfo else value).isoformat()
    if isinstance(value, (date, clock)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    text = str(value)
    return text if len(text) <= MAX_CELL else text[:MAX_CELL] + "…"


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def plain_json(value):
    if isinstance(value, dict):
        return {str(k): plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain_json(v) for v in value]
    return plain(value)
