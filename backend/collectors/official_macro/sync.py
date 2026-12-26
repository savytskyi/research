"""Fetch and validate U.S. statistical agency series for the shared macro collector."""

import csv
from io import StringIO
from datetime import date
import json
import math
import re

import pandas as pd
from requests import HTTPError, RequestException

from backend.common.http import get
from backend.common.snapshots import capture

BLS_URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BEA_URL = "https://apps.bea.gov/api/data/"
CENSUS_URL = "https://api.census.gov/data/timeseries/eits/"
CENSUS_DICTIONARY = "https://www.census.gov/econ/currentdata/datasets/"
CLAIMS_URL = "https://oui.doleta.gov/unemploy/claims_arch.asp"
BULK = {
    "CPIAUCSL": "cu/cu.data.1.AllItems",
    "CPILFESL": "cu/cu.data.2.Summaries",
    "PAYEMS": "ce/ce.data.00a.TotalNonfarm.Employment",
}
BULK_URL = "https://download.bls.gov/pub/time.series/"
CENSUS = {
    "RSAFS": ("marts", "M", "1992-01-01", "44X72", "SM"),
    "HOUST": ("resconst", "M", "1959-01-01", "ASTARTS", "TOTAL"),
    "PERMIT": ("resconst", "M", "1960-01-01", "APERMITS", "TOTAL"),
    "AMTMNO": ("m3", "M", "1992-01-01", "MTM", "NO"),
    "BUSINV": ("mtis", "M", "1992-01-01", None, None),
    "REV000000APSA": ("qss", "Q", "2013-04-01", None, None),
}

BLS = {
    "CPIAUCSL": ("CUSR0000SA0", "1947-01-01"),
    "CPILFESL": ("CUSR0000SA0L1E", "1957-01-01"),
    "UNRATE": ("LNS14000000", "1948-01-01"),
    "PAYEMS": ("CES0000000001", "1939-01-01"),
}
BEA = {
    "T10106": ("Q", {"GDPC1": ("A191RX", "1", "1947-01-01")}),
    "T20804": (
        "M",
        {
            "PCEPI": ("DPCERG", "1", "1959-01-01"),
            "PCEPILFE": ("DPCCRG", "25", "1959-01-01"),
        },
    ),
}


def observation_period(label, frequency):
    match = re.fullmatch(rf"(\d{{4}}){frequency}(\d{{1,2}})", label)
    if not match:
        raise ValueError(f"Unexpected publisher period {label}")
    year, slot = map(int, match.groups())
    if frequency == "Q":
        if not 1 <= slot <= 4:
            raise ValueError(f"Unexpected publisher quarter {label}")
        slot = 3 * slot - 2
    return date(year, slot, 1).isoformat()


def parse_bls(payload, series_id):
    if payload.get("status") != "REQUEST_SUCCEEDED":
        message = " ".join(payload.get("message", []))
        if "threshold" in message.lower() or "limit" in message.lower():
            raise Unavailable("BLS API request quota exhausted")
        raise ValueError("BLS API rejected history request")
    for series in payload["Results"]["series"]:
        if series["seriesID"] == series_id:
            for item in series["data"]:
                if item["period"] == "M13" or item["value"] == "-":
                    continue
                yield (
                    observation_period(item["year"] + item["period"], "M"),
                    float(item["value"]),
                )


def parse_bea(payload, table, frequency, series_id, line):
    results = payload["BEAAPI"]["Results"]
    if not isinstance(results, dict) or "Error" in results:
        raise Unavailable(
            "BEA API rejected NIPA request. Check the key and service status."
        )
    note = next(
        (
            row["NoteText"].lower()
            for row in results.get("Notes", [])
            if row["NoteRef"] == table
        ),
        "",
    )
    if table == "T10106":
        if not re.search(r"billions of chained \(2017\) dollars", note):
            raise ValueError("BEA real GDP definition changed")
        metric, multipliers = "Chained Dollars", (6, 9)
    else:
        if not re.search(
            r"monthly \[index numbers, 2017\s*=\s*100; seasonally adjusted\]", note
        ):
            raise ValueError("BEA PCE index definition changed")
        metric, multipliers = "Fisher Price Index", (0,)
    for item in results["Data"]:
        if item["SeriesCode"] != series_id or item["LineNumber"] != line:
            continue
        if item["TableName"] != table:
            raise ValueError("BEA returned the wrong NIPA table")
        multiplier = int(item["UNIT_MULT"])
        if (
            item["CL_UNIT"] != "Level"
            or item["METRIC_NAME"] != metric
            or multiplier not in multipliers
        ):
            raise ValueError(
                f"BEA observation definition changed for {table}/{series_id}"
            )
        value = float(item["DataValue"].replace(",", ""))
        if table == "T10106":
            value *= 10 ** (multiplier - 9)
        yield observation_period(item["TimePeriod"], frequency), value


