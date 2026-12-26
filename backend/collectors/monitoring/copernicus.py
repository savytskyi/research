"""Incremental public CDSE STAC discovery. No full-product asset downloads."""

from datetime import timedelta
import json
from urllib.parse import quote, urljoin, urlsplit
import uuid

import pandas as pd
from functools import cache
from pyproj import Transformer
from shapely.geometry import mapping
from shapely.ops import transform

from backend.collectors.monitoring.copernicus_evidence import checked_path, polygon
from backend.collectors.monitoring.official_store import (
    digest,
    read_json,
    utc_timestamp,
)
from backend.common.file_lock import locked
from backend.collectors.monitoring.schemas import SCHEMAS
from backend.storage.path_io import data_digest
from backend.storage.path_io import atomic_write_bytes, atomic_write_csv
from backend.common.common import atomic_write_json, utc_now
from backend.common.http import get
from backend.common.quota import (
    QuotaExhausted,
    COMPLETE,
    PARTIAL_QUOTA,
    ERROR,
    retry_after,
    status_code,
)

STAC = "https://stac.dataspace.copernicus.eu/v1"
COLLECTION = "sentinel-1-grd"
METHOD = "cdse-stac-roi-v1"


@cache
def _project():
    return Transformer.from_crs("EPSG:4326", "EPSG:6933", always_xy=True).transform


def iso(value):
    return utc_timestamp(value).isoformat()


def check_config(config, rois):
    for key in ("initial_days", "overlap_days", "chunk_days", "page_size", "max_pages"):
        if type(config[key]) is not int or config[key] < 1:
            raise ValueError("Invalid Copernicus setting: " + key)
    if config["page_size"] > 1000:
        raise ValueError("Page size exceeds 1000")
    if not rois or len({r["id"] for r in rois}) != len(rois):
        raise ValueError("ROIs must have unique ids")
    for roi in rois:
        geom = polygon(roi["geometry"])
        if geom.bounds[2] - geom.bounds[0] > 2 or geom.bounds[3] - geom.bounds[1] > 2:
            raise ValueError("ROI exceeds supported local extent (2 degrees)")
        if not roi.get("references") or not roi.get("geometry_method"):
            raise ValueError("ROI coordinate provenance is required")
        if not roi.get("asset_id") or not roi.get("region_id"):
            raise ValueError("ROI asset and region are required")
    imagery = config["imagery"]
    if type(imagery["enabled"]) is not bool:
        raise ValueError("imagery.enabled must be boolean")
    for key, low, high in [
        ("max_dimension", 16, 1024),
        ("max_per_run", 1, 100),
        ("max_response_bytes", 1024, 16777216),
    ]:
        if type(imagery[key]) is not int or not low <= imagery[key] <= high:
            raise ValueError("Invalid imagery limit: " + key)


def safe_stac_url(url):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc != "stac.dataspace.copernicus.eu"
        or not parts.path.startswith("/v1/")
        or parts.fragment
    ):
        raise ValueError("Unexpected STAC pagination/source URL")
    return url


def search(roi, start, end, config, fetch=get):
    """GET bbox search (verified live); exact polygon intersection is local.

    Follow all pages or fail; never advance a checkpoint on truncation.
    """
    url = STAC + "/search"
    params = {
        "collections": COLLECTION,
        "bbox": ",".join(map(str, polygon(roi["geometry"]).bounds)),
        "datetime": start + "/" + end,
        "limit": config["page_size"],
    }
    seen = set()
    for _ in range(config["max_pages"]):
        key = digest([url, params])
        if key in seen:
            raise ValueError("Repeated STAC pagination link")
        seen.add(key)
        try:
            response = fetch(
                safe_stac_url(url),
                params=params,
                timeout=45,
                allow_redirects=False,
                **({"retry_rate_limited": False} if fetch is get else {}),
            )
        except Exception as exc:
            limited = getattr(exc, "response", None)
            if limited is not None and status_code(limited) == 429:
                delay = retry_after(getattr(limited, "headers", None))
                raise QuotaExhausted(
                    "CDSE STAC HTTP 429"
                    + (f" (Retry-After {delay:.0f}s)" if delay else "")
                ) from None
            raise
        if status_code(response) == 429:
            raise QuotaExhausted("CDSE STAC HTTP 429")
        if response.status_code != 200:
            raise ValueError("STAC response was not HTTP 200")
        page = response.json()
        if page.get("type") != "FeatureCollection" or not isinstance(
            page.get("features"), list
        ):
            raise ValueError("Malformed STAC search response")
        for item in page["features"]:
            if item.get("type") != "Feature" or item.get("collection") != COLLECTION:
                raise ValueError("Unexpected STAC item")
            yield item
        following = [
            link for link in page.get("links", []) if link.get("rel") == "next"
        ]
        if not following:
            return
        if len(following) != 1 or following[0].get("method", "GET").upper() != "GET":
            raise ValueError("Unsupported STAC pagination contract")
        url, params = urljoin(url, following[0]["href"]), None
    raise ValueError("STAC max_pages reached; checkpoint not advanced")


