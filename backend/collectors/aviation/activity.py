"""Strict adapters for licensed airport counts and regional operations."""

import csv
import io
import json
from datetime import date, datetime
from backend.collectors.aviation.bts import count
from backend.markets.energy.models import Series, Observation

EC_API = "https://api-data-app.eurocontrol.int/api/"
SG_API = "https://tablebuilder.singstat.gov.sg/api/table/tabledata/M650031"
CA_URL = "https://www150.statcan.gc.ca/n1/tbl/csv/23100287-eng.zip"


def definition(
    source, code, country, title, frequency, unit, metadata, facility=None, region=None
):
    return Series(
        source,
        code,
        country,
        "economy",
        "aviation",
        "flights",
        frequency,
        unit,
        title,
        facility=facility,
        region=region,
        scope=f"{source}:{code}",
        stale_after_days=7
        if frequency == "daily"
        else 30
        if frequency == "weekly"
        else 210,
        metadata={
            **metadata,
            "activity_measure": unit,
            "observed_activity": True,
            "availability": "Retrieval and first local recording dates are known; original historical publication dates are not supplied.",
            "fuel_interpretation": "Activity proxy only; no conversion to jet fuel consumption.",
        },
    )


def airport_load(envelope):
    from backend.collectors.eurostat.adapter import categories, cells
    from backend.collectors.aviation.eurostat import FILTERS

    p, airport = envelope["payload"], envelope["airport"]
    required = {"freq": "M", **FILTERS, "rep_airp": airport["code"]}
    if set(p["id"]) != {*required, "time"} or any(
        categories(p, k) != [v] for k, v in required.items()
    ):
        raise ValueError("Wrong airport/count dimensions")
    rows = {}
    for native, value, flag in cells(p):
        period = date.fromisoformat(native["time"] + "-01").isoformat()
        if period > date.today().isoformat():
            raise ValueError("Future airport month")
        rows[period] = Observation(
            period, count(value), value, "FLIGHT", {}, metadata={"status": flag}
        )
    points = [
        rows.get(month + "-01", Observation(month + "-01", None, None, "FLIGHT", {}))
        for month in categories(p, "time")
    ]
    s = definition(
        "Eurostat airports",
        "avia_paoa/" + airport["code"],
        airport["country"],
        airport["name"] + " · passenger flight departures",
        "monthly",
        "departures",
        {
            "source_url": "https://ec.europa.eu/eurostat/databrowser/view/avia_paoa/default/table",
            "licence": "Eurostat statistical data reuse with attribution",
            "licence_url": "https://ec.europa.eu/eurostat/help/copyright-notice",
            "attribution": "Eurostat, avia_paoa (https://doi.org/10.2908/avia_paoa)",
            "definition": "Reported commercial passenger flight departures; scheduled and non-scheduled.",
            "coverage_note": "Selected reporting airport only. Excludes freight-only flights. Not a country total. Derived indicators are our calculations; Eurostat is not responsible for them.",
            "retrieved_at": envelope["retrieved_at"],
            "dataset_updated_at": p.get("updated"),
        },
        airport["icao"],
    )
    yield s, points