def history(code, rows, start):
    rows = sorted(rows)
    periods = [day for day, _ in rows]
    if (
        not rows
        or periods[0] > start
        or periods[-1] > date.today().isoformat()
        or len(set(periods)) != len(periods)
        or any(not math.isfinite(value) for _, value in rows)
    ):
        raise ValueError(f"Incomplete or invalid publisher history for {code}")
    if code in ("PCEPI", "PCEPILFE"):
        base = [value for day, value in rows if day.startswith("2017-")]
        if len(base) != 12 or abs(sum(base) / 12 - 100) > 0.02:
            raise ValueError(f"BEA index base year changed for {code}")
    return pd.DataFrame(rows, columns=["observation_date", code])


def capture_edition(root, provider, dataset, payload, url, key):
    content = json.dumps(payload, sort_keys=True).encode()
    if key and key.encode() in content:
        raise ValueError(f"{provider.upper()} results unexpectedly contain credentials")
    return capture(root, provider, dataset, content, url)


class Unavailable(ValueError):
    """Publisher access or credentials prevented a data check."""


def fetch(root, provider, dataset, url, *, request=get, **kwargs):
    try:
        return request(url, timeout=30, retries=1, provider=provider, **kwargs)
    except HTTPError as exc:
        status = exc.response.status_code
        if status in (401, 403, 429, 503):
            # A request with credentials may be echoed in a denial page.
            if provider == "bls":
                capture(
                    root,
                    provider,
                    dataset + f"_http_{status}",
                    exc.response.content,
                    url,
                )
            detail = f"{provider.upper()} HTTP {status} at {url}"
            if (
                provider == "census"
                and status == 403
                and exc.response.headers.get("CF-RAY")
                and b"Sorry, you have been blocked" in exc.response.content
            ):
                detail += " (Cloudflare access block)"
            raise Unavailable(detail) from None
        raise RuntimeError(f"{provider.upper()} HTTP {status} at {url}") from None
    except RequestException as exc:
        raise Unavailable(f"{provider.upper()} {type(exc).__name__} at {url}") from None


def parse_bls_bulk(content, series_id):
    rows = csv.DictReader(StringIO(content.decode("utf-8-sig")), delimiter="\t")
    rows.fieldnames = [name.strip() for name in rows.fieldnames or ()]
    if not {"series_id", "year", "period", "value"} <= set(rows.fieldnames):
        raise ValueError("Invalid BLS flat file header")
    for row in rows:
        if row["series_id"].strip() != series_id or row["period"].strip() == "M13":
            continue
        if row["value"].strip() not in ("", "-"):
            label = row["year"].strip() + row["period"].strip()
            yield observation_period(label, "M"), float(row["value"])


def collect_bls(root, code, today, key, *, request=get, post=None):
    series, first = BLS[code]
    if code in BULK:
        url = BULK_URL + BULK[code]
        try:
            response = fetch(root, "bls", code, url, request=request)
        except Unavailable:
            # The registered API is a separate BLS service with its own access grant.
            if not key:
                raise
        else:
            frame = history(code, parse_bls_bulk(response.content, series), first)
            return frame, [capture(root, "bls", code, response.content, url)]
    start = int(first[:4])
    span = 20 if key else 10
    observations, receipts = [], []
    for year in range(start, today.year + 1, span):
        query = dict(
            seriesid=[series],
            startyear=str(year),
            endyear=str(min(today.year, year + span - 1)),
        )
        if key:
            query["registrationkey"] = key
        try:
            payload = post(
                "POST", BLS_URL, json=query, provider="bls", timeout=30
            ).json()
        except HTTPError as exc:
            status = exc.response.status_code
            if status in (401, 403, 429, 503):
                if not key:
                    capture(
                        root, "bls", f"api_http_{status}", exc.response.content, BLS_URL
                    )
                raise Unavailable(f"BLS API HTTP {status}") from None
            raise RuntimeError(f"BLS API HTTP {status}") from None
        except RequestException as exc:
            raise Unavailable(f"BLS API {type(exc).__name__}") from None
        if not key and payload.get("status") != "REQUEST_SUCCEEDED":
            capture_edition(root, "bls", "api_rejection", payload, BLS_URL, None)
        observations.extend(parse_bls(payload, series))
        payload.pop("responseTime", None)
        receipts.append(
            capture_edition(root, "bls", f"{code}_{year}", payload, BLS_URL, key)
        )
    return history(code, observations, first), receipts


def collect_bea(root, table, key, *, request=get):
    if not key:
        raise Unavailable("Set BEA_API_KEY to collect NIPA histories")
    frequency, bindings = BEA[table]
    response = fetch(
        root,
        "bea",
        table,
        BEA_URL,
        request=request,
        params=dict(
            UserID=key,
            method="GetData",
            datasetname="NIPA",
            TableName=table,
            Frequency=frequency,
            Year="ALL",
            ResultFormat="JSON",
        ),
    )
    try:
        payload = response.json()
    except ValueError:
        raise ValueError(f"BEA returned invalid JSON for {table}") from None
    # BEA's Request object can echo UserID.
    results = {"BEAAPI": {"Results": payload["BEAAPI"]["Results"]}}
    frames = {
        code: history(code, parse_bea(results, table, frequency, series, line), first)
        for code, (series, line, first) in bindings.items()
    }
    return frames, [capture_edition(root, "bea", table, results, BEA_URL, key)]


