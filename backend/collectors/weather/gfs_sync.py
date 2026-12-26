"""Collect immutable, compact GFS editions and publish their forecast features."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import sys

from backend.collectors.weather import gfs_source as source
from backend.collectors.weather.gfs_features import (
    DIRECTORY,
    HEALTH,
    LATE_AFTER,
    POLL_AFTER,
    RETRY_CYCLES,
    build_daily,
    cycle_coverage,
    cycle_id,
    cycle_start,
    cycle_time,
    edition_paths,
    station_coverage,
    stored_station_coverage,
)
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes
from backend.common.data_providers import collection_url, require
from backend.common.file_lock import locked
from backend.common.paths import CHECKOUT

CONFIG = CHECKOUT / "config/gfs_gas_weights.json"
BASELINE = "1991–2020 NOAA/NCEI daily station normals"
UTC = timezone.utc


def load_station(point):
    url = source.NORMALS + point["station"] + ".csv"
    response = source.session().get(collection_url(url), timeout=source.TIMEOUT)
    response.raise_for_status()
    rows = list(csv.DictReader(response.text.splitlines()))
    if len(rows) not in (365, 366) or {row["STATION"] for row in rows} != {
        point["station"]
    }:
        raise ValueError(f"Unexpected climate normals for {point['station']}")
    means = {
        row["DATE"]: {
            metric: float(row[column])
            for metric, column in (
                ("temperature", "DLY-TAVG-NORMAL"),
                ("hdd", "DLY-HTDD-NORMAL"),
                ("cdd", "DLY-CLDD-NORMAL"),
            )
        }
        for row in rows
    }
    if "02-29" not in means:
        means["02-29"] = {
            m: (means["02-28"][m] + means["03-01"][m]) / 2 for m in means["02-28"]
        }
    if len(means) != 366 or any(
        not -70 < values["temperature"] < 125
        or any(not 0 <= values[m] < 140 for m in ("hdd", "cdd"))
        for values in means.values()
    ):
        raise ValueError(f"Malformed climate normals for {point['station']}")
    latitude, longitude = float(rows[0]["LATITUDE"]), float(rows[0]["LONGITUDE"])
    if not 24 <= latitude <= 50 or not -126 <= longitude <= -66:
        raise ValueError(
            f"Station outside Lower 48 forecast extent: {point['station']}"
        )
    return dict(
        point,
        latitude=latitude,
        longitude=longitude,
        normals=means,
        evidence={
            "url": url,
            "sha256": sha256(response.content).hexdigest(),
            "last_modified": response.headers.get("Last-Modified"),
            "retrieved_at": utc_now(),
        },
    )


def baseline(root):
    contents = CONFIG.read_bytes()
    config = json.loads(contents)
    key = sha256(contents).hexdigest()
    path = root / f"data/raw/gfs/normals-{key}.json"
    if path.exists():
        return config, json.loads(path.read_text())
    points = [
        dict(zip(config["columns"], row, strict=True)) for row in config["points"]
    ]
    if len({point["state"] for point in points}) != 49 or any(
        not math.isfinite(point[weight]) or point[weight] < 0
        for point in points
        for weight in ("hdd_bcf", "cdd_bcf")
    ):
        raise ValueError("Invalid Lower 48 GFS weighting configuration")
    with ThreadPoolExecutor(max_workers=8) as pool:
        sites = list(pool.map(load_station, points))
    atomic_write_json(sites, path)
    return config, sites


def collect(root, initialized, archive_type, config, sites):
    identifier = cycle_id(initialized)
    target = root / DIRECTORY / f"{identifier}.json"
    if target.exists():
        return "stored"
    samples, evidence = source.fetch_cycle(initialized, sites)
    retrieved = datetime.now(UTC)
    published = source.available_at(evidence)
    if not initialized <= published <= retrieved:
        raise ValueError("Invalid GFS publication timeline")
    quality = (
        "nodd_cycle_objects"
        if published - initialized <= LATE_AFTER
        else "archive_copy_only"
    )
    normal_known = max(
        parsedate_to_datetime(p["evidence"]["last_modified"])
        if p["evidence"]["last_modified"]
        else datetime.fromisoformat(p["evidence"]["retrieved_at"])
        for p in sites
    )
    lineage = dict(
        id=identifier,
        schema_version=1,
        model="NOAA/NCEP GFS",
        grid_degrees=1,
        archive_type=archive_type,
        initialized_at=initialized.isoformat(),
        available_at=published.isoformat(),
        availability_quality=quality,
        retrieved_at=retrieved.isoformat(),
        weights_known_at=config["weights_known_at"],
        normal_known_at=normal_known.isoformat(),
        source_url=source.REGISTRY,
        methodology=dict(
            version=1,
            weights=config["version"],
            weights_sha256=sha256(
                json.dumps(config, sort_keys=True).encode()
            ).hexdigest(),
            normal=BASELINE,
            normal_sha256=sha256(
                json.dumps([p["evidence"]["sha256"] for p in sites]).encode()
            ).hexdigest(),
        ),
    )
    regions = build_daily(initialized, samples, sites)
    raw = root / f"data/raw/gfs/cycles/{identifier}.json"
    payload = dict(
        **lineage,
        bucket=source.BUCKET,
        stations=[p["station"] for p in sites],
        units="°F",
        fields=evidence,
        temperature_f=samples,
    )
    content = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    digest = sha256(content).hexdigest()
    raw = raw.with_name(f"{identifier}-{digest}.json")
    atomic_write_bytes(raw, content)
    atomic_write_json(
        dict(
            **lineage,
            evidence_sha256=digest,
            regions=regions,
            stations=station_coverage(sites),
        ),
        target,
    )
    return "collected"


def write_health(root, now, errors, checks):
    paths = edition_paths(root)
    latest = json.loads(paths[0].read_text()) if paths else {}
    coverage = cycle_coverage([path.stem for path in paths], now)
    recent = [row | checks.get(row["id"], {}) for row in coverage["recent"]]
    stations = stored_station_coverage(root, latest) if latest else {}
    days = latest.get("regions", {}).get("us", [])
    checked_at = utc_now()
    atomic_write_json(
        dict(
            status="error" if errors else "ok" if latest else "waiting",
            generated_at=checked_at,
            checked_at=checked_at,
            last_success=latest.get("available_at"),
            last_success_at=latest.get("retrieved_at"),
            initialized_at=latest.get("initialized_at"),
            availability_quality=latest.get("availability_quality"),
            valid_through=days[-1]["date"] if days else None,
            forecast_cycle_late=bool(paths and paths[0].stem < coverage["latest_due"]),
            detail="; ".join(error["error"] for error in errors) or None,
            records=coverage["records"],
            records_label="Retained GFS editions",
            first=cycle_time(coverage["first"]).isoformat()
            if coverage["first"]
            else None,
            last=latest.get("initialized_at"),
            counts={
                "Absent cycles within retained range": coverage["historical_gaps"],
                "Late cycles in last eight initializations": sum(
                    row["status"] == "missing" for row in recent
                ),
                "Lower 48 forecast stations": len(stations["us"])
                if "us" in stations
                else None,
                "Complete Lower 48 local days": len(days) if latest else None,
            },
            errors=errors,
            forecast_cycles=recent,
        ),
        root / HEALTH,
        mode=0o644,
    )


def run(root, cycles, *, archive=False, now=None):
    now = now or datetime.now(UTC)
    errors, checks = [], {}
    with locked(root, "gfs_forecasts"):
        pending = [
            cycle
            for cycle in cycles
            if not (root / DIRECTORY / f"{cycle_id(cycle)}.json").exists()
        ]
        try:
            require("noaa", root)
            if pending:
                config, sites = baseline(root)
        except Exception as exc:
            errors.append(dict(item="GFS setup", error=str(exc)))
            pending = []
        for initialized in pending:
            identifier = cycle_id(initialized)
            try:
                kind = (
                    "operational_archived"
                    if archive or now - initialized > timedelta(days=1)
                    else "operational_live"
                )
                status = collect(root, initialized, kind, config, sites)
                print(f"GFS {identifier} {status}", flush=True)
            except source.IncompleteCycle as exc:
                checks[identifier] = dict(
                    complete_leads=exc.complete_leads,
                    required_leads=len(source.LEADS),
                    missing_objects=exc.missing_objects,
                    missing_indices=exc.missing_indices,
                )
                print(f"GFS {identifier} {exc}", flush=True)
                if archive or now - initialized >= LATE_AFTER:
                    errors.append(dict(item=identifier, error=str(exc)))
            except Exception as exc:
                checks[identifier] = dict(error=str(exc))
                errors.append(dict(item=identifier, error=str(exc)))
        if not archive:
            write_health(root, now, errors, checks)
    for error in errors:
        print(f"GFS {error['item']}: {error['error']}", file=sys.stderr)
    return 1 if errors else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--from-cycle", help="First archived cycle UTC, YYYYMMDDHH")
    parser.add_argument(
        "--runs", type=int, default=4, help="Consecutive archive cycles (1–32)"
    )
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    newest = cycle_start(now)
    if args.from_cycle:
        try:
            first = datetime.strptime(args.from_cycle, "%Y%m%d%H").replace(tzinfo=UTC)
        except ValueError:
            parser.error("Use YYYYMMDDHH for --from-cycle")
        if (
            cycle_id(first) != args.from_cycle
            or not 1 <= args.runs <= 32
            or first.hour % 6
            or first + (args.runs - 1) * source.CYCLE > newest
        ):
            parser.error(
                "Choose 1–32 cycles at 00, 06, 12 or 18 UTC, through the current cycle"
            )
        return run(
            args.root,
            [first + i * source.CYCLE for i in range(args.runs)],
            archive=True,
            now=now,
        )
    # Start with cycles old enough to have most or all of their output and retry
    # a two-day window to make up missed runs after a transient outage.
    cycles = [newest - i * source.CYCLE for i in range(RETRY_CYCLES)]
    return run(
        args.root,
        [cycle for cycle in cycles if now - cycle >= POLL_AFTER],
        now=now,
    )


if __name__ == "__main__":
    raise SystemExit(main())
