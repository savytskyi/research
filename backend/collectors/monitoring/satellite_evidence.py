"""Thermal detections, humanitarian disaster alerts and annual flare context.

All three are evidence, never operating-state or production estimates. Reuses
the physical layer's raw hashes, locks, immutable generations and common fields.
"""

import csv
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import io
import json
import math
import os
from pathlib import Path
import re
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlsplit
from bs4 import BeautifulSoup

import pandas as pd
from shapely.geometry import Point, box
from backend.collectors.monitoring.copernicus import polygon
from backend.collectors.monitoring.official_store import (
    digest,
    read_json,
    utc_timestamp,
)
from backend.common.file_lock import locked
from backend.collectors.monitoring.provider_state import (
    ProviderResult,
    report_noncollection,
)
from backend.collectors.monitoring.schemas import EVIDENCE_COLUMNS
from backend.storage.path_io import data_digest, read_dataset_csv
from backend.storage.path_io import atomic_write_bytes, atomic_write_csv
from backend.common.common import atomic_write_json, utc_now
from backend.common.http import get
from backend.common.quota import (
    Journal,
    Limit,
    Quota,
    QuotaExhausted,
    COMPLETE,
    PARTIAL_BUDGET,
    PARTIAL_QUOTA,
    ERROR,
    retry_after,
    status_code,
)

from backend.common.data_providers import collection_url, require

FIRMS = "https://firms.modaps.eosdis.nasa.gov/api"
FIRMS_KEY_STATUS = "https://firms.modaps.eosdis.nasa.gov/mapserver/mapkey_status/"
# 5,000 transactions per 10-minute interval per MAP_KEY; stop at 90%. A transaction is not
# always one HTTP request, so the provider's own count (map-key status) bounds each run too.
FIRMS_LIMIT = Limit("transactions", 600, 5000)
GDACS = "https://www.gdacs.org/xml/rss.xml"
FLARE_PAGE = (
    "https://www.worldbank.org/en/programs/gasflaringreduction/global-flaring-data"
)
FLARES = (
    "https://thedocs.worldbank.org/en/doc/b34e0c054bb3fe3695e70154c28eef3f-0400072026/"
    "related/Flare-Volume-Estimates-by-individual-Flare-Location-2012-2025.xlsx"
)
PRODUCTS = {
    "VIIRS_NOAA20_NRT",
    "VIIRS_NOAA21_NRT",
    "VIIRS_SNPP_NRT",
    "VIIRS_NOAA20_SP",
    "VIIRS_SNPP_SP",
}
SOURCES = ("firms", "gdacs", "flare_context")
METHOD = "satellite-evidence-v1"
NOTES = (
    "Thermal anomaly is not proof of an explosion. Flaring is not oil production. "
    "Absence of detection does not establish normal operation. News mentions are not "
    "independent physical confirmation. No throughput or production estimate."
)
COLUMNS = tuple(
    dict.fromkeys(
        EVIDENCE_COLUMNS
        + (
            "retrieved_at",
            "roi_id",
            "roi_sha256",
            "roi_json",
            "product",
            "latitude",
            "longitude",
            "confidence",
            "frp_mw",
            "scan_km",
            "track_km",
            "daynight",
            "processing_version",
            "event_type",
            "alert_level",
            "alert_score",
            "severity",
            "severity_unit",
            "spatial_match",
            "location_precision",
            "value",
            "unit",
            "title",
            "native_json",
            "content_sha256",
            "methodology_id",
        )
    )
)
COVERAGE_COLUMNS = (
    "source",
    "product",
    "roi_id",
    "roi_sha256",
    "date",
    "queried_at",
    "settled",
    "raw_path",
    "raw_sha256",
    "coverage_kind",
    "detection_record_ids_json",
)
INDICATOR_COLUMNS = (
    "source",
    "product",
    "roi_id",
    "roi_sha256",
    "as_of_at",
    "status",
    "current_start",
    "current_end",
    "baseline_start",
    "baseline_end",
    "current_days",
    "baseline_days",
    "current_count",
    "baseline_count",
    "current_daily_mean",
    "baseline_daily_mean",
    "difference",
    "ratio",
    "current_frp_mw_sum",
    "baseline_frp_mw_sum",
    "evidence_revision_ids_json",
    "methodology_id",
    "limitations",
    "source_record_id",
    "current_value",
    "baseline_value",
    "unit",
)
NON_SEMANTIC = {
    "record_id",
    "revision_id",
    "supersedes_revision_id",
    "content_sha256",
    "retrieved_at",
    "downloaded_at",
    "available_at",
    "raw_path",
    "raw_sha256",
}


def semantic_hash(r):
    return digest({k: v for k, v in r.items() if k not in NON_SEMANTIC})


def number(value, low=None, high=None):
    result = float(value)
    if (
        not math.isfinite(result)
        or (low is not None and result < low)
        or (high is not None and result > high)
    ):
        raise ValueError("Invalid finite numeric value")
    return result


def regions(root, config):
    """Version the complete geometry and provenance; never mix changed ROIs."""
    rois = list(config["rois"])
    for spec in config.get("reuse", []):
        data = read_json(root / spec["file"])
        rows = data[spec["key"]]
        for row in rows:
            if row["id"] not in spec["ids"]:
                continue
            row = dict(row)
            if "geometry" not in row:
                row["geometry"] = box(*row["bbox"]).__geo_interface__
                row["geometry_method"] = (
                    "Existing NOAA weather analysis corridor; not a facility boundary."
                )
                row["references"] = [
                    {
                        "url": "https://www.nhc.noaa.gov/gis/",
                        "purpose": row["geometry_method"],
                    }
                ]
            row.setdefault("asset_id", "")
            row.setdefault("region_id", row["id"])
            rois.append(row)
        if set(spec["ids"]) - {r["id"] for r in rows}:
            raise ValueError("Unknown reused ROI")
    if not rois or len({r["id"] for r in rois}) != len(rois):
        raise ValueError("Duplicate or empty ROIs")
    for roi in rois:
        polygon(roi["geometry"])
        if not roi.get("geometry_method") or not roi.get("references"):
            raise ValueError("Coordinate provenance required")
    if config["firms_product"] not in PRODUCTS:
        raise ValueError("Unsupported FIRMS product")
    url = urlsplit(config["flare_workbook_url"])
    if (
        url.scheme != "https"
        or url.netloc != "thedocs.worldbank.org"
        or not url.path.endswith(".xlsx")
    ):
        raise ValueError("Expected official World Bank workbook URL")
    if (
        any(type(config[k]) is not int for k in ("initial_days", "max_requests"))
        or not 1 <= config["initial_days"] <= 120
        or not 1 <= config["max_requests"] <= 2000
    ):
        raise ValueError("Invalid collection budget")
    limit = config.get("display_limit_per_roi", 100)
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("Invalid frontend display limit")
    return rois


