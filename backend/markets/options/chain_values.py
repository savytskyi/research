"""Parse optional values at the provider boundary."""

from datetime import datetime
from decimal import Decimal, InvalidOperation


def tick_time(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except (ValueError, TypeError):
        return None


def decimal_value(value):
    try:
        result = Decimal(str(value))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None
