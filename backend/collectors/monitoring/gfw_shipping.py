"""Experimental noncommercial regional GFW monitor, independent of legacy GFW.

Uses the existing client, immutable raw receipts and exact, dated classification.
Successful query coverage is distinct from AIS reception/identity completeness.
"""

from datetime import date, timedelta
import json
import math
import re
import uuid
from typing import NamedTuple

from backend.collectors.monitoring.gfw import (
    Client,
    IDENTITY,
    check_dataset,
    decode_response,
    iso,
    timestamp,
    token_from_env,
)
from backend.collectors.monitoring.gfw_windows import next_window
from backend.collectors.monitoring.gfw_shipping_ledger import LEGACY_METHOD, active_rows
from backend.collectors.monitoring.gfw_identity import (
    legacy_vessel_info,
    vessel_info,
    vessel_info_v3,
)
from backend.collectors.monitoring.official_store import digest, read_json
from backend.common.file_lock import locked
from backend.storage.path_io import read_data_bytes
from backend.common.common import atomic_write_json, utc_now
from backend.common.redaction import redact_sensitive_text

SCHEMA = 1
V2_METHOD = "gfw_shipping_v2"
V3_METHOD = "gfw_shipping_v3"
V4_METHOD = "gfw_shipping_v4"
METHOD = V4_METHOD
EVENTS = {
    "port_visits": "port_visit",
    "loitering": "loitering",
    "encounters": "encounter",
    "ais_gaps": "gap",
}
DATASETS = {
    "ais_presence": "public-global-presence:",
    "port_visits": "public-global-port-visits-events:",
    "loitering": "public-global-loitering-events:",
    "encounters": "public-global-encounters-events:",
    "ais_gaps": "public-global-gaps-events:",
}
METRICS = {
    "ais_presence": "daily_tanker_count",
    "port_visits": "port_visits",
    "loitering": "loitering_events",
    "encounters": "encounters",
    "ais_gaps": "ais_gaps",
}


class RequestBudgetReached(RuntimeError):
    """Stop a bounded run without accepting the incomplete current query."""


class ShippingClient(Client):
    def __init__(self, root, token, max_requests=500, **kwargs):
        super().__init__(root, token, **kwargs)
        request = self.request
        self.request_count = 0
        self.max_requests = max_requests
        self.quota = {}

        def bounded(*args, **kw):
            if self.request_count >= max_requests:
                raise RequestBudgetReached("GFW shipping request budget reached")
            self.request_count += 1
            response = request(*args, **kw)
            self.quota = {
                k: v
                for k, v in response.headers.items()
                if k.lower().startswith("x-ratelimit-")
            }
            return response

        self.request = bounded

    def call(self, method, path, params=None, body=None):
        # Reuse successful Events pages only while their query is unfinished.
        if path != "/events" or not getattr(self, "cache_pages", True):
            return super().call(method, path, params, body)
        cache = (
            self.root
            / "state/gfw_shipping/pages"
            / (
                digest(
                    [getattr(self, "page_namespace", ""), method, path, params, body]
                )
                + ".json"
            )
        )
        saved = read_json(cache, {})
        if saved:
            return raw_payload(self.root, saved["receipt"]), saved["receipt"]
        payload, receipt = super().call(method, path, params, body)
        atomic_write_json({"receipt": receipt}, cache)
        return payload, receipt

    def report(self, *args, **kwargs):
        if self.request_count >= self.max_requests:
            raise RequestBudgetReached("GFW shipping request budget reached")
        return super().report(*args, **kwargs)

    def clear_pages(self, region, product, start, end, config):
        body = {
            "datasets": [config["products"][product]["dataset"]],
            "startDate": start,
            "endDate": end,
            "geometry": region["geometry"],
            "timeFilterMode": "OVERLAP",
        }
        for path in (self.root / "state/gfw_shipping/pages").glob("*.json"):
            saved = read_json(path, {})
            if saved.get("receipt", {}).get("request_body") == body:
                path.unlink(missing_ok=True)

    def identities_many(self, ids):
        params = {"datasets[0]": IDENTITY, "registries-info-data": "ALL"}
        params.update({f"ids[{i}]": vid for i, vid in enumerate(ids)})
        payload, receipt = self.call("GET", "/vessels", params)
        return {
            vid: {
                "payload": select_identity(payload, vid),
                "receipt": dict(receipt, identity_id=vid),
            }
            for vid in ids
        }


def report_dataset(root, rows, receipts, requested):
    """Keep resolved versions even when a report contains no observations."""
    if not receipts:
        raise ValueError("Presence report has no response receipts")
    receipt = receipts[-1]
    payload = raw_payload(root, receipt)
    versions = {row[2] for row in rows}
    versions.update(payload.get("metadata", {}).get("datasets") or [])
    if receipt.get("resolved_datasets"):
        versions.add(receipt["resolved_datasets"])
    for entry in payload.get("entries", []):
        if "date" not in entry:
            versions.update(entry.keys())
    for version in versions:
        check_dataset(version, requested)
    resolved = {version for version in versions if not version.endswith(":latest")}
    if len(resolved) > 1:
        raise ValueError("Presence report contains multiple dataset versions")
    return next(iter(resolved)) if resolved else requested


def check_config(config, regions):
    from shapely.geometry import shape

    for field in (
        "chunk_days",
        "revision_days",
        "max_chunks",
        "max_requests",
        "page_size",
        "max_pages",
        "identity_cache_days",
    ):
        if type(config.get(field)) is not int or config[field] < 1:
            raise ValueError("Invalid shipping configuration: " + field)
    if (
        type(config.get("max_identity_batches", 10)) is not int
        or config.get("max_identity_batches", 10) < 0
    ):
        raise ValueError("Invalid identity batch budget")
    if date.fromisoformat(config["history_start"]) < date(2012, 1, 1):
        raise ValueError("GFW presence/event history cannot be assumed before 2012")
    if not config["products"] or set(config["products"]) - set(DATASETS):
        raise ValueError("Unsupported shipping products")
    for product, settings in config["products"].items():
        check_dataset(settings["dataset"], DATASETS[product])
        if type(settings.get("delay_hours")) is not int or settings["delay_hours"] < 0:
            raise ValueError("Invalid shipping delay")
        if settings.get("available_start"):
            date.fromisoformat(settings["available_start"])
        if settings.get("availability_status", "unknown") not in (
            "documented",
            "provisional",
            "unknown",
        ):
            raise ValueError("Invalid shipping availability status")
    if not regions or len({r["id"] for r in regions}) != len(regions):
        raise ValueError("Invalid shipping region IDs")
    for region in regions:
        geometry = region["geometry"]
        polygon = shape(geometry)
        if geometry["type"] != "Polygon" or not polygon.is_valid or polygon.is_empty:
            raise ValueError("Invalid shipping polygon")
        if not region.get("geometry_method") or not region.get("references"):
            raise ValueError("Unsourced shipping region")
        for ring in geometry["coordinates"]:
            if len(ring) < 4 or ring[0] != ring[-1]:
                raise ValueError("Unclosed shipping polygon")
            if any(not (-180 <= lon <= 180 and -90 <= lat <= 90) for lon, lat in ring):
                raise ValueError("Invalid shipping coordinates")