def discover_flare_workbook(content):
    candidates = []
    for a in BeautifulSoup(content, "html.parser").find_all("a", href=True):
        url = urljoin(FLARE_PAGE, a["href"])
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.netloc != "thedocs.worldbank.org"
            or not parts.path.lower().endswith(".xlsx")
        ):
            continue
        # Publication directories can name the following year; rank dataset
        # coverage from the link text and filename, not the upload directory.
        label = a.get_text(" ", strip=True) + " " + parts.path.rsplit("/", 1)[-1]
        if "individual" not in label.lower() or "flare" not in label.lower():
            continue
        years = re.findall(r"20\d{2}", label)
        if years:
            candidates.append((max(map(int, years)), url))
    if not candidates:
        raise ValueError("No official individual-flare workbook link found")
    newest = max(y for y, _ in candidates)
    urls = {url for year, url in candidates if year == newest}
    if len(urls) != 1:
        raise ValueError("Ambiguous latest flare workbook")
    return urls.pop()


def metadata(root, source, response, captured, url):
    # Explicit URL, never response.url: the FIRMS API key is in the URL path.
    h = digest(response.content)
    rel = f"data/raw/{source}/payloads/{h}.bin"
    if not (root / rel).exists():
        atomic_write_bytes(root / rel, response.content)
    return dict(
        raw_path=rel,
        raw_sha256=h,
        source_url=url,
        retrieved_at=captured,
        downloaded_at=captured,
        available_at=captured,
        availability_quality="captured",
    )


def row(source, native_id, native, roi, meta, observed, **fields):
    r = dict.fromkeys(COLUMNS, "")
    r.update(
        meta,
        schema_version="1",
        source=source,
        source_record_id=str(native_id),
        source_class={
            "firms": "satellite_thermal_detection",
            "gdacs": "disaster_alert",
            "flare_context": "satellite_annual_flare_estimate",
        }[source],
        roi_id=roi["id"],
        roi_sha256=digest(roi),
        roi_json=json.dumps(roi, sort_keys=True),
        asset_id=roi.get("asset_id", ""),
        region_id=roi.get("region_id", roi["id"]),
        observed_at=observed,
        observation_date=observed[:10],
        time_precision="minute",
        native_json=json.dumps(native, sort_keys=True, ensure_ascii=False),
        methodology_id=METHOD,
        quality_flag="manual_review",
        quality_notes=NOTES,
    )
    r.update(fields)
    r["record_id"] = source + ":" + digest([native_id, r["roi_sha256"], r["product"]])
    r = {k: str(v) if v is not None else "" for k, v in r.items()}
    r["content_sha256"] = semantic_hash(r)
    return r


def parse_firms(content, roi, meta, product, start, end):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
    required = {
        "latitude",
        "longitude",
        "acq_date",
        "acq_time",
        "satellite",
        "instrument",
        "confidence",
        "frp",
        "scan",
        "track",
        "version",
        "daynight",
    }
    if not required <= set(reader.fieldnames or []):
        raise ValueError("FIRMS error body or incompatible CSV header")
    result = []
    geom = polygon(roi["geometry"])
    for p in reader:
        lat, lon = number(p["latitude"], -90, 90), number(p["longitude"], -180, 180)
        t = p["acq_time"].zfill(4)
        observed = (
            datetime.strptime(p["acq_date"] + t, "%Y-%m-%d%H%M")
            .replace(tzinfo=timezone.utc)
            .isoformat()
        )
        if not start <= observed[:10] <= end or utc_timestamp(observed) > utc_timestamp(
            meta["retrieved_at"]
        ):
            raise ValueError("Out-of-window FIRMS acquisition")
        if (
            p["confidence"] not in ("l", "n", "h")
            or p["instrument"] != "VIIRS"
            or p["daynight"] not in ("D", "N")
        ):
            raise ValueError("Unexpected VIIRS quality fields")
        platforms = {
            "NOAA20": {"N20", "1"},
            "NOAA21": {"N21", "2"},
            "SNPP": {"N", "S-NPP", "Suomi NPP"},
        }
        if p["satellite"] not in platforms[product.split("_")[1]]:
            raise ValueError("VIIRS platform does not match requested product")
        # NRT feeds also carry provisional ultra-real-time (URT) detections that NRT later
        # reprocesses; keep only NRT so one fire is not counted twice.
        if "URT" in p["version"].upper() and product.endswith("_NRT"):
            continue
        if ("NRT" in p["version"].upper()) != product.endswith("_NRT"):
            raise ValueError("VIIRS processing stream does not match requested product")
        frp = number(p["frp"], 0) if p["frp"] else ""
        scan, track = number(p["scan"], 0), number(p["track"], 0)
        if not geom.covers(Point(lon, lat)):
            continue
        identity = [
            p["satellite"],
            p["instrument"],
            observed,
            p["latitude"],
            p["longitude"],
        ]
        result.append(
            row(
                "firms",
                digest(identity),
                p,
                roi,
                meta,
                observed,
                product=product,
                latitude=lat,
                longitude=lon,
                confidence=p["confidence"],
                frp_mw=frp,
                scan_km=scan,
                track_km=track,
                daynight=p["daynight"],
                processing_version=p["version"],
                event_type="thermal_anomaly",
                spatial_match="pixel_center_in_roi",
                location_precision="VIIRS nominal 375 m; scan/track vary",
            )
        )
    return result