def singapore_load(envelope):
    p = envelope["payload"]["Data"]
    if p["id"] != "M650031" or p["frequency"] != "Monthly":
        raise ValueError("Unexpected SingStat dataset")
    selected = [
        r
        for r in p["row"]
        if r["rowText"] == "Aircraft Departures" and r["uoM"] == "Number"
    ]
    if len(selected) != 1:
        raise ValueError("Missing unique aircraft departures row")
    points, seen = [], set()
    for r in selected[0]["columns"]:
        d = datetime.strptime(r["key"], "%Y %b").date().replace(day=1)
        # Table switches from Singapore civil airports to Changi in January 1989.
        if d < date(1989, 1, 1):
            continue
        if d in seen or d > date.today():
            raise ValueError("Invalid SingStat date")
        seen.add(d)
        v = count(r["value"] if r["value"] not in ("", "na", "-", "..") else None)
        points.append(Observation(d.isoformat(), v, v, "departures", {}, metadata={}))
    s = definition(
        "SingStat",
        "M650031/aircraft_departures",
        "SG",
        "Singapore Changi · aircraft departures",
        "monthly",
        "departures",
        {
            "source_url": "https://tablebuilder.singstat.gov.sg/table/TS/M650031",
            "licence": "Singapore Open Data Licence 1.0",
            "licence_url": "https://data.gov.sg/open-data-licence",
            "attribution": "Contains information from SingStat M650031, Civil Aviation Authority of Singapore, accessed "
            + envelope["retrieved_at"][:10]
            + ", under the Singapore Open Data Licence 1.0.",
            "definition": "Civil aircraft departures at Changi Airport, as reported by CAAS through SingStat.",
            "coverage_note": "Changi Airport only from January 1989; earlier all-airport observations excluded. Monthly publication, not daily activity. No agency endorsement.",
            "dataset_updated_at": p.get("dataLastUpdated"),
            "retrieved_at": envelope["retrieved_at"],
        },
        "WSSS",
    )
    yield s, sorted(points, key=lambda o: o.period)


def canada_load(envelope):
    grouped = {}
    labels = {
        "Domestic movements",
        "Transborder movements",
        "Other international movements",
    }
    for r in csv.DictReader(io.StringIO(envelope["csv"])):
        if (
            r["GEO"] != "Canada"
            or r["UOM"] != "Number"
            or r["SCALAR_FACTOR"] != "units"
        ):
            raise ValueError("Unexpected Canada units/geography")
        scope = r["Domestic and international itinerant aircraft movements"]
        d = date.fromisoformat(r["REF_DATE"])
        if scope not in labels or d > date.today():
            raise ValueError("Unexpected Canada scope/date")
        if scope in grouped.setdefault(d.isoformat(), {}):
            raise ValueError("Duplicate Canada count")
        grouped[d.isoformat()][scope] = count(r["VALUE"] or None)
    points = []
    for d, parts in sorted(grouped.items()):
        if set(parts) != labels:
            raise ValueError("Incomplete Canada categories")
        value = (
            sum(parts.values()) if all(v is not None for v in parts.values()) else None
        )
        points.append(Observation(d, value, value, "count", {}, metadata={}))
    s = definition(
        "Statistics Canada",
        "23-10-0287-01/itinerant_total",
        "CA",
        "Canada · itinerant aircraft movements at NAV CANADA towers",
        "weekly",
        "count",
        {
            "source_url": "https://www150.statcan.gc.ca/t1/tbl1/en/tv.action?pid=2310028701",
            "licence": "Statistics Canada Open Licence",
            "licence_url": "https://www.statcan.gc.ca/en/reference/licence",
            "attribution": "Statistics Canada, Table 23-10-0287-01. Derived total and indicators are our calculations, without endorsement.",
            "definition": "Domestic + transborder + other international itinerant movements. A movement is an arrival or departure, not a unique flight.",
            "coverage_note": "Canadian airports with NAV CANADA towers only; excludes local movements. Weekly source labels retained; YoY compares 52 weeks. File may lag advertised release frequency.",
            "retrieved_at": envelope["retrieved_at"],
        },
    )
    yield s, points


