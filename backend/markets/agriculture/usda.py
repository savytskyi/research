"""Extract observations from official USDA downloads, preserving source conventions."""

import csv
import json
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from io import BytesIO, TextIOWrapper
import math
import re
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

CROPS = {"Corn": "corn", "Wheat": "wheat", "Oilseed, Soybean": "soybeans"}
WASDE_TITLES = {
    "corn": {"World Corn Supply and Use", "U.S. Feed Grain and Corn Supply and Use"},
    "wheat": {"World Wheat Supply and Use", "U.S. Wheat Supply and Use"},
    "soybeans": {
        "World Soybean Supply and Use",
        "U.S. Soybeans and Products Supply and Use (Domestic Measure)",
    },
}
WASDE_LIST = (
    "https://usda.azureedge.us/oce/commodity-markets/wasde/historical-wasde-report-data"
)
PSD_BASE = "https://apps.fas.usda.gov/psdonline/downloads/"
METRICS = {
    "Production": "production",
    "Beginning Stocks": "beginning_stocks",
    "Ending Stocks": "ending_stocks",
    "Domestic Consumption": "domestic_use",
    "Domestic Total": "domestic_use",
    "Domestic, Total": "domestic_use",
    "Imports": "imports",
    "Exports": "exports",
    "Use, Total": "total_use",
    "Total Distribution": "distribution",
    "Total Supply": "supply",
    "Supply, Total": "supply",
    "Area Harvested": "harvested_area",
    "Area Planted": "planted_area",
    "Yield per Harvested Acre": "yield",
    "Yield": "yield",
}
UNITS = {
    "(1000 MT)": "1,000 metric tons",
    "(1000 HA)": "1,000 hectares",
    "(MT/HA)": "metric tons/hectare",
    "Million Metric Tons": "million metric tons",
    "Million Bushels": "million bushels",
    "Million Acres": "million acres",
    "Bushels": "bushels/acre",
}