NS = {"g": "http://www.gdacs.org", "geo": "http://www.w3.org/2003/01/geo/wgs84_pos#"}


def parse_gdacs(content, rois, meta):
    if b"<!DOCTYPE" in content.upper() or b"<!ENTITY" in content.upper():
        raise ValueError("DTD/entity declarations forbidden")
    tree = ET.fromstring(content.decode("utf-8-sig"))
    if tree.tag != "rss" or tree.find("channel") is None:
        raise ValueError("Invalid GDACS RSS")
    published = tree.findtext("channel/pubDate")
    feed_at = parsedate_to_datetime(published).astimezone(timezone.utc).isoformat()
    if utc_timestamp(feed_at) > utc_timestamp(meta["retrieved_at"]) + timedelta(
        minutes=10
    ):
        raise ValueError("Future GDACS feed")
    result = []
    for item in tree.findall("channel/item"):

        def val(name):
            return item.findtext(name, "", NS).strip()

        native = {
            k: val("g:" + k)
            for k in (
                "eventid",
                "episodeid",
                "eventtype",
                "alertlevel",
                "alertscore",
                "fromdate",
                "todate",
                "datemodified",
                "iscurrent",
                "bbox",
            )
        }
        native.update(
            title=val("title"),
            published=val("pubDate"),
            latitude=val(".//geo:lat"),
            longitude=val(".//geo:long"),
        )
        if (
            not native["eventid"].isdigit()
            or not native["episodeid"].isdigit()
            or native["eventtype"] not in ("EQ", "TC", "FL", "WF", "DR", "VO", "TS")
        ):
            raise ValueError("Missing GDACS identity")
        lat, lon = (
            number(native["latitude"], -90, 90),
            number(native["longitude"], -180, 180),
        )
        observed = (
            parsedate_to_datetime(native["fromdate"])
            .astimezone(timezone.utc)
            .isoformat()
        )
        ended = (
            parsedate_to_datetime(native["todate"]).astimezone(timezone.utc).isoformat()
        )
        pub = (
            parsedate_to_datetime(native["published"])
            .astimezone(timezone.utc)
            .isoformat()
        )
        if utc_timestamp(observed) > utc_timestamp(
            meta["retrieved_at"]
        ) or utc_timestamp(ended) < utc_timestamp(observed):
            raise ValueError("Invalid GDACS interval")
        severity = item.find("g:severity", NS)
        native["severity"] = dict(severity.attrib) if severity is not None else {}
        extent = None
        if native["bbox"]:
            west, east, south, north = map(float, native["bbox"].split())
            if (
                -180 <= west < east <= 180
                and -90 <= south < north <= 90
                and east - west < 180
            ):
                extent = box(west, south, east, north)
        for roi in rois:
            geom = polygon(roi["geometry"])
            match = (
                "event_point_in_roi"
                if geom.covers(Point(lon, lat))
                else (
                    "source_bbox_intersects_roi"
                    if extent is not None and extent.intersects(geom)
                    else ""
                )
            )
            if not match:
                continue
            url = f"https://www.gdacs.org/report.aspx?eventtype={native['eventtype']}&eventid={native['eventid']}"
            result.append(
                row(
                    "gdacs",
                    ":".join(native[k] for k in ("eventtype", "eventid", "episodeid")),
                    native,
                    roi,
                    {**meta, "source_url": url},
                    observed,
                    observation_end_at=ended,
                    time_precision="second",
                    product="gdacs_rss",
                    published_at=pub,
                    latitude=lat,
                    longitude=lon,
                    event_type=native["eventtype"],
                    alert_level=native["alertlevel"],
                    alert_score=number(native["alertscore"], 0),
                    severity=native["severity"].get("value", ""),
                    severity_unit=native["severity"].get("unit", ""),
                    title=native["title"],
                    spatial_match=match,
                    location_precision="Event point/bounding box; not asset damage or a verified impact footprint",
                )
            )
    return result, feed_at


def parse_flares(content, rois, meta):
    df = pd.read_excel(
        io.BytesIO(content), sheet_name="Dashboard_file", keep_default_na=False
    )
    if not {"id", "lat", "lon", "Year", "Country", "Field name", "BCM"} <= set(
        df.columns
    ):
        raise ValueError("Unexpected World Bank flare workbook schema")
    # Shared/neutral-zone sites occur once per country attribution in the source.
    # Collapse only equal physical estimates; preserve all country labels.
    physical = {}
    for p in df.to_dict("records"):
        key = (str(p["id"]), p["Year"])
        signature = (p["lat"], p["lon"], p["BCM"])
        if key in physical:
            prior = physical[key]
            if signature != (prior["lat"], prior["lon"], prior["BCM"]):
                raise ValueError("Conflicting estimates for the same flare site/year")
            prior["Country"] = sorted(set(prior["Country"] + [p["Country"]]))
        else:
            physical[key] = {**p, "Country": [p["Country"]]}
    result = []
    geoms = [(r, polygon(r["geometry"])) for r in rois]
    seen = set()
    for p in physical.values():
        lat, lon = number(p["lat"], -90, 90), number(p["lon"], -180, 180)
        year = int(number(p["Year"], 2012, 2100))
        if float(p["Year"]) != year or year >= utc_timestamp(meta["retrieved_at"]).year:
            raise ValueError("Invalid annual flare year")
        key = (str(p["id"]), year)
        if key in seen:
            raise ValueError("Duplicate site/year in flare workbook")
        seen.add(key)
        if p["BCM"] == "":
            continue  # A blank estimate is unknown, not zero.
        volume = number(p["BCM"], 0)
        native = {
            k: p[k]
            for k in ("id", "lat", "lon", "Year", "Country", "Field name", "BCM")
        }
        for roi, geom in geoms:
            if not geom.covers(Point(lon, lat)):
                continue
            result.append(
                row(
                    "flare_context",
                    f"{p['id']}:{year}",
                    native,
                    roi,
                    meta,
                    f"{year}-01-01T00:00:00+00:00",
                    observation_end_at=f"{year}-12-31T23:59:59+00:00",
                    time_precision="year",
                    product="world_bank_gfmr_annual",
                    latitude=lat,
                    longitude=lon,
                    event_type="annual_flare_estimate",
                    value=volume,
                    unit="bcm_flared_gas/year",
                    title=str(p["Field name"]) or str(p["id"]),
                    spatial_match="flare_site_in_roi",
                    location_precision="World Bank flare-site centroid; field metadata may be outdated",
                )
            )
    return result