def participants(native, product):
    if product == "ais_presence":
        return [dict(native, id=native.get("vesselId") or native.get("vessel_id"))]
    result = [native.get("vessel", {})]
    other = native.get("encounter", {}).get("vessel")
    if product == "encounters" and isinstance(other, dict):
        result.append(other)
    if any(not v.get("id") for v in result):
        raise ValueError("GFW event lacks participant identity")
    return result


def normalize(native, receipt, dataset, region, product, identities, method=METHOD):
    event = product in EVENTS
    at = (
        iso(native["start"])
        if event
        else date.fromisoformat(native["date"]).isoformat() + "T00:00:00+00:00"
    )
    end = (
        iso(native["end"])
        if event and native.get("end")
        else (
            ""
            if event
            else (timestamp(at) + timedelta(days=1)).isoformat(timespec="seconds")
        )
    )
    if end and timestamp(end) < timestamp(at):
        raise ValueError("GFW reversed event interval")
    event_type = str(native.get("type", "")).lower() if event else "presence"
    expected = EVENTS.get(product)
    if event and event_type not in (
        {"gap", "gap_start"} if product == "ais_gaps" else {expected}
    ):
        raise ValueError("Unexpected GFW event type")
    classifier = {LEGACY_METHOD: legacy_vessel_info, V2_METHOD: vessel_info}.get(
        method, vessel_info_v3
    )
    vessels = [
        classifier(
            v,
            at if event else native["date"],
            identities.get(str(v["id"]), {}).get("payload", {}),
        )
        for v in participants(native, product)
    ]
    if product == "ais_presence":
        hours = native.get("hours")
        if type(hours) not in (int, float) or not math.isfinite(hours) or hours < 0:
            raise ValueError("Invalid GFW presence hours")
    position = native.get("position", {}) if event else native
    lat, lon = position.get("lat"), position.get("lon")
    if lat is not None or lon is not None:
        try:
            lat, lon = float(lat), float(lon)
        except (TypeError, ValueError):
            raise ValueError("Invalid GFW location") from None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("Invalid GFW location")
    port = native.get("port_visit", {})
    anchorage = port.get("intermediateAnchorage") or port.get("startAnchorage") or {}
    # Encounter IDs end in .1/.2 for the two perspectives of the same meeting.
    native_id = (
        str(native["id"]) if event else digest([native["date"], vessels[0]["id"]])
    )
    canonical_id = (
        re.sub(r"\.[12]$", "", native_id) if product == "encounters" else native_id
    )
    row = {
        "record_id": digest([region["id"], digest(region), product, native_id]),
        "source_record_id": native_id,
        "canonical_event_id": canonical_id,
        "source": "gfw",
        "product": product,
        "dataset": dataset,
        "region_id": region["id"],
        "region_name": region["name"],
        "region_sha256": digest(region),
        "event_type": event_type,
        "timestamp": at,
        "observation_date": at[:10],
        "end_timestamp": end,
        "time_precision": "interval" if event else "day",
        "latitude": lat,
        "longitude": lon,
        "location_method": "event_mean_point" if event else "region_daily_aggregate",
        "port_id": str(anchorage.get("id") or anchorage.get("anchorageId") or ""),
        "port_name": anchorage.get("name") or anchorage.get("label") or "",
        "port_country": anchorage.get("flag") or anchorage.get("country") or "",
        "country": anchorage.get("flag") or anchorage.get("country") or "",
        "vessels": vessels,
        "vessel_type": "tanker"
        if any(v["vessel_type"] == "tanker" for v in vessels)
        else vessels[0]["vessel_type"]
        if len(vessels) == 1
        else "unknown",
        "confidence": port.get("confidence"),
        "hours": native.get("hours"),
        "gap_details": native.get("gap", {}),
        "encounter_type": native.get("encounter", {}).get("type", ""),
        "retrieved_at": receipt["retrieved_at"],
        "source_url": receipt["source_url"],
        "raw_receipt": receipt,
        "native": native,
        "identity_receipts": {
            v["id"]: identities[v["id"]]["receipt"]
            for v in vessels
            if v["id"] in identities
        },
        "methodology_id": method,
    }
    excluded = {"retrieved_at", "raw_receipt", "identity_receipts"}
    if method == V4_METHOD:
        excluded.add("source_url")
    semantic = {k: v for k, v in row.items() if k not in excluded}
    row["content_sha256"] = digest(semantic)
    return row


def merge(ledger, incoming, withdrawn=()):
    latest = {r["record_id"]: r for r in ledger}
    cohorts = {(r["record_id"], r["dataset"], r["methodology_id"]): r for r in ledger}
    result, seen = list(ledger), {}
    for row in incoming:
        rid = row["record_id"]
        if rid in seen and seen[rid] != row["content_sha256"]:
            raise ValueError("Conflicting GFW shipping duplicate")
        seen[rid] = row["content_sha256"]
        prior = latest.get(rid)
        cohort = (rid, row["dataset"], row["methodology_id"])
        existing = cohorts.get(cohort)
        if (
            existing
            and existing["revision_id"] not in withdrawn
            and existing["content_sha256"] == row["content_sha256"]
        ):
            continue
        row = dict(row, supersedes_revision_id=prior["revision_id"] if prior else "")
        row["revision_id"] = (
            rid + ":" + digest([row["supersedes_revision_id"], row["content_sha256"]])
        )
        latest[rid] = row
        cohorts[cohort] = row
        result.append(row)
    return result


