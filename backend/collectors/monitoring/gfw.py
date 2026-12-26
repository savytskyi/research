"""Delayed GFW v3 evidence."""

from datetime import date, datetime, timedelta, timezone
import io
import json
import math
import os
import time
import uuid
import zipfile
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlparse, parse_qs

import pandas as pd
import requests
from backend.common.app_settings import load_environment

from backend.collectors.monitoring.official_store import digest, read_json
from backend.collectors.monitoring.gfw_identity import (
    classify as classify,
    timestamp,
    vessel_info,
)
from backend.common.file_lock import locked
from backend.storage.path_io import data_digest, read_data_bytes, read_dataset_csv
from backend.storage.path_io import atomic_write_bytes, atomic_write_csv
from backend.common.common import atomic_write_json, utc_now
from backend.common.http import UA
from backend.common.redaction import redact_sensitive_text

from backend.common.data_providers import require

BASE = "https://gateway.api.globalfishingwatch.org/v3"
IDENTITY = "public-global-vessel-identity:latest"
VERSION = "gfw_v2"
from backend.collectors.monitoring.schemas import (
    GFW_COLUMNS as COLUMNS,
    GFW_DAILY_COLUMNS as DAILY_COLUMNS,
)


def token_from_env(root):
    load_environment(root)
    return os.getenv("GFW_API_TOKEN", "").strip()


def iso(value):
    return timestamp(value).isoformat(timespec="seconds")


def decode_response(content):
    if content.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            candidates = [i for i in archive.infolist() if i.filename.endswith(".json")]
            if len(candidates) != 1 or candidates[0].file_size > 100_000_000:
                raise ValueError("Ambiguous or oversized GFW ZIP")
            content = archive.read(candidates[0])
    body = json.loads(content)
    if (
        not isinstance(body, dict)
        or body.get("error")
        or isinstance(body.get("status"), int)
    ):
        raise ValueError("GFW returned an error or unsupported response")
    return body


class ReportPending(ValueError):
    """The server may still be executing the original POST."""


class RateLimitReached(ValueError):
    """Account cooldown is durable and shared by both workspace collectors."""


def verify_running_report(payload, params):
    uri = urlparse(payload.get("uri", ""))
    expected = {k: [str(v)] for k, v in params.items()}
    if uri.path != "/v3/4wings/report" or any(
        parse_qs(uri.query).get(k) != v for k, v in expected.items()
    ):
        raise ValueError("GFW running report does not match submitted query")


def verify_completed_report(payload, params, body):
    # The endpoint is account-global. Empty metadata (also documented) is NOT
    # sufficient proof. Require the returned query range, dataset and polygon.
    meta = payload.get("metadata", {})
    dates = meta.get("dateRange", {})
    requested = params["datasets[0]"].split(":")[0]
    datasets = meta.get("datasets", [])
    geometry = meta.get("geometry", meta.get("geojson"))
    if isinstance(geometry, dict) and geometry.get("type") == "FeatureCollection":
        features = geometry.get("features", [])
        geometry = features[0].get("geometry") if len(features) == 1 else None
    if (
        dates.get("from") != params["date-range"].split(",")[0]
        or dates.get("to") != params["date-range"].split(",")[1]
        or len(datasets) != 1
        or datasets[0].split(":")[0] != requested
        or geometry != body["geojson"]
        or meta.get("filters", [])
        != ([params["filters[0]"]] if "filters[0]" in params else [])
        or meta.get("groupBy") != params["group-by"]
        or meta.get("temporalResolution") != params["temporal-resolution"]
        or meta.get("spatialAggregation") != (params["spatial-aggregation"] == "true")
        or (
            "spatial-resolution" in params
            and meta.get("spatialResolution") != params["spatial-resolution"]
        )
    ):
        raise ValueError(
            "GFW recovered report identity unverified; reduce chunk_days and retry"
        )


def check_dataset(resolved, requested):
    if not isinstance(resolved, str) or not resolved.startswith(
        requested.split(":")[0] + ":"
    ):
        raise ValueError("GFW response dataset differs from query")
    if not requested.endswith((":latest", ":")) and resolved != requested:
        raise ValueError("GFW response dataset version differs from pinned query")


