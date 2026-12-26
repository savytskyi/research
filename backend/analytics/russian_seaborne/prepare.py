"""Separate observations, apparent movements, modelled payload and customs evidence."""

from collections import defaultdict
import csv
import gzip
import hashlib
import io
import json
import math
from urllib.parse import urlparse

from backend.analytics.tanker_activity.core import stamp
from backend.analytics.tanker_activity.sync import process
from backend.analytics.russian_seaborne import customs
from backend.analytics.russian_seaborne.norway import report as norway_report
from backend.storage.locks import LockTimeout

AIS_METHOD = "russian_seaborne_ais_v2"


def nullable(value):
    try:
        return (
            float(value) if value is not None and math.isfinite(float(value)) else None
        )
    except (TypeError, ValueError):
        return None


def identity_labels(points):
    """Conservative classification over the requested observed period, by MMSI."""
    groups = defaultdict(set)
    imos = defaultdict(set)
    for p in points:
        groups[p["mmsi"]].add(
            "unknown"
            if p["identity_conflict"] or p["conflicting_fix"]
            else p["classification"]
        )
        if p["imo"]:
            imos[p["mmsi"]].add(p["imo"])
    return {
        m: next(iter(labels)) if len(labels) == 1 and len(imos[m]) <= 1 else "unknown"
        for m, labels in groups.items()
    }


def movement_groups(events, event_type):
    """Merge overlapping detections for the same AIS identity, retaining evidence.

    This is deduplication of apparent transitions, not a verified voyage ID.
    Requiring intersecting brackets avoids merging separate return visits.
    """
    grouped = defaultdict(list)
    for e in sorted(
        (e for e in events if e["type"] == event_type and e.get("zone") == "terminal"),
        key=lambda e: (e["time_bracket"][0], e["event_id"]),
    ):
        key = (e["region_id"], e["mmsi"], e["imo"])
        start, end = map(stamp, e["time_bracket"])
        previous = grouped[key][-1] if grouped[key] else None
        if previous and max(previous["start"], start) <= min(previous["end"], end):
            previous["start"], previous["end"] = (
                max(previous["start"], start),
                min(previous["end"], end),
            )
            previous["event_ids"].add(e["event_id"])
        else:
            grouped[key].append(
                dict(
                    region_id=e["region_id"],
                    date=e["timestamp"][:10],
                    start=start,
                    end=end,
                    event_ids={e["event_id"]},
                )
            )
    return [g for groups in grouped.values() for g in groups]