def daily(current, coverage, affected=None):
    """Observed classified identities/events, with explicit query and type coverage."""
    by_scope = {}
    for row in current:
        key = (
            row["region_id"],
            row["region_sha256"],
            row["product"],
            row["observation_date"],
            row["dataset"],
            row["methodology_id"],
        )
        if affected is None or key[:4] in affected:
            by_scope.setdefault(key, []).append(row)
    days = {}
    affected_scopes = {}
    if affected is not None:
        for region, rh, product, day in affected:
            affected_scopes.setdefault((region, rh, product), []).append(day)
    for query in coverage:
        key = (query["region_id"], query["region_sha256"], query["product"])
        if affected is not None:
            for day in affected_scopes.get(key, []):
                if query["start"] <= day < query["end"]:
                    days[(*key, day)] = query
        else:
            cursor, end = (
                date.fromisoformat(query["start"]),
                date.fromisoformat(query["end"]),
            )
            while cursor < end:
                days[(*key, cursor.isoformat())] = query
                cursor += timedelta(days=1)
    result = []
    for (region, rh, product, day), query in sorted(days.items()):
        method = query.get("methodology_id", LEGACY_METHOD)
        rows = by_scope.get((region, rh, product, day, query["dataset"], method), [])
        if product == "ais_presence":
            rows = [r for r in rows if r["hours"] > 0]
        identities = {v["id"]: v for r in rows for v in r["vessels"]}
        unknown = sum(v["vessel_type"] == "unknown" for v in identities.values())
        tankers = [r for r in rows if r["vessel_type"] == "tanker"]
        if product == "port_visits":
            tankers = [r for r in tankers if str(r["confidence"]) == "4"]
        value = (
            len(
                {
                    v["id"]
                    for r in tankers
                    for v in r["vessels"]
                    if v["vessel_type"] == "tanker"
                }
            )
            if product == "ais_presence"
            else len({r["canonical_event_id"] for r in tankers})
        )
        result.append(
            {
                "region_id": region,
                "region_sha256": rh,
                "date": day,
                "product": product,
                "metric": METRICS[product],
                "value": None
                if (not rows and method != LEGACY_METHOD) or (value == 0 and unknown)
                else value,
                "observed_classified_count": value,
                "is_lower_bound": bool(unknown),
                "unit": "observed vessel identities"
                if product == "ais_presence"
                else "events",
                "unknown_vessel_count": unknown,
                "classified_vessel_count": len(identities) - unknown,
                "query_complete": True,
                "dataset": query["dataset"],
                "retrieved_at": query["retrieved_at"],
                "methodology_id": method,
                "evidence_revision_ids": sorted({r["revision_id"] for r in tankers}),
                "quality_notes": "AIS reception incomplete; count covers explicitly classified tankers only. "
                "Port visits require confidence 4; events counted on UTC start day. "
                "Regions overlap; do not sum region counts. No cargo inference. "
                "No observations, or no confirmed tankers plus unresolved types, is unavailable, not zero.",
            }
        )
        if method in (V4_METHOD, V3_METHOD):
            result[-1].update(
                observed_vessel_count=len(identities) if rows else None,
                known_tanker_count=sum(
                    v["vessel_type"] == "tanker" for v in identities.values()
                )
                if rows
                else None,
                classification_fraction=(len(identities) - unknown) / len(identities)
                if identities
                else None,
            )
    return result


def load(root, region_ids=None):
    manifest = read_json(root / "data/clean/gfw_shipping/current.json")
    if not manifest:
        from backend.collectors.monitoring.gfw_shipping_partitions import Tables

        return None, Tables(revisions=[], coverage=[], identities={}, daily=[])
    if manifest.get("schema_version") != SCHEMA:
        raise ValueError("GFW shipping schema unsupported")
    from backend.collectors.monitoring.gfw_shipping_partitions import (
        Tables,
        read,
        checkpoint,
    )

    # Selective synchronization can reuse previously validated immutable partitions.
    # Legacy monolithic/unvalidated snapshots still take the full validation path.
    scoped = (
        set(region_ids)
        if region_ids is not None
        and manifest.get("validation_policy") == "incremental_v1"
        and all(
            manifest["files"][name].get("encoding") == "partitioned-json-v1"
            for name in ("revisions", "daily")
        )
        and set(manifest.get("frontend", {})) == {r["id"] for r in manifest["regions"]}
        else None
    )
    tables = Tables(
        {
            name: read(root, entry, scoped if name in ("revisions", "daily") else None)
            for name, entry in manifest["files"].items()
        }
    )
    tables.loaded_regions = scoped
    tables["daily"].sort(
        key=lambda p: (p["region_id"], p["region_sha256"], p["product"], p["date"])
    )
    if manifest.get("validation_policy") == "incremental_v1":
        checkpoint(tables, manifest)
    if set(tables) != {"revisions", "coverage", "identities", "daily"}:
        raise ValueError("Incomplete shipping generation")
    return manifest, tables


def raw_payload(root, receipt):
    path = (root / receipt["raw_path"]).resolve()
    if not path.is_relative_to((root / "data/raw/gfw").resolve()):
        raise ValueError("Invalid shipping raw path")
    content = read_data_bytes(path)
    if digest(content) != receipt["raw_sha256"]:
        raise ValueError("Shipping raw checksum mismatch")
    return decode_response(content)


def select_identity(payload, vid):
    """Resolve a batch result without borrowing another vessel's identity."""
    if "entries" not in payload:
        return payload
    for entry in payload["entries"]:
        reported = entry.get("selfReportedInfo", [])
        if isinstance(reported, dict):
            reported = [reported]
        linked = entry.get("combinedSourcesInfo", [])
        if any(row.get("id") == vid for row in reported) or any(
            row.get("vesselId") == vid for row in linked
        ):
            return entry
    if vid in payload.get("metadata", {}).get("idsNotFound", []):
        return {}
    raise ValueError("Incomplete GFW identity batch; no query coverage published")