class Client:
    def __init__(self, root, token, request=requests.request, sleep=time.sleep):
        self.root, self.token, self.request, self.sleep = root, token, request, sleep
        self.receipts = []

    def call(self, method, path, params=None, body=None):
        cooldown = read_json(self.root / "state/gfw_rate_limit.json", {})
        if cooldown.get("retry_at") and timestamp(cooldown["retry_at"]) > timestamp(
            utc_now()
        ):
            raise RateLimitReached(
                "GFW HTTP 429; cooldown until " + cooldown["retry_at"]
            )
        report_submission = method == "POST" and path == "/4wings/report"
        # Fixed host and no redirects: credentials never follow a provider redirect.
        for attempt in range(3):
            try:
                require("gfw", self.root)
                response = self.request(
                    method,
                    BASE + path,
                    params=params,
                    json=body,
                    headers={"Authorization": "Bearer " + self.token, "User-Agent": UA},
                    timeout=(10, 120),
                    allow_redirects=False,
                )
            except requests.RequestException:
                if report_submission:
                    raise ReportPending(
                        "GFW report submission outcome unknown"
                    ) from None
                if attempt == 2:
                    raise ValueError("GFW network request failed") from None
                self.sleep(attempt + 1)
                continue
            status = response.status_code
            if status == 429:
                at = timestamp(utc_now())
                retry = getattr(response, "headers", {}).get("Retry-After", "")
                try:
                    until = at + timedelta(seconds=max(1, int(retry)))
                except (TypeError, ValueError):
                    try:
                        until = parsedate_to_datetime(retry).astimezone(timezone.utc)
                        until = max(until, at + timedelta(seconds=1))
                    except (TypeError, ValueError, OverflowError):
                        until = at + timedelta(hours=24)
                atomic_write_json(
                    {"retry_at": until.isoformat(), "checked_at": at.isoformat()},
                    self.root / "state/gfw_rate_limit.json",
                )
                raise RateLimitReached(
                    "GFW HTTP 429; cooldown until " + until.isoformat()
                )
            if report_submission and status >= 500:
                raise ReportPending(
                    f"GFW report HTTP {status}; recover without resubmitting"
                )
            if status >= 500 and attempt < 2:
                self.sleep(attempt + 1)
                continue
            # The current Events POST returns 201 Created with its result body.
            if status != 200 and not (method == "POST" and status == 201):
                # Do not log arbitrary error bodies, headers, request objects or tokens.
                raise ValueError(
                    f"GFW HTTP {status}; credentials/permissions/quota or provider failure"
                )
            captured = utc_now()
            sha = digest(response.content)
            raw = f"data/raw/gfw/payloads/{sha}.bin"
            atomic_write_bytes(self.root / raw, response.content)
            receipt = dict(
                source_url=BASE + path,
                retrieved_at=captured,
                raw_path=raw,
                raw_sha256=sha,
                params=params,
                request_body=body,
                resolved_datasets=response.headers.get("x-datasets", ""),
            )
            self.receipts.append(receipt)
            return decode_response(response.content), receipt
        raise ValueError("GFW retries exhausted")

    def events(self, zone, start, end, config):
        return self.events_for(zone, "port_visits", start, end, config)[0]

    def events_for(self, region, product, start, end, config):
        requested = config["products"][product]["dataset"]
        body = {
            "datasets": [requested],
            "startDate": start,
            "endDate": end,
            "geometry": region["geometry"],
            "timeFilterMode": "OVERLAP",
        }
        # No unsupported TANKER filter: classify returned identities locally.
        offset, rows, receipts, resolved = 0, [], [], set()
        expected_total, seen = None, set()
        for _ in range(config["max_pages"]):
            payload, receipt = self.call(
                "POST",
                "/events",
                {"offset": offset, "limit": config["page_size"]},
                body,
            )
            receipts.append(receipt)
            entries, total = payload.get("entries"), payload.get("total")
            if not isinstance(entries, list) or type(total) is not int or total < 0:
                raise ValueError("GFW missing event pagination")
            if expected_total is not None and total != expected_total:
                raise ValueError("GFW pagination total changed during query")
            expected_total = total
            if payload.get("offset", offset) != offset:
                raise ValueError("GFW pagination offset differs from request")
            for entry in entries:
                identifier = entry.get("id")
                if not identifier or identifier in seen:
                    raise ValueError("GFW pagination repeated/missing event ID")
                seen.add(identifier)
            versions = payload.get("metadata", {}).get("datasets") or []
            header = receipt.get("resolved_datasets", "")
            dataset = versions[0] if len(versions) == 1 else header or requested
            check_dataset(dataset, requested)
            resolved.add(dataset)
            rows.extend((native, receipt, dataset) for native in entries)
            if offset + len(entries) >= total:
                if offset + len(entries) != total or len(resolved) != 1:
                    raise ValueError("GFW inconsistent pagination/dataset")
                return rows, receipts, dataset
            nxt = payload.get("nextOffset")
            if not entries or type(nxt) is not int or nxt != offset + len(entries):
                raise ValueError("GFW incomplete event pagination")
            offset = nxt
        raise ValueError("GFW event page budget exceeded; scope remains unavailable")

    def report(self, zone, product, start, end, config):
        # GFW's last-report endpoint is account-wide. Both collectors must
        # serialize submission and recovery, including separate processes.
        with locked(self.root, "gfw_report"):
            return self._report(zone, product, start, end, config)

    def _report(self, zone, product, start, end, config):
        dataset = config["products"][product]["dataset"]
        params = {
            "datasets[0]": dataset,
            "date-range": f"{start},{end}",
            "format": "JSON",
            "temporal-resolution": "DAILY",
            "spatial-aggregation": "true",
            "group-by": "VESSEL_ID",
        }
        if product.startswith("sar_"):
            params.update(
                {
                    "temporal-resolution": "HOURLY",
                    "spatial-aggregation": "false",
                    "spatial-resolution": "HIGH",
                }
            )
            params["filters[0]"] = (
                "matched='true'" if product == "sar_matched" else "matched='false'"
            )
        request_body = {"geojson": zone["geometry"]}
        pending_path = self.root / "state/gfw_report_pending.json"
        pending = read_json(pending_path, {})
        if pending:
            # Complete the previous account-wide operation before submitting another.
            payload, receipt = self.recover_report(
                pending["params"], pending["body"], config
            )
            recovered_path = (
                self.root
                / "state/gfw_report_results"
                / (digest([pending["params"], pending["body"]]) + ".json")
            )
            atomic_write_json({"receipt": receipt}, recovered_path)
            pending_path.unlink(missing_ok=True)
        result_path = (
            self.root
            / "state/gfw_report_results"
            / (digest([params, request_body]) + ".json")
        )
        recovered = read_json(result_path, {})
        if recovered:
            receipt = recovered["receipt"]
            raw_path = (self.root / receipt["raw_path"]).resolve()
            if not raw_path.is_relative_to((self.root / "data/raw/gfw").resolve()):
                raise ValueError("Invalid GFW recovered report raw path")
            content = read_data_bytes(raw_path)
            if digest(content) != receipt["raw_sha256"]:
                raise ValueError("GFW recovered report checksum mismatch")
            payload = decode_response(content)
            self.receipts.append(receipt)
        else:
            atomic_write_json({"params": params, "body": request_body}, pending_path)
            try:
                payload, receipt = self.call(
                    "POST", "/4wings/report", params, request_body
                )
            except ReportPending:
                payload, receipt = self.recover_report(params, request_body, config)
            except RateLimitReached:
                # A rejected POST did not create a report to recover.
                pending_path.unlink(missing_ok=True)
                raise
            except ValueError:
                pending_path.unlink(missing_ok=True)
                raise
            else:
                if payload.get("status") == "running":
                    verify_running_report(payload, params)
                    payload, receipt = self.recover_report(params, request_body, config)
            atomic_write_json({"receipt": receipt}, result_path)
            pending_path.unlink(missing_ok=True)
        if payload.get("nextOffset") not in (None, 0):
            raise ValueError("Unexpected paginated report; refusing partial data")
        entries = payload.get("entries")
        if not isinstance(entries, list):
            raise ValueError("Missing GFW report entries")
        result = []
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("Unexpected report entry shape")
            if "date" in entry:  # schema reference also documents flat entries
                resolved = receipt.get("resolved_datasets") or dataset
                check_dataset(resolved, dataset)
                result.append((entry, receipt, resolved))
            else:  # runnable examples use version-keyed dataset groups
                if not entry:
                    raise ValueError("Empty report group")
                for resolved, rows in entry.items():
                    check_dataset(resolved, dataset)
                    if not resolved.startswith(dataset.split(":")[0] + ":") or (
                        rows is not None and not isinstance(rows, list)
                    ):
                        raise ValueError("Unexpected report dataset/shape")
                    # Verified live 4Wings empty windows use {dataset: null}.
                    # This supplies no observations, not zero vessel activity.
                    if rows is None:
                        receipt["empty_report"] = True
                        continue
                    result.extend((r, receipt, resolved) for r in rows)
        result_path.unlink(missing_ok=True)
        return result

    def recover_report(self, params, body, config):
        """Never resubmit an expensive POST or accept an unidentifiable account-global result."""
        for _ in range(config.get("report_poll_attempts", 6)):
            self.sleep(config.get("report_poll_seconds", 5))
            payload, receipt = self.call("GET", "/4wings/last-report")
            if payload.get("status") == "running":
                verify_running_report(payload, params)
                continue
            verify_completed_report(payload, params, body)
            receipt = dict(
                receipt,
                params=params,
                request_body=body,
                recovered_from=BASE + "/4wings/last-report",
            )
            self.receipts.append(receipt)
            return payload, receipt
        raise ValueError("GFW report recovery timed out; no state advanced")

    def identity(self, vessel_id):
        return self.call(
            "GET",
            "/vessels/" + quote(vessel_id, safe=""),
            {"dataset": IDENTITY, "registries-info-data": "ALL"},
        )


