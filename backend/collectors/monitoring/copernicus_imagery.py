"""Optional bounded Sentinel Hub previews, never full SAFE/ZIP products.

These are acquisition-window visualizations. They are not quantitative rasters
or proof that a particular STAC processing vintage supplied every output pixel.
"""

from datetime import timedelta
import io
import json
import math
import os
import struct
import tarfile
import time

import requests

from backend.collectors.monitoring.copernicus_evidence import checked_path, polygon
from backend.collectors.monitoring.official_store import (
    digest,
    read_json,
    utc_timestamp,
)
from backend.storage.path_io import data_digest
from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json
from backend.common.http import UA
from backend.common.quota import (
    Limit,
    Quota,
    QuotaExhausted,
    SyncStateCorrupt,
    retry_after,
)

from backend.common.data_providers import require

PROCESS = "https://sh.dataspace.copernicus.eu/process/v1"
TOKEN = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
VERSION = "sar-preview-v1"
# CDSE Sentinel Hub free tier, per account. Monthly counters persist in state/sync_state.json
# and stop at 90%; a backfill may spend whatever the month still has (no 1/30 daily split).
SENTINEL_HUB_LIMITS = (
    Limit("requests", "month", 10000),
    Limit("processing_units", "month", 10000),
    Limit("requests", 60, 300),
    Limit("processing_units", 60, 300),
)
# Billed units are read from the response header; this conservative estimate is reserved first.
ESTIMATED_PU = 1.0


def sentinel_hub_quota(root):
    return Quota(root, "copernicus", SENTINEL_HUB_LIMITS, label="COPERNICUS")


def preview_request(row, options):
    geom = json.loads(row["roi_json"])["geometry"]
    x0, y0, x1, y1 = polygon(geom).bounds
    width = (x1 - x0) * math.cos(math.radians((y0 + y1) / 2))
    height = y1 - y0
    size = options["max_dimension"]
    w, h = (
        max(1, round(size * width / max(width, height))),
        max(1, round(size * height / max(width, height))),
    )
    pols = json.loads(row["polarizations_json"])
    band = next((p for p in ("VV", "HH", "VH", "HV") if p in pols), None)
    if not band or row["instrument_mode"] not in ("IW", "EW", "SM"):
        raise ValueError("Unsupported scene polarization or mode")
    filters = {
        "timeRange": {
            "from": (
                utc_timestamp(row["acquisition_at"]) - timedelta(seconds=1)
            ).isoformat(),
            "to": (
                utc_timestamp(row["observation_end_at"]) + timedelta(seconds=1)
            ).isoformat(),
        },
        "acquisitionMode": row["instrument_mode"],
        "mosaickingOrder": "mostRecent",
    }
    if row["orbit_state"] in ("ascending", "descending"):
        filters["orbitDirection"] = row["orbit_state"].upper()
    # ORBIT is supported for S1GRD; TILE is not. Retain all input tile metadata.
    script = """//VERSION=3
function setup() {
  return {input: ["BAND", "dataMask"], mosaicking: "ORBIT",
          output: {id: "default", bands: 4, sampleType: "UINT8"}};
}
function evaluatePixel(samples) {
  for (let s of samples) {
    if (s.dataMask && s.BAND > 0) {
      let db = 10 * Math.log(s.BAND) / Math.LN10;
      let g = Math.round(255 * Math.max(0, Math.min(1, (db + 30) / 35)));
      return [g, g, g, 255];
    }
  }
  return [0, 0, 0, 0];
}
function updateOutputMetadata(scenes, inputMetadata, outputMetadata) {
  outputMetadata.userData = {scenes: scenes, visualization: "gamma0_ellipsoid_db_-30_5"};
}
""".replace("BAND", band)
    return {
        "input": {
            "bounds": {
                "geometry": geom,
                "properties": {"crs": "http://www.opengis.net/def/crs/OGC/1.3/CRS84"},
            },
            "data": [
                {
                    "type": "sentinel-1-grd",
                    "dataFilter": filters,
                    "processing": {
                        "backCoeff": "GAMMA0_ELLIPSOID",
                        "orthorectify": True,
                        "demInstance": "COPERNICUS_30",
                    },
                }
            ],
        },
        "output": {
            "width": w,
            "height": h,
            "responses": [
                {"identifier": "default", "format": {"type": "image/png"}},
                {"identifier": "userdata", "format": {"type": "application/json"}},
            ],
        },
        "evalscript": script,
    }