def validate(
    root,
    manifest,
    tables,
    revision_ids=None,
    query_hashes=None,
    withdrawal_hashes=None,
    verify_daily=True,
):
    previous = {}
    regions = {digest(r): r for r in manifest["regions"]}
    normalized_ids = {
        (
            row["region_sha256"],
            row["product"],
            row["dataset"],
            row["methodology_id"],
            row["source_record_id"],
        )
        for row in tables["revisions"]
    }
    cache, native_indexes = {}, {}

    def payload(receipt):
        key = receipt["raw_sha256"]
        if key not in cache:
            cache[key] = raw_payload(root, receipt)
        return cache[key]

    for row in tables["revisions"]:
        predecessor = previous.get(row["record_id"], "")
        previous[row["record_id"]] = row["revision_id"]
        if revision_ids is not None and row["revision_id"] not in revision_ids:
            continue
        if row["supersedes_revision_id"] != predecessor:
            raise ValueError("Shipping revision chain broken")
        expected_id = (
            row["record_id"]
            + ":"
            + digest([row["supersedes_revision_id"], row["content_sha256"]])
        )
        if row["revision_id"] != expected_id:
            raise ValueError("Invalid shipping revision hash")
        previous[row["record_id"]] = row["revision_id"]
        receipt = row["raw_receipt"]
        sha = receipt["raw_sha256"]
        if sha not in native_indexes:
            source = payload(receipt)
            entries = []
            for entry in source.get("entries", []):
                if "date" in entry or "id" in entry:
                    entries.append(entry)
                else:
                    entries.extend(
                        r
                        for group in entry.values()
                        if isinstance(group, list)
                        for r in group
                    )
            native_indexes[sha] = {digest(entry) for entry in entries}
        if digest(row["native"]) not in native_indexes[sha]:
            raise ValueError("Shipping observation not in raw payload")
        identities = {
            vid: {"payload": select_identity(payload(receipt), vid), "receipt": receipt}
            for vid, receipt in row["identity_receipts"].items()
        }
        region = regions.get(row["region_sha256"]) or row.get("region_snapshot")
        if not region or digest(region) != row["region_sha256"]:
            raise ValueError("Missing shipping geography provenance")
        if row["methodology_id"] not in (METHOD, V3_METHOD, V2_METHOD, LEGACY_METHOD):
            raise ValueError("Unsupported shipping methodology")
        expected = normalize(
            row["native"],
            row["raw_receipt"],
            row["dataset"],
            region,
            row["product"],
            identities,
            row["methodology_id"],
        )
        if any(row.get(k) != v for k, v in expected.items()):
            raise ValueError("Shipping normalization differs from raw evidence")
    for query in tables["coverage"]:
        if query_hashes is not None and digest(query) not in query_hashes:
            continue
        if (
            date.fromisoformat(query["start"]) >= date.fromisoformat(query["end"])
            or not query["receipts"]
        ):
            raise ValueError("Invalid shipping coverage window")
        for receipt in query["receipts"]:
            payload(receipt)
        if query.get("receipt_policy") == "final_report_v1":
            region = regions.get(query["region_sha256"])
            if not region or len(query["receipts"]) != 1:
                raise ValueError("Invalid shipping presence query provenance")
            receipt = query["receipts"][0]
            params, body = (
                receipt.get("params") or {},
                receipt.get("request_body") or {},
            )
            response = payload(receipt)
            if (
                params.get("date-range") != f"{query['start']},{query['end']}"
                or body.get("geojson") != region["geometry"]
                or response.get("nextOffset") not in (None, 0)
                or not isinstance(response.get("entries"), list)
            ):
                raise ValueError("Invalid shipping presence completion receipt")
            check_dataset(query["dataset"], params.get("datasets[0]", ""))
            for source_id in query_ids(root, query):
                key = (
                    query["region_sha256"],
                    query["product"],
                    query["dataset"],
                    query["methodology_id"],
                    source_id,
                )
                if key not in normalized_ids:
                    raise ValueError("Shipping presence observation was not normalized")
        if query["product"] in EVENTS:
            region = regions.get(query["region_sha256"])
            if not region:
                raise ValueError("Missing coverage geography")
            seen, offset, total = set(), 0, None
            for receipt in query["receipts"]:
                body = receipt.get("request_body") or {}
                params = receipt.get("params") or {}
                response = payload(receipt)
                if (
                    body.get("geometry") != region["geometry"]
                    or body.get("startDate") != query["start"]
                    or body.get("endDate") != query["end"]
                    or body.get("timeFilterMode") != "OVERLAP"
                    or params.get("offset") != offset
                ):
                    raise ValueError("Shipping coverage query provenance differs")
                requested = body.get("datasets", [])
                if len(requested) != 1 or not requested[0].startswith(
                    DATASETS[query["product"]]
                ):
                    raise ValueError("Shipping coverage query dataset differs")
                check_dataset(query["dataset"], requested[0])
                versions = response.get("metadata", {}).get("datasets") or []
                if len(versions) > 1 or (versions and versions[0] != query["dataset"]):
                    raise ValueError("Shipping coverage response dataset differs")
                count = response.get("total")
                if (
                    type(count) is not int
                    or count < 0
                    or (total is not None and count != total)
                ):
                    raise ValueError("Shipping coverage pagination total differs")
                total = count
                entries = response.get("entries")
                if not isinstance(entries, list):
                    raise ValueError("Shipping coverage lacks entries")
                for entry in entries:
                    if not entry.get("id") or entry["id"] in seen:
                        raise ValueError("Shipping coverage repeated event ID")
                    seen.add(entry["id"])
                    key = (
                        query["region_sha256"],
                        query["product"],
                        query["dataset"],
                        query.get("methodology_id", LEGACY_METHOD),
                        str(entry["id"]),
                    )
                    if key not in normalized_ids:
                        raise ValueError(
                            "Shipping coverage observation was not normalized"
                        )
                offset += len(entries)
                if offset < total and response.get("nextOffset") != offset:
                    raise ValueError("Shipping coverage pagination incomplete")
            if offset != total:
                raise ValueError("Shipping coverage pagination incomplete")
    validate_withdrawals(root, manifest, tables, withdrawal_hashes)
    current = active_rows(manifest, tables["revisions"])
    if verify_daily and daily(current, tables["coverage"]) != tables["daily"]:
        raise ValueError("Shipping daily series differs from stored evidence")


def publish(root, manifest, tables):
    from backend.collectors.monitoring.gfw_shipping_partitions import (
        partition_rows,
        write,
        checkpoint,
    )
    from backend.collectors.monitoring.gfw_shipping_summary import prepare

    baseline = getattr(tables, "baseline", None)
    new_revisions = [
        r
        for r in tables["revisions"]
        if not baseline or r["revision_id"] not in baseline["revisions"]
    ]
    new_queries = [
        q
        for q in tables["coverage"]
        if not baseline or digest(q) not in baseline["coverage"]
    ]
    new_withdrawals = [
        w
        for w in manifest.get("withdrawals", [])
        if not baseline or digest(w) not in baseline["withdrawals"]
    ]
    affected = {
        (r["region_id"], r["region_sha256"], r["product"], r["observation_date"])
        for r in new_revisions
    }
    changed_ids = {r["record_id"] for r in new_revisions}
    withdrawn_ids = {w["revision_id"] for w in new_withdrawals}
    for row in tables["revisions"]:
        if row["record_id"] in changed_ids or row["revision_id"] in withdrawn_ids:
            affected.add(
                (
                    row["region_id"],
                    row["region_sha256"],
                    row["product"],
                    row["observation_date"],
                )
            )
    for query in new_queries:
        cursor = date.fromisoformat(query["start"])
        while cursor < date.fromisoformat(query["end"]):
            affected.add(
                (
                    query["region_id"],
                    query["region_sha256"],
                    query["product"],
                    str(cursor),
                )
            )
            cursor += timedelta(days=1)
    # Canonical partition order survives loading without changing per-record revision chains.
    tables["revisions"] = [
        r
        for rows in partition_rows("revisions", tables["revisions"]).values()
        for r in rows
    ]
    current = active_rows(manifest, tables["revisions"])
    if baseline:
        untouched = [
            p
            for p in tables["daily"]
            if (p["region_id"], p["region_sha256"], p["product"], p["date"])
            not in affected
        ]
        tables["daily"] = untouched + daily(current, tables["coverage"], affected)
        tables["daily"].sort(
            key=lambda p: (p["region_id"], p["region_sha256"], p["product"], p["date"])
        )
        validate(
            root,
            manifest,
            tables,
            {r["revision_id"] for r in new_revisions},
            {digest(q) for q in new_queries},
            {digest(w) for w in new_withdrawals},
            verify_daily=False,
        )
    else:
        tables["daily"] = daily(current, tables["coverage"])
        validate(root, manifest, tables)
    folder = root / "data/clean/gfw_shipping/versions" / uuid.uuid4().hex
    previous_files = manifest.get("files", {})
    new_ids = {r["revision_id"] for r in new_revisions}
    dirty = {
        "revisions": {
            key
            for key, rows in partition_rows("revisions", tables["revisions"]).items()
            if any(r["revision_id"] in new_ids for r in rows)
        },
        "daily": {
            key
            for key, rows in partition_rows("daily", tables["daily"]).items()
            if any(
                (p["region_id"], p["region_sha256"], p["product"], p["date"])
                in affected
                for p in rows
            )
        },
    }
    files = {
        name: write(
            root,
            folder,
            name,
            value,
            previous_files.get(name),
            dirty.get(name) if baseline else None,
            tables.loaded_regions if name in ("revisions", "daily") else None,
        )
        for name, value in tables.items()
    }
    # New configured regions need explicit empty/partial frontend shards even
    # before their first successful query. They have no old ledger to materialize.
    if tables.loaded_regions is not None:
        tables.loaded_regions |= {r["id"] for r in manifest["regions"]} - set(
            manifest.get("frontend", {})
        )
    frontend = prepare(root, folder, manifest, tables)
    # Nothing references new partitions until the single atomic pointer replacement succeeds.
    committed = dict(
        manifest, files=files, frontend=frontend, validation_policy="incremental_v1"
    )
    atomic_write_json(committed, root / "data/clean/gfw_shipping/current.json")
    manifest.update(committed)
    checkpoint(tables, manifest)