def normalize(
    native,
    receipt,
    dataset,
    zone,
    product,
    delay,
    identity=None,
    identity_receipt=None,
    classification_rule="exact_source_type_v3",
):
    identity, identity_receipt = identity or {}, identity_receipt or {}
    event = product == "port_visits"
    vessel = native.get("vessel", {}) if event else native
    vid = str(
        vessel.get("id" if event else "vesselId") or vessel.get("vessel_id") or ""
    )
    at = iso(native["start"]) if event else ""
    precision = "interval" if event else "day"
    if not event and product.startswith("sar_") and len(native["date"]) > 10:
        # GFW's hourly example uses YYYY-MM-DD HH:MM, representing a UTC bucket.
        value = native["date"]
        bucket = (
            datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
            if len(value) == 16
            else timestamp(value)
        )
        if bucket.minute or bucket.second or bucket.microsecond:
            raise ValueError("SAR hourly report must use hour-aligned buckets")
        at, precision = bucket.isoformat(timespec="seconds"), "hour"
    day = at[:10] if at else date.fromisoformat(native["date"]).isoformat()
    end = (
        (iso(native["end"]) if native.get("end") else "")
        if event
        else (
            (timestamp(at) + timedelta(hours=1)).isoformat(timespec="seconds")
            if precision == "hour"
            else (date.fromisoformat(day) + timedelta(days=1)).isoformat()
            + "T00:00:00+00:00"
        )
    )
    category, subtype, evidence, info = classify(native, identity, vid, at or day)
    if classification_rule == "exact_source_type_v3" and vid:
        classified = vessel_info(dict(vessel, id=vid), at or day, identity)
        category, subtype = classified["vessel_type"], classified["vessel_subtype"]
        evidence = classified["classification"] + classified["coarse_classification"]
        info = {
            "shipname": classified["name"],
            "ssvid": classified["mmsi"],
            "imo": classified["imo"],
        }
    elif classification_rule not in ("exact_source_type_v2", "exact_source_type_v3"):
        raise ValueError("Unknown GFW classification rule")
    observed = at or day + "T00:00:00+00:00"
    captured = max(
        receipt["retrieved_at"],
        identity_receipt.get("retrieved_at", receipt["retrieved_at"]),
    )
    native_id = (
        str(native["id"])
        if event
        else digest(
            [
                native["date"],
                vid,
                native.get("lat"),
                native.get("lon"),
                native.get("mmsi"),
                native.get("geartype"),
            ]
        )
    )
    if event and (not vid or native.get("type", "").lower() != "port_visit"):
        raise ValueError("Invalid port visit identity/type")
    if product == "ais_presence" and not vid:
        raise ValueError(
            "Presence report lacks vessel ID; cannot count distinct vessels"
        )
    for field in ("hours", "detections"):
        if field in native and (
            isinstance(native[field], bool)
            or not isinstance(native[field], (int, float))
            or not math.isfinite(native[field])
            or native[field] < 0
        ):
            raise ValueError("Invalid GFW activity value")
    if (
        not event
        and ("hours" if product == "ais_presence" else "detections") not in native
    ):
        raise ValueError("Missing GFW activity value")
    rid = "gfw:" + digest([zone["id"], digest(zone), product, native_id])
    semantic = dict(
        native=native,
        dataset=dataset,
        classification=evidence,
        identity=info,
        version=VERSION,
        delay=float(delay),
    )
    if classification_rule != "exact_source_type_v2":
        semantic["classification_rule"] = classification_rule
    row = {c: "" for c in COLUMNS}
    row.update(
        record_id=rid,
        source="gfw",
        source_class="physical_activity"
        if not product.startswith("sar")
        else "satellite",
        product=product,
        dataset=dataset,
        zone_id=zone["id"],
        zone_sha256=digest(zone),
        source_record_id=native_id,
        vessel_id=vid,
        vessel_name=vessel.get("name")
        or native.get("shipName")
        or info.get("shipname")
        or "",
        mmsi=str(vessel.get("ssvid") or native.get("mmsi") or info.get("ssvid") or ""),
        imo=str(native.get("imo") or info.get("imo") or ""),
        vessel_type=category,
        vessel_subtype=subtype,
        classification_rule=classification_rule,
        classification_json=json.dumps(evidence),
        observation_date=day,
        observation_at=at,
        observed_at=at,
        observation_end_at=end,
        time_precision=precision,
        available_at=captured,
        retrieved_at=captured,
        age_calculated_at=captured,
        zone_json=json.dumps(zone, sort_keys=True),
        data_age_hours=round(
            (timestamp(captured) - timestamp(observed)).total_seconds() / 3600, 6
        ),
        age_reference_at=observed,
        availability_quality="captured",
        expected_delay_hours=delay,
        is_realtime="false",
        event_type="port_visit" if event else "",
        confidence=native.get("port_visit", {}).get("confidence", ""),
        hours=native.get("hours", ""),
        detections=native.get("detections", ""),
        ais_match={"sar_matched": "matched", "sar_unmatched": "unmatched"}.get(
            product, ""
        ),
        source_url=receipt["source_url"],
        raw_path=receipt["raw_path"],
        raw_sha256=receipt["raw_sha256"],
        identity_raw_path=identity_receipt.get("raw_path", ""),
        identity_raw_sha256=identity_receipt.get("raw_sha256", ""),
        native_json=json.dumps(native, sort_keys=True),
        provenance_json=json.dumps(
            {
                "native_fields": "native_json; raw_path/raw_sha256",
                "identity_fields": "identity_raw_path/identity_raw_sha256; exact matching GFW vessel ID",
                "classification": "classification_json; " + classification_rule,
                "geography": "zone_sha256; manifest zones snapshot",
                "time": "UTC; capture availability; date-only age uses start of UTC day (upper bound)",
                "ais_match": "report matched filter; GFW match, not local inference",
            },
            sort_keys=True,
        ),
        content_sha256=digest(semantic),
        revision_status="active",
    )
    return row


