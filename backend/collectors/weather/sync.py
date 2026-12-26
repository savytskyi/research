"""Incremental conditional NOAA downloads, immutable evidence, atomic regional snapshots."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import sys
from urllib.parse import urljoin

import requests
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.collectors.weather.cache import (
    BTK,
    GHCN,
    NHC,
    Cache as Cache,
    latest_upstream_timestamp,
    read,
)
from backend.collectors.weather.core import (
    validate_snapshot as validate_snapshot,
    validate_config,
    select_stations,
    parse_daily,
    regional_daily,
    summaries,
    parse_atcf,
    parse_hurdat,
    storm_context,
)


def sync(root=ROOT, session=None, today=None):
    today = today or datetime.now(timezone.utc).date()
    with locked(root, "weather"):
        cfg = read(root / "config/weather_regions.json", None)
        validate_config(cfg)
        config_hash = sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()
        cache = Cache(root, session)
        errors, states, observations, evidence = [], {}, {}, {}
        health_path = root / "state/weather_sync.json"
        prior = read(health_path, {})
        # Expose interrupted/in-progress runs instead of leaving an old healthy status.
        atomic_write_json(
            dict(
                status="running",
                checked_at=utc_now(),
                regions=prior.get("regions", {}),
                storms=prior.get("storms"),
            ),
            health_path,
        )
        manifest_path = root / "state/weather_stations.json"
        manifest = read(manifest_path, {})
        # Supplemental source changes must not reselect the frozen GHCN sample.
        if manifest.get("config_hash") != config_hash and manifest.get("regions"):
            legacy_config = {k: v for k, v in cfg.items() if k != "supplemental"}
            snapshots = [
                read(root / f"data/clean/weather/{r['id']}.json", {})
                for r in cfg["regions"]
            ]
            if all(
                s.get("config")
                and {k: v for k, v in s["config"].items() if k != "supplemental"}
                == legacy_config
                for s in snapshots
            ):
                manifest["config_hash"] = config_hash
                atomic_write_json(manifest, manifest_path)
        try:
            if manifest.get("config_hash") != config_hash:
                station_text, _ = cache.get(GHCN + "ghcnd-stations.txt", 24 * 7)
                inventory_text, _ = cache.get(GHCN + "ghcnd-inventory.txt", 24)
                selected_regions = {}
                for region in cfg["regions"]:
                    groups = select_stations(
                        station_text,
                        inventory_text,
                        region,
                        cfg,
                        today.year,
                        candidates=True,
                    )

                    def evaluate_group(group):
                        evaluated = []
                        for station in group:
                            sid = station["id"]
                            try:
                                if sid not in observations:
                                    text, meta = cache.get(GHCN + f"all/{sid}.dly", 6)
                                    observations[sid] = parse_daily(text, sid)
                                    evidence[sid] = meta
                                values = observations[sid]
                                baseline_days = sum(
                                    cfg["normal_years"][0]
                                    <= int(d[:4])
                                    <= cfg["normal_years"][1]
                                    for d in values
                                )
                                recent_days = sum(
                                    (today - timedelta(days=60)).isoformat()
                                    <= d
                                    < today.isoformat()
                                    for d in values
                                )
                                adequate = (
                                    baseline_days >= cfg["minimum_normal_years"] * 365
                                    and recent_days >= 15
                                )
                                evaluated.append(
                                    (
                                        (
                                            adequate,
                                            recent_days >= 15,
                                            baseline_days,
                                            recent_days,
                                        ),
                                        station,
                                    )
                                )
                                if adequate:
                                    break
                            except (
                                OSError,
                                ValueError,
                                KeyError,
                                requests.RequestException,
                            ):
                                # A failed candidate cannot redefine its peers' data.
                                # Continue discovery, but never claim its observations exist.
                                continue
                        # If none qualifies, retain the top metadata candidate: sparse
                        # regions must remain sparse, not shrink their denominator.
                        return (
                            max(evaluated, key=lambda pair: pair[0])[1]
                            if evaluated
                            else group[0]
                        )

                    with ThreadPoolExecutor(max_workers=4) as pool:
                        chosen = list(pool.map(evaluate_group, groups))
                    selected_regions[region["id"]] = chosen
                    print(
                        f"Weather selection {region['id']}: {len(chosen)} occupied cells",
                        flush=True,
                    )
                manifest = dict(
                    config_hash=config_hash,
                    selected_at=utc_now(),
                    regions=selected_regions,
                )
                atomic_write_json(manifest, manifest_path)
        except Exception as exc:
            errors.append(f"Station discovery: {exc}")
            manifest = dict(regions={})
        for region in cfg["regions"]:
            rid = region["id"]
            try:
                stations = manifest["regions"].get(rid, [])
                if not stations:
                    raise ValueError(
                        "No eligible NOAA station sample; coverage unavailable"
                    )
                regional_errors = []
                for station in stations:
                    sid = station["id"]
                    if sid not in observations:
                        url = GHCN + f"all/{sid}.dly"
                        try:
                            text, meta = cache.get(url, 6)
                            observations[sid] = parse_daily(text, sid)
                            evidence[sid] = meta
                        except Exception as exc:
                            regional_errors.append(f"{sid}: {exc}")
                            previous = cache.entries.get(url, {})
                            retained = (
                                root
                                / "data/raw/weather"
                                / f"{previous.get('sha256', 'missing')}.bin"
                            )
                            if (
                                retained.exists()
                                and sha256(retained.read_bytes()).hexdigest()
                                == previous["sha256"]
                            ):
                                observations[sid] = parse_daily(
                                    retained.read_text(), sid
                                )
                                evidence[sid] = previous
                            else:
                                observations[sid] = {}
                                evidence[sid] = {"sha256": None}
                inputs = {s["id"]: evidence[s["id"]]["sha256"] for s in stations}
                upstream_at = latest_upstream_timestamp(
                    evidence[s["id"]] for s in stations
                )
                fingerprint = sha256(
                    json.dumps(
                        [
                            2,
                            config_hash,
                            stations,
                            inputs,
                            (today - timedelta(days=1)).isoformat(),
                        ],
                        sort_keys=True,
                    ).encode()
                ).hexdigest()
                target = root / f"data/clean/weather/{rid}.json"
                old = read(target, {})
                if old.get("fingerprint") != fingerprint:
                    points = regional_daily(
                        stations, observations, cfg, today - timedelta(days=1)
                    )
                    if not any(p["temperature"] is not None for p in points):
                        raise ValueError("No regional days meet the coverage threshold")
                    snapshot = dict(
                        schema_version=1,
                        region=region,
                        config=cfg,
                        config_hash=config_hash,
                        fingerprint=fingerprint,
                        stations=stations,
                        inputs=inputs,
                        fetched_at=upstream_at,
                        prepared_at=utc_now(),
                        points=points,
                        summary=summaries(points),
                        refresh_errors=regional_errors,
                    )
                    validate_snapshot(snapshot)
                    atomic_write_json(snapshot, target)
                states[rid] = dict(
                    status="error" if regional_errors else "ok",
                    detail="; ".join(regional_errors) or None,
                    checked_at=utc_now(),
                    last_success=prior.get("regions", {})
                    .get(rid, {})
                    .get("last_success")
                    if regional_errors
                    else upstream_at,
                    stations=len(stations),
                )
                errors.extend(f"{rid}: {error}" for error in regional_errors)
                print(
                    f"Weather {rid}: {len(stations)} stations, snapshot ready",
                    flush=True,
                )
            except Exception as exc:
                states[rid] = dict(
                    status="error",
                    detail=str(exc),
                    last_success=prior.get("regions", {})
                    .get(rid, {})
                    .get("last_success"),
                )
                errors.append(f"{rid}: {exc}")
        try:
            storm_errors = list(storm_sync(root, cache, cfg, today) or [])
            errors.extend(f"NHC: {error}" for error in storm_errors)
            storm_state = dict(
                status="error" if storm_errors else "ok",
                checked_at=utc_now(),
                detail="; ".join(storm_errors) or None,
                last_success=(prior.get("storms") or {}).get("last_success")
                if storm_errors
                else read(root / "data/clean/weather/storms.json", {}).get(
                    "fetched_at"
                ),
            )
        except Exception as exc:
            errors.append(f"NHC: {exc}")
            storm_state = dict(
                status="error",
                detail=str(exc),
                last_success=(prior.get("storms") or {}).get("last_success"),
            )
        if cfg.get("supplemental", {}).get("enabled"):
            from backend.collectors.weather.supplemental import sync_supplemental

            extra_errors, extra_states = sync_supplemental(root, cache, cfg, today)
            errors.extend(extra_errors)
            states.update(extra_states)
        state = dict(
            status="error" if errors else "ok",
            checked_at=utc_now(),
            regions=states,
            storms=storm_state,
            errors=errors,
        )
        atomic_write_json(state, health_path)
        for error in errors:
            print(error, file=sys.stderr)
        return 1 if errors else 0


def storm_sync(root, cache, cfg, today):
    target = root / "data/clean/weather/storms.json"
    old = read(target, {})
    historical, current, inputs, errors = [], [], [], []
    checked = 0
    # Archive outages must not stop fresh preliminary tracks, or vice versa.
    try:
        html, _ = cache.get(NHC + "data/", 24 * 7)
        links = re.findall(
            r'href=["\']([^"\']*hurdat2-1851-\d{4}-\d+\.txt)["\']', html, re.I
        )
        if not links:
            raise ValueError("NHC Atlantic HURDAT2 archive link unavailable")
        url = urljoin(NHC + "data/", sorted(links)[-1])
        text, meta = cache.get(url, 24 * 7)
        historical = [
            dict(p, source_url=meta["url"], raw_sha256=meta["sha256"])
            for p in parse_hurdat(text)
        ]
        inputs.append(meta)
        checked += 1
    except Exception as exc:
        errors.append(f"HURDAT2: {exc}")
    try:
        index, index_meta = cache.get(BTK)
        names = sorted(set(re.findall(r"bal\d{2}\d{4}\.dat", index)))
        if "Index of" not in index and not names:
            raise ValueError("Invalid NHC best-track directory")
        inputs.append(index_meta)
        checked += 1
        for name in names:
            try:
                text, entry = cache.get(BTK + name)
                current.extend(
                    dict(p, source_url=entry["url"], raw_sha256=entry["sha256"])
                    for p in parse_atcf(text, storm_id=name[1:9].upper())
                )
                inputs.append(entry)
            except Exception as exc:
                errors.append(f"{name}: {exc}")
    except Exception as exc:
        errors.append(f"ATCF: {exc}")
    if not checked:
        raise ValueError("; ".join(errors))
    # Preserve complete preliminary tracks across NHC seasonal directory rotation.
    merged = {(p["id"], p["time"]): p for p in old.get("points", [])}
    # Replace entire authoritative storm records to propagate source retractions.
    finalized = {p["id"] for p in historical} | {
        p["id"]
        for p in old.get("points", [])
        if p["kind"] == "post_analysis_best_track"
    }
    current = [p for p in current if p["id"] not in finalized]
    incoming_ids = {p["id"] for p in current + historical}
    merged = {key: p for key, p in merged.items() if p["id"] not in incoming_ids}
    for p in current + historical:
        merged[(p["id"], p["time"])] = p
    points = [
        p
        for p in merged.values()
        if p["time"][:10] >= cfg["start_date"] and p["time"][:10] <= today.isoformat()
    ]
    storm_context(points, cfg["storm_regions"])
    atomic_write_json(
        dict(
            schema_version=1,
            fetched_at=latest_upstream_timestamp(inputs),
            prepared_at=utc_now(),
            inputs=inputs,
            regions=cfg["storm_regions"],
            points=sorted(points, key=lambda p: (p["id"], p["time"])),
            refresh_errors=errors,
        ),
        target,
    )
    return errors


if __name__ == "__main__":
    raise SystemExit(sync())