def health(root, status, detail, at, successful=False, upstream_at=None):
    path = root / "state/gfw_shipping_health.json"
    prior = read_json(path, {})
    prior.update(
        source="gfw_shipping",
        poll_status=status,
        detail=detail,
        checked_at=at,
        last_attempt_at=at,
    )
    if (status == "ok" or successful) and upstream_at:
        prior["last_success_at"] = upstream_at
    atomic_write_json(prior, path)


def query_ids(root, query):
    """IDs from the complete archived response, including empty reports."""
    ids = set()
    for receipt in query["receipts"]:
        payload = raw_payload(root, receipt)
        for entry in payload.get("entries", []):
            if query["product"] in EVENTS:
                ids.add(str(entry["id"]))
            else:
                groups = (
                    [entry]
                    if "date" in entry
                    else [r for rows in entry.values() for r in (rows or [])]
                )
                for row in groups:
                    vid = row.get("vesselId") or row.get("vessel_id")
                    ids.add(digest([row["date"], str(vid)]))
    return ids


def validate_withdrawals(root, manifest, tables, withdrawal_hashes=None):
    revisions = {r["revision_id"]: r for r in tables["revisions"]}
    queries = {digest(q): q for q in tables["coverage"]}
    for withdrawal in manifest.get("withdrawals", []):
        if (
            withdrawal_hashes is not None
            and digest(withdrawal) not in withdrawal_hashes
        ):
            continue
        row = revisions.get(withdrawal["revision_id"])
        query = queries.get(withdrawal["query_sha256"])
        if not row or not query or not in_query(row, query):
            raise ValueError("Invalid shipping withdrawal provenance")
        if row["source_record_id"] in query_ids(root, query):
            raise ValueError("Withdrawn shipping record still present in query")


def in_query(row, query):
    # Only compare within an identical source cohort. Older cohorts remain archived.
    return (
        row["region_sha256"] == query["region_sha256"]
        and row["product"] == query["product"]
        and row["dataset"] == query["dataset"]
        and row["methodology_id"] == query["methodology_id"]
        and query["start"] <= row["observation_date"] < query["end"]
    )


def fetch_window(
    root, client, region, product, start, end, config, pending, dry_run=False
):
    """Keep complete activity responses while enrichment or a later job is interrupted."""
    saved = read_json(pending, {}) if not dry_run else {}
    if saved.get("complete"):
        for receipt in saved["receipts"]:
            raw_payload(root, receipt)
        return saved["rows"], saved["receipts"], saved["dataset"]
    before = len(client.receipts)
    if product in EVENTS:
        rows, receipts, dataset = client.events_for(
            region, product, str(start), str(end), config
        )
    else:
        rows = client.report(region, product, str(start), str(end), config)
        receipts = [
            r
            for r in client.receipts[before:]
            if (r.get("params") or {}).get("date-range") == f"{start},{end}"
            and (r.get("request_body") or {}).get("geojson") == region["geometry"]
        ]
        # Polls and recovered reports belonging to another scope are audit evidence,
        # not evidence that this query completed. Keep the final response only.
        if rows:
            receipts = [rows[-1][1]]
        elif receipts:
            receipts = [receipts[-1]]
        dataset = report_dataset(
            root, rows, receipts, config["products"][product]["dataset"]
        )
        rows = [(native, receipt, dataset) for native, receipt, _ in rows]
    if not dry_run:
        atomic_write_json(
            {"complete": True, "rows": rows, "receipts": receipts, "dataset": dataset},
            pending,
        )
    return rows, receipts, dataset


def enrich(
    root, client, identities, ids, config, now, remaining, dry_run=False, changed=None
):
    """Bound identity work separately; unresolved identity never blocks activity storage."""
    changed = changed if changed is not None else set()
    cache_path = root / "state/gfw_shipping/identity_cache.json"
    durable = read_json(cache_path, {}) if not dry_run else {}
    for vid, cached in durable.items():
        if (
            vid not in identities
            or cached["receipt"]["retrieved_at"]
            > identities[vid]["receipt"]["retrieved_at"]
        ):
            raw_payload(root, cached["receipt"])
            identities[vid] = cached
            changed.add(vid)
    missing = [
        vid
        for vid in dict.fromkeys(ids)
        if vid not in identities
        or timestamp(now) - timestamp(identities[vid]["receipt"]["retrieved_at"])
        > timedelta(days=config["identity_cache_days"])
    ]
    while missing and remaining[0] > 0:
        batch = missing[:10] if hasattr(client, "identities_many") else missing[:1]
        if hasattr(client, "identities_many"):
            result = client.identities_many(batch)
        else:
            payload, receipt = client.identity(batch[0])
            result = {batch[0]: {"payload": payload, "receipt": receipt}}
        identities.update(result)
        changed.update(result)
        remaining[0] -= 1
        missing = missing[len(batch) :]
        if not dry_run:
            atomic_write_json(identities, cache_path)


def refresh_classifications(manifest, tables, identity_ids=None):
    incoming = []
    for row in active_rows(manifest, tables["revisions"]):
        if row["methodology_id"] != METHOD or (
            identity_ids is not None
            and not any(v["id"] in identity_ids for v in row["vessels"])
        ):
            continue
        updated = normalize(
            row["native"],
            row["raw_receipt"],
            row["dataset"],
            row["region_snapshot"],
            row["product"],
            tables["identities"],
            METHOD,
        )
        updated["region_snapshot"] = row["region_snapshot"]
        incoming.append(updated)
    tables["revisions"] = merge(
        tables["revisions"],
        incoming,
        {w["revision_id"] for w in manifest.get("withdrawals", [])},
    )