def merge(ledger, incoming):
    latest = {r["record_id"]: r for r in ledger}
    output = list(ledger)
    seen = {}
    for row in incoming:
        rid = row["record_id"]
        if rid in seen and seen[rid] != row["content_sha256"]:
            raise ValueError("Conflicting duplicate GFW rows")
        seen[rid] = row["content_sha256"]
        prior = latest.get(rid)
        if prior and prior["content_sha256"] == row["content_sha256"]:
            continue
        row = dict(row, supersedes_revision_id=prior["revision_id"] if prior else "")
        row["revision_id"] = (
            rid + ":" + digest([row["supersedes_revision_id"], row["content_sha256"]])
        )
        latest[rid] = row
        output.append(row)
    return output


def daily(rows, computed):
    groups = {}

    def add(row, day, metric, unit, value, unique=False):
        key = (row["zone_id"], row["zone_sha256"], day, metric, unit)
        group = groups.setdefault(key, {"rows": {}, "values": {}})
        group["rows"][row["revision_id"]] = row
        group["values"][row["vessel_id"] if unique else row["record_id"]] = value

    for r in rows:
        day, tanker = r["observation_date"], r["vessel_type"] == "tanker"
        if r["product"] == "ais_presence" and float(r["hours"]) > 0:
            add(r, day, "ais_vessel_count", "vessels", 1, True)
            if tanker:
                add(r, day, "tankers_present", "vessels", 1, True)
        elif r["product"].startswith("sar_"):
            add(r, day, "sar_detection_count", "detections", float(r["detections"]))
            add(
                r,
                day,
                r["product"] + "_detections",
                "detections",
                float(r["detections"]),
            )
        elif r["product"] == "port_visits":
            add(r, day, "port_visits", "visits", 1)
            if tanker:
                add(r, day, "tanker_port_visits", "visits", 1)
                # Only confidence 4 guarantees both entry and exit.
                if str(r["confidence"]) == "4" and r["observation_end_at"]:
                    add(r, day, "tanker_arrivals", "events", 1)
                    add(
                        r,
                        r["observation_end_at"][:10],
                        "tanker_departures",
                        "events",
                        1,
                    )
                    if r["vessel_subtype"] in ("VLCC", "Suezmax", "Aframax"):
                        add(r, day, "large_tanker_arrivals", "events", 1)
                        add(
                            r,
                            r["observation_end_at"][:10],
                            "large_tanker_departures",
                            "events",
                            1,
                        )
    result = []
    for (zone, zh, day, metric, unit), g in sorted(groups.items()):
        evidence = list(g["rows"].values())
        reference = day + "T00:00:00+00:00"
        result.append(
            dict(
                zone_id=zone,
                zone_sha256=zh,
                observation_date=day,
                metric=metric,
                value=sum(g["values"].values()),
                unit=unit,
                source="gfw",
                dataset=json.dumps(sorted({r["dataset"] for r in evidence})),
                observation_at="",
                observation_end_at=(
                    date.fromisoformat(day) + timedelta(days=1)
                ).isoformat()
                + "T00:00:00+00:00",
                time_precision="day",
                available_at=computed,
                retrieved_at=max(r["retrieved_at"] for r in evidence),
                age_calculated_at=computed,
                data_age_hours=round(
                    (timestamp(computed) - timestamp(reference)).total_seconds() / 3600,
                    6,
                ),
                age_reference_at=reference,
                is_realtime="false",
                methodology_id=VERSION,
                evidence_revision_ids_json=json.dumps(sorted(g["rows"])),
                quality_notes="Delayed, incomplete coverage; missing metrics are unknown, not zero. "
                "Daily age is upper bound from UTC day start. Arrival/departure proxies require confidence 4. "
                "Large means explicit VLCC/Suezmax/Aframax label. SAR counts include all vessel types.",
            )
        )
    return result