def gdacs_history(root, rois, config, coverage, captured, fetch):
    days = config.get("gdacs_history_days", 0)
    if not days:
        return [], []
    if type(days) is not int or not 1 <= days <= 3650:
        raise ValueError("Invalid GDACS history window")
    max_pages = config.get("gdacs_max_pages", 30)
    if type(max_pages) is not int or not 1 <= max_pages <= 100:
        raise ValueError("Invalid GDACS pagination budget")
    end = utc_timestamp(captured).date()
    completed = [
        c["date"]
        for c in coverage
        if c["product"] == "gdacs_search"
        and c["roi_sha256"] == digest(rois)
        and c["coverage_kind"] == "complete_paginated_search"
    ]
    start = end - timedelta(days=days)
    if completed:
        start = max(
            start, datetime.fromisoformat(max(completed)).date() - timedelta(days=7)
        )
    url = "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
    rows, polls, seen = [], [], set()
    for page in range(1, max_pages + 1):
        response = fetch(
            url,
            params=dict(
                fromdate=start.isoformat(),
                todate=end.isoformat(),
                eventlist="EQ;TC;FL;WF;DR;VO",
                alertlevel="green;orange;red",
                pagenumber=page,
                pagesize=100,
            ),
            timeout=60,
        )
        data = json.loads(response.content)
        if data.get("type") != "FeatureCollection" or not isinstance(
            data.get("features"), list
        ):
            raise ValueError("Malformed GDACS history page")
        fingerprint = digest(data["features"])
        if data["features"] and fingerprint in seen:
            raise ValueError("Repeated GDACS history page")
        seen.add(fingerprint)
        meta = metadata(root, "gdacs", response, captured, url)
        for feature in data["features"]:
            p = feature["properties"]
            geom = feature["geometry"]
            if geom["type"] != "Point" or len(geom["coordinates"]) != 2:
                raise ValueError("Unsupported GDACS event geometry")
            lon, lat = (
                number(geom["coordinates"][0], -180, 180),
                number(geom["coordinates"][1], -90, 90),
            )

            def timestamp(v):
                dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
                return (
                    dt.replace(tzinfo=timezone.utc)
                    if dt.tzinfo is None
                    else dt.astimezone(timezone.utc)
                ).isoformat()

            observed, ended = timestamp(p["fromdate"]), timestamp(p["todate"])
            if utc_timestamp(observed) > utc_timestamp(captured) or utc_timestamp(
                ended
            ) < utc_timestamp(observed):
                raise ValueError("Invalid GDACS history event interval")
            kind, eventid, episodeid = (
                str(p["eventtype"]),
                str(p["eventid"]),
                str(p["episodeid"]),
            )
            if (
                kind not in ("EQ", "TC", "FL", "WF", "DR", "VO", "TS")
                or not eventid.isdigit()
                or not episodeid.isdigit()
            ):
                raise ValueError("Invalid GDACS history identity")
            severity = p.get("severitydata") or {}
            for roi in rois:
                if not polygon(roi["geometry"]).covers(Point(lon, lat)):
                    continue  # Search event centroids are not hazard impact footprints.
                rows.append(
                    row(
                        "gdacs",
                        f"{kind}:{eventid}:{episodeid}",
                        feature,
                        roi,
                        {
                            **meta,
                            "source_url": f"https://www.gdacs.org/report.aspx?eventtype={kind}&eventid={eventid}",
                        },
                        observed,
                        observation_end_at=ended,
                        time_precision="second",
                        product="gdacs_search",
                        latitude=lat,
                        longitude=lon,
                        event_type=kind,
                        alert_level=p.get("alertlevel", ""),
                        alert_score=number(p["alertscore"], 0),
                        severity=severity.get("severity", ""),
                        severity_unit=severity.get("severityunit", ""),
                        title=p.get("name", ""),
                        spatial_match="event_point_in_roi",
                        location_precision="Historical event centroid; impact footprint unknown",
                    )
                )
        polls.append(
            dict(
                source="gdacs",
                product="gdacs_search",
                roi_id="configured_rois",
                roi_sha256=digest(rois),
                date=end.isoformat(),
                queried_at=captured,
                settled="false",
                raw_path=meta["raw_path"],
                raw_sha256=meta["raw_sha256"],
                detection_record_ids_json="[]",
                coverage_kind="complete_paginated_search",
            )
        )
        if len(data["features"]) < 100:
            return rows, polls
    raise ValueError(
        "GDACS history pagination limit reached; history checkpoint not advanced"
    )


def latest(rows):
    return list({r["record_id"]: r for r in rows}.values())


def add_revisions(previous, incoming):
    result = list(previous)
    known = {r["record_id"]: r for r in previous}
    for r in incoming:
        prior = known.get(r["record_id"])
        if prior and prior["content_sha256"] == r["content_sha256"]:
            continue
        r = dict(r, supersedes_revision_id=prior["revision_id"] if prior else "")
        r["revision_id"] = (
            r["record_id"]
            + ":"
            + digest([r["supersedes_revision_id"], r["content_sha256"]])
        )
        result.append(r)
        known[r["record_id"]] = r
    return result