def scope_key(region, product, settings):
    # Settings such as availability notes and enrichment budgets do not invalidate checkpoints.
    return digest([region, product, settings["dataset"], METHOD])


class ShippingWindow(NamedTuple):
    region: dict
    product: str
    start: date
    end: date
    mode: str
    cursor_index: int | None


class Reconciliation(NamedTuple):
    job_id: str
    execution_id: str
    first: date
    last: date
    completed_queries: set[str]


def _plan_reconciliation(
    root, reconcile, bounds, regions, config, manifest, jobs, dry_run
):
    """Resume an incomplete execution or plan a fresh replay of the same dates."""
    first, last = bounds
    job_id = digest(
        [reconcile, regions, config["products"], config["chunk_days"], METHOD]
    )
    previous_job = manifest.get("reconciliation", {})
    execution_path = root / "state/gfw_shipping/reconciliation.json"
    saved_execution = read_json(execution_path, {}) if not dry_run else {}
    finished_execution = (
        previous_job.get("execution_id") if previous_job.get("finished") else None
    )
    if (
        saved_execution.get("id") == job_id
        and saved_execution.get("execution_id") != finished_execution
    ):
        execution_id = saved_execution["execution_id"]
    else:
        execution_id = uuid.uuid4().hex
    if not dry_run:
        atomic_write_json({"id": job_id, "execution_id": execution_id}, execution_path)
    done = (
        set(previous_job.get("completed", []))
        if previous_job.get("execution_id") == execution_id
        else set()
    )
    windows = []
    cursor = first
    while cursor <= last:
        end = min(
            cursor + timedelta(days=config["chunk_days"]), last + timedelta(days=1)
        )
        windows.extend(
            ShippingWindow(r, p, cursor, end, "reconcile", None) for r, p in jobs
        )
        cursor = end
    return windows, Reconciliation(job_id, execution_id, first, last, done)


def _plan_routine_windows(
    config, now, manifest, jobs, tasks, tasks_path, committed_queries, dry_run
):
    """Plan bounded work in cursor order, carrying forward old scope keys and pending tasks."""
    windows = []
    for offset in range(len(jobs)):
        index = (manifest["cursor"] + offset) % len(jobs)
        region, product = jobs[index]
        settings = config["products"][product]
        key = scope_key(region, product, settings)
        scope = manifest["scopes"].get(key)
        if scope is None:
            for method in (METHOD, V3_METHOD, V2_METHOD, LEGACY_METHOD):
                old_key = next(
                    (
                        k
                        for k in (
                            digest([region, product, settings, method]),
                            digest([region, product, settings["dataset"], method]),
                        )
                        if k in manifest["scopes"]
                    ),
                    "",
                )
                if old_key:
                    scope = manifest["scopes"].pop(old_key)
                    manifest["scopes"][key] = scope
                    break
        target = max(
            date.fromisoformat(config["history_start"]),
            date.fromisoformat(
                settings.get("available_start") or config["history_start"]
            ),
        )
        cutoff = (timestamp(now) - timedelta(hours=settings["delay_hours"])).date()
        task = tasks.get(key)
        if task and task.get("commit_sha256") in committed_queries:
            tasks.pop(key)
            if not dry_run:
                atomic_write_json(tasks, tasks_path)
            task = None
        window = (
            (
                date.fromisoformat(task["start"]),
                date.fromisoformat(task["end"]),
                task["mode"],
            )
            if task and date.fromisoformat(task["end"]) <= cutoff
            else next_window(scope, cutoff, target, config, now)
        )
        if (
            window
            and cutoff > target
            and not (
                scope
                and scope.get("status") == "unavailable"
                and scope.get("checked_at", "")[:10] == now[:10]
            )
        ):
            windows.append(ShippingWindow(region, product, *window, index))
    return windows


def _enrich_window_identities(
    root, client, tables, ids, config, now, remaining, dry_run, changed, manifest
):
    """Keep collecting activity when this account lacks access to identity enrichment."""
    try:
        enrich(
            root,
            client,
            tables["identities"],
            ids,
            config,
            now,
            remaining,
            dry_run,
            changed,
        )
    except ValueError as exc:
        if not re.search(r"GFW HTTP (403|404|422)", str(exc)):
            raise
        manifest["identity_enrichment"] = {
            "status": "unavailable",
            "detail": str(exc),
            "checked_at": now,
        }
        remaining[0] = 0


def _normalize_window(rows, window: ShippingWindow, requested_dataset, identities):
    """Validate the source dataset and interval before accepting a complete response."""
    region, product, start, end, _, _ = window
    incoming = []
    for native, receipt, resolved in rows:
        check_dataset(resolved, requested_dataset)
        row = normalize(native, receipt, resolved, region, product, identities, METHOD)
        if product == "ais_presence":
            if not str(start) <= row["observation_date"] < str(end):
                raise ValueError("GFW presence outside query")
        elif timestamp(row["timestamp"]) >= timestamp(str(end) + "T00:00:00Z") or (
            row["end_timestamp"]
            and timestamp(row["end_timestamp"]) < timestamp(str(start) + "T00:00:00Z")
        ):
            raise ValueError("GFW event outside overlap query")
        row["region_snapshot"] = region
        incoming.append(row)
    return incoming


def _apply_window_to_ledger(manifest, tables, query, incoming, changes, now, reconcile):
    """Apply a complete query to the revisions, withdrawals and coverage in memory."""
    current = active_rows(manifest, tables["revisions"])
    observed = {r["record_id"] for r in incoming}
    disappeared = [
        r for r in current if in_query(r, query) and r["record_id"] not in observed
    ]
    old = {(r["record_id"], r["dataset"], r["methodology_id"]): r for r in current}
    unique = {(r["record_id"], r["dataset"], r["methodology_id"]): r for r in incoming}
    for cohort, row in unique.items():
        if cohort not in old:
            changes["added"] += 1
        elif old[cohort]["content_sha256"] != row["content_sha256"]:
            changes["modified"] += 1
    changes["removed"] += len(disappeared)
    for row in disappeared:
        manifest["withdrawals"].append(
            {
                "revision_id": row["revision_id"],
                "query_sha256": digest(query),
                "retrieved_at": now,
                "reason": "Absent from complete "
                + ("reconciliation" if reconcile else "recent replay")
                + " query",
            }
        )
    tables["revisions"] = merge(
        tables["revisions"],
        incoming,
        {w["revision_id"] for w in manifest["withdrawals"]},
    )
    tables["coverage"].append(query)


def _reconciliation_progress(execution: Reconciliation, now, *, finished):
    return {
        "id": execution.job_id,
        "execution_id": execution.execution_id,
        "completed": sorted(execution.completed_queries),
        "finished": finished,
        "start": str(execution.first),
        "end": str(execution.last),
        "checked_at": now,
    }