def parse_census(payload, *, category, item, frequency):
    header, *rows = payload
    header = [column.lower() for column in header]
    required = {
        "cell_value",
        "category_code",
        "data_type_code",
        "seasonally_adj",
        "geo_level_code",
        "error_data",
        "time",
    }
    if not required <= set(header) or len(set(header)) != len(header):
        raise ValueError("Unexpected Census EITS response columns")
    for values in rows:
        row = dict(zip(header, values, strict=True))
        if (
            row["category_code"],
            row["data_type_code"],
            row["geo_level_code"],
            row["seasonally_adj"],
            row["error_data"],
        ) != (category, item, "US", "yes", "no"):
            raise ValueError("Unexpected Census EITS series definition")
        value = row["cell_value"]
        if value in ("", "NA", "N", "S", "X", "D", None):
            continue
        label = row["time"] if frequency == "Q" else row["time"].replace("-", "M")
        yield (
            observation_period(label.replace("-Q", "Q"), frequency),
            float(value.replace(",", "")),
        )


def census_codes(content, code):
    """Select the published national adjusted series by the dictionary descriptions."""
    from xml.etree import ElementTree as ET

    doc = ET.fromstring(content)
    categories = {
        e.attrib["code"]: e.attrib["description"] for e in doc.iter("category")
    }
    items = {e.attrib["code"]: e.attrib["description"] for e in doc.iter("data_type")}
    patterns = {
        "BUSINV": (
            r"(?:total business|manufacturing and trade|total manufacturing and trade)(?: inventories and sales)?",
            r"(?:total )?inventor(?:y|ies)(?: - monthly)?",
        ),
        "REV000000APSA": (
            r"(?:selected services total|total selected services)",
            r"(?:total )?(?:operating )?revenue.*(?:percent change.*previous quarter|quarter.to.quarter percent change)",
        ),
    }
    category_pattern, item_pattern = patterns[code]

    def matches(description, pattern):
        return re.fullmatch(pattern, description.split(": ", 1)[-1].strip(), re.I)

    pairs = {
        (e.attrib["category_code"], e.attrib["data_type_code"])
        for e in doc.iter("query_param")
        if e.attrib.get("geo_level_code") == "US"
        and e.attrib.get("error_data") == "no"
        and "yes" in e.attrib.get("seasonally_adj", "")
        and matches(categories.get(e.attrib["category_code"], ""), category_pattern)
        and matches(items.get(e.attrib["data_type_code"], ""), item_pattern)
    }
    if len(pairs) != 1:
        raise ValueError(f"Unable to verify the Census EITS definition for {code}")
    return pairs.pop()


def collect_census(root, code, today, key, *, request=get):
    key = (key or "").strip()
    if not key:
        raise Unavailable("CENSUS_API_KEY required for Census EITS data queries")
    dataset, frequency, first, category, item = CENSUS[code]
    receipts = []
    if category is None:
        dictionary_name = "mti-s" if dataset == "mtis" else dataset
        dictionary = CENSUS_DICTIONARY + dictionary_name + "-api.xml"
        content = fetch(root, "census", code, dictionary, request=request).content
        category, item = census_codes(content, code)
        receipts.append(
            capture(root, "census", code + "_definition", content, dictionary)
        )
    url = CENSUS_URL + dataset
    params = dict(
        get="cell_value,time_slot_id,category_code,data_type_code,seasonally_adj,geo_level_code,error_data",
        category_code=category,
        data_type_code=item,
        seasonally_adj="yes",
        geo_level_code="US",
        error_data="no",
        time=f"from {first[:4]} to {today.year}",
        key=key,
    )
    response = fetch(
        root, "census", code, url, request=request, params=params, allow_redirects=False
    )
    if response.is_redirect:
        raise Unavailable(f"Census EITS returned HTTP {response.status_code} at {url}")
    try:
        payload = response.json()
    except ValueError:
        raise ValueError(f"Census returned invalid JSON for {code}") from None
    rows = parse_census(payload, category=category, item=item, frequency=frequency)
    frame = history(code, rows, first)
    receipts.append(capture_edition(root, "census", code, payload, url, key))
    return frame, receipts


def collect_claims(root, today):
    from backend.markets.energy.db import Database
    from backend.markets.macro_market import publisher_vintages as archive

    records = [
        row
        for row in archive.records(Database(root), "ICSA", dated_releases=True)
        if row["source_dataset"] == "DOL-claims/ICSA"
        and row["publication_date"] <= str(today)
    ]
    latest = {}
    for _, edition in archive.editions(records):
        latest.update(edition)
    if not latest:
        raise Unavailable("No verified DOL claims releases are retained")
    frame = pd.DataFrame(
        [(day, row["value"]) for day, row in sorted(latest.items())],
        columns=["observation_date", "ICSA"],
    )
    return frame, sorted({row["receipt_path"] for row in latest.values()})