def ais_report(root, config, db, now, references=()):
    result = process(root, config, db, now, references)
    # A comparison reference is not automatically independent confirmation.
    # Shared AIS/model sources cannot establish independently confirmed calls.
    independent = {
        r["reference_id"]
        for r in references
        if r.get("independent_evidence") is True
        and str(r.get("confirmation_basis") or "").strip()
        and not any(
            urlparse(r["evidence_url"]).hostname == host
            or (urlparse(r["evidence_url"]).hostname or "").endswith("." + host)
            for host in (
                "globalfishingwatch.org",
                "digitraffic.fi",
                "portwatch.imf.org",
                "aisstream.io",
            )
        )
    }
    confirmations = {
        c["event_id"]: c
        for c in result["validation"]["checks"]
        if c["matched"] and c["reference_id"] in independent
    }
    confirmed_departures = {
        e["event_id"]
        for e in result["events"]
        if e["event_id"] in confirmations
        and e["type"] == "tanker_departure"
        and e.get("zone") == "terminal"
    }
    departures = movement_groups(result["events"], "tanker_departure")
    arrivals = movement_groups(result["events"], "tanker_arrival")
    daily, vessels = [], []
    for region in result["regions"]:
        points = [
            p
            for p in result["positions"]
            if p["region_id"] == region["id"] and p["zone"] != "outside"
        ]
        groups = defaultdict(list)
        for p in points:
            groups[p["timestamp"][:10]].append(p)
        for day, pp in sorted(groups.items()):
            identities = {p["mmsi"] for p in pp}
            # Conflicting labels for one identity do not establish tanker status.
            labels = identity_labels(pp)
            tankers = {m for m, label in labels.items() if label == "tanker"}
            unknown = {m for m, label in labels.items() if label == "unknown"}
            day_departures = [
                g
                for g in departures
                if g["region_id"] == region["id"] and g["date"] == day
            ]
            daily.append(
                {
                    "region_id": region["id"],
                    "date": day,
                    "observed_vessels": len(identities),
                    "methodology_id": AIS_METHOD,
                    "ais_tanker_identities": len(tankers)
                    if tankers or not unknown
                    else None,
                    "unclassified_vessels": len(unknown),
                    "apparent_tanker_exits": len(day_departures),
                    "confirmed_tanker_departures": sum(
                        bool(g["event_ids"] & confirmed_departures)
                        for g in day_departures
                    )
                    or None,
                    "classification_fraction": (len(identities) - len(unknown))
                    / len(identities),
                    "source_urls": sorted(
                        {p["source_url"] for p in pp if p.get("source_url")}
                    ),
                    "evidence_ids": [p["id"] for p in pp],
                    "coverage": "sampled AIS only; no observation-free days zero-filled",
                }
            )
        latest = {}
        for p in sorted(
            points,
            key=lambda p: (p["timestamp"], p["received_at"], p["source"], p["id"]),
        ):
            latest[p["mmsi"]] = p
        for p in latest.values():
            vessels.append(
                {
                    k: p.get(k)
                    for k in (
                        "region_id",
                        "mmsi",
                        "imo",
                        "name",
                        "classification",
                        "classification_basis",
                        "timestamp",
                        "received_at",
                        "destination",
                        "destination_timestamp",
                        "destination_basis",
                        "source",
                        "source_url",
                        "id",
                        "raw_response_sha256",
                    )
                }
            )
        region_departures = [g for g in departures if g["region_id"] == region["id"]]
        region["confirmed_tanker_departures"] = (
            sum(bool(g["event_ids"] & confirmed_departures) for g in region_departures)
            or None
        )
        region["terminal_departures"] = len(region_departures) if points else None
        region["terminal_arrivals"] = (
            sum(g["region_id"] == region["id"] for g in arrivals) if points else None
        )
        region["coverage_start"] = min((p["timestamp"] for p in points), default=None)
        labels = identity_labels(points)
        region["unclassified_vessels"] = (
            sum(label == "unknown" for label in labels.values()) if points else None
        )
        region["tanker_vessels"] = (
            sum(label == "tanker" for label in labels.values())
            if points
            and (region["unclassified_vessels"] == 0 or "tanker" in labels.values())
            else None
        )
        region["classification_fraction"] = (
            (len(labels) - region["unclassified_vessels"]) / len(labels)
            if labels
            else None
        )
        region["tanker_classification_fraction"] = (
            region["tanker_vessels"] / len(labels)
            if labels and region["tanker_vessels"] is not None
            else None
        )
        region["scope_confidence"] = (
            "opportunistic AIS reception; analyst area, unverified berth limits"
        )
        region["freshness_threshold_seconds"] = config["presence_max_age_seconds"]
        if not points:
            region["observed_vessels"] = None
            region["tanker_vessels"] = None
    events = []
    for e in result["events"]:
        row = dict(e, cargo_quantity=None, cargo_type=None)
        row["independently_confirmed"] = e["event_id"] in confirmations
        if row["independently_confirmed"]:
            row["confirmation"] = confirmations[e["event_id"]]
        events.append(row)
    return {
        "regions": result["regions"],
        "daily": daily,
        "vessels": vessels,
        "events": events,
        "methodology_id": AIS_METHOD,
        "sanctions": result["sanctions"],
        "validation": result["validation"],
        "raw_count": result["raw_count"],
        "rejected_count": len(result["rejected"]),
        "confirmed_departure_count": sum(
            bool(g["event_ids"] & confirmed_departures) for g in departures
        ),
        "confidence": "AIS self-report and geofence evidence; loading unverified",
    }


def gfw_report(root, config):
    """Reuse small checksum-verified shipping shards; never load the ledger."""
    from backend.collectors.monitoring.official_store import digest

    path = root / "data/clean/gfw_shipping/current.json"
    if not path.exists():
        return {"status": "unavailable", "regions": []}
    manifest = json.loads(path.read_text())
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported GFW generation")
    regions = []
    for region in config["regions"]:
        entry = manifest.get("frontend", {}).get(region["id"])
        if not entry:
            continue
        file = (root / entry["path"]).resolve()
        if not file.is_relative_to(
            (root / "data/clean/gfw_shipping/versions").resolve()
        ):
            raise ValueError("Invalid GFW frontend path")
        content = file.read_bytes()
        if digest(content) != entry["sha256"]:
            raise ValueError("GFW frontend checksum mismatch")
        data = json.loads(content)
        summary = data["coverage"]
        if summary["region_id"] != region["id"]:
            raise ValueError("GFW shard geography mismatch")
        regions.append(
            {
                **summary,
                "provenance": entry,
                "basis": "GFW sampled AIS identities; classification incomplete, no cargo or departure confirmation",
                "source_url": "https://globalfishingwatch.org/our-apis/",
            }
        )
    return {
        "status": "available" if regions else "unavailable",
        "regions": regions,
        "computed_at": manifest["computed_at"],
        "note": "Separate source counts; do not add to Finnish AIS counts. Empty completed queries do not establish zero vessel activity or exports.",
    }