def coverage_log(manifest):
    """Append-only record of which [start, end) days each zone/product query covered
    and when. A day inside a completed query with no event is an observed zero; a day
    outside every query is unknown. Point-in-time readers filter on queried_at."""
    if not manifest:
        return []
    if "coverage_log" in manifest:
        return list(manifest["coverage_log"])
    # Generations written before the log existed: their watermarks were certainly
    # queried by the time that generation was computed (conservative, no lookahead).
    zones = {z["id"]: digest(z) for z in manifest.get("zones", [])}
    return [
        {
            "zone_id": w["zone_id"],
            "zone_sha256": zones[w["zone_id"]],
            "product": w["product"],
            "start": w["start"],
            "end": w["end"],
            "queried_at": manifest["computed_at"],
        }
        for w in manifest.get("watermarks", {}).values()
        if w.get("zone_id") in zones
    ]


def read_generation(root):
    manifest = read_json(root / "data/clean/gfw/current.json")
    if not manifest:
        return None, []
    for entry in manifest["files"].values():
        path = (root / entry["path"]).resolve()
        if (
            not path.is_relative_to((root / "data/clean/gfw/versions").resolve())
            or data_digest(path) != entry["sha256"]
        ):
            raise ValueError("Invalid GFW generation checksum/path")
    path = root / manifest["files"]["vessel_activity_revisions"]["path"]
    return manifest, read_dataset_csv(path, dtype=str, keep_default_na=False).to_dict(
        "records"
    )


