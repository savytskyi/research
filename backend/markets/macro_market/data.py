"""Normalize reviewed macro series from original publishers."""

import csv
import json
import math
from io import StringIO

from backend.markets.energy.models import Observation, Series
from backend.markets.energy.time import period
from backend.markets.macro_market import liquidity, publisher_series

ECB = "https://data-api.ecb.europa.eu/service/data/"
BIS = "https://stats.bis.org/api/v1/data/BIS,WS_CBPOL,1.0/"
BIS_COUNTRIES = (
    "US XM CN JP GB CA AU CH IN KR BR MX ZA NZ SE NO DK PL ID CL CO HU CZ IL".split()
)
CURVE_PREFIX = "B.U2.EUR.4F.G_N_C.SV_C_YM."
TENORS = ("3M", "2Y", "5Y", "10Y", "30Y")
CURVE_KEYS = tuple(f"YC.{CURVE_PREFIX}SR_{tenor}" for tenor in TENORS)
SURVEY_KEY = "SPF.Q.U2.HICP.POINT.LT.Q.AVG"

# Dataset name, provider, API endpoint, observation frequency.
DATASETS = {
    "policy_rates": ("BIS", BIS + "M." + "+".join(BIS_COUNTRIES), "monthly"),
    "euro_yield_curve": (
        "ECB",
        ECB + "YC/" + CURVE_PREFIX + "+".join(f"SR_{t}" for t in TENORS),
        "daily",
    ),
    "euro_inflation_expectations": (
        "ECB",
        ECB + "SPF/" + SURVEY_KEY.removeprefix("SPF."),
        "quarterly",
    ),
    **liquidity.DATASETS,
    **publisher_series.DATASETS,
}


def parse(dataset, content):
    provider, _, frequency = DATASETS[dataset]
    grouped = {}
    records = csv.DictReader(StringIO(content.decode("utf-8-sig")))
    from_publisher = dataset in publisher_series.DATASETS
    for row in records:
        native_period = row["TIME_PERIOD"]
        label = native_period
        if frequency == "weekly":
            label = liquidity.weekly_period(native_period)
        elif provider == "IMF":
            label = native_period.replace("-M", "-")
        date = period(label, frequency)
        value = float(row["OBS_VALUE"]) if row["OBS_VALUE"] else None
        if value is not None and not math.isfinite(value):
            raise ValueError(f"Non-finite {provider} observation")
        if from_publisher:
            binding = publisher_series.definition(dataset, row)
            if binding is None:
                continue
            key, meta, scale = binding
            if value is not None:
                value /= scale
        elif dataset in liquidity.DATASETS:
            key, meta = liquidity.definition(dataset, row)
        elif provider == "BIS":
            key = row["REF_AREA"]
            if (row["FREQ"], row["UNIT_MEASURE"], row["UNIT_MULT"]) != (
                "M",
                "368",
                "0",
            ) or key not in BIS_COUNTRIES:
                raise ValueError("Unexpected BIS policy rate key or unit")
            meta = {
                "title": "Central bank policy rate, month end",
                "native_unit": row["UNIT_MEASURE"],
                "native_key": f"WS_CBPOL/M.{key}",
                "source_organization": row["SOURCE_REF"],
                "definition": row["COMPILATION"],
                "source_url": f"https://data.bis.org/topics/CBPOL/BIS,WS_CBPOL,1.0/M.{key}",
            }
        else:
            key = row["KEY"]
            expected = CURVE_KEYS if dataset == "euro_yield_curve" else (SURVEY_KEY,)
            if key not in expected or (row["UNIT"], row["UNIT_MULT"]) != ("PCPA", "0"):
                raise ValueError("Unexpected ECB series key or unit")
            tenor = key.rsplit("_", 1)[-1]
            title = (
                f"Euro area nominal spot yield · {tenor}"
                if dataset == "euro_yield_curve"
                else "Euro area longer-term inflation expectations (ECB survey)"
            )
            meta = {
                "title": title,
                "native_key": key,
                "native_unit": row["UNIT"],
                "source_organization": "European Central Bank",
                "definition": row["TITLE_COMPL"],
                "source_url": f"https://data.ecb.europa.eu/data/datasets/{key.split('.')[0]}/{key}",
            }
        entry = grouped.setdefault(key, {"meta": meta, "points": {}})
        if (dataset in liquidity.DATASETS or from_publisher) and entry["meta"] != meta:
            raise ValueError(f"Inconsistent {provider} metadata for {key}")
        if date in entry["points"]:
            raise ValueError(f"Duplicate {provider} observation for {key} on {date}")
        entry["points"][date] = {
            "value": value,
            "status": row.get("OBS_STATUS"),
            "pre_break": row.get("OBS_PRE_BREAK"),
            "native_period": row["TIME_PERIOD"],
        }
    if from_publisher:
        numeric = {
            key
            for key, entry in grouped.items()
            if any(point["value"] is not None for point in entry["points"].values())
        }
        missing = publisher_series.BINDINGS[dataset].keys() - numeric
        if missing:
            raise ValueError(f"Missing publisher series: {', '.join(sorted(missing))}")
    return grouped


def load(content):
    snapshot = json.loads(content)
    dataset = snapshot["dataset"]
    provider, _, frequency = DATASETS[dataset]
    for key, entry in sorted(snapshot["series"].items()):
        if not any(point["value"] is not None for point in entry["points"].values()):
            continue
        meta = entry["meta"]
        if dataset in liquidity.DATASETS or dataset in publisher_series.DATASETS:
            code, country, region, metric, unit = (
                meta[name] for name in ("code", "country", "region", "metric", "unit")
            )
        else:
            country = key if provider == "BIS" and key != "XM" else None
            code = "WS_CBPOL" if provider == "BIS" else key
            metric = "inflation" if dataset == "euro_inflation_expectations" else "rate"
            region, unit = ("Euro area" if country is None else None), "%"
        yield (
            Series(
                provider,
                code,
                country,
                "metals" if code == "PCOPPUSDM" else "economy",
                "economy",
                metric,
                frequency,
                unit,
                meta["title"],
                region=region,
                scope=f"{provider}:{code}",
                stale_after_days={
                    "daily": 10,
                    "weekly": 21,
                    "monthly": 105,
                    "quarterly": 175,
                }[frequency],
                metadata=meta,
            ),
            [
                Observation(
                    date,
                    point["value"],
                    point["value"],
                    unit,
                    {},
                    metadata={k: v for k, v in point.items() if k != "value"},
                )
                for date, point in sorted(entry["points"].items())
            ],
        )
