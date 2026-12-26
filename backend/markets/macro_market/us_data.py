"""Definitions and parsers for reviewed U.S. publisher series."""

import csv
from collections import defaultdict
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
import json
from math import isfinite
from pathlib import Path
import re
from statistics import mean
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from bs4 import BeautifulSoup

from backend.collectors.official_macro import sync as official
from backend.common.common import load_json
from backend.markets.energy.time import period

BOARD = "Federal Reserve Board"
TREASURY = "U.S. Treasury"
NY_FED = "New York Fed"
DERIVED = "Savytskyi Research"
FED = "https://www.federalreserve.gov"
NY = "https://www.newyorkfed.org"
MARKETS = "https://markets.newyorkfed.org/api"
UST = "https://home.treasury.gov"
BLS = "U.S. Bureau of Labor Statistics"
BEA = "U.S. Bureau of Economic Analysis"
CENSUS = "U.S. Census Bureau"
DOL = "U.S. Department of Labor"
OFFICIAL = {
    "bls-cpi": (BLS, "CPIAUCSL"),
    "bls-core-cpi": (BLS, "CPILFESL"),
    "bls-unemployment": (BLS, "UNRATE"),
    "bls-payrolls": (BLS, "PAYEMS"),
    "bea-gdp": (BEA, "T10106"),
    "bea-pce": (BEA, "T20804"),
    "census-retail": (CENSUS, "RSAFS"),
    "census-starts": (CENSUS, "HOUST"),
    "census-permits": (CENSUS, "PERMIT"),
    "census-orders": (CENSUS, "AMTMNO"),
    "census-inventories": (CENSUS, "BUSINV"),
    "census-services": (CENSUS, "REV000000APSA"),
    "dol-claims": (DOL, "ICSA"),
}


def official_url(source, key):
    if source == BLS:
        if key in official.BULK:
            return official.BULK_URL + official.BULK[key]
        return official.BLS_URL + official.BLS[key][0]
    if source == BEA:
        return official.BEA_URL
    if source == CENSUS:
        return official.CENSUS_URL + official.CENSUS[key][0]
    return official.CLAIMS_URL


STEP = "macro_market/sync_us.py"
STATE = "state/us_macro.json"
SDMX = ("h15", "h10", "h41", "h6", "h8", "g17", "sloos", "prates")
RELEASES = {
    **{
        release: (source, official_url(source, key))
        for release, (source, key) in OFFICIAL.items()
    },
    **{
        release: (BOARD, f"{FED}/releases/{release}/data/FRB_{file}_xml.zip")
        for release, file in zip(SDMX, (*SDMX[:6], "SLOOS", "PRATES"))
    },
    "fomc": (BOARD, f"{FED}/monetarypolicy/openmarket.htm"),
    "sofr": (NY_FED, f"{MARKETS}/rates/secured/sofr/search.json"),
    "reverse_repo": (NY_FED, f"{MARKETS}/rp/results/search.json"),
    "empire": (
        NY_FED,
        f"{NY}/medialibrary/media/survey/empire/data/esms_seasonallyadjusted_diffusion.csv",
    ),
    "nominal": (TREASURY, f"{UST}/system/files/276/yield-curve-rates-1990-2024.csv"),
    "real": (
        TREASURY,
        f"{UST}/system/files/276/par-real-yield-curve-rates-2003-2024.csv",
    ),
    "derived": (
        DERIVED,
        f"{UST}/policy-issues/financing-the-government/interest-rate-statistics/",
    ),
}

TREASURY_FIELDS = {
    "nominal": {
        "3 Mo": "3m",
        "2 Yr": "2y",
        "5 Yr": "5y",
        "10 Yr": "10y",
        "30 Yr": "30y",
    },
    "real": {f"{years} YR": f"{years}y" for years in (5, 10, 30)},
}

DERIVATIONS = {
    "T10Y2Y": ("nominal_10y", "nominal_2y"),
    "T10Y3M": ("nominal_10y", "nominal_3m"),
    "T5YIE": ("nominal_5y", "real_5y"),
    "T10YIE": ("nominal_10y", "real_10y"),
    "T30YIEM": ("nominal_30y", "real_30y"),
    "T5YIFR": ("nominal_10y", "real_10y", "nominal_5y", "real_5y"),
}
H15_CURVE = {
    "nominal_3m": "DGS3MO",
    "nominal_2y": "DGS2",
    "nominal_5y": "DGS5",
    "nominal_10y": "DGS10",
    "nominal_30y": "DGS30",
    "real_5y": "DFII5",
    "real_10y": "DFII10",
    "real_30y": "DFII30",
}
# The original spread methodology changed publisher on this date.
TREASURY_SPREAD_START = "2019-06-21"