class ProcessClient:
    def __init__(self, client_id, client_secret, quota=None, post=None):
        self.client_id, self.client_secret = client_id, client_secret
        self.quota, self.post = quota, post
        # One OAuth token per client, renewed only near expiry (never per Process request).
        self.token, self.expires = None, 0

    def render(self, payload, max_bytes):
        for attempt in range(2):
            if self.quota:
                self.quota.acquire(requests=1, processing_units=ESTIMATED_PU)
            response = self._render(payload, max_bytes)
            if response is not None:
                return response
        reason = "Sentinel Hub kept rate limiting"
        if self.quota:
            self.quota.exhausted = (
                reason  # reported as PARTIAL_QUOTA, not as a completed run
            )
        raise QuotaExhausted(reason)

    def _render(self, payload, max_bytes):
        if time.monotonic() >= self.expires:
            require("copernicus")
            with (self.post or requests.post)(
                TOKEN,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                timeout=(10, 45),
                allow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise RuntimeError(f"CDSE OAuth HTTP {response.status_code}")
                auth = response.json()
            self.token = auth["access_token"]
            self.expires = time.monotonic() + max(
                0, int(auth.get("expires_in", 300)) - 30
            )
        # Do not automatically retry a billed processing POST. Pending work retries
        # on a later sync; no credentials or response bodies enter the cache/logs.
        require("copernicus")
        with (self.post or requests.post)(
            PROCESS,
            json=payload,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/tar",
                "User-Agent": UA,
            },
            timeout=(10, 90),
            stream=True,
            allow_redirects=False,
        ) as response:
            if self.quota:
                try:
                    spent = float(response.headers.get("x-processingunits-spent"))
                except (TypeError, ValueError, AttributeError):
                    spent = None
                if spent is not None and response.status_code == 200:
                    self.quota.record(processing_units=spent - ESTIMATED_PU)
                elif response.status_code != 200:
                    self.quota.record(
                        processing_units=-ESTIMATED_PU
                    )  # rejected requests bill no units
            if response.status_code == 429:
                if self.quota is None:
                    raise RuntimeError("Sentinel Hub Process HTTP 429")
                # Short Retry-After: one retry; longer: save state and stop imagery for this run.
                self.quota.throttled(
                    retry_after(response.headers), "Sentinel Hub HTTP 429"
                )
                return None
            if response.status_code != 200:
                if response.status_code == 401:
                    self.expires = 0
                raise RuntimeError(f"Sentinel Hub Process HTTP {response.status_code}")
            chunks, total = [], 0
            for chunk in response.iter_content(65536):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Process response exceeds byte limit")
                chunks.append(chunk)
            return b"".join(chunks)


def unpack_preview(blob, request, max_bytes):
    """Read only expected tar members into memory; never extract paths to disk."""
    if len(blob) > max_bytes:
        raise ValueError("Process response exceeds byte limit")
    members = {}
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:") as archive:
        for member in archive:
            if (
                member.name not in ("default.png", "userdata.json")
                or not member.isfile()
            ):
                raise ValueError("Unexpected Process archive member")
            if member.name in members or member.size > max_bytes:
                raise ValueError("Invalid Process archive member")
            members[member.name] = archive.extractfile(member).read()
    if set(members) != {"default.png", "userdata.json"}:
        raise ValueError("Missing preview or provenance")
    png = members["default.png"]
    if png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR" or len(png) < 33:
        raise ValueError("Not a PNG preview")
    width, height = struct.unpack(">II", png[16:24])
    if (width, height) != (request["output"]["width"], request["output"]["height"]):
        raise ValueError("Unexpected preview dimensions")
    from PIL import Image

    with Image.open(io.BytesIO(png)) as image:
        image.load()
        if image.mode != "RGBA" or not image.getchannel("A").getbbox():
            raise ValueError("Preview has no valid pixels/alpha mask")
    metadata = json.loads(members["userdata.json"])
    products = []

    def collect(value):
        if isinstance(value, dict):
            if value.get("sentinel1ProductId"):
                products.append(value["sentinel1ProductId"])
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(metadata.get("scenes", {}))
    if not products:
        raise ValueError("No Sentinel-1 input-product provenance returned")
    return png, metadata, sorted(set(products))