def content(item):
    # Link order / temporary transport links are not scientific revisions.
    return {
        k: item.get(k) for k in ("id", "collection", "properties", "geometry", "assets")
    }


def normalize(root, item, roi, captured, previous, known):
    p = item["properties"]
    acquired = iso(p.get("start_datetime") or p.get("datetime"))
    end = iso(p.get("end_datetime") or acquired)
    if utc_timestamp(end) < utc_timestamp(acquired) or utc_timestamp(
        acquired
    ) > utc_timestamp(captured):
        raise ValueError("Invalid scene acquisition interval")
    if not p.get("platform") or not p.get("instruments") or not item.get("id"):
        raise ValueError("Missing scene identity/platform/instrument")
    footprint, region = polygon(item["geometry"]), polygon(roi["geometry"])
    intersection = footprint.intersection(region)
    outside = intersection.is_empty or intersection.area == 0
    if outside and not previous:
        return None
    coverage = (
        transform(_project(), intersection).area / transform(_project(), region).area
    )
    rid = "copernicus:" + digest([COLLECTION, item["id"], roi["id"], digest(roi)])
    semantic_hash = digest(content(item))
    if previous and previous["content_sha256"] == semantic_hash:
        return None
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False).encode()
    raw_hash = digest(raw)
    raw_path = f"data/raw/copernicus/metadata/{raw_hash}.json"
    if not (root / raw_path).exists():
        atomic_write_bytes(root / raw_path, raw)
    earlier = [
        r
        for r in known
        if r["roi_id"] == roi["id"]
        and r["roi_sha256"] == digest(roi)
        and r["processing_status"] != "outside_roi"
        and utc_timestamp(r["acquisition_at"]) < utc_timestamp(acquired)
    ]
    prior_scene = (
        None
        if outside
        else max(
            earlier, key=lambda r: utc_timestamp(r["acquisition_at"]), default=None
        )
    )
    row = {k: "" for k in SCHEMAS["satellite_observations"]}
    row.update(
        schema_version="2",
        record_id=rid,
        revision_id=rid
        + ":"
        + digest([previous.get("revision_id", "") if previous else "", semantic_hash]),
        supersedes_revision_id=previous["revision_id"] if previous else "",
        observation_date=acquired[:10],
        observed_at=acquired,
        observation_end_at=end,
        time_precision="interval",
        downloaded_at=captured,
        retrieved_at=captured,
        available_at=captured,
        availability_quality="captured",
        source="copernicus",
        source_class="satellite",
        source_record_id=item["id"],
        source_url=STAC
        + "/collections/"
        + COLLECTION
        + "/items/"
        + quote(item["id"], safe=""),
        asset_id=roi["asset_id"],
        region_id=roi["region_id"],
        raw_path=raw_path,
        raw_sha256=raw_hash,
        quality_flag="ok",
        quality_notes="Catalogue footprint only; no valid-pixel, vessel, operational or throughput inference.",
        scene_id=item["id"],
        product_id=p.get("_private", {}).get("product_uuid", ""),
        collection=COLLECTION,
        acquisition_at=acquired,
        platform=p["platform"],
        instrument_json=json.dumps(p["instruments"]),
        polarizations_json=json.dumps(p.get("sar:polarizations", [])),
        instrument_mode=p.get("sar:instrument_mode", ""),
        orbit_state=p.get("sat:orbit_state", ""),
        absolute_orbit=p.get("sat:absolute_orbit", ""),
        relative_orbit=p.get("sat:relative_orbit", ""),
        orbit_cycle=p.get("sat:orbit_cycle", ""),
        datatake_id=p.get("eopf:datatake_id", ""),
        roi_id=roi["id"],
        roi_sha256=digest(roi),
        roi_json=json.dumps(roi, sort_keys=True),
        footprint_json=json.dumps(item["geometry"]),
        intersection_json=json.dumps(mapping(intersection)),
        coverage_fraction=min(1.0, max(0.0, coverage)),
        processing_level=p.get("processing:level", ""),
        processing_status="outside_roi" if outside else "metadata_recorded",
        new_scene_available=0 if previous else 1,
        days_since_previous_scene=(
            (
                utc_timestamp(acquired) - utc_timestamp(prior_scene["acquisition_at"])
            ).total_seconds()
            / 86400
            if prior_scene
            else ""
        ),
        previous_scene_revision_id=prior_scene["revision_id"] if prior_scene else "",
        content_sha256=semantic_hash,
        methodology_id=METHOD,
    )
    for field, native in [
        ("catalogue_published_at", "published"),
        ("catalogue_created_at", "created"),
        ("catalogue_updated_at", "updated"),
    ]:
        row[field] = iso(p[native]) if p.get(native) else ""
    return row


