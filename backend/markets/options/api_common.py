"""Request plumbing shared by the options API routes (options/api.py, options/gamma_api.py)."""

from datetime import date
import math
import re

from .analytics import snapshots
from .analytics.service import COMPARISONS


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# Parameters ----------------------------------------------------------------------------------
class Params:
    """Query-string values (strings); empty values count as absent."""

    def __init__(self, raw):
        if not isinstance(raw, dict):
            raise ApiError(400, "parameters must be an object")
        self.raw = {
            str(k): str(v) for k, v in raw.items() if v is not None and str(v) != ""
        }

    def text(self, name, default=None, *, choices=None, pattern=None, required=False):
        value = self.raw.get(name, default)
        if value is None:
            if required:
                raise ApiError(400, f"{name} is required")
            return None
        if choices is not None and value not in choices:
            raise ApiError(400, f"{name} must be one of: {', '.join(choices)}")
        if pattern and not re.fullmatch(pattern, value):
            raise ApiError(400, f"invalid {name}: {value!r}")
        return value

    def day(self, name):
        value = self.text(name)
        if value is None:
            return None
        try:
            if len(value) != 10:
                raise ValueError
            return date.fromisoformat(value).isoformat()
        except ValueError:
            raise ApiError(400, f"{name} must be a date YYYY-MM-DD") from None

    def moment(self, name):
        value = self.text(name)
        try:
            return None if value is None else snapshots.utc_timestamp(value)
        except ValueError:
            raise ApiError(400, f"{name} must be an ISO datetime") from None

    def target(self, name, default=None, value=None):
        """A comparison: previous | 1w | 1m | YYYY-MM-DD (trading date) | ISO datetime (capture time)."""
        value = value if value is not None else self.text(name, default)
        if value is None or value in COMPARISONS:
            return value
        if len(value) == 10:
            try:
                return date.fromisoformat(value).isoformat()
            except ValueError:
                pass
        else:
            try:
                return snapshots.utc_timestamp(value)
            except ValueError:
                pass
        raise ApiError(
            400,
            f"{name} must be prior, previous, 1w, 1m, a date YYYY-MM-DD or an ISO datetime",
        )

    def items(self, name, default, choices=None):
        value = self.text(name)
        items = (
            default
            if value is None
            else [v.strip() for v in value.split(",") if v.strip()]
        )
        for item in items:
            if choices is not None and item not in choices:
                raise ApiError(
                    400, f"{name}: {item!r} is not one of {', '.join(choices)}"
                )
        return list(dict.fromkeys(items))

    def number(self, name, required=False):
        value = self.text(name, required=required)
        if value is None:
            return None
        try:
            number = float(value)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            raise ApiError(400, f"{name} must be a number")
        return number

    def integer(self, name, default, lo, hi):
        value = self.text(name)
        if value is None:
            return default
        if not re.fullmatch(r"-?\d+", value) or not lo <= int(value) <= hi:
            raise ApiError(400, f"{name} must be an integer between {lo} and {hi}")
        return int(value)

    def flag(self, name):
        return self.text(name, "0", choices=("0", "1", "true", "false")) in (
            "1",
            "true",
        )


def _in_range(rows, lo, hi):
    return [
        r
        for r in rows
        if (lo is None or r["strike"] >= lo) and (hi is None or r["strike"] <= hi)
    ]
