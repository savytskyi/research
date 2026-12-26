"""Bounded latest-record polls and resumable imports; never claim full AIS history."""

from datetime import datetime, timezone
import hashlib
import json
import requests

from backend.analytics.tanker_activity.core import (
    digest,
    normalize,
    permission,
    stamp,
    utcnow,
)
from backend.analytics.tanker_activity.sync import atomic_json
from backend.storage.path_io import atomic_write_bytes

from backend.common.data_providers import require

BASE = "https://meri.digitraffic.fi/api/ais/v1/"


def record_id(payload, source):
    # A batch response can change while a vessel's latest record stays the same.
    # Keep the first received evidence/provenance instead of duplicating fixes.
    return digest(
        {
            "source": source,
            "payload": {k: v for k, v in payload.items() if k != "raw_response_sha256"},
        }
    )


def store_observation(db, payload, source, received_at, rights):
    # db: backend.analytics.russian_seaborne.evidence.database() handle (schema russian_seaborne of physical.duckdb).
    with db.write() as con:
        con.execute(
            "INSERT OR IGNORE INTO raw VALUES (?,?,?,?,?)",
            [
                record_id(payload, source),
                source,
                stamp(received_at).isoformat(),
                json.dumps(payload),
                json.dumps(rights),
            ],
        )


def iso_ms(value):
    return datetime.fromtimestamp(float(value) / 1000, timezone.utc).isoformat()


def selected(lon, lat, config):
    return any(
        r["bounding_box"][0][0] <= lat <= r["bounding_box"][1][0]
        and r["bounding_box"][0][1] <= lon <= r["bounding_box"][1][1]
        for r in config["regions"]
    )


def decode(locations, metadata, config, hashes):
    if (
        locations.get("type") != "FeatureCollection"
        or not isinstance(locations.get("features"), list)
        or not isinstance(metadata, list)
    ):
        raise ValueError("Digitraffic response schema changed")
    positions = []
    for feature in locations["features"]:
        p = feature["properties"]
        lon, lat = feature["geometry"]["coordinates"][:2]
        if not selected(lon, lat, config):
            continue
        positions.append(
            dict(
                timestamp=iso_ms(p["timestampExternal"]),
                mmsi=str(feature["mmsi"]),
                latitude=lat,
                longitude=lon,
                speed=p.get("sog"),
                course=p.get("cog"),
                heading=p.get("heading"),
                navigation_status=p.get("navStat"),
                source_url=BASE + "locations",
                raw_response_sha256=hashes["locations"],
            )
        )
    observed = {p["mmsi"] for p in positions}
    statics = [
        dict(
            kind="static",
            timestamp=iso_ms(p["timestamp"]),
            mmsi=str(p["mmsi"]),
            imo=p.get("imo"),
            ship_type=p.get("shipType"),
            name=p.get("name"),
            destination=p.get("destination"),
            draught_m=p.get("draught", 0) / 10,
            source_url=BASE + "vessels",
            raw_response_sha256=hashes["vessels"],
        )
        for p in metadata
        if str(p["mmsi"]) in observed
    ]
    return statics + positions


def get_json(url, params, limit):
    # Stop on 429/outage rather than retrying aggressively. requests decodes gzip.
    require("digitraffic")
    with requests.get(
        url,
        params=params,
        headers={
            "Accept-Encoding": "gzip",
            "Digitraffic-User": "OilDataCollectors/RussianSeaborneResearch",
            "User-Agent": "OilDataCollectors/RussianSeaborneResearch",
        },
        timeout=30,
        stream=True,
    ) as response:
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > limit:
                raise ValueError("AIS response exceeds size limit")
            chunks.append(chunk)
        content = b"".join(chunks)
    return content, json.loads(content)