def read_snapshot(root):
    manifest = read_json(root / "data/clean/copernicus/current.json")
    if not manifest:
        return {"observations": [], "checkpoints": {}, "imagery": {}}
    entry = manifest["files"]["snapshot"]
    path = checked_path(root, entry["path"], "data/clean/copernicus/versions")
    if data_digest(path) != entry["sha256"]:
        raise ValueError("Copernicus snapshot checksum mismatch")
    return read_json(path)


def validate(root, snapshot):
    seen, revision_ids, hashes, records = {}, set(), {}, {}
    for row in snapshot["observations"]:
        if set(row) != set(SCHEMAS["satellite_observations"]):
            raise ValueError("Invalid satellite schema")
        if (
            row["source"] != "copernicus"
            or row["source_class"] != "satellite"
            or row["schema_version"] != "2"
        ):
            raise ValueError("Invalid satellite ownership/version")
        if row["revision_id"] in revision_ids or row[
            "supersedes_revision_id"
        ] != seen.get(row["record_id"], ""):
            raise ValueError("Broken satellite revision chain")
        if not 0 <= float(row["coverage_fraction"]) <= 1:
            raise ValueError("Invalid ROI coverage")
        for field in (
            "acquisition_at",
            "observed_at",
            "observation_end_at",
            "retrieved_at",
            "available_at",
            "downloaded_at",
        ):
            utc_timestamp(row[field])
        if (
            row["available_at"] != row["retrieved_at"]
            or row["retrieved_at"] != row["downloaded_at"]
        ):
            raise ValueError("Invalid satellite capture availability")
        if row["observed_at"] != row["acquisition_at"] or utc_timestamp(
            row["observation_end_at"]
        ) < utc_timestamp(row["acquisition_at"]):
            raise ValueError("Invalid acquisition interval")
        roi = json.loads(row["roi_json"])
        if digest(roi) != row["roi_sha256"]:
            raise ValueError("ROI hash mismatch")
        expected_id = "copernicus:" + digest(
            [COLLECTION, row["scene_id"], row["roi_id"], row["roi_sha256"]]
        )
        if row["record_id"] != expected_id or row[
            "revision_id"
        ] != expected_id + ":" + digest(
            [row["supersedes_revision_id"], row["content_sha256"]]
        ):
            raise ValueError("Satellite identity mismatch")
        safe_stac_url(row["source_url"])
        path = checked_path(root, row["raw_path"], "data/raw/copernicus")
        if path not in hashes:
            hashes[path] = data_digest(path)
        if (
            hashes[path] != row["raw_sha256"]
            or digest(content(read_json(path))) != row["content_sha256"]
        ):
            raise ValueError("Satellite raw checksum mismatch")
        if (
            row["previous_scene_revision_id"]
            and row["previous_scene_revision_id"] not in revision_ids
        ):
            raise ValueError("Missing previous-scene evidence")
        expected = normalize(
            root,
            read_json(path),
            roi,
            row["retrieved_at"],
            records.get(row["record_id"]),
            list(records.values()),
        )
        if expected is None or any(
            (
                json.loads(row[k]) != json.loads(expected[k])
                if k.endswith("_json")
                else row[k] != expected[k]
            )
            for k in row
        ):
            raise ValueError(
                "Satellite evidence disagrees with archived metadata or derivation"
            )
        seen[row["record_id"]] = row["revision_id"]
        records[row["record_id"]] = row
        revision_ids.add(row["revision_id"])
    for entry in snapshot["imagery"].values():
        if entry["evidence_revision_id"] not in revision_ids:
            raise ValueError("Imagery refers to missing satellite evidence")
        if entry["status"] not in ("cached", "failed", "invalid"):
            raise ValueError("Unknown imagery status")
    for checkpoint in snapshot["checkpoints"].values():
        utc_timestamp(checkpoint)