def indicators(rows, coverage, rois, product, now):
    """Compare seven settled query days with the preceding 28, same sensor/ROI.

    Query completeness does NOT measure cloud-free views or satellite overpasses.
    Therefore even a complete series is a detection-count indicator, not activity.
    """
    end = (utc_timestamp(now) - timedelta(days=3)).date()
    current_start, baseline_start = end - timedelta(days=6), end - timedelta(days=34)
    baseline_end = current_start - timedelta(days=1)
    out = []
    for roi in rois:
        rh = digest(roi)
        days = {
            c["date"]
            for c in coverage
            if c["roi_sha256"] == rh
            and c["product"] == product
            and c["settled"] == "true"
        }
        cdays = sum(
            (current_start + timedelta(days=i)).isoformat() in days for i in range(7)
        )
        bdays = sum(
            (baseline_start + timedelta(days=i)).isoformat() in days for i in range(28)
        )
        current_records = {
            rid
            for c in coverage
            if c["roi_sha256"] == rh
            and c["product"] == product
            and c["settled"] == "true"
            for rid in json.loads(c["detection_record_ids_json"])
        }
        selected = [
            r
            for r in latest(rows)
            if r["record_id"] in current_records
            and r["roi_sha256"] == rh
            and r["product"] == product
            and r["confidence"] in ("n", "h")
            and r["observation_date"] in days
        ]
        current = [
            r
            for r in selected
            if current_start.isoformat() <= r["observation_date"] <= end.isoformat()
        ]
        baseline = [
            r
            for r in selected
            if baseline_start.isoformat()
            <= r["observation_date"]
            <= baseline_end.isoformat()
        ]
        complete = cdays == 7 and bdays == 28
        r = dict.fromkeys(INDICATOR_COLUMNS, "")
        r.update(
            source="firms",
            product=product,
            roi_id=roi["id"],
            roi_sha256=rh,
            as_of_at=now,
            status="query_complete" if complete else "insufficient_query_history",
            current_start=current_start.isoformat(),
            current_end=end.isoformat(),
            baseline_start=baseline_start.isoformat(),
            baseline_end=baseline_end.isoformat(),
            current_days=str(cdays),
            baseline_days=str(bdays),
            methodology_id=METHOD,
            limitations="Same-product nominal/high confidence pixel counts; overlapping ROIs must not be summed. "
            "Query completeness is not clear-sky/overpass coverage. FRP sums are sampled MW, not energy. "
            + NOTES,
            evidence_revision_ids_json=json.dumps(
                [v["revision_id"] for v in current + baseline]
            ),
        )
        if complete:
            a, b = len(current) / 7, len(baseline) / 28
            r.update(
                current_count=str(len(current)),
                baseline_count=str(len(baseline)),
                current_daily_mean=str(a),
                baseline_daily_mean=str(b),
                difference=str(a - b),
                ratio=str(a / b) if b else "",
                current_frp_mw_sum=str(sum(float(v["frp_mw"]) for v in current))
                if all(v["frp_mw"] for v in current)
                else "",
                baseline_frp_mw_sum=str(sum(float(v["frp_mw"]) for v in baseline))
                if all(v["frp_mw"] for v in baseline)
                else "",
            )
        out.append(r)
    return out


def read_tables(root, source):
    base = root / "data/clean" / source
    manifest = read_json(base / "current.json")
    if manifest is None:
        return {name: [] for name in ("observations", "coverage", "indicators")}
    result = {}
    if not {"observations", "coverage", "indicators"} <= set(manifest["files"]) or set(
        manifest["files"]
    ) - {
        "observations",
        "coverage",
        "indicators",
        "display_observations",
        "display_indicators",
        "display_coverage",
    }:
        raise ValueError("Incomplete evidence generation")
    for name, entry in manifest["files"].items():
        path = (root / entry["path"]).resolve()
        if (
            not path.is_relative_to((base / "versions").resolve())
            or data_digest(path) != entry["sha256"]
        ):
            raise ValueError("Evidence snapshot path/checksum mismatch")
        frame = read_dataset_csv(path, dtype=str, keep_default_na=False)
        expected = {
            "observations": COLUMNS,
            "coverage": COVERAGE_COLUMNS,
            "indicators": INDICATOR_COLUMNS,
            "display_observations": COLUMNS + ("collection_membership",),
            "display_indicators": INDICATOR_COLUMNS,
            "display_coverage": tuple(
                c for c in COVERAGE_COLUMNS if c != "detection_record_ids_json"
            ),
        }[name]
        if list(frame.columns) != list(expected):
            raise ValueError("Evidence CSV header mismatch")
        parsed = frame.to_dict("records")
        if not name.startswith("display_"):
            result[name] = parsed
    return result


def validate(root, source, tables):
    ids, chains = set(), {}
    hashes = {}
    for r in tables["observations"]:
        if set(r) != set(COLUMNS) or r["source"] != source:
            raise ValueError("Evidence schema/ownership mismatch")
        if r["revision_id"] in ids or r["supersedes_revision_id"] != chains.get(
            r["record_id"], ""
        ):
            raise ValueError("Invalid revision chain")
        expected = (
            r["record_id"]
            + ":"
            + digest([r["supersedes_revision_id"], r["content_sha256"]])
        )
        if (
            r["revision_id"] != expected
            or digest(json.loads(r["roi_json"])) != r["roi_sha256"]
            or semantic_hash(r) != r["content_sha256"]
        ):
            raise ValueError("Invalid evidence identity/geometry")
        number(r["latitude"], -90, 90)
        number(r["longitude"], -180, 180)
        if utc_timestamp(r["observed_at"]) > utc_timestamp(r["available_at"]):
            raise ValueError("Evidence precedes observation")
        ids.add(r["revision_id"])
        chains[r["record_id"]] = r["revision_id"]
    for r in tables["observations"] + tables["coverage"]:
        path = (root / r["raw_path"]).resolve()
        if not path.is_relative_to((root / "data/raw" / source / "payloads").resolve()):
            raise ValueError("Unsafe evidence raw path")
        if path not in hashes:
            hashes[path] = data_digest(path)
        if hashes[path] != r["raw_sha256"]:
            raise ValueError("Raw evidence checksum mismatch")
    record_ids = {r["record_id"] for r in tables["observations"]}
    for c in tables["coverage"]:
        if (
            set(c) != set(COVERAGE_COLUMNS)
            or c["source"] != source
            or c["settled"] not in ("true", "false")
        ):
            raise ValueError("Invalid query coverage schema")
        if set(json.loads(c["detection_record_ids_json"])) - record_ids:
            raise ValueError("Coverage references missing detections")
    for r in tables["indicators"]:
        if set(r) != set(INDICATOR_COLUMNS) or r["source"] != source:
            raise ValueError("Invalid indicator schema/ownership")
        for field in (
            "current_days",
            "baseline_days",
            "current_count",
            "baseline_count",
            "current_daily_mean",
            "baseline_daily_mean",
            "difference",
            "ratio",
            "current_frp_mw_sum",
            "baseline_frp_mw_sum",
            "current_value",
            "baseline_value",
        ):
            if r[field] != "":
                number(r[field])
        if set(json.loads(r["evidence_revision_ids_json"])) - ids:
            raise ValueError("Indicator references missing evidence")