def portwatch_report(root, config, now):
    from backend.collectors.monitoring.portwatch_policy import portwatch_usage
    from backend.collectors.monitoring.portwatch_global import load_current, read_object

    if not portwatch_usage(root, history=True):
        return {"status": "permission_required", "daily": [], "disruptions": []}
    ids = {r["portwatch_id"] for r in config["regions"] if r.get("portwatch_id")}
    manifest, tables = load_current(root, ("ports_daily",), ids)
    if not manifest:
        return {"status": "unavailable", "daily": [], "disruptions": []}
    mappings = {
        r["portwatch_id"]: r["id"] for r in config["regions"] if r.get("portwatch_id")
    }
    daily = []
    for row in tables["ports_daily"].to_dict("records"):
        age_days = (stamp(now) - stamp(row["date"] + "T00:00:00+00:00")).days
        daily.append(
            {
                "region_id": mappings[row["entity_id"]],
                "portwatch_id": row["entity_id"],
                "date": row["date"],
                "source_age_days": age_days,
                "freshness": "stale" if age_days > 14 else "within_14_day_threshold",
                "tanker_port_calls": nullable(row["portcalls_tanker"]),
                "estimated_tanker_payload_tonnes": nullable(row["export_tanker"]),
                "calls_7d": nullable(row.get("portcalls_tanker_7d")),
                "calls_30d": nullable(row.get("portcalls_tanker_30d")),
                "activity_z1y": nullable(row.get("portcalls_tanker_7d_z1y")),
                "source_url": row["source_url"],
                "retrieved_at": row["retrieved_at"],
                "provisional": str(row.get("provisional")).lower() == "true",
                "quality_flag": row["quality_flag"],
                "revision_status": row["revision_status"],
                "series_sha256": manifest["files"]["series"]["ports"][row["entity_id"]][
                    "sha256"
                ],
                "confidence": "source-modelled tanker payload; cargo and Russian origin unresolved",
            }
        )
    content = gzip.decompress(
        read_object(root, manifest["files"]["disruptions"], "objects")
    ).decode()
    disruptions = []
    for row in csv.DictReader(io.StringIO(content)):
        affected = set(row.get("affected_ids", "").split(";")) & ids
        if affected:
            disruptions.append(
                dict(row, region_ids=sorted(mappings[pid] for pid in affected))
            )
    return {
        "status": "available" if daily else "unavailable",
        "daily": daily,
        "disruptions": disruptions,
        "generation": manifest["generation"],
        "computed_at": manifest["computed_at"],
        "coverage_sha256": manifest["files"]["coverage"]["sha256"],
        "note": "Tanker calls are apparent AIS-derived calls, not departures. Modelled tanker payload is not verified crude/product exports. Novorossiysk can include non-Russian origin crude. Kozmino has no verified matching ID.",
        "attribution": "Sources: UN Global Platform; IMF PortWatch",
        "source_url": "https://portwatch.imf.org/",
    }


def customs_report(root, db=None, now=None, rebuild=False):
    """Reuse committed customs presentation; preserve reporter, partner basis and unit.

    No sum of mirrors, EU aggregates/members, sources, products or modes. With ``db`` only new and revised slices are
    read; without it every slice is, which gives the same report.
    """
    folder = root / "data/derived/petroleum_trade"
    path = folder / "index.json"
    if not path.exists():
        return {
            "status": "unavailable",
            "series": [],
            "note": "No retained customs presentation",
        }
    index = json.loads(path.read_text())
    entries = customs.quantity_slices(index)
    processing = {}
    if db is None:
        rows = {customs.slice_key(e): customs.russian_rows(folder, e) for e in entries}
    else:
        rows, processing = customs.current_rows(folder, entries, db, now, rebuild)
    series = []
    for entry in entries:
        selected = rows[customs.slice_key(entry)]
        if not selected:
            continue
        series.append(
            {
                "source": entry["source"],
                "reporter": entry["reporter"],
                "product": entry["product"],
                "flow": entry["flow"],
                "unit": entry["unit"],
                "measure": entry["measure"],
                "slice_sha256": entry["sha256"],
                "rows": selected,
                "confidence": "reported customs quantity, revisable; transport mode and Russian terminal unresolved",
            }
        )
    return {
        "status": "available" if series else "unavailable",
        "series": series,
        "processing": processing,
        "published_at": index["published_at"],
        "note": (
            "Confirmed means quantity reported by customs, not independently verified cargo. Importer "
            "mirrors and Russian exporter reports remain separate. All transport modes unless "
            "explicitly reported; no terminal allocation. Consignment-only partners are excluded from "
            "Russian-origin quantities."
        ),
    }