def publisher(cfg):
    if spec := cfg.get("publisher"):
        return RELEASES[spec["release"]]
    return "FRED", f"https://fred.stlouisfed.org/series/{cfg['series_id']}"


def clean_path(root, name, cfg):
    namespace = "us_macro" if cfg.get("publisher") else "fred"
    return Path(root) / "data/clean" / namespace / f"{name}.csv"


def definitions(root):
    path = Path(root) / "config/fred_series.json"
    cfg = load_json(path) if path.exists() else {}
    result = {name: v for name, v in cfg.items() if v.get("publisher")}
    for release, fields in TREASURY_FIELDS.items():
        for field, tenor in fields.items():
            name = f"treasury_{release}_{tenor}"
            result[name] = dict(
                series_id=name,
                frequency="daily",
                expected_unit="%",
                description=f"Treasury {release} par yield, {field}",
                publisher={"release": release, "key": field},
            )
    return result


def numeric(value):
    if value in ("", ".", "ND", "N/A", "n.a.", None):
        return None
    result = float(value)
    if not isfinite(result):
        raise ValueError(f"Nonfinite observation: {value}")
    return result


def read_csv(content, columns):
    reader = csv.DictReader(StringIO(content.decode("utf-8-sig")))
    if not set(columns).issubset(reader.fieldnames or ()):
        raise ValueError(f"Publisher CSV is missing columns {list(columns)}")
    return reader


def add(points, day, value):
    if day in points:
        raise ValueError(f"Duplicate observation on {day}")
    points[day] = numeric(value)


def board_period(day, frequency):
    parsed = date.fromisoformat(day)
    if frequency == "monthly":
        parsed = parsed.replace(day=1)
    if frequency == "quarterly":
        parsed = parsed.replace(month=(parsed.month - 1) // 3 * 3 + 1, day=1)
    return period(str(parsed), frequency)


def parse_board(content, wanted, *, evidence=None):
    """Read the release XML by native key, validating the Board's unit and frequency."""
    result = {}
    with ZipFile(BytesIO(content)) as archive:
        [member] = [
            name for name in archive.namelist() if name.lower().endswith("_data.xml")
        ]
        with archive.open(member) as stream:
            for _, element in ET.iterparse(stream):
                tag = element.tag.rsplit("}", 1)[-1]
                if tag == "DataSet":
                    element.clear()
                if tag != "Series":
                    continue
                attrs = element.attrib
                key = attrs.get("SERIES_NAME")
                if key in wanted:
                    cfg = wanted[key]
                    spec = cfg["publisher"]
                    if (
                        attrs["UNIT"] != spec["unit"]
                        or float(attrs["UNIT_MULT"]) != spec["multiplier"]
                        or attrs["FREQ"] != spec["frequency"]
                    ):
                        raise ValueError(f"Unexpected Board definition for {key}")
                    points = {}
                    # H.8 publishes dollar levels in millions. The configured series use billions.
                    scale = (
                        spec["multiplier"] / 1e9
                        if cfg["expected_unit"] == "billion USD"
                        else 1
                    )
                    for obs in element:
                        if obs.tag.rsplit("}", 1)[-1] != "Obs":
                            continue
                        day = board_period(obs.attrib["TIME_PERIOD"], cfg["frequency"])
                        value = obs.get("OBS_VALUE")
                        if obs.attrib["OBS_STATUS"] == "ND":
                            value = None
                        add(points, day, value)
                        if points[day] is not None:
                            points[day] *= scale
                    if key in result and points != result[key]:
                        raise ValueError(f"Conflicting Board series for {key}")
                    result[key] = points
                    if evidence is not None and key not in evidence:
                        # Keep the publisher's series element with its original
                        # observation labels, status and units.
                        evidence[key] = ET.tostring(element, encoding="unicode")
                element.clear()
    if wanted.keys() != result.keys():
        raise ValueError(f"Missing Board series: {wanted.keys() - result.keys()}")
    return result


def parse_fomc(content, today):
    soup = BeautifulSoup(content, "html.parser")
    changes = {}
    for heading in soup.find_all("h4", string=re.compile(r"^20\d\d$")):
        table = heading.find_next_sibling("div").find("table")
        if [cell.get_text(strip=True) for cell in table.select("thead th")] != [
            "Date",
            "Increase",
            "Decrease",
            "Level (%)",
        ]:
            raise ValueError("Unexpected FOMC target history table")
        for row in table.select("tbody tr"):
            label, _, _, level = [
                cell.get_text(strip=True) for cell in row.find_all("td")
            ]
            bounds = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)", level)
            if bounds:
                day = datetime.strptime(
                    f"{heading.string} {label.rstrip('*')}", "%Y %B %d"
                ).date()
                lower, upper = map(float, bounds.groups())
                if lower >= upper or day in changes:
                    raise ValueError("Invalid FOMC target change")
                changes[day] = (lower, upper)
    days = sorted(changes)
    if not days or days[0] != date(2008, 12, 16):
        raise ValueError("Incomplete FOMC target-range history")
    result = {"lower": {}, "upper": {}}
    for start, stop in zip(days, days[1:] + [today + timedelta(days=1)]):
        lower, upper = changes[start]
        day = start
        while day < stop and day <= today:
            result["lower"][str(day)] = lower
            result["upper"][str(day)] = upper
            day += timedelta(days=1)
    return result


