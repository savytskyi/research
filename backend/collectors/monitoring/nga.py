"""Official NGA SMAPS facts; geography/severity are separately labelled local rules."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import csv
import io
import math
import json
import random
import re
import time
import uuid
import requests
from shapely.geometry import Point, box
from backend.collectors.monitoring.official_store import digest
from backend.common.file_lock import locked
from backend.storage.path_io import atomic_write_bytes, data_digest, read_data_bytes
from backend.common.common import atomic_write_json, utc_now
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.paths import ROOT

BASE = "https://msi.nga.mil/api/publications/smaps"
RULE_VERSION = "nga-v3"
# Bounded per-run retry for transient 429/5xx; the scheduler's own backoff covers longer outages.
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
RETRY_BASE_SECONDS = 5
RETRY_CAP_SECONDS = 60
from backend.collectors.monitoring.nga_time import (
    date_time,
    explicit_expiry,
    validity_details,
)
from backend.collectors.monitoring.nga_geo import (
    coordinates as source_coordinates,
    source_geometry,
    geometry_matches,
    proximity,
)


def coordinates(text):
    return [list(p) for p in source_coordinates(text)]


def validity(text, published):
    return validity_details(text, published)[:3]


def matching(text, points, config, geometry=None):
    # Do not infer a polygon from a collection of unrelated hazard points.
    words = re.sub(r"[^A-Z0-9]+", " ", text.upper()).strip()
    found = []
    for region in config["regions"]:
        basis = []
        if any(
            re.search(r"(?<!\w)" + re.escape(alias) + r"(?!\w)", words)
            for alias in region["aliases"]
        ):
            basis.append("explicit_place_name")
        if any(
            box(*region["bbox"]).covers(Point(p))
            and not any(
                box(*excluded).covers(Point(p))
                for excluded in region.get("excluded_bboxes", [])
            )
            for p in points
        ):
            basis.append("coordinate_in_monitoring_box")
        if geometry:
            methods = geometry_matches(geometry, region)
            if any(
                m not in {"source_position", "source_structured_position"}
                for m in methods
            ):
                basis.append("source_geometry_intersects_monitoring_area")
        if basis:
            found.append(
                {
                    "id": region["id"],
                    "name": region["name"],
                    "basis": basis,
                    "oil_context": region["oil_context"],
                }
            )
    return found


def severity(category, text):
    """Navigation review priority, never a supply-loss measurement or price signal."""
    upper = re.sub(r"\s+", " ", text.upper())
    if category == "CANCEL MSG":
        return "info", "cancellation_notice"
    if category in {"PORT CLOSURE", "MINE", "MINE ADRIFT"}:
        return "high", "source_category_closure_or_mine"
    if re.search(r"\b(SECURITY INCIDENT|PIRACY|ATTACK|BLOCKADE)\b", upper):
        return "high", "security_keyword_review_required"
    if category in {
        "MARINE CASUALTY",
        "DERELICT VESSEL",
        "VESSEL ABANDONED",
        "GPS JAMMING",
        "DANGEROUS WRECK",
        "MISSILE OPERATIONS",
        "GUNNERY EXERCISES",
    }:
        return "medium", "source_category_navigation_risk"
    return "low", "routine_or_unclassified_navigation_notice"


def identity(kind, number, year):
    return f"nga:{kind}:{int(number)}/{int(year)}"


def structured_coordinate(raw):
    try:
        lat, lon = float(raw.get("latitude")), float(raw.get("longitude"))
        if (
            math.isfinite(lat)
            and math.isfinite(lon)
            and abs(lat) <= 90
            and abs(lon) <= 180
        ):
            return [round(lon, 7), round(lat, 7)]
    except (ValueError, TypeError):
        pass
    return None


def normalize(raw, config, infrastructure=None):
    text = raw.get("msgText")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Missing NGA warning text")
    published = date_time(raw.get("createdOn"))
    if not published:
        raise ValueError("Unparseable NGA createdOn")
    kind = str(raw.get("msgType") or "").strip()
    if not kind:
        raise ValueError("Missing NGA message type")
    number = raw.get("msgSqncNumber")
    year = int(published[:4])
    record_id = identity(kind, number, year)
    points = coordinates(text)
    structured = structured_coordinate(raw)
    if structured is not None and structured not in points:
        points.append(structured)
    category = raw.get("category") or "UNKNOWN"
    if category == "null":
        category = "UNKNOWN"
    level, rule = severity(category, text)
    valid_from, valid_until, validity_basis, windows = validity_details(text, published)
    geometry, geometry_issues = source_geometry(text, structured)
    assets = (
        proximity(
            geometry, infrastructure["assets"], infrastructure.get("threshold_nm", 10)
        )
        if infrastructure
        else []
    )
    # Preserve all temporal wording when a precise validity interval cannot be established.
    temporal = [
        line.strip()
        for line in text.splitlines()
        if re.search(
            r"\b(THRU|UNTIL|DAILY|CANCEL THIS MSG|EFFECTIVE|FROM)\b", line, re.I
        )
    ]
    refs = []
    for clause in re.findall(r"\bCANCEL\b([^\n]*(?:\n\s+[^\n]*)?)", text, re.I):
        for ref in re.finditer(
            r"(HYDROPAC|HYDROLANT|HYDROARC|NAVAREA\s+(?:IV|XII))\s+(\d+)/(\d{2,4})\b",
            clause,
            re.I,
        ):
            rk, rn, ry = ref.groups()
            ry = int(ry)
            ry = ry + 2000 if ry < 100 else ry
            target = identity(re.sub(r"\s+", " ", rk.upper()), rn, ry)
            if target not in refs:
                refs.append(target)
    source_status = str(raw.get("status") or "")
    if source_status not in {"INFORCE", "CANCELED", "CANCELLED"}:
        raise ValueError("Unknown NGA status: " + source_status)
    regions = matching(
        text + "\n" + str(raw.get("oceans") or ""), points, config, geometry
    )
    url = "https://msi.nga.mil/NavWarnings"  # The public API ignored number/year filters in live verification.
    return dict(
        record_id=record_id,
        warning_identifier=f"{kind} {number}/{year}",
        source="NGA Maritime Safety Information",
        source_url=url,
        published_at=published,
        publication_time_original=raw.get("createdOn"),
        valid_from=valid_from,
        valid_until=valid_until,
        validity_basis=validity_basis,
        validity_windows_json=json.dumps(windows),
        validity_text="\n".join(temporal),
        warning_expires_at=explicit_expiry(text),
        cancelled_at=date_time(raw.get("cancelledOn")),
        source_status=source_status,
        warning_category=category,
        original_text=text,
        navarea=raw.get("navArea") or "",
        message_type=kind,
        source_oceans=raw.get("oceans") or "",
        geographic_coordinates_json=json.dumps(points),
        warning_geometry_json=json.dumps(geometry),
        geometry_issues_json=json.dumps(geometry_issues),
        infrastructure_matches_json=json.dumps(assets),
        infrastructure_sha256=digest(infrastructure) if infrastructure else "",
        source_coordinates_original_json=json.dumps(
            [raw.get("longitude"), raw.get("latitude")]
        ),
        coordinate_basis="source_structured_and_text"
        if structured is not None
        else "source_text"
        if points
        else "unknown",
        geographic_area_text=str(raw.get("oceans") or ""),
        region_matches_json=json.dumps(regions),
        cancellation_targets_json=json.dumps(refs),
        severity=level,
        severity_rule=rule,
        rule_version=RULE_VERSION,
        geography_version=config["version"],
        geography_sha256=digest(config),
        market_impact="not_established",
        outgoing_id=str(raw.get("outgoingID") or ""),
        source_msg_id=str(raw.get("msgID") or ""),
    )


def parse(payload, config, infrastructure=None):
    if not isinstance(payload, dict) or not isinstance(payload.get("smaps"), list):
        raise ValueError("Expected NGA smaps array, not HTML or API error")
    return [normalize(row, config, infrastructure) for row in payload["smaps"]]


# Transport/ingestion IDs can change without a warning revision.
SOURCE_FACTS = (
    "original_text",
    "warning_category",
    "publication_time_original",
    "source_status",
    "cancelled_at",
    "navarea",
    "message_type",
    "source_oceans",
    "source_coordinates_original_json",
)


def source_facts_equal(previous, row):
    return all(
        previous.get(k) == row.get(k)
        for k in SOURCE_FACTS
        if k != "source_coordinates_original_json" or (previous.get(k) and row.get(k))
    )


SEMANTIC = (
    "record_id",
    "published_at",
    "valid_until",
    "cancelled_at",
    "source_status",
    "warning_category",
    "original_text",
    "navarea",
    "message_type",
    "source_oceans",
)


def merge(ledger, incoming, retrieved_at, receipt):
    result = list(ledger)
    latest = {row["record_id"]: row for row in ledger}
    # Resolve overlapping status snapshots before merging into revision history.
    # Replaying an unchanged active/cancelled pair must not append A→C every poll.
    grouped = {}
    for row in incoming:
        grouped.setdefault(row["record_id"], []).append(row)
    selected = []
    for record_id, candidates in grouped.items():
        cancelled = [
            r for r in candidates if r["source_status"] in {"CANCELED", "CANCELLED"}
        ]
        candidates = cancelled or candidates
        unique = {
            digest(
                [{k: r[k] for k in SEMANTIC}, r.get("source_coordinates_original_json")]
            ): r
            for r in candidates
        }
        if len(unique) != 1:
            raise ValueError("Conflicting NGA revisions in one snapshot: " + record_id)
        selected.append(next(iter(unique.values())))
    for row in sorted(selected, key=lambda r: (r["published_at"], r["record_id"])):
        previous = latest.get(row["record_id"])
        semantic_hash = digest({k: row[k] for k in SEMANTIC})
        derived_fields = (
            "valid_from",
            "validity_basis",
            "validity_text",
            "region_matches_json",
            "geography_sha256",
            "severity",
            "severity_rule",
            "rule_version",
            "warning_expires_at",
            "geographic_coordinates_json",
            "coordinate_basis",
            "warning_geometry_json",
            "geometry_issues_json",
            "validity_windows_json",
            "infrastructure_matches_json",
            "infrastructure_sha256",
            "source_coordinates_original_json",
        )
        if (
            previous
            and previous["semantic_sha256"] == semantic_hash
            and all(previous.get(k) == row.get(k) for k in derived_fields)
        ):
            continue
        revision_id = digest(
            [
                row["record_id"],
                previous["revision_id"] if previous else "",
                semantic_hash,
            ]
        )
        added = {
            **row,
            "semantic_sha256": semantic_hash,
            "revision_id": revision_id,
            "supersedes_revision_id": previous["revision_id"] if previous else "",
            "revision_kind": "normalization_update"
            if previous and source_facts_equal(previous, row)
            else "source_update"
            if previous
            else "initial_observation",
            "retrieved_at": retrieved_at,
            "raw_receipt_json": json.dumps(row.get("_receipt", receipt)),
        }
        added.pop("_receipt", None)
        result.append(added)
        latest[row["record_id"]] = added
    return result


def reclassify_retained(root, ledger, config, infrastructure, seen_ids, now):
    """Rebuild local fields for retained warnings from their original archived response.

    No upstream retrieval is claimed: the old receipt/time are preserved and the
    new normalization time is recorded independently.
    """
    latest = {row["record_id"]: row for row in ledger}
    cached = {}
    for row in latest.values():
        if row["record_id"] in seen_ids or row.get("rule_version") == RULE_VERSION:
            continue
        receipt = json.loads(row["raw_receipt_json"])
        relative = receipt.get("raw_path", "")
        path = (root / relative).resolve()
        if not path.is_relative_to((root / "data/raw/nga").resolve()):
            raise ValueError("Unsafe retained NGA raw path")
        if relative not in cached:
            content = read_data_bytes(path)
            if digest(content) != receipt["raw_sha256"]:
                raise ValueError("Retained NGA raw checksum mismatch")
            cached[relative] = json.loads(content)["smaps"]
        candidates = [
            raw
            for raw in cached[relative]
            if raw.get("msgText") == row["original_text"]
            and str(raw.get("msgType")) == row["message_type"]
            and raw.get("createdOn") == row["publication_time_original"]
        ]
        if len(candidates) != 1:
            raise ValueError(
                "Cannot identify retained NGA warning in archived response"
            )
        normalized = normalize(candidates[0], config, infrastructure)
        normalized["normalized_at"] = now
        ledger = merge(ledger, [normalized], row["retrieved_at"], receipt)
    return ledger


def warning_expiry(row):
    if "warning_expires_at" in row:
        return row["warning_expires_at"]
    # Read old generations conservatively: operation windows never cancel warnings.
    return (
        row.get("valid_until", "")
        if row.get("validity_basis", "").startswith("explicit_self_cancellation_time")
        else ""
    )


def current_rows(ledger, active_ids, now):
    latest = {row["record_id"]: row for row in ledger}
    cancelled = {}
    for row in latest.values():
        for target in json.loads(row["cancellation_targets_json"]):
            cancelled[target] = row
    result = []
    for row in latest.values():
        if not json.loads(row["region_matches_json"]) and not json.loads(
            row.get("infrastructure_matches_json", "[]")
        ):
            continue
        status = (
            "active"
            if row["record_id"] in active_ids
            else "not_in_latest_active_snapshot"
        )
        ref = cancelled.get(row["record_id"])
        if row["source_status"] in {"CANCELED", "CANCELLED"} or ref:
            status = "cancelled"
        expiry = warning_expiry(row)
        if (
            status == "active"
            and expiry
            and datetime.fromisoformat(expiry.replace("Z", "+00:00"))
            <= datetime.fromisoformat(now.replace("Z", "+00:00"))
        ):
            status = "expired_by_explicit_time"
        result.append(
            {
                **row,
                "effective_status": status,
                "cancellation_revision_id": ref["revision_id"] if ref else "",
                "status_as_of": now,
            }
        )
    return sorted(
        result, key=lambda r: (r["published_at"], r["record_id"]), reverse=True
    )


def read_tables(root):
    path = root / "data/clean/nga/current.json"
    if not path.exists():
        return [], []
    manifest = json.loads(path.read_text())
    tables = []
    for name in ("warnings", "revisions"):
        entry = manifest["files"][name]
        target = (root / entry["path"]).resolve()
        if not target.is_relative_to((root / "data/clean/nga/versions").resolve()):
            raise ValueError("Unsafe NGA snapshot path")
        if data_digest(target) != entry["sha256"]:
            raise ValueError("NGA snapshot integrity failure")
        tables.append(
            list(csv.DictReader(io.StringIO(read_data_bytes(target).decode())))
        )
    # Revision labels are derived provenance metadata, not a change to source facts.
    by_revision = {}
    for row in tables[1]:
        previous = by_revision.get(row["supersedes_revision_id"])
        row["revision_kind"] = (
            "normalization_update"
            if previous and source_facts_equal(previous, row)
            else "source_update"
            if previous
            else "initial_observation"
        )
        by_revision[row["revision_id"]] = row
    for row in tables[0]:
        if row["revision_id"] in by_revision:
            row["revision_kind"] = by_revision[row["revision_id"]]["revision_kind"]
    return tables


def commit(root, ledger, rows, coverage, extra_tables=None):
    generation = uuid.uuid4().hex
    files = {}
    for name, table in [
        ("warnings", rows),
        ("revisions", ledger),
        *(extra_tables or {}).items(),
    ]:
        content = io.StringIO()
        fields = list(dict.fromkeys(k for row in table for k in row))
        if not fields:
            fields = ["record_id", "revision_id"]
        writer = csv.DictWriter(content, fieldnames=fields)
        writer.writeheader()
        writer.writerows(table)
        # backend.common.common.atomic_write_bytes stores a clean dataset path as typed rows in DuckDB; the manifest records the
        # digest of its canonical rendering (data_digest), which read_tables verifies.
        data = content.getvalue().encode()
        path = f"data/clean/nga/versions/{generation}/{name}.csv"
        atomic_write_bytes(root / path, data)
        files[name] = dict(path=path, sha256=data_digest(root / path), rows=len(table))
    atomic_write_json(
        dict(schema_version=RULE_VERSION, files=files, coverage=coverage),
        root / "data/clean/nga/current.json",
    )


class SourceUnavailable(Exception):
    """NGA did not serve a snapshot; `failure` keeps the exact response facts for the health file."""

    def __init__(self, failure):
        super().__init__(failure["message"])
        self.failure = failure


def retry_after_seconds(value, now=None):
    """Retry-After as seconds (delta-seconds or HTTP-date), else None."""
    if not value:
        return None
    value = str(value).strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, int((when - (now or datetime.now(timezone.utc))).total_seconds()))


def response_failure(response, attempt, error):
    status = getattr(response, "status_code", None)
    headers = getattr(response, "headers", None) or {}
    body = (getattr(response, "text", "") or "")[:20000]
    # During a planned outage Akamai serves NGA's static "MSI IS CURRENTLY UNDER MAINTENANCE" page with HTTP 503.
    maintenance = status == 503 and "UNDER MAINTENANCE" in body.upper()
    return dict(
        kind="source_maintenance" if maintenance else "http_error",
        http_status=status,
        url=redact_sensitive_text(getattr(response, "url", "") or ""),
        content_type=headers.get("Content-Type", ""),
        retry_after=headers.get("Retry-After", ""),
        server=headers.get("Server", ""),
        attempts=attempt,
        message=(
            "NGA MSI portal under maintenance (HTTP 503 maintenance page)"
            if maintenance
            else redact_sensitive_text(error)
        ),
    )


def fetch_snapshot(fetch, url, params, sleep=time.sleep, jitter=random.uniform):
    """One status snapshot with bounded retry: exponential backoff + jitter, Retry-After honoured up to the cap.

    A maintenance page, a non-transient status or a Retry-After beyond the cap ends the run at once; the
    scheduler's backoff decides when to try again instead of polling a known outage.
    """
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            return fetch(url, params=params, timeout=45, retries=1)
        except requests.HTTPError as error:
            failure = response_failure(error.response, attempt, error)
            retry_after = retry_after_seconds(failure["retry_after"])
            if (
                failure["kind"] == "source_maintenance"
                or failure["http_status"] not in RETRY_STATUSES
                or attempt == MAX_ATTEMPTS
                or (retry_after or 0) > RETRY_CAP_SECONDS
            ):
                raise SourceUnavailable(failure) from error
            wait = (
                retry_after
                if retry_after is not None
                else min(RETRY_CAP_SECONDS, RETRY_BASE_SECONDS * 3 ** (attempt - 1))
            )
        except (requests.Timeout, requests.ConnectionError) as error:
            if attempt == MAX_ATTEMPTS:
                raise SourceUnavailable(
                    dict(
                        kind="network",
                        http_status=None,
                        url=url,
                        content_type="",
                        retry_after="",
                        server="",
                        attempts=attempt,
                        message=redact_sensitive_text(error),
                    )
                ) from error
            wait = min(RETRY_CAP_SECONDS, RETRY_BASE_SECONDS * 3 ** (attempt - 1))
        sleep(wait + jitter(0, wait * 0.25))


def failed_health(previous, now, error):
    """Keep the last good observation fields; mark stale and record the exact failure and outage streak."""
    failure = {
        **getattr(
            error,
            "failure",
            dict(kind="collector_error", message=redact_sensitive_text(error)),
        ),
        "at": now,
    }
    continuing = previous.get("poll_status") == "failed"
    return {
        **previous,
        "poll_status": "failed",
        "checked_at": now,
        "last_attempt_at": now,
        "detail": failure["message"],
        "freshness_status": "stale",
        "last_failure": failure,
        "consecutive_failures": (
            previous.get("consecutive_failures", 1) if continuing else 0
        )
        + 1,
        # Unknown ('') when the streak began before this field existed; last_success_at still bounds it.
        "failing_since": previous.get("failing_since", "") if continuing else now,
    }


# Confirmed planned maintenance (the static 503 page): wait longer the longer it lasts, instead of the scheduler's
# 15 min .. 4 h failure backoff (Oct 29 - Nov 15 2026: 17 days, 93 attempts). (consecutive failures, hours).
MAINTENANCE_HOLD_HOURS = ((2, 3), (8, 6), (None, 12))


def hold_after_failure(root, health):
    """Scheduler hold (lib/source_hold.py) for a confirmed maintenance page or an explicit long Retry-After."""
    from datetime import timedelta
    from backend.common.source_hold import set_hold

    failure = health.get("last_failure") or {}
    now = datetime.fromisoformat(health["last_attempt_at"])
    retry_after = retry_after_seconds(failure.get("retry_after"), now)
    if failure.get("kind") == "source_maintenance":
        streak = health.get("consecutive_failures", 1)
        hours = next(
            h for limit, h in MAINTENANCE_HOLD_HOURS if limit is None or streak <= limit
        )
        seconds = max(hours * 3600, retry_after or 0)
        return set_hold(
            root,
            "nga",
            now + timedelta(seconds=seconds),
            kind="upstream_outage",
            now=now,
            reason=f"NGA MSI maintenance page (HTTP 503), {streak} consecutive failed polls",
        )
    if retry_after and retry_after > RETRY_CAP_SECONDS:
        kind = (
            "rate_limited" if failure.get("http_status") == 429 else "upstream_outage"
        )
        return set_hold(
            root,
            "nga",
            now + timedelta(seconds=retry_after),
            kind=kind,
            now=now,
            reason=f"NGA HTTP {failure.get('http_status')} with Retry-After {failure.get('retry_after')}",
        )
    return None


def run(root=ROOT, fetch=get, sleep=time.sleep):
    root = Path(root)
    with locked(root, "nga"):
        now = utc_now()
        receipts = []
        try:
            config = json.loads((root / "config/nga_regions.json").read_text())
            infrastructure_path = root / "config/nga_infrastructure.json"
            infrastructure = (
                json.loads(infrastructure_path.read_text())
                if infrastructure_path.exists()
                else None
            )
            _, ledger = read_tables(root)
            incoming = []
            active_ids = set()
            endpoints = []
            # Full global snapshots avoid relying on geographic/year filters which can be ignored.
            for status in ("active", "cancelled"):
                response = fetch_snapshot(
                    fetch, BASE, {"status": status, "output": "json"}, sleep=sleep
                )
                data = response.content
                sha = digest(data)
                raw_path = f"data/raw/nga/payloads/{sha}.json"
                atomic_write_bytes(root / raw_path, data)
                receipt = dict(
                    source_url=response.url,
                    retrieved_at=now,
                    http_status=response.status_code,
                    content_type=response.headers.get("Content-Type", ""),
                    raw_path=raw_path,
                    raw_sha256=sha,
                    etag=response.headers.get("ETag", ""),
                    last_modified=response.headers.get("Last-Modified", ""),
                )
                receipts.append(receipt)
                atomic_write_json(
                    receipt, root / f"data/raw/nga/receipts/{uuid.uuid4().hex}.json"
                )
                parsed = parse(response.json(), config, infrastructure)
                expected = (
                    {"INFORCE"} if status == "active" else {"CANCELED", "CANCELLED"}
                )
                if any(r["source_status"] not in expected for r in parsed):
                    raise ValueError("NGA status filter response mismatch")
                if status == "active":
                    active_ids.update(r["record_id"] for r in parsed)
                incoming.extend({**r, "_receipt": receipt} for r in parsed)
                endpoints.append(
                    dict(
                        url=response.url,
                        http_status=response.status_code,
                        records=len(parsed),
                        earliest_publication=min(
                            (r["published_at"] for r in parsed), default=None
                        ),
                        latest_publication=max(
                            (r["published_at"] for r in parsed), default=None
                        ),
                    )
                )
            ledger = reclassify_retained(
                root,
                ledger,
                config,
                infrastructure,
                {r["record_id"] for r in incoming},
                now,
            )
            ledger = merge(ledger, incoming, now, None)
            rows = current_rows(ledger, active_ids, now)
            from backend.collectors.monitoring.nga_security import (
                collect as collect_security,
            )

            security_incidents, security_reports, security = collect_security(
                root, fetch, config, now
            )
            coverage = dict(
                collected_at=now,
                endpoints=endpoints,
                regions=config["regions"],
                geography_method=config["method"],
                matched_current_records=len(rows),
                active_relevant=sum(r["effective_status"] == "active" for r in rows),
                region_counts={
                    r["id"]: sum(
                        r["id"]
                        in [m["id"] for m in json.loads(row["region_matches_json"])]
                        for row in rows
                    )
                    for r in config["regions"]
                },
                active_region_counts={
                    r["id"]: sum(
                        row["effective_status"] == "active"
                        and r["id"]
                        in [m["id"] for m in json.loads(row["region_matches_json"])]
                        for row in rows
                    )
                    for r in config["regions"]
                },
                gaps=[
                    "ASAM stopped updating on 2024-06-30; its incident archive is historical, not a current incident feed",
                    "NGA retransmissions are not a complete feed of every NAVAREA coordinator or local coastal warning",
                    "No throughput loss, tanker cargo classification or oil-price impact is established by this feed",
                ],
                security=security,
                infrastructure=infrastructure or {"assets": []},
                rule_version=RULE_VERSION,
                geography_sha256=digest(config),
            )
            commit(
                root,
                ledger,
                rows,
                coverage,
                {
                    "security_incidents": security_incidents,
                    "security_reports": security_reports,
                },
            )
            health = dict(
                poll_status="ok",
                checked_at=now,
                last_attempt_at=now,
                last_success_at=now,
                latest_observation_at=max(
                    (r["published_at"] for r in incoming), default=""
                ),
                detail=f"{len(active_ids)} global in-force IDs; {coverage['active_relevant']} relevant active warnings; {len(ledger)} retained revisions",
                freshness_status="current_snapshot",
                source="nga",
            )
            atomic_write_json(health, root / "state/nga_health.json")
            from backend.common.source_hold import clear_hold

            clear_hold(root, "nga")
            print(json.dumps(coverage, indent=2))
            return 0
        except Exception as error:
            health_path = root / "state/nga_health.json"
            previous = (
                json.loads(health_path.read_text()) if health_path.exists() else {}
            )
            health = failed_health(previous, now, error)
            atomic_write_json(health, health_path)
            hold_after_failure(root, health)
            # The committed ledger is untouched: the last good warnings stay visible and are flagged stale.
            print(
                "NGA collection failed: "
                + health["detail"]
                + " (last good snapshot retained)"
            )
            return 1


def validate(root=ROOT):
    warnings, ledger = read_tables(Path(root))
    ids = set()
    latest = {}
    for row in ledger:
        if row["revision_id"] in ids:
            raise ValueError("Duplicate NGA revision")
        if row["supersedes_revision_id"] and row[
            "supersedes_revision_id"
        ] != latest.get(row["record_id"]):
            raise ValueError("Broken NGA revision chain")
        if row["semantic_sha256"] != digest({k: row[k] for k in SEMANTIC}):
            raise ValueError("NGA semantic checksum mismatch")
        if row["revision_id"] != digest(
            [row["record_id"], row["supersedes_revision_id"], row["semantic_sha256"]]
        ):
            raise ValueError("NGA revision identity checksum mismatch")
        ids.add(row["revision_id"])
        latest[row["record_id"]] = row["revision_id"]
        json.loads(row["geographic_coordinates_json"])
        json.loads(row["region_matches_json"])
    if len({r["record_id"] for r in warnings}) != len(warnings):
        raise ValueError("Duplicate NGA current warning")
    if any(latest.get(r["record_id"]) != r["revision_id"] for r in warnings):
        raise ValueError("NGA current revision mismatch")
    return len(ledger)