def preview_key(row, request, root):
    # Catalogue publication/transport metadata does not change raster content.
    item = read_json(root / row["raw_path"])
    props = item["properties"]
    processing = {
        k: v for k, v in props.items() if k.startswith(("processing:", "sar:", "sat:"))
    }
    checksums = {
        name: asset.get("file:checksum")
        for name, asset in item.get("assets", {}).items()
        if "data" in asset.get("roles", [])
    }
    return digest(
        [
            VERSION,
            row["scene_id"],
            row["platform"],
            item["geometry"],
            processing,
            checksums,
            request,
        ]
    )


def check_cache_entry(root, entry):
    for name in ("image", "provenance"):
        file = entry[name]
        path = checked_path(root, file["path"], "data/raw/copernicus/imagery")
        if data_digest(path) != file["sha256"]:
            raise ValueError("Imagery checksum mismatch")
    provenance = read_json(root / entry["provenance"]["path"])
    if (
        provenance["evidence_revision_id"] != entry["evidence_revision_id"]
        or provenance["input_product_ids"] != entry["input_product_ids"]
        or provenance["scope"] != "acquisition_window_mosaic_not_exact_stac_product"
    ):
        raise ValueError("Imagery provenance mismatch")
    return provenance


def audit_cache(root, snapshot):
    """Quarantine optional damaged artifacts without blocking metadata discovery.

    Preserve the original file references; restoration can make them valid again.
    Never overwrite or automatically redownload an invalid historical artifact.
    """
    invalid = 0
    for entry in snapshot["imagery"].values():
        if entry["status"] not in ("cached", "invalid"):
            continue
        try:
            check_cache_entry(root, entry)
            entry["status"] = "cached"
            entry.pop("error_type", None)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            entry.update(status="invalid", error_type=type(exc).__name__)
            invalid += 1
    return invalid


def cache_preview(root, row, options, client, clock):
    request = preview_request(row, options)
    key = preview_key(row, request, root)
    base = root / "data/raw/copernicus/imagery" / key
    receipt = base / "receipt.json"
    cached = read_json(receipt)
    if cached:
        for name in ("image", "provenance"):
            entry = cached[name]
            path = root / entry["path"]
            if (
                path.resolve().parent != base.resolve()
                or data_digest(path) != entry["sha256"]
            ):
                raise ValueError("Corrupt preview cache")
        return key, cached
    png, metadata, products = unpack_preview(
        client.render(request, options["max_response_bytes"]),
        request,
        options["max_response_bytes"],
    )
    captured = clock()
    provenance = {
        "source_url": PROCESS,
        "requested_scene_id": row["scene_id"],
        "evidence_revision_id": row["revision_id"],
        "roi_sha256": row["roi_sha256"],
        "request": request,
        "processing_version": VERSION,
        "retrieved_at": captured,
        "scope": "acquisition_window_mosaic_not_exact_stac_product",
        "input_product_ids": products,
        "process_metadata": metadata,
    }
    atomic_write_bytes(base / "preview.png", png)
    atomic_write_json(provenance, base / "provenance.json")
    entry = {
        "status": "cached",
        "evidence_revision_id": row["revision_id"],
        "retrieved_at": captured,
        "scope": provenance["scope"],
        "input_product_ids": products,
    }
    for name, path in [
        ("image", base / "preview.png"),
        ("provenance", base / "provenance.json"),
    ]:
        entry[name] = {"path": str(path.relative_to(root)), "sha256": data_digest(path)}
    atomic_write_json(entry, receipt)  # crash-safe receipt prevents repeat billed work
    return key, entry