def _commit_window(
    root,
    client,
    window,
    config,
    manifest,
    tables,
    changed_identity_ids,
    tasks,
    tasks_path,
    key,
    query,
    pending,
    completed,
    reconcile,
):
    """Mark the task, publish the ledger, and then retire the pending response and failure."""
    region, product, start, end, _, _ = window
    receipts = query["receipts"]
    completed_at = query["retrieved_at"]
    if not reconcile:
        tasks[key]["commit_sha256"] = digest(query)
        atomic_write_json(tasks, tasks_path)
    refresh_classifications(manifest, tables, changed_identity_ids)
    publish(root, manifest, tables)
    changed_identity_ids.clear()
    fetched_at = max(
        (r["retrieved_at"] for r in receipts if r.get("retrieved_at")), default=None
    )
    health(
        root,
        "running",
        f"{completed} windows committed this run; history remains partial",
        completed_at,
        successful=True,
        upstream_at=fetched_at,
    )
    pending.unlink(missing_ok=True)
    if not reconcile:
        tasks.pop(key, None)
        atomic_write_json(tasks, tasks_path)
    failures_path = root / "state/gfw_shipping_failures.json"
    failures = read_json(failures_path, {})
    failures.pop(key, None)
    atomic_write_json(failures, failures_path)
    # Cached Events pages are only for this pending window, never for a fresh replay.
    if hasattr(client, "clear_pages"):
        client.clear_pages(region, product, str(start), str(end), config)


def _recover_window_error(
    root,
    client,
    window,
    config,
    manifest,
    tables,
    tasks,
    tasks_path,
    key,
    scope,
    pending,
    error,
    now,
    reconcile,
    dry_run,
):
    """Return whether a failed window can be skipped, preserving resumable transport failures."""
    region, product, start, end, _, index = window
    detail = str(error)
    transport_failure = "GFW network" in detail or bool(
        re.search(r"HTTP (429|5\d\d)", detail)
    )
    if not dry_run and not transport_failure:
        # A failed integrity check must not pin a stale or inconsistent query forever.
        pending.unlink(missing_ok=True)
        if not reconcile:
            tasks.pop(key, None)
            atomic_write_json(tasks, tasks_path)
        if hasattr(client, "clear_pages"):
            client.clear_pages(region, product, str(start), str(end), config)
    if re.search(r"GFW HTTP (403|404|422)", detail) and not reconcile:
        manifest["scopes"][key] = dict(
            scope,
            region_id=region["id"],
            region_sha256=digest(region),
            product=product,
            status="unavailable",
            detail=detail,
            checked_at=now,
        )
        manifest["cursor"] = index + 1
        if not dry_run:
            publish(root, manifest, tables)
        return "unavailable"
    if not dry_run:
        failures_path = root / "state/gfw_shipping_failures.json"
        failures = read_json(failures_path, {})
        failures[key] = {
            "region_id": region["id"],
            "product": product,
            "status": "failed",
            "detail": detail,
            "checked_at": now,
        }
        atomic_write_json(failures, failures_path)
    if not reconcile and (
        "pagination" in detail.lower() or "page budget" in detail.lower()
    ):
        return "pagination"
    return None