def validate(root, ledger):
    previous, ids, hashes = {}, set(), {}
    for r in ledger:
        if (
            set(r) != set(COLUMNS)
            or r["source"] != "gfw"
            or r["is_realtime"] != "false"
        ):
            raise ValueError("Invalid GFW schema/ownership/latency")
        if r["revision_id"] != r["record_id"] + ":" + digest(
            [r["supersedes_revision_id"], r["content_sha256"]]
        ):
            raise ValueError("Invalid GFW revision hash")
        if r["revision_id"] in ids or r["supersedes_revision_id"] != previous.get(
            r["record_id"], ""
        ):
            raise ValueError("Invalid GFW revision chain")
        ids.add(r["revision_id"])
        previous[r["record_id"]] = r["revision_id"]
        if timestamp(r["available_at"]) != timestamp(r["retrieved_at"]):
            raise ValueError("Invalid GFW capture availability")
        if r["age_calculated_at"] != r["retrieved_at"]:
            raise ValueError("Invalid GFW age calculation timestamp")
        expected = (
            timestamp(r["age_calculated_at"]) - timestamp(r["age_reference_at"])
        ).total_seconds() / 3600
        if expected < 0 or abs(float(r["data_age_hours"]) - expected) > 0.00001:
            raise ValueError("Invalid GFW age")
        if (
            r["observation_at"]
            and r["observation_end_at"]
            and timestamp(r["observation_end_at"]) < timestamp(r["observation_at"])
        ):
            raise ValueError("Reversed event interval")
        payloads = {}
        for prefix in ("", "identity_"):
            if not r[prefix + "raw_path"]:
                continue
            path = (root / r[prefix + "raw_path"]).resolve()
            if not path.is_relative_to((root / "data/raw/gfw").resolve()):
                raise ValueError("Invalid GFW raw path")
            if path not in hashes:
                hashes[path] = data_digest(path)
            if hashes[path] != r[prefix + "raw_sha256"]:
                raise ValueError("Invalid GFW raw checksum")
            payloads[prefix] = (
                json.loads(read_data_bytes(path))
                if path.suffix == ".json"
                else decode_response(read_data_bytes(path))
            )
        validate_evidence_row(r, payloads)


def contains_native(payload, native):
    if isinstance(payload, dict):
        return payload == native or any(
            contains_native(v, native) for v in payload.values()
        )
    if isinstance(payload, list):
        return any(contains_native(v, native) for v in payload)
    return False


def validate_evidence_row(row, payloads):
    native = json.loads(row["native_json"])
    if "" not in payloads or not contains_native(payloads[""], native):
        raise ValueError("GFW native row missing from archived response")
    zone = json.loads(row["zone_json"])
    receipt = {
        k: row[k] for k in ("source_url", "retrieved_at", "raw_path", "raw_sha256")
    }
    ir = (
        {
            "retrieved_at": row["retrieved_at"],
            "raw_path": row["identity_raw_path"],
            "raw_sha256": row["identity_raw_sha256"],
        }
        if "identity_" in payloads
        else {}
    )
    expected = normalize(
        native,
        receipt,
        row["dataset"],
        zone,
        row["product"],
        float(row["expected_delay_hours"]),
        payloads.get("identity_", {}),
        ir,
        row["classification_rule"],
    )
    # All normalized fields must be reproducible from archived activity + identity.
    # CSV reloads values as strings; numeric comparisons are explicit.
    numeric = {
        "data_age_hours",
        "expected_delay_hours",
        "hours",
        "detections",
        "confidence",
    }
    for key, value in expected.items():
        if key in ("revision_id", "supersedes_revision_id"):
            continue
        actual = row[key]
        if key in numeric and value != "" and actual != "":
            equal = math.isfinite(float(actual)) and float(actual) == float(value)
        else:
            equal = str(actual) == str(value)
        if not equal:
            raise ValueError("GFW normalized field disagrees with evidence: " + key)


def overlaps_window(row, start, end):
    if row["product"] != "port_visits":
        return start <= row["observation_date"] < end
    lower, upper = timestamp(start + "T00:00:00Z"), timestamp(end + "T00:00:00Z")
    # Unknown end is an open interval, not a zero-duration event.
    return timestamp(row["observation_at"]) < upper and (
        not row["observation_end_at"] or timestamp(row["observation_end_at"]) >= lower
    )


def health(root, status, detail, at, current=()):

    with locked(root, "fast_source_freshness"):
        path = root / "state/gfw_health.json"
        row = read_json(path, {})
        row.update(
            schema_version="2",
            source="gfw",
            dataset="vessel_activity",
            checked_at=at,
            last_attempt_at=at,
            poll_status=status,
            freshness_status="unknown",
            detail=detail,
        )
        if status == "ok":
            row["last_success_at"] = at
            row["latest_observation_at"] = max(
                (r["observation_at"] or r["observation_date"] for r in current),
                default="",
            )
            row["latest_available_at"] = max(
                (r["available_at"] for r in current), default=""
            )
        atomic_write_json(row, path)
        from backend.collectors.monitoring.provider_state import write_freshness_report

        write_freshness_report(root, "gfw")