def annual_changes(rows, rois, now, active_ids=None):
    allowed = {digest(r) for r in rois}
    groups = {}
    for r in latest(rows):
        if r["roi_sha256"] in allowed and (
            active_ids is None or r["record_id"] in active_ids
        ):
            key = (r["roi_sha256"], json.loads(r["native_json"])["id"])
            groups.setdefault(key, {})[int(r["observation_date"][:4])] = r
    result = []
    for years in groups.values():
        year = max(years)
        r, prior = years[year], years.get(year - 1)
        v = dict.fromkeys(INDICATOR_COLUMNS, "")
        v.update(
            source="flare_context",
            product=r["product"],
            roi_id=r["roi_id"],
            roi_sha256=r["roi_sha256"],
            as_of_at=now,
            status="historical_yoy" if prior else "missing_prior_year",
            source_record_id=json.loads(r["native_json"])["id"],
            current_start=r["observed_at"],
            current_end=r["observation_end_at"],
            baseline_start=prior["observed_at"] if prior else "",
            baseline_end=prior["observation_end_at"] if prior else "",
            current_value=r["value"],
            baseline_value=prior["value"] if prior else "",
            unit=r["unit"],
            difference=str(float(r["value"]) - float(prior["value"])) if prior else "",
            ratio=str(float(r["value"]) / float(prior["value"]))
            if prior and float(prior["value"])
            else "",
            evidence_revision_ids_json=json.dumps(
                [r["revision_id"]] + ([prior["revision_id"]] if prior else [])
            ),
            methodology_id=METHOD,
            limitations="Same flare site and ROI; annual source estimates, not current operations. "
            + NOTES,
        )
        result.append(v)
    return result


def bounded_display(rows, limit):
    counts, result = {}, []
    for r in sorted(
        rows,
        key=lambda r: (
            r.get("observed_at", r.get("current_end", "")),
            r.get("record_id", r.get("source_record_id", "")),
        ),
        reverse=True,
    ):
        key = (r["roi_sha256"], r["product"])
        counts[key] = counts.get(key, 0) + 1
        if counts[key] <= limit:
            result.append(r)
    return result


def publish(
    root, source, tables, captured, active_ids=None, display_limit=100, active_rois=None
):
    validate(root, source, tables)
    gen = uuid.uuid4().hex
    files = {}
    for name, cols in [
        ("observations", COLUMNS),
        ("coverage", COVERAGE_COLUMNS),
        ("indicators", INDICATOR_COLUMNS),
    ]:
        rel = f"data/clean/{source}/versions/{gen}/{name}.csv"
        atomic_write_csv(pd.DataFrame(tables[name], columns=cols), root / rel)
        files[name] = dict(path=rel, sha256=data_digest(root / rel))
    if source == "firms":
        active_ids = {
            rid
            for c in tables["coverage"]
            for rid in json.loads(c["detection_record_ids_json"])
        }
    display = [
        {
            **r,
            "collection_membership": (
                "annual_history"
                if active_ids is None or r["record_id"] in active_ids
                else "historical_not_in_latest_workbook"
            )
            if source == "flare_context"
            else "present_in_latest_query"
            if active_ids is not None and r["record_id"] in active_ids
            else "historical_not_in_latest_query",
        }
        for r in latest(tables["observations"])
        if active_rois is None or r["roi_sha256"] in active_rois
    ]
    for name, rows, cols in [
        ("display_observations", display, COLUMNS + ("collection_membership",)),
        ("display_indicators", tables["indicators"], INDICATOR_COLUMNS),
    ]:
        rel = f"data/clean/{source}/versions/{gen}/{name}.csv"
        atomic_write_csv(
            pd.DataFrame(bounded_display(rows, display_limit), columns=cols), root / rel
        )
        files[name] = dict(path=rel, sha256=data_digest(root / rel))
    rel = f"data/clean/{source}/versions/{gen}/display_coverage.csv"
    cols = tuple(c for c in COVERAGE_COLUMNS if c != "detection_record_ids_json")
    atomic_write_csv(pd.DataFrame(tables["coverage"], columns=cols), root / rel)
    files["display_coverage"] = dict(path=rel, sha256=data_digest(root / rel))
    atomic_write_json(
        dict(schema_version=1, source=source, created_at=captured, files=files),
        root / f"data/clean/{source}/current.json",
    )


def firms_key_status(key):
    """(limit, used) in the current 10-minute interval from the FIRMS map-key status, or None."""
    try:
        import requests

        body = requests.get(
            collection_url(FIRMS_KEY_STATUS), params={"MAP_KEY": key}, timeout=(10, 30)
        ).json()
        return int(body["transaction_limit"]), int(
            body.get("current_transactions") or 0
        )
    except Exception:
        return None  # advisory only; the local window counter still applies


def firms_quota_error(response):
    content = getattr(response, "content", b"")
    return status_code(response) == 429 or (
        isinstance(content, bytes) and b"transaction limit" in content[:500].lower()
    )


def firms_fetch(fetch, quota, url):
    """One FIRMS call through the quota: short Retry-After retried once, quota errors stop FIRMS."""
    for attempt in range(2):
        quota.acquire(transactions=1)
        try:
            response = fetch(
                url,
                timeout=45,
                **({"retry_rate_limited": False} if fetch is get else {}),
            )
        except Exception as exc:
            limited = getattr(exc, "response", None)
            if limited is None or status_code(limited) != 429:
                raise
            response = limited
        if not firms_quota_error(response):
            return response
        delay = retry_after(getattr(response, "headers", None))
        if delay is not None and delay <= 5 and attempt == 0:
            quota.throttled(delay, "FIRMS HTTP 429")
            continue
        # Never wait for the 10-minute reset: fill the window so this run stops FIRMS cleanly.
        quota.exhaust(
            "FIRMS transaction limit reached for this 10-minute interval",
            "transactions",
            delay if delay is not None and delay > 5 else None,
        )


