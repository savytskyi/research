"""Normalize publisher records; periods are calendar years or reserve statement dates."""

import csv
from collections import defaultdict
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
from math import isfinite

from openpyxl import load_workbook

METALS = ("copper", "gold", "silver")
HISTORY = {
    "copper": (
        "2020",
        "2023-06-27",
        {"Consumption": "us_consumption", "Stocks": "us_stocks"},
    ),
    "gold": (
        "2022",
        "2023-11-20",
        {
            "Reported consumption": "us_consumption",
            "Secondary production": "us_recycling",
        },
    ),
    "silver": (
        "2021",
        "2023-09-01",
        {
            "Apparent consumption": "us_consumption",
            "Secondary production": "us_recycling",
        },
    ),
}
MCS = {
    "copper": {
        "Consumption: Reported, refined copper": "us_consumption",
        "Stocks, refined, held by U.S. producers, consumers, and metal exchanges, yearend": "us_stocks",
        "Copper recovered from old (post-consumer) scrap": "us_recycling",
    },
    "gold": {
        "Consumption, reported": "us_consumption",
        "Refinery: Secondary (new and old scrap)": "us_recycling",
    },
    "silver": {
        "Consumption, apparent": "us_consumption",
        "Production: Refinery: Secondary (new and old scrap)": "us_recycling",
        "Stocks, yearend: New York Commodities Exchange—COMEX": "comex_stocks",
    },
}
TRADE = {
    "260300": ("copper", "concentrates"),
    "740311": ("copper", "cathodes"),
    "710812": ("gold", "unwrought"),
    "7106": ("silver", "silver"),
}
FLOWS = {"M": "imports", "X": "exports"}


def annual(year):
    return date(int(year), 1, 1)


def numeric(value):
    try:
        number = float(str(value).replace(",", ""))
    except ValueError:
        return None
    return number if isfinite(number) and number >= 0 else None


def history(content, metal):
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = book[metal.title()]
        lines = sheet.values
        headers = next(row for row in lines if row[0] == "Year")
        columns = {"World production": "mine", **HISTORY[metal][2]}
        for name in columns:
            if name not in headers:
                raise ValueError(f"Missing historical column {name}")
        for cells in lines:
            if isinstance(cells[0], int):
                row = dict(zip(headers, cells))
                for name, metric in columns.items():
                    value = numeric(row[name])
                    if value is not None:
                        yield metal, metric, annual(row["Year"]), value, ""
    finally:
        book.close()


def summaries(content):
    try:
        document = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        document = content.decode("cp1252")
    for row in csv.DictReader(StringIO(document)):
        metal = row["MCS chapter"].lower()
        region = row["Country"]
        detail = row["Statistics_detail"]
        if metal not in METALS or region not in ("World total", "United States"):
            continue
        if region == "World total":
            metric = {
                "Mine production: rounded": "mine",
                "Refinery production: rounded": "refined",
            }.get(detail)
        else:
            metric = MCS[metal].get(detail)
        if not metric:
            continue
        value = numeric(row["Value"])
        if value is not None:
            factor = {"metric tons": 1, "thousand metric tons": 1000}[row["Unit"]]
            yield (
                metal,
                metric,
                annual(row["Year"]),
                value * factor,
                row["Notes"].strip(),
            )


def reserves(rows):
    months = defaultdict(dict)
    for row in rows:
        day = date.fromisoformat(row["record_date"])
        line = int(row["src_line_nbr"])
        if line in months[day]:
            raise ValueError(f"Duplicate Treasury statement line {day}, {line}")
        months[day][line] = Decimal(row["fine_troy_ounce_qty"])
    for day, amounts in sorted(months.items()):
        if amounts.keys() != set(range(1, 9)) or not all(
            v.is_finite() and v >= 0 for v in amounts.values()
        ):
            raise ValueError(
                f"Incomplete or invalid Treasury gold reserve statement for {day}"
            )
        yield "gold", "us_reserves", day, float(sum(amounts.values())), ""


def trade(rows, year):
    for row in rows:
        code = str(row["cmdCode"])
        flow = row["flowCode"]
        if (
            row["reporterCode"],
            row["partnerCode"],
            row["partner2Code"],
            row["customsCode"],
            row["motCode"],
            int(row["period"]),
        ) != (156, 0, 0, "C00", 0, year):
            raise ValueError(
                "Comtrade returned a row outside the requested China–world scope"
            )
        metal, product = TRADE[code]
        value = numeric(row["netWgt"])
        if value is not None:
            note = (
                "Net weight estimated by UN Comtrade."
                if row["isNetWgtEstimated"]
                else ""
            )
            yield metal, f"{product}_{FLOWS[flow]}", annual(year), value / 1000, note


def yearbook(lines):
    versions = {}
    for row in csv.DictReader(lines):
        metal = row["COMMODITY"].lower()
        if metal not in METALS or row["COUNTRY_OR_REGION"] != "World, total":
            continue
        form, detail = row["COMMODITY_FORM"], row["FORM_DETAIL"]
        if metal == "copper":
            if detail != "Grand total" or row["UNIT_DETAIL"] != "Copper content":
                continue
            metric = {"Mine": "mine", "Refinery": "refined"}.get(form)
        else:
            metric = "mine" if form == "Mine" and detail == "Unspecified" else None
        if not metric:
            continue
        value = numeric(row["QUANTITY"])
        if value is None:
            continue
        factor = {"Kilograms": 0.001, "Metric tons": 1}[row["UNITS"]]
        edition = int(row["DATA_SOURCE"].split("_")[1])
        note = row["STATISTIC_NOTES"].replace("<null>", "")
        key = metal, metric, annual(row["YEAR"]), edition
        observation = (*key[:3], value * factor, note, edition)
        if key in versions and versions[key] != observation:
            raise ValueError(f"Conflicting USGS yearbook totals for {key}")
        versions[key] = observation
    return list(versions.values())