def check_config(config, zones):
    if "history_start" in config and date.fromisoformat(config["history_start"]) < date(
        2012, 1, 1
    ):
        raise ValueError("GFW historical target must be 2012 or later")
    if type(config.get("max_chunks", 1)) is not int or config.get("max_chunks", 1) < 1:
        raise ValueError("Invalid bounded GFW scope budget")
    for key in (
        "initial_days",
        "revision_days",
        "chunk_days",
        "page_size",
        "max_pages",
    ):
        if type(config[key]) is not int or config[key] < 1:
            raise ValueError("Invalid GFW configuration")
    expected_products = {
        "port_visits": "public-global-port-visits-events:",
        "ais_presence": "public-global-presence:",
        "sar_matched": "public-global-sar-presence:",
        "sar_unmatched": "public-global-sar-presence:",
    }
    if not config["products"] or not set(config["products"]) <= set(expected_products):
        raise ValueError("Unsupported GFW product")
    for product, settings in config["products"].items():
        if (
            not settings["dataset"].startswith(expected_products[product])
            or type(settings["delay_hours"]) not in (int, float)
            or not math.isfinite(settings["delay_hours"])
            or settings["delay_hours"] < 0
        ):
            raise ValueError("Invalid GFW dataset/delay")
    for key, default in (("report_poll_attempts", 6), ("report_poll_seconds", 5)):
        if (
            type(config.get(key, default)) is not int
            or not 1 <= config.get(key, default) <= 60
        ):
            raise ValueError("Invalid bounded GFW report polling configuration")
    ids = [z["id"] for z in zones]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("Invalid GFW zone IDs")
    for z in zones:
        g = z["geometry"]
        if not z["references"] or not z["geometry_method"] or g["type"] != "Polygon":
            raise ValueError("GFW zone requires sourced polygon")
        from shapely.geometry import shape

        polygon = shape(g)
        if polygon.is_empty or not polygon.is_valid or polygon.area <= 0:
            raise ValueError("Invalid/empty GFW polygon")
        for ring in g["coordinates"]:
            if len(ring) < 4 or ring[0] != ring[-1]:
                raise ValueError("Unclosed polygon")
            if any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in ring):
                raise ValueError("Invalid coordinates")


def sync(root, config, zones, token=None, client=None, now=None, full=False):
    token = token if token is not None else token_from_env(root)
    now = iso(now or utc_now())
    if not token.strip():
        print("GFW SKIPPED: GFW_API_TOKEN is absent; other collectors continue.")
        health(root, "skipped", "GFW_API_TOKEN absent; no observation refresh", now)
        return None
    check_config(config, zones)
    client = client or Client(root, token)
    with locked(root, "gfw"):
        try:
            manifest, ledger = read_generation(root)
            if manifest and manifest.get("schema_version") != 3:
                raise ValueError(
                    "GFW schema changed: existing generation requires explicit migration; retained unchanged"
                )
            prior = {r["record_id"]: r for r in ledger}
            incoming, identities = [], {}
            watermarks = dict((manifest or {}).get("watermarks", {}))
            coverage = coverage_log(manifest)
            queried = []
            jobs = [(z, p) for z in zones for p in config["products"]]
            job_cursor = (manifest or {}).get("cursor", 0) % len(jobs)
            budget = (
                len(jobs)
                if full
                else min(len(jobs), config.get("max_chunks", len(jobs)))
            )
            selected = {(job_cursor + i) % len(jobs) for i in range(budget)}
            for zone in zones:
                for product, settings in config["products"].items():
                    index = jobs.index((zone, product))
                    if index not in selected:
                        continue
                    scope = digest([zone, product, settings, VERSION])
                    cutoff = (
                        timestamp(now) - timedelta(hours=settings["delay_hours"])
                    ).date()
                    old = (manifest or {}).get("watermarks", {}).get(scope)
                    start = cutoff - timedelta(days=config["initial_days"])
                    if old and not full:
                        start = max(
                            date.fromisoformat(old["start"]),
                            date.fromisoformat(old["end"])
                            - timedelta(days=config["revision_days"]),
                        )
                    elif old:
                        start = date.fromisoformat(old["start"])
                    mode = "refresh"
                    if config.get("history_start") and not full:
                        from backend.collectors.monitoring.gfw_windows import (
                            next_window,
                        )

                        # Existing pre-backfill generations already contain a
                        # recent window. Begin their migration by extending it.
                        if old and "next_mode" not in old:
                            old = dict(old, next_mode="backfill")
                        window = next_window(
                            old,
                            cutoff,
                            date.fromisoformat(config["history_start"]),
                            config,
                            now,
                        )
                        if not window:
                            continue
                        start, cutoff, mode = window
                    if start >= cutoff:
                        raise ValueError("GFW window is empty or clock moved backwards")
                    cursor, scope_rows = start, []
                    print(
                        f"GFW {zone['id']} {product}: {start} to {cutoff} (exclusive; delayed)",
                        flush=True,
                    )
                    while cursor < cutoff:
                        end = min(cutoff, cursor + timedelta(days=config["chunk_days"]))
                        records = (
                            client.events(zone, str(cursor), str(end), config)
                            if product == "port_visits"
                            else client.report(
                                zone, product, str(cursor), str(end), config
                            )
                        )
                        for native, receipt, dataset in records:
                            vessel = (
                                native.get("vessel", {})
                                if product == "port_visits"
                                else native
                            )
                            vid = str(
                                vessel.get(
                                    "id" if product == "port_visits" else "vesselId"
                                )
                                or vessel.get("vessel_id")
                                or ""
                            )
                            if vid and vid not in identities:
                                identities[vid] = client.identity(vid)
                            identity, ir = identities.get(vid, ({}, {}))
                            row = normalize(
                                native,
                                receipt,
                                dataset,
                                zone,
                                product,
                                settings["delay_hours"],
                                identity,
                                ir,
                            )
                            if product == "port_visits":
                                window_start = timestamp(str(cursor) + "T00:00:00Z")
                                window_end = timestamp(str(end) + "T00:00:00Z")
                                event_end = (
                                    timestamp(row["observation_end_at"])
                                    if row["observation_end_at"]
                                    else window_end
                                )
                                if (
                                    timestamp(row["observation_at"]) >= window_end
                                    or event_end < window_start
                                ):
                                    raise ValueError(
                                        "Event outside requested overlap window"
                                    )
                            if product != "port_visits" and not str(cursor) <= row[
                                "observation_date"
                            ] < str(end):
                                raise ValueError(
                                    "Report date outside requested half-open window"
                                )
                            scope_rows.append(row)
                        cursor = end
                    # A disappearing record is not silently carried forward. Fail for review;
                    # retained historical vintages remain available in the last good generation.
                    fetched = {r["record_id"] for r in scope_rows}
                    for r in prior.values():
                        in_window = overlaps_window(r, str(start), str(cutoff))
                        if (
                            r["zone_sha256"] == digest(zone)
                            and r["product"] == product
                            and in_window
                            and r["record_id"] not in fetched
                        ):
                            raise ValueError(
                                "Previously observed GFW record disappeared; review withdrawal"
                            )
                    incoming.extend(scope_rows)
                    queried.append(
                        {
                            "zone_id": zone["id"],
                            "zone_sha256": digest(zone),
                            "product": product,
                            "start": str(start),
                            "end": str(cutoff),
                        }
                    )
                    watermarks[scope] = {
                        "start": min(old["start"], str(start)) if old else str(start),
                        "end": max(old["end"], str(cutoff)) if old else str(cutoff),
                        "zone_id": zone["id"],
                        "product": product,
                        "refreshed_on": now[:10],
                        "next_mode": "refresh" if mode == "backfill" else "backfill",
                    }
            ledger = merge(ledger, incoming)
            validate(root, ledger)
            active_zones = {digest(z) for z in zones}
            current = [
                r
                for r in {r["record_id"]: r for r in ledger}.values()
                if r["zone_sha256"] in active_zones
                and r["product"] in config["products"]
            ]
            computed = utc_now()
            # Stamped after every fetch finished, so a window is never claimed as
            # observed before its rows were captured.
            coverage += [dict(entry, queried_at=computed) for entry in queried]
            features = daily(current, computed)
            datasets = {
                "vessel_activity_revisions": (ledger, COLUMNS),
                "vessel_activity": (current, COLUMNS),
                "vessel_events": (
                    [r for r in current if r["product"] == "port_visits"],
                    COLUMNS,
                ),
                "sar_observations": (
                    [r for r in current if r["product"].startswith("sar_")],
                    COLUMNS,
                ),
                "tanker_activity_daily": (features, DAILY_COLUMNS),
            }
            folder = root / "data/clean/gfw/versions" / uuid.uuid4().hex
            files = {}
            for name, (rows, columns) in datasets.items():
                path = folder / (name + ".csv")
                atomic_write_csv(pd.DataFrame(rows, columns=columns), path)
                files[name] = {
                    "path": str(path.relative_to(root)),
                    "sha256": data_digest(path),
                }
            new = dict(
                source="gfw",
                schema_version=3,
                computed_at=computed,
                files=files,
                watermarks=watermarks,
                coverage_log=coverage,
                config=config,
                zones=zones,
                cursor=(job_cursor + len(selected)) % len(jobs),
                latest_observation_date=max(
                    (r["observation_date"] for r in current), default=""
                ),
                latency="Delayed AIS approximately 96h; SAR approximately 120h; not real-time",
            )
            atomic_write_json(new, root / "data/clean/gfw/current.json")
            health(
                root,
                "ok",
                new["latency"] + "; empty/missing days are not zeros",
                computed,
                current,
            )
            return new
        except Exception as exc:
            health(root, "failed", redact_sensitive_text(exc, [token]), utc_now())
            raise
        finally:
            atomic_write_json(
                {"attempted_at": now, "requests": client.receipts},
                root / "data/raw/gfw/polls" / (uuid.uuid4().hex + ".json"),
            )