def publish(root, snapshot):
    validate(root, snapshot)
    base = root / "data/clean/copernicus/versions" / uuid.uuid4().hex
    atomic_write_json(snapshot, base / "snapshot.json")
    atomic_write_csv(
        pd.DataFrame(
            snapshot["observations"], columns=SCHEMAS["satellite_observations"]
        ),
        base / "satellite_observations.csv",
    )
    files = {
        key: {"path": str(path.relative_to(root)), "sha256": data_digest(path)}
        for key, path in [
            ("snapshot", base / "snapshot.json"),
            ("satellite_observations", base / "satellite_observations.csv"),
        ]
    }
    atomic_write_json(
        {"schema_version": 2, "files": files},
        root / "data/clean/copernicus/current.json",
    )


def validate_committed(root):
    snapshot = read_snapshot(root)
    manifest = read_json(root / "data/clean/copernicus/current.json")
    if not manifest:
        raise ValueError("No committed Copernicus generation")
    for entry in manifest["files"].values():
        path = checked_path(root, entry["path"], "data/clean/copernicus/versions")
        if data_digest(path) != entry["sha256"]:
            raise ValueError("Committed Copernicus file checksum mismatch")
    validate(root, snapshot)
    from backend.collectors.monitoring.copernicus_imagery import audit_cache

    invalid = audit_cache(root, snapshot)
    return f"Validated {len(snapshot['observations'])} satellite evidence revisions; {invalid} invalid optional cache entries"


def health(root, status, at, detail, snapshot, attempted_at=None):
    with locked(root, "fast_source_freshness"):
        path = root / "state/copernicus_health.json"
        row = read_json(path, {})
        row.update(
            schema_version="2",
            source="copernicus",
            dataset="satellite_observations",
            checked_at=at,
            last_attempt_at=attempted_at or at,
            poll_status=status,
            freshness_status="unknown",
            detail=detail,
        )
        if status in (
            "ok",
            "partial",
        ):  # partial: metadata committed, a quota stopped the rest
            row["last_success_at"] = at
            row["latest_observation_at"] = max(
                (r["acquisition_at"] for r in snapshot["observations"]), default=""
            )
            row["latest_available_at"] = max(
                (r["available_at"] for r in snapshot["observations"]), default=""
            )
        atomic_write_json(row, path)
        from backend.collectors.monitoring.provider_state import write_freshness_report

        write_freshness_report(root, "copernicus")