class Links(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.hrefs = []
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        if tag == "a" and (href := dict(attrs).get("href")):
            self.hrefs.append(href)


def wasde_links(html):
    # The USDA-operated mirror serves the same files and accepts automated requests.
    links = {}
    for href in Links(html).hrefs:
        path = urlsplit(href).path
        match = re.fullmatch(
            r"/sites/default/files/documents/oce-wasde-report-data-"
            r"(\d{4}-\d{2})(?:-to-(\d{4}-\d{2})|-V(\d+))?\.(csv|zip)",
            path,
            re.I,
        )
        if match:
            start, end, revision, _ = match.groups()
            key = end or start
            candidate = (int(revision or 1), urljoin(WASDE_LIST, path))
            links[key] = max(candidate, links.get(key, candidate))
    if not links:
        raise ValueError("USDA WASDE index contained no report downloads")
    return [url for _, (_, url) in sorted(links.items(), reverse=True)]


def csv_rows(content, encoding, fields):
    if content.startswith(b"PK\x03\x04"):
        with ZipFile(BytesIO(content)) as archive:
            members = [
                entry
                for entry in archive.infolist()
                if entry.filename.lower().endswith(".csv")
            ]
            if not members or sum(entry.file_size for entry in members) > 250 * 1024**2:
                raise ValueError("Unexpected USDA CSV archive")
            for entry in members:
                with archive.open(entry) as stream:
                    yield from read_csv(stream, encoding, fields)
    else:
        yield from read_csv(BytesIO(content), encoding, fields)


def read_csv(stream, encoding, fields):
    with TextIOWrapper(stream, encoding=encoding, newline="") as decoded:
        rows = csv.DictReader(decoded)
        if not set(fields).issubset(rows.fieldnames or []):
            raise ValueError(
                f"USDA CSV missing fields: {set(fields) - set(rows.fieldnames or [])}"
            )
        yield from rows


def number(raw):
    raw = raw.strip().replace(",", "")
    if raw in ("", "NA", "N/A", "--"):
        return None
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("Invalid USDA numeric observation")
    return value


def point(
    crop, region, metric, period, published, unit, value, *, status="", variant=""
):
    return dict(
        crop=crop,
        region=region,
        metric=metric,
        period=period,
        published=published,
        unit=unit,
        value=value,
        status=status,
        variant=variant,
    )


def parse_wasde(content):
    required = (
        "Commodity",
        "ReportTitle",
        "AnnualQuarterFlag",
        "MarketYear",
        "Region",
        "Attribute",
        "ReleaseDate",
        "Unit",
        "Value",
        "ProjEstFlag",
        "ForecastYear",
        "ForecastMonth",
    )
    for row in csv_rows(content, "utf-8-sig", required):
        crop = CROPS.get(row["Commodity"])
        if (
            not crop
            or row["ReportTitle"] not in WASDE_TITLES[crop]
            or row["AnnualQuarterFlag"] != "Annual"
        ):
            continue
        metric = METRICS.get(row["Attribute"])
        unit = UNITS.get(row["Unit"])
        if (
            not metric
            or not unit
            or not re.fullmatch(r"\d{4}/\d{2}", row["MarketYear"])
        ):
            continue
        value = number(row["Value"])
        if value is not None:
            released = row["ReleaseDate"].strip()[:10]
            published = (
                datetime.strptime(released, "%m/%d/%Y").date()
                if "/" in released
                else date.fromisoformat(released)
            )
            # One WASDE edition can show both this and last month's projection for the same marketing year.
            variant = f"{int(row['ForecastYear']):04d}-{int(row['ForecastMonth']):02d}"
            yield point(
                crop,
                row["Region"],
                metric,
                row["MarketYear"],
                published,
                unit,
                value,
                status=row["ProjEstFlag"],
                variant=variant,
            )


def parse_psd(content):
    required = (
        "Commodity_Description",
        "Country_Name",
        "Market_Year",
        "Calendar_Year",
        "Month",
        "Attribute_Description",
        "Unit_Description",
        "Value",
    )
    for row in csv_rows(content, "latin-1", required):
        crop = CROPS.get(row["Commodity_Description"])
        metric = METRICS.get(row["Attribute_Description"])
        unit = UNITS.get(row["Unit_Description"])
        if crop and metric and unit and (value := number(row["Value"])) is not None:
            period = int(row["Market_Year"])
            # Calendar_Year and Month are PSD's row metadata, which often predate the current download.
            variant = f"{int(row['Calendar_Year']):04d}-{int(row['Month']):02d}"
            yield point(
                crop,
                row["Country_Name"],
                metric,
                f"{period}/{(period + 1) % 100:02d}",
                None,
                unit,
                value,
                variant=variant,
            )


NASS_DATE = r"[A-Z][a-z]+\s+\d{1,2},\s+\d{4}"
CROP_TABLE = re.compile(
    r"^(Corn|Soybeans?|Winter Wheat|Spring Wheat) (.+?)\s+-\s+(?:Selected States|United States)"
    r"(?::\s*Week Ending\s+(" + NASS_DATE + r"))?\s*$",
    re.M | re.I,
)
LEGACY_CROP_TABLE = re.compile(
    r"^[ \t]*(Corn|Soybeans?|Winter Wheat|Spring Wheat):[ \t]+"
    r"(?:Percent[ \t]+([a-z ]+),[ \t]*\n[ \t]*Selected States(?:[ \t]+1/)?"
    r"|Crop Condition(?: by Percent,?)?[ \t]*\n"
    r"[ \t]*(?:by Percent, )?Selected States,?[ \t]*"
    r"(?:\n[ \t]*Week Ending[ \t]+(" + NASS_DATE + r"))?)[ \t]*$",
    re.M | re.I,
)
CROP_STAGE = {
    "planted": "planted",
    "emerged": "emerged",
    "harvested": "harvested",
    "silking": "silking",
    "dough": "dough",
    "dented": "dented",
    "mature": "mature",
    "blooming": "blooming",
    "setting pods": "setting_pods",
    "dropping leaves": "dropping_leaves",
    "headed": "headed",
}


def nass_date(text):
    normalized = " ".join(text.split())
    try:
        return datetime.strptime(normalized, "%B %d, %Y").date()
    except ValueError:
        return datetime.strptime(normalized, "%b %d, %Y").date()


TWO_COLUMNS = re.compile(r"^-{38} {4}-{38}\s*$", re.M)


def single_column(text):
    """Releases until 1997 print two 38-character tables side by side: the left ones, then the right ones."""
    if not TWO_COLUMNS.search(text):
        return text
    lines = text.split("\n")
    return "\n".join(
        [line[:40].rstrip() for line in lines]
        + [""]
        + [line[40:].rstrip() for line in lines]
    )


def parse_crop_progress(content):
    text = content.decode("latin-1").replace("\r", "")
    released = re.search(r"(?im)^Released\s+(" + NASS_DATE + ")", text)
    if not released:
        raise ValueError("Crop Progress release date missing")
    published = nass_date(released[1])
    text = single_column(text)
    tables = list(CROP_TABLE.finditer(text))
    legacy = not tables
    if legacy:
        tables = list(LEGACY_CROP_TABLE.finditer(text))
    for index, match in enumerate(tables):
        crop_name, stage, condition_date = match.groups()
        if legacy and not stage and not condition_date:
            # Some legacy condition tables give categories without a reference day.
            continue
        stage = (stage or "condition").lower()
        crop = (
            "wheat"
            if "wheat" in crop_name.lower()
            else "corn"
            if crop_name.lower() == "corn"
            else "soybeans"
        )
        region = "U.S. selected states"
        variant = crop_name.lower() if crop == "wheat" else ""
        if stage != "condition" and stage not in CROP_STAGE:
            continue
        description = f"{crop_name} {stage} in the {published} Crop Progress release"
        table = text[
            match.end() : tables[index + 1].start()
            if index + 1 < len(tables)
            else len(text)
        ]
        if legacy:
            table = re.split(r"\n[ \t]*\n", table.lstrip(), maxsplit=1)[0]
            total = re.search(r"(?im)^[ \t]*\d+[ \t]+Sts[ \t]*:[ \t]*([^\n]+)", table)
        else:
            table = re.split(r"\n\s*\n(?=\S)", table.lstrip(), maxsplit=1)[0]
            total = re.search(r"(?im)^\d+ States\s*\.+\s*:\s*([^\n]+)", table)
        if not total:
            raise ValueError(f"Missing aggregate row for {description}")
        values = total[1].split()
        if stage == "condition":
            if not condition_date or len(values) != 5:
                raise ValueError(f"Invalid condition columns for {description}")
            week = nass_date(condition_date)
            if legacy and not timedelta() <= published - week <= timedelta(days=7):
                raise ValueError(f"Unverified condition week for {description}")
            period = week.isoformat()
            for metric, raw in zip(
                ("very_poor", "poor", "fair", "good", "excellent"), values
            ):
                if raw.isdigit() or (raw == "-" and not legacy):
                    yield point(
                        crop,
                        region,
                        metric,
                        period,
                        published,
                        "%",
                        float(raw) if raw.isdigit() else 0,
                        variant=variant,
                    )
            # NASS prints the previous week as revised in the new release.
            previous = re.search(
                r"(?im)^Prev Wk[ \t]*:[ \t]*([^\n]+)"
                if legacy
                else r"(?im)^Previous week\s*\.+\s*:\s*([^\n]+)",
                table,
            )
            if previous and len(previous[1].split()) == 5:
                period = (week - timedelta(days=7)).isoformat()
                for metric, raw in zip(
                    ("very_poor", "poor", "fair", "good", "excellent"),
                    previous[1].split(),
                ):
                    if raw.isdigit() or (raw == "-" and not legacy):
                        yield point(
                            crop,
                            region,
                            metric,
                            period,
                            published,
                            "%",
                            float(raw) if raw.isdigit() else 0,
                            variant=variant,
                        )
        else:
            if len(values) != 4:
                raise ValueError(f"Invalid progress columns for {description}")
            # Legacy tables print current week first. Newer tables lead with prior year.
            header = re.split(r"(?i)percent", table, maxsplit=1)[0]
            dates = re.search(
                r"(?m)^\s*State[ \t]*:[ \t]*([^:\n]+):[ \t]*([^:\n]+):[ \t]*([^:\n]+):[^\n]*\n([^\n]+)",
                header,
            )
            if not dates:
                raise ValueError(f"Missing week headings for {description}")
            years = re.findall(r"(?<![\d-])\d{4}(?![\d-])", dates[4])
            if len(years) < 3:
                raise ValueError(f"Missing week years for {description}")
            columns = (1, 0) if legacy else (1, 2)
            weeks = [
                nass_date(f"{dates[column + 1].strip()} {years[column]}")
                for column in columns
            ]
            if legacy and (
                weeks[1] - weeks[0] != timedelta(days=7)
                or not timedelta() <= published - weeks[1] <= timedelta(days=7)
            ):
                raise ValueError(f"Unverified progress weeks for {description}")
            for column, week in zip(columns, weeks, strict=True):
                raw = values[column]
                if raw.isdigit() or (raw == "-" and not legacy):
                    yield point(
                        crop,
                        region,
                        CROP_STAGE[stage],
                        week.isoformat(),
                        published,
                        "%",
                        float(raw) if raw.isdigit() else 0,
                        variant=variant,
                    )


# Identifiers in the public FAS Export Sales Reporting and Query System historical report.
ESR_CROPS = {
    10: ("corn", ""),
    7: ("wheat", "all wheat"),
    2: ("wheat", "soft red winter wheat"),
    14: ("soybeans", ""),
}
ESR_METRICS = {
    "weeklyExport": "weekly_exports",
    "netSales": "net_sales",
    "nextYearNetSales": "next_year_net_sales",
    "outstandingSales": "outstanding_sales",
    "accumulatedExport": "accumulated_exports",
    "nextYearOutstandingSales": "next_year_outstanding_sales",
}


def parse_export_sales(content, report_id):
    crop, variant = ESR_CROPS[report_id]
    rows = json.loads(content)
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"No USDA Export Sales rows for report {report_id}")
    seen = set()
    for row in rows:
        period = date.fromisoformat(row["weekEndingDate"][:10]).isoformat()
        years = re.fullmatch(
            r"[A-Za-z]+ (\d{4})/[A-Za-z]+ (\d{4})", row["myDefinition"]
        )
        if row["commodityId"] != report_id or not years:
            raise ValueError(f"Unexpected USDA Export Sales row for report {report_id}")
        market_year = f"{years[1]}/{years[2][-2:]}"
        key = (period, market_year)
        if key in seen:
            raise ValueError(
                f"Duplicate USDA Export Sales week {key} for report {report_id}"
            )
        seen.add(key)
        measures = {
            metric: number(str(row[field]))
            for field, metric in ESR_METRICS.items()
            if row.get(field) is not None
        }
        accumulated = measures.get("accumulated_exports")
        outstanding = measures.get("outstanding_sales")
        if accumulated is not None and outstanding is not None:
            measures["total_commitments"] = accumulated + outstanding
        for metric, value in measures.items():
            if value is not None:
                yield point(
                    crop,
                    "United States",
                    metric,
                    period,
                    None,
                    "metric tons",
                    value,
                    variant=variant,
                    status=market_year,
                )


QUICK_STATS_METRICS = {
    "ACRES PLANTED": ("planted_area", "acres"),
    "ACRES HARVESTED": ("harvested_area", "acres"),
    "YIELD, MEASURED IN BU / ACRE": ("yield", "bushels/acre"),
    "PRODUCTION, MEASURED IN BU": ("production", "bushels"),
}


def parse_quick_stats(content, crop):
    records = json.loads(content)["data"]
    for row in records:
        if row["reference_period_desc"] != "YEAR":
            continue
        description, _, measure = row["short_desc"].partition(" - ")
        if description != (
            "CORN, GRAIN"
            if crop == "corn" and measure != "ACRES PLANTED"
            else crop.upper()
        ):
            continue
        if measure not in QUICK_STATS_METRICS or row["Value"].strip().startswith("("):
            continue
        metric, unit = QUICK_STATS_METRICS[measure]
        if (value := number(row["Value"])) is not None:
            yield point(
                crop,
                "United States",
                metric,
                row["year"],
                None,
                unit,
                value,
                status=row.get("load_time", ""),
            )