def validate_committed(root):
    manifest, ledger = read_generation(root)
    if not manifest:
        raise ValueError("No committed GFW generation")
    if manifest.get("schema_version") != 3:
        raise ValueError(
            "GFW generation requires explicit schema migration; retained unchanged"
        )
    validate(root, ledger)
    zone_hashes = {digest(z) for z in manifest["zones"]}
    current = [
        r
        for r in {r["record_id"]: r for r in ledger}.values()
        if r["zone_sha256"] in zone_hashes
        and r["product"] in manifest["config"]["products"]
    ]
    expected = {
        "vessel_activity": (current, COLUMNS),
        "vessel_events": (
            [r for r in current if r["product"] == "port_visits"],
            COLUMNS,
        ),
        "sar_observations": (
            [r for r in current if r["product"].startswith("sar_")],
            COLUMNS,
        ),
        "tanker_activity_daily": (
            daily(current, manifest["computed_at"]),
            DAILY_COLUMNS,
        ),
    }
    for name, (rows, columns) in expected.items():
        actual = read_dataset_csv(
            root / manifest["files"][name]["path"], dtype=str, keep_default_na=False
        )
        # Compare canonical CSV round trips to retain identifiers and numeric formatting.
        want = pd.read_csv(
            io.StringIO(pd.DataFrame(rows, columns=columns).to_csv(index=False)),
            dtype=str,
            keep_default_na=False,
        )
        if not actual.equals(want):
            raise ValueError("GFW derived dataset disagrees with evidence: " + name)
    return manifest