def process_pending(
    root, snapshot, options, client, clock, active_rois=None, quota=None
):
    invalid = audit_cache(root, snapshot)
    if client is None:
        client_id, secret = os.getenv("CDSE_CLIENT_ID"), os.getenv("CDSE_CLIENT_SECRET")
        if not client_id or not secret:
            return f"imagery skipped: CDSE client credentials absent; {invalid} invalid cache entries"
        client = ProcessClient(client_id, secret, quota=quota)
    now = utc_timestamp(clock())
    latest = {r["record_id"]: r for r in snapshot["observations"]}
    by_revision = {r["revision_id"]: r for r in snapshot["observations"]}
    # Index legacy and current entries by scientific content + their actual request.
    # Reuse original provenance and capture time rather than relabelling old imagery.
    existing = {}
    for entry in snapshot["imagery"].values():
        if entry["status"] not in ("cached", "invalid"):
            continue
        original = by_revision[entry["evidence_revision_id"]]
        try:
            path = checked_path(
                root, entry["provenance"]["path"], "data/raw/copernicus/imagery"
            )
            request = read_json(path)["request"]
        except (OSError, ValueError, KeyError, TypeError):
            request = preview_request(original, options)
        existing[preview_key(original, request, root)] = entry
    pending = []
    deferred = 0
    for row in latest.values():
        if row["processing_status"] == "outside_roi" or (
            active_rois is not None and row["roi_sha256"] not in active_rois
        ):
            continue
        try:
            key = preview_key(row, preview_request(row, options), root)
        except ValueError:
            key = digest(
                ["unsupported", row["record_id"], row["content_sha256"], options]
            )
        if key in existing:
            continue
        failure_key = "pending:" + key
        failure = snapshot["imagery"].get(failure_key, {})
        if failure.get("next_retry_at") and now < utc_timestamp(
            failure["next_retry_at"]
        ):
            deferred += 1
            continue
        pending.append((row, key, failure_key, failure))
    # First attempts precede retries; among retries the least recently attempted
    # goes first. One permanently bad scene cannot monopolize the budget.
    pending.sort(
        key=lambda job: (
            bool(job[3]),
            job[3].get("attempted_at", ""),
            -utc_timestamp(job[0]["acquisition_at"]).timestamp(),
            job[1],
        )
    )
    done = failed = 0
    stopped = ""
    for row, key, failure_key, failure in pending[: options["max_per_run"]]:
        try:
            key, entry = cache_preview(root, row, options, client, clock)
            snapshot["imagery"].pop(failure_key, None)
            snapshot["imagery"].pop(
                "pending:" + row["revision_id"], None
            )  # legacy failures
            snapshot["imagery"][key] = entry
            done += 1
        except QuotaExhausted as exc:
            # Not a scene failure: the scene stays pending (no retry backoff) for the next run.
            stopped = f"; quota exhausted, resume next run from scene={row['scene_id']}: {exc}"
            if quota is not None:
                quota.save_cursor(
                    {"scene": row["scene_id"], "roi": row["roi_id"]},
                    pending_previews=len(pending) - done - failed,
                )
            break
        except SyncStateCorrupt:
            raise  # not a scene failure; the run must stop
        except Exception as exc:
            attempts = failure.get("attempts", 0) + 1
            attempted = clock()
            snapshot["imagery"][failure_key] = {
                "status": "failed",
                "evidence_revision_id": row["revision_id"],
                "attempted_at": attempted,
                "error_type": type(exc).__name__,
                "attempts": attempts,
                "next_retry_at": (
                    utc_timestamp(attempted)
                    + timedelta(hours=min(24, 2 ** min(attempts - 1, 5)))
                ).isoformat(),
            }
            failed += 1
    return (
        f"imagery: {done} cached, {failed} failed, "
        f"{deferred + max(0, len(pending) - done - failed)} deferred; {invalid} invalid cache entries{stopped}"
    )