def build(root, config, db, now, feed, references=(), rebuild_customs=False):
    ais = ais_report(root, config, db, now, references)
    statuses = {}
    reports = {}
    for name, loader in [
        ("gfw", lambda: gfw_report(root, config)),
        ("portwatch", lambda: portwatch_report(root, config, now)),
        ("customs", lambda: customs_report(root, db, now, rebuild_customs)),
    ]:
        try:
            reports[name] = loader()
        except LockTimeout:
            raise  # a busy database says nothing about the evidence: keep the published version
        except Exception as exc:
            reports[name] = {
                "status": "failed",
                "detail": type(exc).__name__,
                "daily": [],
                "disruptions": [],
                "series": [],
                "regions": [],
            }
        statuses[name] = reports[name]["status"]
    for r in ais["regions"]:
        r["freshness_age_hours"] = (
            round(
                (stamp(now) - stamp(r["latest_observation"])).total_seconds() / 3600, 2
            )
            if r["latest_observation"]
            else None
        )
    payload_status = statuses["portwatch"]
    if payload_status == "available" and not any(
        row["estimated_tanker_payload_tonnes"] is not None
        for row in reports["portwatch"]["daily"]
    ):
        payload_status = "unavailable"
    customs_status = statuses["customs"]
    if customs_status == "available" and not any(
        nullable(row.get("value")) is not None
        for s in reports["customs"]["series"]
        for row in s["rows"]
    ):
        customs_status = "unavailable"
    return {
        "schema_version": 1,
        "source": "russian_seaborne",
        "computed_at": now,
        "config_sha256": hashlib.sha256(
            json.dumps(config, sort_keys=True).encode()
        ).hexdigest(),
        "ais": ais,
        "portwatch": reports["portwatch"],
        "customs": reports["customs"],
        "norwegian_transit": norway_report(root, db, now),
        "gfw": reports["gfw"],
        "feed": feed,
        "source_review": config["source_review"],
        "reviewed_on": config["reviewed_on"],
        "statuses": statuses,
        "metrics": [
            {
                "metric": "vessel_activity",
                "basis": "observed",
                "status": "available" if ais["vessels"] else "unavailable",
            },
            {
                "metric": "apparent_tanker_exits",
                "basis": "estimated_geofence_transition",
                "status": "available"
                if any(
                    e["type"] == "tanker_departure" and e.get("zone") == "terminal"
                    for e in ais["events"]
                )
                else "unavailable",
            },
            {
                "metric": "confirmed_tanker_departures",
                "basis": "independent_reference_match",
                "status": "sample_only"
                if ais["confirmed_departure_count"]
                else "unavailable",
            },
            {
                "metric": "estimated_tanker_payload",
                "basis": "PortWatch model, unresolved commodity/origin",
                "status": payload_status,
            },
            {
                "metric": "estimated_crude_product_movements",
                "basis": "cargo attribution required",
                "status": "unavailable",
            },
            {
                "metric": "confirmed_customs_quantities",
                "basis": "reported customs, transport mode unresolved",
                "status": customs_status,
            },
            {
                "metric": "confirmed_disruptions",
                "basis": "independent operation evidence required",
                "status": "unavailable",
            },
        ],
        "limitations": [
            "Baltic AIS is partial regional reception and cannot represent complete Russian exports.",
            "No cargo volumes are inferred from vessel counts, AIS tanker codes, destination text or draught changes.",
            "Geofence exits are apparent movements. Confirmations require a reference with an explicit independence declaration and basis; the collector does not authenticate that declaration.",
            "AIS destination is self-reported intent, may be stale or erroneous, and is not a confirmed discharge location.",
            "Russian port location does not prove Russian cargo origin; CPC Kazakhstan flows and transshipment need separate cargo evidence.",
            "Reception gaps and statistical activity anomalies do not confirm AIS disabling, sanctions evasion or terminal disruption.",
            "Missing observations stay unavailable. No days without received AIS evidence are zero-filled.",
            "PortWatch, GFW and AIS share inputs; agreement is not independent confirmation.",
        ],
    }