def sync(root, source, config, fetch=get, now=None, key_status=None):
    require("eog" if source == "flare_context" else source, root)
    captured = now or utc_now()
    now_dt = utc_timestamp(captured)
    rois = regions(root, config)
    atomic_write_json(
        dict(
            prepared_at=captured,
            rois=[{**r, "roi_sha256": digest(r)} for r in rois],
            coverage_gaps=config.get("coverage_gaps", []),
        ),
        root / "data/derived/satellite_evidence_regions.json",
    )
    key = os.getenv("FIRMS_MAP_KEY", "")
    if source == "firms" and not key:
        report_noncollection(
            root,
            source,
            ProviderResult(
                "permission_required",
                "Free FIRMS_MAP_KEY absent; prior evidence retained",
            ),
        )
        return 20
    if source == "firms" and not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise ValueError("Invalid FIRMS map key format")
    with locked(root, source):
        tables = read_tables(root, source)
        incoming, coverage = [], list(tables["coverage"])
        feed_at = ""
        limited = False
        stop_reason = ""
        queries = recovered = (
            0  # FIRMS area queries this run / journaled from an interrupted run
        )
        avail = None
        if source == "firms":
            product = config["firms_product"]
            quota = Quota(root, "firms", (FIRMS_LIMIT,), label="FIRMS")
            quota.begin()
            # Queries completed by an interrupted run, not yet in a committed generation.
            journal = Journal(root / "state/firms_pending.jsonl")
            for item in journal.read():
                incoming.extend(item["detections"])
                coverage.append(item["coverage"])
                recovered += 1
            allowed = config["max_requests"]
            status = (
                key_status
                or (firms_key_status if fetch is get else None)
                or (lambda _: None)
            )(key)
            if status:
                provider_limit, used = status
                allowed = min(allowed, int(provider_limit * 0.9) - used)
            cursor = None
            try:
                if allowed < 1:
                    quota.exhaust(
                        f"FIRMS map key status: {status[1]}/{status[0]} transactions used in this interval",
                        "transactions",
                    )
                # Availability avoids claiming historical coverage the provider does not offer.
                avail = firms_fetch(
                    fetch, quota, f"{FIRMS}/data_availability/csv/{key}/{product}"
                )
            except QuotaExhausted as exc:
                avail, limited, stop_reason = None, True, str(exc)
        # A quota stop before the first query still commits journaled queries below.
        if source == "firms" and avail is not None:
            availability = list(
                csv.DictReader(io.StringIO(avail.content.decode("utf-8-sig")))
            )
            if not availability or not {"min_date", "max_date"} <= set(availability[0]):
                raise ValueError("Invalid FIRMS availability response")
            metadata(
                root,
                source,
                avail,
                captured,
                "https://firms.modaps.eosdis.nasa.gov/api/data_availability/",
            )
            first = max(
                (now_dt - timedelta(days=config["initial_days"])).date().isoformat(),
                availability[0]["min_date"][:10],
            )
            last = min(now_dt.date().isoformat(), availability[0]["max_date"][:10])
            date = datetime.fromisoformat(first).date()
            requests = 1
            budget = allowed
            # Oldest unsettled/missing days first; settled days reconciled with --initial-days.
            while date.isoformat() <= last and not stop_reason:
                for roi in rois:
                    settled = now_dt >= datetime.combine(
                        date + timedelta(days=1), datetime.min.time(), timezone.utc
                    ) + timedelta(hours=48)
                    old = [
                        c
                        for c in coverage
                        if c["roi_sha256"] == digest(roi)
                        and c["product"] == product
                        and c["date"] == date.isoformat()
                    ]
                    if (
                        old
                        and any(c["settled"] == "true" for c in old)
                        and not config.get("reconcile", False)
                    ):
                        continue
                    cursor = {"date": date.isoformat(), "roi": roi["id"]}
                    if requests >= budget:
                        limited = True
                        if budget < config["max_requests"]:
                            stop_reason = "FIRMS map key status: provider transaction allowance used for this interval"
                        break
                    bbox = ",".join(map(str, polygon(roi["geometry"]).bounds))
                    try:
                        response = firms_fetch(
                            fetch,
                            quota,
                            f"{FIRMS}/area/csv/{key}/{product}/{bbox}/1/{date.isoformat()}",
                        )
                    except QuotaExhausted as exc:
                        limited, stop_reason = True, str(exc)
                        break
                    requests += 1
                    queries += 1
                    meta = metadata(
                        root,
                        source,
                        response,
                        captured,
                        "https://firms.modaps.eosdis.nasa.gov/api/area/",
                    )
                    detections = parse_firms(
                        response.content,
                        roi,
                        meta,
                        product,
                        date.isoformat(),
                        date.isoformat(),
                    )
                    incoming.extend(detections)
                    coverage.append(
                        dict(
                            source=source,
                            product=product,
                            roi_id=roi["id"],
                            roi_sha256=digest(roi),
                            date=date.isoformat(),
                            queried_at=captured,
                            settled=str(settled).lower(),
                            raw_path=meta["raw_path"],
                            raw_sha256=meta["raw_sha256"],
                            coverage_kind="successful_query_not_overpass_coverage",
                            detection_record_ids_json=json.dumps(
                                sorted({r["record_id"] for r in detections})
                            ),
                        )
                    )
                    # Validated query: journal it before the next request (crash loses at most one query).
                    journal.append({"coverage": coverage[-1], "detections": detections})
                if requests >= budget:
                    if date.isoformat() < last and not limited:
                        # Cap reached after this day's last ROI: the next run starts on the next day.
                        limited, cursor = (
                            True,
                            {
                                "date": (date + timedelta(days=1)).isoformat(),
                                "roi": rois[0]["id"],
                            },
                        )
                    break
                date += timedelta(days=1)
        elif source != "firms":
            url = GDACS if source == "gdacs" else config["flare_workbook_url"]
            if source == "flare_context" and config.get("flare_discover_latest", False):
                listing = fetch(FLARE_PAGE, timeout=60)
                metadata(root, source, listing, captured, FLARE_PAGE)
                url = discover_flare_workbook(listing.content)
            response = fetch(url, timeout=90)
            meta = metadata(root, source, response, captured, url)
            if source == "gdacs":
                incoming, feed_at = parse_gdacs(response.content, rois, meta)
                history, history_polls = gdacs_history(
                    root, rois, config, coverage, captured, fetch
                )
                incoming = history + incoming
                coverage.extend(history_polls)
            else:
                incoming = parse_flares(response.content, rois, meta)
            coverage.append(
                dict(
                    source=source,
                    product="gdacs_rss"
                    if source == "gdacs"
                    else "world_bank_gfmr_annual",
                    roi_id="configured_rois",
                    roi_sha256=digest(rois),
                    date=captured[:10],
                    queried_at=captured,
                    settled="false",
                    raw_path=meta["raw_path"],
                    raw_sha256=meta["raw_sha256"],
                    detection_record_ids_json="[]",
                    coverage_kind="rolling_feed_not_complete_history"
                    if source == "gdacs"
                    else "annual_workbook",
                )
            )
        tables["observations"] = add_revisions(tables["observations"], incoming)
        tables["coverage"] = list(
            {(c["product"], c["roi_sha256"], c["date"]): c for c in coverage}.values()
        )
        active_ids = {r["record_id"] for r in incoming}
        active_rois = {digest(r) for r in rois}
        tables["indicators"] = (
            indicators(
                tables["observations"],
                tables["coverage"],
                rois,
                config["firms_product"],
                captured,
            )
            if source == "firms"
            else annual_changes(
                tables["observations"], rois, captured, active_ids=active_ids
            )
            if source == "flare_context"
            else []
        )
        publish(
            root,
            source,
            tables,
            captured,
            active_ids=active_ids if source != "firms" else None,
            display_limit=config.get("display_limit_per_roi", 100),
            active_rois=active_rois,
        )
        if source == "firms":
            journal.clear()  # its queries are now part of the committed generation
        relevant = [
            r
            for r in latest(tables["observations"])
            if r["roi_sha256"] in active_rois
            and (source == "firms" or r["record_id"] in active_ids)
        ]
        times = [
            r["observation_end_at"] if source == "flare_context" else r["observed_at"]
            for r in relevant
        ]
        latest_at = max(times, default="")
        age = (
            (now_dt - utc_timestamp(latest_at)).total_seconds() / 3600
            if latest_at
            else None
        )
        fresh = (
            "unknown"
            if age is None
            else "stale"
            if age > (24 * 730 if source == "flare_context" else 72)
            else "fresh"
        )
        if source == "gdacs" and now_dt - utc_timestamp(feed_at) > timedelta(hours=24):
            fresh = "stale"
        health_path = root / f"state/{source}_health.json"
        try:
            previous = read_json(health_path, {}) or {}
        except ValueError:
            previous = {}
        # A FIRMS run stopped by quota before any request succeeded did no work: keep the
        # earlier success/data times so monitoring does not see a fresh sync. Journaled
        # queries recovered from a crashed run are new data but not a success of this run.
        succeeded = source != "firms" or avail is not None
        persisted = source != "firms" or queries + recovered > 0
        atomic_write_json(
            dict(
                source=source,
                checked_at=captured,
                last_attempt_at=captured,
                last_success_at=captured
                if succeeded
                else previous.get("last_success_at"),
                last_data_at=captured if persisted else previous.get("last_data_at"),
                poll_status="partial" if limited else "ok",
                freshness_status=fresh,
                latest_observation_at=latest_at,
                latest_available_at=captured,
                feed_published_at=feed_at,
                detail=(
                    f"Quota stop ({stop_reason}); resumes next run. "
                    if stop_reason
                    else "Request budget reached; query coverage is partial. "
                    if limited
                    else ""
                )
                + (
                    "Annual historical context; never current operations. "
                    if source == "flare_context"
                    else "RSS point/bbox and historical SEARCH centroid proximity; bounded, incomplete disaster history. "
                    if source == "gdacs"
                    else "Query coverage only; cloud-free/overpass coverage unknown. "
                )
                + NOTES,
            ),
            health_path,
        )
        if source == "firms":
            if stop_reason:
                quota.exhausted = stop_reason
            quota.finish(
                PARTIAL_QUOTA
                if stop_reason
                else PARTIAL_BUDGET
                if limited
                else COMPLETE,
                "request budget reached; query coverage partial"
                if limited and not stop_reason
                else "",
                cursor=cursor if limited else None,
            )
    return 0


