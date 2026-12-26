"""HS6 definitions, verified against official H3/H4/H5/H6 reference files."""

import math
import json
from functools import lru_cache
from backend.markets.energy.countries import country
from backend.common.paths import ROOT

PRODUCTS = {
    "270900": ("crude", "Crude petroleum"),
    "271012": ("light_oils", "Light oils and preparations (includes gasoline/naphtha)"),
    "271019": (
        "other_petroleum_oils",
        "Other petroleum oils (includes diesel/jet/fuel oil)",
    ),
    "271020": ("biodiesel_petroleum_blends", "Petroleum oils containing biodiesel"),
    "271112": ("propane", "Liquefied propane"),
    "271113": ("butane", "Liquefied butanes"),
    "271114": ("liquefied_olefins", "Liquefied ethylene/propylene/butylene/butadiene"),
    "271119": ("other_liquefied_gases", "Other liquefied petroleum gases"),
    "271311": ("petroleum_coke_uncalcined", "Petroleum coke, not calcined"),
    "271312": ("petroleum_coke_calcined", "Petroleum coke, calcined"),
    "271320": ("petroleum_bitumen", "Petroleum bitumen"),
    "271390": ("petroleum_residues", "Other petroleum residues"),
}
VERSIONS = {"H3": "HS 2007", "H4": "HS 2012", "H5": "HS 2017", "H6": "HS 2022"}
# HS 2007 2710 subheadings (271011 light oils, 271019 other) include the biodiesel blends that
# HS 2012 split out as 271020, so H3 periods carry only codes whose definition is unchanged.
VERSION_CODES = {
    "H3": tuple(c for c in PRODUCTS if c[:4] != "2710"),
    **{v: tuple(PRODUCTS) for v in ("H4", "H5", "H6")},
}


def product(code, classification):
    if classification not in VERSIONS or str(code) not in VERSION_CODES[classification]:
        raise ValueError(
            f"Unsupported petroleum classification/code: {classification}/{code}"
        )
    return PRODUCTS[str(code)]


def iso(value):
    return country(value)["iso2"]


def number(value):
    if value is None or value == "":
        return None
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError("Invalid nonnegative trade measure")
    return result


def row_key(row):
    return tuple(
        str(row.get(k))
        for k in (
            "period",
            "reporterCode",
            "classificationCode",
            "cmdCode",
            "flowCode",
            "partnerCode",
            "partner2Code",
            "customsCode",
            "motCode",
        )
    )


def deduplicate(rows):
    result = {}
    for row in rows:
        key = row_key(row)
        if key in result and result[key] != row:
            raise ValueError("Conflicting Comtrade duplicate")
        result[key] = row
    return list(result.values())


@lru_cache(maxsize=1)
def partner_reference():
    config = ROOT / "config"
    local = config / "comtrade_partners.local.json"
    path = local if local.exists() else config / "comtrade_partners.json"
    try:
        return json.loads(path.read_text())["partners"]
    except FileNotFoundError as error:
        raise ValueError(
            "Configure authorized partner codes in config/comtrade_partners.local.json"
        ) from error


def partner_country(code, native_iso):
    code = str(code)
    if code == "0":
        if str(native_iso).strip() != "W00":
            raise ValueError(f"Comtrade partner code/ISO mismatch for {code}")
        return None
    reference = partner_reference().get(code)
    if reference is None:
        raise ValueError(
            f"Unmapped Comtrade partner code {code}; refresh official reference"
        )
    if str(native_iso).strip() != reference["native_iso"]:
        raise ValueError(f"Comtrade partner code/ISO mismatch for {code}")
    return iso(reference["iso2"]) if reference["iso2"] else None
