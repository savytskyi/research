"""Dated EIA WTI market context, kept separate from STEO forecast revisions."""

import calendar
from datetime import datetime, timedelta
import hashlib
import math
import re
from backend.collectors.steo.collector import workbook
from backend.common.volatility import FORECAST_UNCERTAINTY

SOURCES = {
    "wti_market": "https://www.eia.gov/outlooks/steo/xls/Fig1.xlsx",
    "wti_probabilities": "https://www.eia.gov/outlooks/steo/xls/Probability_WTI.xlsx",
}
METHODOLOGY = "https://www.eia.gov/outlooks/steo/special/pdf/2009_sp_05.pdf"


def number(value):
    if value.strip().lower() in {"", "#n/a", "n/a", "na", "-", "(a)"}:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Nonfinite EIA market value")
    return result


def month(value):
    serial = float(value)
    if not 25000 <= serial <= 80000:
        raise ValueError("Unexpected EIA Excel date")
    return (datetime(1899, 12, 30) + timedelta(days=serial)).strftime("%Y-%m")


def parse_market(content, kind):
    sheets = workbook(content)
    text = "\n".join(
        value
        for rows in sheets.values()
        for row in rows
        for value, _, _ in row.values()
    )
    releases = re.findall(
        r"Short-Term Energy Outlook,\s*("
        + "|".join(calendar.month_name[1:])
        + r")\s+(\d{4})",
        text,
    )
    vintages = {
        f"{year}-{list(calendar.month_name).index(name):02d}" for name, year in releases
    }
    if len(vintages) != 1:
        raise ValueError("EIA market workbook has no unambiguous source vintage")
    vintage = vintages.pop()
    match = re.search(r"ending\s+([A-Z][a-z]+\s+\d{1,2},\s+\d{4})", text)
    as_of = (
        datetime.strptime(match[1], "%B %d, %Y").date().isoformat() if match else None
    )
    if not as_of:
        raise ValueError("EIA market workbook has no dated market-data window")
    if as_of[:7] > vintage:
        raise ValueError("EIA market-data date is after the declared source vintage")
    points = []
    if kind == "wti_market":
        rows = sheets.get("1", [])
        if "WTIPUUS" not in text or not any(
            r.get("E", ("",))[0] == "Settle" for r in rows
        ):
            raise ValueError("Unrecognized WTI market curve headers")
        for row in rows:
            raw = row.get("B", ("",))[0]
            if not re.fullmatch(r"\d{5}(?:\.0+)?", raw):
                continue
            period = month(raw)
            if period < vintage:
                continue
            forecast = number(row.get("D", ("",))[0])
            futures = number(row.get("E", ("",))[0])
            if forecast is not None or futures is not None:
                points.append(
                    {
                        "period": period,
                        "forecast": forecast,
                        "futures": futures,
                        "gap": forecast - futures
                        if forecast is not None and futures is not None
                        else None,
                    }
                )
        interval_status = "No numeric confidence bounds are present in this source workbook; none are reconstructed."
    elif kind == "wti_probabilities":
        rows = sheets.get("data", [])
        headers = next(
            (
                r
                for r in rows
                if r.get("A", ("",))[0] == "Month"
                and r.get("C", ("",))[0] == "Volatility"
            ),
            None,
        )
        if not headers:
            raise ValueError("Unrecognized WTI probability headers")
        thresholds = {}
        for col, (value, _, _) in headers.items():
            match = re.fullmatch(r"Price\s*([<>])\s*\$(\d+(?:\.\d+)?)", value)
            if match:
                thresholds[col] = {"comparison": match[1], "threshold": float(match[2])}
        if not thresholds:
            raise ValueError("No published WTI probability thresholds")
        for row in rows:
            raw = row.get("A", ("",))[0]
            if not re.fullmatch(r"\d{5}(?:\.0+)?", raw):
                continue
            futures = number(row.get("B", ("",))[0])
            volatility = number(row.get("C", ("",))[0])
            probabilities = []
            for col, threshold in thresholds.items():
                probability = number(row.get(col, ("",))[0])
                if probability is not None:
                    if not 0 <= probability <= 1:
                        raise ValueError(
                            "WTI probability must be a fraction between zero and one"
                        )
                    probabilities.append({**threshold, "probability": probability})
            if volatility is not None and volatility < 0:
                raise ValueError("Negative options-implied volatility")
            if probabilities or volatility is not None:
                points.append(
                    {
                        "period": month(raw),
                        "futures": futures,
                        "implied_volatility": volatility,
                        "probabilities": probabilities,
                    }
                )
        interval_status = "Published options-implied volatility and threshold probabilities; these are market measures, not EIA forecast confidence intervals."
    else:
        raise ValueError("Unsupported EIA market supplement")
    if not points:
        raise ValueError("No numeric EIA market observations")
    # EIA's published options-implied bands are forecast uncertainty context (lib/volatility.py), never
    # compared with or substituted for our CL options IV.
    category = (
        {"volatility_category": FORECAST_UNCERTAINTY}
        if kind == "wti_probabilities"
        else {}
    )
    return {
        "kind": kind,
        "vintage": vintage,
        "market_data_as_of": as_of,
        "source": SOURCES[kind],
        **category,
        "sha256": hashlib.sha256(content).hexdigest(),
        "unit": "USD/bbl",
        "volatility_unit": "fraction",
        "probability_unit": "fraction",
        "methodology": METHODOLOGY,
        "interval_status": interval_status,
        "points": points,
        "notes": [
            line
            for line in text.splitlines()
            if line.startswith(("Note:", "Notes:", "Source:", "Data source:"))
        ],
        "comparison_limit": "STEO predicts monthly average spot prices; NYMEX futures price delivery contracts. Their gap is market context, not a same-definition forecast error or independent forecaster consensus.",
    }
