"""Verify committed collector bytes before reuse, normalization or presentation."""

from pathlib import Path
from functools import cache
import hashlib
import io
import json
import math
import pandas as pd
from backend.storage.path_io import read_data_bytes

from backend.markets.energy.countries import countries

PRIORITY = [
    "SAU",
    "RUS",
    "IRN",
    "IRQ",
    "ARE",
    "KWT",
    "VEN",
    "LBY",
    "KAZ",
    "BRA",
    "CAN",
    "NOR",
    "NGA",
    "GUY",
    "CHN",
    "USA",
]
REGIONS = {
    "WORL": "World",
    "AFRC": "Africa",
    "ASOC": "Asia & Oceania",
    "CSAM": "Central & South America",
    "EURA": "Eurasia",
    "EURO": "Europe",
    "MIDE": "Middle East",
    "NOAM": "North America",
}


@cache
def country_map():
    return {c["iso3"]: c["iso2"] for c in countries()}


# Request only explicitly mapped current countries. Historical states are not spliced.
PRODUCTS = {
    "57": ("crude_and_condensate", "Crude oil including lease condensate"),
    "58": ("ngl", "Natural gas plant liquids (NGPL)"),
    "53": ("total_liquids", "Total petroleum and other liquids"),
    "54": ("total_petroleum_products", "Refined petroleum products"),
}
KEY = ["countryRegionId", "productId", "activityId", "period"]
SERIES_KEY = KEY[:3]
NOTE = (
    "Crude includes lease condensate; standalone condensate and crude excluding condensate are unavailable. "
    "NGPL excludes lease condensate. Total liquids is a broader definition including other liquids and refinery gain; published negative total-liquids values can reflect processing losses and are retained. "
    "Annual rates are published annual averages, not sums of monthly rates. No source substitution or gap filling. "
    "Reporting delay is age since observation period end; historical publication timestamps are not supplied by this API."
)

DATASETS = {
    f"{frequency}_{metric}": (frequency, activity)
    for frequency in ("monthly", "annual")
    for metric, activity in (("production", "1"), ("consumption", "2"))
}


def validate(rows, frequency, activity):
    frame = pd.DataFrame(rows)
    required = set(KEY) | {
        "unit",
        "value",
        "countryRegionTypeId",
        "dataFlagId",
        "dataFlagDescription",
        "productName",
        "countryRegionName",
    }
    if frame.empty or not required.issubset(frame):
        raise ValueError("Empty or malformed EIA international response")
    for column in SERIES_KEY:
        frame[column] = frame[column].astype(str)
    if (
        not frame.activityId.eq(activity).all()
        or not frame.productId.isin(
            ["53", "57", "58"] if activity == "1" else ["54"]
        ).all()
    ):
        raise ValueError("Unexpected international product/activity")
    allowed = set(country_map()) | set(REGIONS)
    if not frame.countryRegionId.isin(allowed).all():
        raise ValueError("Unmapped international geography")
    names = {
        "53": "Total petroleum and other liquids",
        "54": "Refined petroleum products",
        "57": "Crude oil including lease condensate",
        "58": "NGPL",
    }
    if not frame.productName.eq(frame.productId.map(names)).all():
        raise ValueError("International product definition changed")
    expected_type = frame.countryRegionId.map(lambda c: "r" if c in REGIONS else "c")
    if (
        not frame.countryRegionTypeId.eq(expected_type).all()
        or not frame.unit.eq("TBPD").all()
    ):
        raise ValueError("Unexpected international geography type or units")
    pattern = r"\d{4}-\d{2}" if frequency == "monthly" else r"\d{4}"
    if not frame.period.astype(str).str.fullmatch(pattern).all():
        raise ValueError("Unexpected international frequency")
    pd.to_datetime(frame.period, errors="raise")
    if frame.duplicated(KEY).any():
        raise ValueError("Duplicate international observations")
    frame["source_value"] = frame.value
    frame["value"] = pd.to_numeric(frame.source_value, errors="coerce")
    missing = frame.source_value.isna() | frame.source_value.astype(str).isin(
        ["", "--", "NA", "null", "w", "ie"]
    )
    if (
        (frame.value.isna() & ~missing).any()
        or any(not math.isfinite(v) for v in frame.value.dropna())
        or (frame.value.lt(0) & ~frame.productId.eq("53")).any()
    ):
        raise ValueError(
            "Invalid international value: "
            + str(
                frame.loc[
                    (frame.value.isna() & ~missing) | frame.value.lt(0),
                    ["countryRegionId", "period", "source_value"],
                ]
                .head(8)
                .to_dict("records")
            )
        )
    flags = frame.dataFlagId.fillna("").astype(str).replace("nan", "")
    if not flags.isin(["", "1", "2", "3", "4", "5", "6", "10", "11"]).all():
        raise ValueError("Unknown international data flag")
    if (flags.isin(["1", "2", "3", "4", "6", "11"]) & frame.value.notna()).any():
        raise ValueError("Unavailable EIA flag carries a numeric value")
    frame["frequency"] = frequency
    return frame


def state(root):
    path = Path(root) / "state/eia_international.json"
    return json.loads(path.read_text()) if path.exists() else {}


def verify_content(content, name, manifest):
    if name not in DATASETS:
        raise ValueError("Unknown EIA international dataset: " + name)
    expected = manifest.get(name, {}).get("clean_sha256")
    if not expected:
        raise ValueError("Missing EIA international checksum: " + name)
    if hashlib.sha256(content).hexdigest() != expected:
        raise ValueError("EIA international clean checksum mismatch: " + name)
    frame = pd.read_csv(io.BytesIO(content), dtype=str, keep_default_na=False)
    validate(frame.to_dict("records"), *DATASETS[name])
    return frame


def verified_clean(root, name):
    content = read_data_bytes(
        Path(root) / "data/clean/eia_international" / f"{name}.csv"
    )
    return verify_content(content, name, state(root))