def poll(root, db, config, now, fetch=get_json, clock=utcnow):
    rule = config["digitraffic"]
    path = root / "state/russian_seaborne_ais.json"
    previous = json.loads(path.read_text()) if path.exists() else {}
    if not rule["enabled"]:
        return {**previous, "poll_status": "disabled"}
    rights = permission(config, "digitraffic")
    if (
        previous.get("last_attempt_at")
        and (stamp(now) - stamp(previous["last_attempt_at"])).total_seconds()
        < rule["minimum_poll_seconds"]
    ):
        return previous
    status = {**previous, "last_attempt_at": now}
    try:
        epoch = int(stamp(now).timestamp() * 1000)
        since = max(
            epoch - rule["initial_lookback_seconds"] * 1000,
            previous.get("watermark_ms", epoch) - rule["overlap_seconds"] * 1000,
        )
        if "watermark_ms" not in previous:
            since = epoch - rule["initial_lookback_seconds"] * 1000
        bodies, data, hashes = {}, {}, {}
        for endpoint, start in [
            ("locations", since),
            ("vessels", epoch - rule["metadata_lookback_seconds"] * 1000),
        ]:
            bodies[endpoint], data[endpoint] = fetch(
                BASE + endpoint, {"from": start}, rule["max_response_bytes"]
            )
            hashes[endpoint] = hashlib.sha256(bodies[endpoint]).hexdigest()
            raw = (
                root / f"data/raw/russian_seaborne/digitraffic/{hashes[endpoint]}.json"
            )
            raw.parent.mkdir(parents=True, exist_ok=True)
            if (
                not raw.exists()
                or hashlib.sha256(raw.read_bytes()).hexdigest() != hashes[endpoint]
            ):
                atomic_write_bytes(raw, bodies[endpoint])
        rows = decode(data["locations"], data["vessels"], config, hashes)
        received_at = max(stamp(now), stamp(clock())).isoformat()
        # Commit valid evidence before publishing the cursor. Failed rows remain
        # rejected evidence in replay, rather than discarding the entire feed.
        # One short transaction after the requests (no connection is held across them).
        with db.write():  # store_observation joins it
            for row in rows:
                store_observation(db, row, "digitraffic", received_at, rights)
        ceiling_ms = int(stamp(received_at).timestamp() * 1000)
        watermark = max(
            [
                min(previous.get("watermark_ms", 0), ceiling_ms),
                *[
                    int(f["properties"]["timestampExternal"])
                    for f in data["locations"]["features"]
                    if 0 <= int(f["properties"]["timestampExternal"]) <= ceiling_ms
                ],
            ]
        )
        status.pop("detail", None)
        status.update(
            poll_status="ok",
            last_success_at=received_at,
            watermark_ms=watermark,
            selected_messages=len(rows),
            response_hashes=hashes,
            latest_source_update=data["locations"].get("dataUpdatedTime"),
            coverage="Latest-record sample only; missed intermediate fixes cannot be recovered.",
            previous_success_at=previous.get("last_success_at"),
        )
    except Exception as exc:
        status.update(poll_status="failed", detail=type(exc).__name__)
    atomic_json(path, status)
    return status


def backfill(db, path, source, config, received_at, max_rows=10000):
    """Import authorized normalized JSONL in bounded transactions, checkpointed by content hash.

    Availability defaults to import time; never assign the historical AIS time as
    availability. Repeat command until complete. Changed files get a new cursor.
    """
    if max_rows <= 0:
        raise ValueError("max_rows must be positive")
    rights = permission(config, source)

    def fingerprint():
        stat = path.stat()
        return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    original = fingerprint()
    # Resume large authorized archives without re-reading every byte for every
    # bounded chunk. Reuse a verified hash only while file identity, size, mtime
    # AND ctime remain unchanged; every import still checks for mid-chunk edits.
    file_path = str(path.resolve())
    cached = next(
        iter(db.rows("SELECT * FROM import_files WHERE path=?", [file_path])), None
    )
    if cached and cached["fingerprint"] == json.dumps(original):
        file_hash = cached["file_sha256"]
    else:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        file_hash = h.hexdigest()
    if fingerprint() != original:
        raise ValueError("Backfill file changed during hashing")
    with db.write(priority="bulk") as con:
        con.execute(
            "INSERT OR REPLACE INTO import_files VALUES (?,?,?)",
            [file_path, json.dumps(original), file_hash],
        )
    key = digest({"file_sha256": file_hash, "source": source})
    previous = next(iter(db.rows("SELECT * FROM imports WHERE id=?", [key])), None)
    if previous:
        received_at = previous["received_at"]
    offset, count = (previous["offset"], previous["rows"]) if previous else (0, 0)
    # One bounded transaction per chunk: its raw rows and its imports cursor commit together (the restart-safe
    # checkpoint) or not at all; bulk priority lets urgent writers of physical.duckdb go first between chunks.
    with path.open("rb") as f, db.write(priority="bulk") as con:
        f.seek(offset)
        processed = 0
        while processed < max_rows:
            line = f.readline()
            if not line:
                break
            if line.strip():
                payload = json.loads(line)
                payload["raw_response_sha256"] = file_hash
                rid = record_id(payload, source)
                normalize(
                    payload, source, received_at, rid
                )  # malformed rows roll back entire chunk
                con.execute(
                    "INSERT OR IGNORE INTO raw VALUES (?,?,?,?,?)",
                    [
                        rid,
                        source,
                        stamp(received_at).isoformat(),
                        json.dumps(payload),
                        json.dumps(rights),
                    ],
                )
                count += 1
                processed += 1
        complete = not bool(f.peek(1))
        offset = f.tell()
        if fingerprint() != original:
            raise ValueError("Backfill file changed during import; chunk rolled back")
        con.execute(
            "INSERT OR REPLACE INTO imports VALUES (?,?,?,?,?,?)",
            [key, offset, count, int(complete), file_hash, received_at],
        )
    return {
        "file_sha256": file_hash,
        "offset": offset,
        "rows": count,
        "complete": complete,
        "received_at": received_at,
    }
