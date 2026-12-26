"""Parsing of hand-entered API inventory changes.

Every value is stored as a weekly change in million barrels, positive = build (stocks rose),
negative = draw. Accepted inputs (case-insensitive):

  "-5.267m"  "+9.0M"  "9.0 million"  "-1.2 mb"        million barrels
  "182k"  "-270 kb"  "4 thousand barrels"              thousand barrels
  "182,000 bbl"  "-270000 barrels"                     barrels
  "draw 1.2m"  "build of 0.5m"                         a word gives the sign; it must not contradict an explicit one
  "-5267" with units="thousand barrels"                bare numbers take the caller's units (CSV 'units' column)

The precision of the figure as written is kept ("9.0m" -> 0.1 mb, "-5.267m" -> 0.001 mb, "182k" -> 0.001 mb):
two sources agree when they differ by no more than half the coarser precision, so a rounded media figure
can confirm an exact one without forcing a choice between them.
"""

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import math
import re

UNITS = {
    "million barrels": 1.0,
    "thousand barrels": 1e-3,
    "barrels": 1e-6,
}
UNIT_WORDS = {
    "m": "million barrels",
    "mb": "million barrels",
    "mmbbl": "million barrels",
    "mln": "million barrels",
    "million": "million barrels",
    "million barrels": "million barrels",
    "mn": "million barrels",
    "k": "thousand barrels",
    "kb": "thousand barrels",
    "kbbl": "thousand barrels",
    "thousand": "thousand barrels",
    "thousand barrels": "thousand barrels",
    "thousands barrels": "thousand barrels",
    "bbl": "barrels",
    "barrels": "barrels",
    "barrel": "barrels",
}
# 'MBBL' is deliberately absent: EIA uses it for thousand barrels, many traders for million.
AMBIGUOUS = {"mbbl", "mbbls"}
UNIT_ALIASES = {
    "mb": "million barrels",
    "million barrels": "million barrels",
    "mmbbl": "million barrels",
    "kb": "thousand barrels",
    "thousand barrels": "thousand barrels",
    "kbbl": "thousand barrels",
    "bbl": "barrels",
    "barrels": "barrels",
}
SIGN_WORDS = {
    "draw": -1,
    "drawdown": -1,
    "decline": -1,
    "decrease": -1,
    "fall": -1,
    "fell": -1,
    "drop": -1,
    "build": 1,
    "increase": 1,
    "rise": 1,
    "rose": 1,
    "gain": 1,
}
# Largest plausible weekly change in million barrels (API record about +/-15.4 mb, 2023). A larger figure is
# almost always thousand barrels entered as millions.
PLAUSIBLE_MB = 50.0
VALUE = re.compile(
    r"^(?:(?P<word>[a-z]+)\s+(?:of\s+)?)?(?P<sign>[+-]?)\s*(?P<num>\d[\d,]*(?:\.\d*)?|\.\d+)\s*(?P<unit>[a-z][a-z ]*)?$"
)


class ParseError(ValueError):
    pass


def normalize_units(units):
    if units is None or str(units).strip() == "":
        return None
    key = str(units).strip().lower()
    if key in AMBIGUOUS:
        raise ParseError(
            f"{units!r} is ambiguous (thousand barrels at EIA, million elsewhere); write thousand barrels or million barrels"
        )
    if key not in UNIT_ALIASES:
        raise ParseError(
            f"unknown units {units!r} (use million barrels, thousand barrels or barrels)"
        )
    return UNIT_ALIASES[key]


def _precision(digits, multiplier):
    """Last written step of the figure, in million barrels. Trailing zeros of a whole number count as rounding
    only for plain barrels ("182,000 bbl" -> 1,000 bbl); "10m" means 10 million to the unit."""
    plain = digits.replace(",", "")
    if "." in plain:
        decimals = len(plain.split(".", 1)[1])
        step = Decimal(1).scaleb(-decimals)
    elif multiplier != UNITS["barrels"]:
        step = Decimal(1)
    else:
        stripped = plain.rstrip("0")
        zeros = len(plain) - len(stripped) if stripped else 0
        step = Decimal(1).scaleb(zeros)
    return float(step) * multiplier