def eurocontrol_load(envelope):
    if not envelope.get("rights_reference") or not envelope.get(
        "allow_derived_indicators"
    ):
        raise ValueError("Eurocontrol dashboard/derived reuse rights not configured")
    points, seen = [], set()
    for row in envelope["rows"]:
        t = row["traffic"]
        sync = t["sync"]
        if (
            t["rankingCategory"] != "network"
            or row["networkType"] != "total"
            or row["dateRange"] != "DY"
        ):
            raise ValueError("Not an actual daily total (charts/averages excluded)")
        if (
            sync["dataType"] != "network-wide"
            or sync.get("country")
            or sync.get("airport")
        ):
            raise ValueError("Wrong Eurocontrol regional coverage")
        d = date.fromisoformat(t["date"][:10])
        if d in seen or d > date.today() or sync["syncDate"][:10] < d.isoformat():
            raise ValueError("Invalid/duplicate Eurocontrol day")
        seen.add(d)
        v = count(row["value"])
        points.append(
            Observation(
                d.isoformat(),
                v,
                v,
                "count",
                {},
                source_updated_at=sync["appUpdated"],
                metadata={
                    "availability_date": sync["appUpdated"][:10],
                    "availability_basis": "Latest source app update; not original historical release date",
                },
            )
        )
    s = definition(
        "EUROCONTROL",
        "network-wide/actual_daily_flights",
        None,
        "European Network · daily flights",
        "daily",
        "count",
        {
            "source_url": "https://data-app.eurocontrol.int/api",
            "licence": "Recorded use basis for this installation: "
            + envelope["rights_reference"],
            "licence_url": "https://ansperformance.eu/about/disclaimer/",
            "attribution": "EUROCONTROL",
            "definition": "Network-wide daily flight total from traffic_networks, network/total/DY. Not chart averages.",
            "coverage_note": "EUROCONTROL European network only; not global. Country overflights overlap and are never summed. Counts do not account for aircraft size or flight distance.",
            "retrieved_at": envelope["retrieved_at"],
        },
        region="Europe",
    )
    yield s, sorted(points, key=lambda o: o.period)


def qatar_load(envelope):
    meta = envelope["source_metadata"]["metas"]["default"]
    if meta.get("license_url") != "https://creativecommons.org/licenses/by/4.0/":
        raise ValueError("Changed Qatar dataset licence")
    rows = envelope["payload"]["results"]
    if len(rows) != envelope["payload"]["total_count"]:
        raise ValueError("Incomplete Qatar response")
    points, seen = [], set()
    # Since 2026-12 the dataset is long (indicator, value: 'Aircraft Movement', 'Number of Passengers', ...); it was
    # one column per measure (aircraft_movement, number_of_passengers).
    rows = [
        r
        for r in rows
        if "aircraft_movement" in r or r.get("indicator") == "Aircraft Movement"
    ]
    if not rows:
        raise ValueError("No Qatar aircraft movement rows (dataset layout changed)")
    for row in rows:
        d = (
            datetime.strptime(str(row["year"]) + " " + row["month"], "%Y %B")
            .date()
            .replace(day=1)
        )
        if d in seen or d > date.today():
            raise ValueError("Invalid/duplicate Qatar month")
        seen.add(d)
        value = count(
            row["aircraft_movement"] if "aircraft_movement" in row else row["value"]
        )
        points.append(
            Observation(d.isoformat(), value, value, "count", {}, metadata={})
        )
    s = definition(
        "Qatar CAA",
        "air-traffic-data/aircraft_movement",
        "QA",
        "Hamad International · passenger aircraft movements",
        "monthly",
        "count",
        {
            "source_url": "https://www.data.gov.qa/explore/dataset/air-traffic-data/",
            "licence": "CC BY 4.0",
            "licence_url": meta["license_url"],
            "attribution": "Qatar Civil Aviation Authority, Air Traffic Data, via Qatar Open Data. Derived indicators are our calculations, without endorsement.",
            "definition": "Passenger aircraft landings and takeoffs at Hamad International Airport, per dataset field definition.",
            "coverage_note": "Single airport; passenger aircraft movements only. Not unique flights or national activity. Publication can lag the advertised monthly frequency; check the latest numeric observation and freshness status.",
            "retrieved_at": envelope["retrieved_at"],
            "dataset_updated_at": meta.get("modified"),
        },
        "OTHH",
    )
    yield s, sorted(points, key=lambda p: p.period)


LOADERS = {
    "Eurostat airports": airport_load,
    "SingStat": singapore_load,
    "Statistics Canada": canada_load,
    "EUROCONTROL": eurocontrol_load,
    "Qatar CAA": qatar_load,
}


def load(content):
    envelope = json.loads(content)
    if envelope.get("schema_version") != 1:
        raise ValueError("Invalid activity snapshot")
    batches = list(LOADERS[envelope["source"]](envelope))
    if not batches or any(
        not points or not any(p.value is not None for p in points)
        for _, points in batches
    ):
        raise ValueError("Empty activity snapshot")
    yield from batches