def sync(
    root, config, rois, *, fetch=get, clock=utc_now, full=False, image_client=None
):
    from backend.collectors.monitoring.copernicus_imagery import sentinel_hub_quota

    with locked(root, "copernicus"):
        snapshot = {"observations": [], "checkpoints": {}, "imagery": {}}
        attempted = clock()
        quota = sentinel_hub_quota(root)
        quota.begin()
        cursor = None
        try:
            check_config(config, rois)
            snapshot = read_snapshot(root)
            validate(root, snapshot)
            from backend.collectors.monitoring.copernicus_imagery import audit_cache

            invalid_images = audit_cache(root, snapshot)
            latest = {r["record_id"]: r for r in snapshot["observations"]}
            new_count = 0
            discovery_stop = ""
            for roi in rois:
                roi_key = roi["id"] + ":" + digest(roi)
                checkpoint = snapshot["checkpoints"].get(roi_key)
                end = utc_timestamp(attempted)
                start = (
                    utc_timestamp(checkpoint) - timedelta(days=config["overlap_days"])
                    if checkpoint and not full
                    else end - timedelta(days=config["initial_days"])
                )
                cursor = {"phase": "stac", "roi": roi["id"], "from": start.isoformat()}
                while start < end:
                    stop = min(start + timedelta(days=config["chunk_days"]), end)
                    try:
                        items = list(
                            search(
                                roi, start.isoformat(), stop.isoformat(), config, fetch
                            )
                        )
                    except QuotaExhausted as exc:
                        # Earlier ROIs keep their advanced checkpoints; this one is retried next run.
                        discovery_stop = str(exc)
                        quota.exhausted = discovery_stop
                        break
                    captured = clock()
                    items.sort(
                        key=lambda x: (
                            x["properties"].get("start_datetime")
                            or x["properties"].get("datetime")
                            or "",
                            x["id"],
                        )
                    )
                    for item in items:
                        acquired = utc_timestamp(
                            item["properties"].get("start_datetime")
                            or item["properties"].get("datetime")
                        )
                        acquisition_end = utc_timestamp(
                            item["properties"].get("end_datetime")
                            or acquired.isoformat()
                        )
                        if acquisition_end < start or acquired > stop:
                            raise ValueError(
                                "STAC returned scene outside requested interval"
                            )
                        rid = "copernicus:" + digest(
                            [COLLECTION, item["id"], roi["id"], digest(roi)]
                        )
                        row = normalize(
                            root,
                            item,
                            roi,
                            captured,
                            latest.get(rid),
                            list(latest.values()),
                        )
                        if row:
                            snapshot["observations"].append(row)
                            latest[rid] = row
                            new_count += int(row["new_scene_available"])
                    start = stop
                if discovery_stop:
                    break
                snapshot["checkpoints"][roi_key] = attempted
            cursor = None if not discovery_stop else cursor
            # Metadata is committed even if optional imagery subsequently fails.
            publish(root, snapshot)
            imagery_detail = f"imagery disabled; {invalid_images} invalid cache entries"
            if discovery_stop:
                imagery_detail = (
                    "imagery deferred: STAC discovery stopped on a rate limit"
                )
            elif config["imagery"]["enabled"]:
                from backend.collectors.monitoring.copernicus_imagery import (
                    process_pending,
                )

                imagery_detail = process_pending(
                    root,
                    snapshot,
                    config["imagery"],
                    image_client,
                    clock,
                    active_rois={digest(r) for r in rois},
                    quota=quota,
                )
                publish(root, snapshot)
                cursor = quota.cursor if quota.exhausted else None
            detail = f"{new_count} new scene/ROI records; {imagery_detail}"
            if quota.exhausted:
                detail = f"{detail}; quota stop: {quota.exhausted}; resumes next run"
            health(
                root,
                "partial" if quota.exhausted else "ok",
                clock(),
                detail,
                snapshot,
                attempted,
            )
            quota.finish(
                PARTIAL_QUOTA if quota.exhausted else COMPLETE, detail, cursor=cursor
            )
            return snapshot
        except Exception as exc:
            # Do not log response bodies, credentials, or request headers.
            import os
            from backend.common.redaction import redact_sensitive_text

            detail = redact_sensitive_text(
                exc,
                secrets=(os.getenv("CDSE_CLIENT_ID"), os.getenv("CDSE_CLIENT_SECRET")),
            )
            health(
                root,
                "failed",
                clock(),
                "Copernicus discovery/validation failed: "
                + type(exc).__name__
                + ": "
                + detail,
                snapshot,
                attempted,
            )
            quota.finish(ERROR, type(exc).__name__, cursor=cursor)
            raise
