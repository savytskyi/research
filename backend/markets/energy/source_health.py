"""Prepare counts/dates from existing checksum-verified external snapshots."""

import csv
import gzip
import json
from pathlib import Path

from backend.storage.path_io import data_digest, read_data_rows
from backend.common.json_rows import json_array_rows

# Observation thresholds are dashboard monitoring policies, not release promises.
FEEDS = {
    "Global Fishing Watch": ("gfw_shipping", "daily", "date", "daily", 7),
    "GFW vessel activity": ("gfw", "vessel_activity", "observation_at", "daily", 7),
    "IMF PortWatch": (
        "portwatch",
        "port_activity_daily",
        "observation_date",
        "daily",
        14,
    ),
    "Copernicus": (
        "copernicus",
        "satellite_observations",
        "observation_date",
        "irregular",
        14,
    ),
    "Aramco": ("aramco", "official_events", "publication_date", "event", None),
}


def _records(target):
    """Rows of a snapshot: a tabular dataset (.csv, stored in DuckDB) or a JSON/gzip file."""
    if target.suffix == ".csv":
        yield from read_data_rows(target)
        return
    opener = gzip.open if target.suffix == ".gz" else open
    with opener(target, "rt", encoding="utf-8-sig") as handle:
        yield from (
            json_array_rows(handle)
            if ".json" in target.suffixes
            else csv.DictReader(handle)
        )


def external_health(root):
    root = Path(root)
    result = {}
    for name, (source, table, date_field, frequency, threshold) in FEEDS.items():
        health_path = root / "state" / f"{source}_health.json"
        try:
            health = json.loads(health_path.read_text()) if health_path.exists() else {}
        except (OSError, ValueError) as error:
            health = {
                "poll_status": "error",
                "detail": f"Unreadable collector health: {error}",
            }
        row = dict(
            status=health.get("poll_status", "unknown"),
            detail=health.get("detail", ""),
            last_success=health.get("last_success_at"),
            latest_observation=None,
            frequency=frequency,
            stale_after_days=threshold,
            sync_stale_after_days=7,
            records=0,
            numeric_records=0,
            records_kind=table,
        )
        try:
            path = root / "data/clean" / source / "current.json"
            if path.exists():
                manifest = json.loads(path.read_text())
                ref = manifest["files"][table]
                entries = (
                    ref["partitions"].values()
                    if ref.get("encoding") == "partitioned-json-v1"
                    else [ref]
                )
                for entry in entries:
                    target = (root / entry["path"]).resolve()
                    if not target.is_relative_to(
                        (root / "data/clean" / source).resolve()
                    ):
                        raise ValueError("Invalid snapshot path")
                    if data_digest(target) != entry["sha256"]:
                        raise ValueError("Snapshot checksum mismatch")
                    for item in _records(target):
                        row["records"] += 1
                        usable = source != "gfw_shipping" or (
                            item.get("value") is not None
                            and item.get("query_complete") is True
                        )
                        if not usable:
                            continue
                        row["numeric_records"] += 1
                        date = (
                            item.get(date_field)
                            or item.get("observation_at")
                            or item.get("observed_at")
                            or item.get("date")
                        )
                        if date:
                            row["latest_observation"] = max(
                                row["latest_observation"] or date, date
                            )
            # Retain the collector's more precise observation timestamp when the
            # verified snapshot actually contains observations.
            if row["numeric_records"] and health.get("latest_observation_at"):
                row["latest_observation"] = max(
                    row["latest_observation"] or "", health["latest_observation_at"]
                )
        except (OSError, ValueError, KeyError, TypeError) as error:
            row.update(
                status="error",
                records=None,
                numeric_records=0,
                latest_observation=None,
                detail=f"{row['detail']}; cannot verify published records: {error}",
            )
        result[name] = row
    return result