def parse_change(raw, units=None):
    """(value in million barrels, precision in million barrels) of one hand-entered weekly change.

    ``units`` applies to a bare number; a suffix in the text wins. Without either, a bare number is refused:
    API publishes thousand barrels and media quote millions, so guessing would be silently wrong by 1000x.
    """
    if raw is None or isinstance(raw, bool):
        raise ParseError("a value is required")
    default = normalize_units(units)
    if isinstance(raw, (int, float)):
        if not math.isfinite(raw):
            raise ParseError("value must be finite")
        if default is None:
            raise ParseError(f"{raw!r} has no units; add m/k or give units")
        text = repr(float(raw)) if isinstance(raw, float) else str(raw)
        raw_text = text
    else:
        raw_text = str(raw)
    text = raw_text.strip().lower().replace("−", "-").replace("–", "-")
    if text == "":
        raise ParseError("a value is required")
    match = VALUE.match(text)
    if not match:
        raise ParseError(f"cannot read {raw_text!r} as an inventory change")
    word, sign, digits, unit = (
        match.group("word"),
        match.group("sign"),
        match.group("num"),
        (match.group("unit") or "").strip(),
    )
    if "," in digits and not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d*)?", digits):
        raise ParseError(f"misplaced thousands separator in {raw_text!r}")
    if unit:
        if unit in AMBIGUOUS:
            raise ParseError(
                f"{raw_text!r}: {unit!r} is ambiguous; write m (million) or k (thousand)"
            )
        if unit not in UNIT_WORDS:
            raise ParseError(f"unknown unit {unit!r} in {raw_text!r}")
        resolved = UNIT_WORDS[unit]
    elif default:
        resolved = default
    else:
        raise ParseError(f"{raw_text!r} has no units; write e.g. -1.2m or -1200k")
    direction = 1
    if word:
        if word not in SIGN_WORDS:
            raise ParseError(
                f"unknown word {word!r} in {raw_text!r} (use draw/build or a sign)"
            )
        direction = SIGN_WORDS[word]
        if (sign == "-" and direction > 0) or (sign == "+" and direction < 0):
            raise ParseError(
                f"{raw_text!r}: the word says {word} but the sign says {sign}"
            )
    elif sign == "-":
        direction = -1
    try:
        magnitude = Decimal(digits.replace(",", ""))
    except InvalidOperation:
        raise ParseError(f"cannot read {raw_text!r}") from None
    multiplier = UNITS[resolved]
    value = round(float(magnitude) * multiplier * direction, 9)
    if abs(value) > PLAUSIBLE_MB:
        raise ParseError(
            f"{raw_text!r} is {value:+,.3f} million barrels in one week, beyond any recorded change; "
            "is it thousand barrels?"
        )
    return (0.0 if value == 0 else value), round(_precision(digits, multiplier), 12)


def agree(a, b):
    """Two (value, precision) figures agree within half the coarser precision."""
    tolerance = max(a[1], b[1]) / 2 + 1e-9
    return abs(a[0] - b[0]) <= tolerance


def parse_week(text):
    """Reference week ending (a Friday) from YYYY-MM-DD."""
    try:
        day = date.fromisoformat(str(text).strip()[:10])
    except ValueError:
        raise ParseError(f"week_ending must be YYYY-MM-DD, got {text!r}") from None
    if day.weekday() != 4:
        raise ParseError(f"{day} is a {day:%A}; API weeks end on Friday")
    return day


def parse_instant(text, field):
    """UTC datetime from ISO text with an explicit offset (or Z); None for empty."""
    if text is None or str(text).strip() == "":
        return None
    try:
        value = datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ParseError(f"{field} must be an ISO timestamp, got {text!r}") from None
    if value.tzinfo is None:
        raise ParseError(
            f"{field} needs a UTC offset (e.g. 2026-11-10T16:30-05:00 or ...Z)"
        )
    return value.astimezone(timezone.utc)
