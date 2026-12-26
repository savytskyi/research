"""Unit conversion for event metrics and parsing of manually entered consensus values.

Stored values are always in the metric's configured units (config/events.json):
  million barrels    inventory changes   ("-1.8m", "-1.8", "-700k" -> -1.8 / -0.7)
  kb/d               flow levels         ("13450", "13.45m" -> 13450)
  percentage points  utilization change  ("+0.5", "0.5pp", "0.5%" -> 0.5)
"""

import math
import re

# Multiplier from a source unit to a metric unit.
CONVERSIONS = {
    ("MBBL", "million barrels"): 1e-3,  # EIA MBBL = thousand barrels
    ("MBBL/D", "kb/d"): 1.0,  # EIA MBBL/D = thousand barrels per day
    ("%", "percentage points"): 1.0,
    ("BCF", "Bcf"): 1.0,
}

# Suffix multipliers accepted per metric unit; a bare number is already in the metric unit.
# Note: in manual consensus entry "m"/"mb"/"mbbl"/"mmb"/"mmbbl" follow market shorthand for million barrels
# (whereas EIA source unit "MBBL" in CONVERSIONS above means thousand barrels).
SUFFIXES = {
    "million barrels": {
        "m": 1.0,
        "mb": 1.0,
        "mbbl": 1.0,
        "mmb": 1.0,
        "mmbbl": 1.0,
        "mln": 1.0,
        "k": 1e-3,
        "kb": 1e-3,
        "kbbl": 1e-3,
    },
    "kb/d": {
        "k": 1.0,
        "kb/d": 1.0,
        "kbd": 1.0,
        "m": 1e3,
        "mb/d": 1e3,
        "mbd": 1e3,
        "mmb/d": 1e3,
        "mmbd": 1e3,
    },
    "Bcf": {"bcf": 1.0},
    "percentage points": {"pp": 1.0, "%": 1.0, "pt": 1.0, "pts": 1.0},
}
NUMBER = re.compile(r"^([+-]?)\s*(\d[\d,]*(?:\.\d*)?|\.\d+)\s*([a-z/%]*)$")


def convert(value, source_unit, units):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return None
    try:
        factor = CONVERSIONS[(source_unit, units)]
    except KeyError:
        raise ValueError(f"No conversion from {source_unit} to {units}") from None
    return float(value) * factor


def parse_expectation(raw, units):
    """Parse one consensus entry into the metric's units. '' / None -> None (clears the entry)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("expected value must be a number")
    if isinstance(raw, (int, float)):
        if not math.isfinite(raw):
            raise ValueError("expected value must be finite")
        return float(raw)
    text = str(raw).strip().lower().replace("−", "-")
    if text == "":
        return None
    match = NUMBER.match(text)
    if not match:
        raise ValueError(f"cannot read {raw!r} as a number in {units}")
    sign, digits, suffix = match.groups()
    if "," in digits and not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d*)?", digits):
        raise ValueError(f"misplaced thousands separator in {raw!r}")
    if suffix and suffix not in SUFFIXES.get(units, {}):
        allowed = ", ".join(SUFFIXES.get(units, {})) or "none"
        raise ValueError(
            f"unit suffix {suffix!r} is not valid for {units} (allowed: {allowed})"
        )
    value = float(digits.replace(",", "")) * SUFFIXES.get(units, {}).get(suffix, 1.0)
    return round(-value if sign == "-" else value, 9)