def parse_empire(content):
    points = {}
    for row in read_csv(content, ("surveyDate", "GACDISA")):
        add(points, board_period(row["surveyDate"], "monthly"), row["GACDISA"])
    return {"GACDISA": points}


def parse_sofr(content):
    points = {}
    for row in json.loads(content)["refRates"]:
        if row["type"] != "SOFR":
            raise ValueError("Unexpected reference rate")
        add(points, period(row["effectiveDate"], "daily"), row["percentRate"])
    return {"percentRate": points}


def parse_repo(content):
    amounts = defaultdict(float)
    rates = defaultdict(set)
    ids = set()
    for row in json.loads(content)["repo"]["operations"]:
        if (row["operationType"], row["auctionStatus"], row["term"]) != (
            "Reverse Repo",
            "Results",
            "Overnight",
        ):
            continue
        day = period(row["operationDate"], "daily")
        if row["operationId"] in ids:
            raise ValueError("Duplicate repo operation")
        ids.add(row["operationId"])
        for detail in row["details"]:
            if detail["securityType"] != "Treasury":
                continue
            amount = numeric(detail["amtAccepted"])
            if amount is None or amount < 0:
                raise ValueError("Invalid reverse repo award amount")
            amounts[day] += amount
            if (rate := numeric(detail.get("percentAwardRate"))) is not None:
                rates[day].add(rate)
    if any(len(values) > 1 for values in rates.values()):
        raise ValueError("Conflicting overnight Treasury reverse repo award rates")
    return {
        "amtAccepted": {day: amount / 1e9 for day, amount in amounts.items()},
        "percentAwardRate": {day: next(iter(values)) for day, values in rates.items()},
    }


def parse_treasury(content, release):
    fields = TREASURY_FIELDS[release]
    points = {field: {} for field in fields}
    for row in read_csv(content, ("Date", *fields)):
        date_format = (
            "%m/%d/%y" if len(row["Date"].rsplit("/", 1)[-1]) == 2 else "%m/%d/%Y"
        )
        day = datetime.strptime(row["Date"], date_format).date().isoformat()
        for field in fields:
            add(points[field], day, row[field])
    return points


def derive(code, inputs, today):
    histories = [inputs[key] for key in DERIVATIONS[code]]
    days = sorted(set.intersection(*(set(history) for history in histories)))
    result = {}
    monthly = defaultdict(list)
    for day in days:
        values = [history[day] for history in histories]
        if any(value is None for value in values):
            continue
        long = values[0] - values[1]
        if code == "T5YIFR":
            short = values[2] - values[3]
            long = 100 * ((1 + long / 100) ** 2 / (1 + short / 100) - 1)
        if code == "T30YIEM":
            month = day[:7] + "-01"
            if month < today.replace(day=1).isoformat():
                monthly[month].append(long)
        else:
            result[day] = round(long, 2)
    if code == "T30YIEM":
        return {day: round(mean(values), 2) for day, values in monthly.items()}
    return result
