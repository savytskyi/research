"""One country vocabulary for every new adapter; never infer unknown codes."""

from functools import cache
import json
from backend.common.paths import ROOT


@cache
def countries():
    return json.loads((ROOT / "config/countries.json").read_text())["countries"]


@cache
def by_iso2():
    return {row["iso2"]: row for row in countries()}


@cache
def _lookup():
    return {
        key.casefold(): row
        for row in countries()
        for key in [row["iso2"], row["iso3"], row["display_name"], *row["aliases"]]
    }


def country(value):
    try:
        return _lookup()[value.strip().casefold()]
    except (KeyError, AttributeError):
        raise ValueError(
            f"Unmapped country: {value!r}; add an explicit canonical alias"
        ) from None