def main(argv=None):
    import argparse
    import sys
    from backend.common.app_settings import load_environment
    from backend.common.common import ROOT

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument(
        "--config", type=Path, default=ROOT / "config/satellite_evidence.json"
    )
    parser.add_argument(
        "--reconcile",
        action="store_true",
        help="Requery the configured FIRMS history window",
    )
    args = parser.parse_args(argv)
    source = args.source
    load_environment(ROOT)
    try:
        if args.validate_only:
            if not (ROOT / f"data/clean/{source}/current.json").exists():
                raise ValueError("Evidence generation unavailable")
            validate(ROOT, source, read_tables(ROOT, source))
            return 0
        if not args.config.is_file():
            raise FileNotFoundError(
                f"Provide an operator-supplied geometry configuration at {args.config}"
            )
        config = read_json(args.config)
        config["reconcile"] = args.reconcile
        return sync(ROOT, source, config)
    except Exception as exc:
        # Request exceptions can contain the credential in their path. Never log it.
        from backend.common.redaction import redact_sensitive_text

        reason = redact_sensitive_text(exc, secrets=(os.getenv("FIRMS_MAP_KEY"),))
        detail = f"{source} evidence failed ({type(exc).__name__}): {reason}; previous committed generation retained"
        report_noncollection(ROOT, source, ProviderResult("failed", detail))
        if source == "firms" and not args.validate_only:
            Quota(ROOT, "firms", (FIRMS_LIMIT,), label="FIRMS").finish(
                ERROR, type(exc).__name__
            )
        print(detail, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