def sync(
    root,
    config,
    regions,
    token=None,
    client=None,
    now=None,
    reconcile=None,
    dry_run=False,
):
    """Routine bounded collection, or explicit inclusive historical reconciliation.

    Dry-run archives source evidence but never changes committed data, checkpoints,
    classifications or health. An interrupted explicit job resumes on its next invocation.
    """
    from backend.collectors.monitoring.gfw_shipping_summary import coverage_summary
    from backend.collectors.monitoring.gfw_shipping_summary import intervals

    live_clock = now is None
    now = iso(now or utc_now())
    token = token_from_env(root) if token is None else token
    if not token:
        if not dry_run:
            health(
                root,
                "skipped",
                "GFW_API_TOKEN absent; historical observations retained",
                now,
            )
        return None
    check_config(config, regions)
    if reconcile:
        first, last = map(date.fromisoformat, reconcile)
        if first > last or first < date(2012, 1, 1):
            raise ValueError(
                "Invalid reconciliation dates (inclusive; earliest 2012-01-01)"
            )
        if last >= min(
            (timestamp(now) - timedelta(hours=s["delay_hours"])).date()
            for s in config["products"].values()
        ):
            raise ValueError(
                "Reconciliation end must precede the source availability cutoff"
            )
    client = client or ShippingClient(root, token, max_requests=config["max_requests"])
    client.cache_pages = not dry_run
    with locked(root, "gfw_shipping"):
        prior, tables = load(root, {r["id"] for r in regions} if dry_run else set())
        stored_regions = {digest(r): r for r in (prior or {}).get("regions", [])}
        stored_regions.update({digest(r): r for r in regions})
        stored_config = dict(
            config,
            products={
                **(prior or {}).get("config", {}).get("products", {}),
                **config["products"],
            },
        )
        manifest = {
            **(prior or {}),
            "schema_version": SCHEMA,
            "methodology_id": METHOD,
            "config": stored_config,
            "regions": list(stored_regions.values()),
            "computed_at": now,
            "scopes": dict((prior or {}).get("scopes", {})),
            "cursor": (prior or {}).get("cursor", 0),
            "withdrawals": list((prior or {}).get("withdrawals", [])),
        }
        tasks_path = root / "state/gfw_shipping/tasks.json"
        tasks = read_json(tasks_path, {})
        committed_queries = {digest(q) for q in tables["coverage"]}
        jobs = [(r, p) for r in regions for p in config["products"]]
        remaining = [config.get("max_identity_batches", 10)]
        changed_identity_ids = set()
        changes = {"added": 0, "modified": 0, "removed": 0}
        completed, stopped = 0, ""
        failed_scopes = []
        if not dry_run:
            health(
                root,
                "running",
                "Historical reconciliation"
                if reconcile
                else "Bounded regional synchronization",
                now,
            )
        execution = None
        if reconcile:
            windows, execution = _plan_reconciliation(
                root,
                reconcile,
                (first, last),
                regions,
                config,
                manifest,
                jobs,
                dry_run,
            )
        else:
            windows = _plan_routine_windows(
                config,
                now,
                manifest,
                jobs,
                tasks,
                tasks_path,
                committed_queries,
                dry_run,
            )
        try:
            for window in windows:
                region, product, start, end, mode, index = window
                query_id = digest(
                    [
                        region,
                        product,
                        config["products"][product]["dataset"],
                        str(start),
                        str(end),
                        METHOD,
                        mode,
                        execution.execution_id if execution else None,
                    ]
                )
                if execution and query_id in execution.completed_queries:
                    if not dry_run:
                        (
                            root / "state/gfw_shipping/pending" / (query_id + ".json")
                        ).unlink(missing_ok=True)
                        if hasattr(client, "clear_pages"):
                            client.clear_pages(
                                region, product, str(start), str(end), config
                            )
                    continue
                if completed >= config["max_chunks"]:
                    stopped = "Completed-window budget reached"
                    break
                key = scope_key(region, product, config["products"][product])
                scope = manifest["scopes"].get(key, {})
                if mode == "backfill" and scope.get("dataset"):
                    covered = [
                        q
                        for q in tables["coverage"]
                        if q["region_sha256"] == digest(region)
                        and q["product"] == product
                        and q["dataset"] == scope["dataset"]
                        and q.get("methodology_id") == METHOD
                    ]
                    _, missing, _ = intervals(covered, str(start), str(end))
                    if not missing:
                        manifest["scopes"][key] = dict(
                            scope,
                            start=min(str(start), scope["start"]),
                            next_mode="refresh",
                        )
                        manifest["cursor"] = index + 1
                        continue
                # Ordinary runs materialize one regional ledger at a time.
                # Completed regions have already committed their immutable files.
                if (
                    not dry_run
                    and tables.loaded_regions is not None
                    and tables.loaded_regions != {region["id"]}
                ):
                    _, tables = load(root, {region["id"]})
                pending = root / "state/gfw_shipping/pending" / (query_id + ".json")
                client.page_namespace = query_id
                if not reconcile and not dry_run:
                    tasks[key] = {"start": str(start), "end": str(end), "mode": mode}
                    atomic_write_json(tasks, tasks_path)
                print(
                    f"GFW shipping {region['id']} {product}: {start} to {end} ({mode})",
                    flush=True,
                )
                try:
                    rows, receipts, dataset = fetch_window(
                        root,
                        client,
                        region,
                        product,
                        start,
                        end,
                        config,
                        pending,
                        dry_run,
                    )
                    ids = [
                        str(v["id"])
                        for native, _, _ in rows
                        for v in participants(native, product)
                    ]
                    _enrich_window_identities(
                        root,
                        client,
                        tables,
                        ids,
                        config,
                        now,
                        remaining,
                        dry_run,
                        changed_identity_ids,
                        manifest,
                    )
                    incoming = _normalize_window(
                        rows,
                        window,
                        config["products"][product]["dataset"],
                        tables["identities"],
                    )
                    completed_at = iso(utc_now()) if live_clock else now
                    query = {
                        "region_id": region["id"],
                        "region_sha256": digest(region),
                        "product": product,
                        "start": str(start),
                        "end": str(end),
                        "dataset": dataset,
                        "retrieved_at": completed_at,
                        "receipts": receipts,
                        "methodology_id": METHOD,
                    }
                    if product == "ais_presence":
                        query["receipt_policy"] = "final_report_v1"
                    _apply_window_to_ledger(
                        manifest, tables, query, incoming, changes, now, reconcile
                    )
                    # Reconciliation may be disjoint; routine bounds advance only for contiguous windows.
                    if not reconcile:
                        manifest["scopes"][key] = {
                            "region_id": region["id"],
                            "region_sha256": digest(region),
                            "product": product,
                            "start": min(str(start), scope.get("start", str(start))),
                            "end": max(str(end), scope.get("end", str(end))),
                            "refreshed_on": now[:10],
                            "last_success_at": completed_at,
                            "status": "available",
                            "dataset": dataset,
                            "next_mode": "refresh"
                            if mode == "backfill"
                            else "backfill",
                        }
                        manifest["cursor"] = index + 1
                    else:
                        execution.completed_queries.add(query_id)
                        manifest["reconciliation"] = _reconciliation_progress(
                            execution, now, finished=False
                        )
                    completed += 1
                    manifest["computed_at"] = completed_at
                    manifest["changes"] = changes
                    if not dry_run:
                        _commit_window(
                            root,
                            client,
                            window,
                            config,
                            manifest,
                            tables,
                            changed_identity_ids,
                            tasks,
                            tasks_path,
                            key,
                            query,
                            pending,
                            completed,
                            reconcile,
                        )
                except RequestBudgetReached as exc:
                    stopped = str(exc)
                    if index is not None:
                        manifest["cursor"] = index + 1
                    break
                except ValueError as exc:
                    recovered = _recover_window_error(
                        root,
                        client,
                        window,
                        config,
                        manifest,
                        tables,
                        tasks,
                        tasks_path,
                        key,
                        scope,
                        pending,
                        exc,
                        now,
                        reconcile,
                        dry_run,
                    )
                    if not recovered:
                        raise
                    if recovered == "pagination":
                        failed_scopes.append(
                            {
                                "region_id": region["id"],
                                "product": product,
                                "detail": str(exc),
                            }
                        )
                        manifest["cursor"] = index + 1
            # Background enrichment also progresses on days without new activity windows.
            if not reconcile and remaining[0] and not stopped:
                ids = [
                    v["id"]
                    for row in active_rows(manifest, tables["revisions"])
                    for v in row["vessels"]
                ]
                try:
                    _enrich_window_identities(
                        root,
                        client,
                        tables,
                        ids,
                        config,
                        now,
                        remaining,
                        dry_run,
                        changed_identity_ids,
                        manifest,
                    )
                except RequestBudgetReached as exc:
                    stopped = str(exc)
            refresh_classifications(manifest, tables, changed_identity_ids)
            if execution:
                manifest["reconciliation"] = _reconciliation_progress(
                    execution, now, finished=not stopped
                )
            finished_at = iso(utc_now()) if live_clock else now
            manifest["computed_at"] = finished_at
            manifest.update(
                quota=getattr(client, "quota", {}),
                completed_chunks=completed,
                budget_note=stopped,
                changes=changes,
                failed_scopes=failed_scopes,
            )
            if not dry_run:
                publish(root, manifest, tables)
                summary = coverage_summary(manifest, tables)
                partial = (
                    bool(stopped or failed_scopes)
                    or (
                        tables.loaded_regions is not None
                        and tables.loaded_regions
                        != {r["id"] for r in manifest["regions"]}
                    )
                    or any(
                        s["status"] != "complete"
                        for r in summary
                        for s in r["products"]
                    )
                )
                fetched_at = max(
                    (
                        r["retrieved_at"]
                        for q in tables["coverage"]
                        for r in q["receipts"]
                        if r.get("retrieved_at")
                    ),
                    default=None,
                )
                health(
                    root,
                    "partial" if partial else "ok",
                    f"{completed} completed query windows. {stopped} Historical progress is reported per region/product.",
                    finished_at,
                    successful=bool(completed),
                    upstream_at=fetched_at,
                )
            print(
                ("Dry-run " if dry_run else "") + "changes: " + json.dumps(changes),
                flush=True,
            )
            return manifest
        except KeyboardInterrupt:
            if not dry_run:
                health(
                    root,
                    "partial",
                    "Interrupted synchronization; completed windows and pending responses retained",
                    iso(utc_now()) if live_clock else now,
                )
            raise
        except Exception as exc:
            if not dry_run:
                health(root, "failed", redact_sensitive_text(exc, [token]), now)
            raise
        finally:
            atomic_write_json(
                {"attempted_at": now, "requests": client.receipts, "dry_run": dry_run},
                root / "data/raw/gfw/shipping_polls" / (uuid.uuid4().hex + ".json"),
            )
