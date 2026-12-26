"""Official synoptic observations, CPC demand weights and EIA storage comparisons.

Keep each source/sample definition separate. No forecasts, invented weights or gap filling.
"""

import csv
from datetime import date, timedelta
from hashlib import sha256
import io
import json
import math

from backend.common.common import (
    atomic_write_json,
    utc_now,
)
from backend.collectors.weather.cache import CADB, CPC, latest_upstream_timestamp
from backend.collectors.weather.core import (
    days,
    regional_daily,
    summaries,
    validate_snapshot,
)


def read(path, fallback):
    return json.loads(path.read_text()) if path.exists() else fallback


def parse_cpc(text, metric, weighting, year, region_type="CensusDivisions"):
    lines = text.strip().splitlines()
    product = "Heating" if metric == "hdd" else "Cooling"
    if (
        len(lines) < 5
        or lines[0] != f"Product: Daily {product} Degree Days"
        or lines[1]
        not in (
            f"Regions: CPC::Regions::{region_type}",
            f"Regions: Regions::{region_type}",
        )
        or lines[2] != f"Weights: {weighting}"
    ):
        raise ValueError("Unexpected CPC product/weighting")
    columns = lines[3].split("|")
    dates = [date(int(d[:4]), int(d[4:6]), int(d[6:])) for d in columns[1:]]
    if not dates or dates != sorted(set(dates)) or any(d.year != year for d in dates):
        raise ValueError("Invalid CPC calendar")
    result = {}
    for line in lines[4:]:
        cells = line.split("|")
        if len(cells) != len(columns) or cells[0] in result:
            raise ValueError("Invalid CPC row")
        values = {}
        for d, raw in zip(dates, cells[1:]):
            v = None if raw.strip() in ("", "-999", "-9999", "NA") else float(raw) / 1.8
            if v is not None and (not math.isfinite(v) or v < 0):
                raise ValueError("Invalid CPC degree days")
            values[d.isoformat()] = v
        result[cells[0]] = values
    return result


CENSUS = {
    "1": "New England",
    "2": "Middle Atlantic",
    "3": "East North Central",
    "4": "West North Central",
    "5": "South Atlantic",
    "6": "East South Central",
    "7": "West South Central",
    "8": "Mountain",
    "9": "Pacific",
    "CONUS": "US Lower 48",
}


def cpc_sync(root, cache, cfg, today):
    """Re-fetch last two years for revisions; backfill all 1991+ on first run.

    Derive a separately labelled 1991–2020 daily reference from the same CPC
    weighted product. Do not use CPC's legacy 1981–2010 normals.
    """
    path = root / "data/clean/weather/cpc.json"
    old = read(path, {})
    series = old.get("series", {})
    inputs = old.get("inputs", {})
    errors = []
    products = [
        ("Population", "Population", "hdd"),
        ("Population", "Population", "cdd"),
        ("UtilityGas", "Utility Gas", "hdd"),
        ("StatesCONUS", "Population", "hdd"),
        ("StatesCONUS", "Population", "cdd"),
    ]
    from concurrent.futures import ThreadPoolExecutor

    tasks = [(p, w, m, y) for p, w, m in products for y in range(1991, today.year + 1)]

    def fetch(task):
        product, weighting, metric, year = task
        url = (
            CPC + f"{year}/{product}.{'Heating' if metric == 'hdd' else 'Cooling'}.txt"
        )
        try:
            return url, cache.get(url, 6 if year >= today.year - 1 else 24 * 365), None
        except Exception as exc:
            return url, None, str(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        downloaded = dict(
            (url, (data, error)) for url, data, error in pool.map(fetch, tasks)
        )
    for product, weighting, metric in products:
        for year in range(1991, today.year + 1):
            url = (
                CPC
                + f"{year}/{product}.{'Heating' if metric == 'hdd' else 'Cooling'}.txt"
            )
            try:
                data, error = downloaded[url]
                if error:
                    raise ValueError(error)
                text, meta = data
                parsed = parse_cpc(
                    text,
                    metric,
                    weighting,
                    year,
                    "StatesCONUS" if product == "StatesCONUS" else "CensusDivisions",
                )
                names = {"TX": "Texas"} if product == "StatesCONUS" else CENSUS
                if not names.keys() <= parsed.keys():
                    raise ValueError("Missing CPC Census/CONUS rows")
                for code, values in parsed.items():
                    if code not in names:
                        continue
                    key = f"{product}/{code}/{metric}"
                    previous = series.get(key, {})
                    previous = {d: v for d, v in previous.items() if int(d[:4]) != year}
                    previous.update(
                        {d: v for d, v in values.items() if d < today.isoformat()}
                    )
                    series[key] = previous
                inputs[url] = meta
            except Exception as exc:
                errors.append(f"CPC {product}/{metric}/{year}: {exc}")
    indices = []
    for key, values in sorted(series.items()):
        product, code, metric = key.split("/")
        groups = {}
        for d, v in values.items():
            if 1991 <= int(d[:4]) <= 2020 and v is not None:
                groups.setdefault(d[5:], []).append(v)
        normals = {
            md: sum(v) / len(v)
            for md, v in groups.items()
            if len(v) >= (6 if md == "02-29" else 24)
        }
        rows = []
        for day in days(date(1991, 1, 1), today - timedelta(days=1)):
            d = day.isoformat()
            v = values.get(d)
            row = dict(
                date=d,
                temperature=0 if v is not None else None,
                hdd=None,
                cdd=None,
                hdd_normal=None,
                cdd_normal=None,
            )
            row[metric] = v
            row[metric + "_normal"] = normals.get(d[5:]) if v is not None else None
            rows.append(row)
        summary = summaries(rows)
        indices.append(
            dict(
                id=key,
                name="Texas" if product == "StatesCONUS" else CENSUS[code],
                metric=metric,
                weighting="2010 Census population"
                if product != "UtilityGas"
                else "2010 ACS natural-gas heating customers",
                points=[
                    dict(date=r["date"], value=r[metric], normal=r[metric + "_normal"])
                    for r in rows
                ],
                summary=summary[metric] if summary else None,
                latest=summary["date"] if summary else None,
            )
        )
    if not indices:
        raise ValueError("No CPC weighted history available")
    atomic_write_json(
        dict(
            schema_version=1,
            fetched_at=latest_upstream_timestamp(inputs.values()),
            prepared_at=utc_now(),
            source_url=CPC,
            normal_years=[1991, 2020],
            normal_method="Derived daily mean of the identical CPC weighted product; minimum 24 of 30 years (6 leap days). Not official CPC normals.",
            unit="degC days",
            series=series,
            inputs=inputs,
            indices=indices,
            errors=errors,
        ),
        path,
    )
    return errors


def gas_comparison(storage, weighted):
    """Match storage Fridays to daily weather, without carrying daily values forward.

    Stock difference is not EIA's adjusted net injection: reclassifications may
    affect it. Five-year reference uses nearest Friday to the same calendar date
    in each prior year (within 3 days), avoiding ISO week/year rollover shifts.
    """
    numeric_rows = [r for r in storage if r.get("value") not in ("", None)]
    levels = {r["period"]: float(r["value"]) for r in numeric_rows}
    if not levels or len(levels) != len(numeric_rows):
        raise ValueError("Empty or duplicate gas stock observations")
    if any(not math.isfinite(v) or v < 0 for v in levels.values()):
        raise ValueError("Invalid gas stock")
    indices = {
        i["id"]: {p["date"]: p for p in i["points"]}
        for i in weighted.get("indices", [])
    }
    result = []
    for d, v in sorted(levels.items()):
        end = date.fromisoformat(d)
        if end.weekday() != 4:
            raise ValueError("EIA storage date must be a Friday")
        prior = levels.get((end - timedelta(days=7)).isoformat())
        refs, flow_refs = [], []
        for year in range(end.year - 5, end.year):
            target = (
                date(year, end.month, min(end.day, 28))
                if end.month == 2 and end.day == 29
                else end.replace(year=year)
            )
            candidates = [
                (abs(offset), matched, levels[matched])
                for offset in range(-3, 4)
                if (matched := (target + timedelta(days=offset)).isoformat()) in levels
            ]
            if candidates:
                _, ref_date, ref_value = min(candidates)
                refs.append(ref_value)
                ref_prior = levels.get(
                    (date.fromisoformat(ref_date) - timedelta(days=7)).isoformat()
                )
                if ref_prior is not None:
                    flow_refs.append(ref_value - ref_prior)
        average = sum(refs) / 5 if len(refs) == 5 else None
        flow_average = sum(flow_refs) / 5 if len(flow_refs) == 5 else None
        change = v - prior if prior is not None else None
        row = dict(
            date=d,
            working_gas_bcf=v,
            five_year_stock_change_bcf=flow_average,
            stock_change_deviation_bcf=change - flow_average
            if change is not None and flow_average is not None
            else None,
            stock_change_bcf=v - prior if prior is not None else None,
            five_year_average_bcf=average,
            deviation_bcf=v - average if average is not None else None,
            reference_years=[end.year - 5, end.year - 1],
            reference_year_count=len(refs),
            weather={},
        )
        for key in (
            "Population/CONUS/hdd",
            "Population/CONUS/cdd",
            "UtilityGas/CONUS/hdd",
        ):
            points = indices.get(key, {})

            def total(offset):
                values = [
                    points.get((end - timedelta(days=i + offset)).isoformat(), {}).get(
                        "value"
                    )
                    for i in range(7)
                ]
                return sum(values) if all(v is not None for v in values) else None, sum(
                    v is not None for v in values
                )

            value, count = total(0)
            previous, _ = total(7)
            row["weather"][key] = dict(
                value=value,
                complete_days=count,
                change=value - previous
                if value is not None and previous is not None
                else None,
            )
        result.append(row)
    return result


def published_gas_comparison(view):
    from backend.markets.energy import gas_storage

    name = gas_storage.NATIONAL
    configured = gas_storage.definitions(view.root)
    item = gas_storage.published(view, {name: configured[name]})[name]
    if not any(point["value"] is not None for point in item["points"]):
        return None
    rows = (dict(period=p["date"], value=p["value"]) for p in item["points"])
    points = gas_comparison(rows, read(view.root / "data/clean/weather/cpc.json", {}))
    return dict(
        schema_version=1,
        generation=view.generation,
        fetched_at=item["last_success_at"],
        source_checked_at=item["checked_at"],
        source_health=dict(
            status=item["status"], checked_at=item["checked_at"], detail=item["detail"]
        ),
        source_url="https://www.eia.gov/naturalgas/storage/",
        points=points,
        methodology=(
            "Lower 48 Friday stocks; signed stock difference (+ build / − draw), not adjusted net "
            "flows. Derived trailing five-year seasonal reference, nearest Friday within 3 days in each "
            "previous calendar year; not EIA published five-year average. Weather totals cover "
            "Saturday–Friday by observation date, an approximate calendar comparison rather than the "
            "exact Friday 9 a.m. Central inventory interval or a gas-day reconstruction. Storage "
            "usually released the following Thursday; first-seen dates do not reconstruct historical "
            "release vintages. Association is not causation: production, LNG, pipeline trade, power "
            "demand and reclassifications also affect stocks."
        ),
    )


def prepare_gas(root):
    from backend.markets.energy.catalog import Catalog, NotPublished

    try:
        with Catalog(root).at() as view:
            payload = published_gas_comparison(view)
    except NotPublished:
        payload = None
    if payload is None:
        raise ValueError("Weekly EIA working gas storage has not been published")
    atomic_write_json(payload, root / "data/clean/weather/gas_storage.json")
    health = payload["source_health"]
    if health["status"] != "ok":
        return [
            f"EIA storage refresh {health['status']}: {health.get('detail') or 'source check unavailable'}"
        ]
    return []


def parse_cadb(text, expected_date, stations):
    rows = csv.DictReader(io.StringIO(text))
    if not {"stn_id", "date", "tmax", "tmin", "lat", "lon"} <= set(
        rows.fieldnames or []
    ):
        raise ValueError("Invalid CADB columns")
    found = {}
    for row in rows:
        if row["stn_id"] not in stations:
            continue
        if row["date"] != expected_date.strftime("%Y%m%d"):
            raise ValueError("CADB observation date mismatch")
        sid = row["stn_id"]
        if sid in found:
            raise ValueError("Duplicate CADB station")
        station = stations[sid]
        latitude, longitude = float(row["lat"]), float(row["lon"])
        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or abs(latitude - station["latitude"]) > 0.1
            or abs(longitude - station["longitude"]) > 0.1
        ):
            raise ValueError("CADB station coordinates changed")
        high, low = float(row["tmax"]), float(row["tmin"])
        if high == -99999 or low == -99999:
            found[sid] = None
        elif (
            not all(math.isfinite(v) and -100 <= v <= 65 for v in (high, low))
            or low > high
        ):
            raise ValueError("Invalid CADB temperature")
        else:
            found[sid] = (high + low) / 2
    if not found:
        raise ValueError("No configured stations in CADB response")
    return found


def parse_cadb_normals(text, stations):
    rows = csv.DictReader(io.StringIO(text))
    if not {"stn_id", "month", "day", "tavg", "source"} <= set(rows.fieldnames or []):
        raise ValueError("Invalid CADB normals schema")
    result = {sid: {} for sid in stations}
    for row in rows:
        if row["stn_id"] not in result:
            continue
        md = date(2000, int(row["month"]), int(row["day"])).strftime("%m-%d")
        v = float(row["tavg"])
        if v == -99999:
            continue
        if not math.isfinite(v) or not -100 <= v <= 65 or md in result[row["stn_id"]]:
            raise ValueError("Invalid/duplicate CADB normal")
        result[row["stn_id"]][md] = dict(value=v, source=row["source"])
    return result


def cadb_sync(root, cache, cfg, today):
    from concurrent.futures import ThreadPoolExecutor

    regions = cfg["supplemental"]["regions"]
    stations = {s["id"]: s for r in regions for s in r["stations"]}
    state_path = root / "data/clean/weather/cadb_stations.json"
    old = read(state_path, {})
    # Recover legacy identities from snapshots before adding the explicit state
    # manifest. Retained observations must never be reinterpreted at new coordinates.
    previous_stations = old.get("stations", {})
    if not previous_stations:
        for path in sorted((root / "data/clean/weather").glob("*-cadb.json")):
            for station in read(path, {}).get("stations", []):
                previous_stations[station["id"]] = station
    for sid, station in stations.items():
        previous = previous_stations.get(sid)
        if previous and any(
            previous[k] != station[k] for k in ("latitude", "longitude")
        ):
            raise ValueError(
                f"CADB {sid}: configured location changed; retained station history cannot be reinterpreted"
            )
    observations = old.get("observations", {sid: {} for sid in stations})
    for sid in stations:
        observations.setdefault(sid, {})
    inputs = old.get("inputs", {})
    errors, states = [], {}
    pending_dates = []
    try:
        url = CADB + "normals/1991_2020/merged_daily_normals_tavg.csv"
        text, meta = cache.get(url, 24 * 365)
        normals = parse_cadb_normals(text, stations)
        normal_input = meta
    except Exception as exc:
        errors.append(f"CADB normals: {exc}")
        normals = old.get("normals", {})
        normal_input = old.get("normal_input")
    # First collection covers both current seasons; later updates revisit 14 days
    # plus all missing source files. Keep old evidence when a source is unavailable.
    start = date.fromisoformat(cfg["supplemental"]["start_date"])

    def fetch(day):
        url = CADB + day.strftime("daily/%Y/%m/daily_summary_%Y%m%d_v2.csv")
        try:
            text, meta = cache.get(
                url, 6 if day >= today - timedelta(days=14) else 24 * 30
            )
            return day.isoformat(), parse_cadb(text, day, stations), meta, None
        except Exception as exc:
            response = getattr(exc, "response", None)
            if (
                response is not None
                and response.status_code == 404
                and day >= today - timedelta(days=2)
            ):
                return day.isoformat(), None, None, "awaiting_publication"
            return day.isoformat(), None, None, str(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        for d, values, meta, error in pool.map(
            fetch, days(start, today - timedelta(days=1))
        ):
            if error:
                if error == "awaiting_publication":
                    pending_dates.append(d)
                    continue
                errors.append(f"CADB {d}: {error}")
                continue
            for sid in stations:
                observations[sid].pop(d, None)
                if values.get(sid) is not None:
                    observations[sid][d] = values[sid]
            inputs[d] = meta
    atomic_write_json(
        dict(
            stations={**previous_stations, **stations},
            observations=observations,
            inputs=inputs,
            normals=normals,
            normal_input=normal_input,
            pending_dates=pending_dates,
        ),
        state_path,
    )
    for region in regions:
        rid = region["id"]
        local = {
            **cfg,
            "start_date": start.isoformat(),
            "normal_years": [1991, 2020],
            "minimum_normal_years": 24,
            "minimum_stations": 2,
            "minimum_coverage": 0.8,
        }
        sample = region["stations"]
        try:
            points = regional_daily(
                sample, observations, local, today - timedelta(days=1)
            )
            for p in points:
                present = [s for s in sample if p["date"] in observations[s["id"]]]
                # Never compare a different observed station subset to a normal.
                if p["temperature"] is not None and all(
                    p["date"][5:] in normals.get(s["id"], {}) for s in present
                ):
                    p["temperature_normal"] = sum(
                        normals[s["id"]][p["date"][5:]]["value"] * s["weight"]
                        for s in present
                    ) / sum(s["weight"] for s in present)
                    p["temperature_anomaly"] = (
                        p["temperature"] - p["temperature_normal"]
                    )
                    p["normal_coverage"] = p["coverage"]
            if not any(p["temperature"] is not None for p in points):
                raise ValueError("No CADB days meet minimum coverage/stations")
            upstream_at = latest_upstream_timestamp(inputs.values())
            snapshot = dict(
                schema_version=1,
                region=region,
                config=local,
                config_hash=sha256(
                    json.dumps(
                        [region, "CADB TMIN/TMAX", [1991, 2020]], sort_keys=True
                    ).encode()
                ).hexdigest(),
                stations=sample,
                inputs=dict(observations=inputs, normals=normal_input),
                fetched_at=upstream_at,
                prepared_at=utc_now(),
                points=points,
                summary=summaries(points),
                source_url=CADB,
                methodology=(
                    "NOAA CPC CADB preliminary TMIN/TMAX midpoint; equal-weight fixed city station sample, not "
                    "population or demand weighted. Temperature normals: CPC CADB 1991–2020 matched by station "
                    "ID. HDD/CDD normals unavailable: degree days cannot be reconstructed from mean temperature normals."
                ),
                normal_sources={
                    s["id"]: sorted(
                        {v["source"] for v in normals.get(s["id"], {}).values()}
                    )
                    for s in sample
                },
                refresh_errors=errors,
                pending_dates=pending_dates,
            )
            validate_snapshot(snapshot)
            atomic_write_json(snapshot, root / f"data/clean/weather/{rid}.json")
            states[rid] = dict(
                status="error" if errors else "ok",
                detail="; ".join(errors[:3]) or None,
                checked_at=utc_now(),
                last_success=upstream_at if not errors else None,
                pending_dates=pending_dates,
                availability_status="awaiting_publication"
                if pending_dates
                else "available",
            )
        except Exception as exc:
            errors.append(f"{rid}: {exc}")
            states[rid] = dict(status="error", detail=str(exc))
    return errors, states


def sync_supplemental(root, cache, cfg, today):
    errors, states = [], {}
    for name, action in [
        ("cpc", lambda: cpc_sync(root, cache, cfg, today)),
        ("cadb", lambda: cadb_sync(root, cache, cfg, today)),
        ("gas_storage", lambda: prepare_gas(root)),
    ]:
        try:
            result = action()
            if name == "cadb":
                extra, regional = result
                states.update(regional)
            else:
                extra = result or []
            errors.extend(extra)
            states[name] = dict(
                status="error" if extra else "ok",
                detail="; ".join(extra[:3]) or None,
                checked_at=utc_now(),
            )
        except Exception as exc:
            errors.append(f"{name}: {exc}")
            states[name] = dict(status="error", detail=str(exc), checked_at=utc_now())
    return errors, states


def validate_supplemental(root):
    """Validate derived products by recomputing storage alignment from retained inputs."""
    cfg = read(root / "config/weather_regions.json", {})
    for region in cfg.get("supplemental", {}).get("regions", []):
        snapshot = read(root / f"data/clean/weather/{region['id']}.json", {})
        if (
            snapshot.get("stations") != region["stations"]
            or snapshot.get("region", {}).get("id") != region["id"]
        ):
            raise ValueError("CADB sample definition mismatch")
        validate_snapshot(snapshot)
    cpc = read(root / "data/clean/weather/cpc.json", {})
    if cpc.get("normal_years") != [1991, 2020] or not cpc.get("indices"):
        raise ValueError("Missing weighted history/reference definition")
    for index in cpc["indices"]:
        dates = [p["date"] for p in index["points"]]
        if (
            not dates
            or dates != sorted(set(dates))
            or any(
                (date.fromisoformat(b) - date.fromisoformat(a)).days != 1
                for a, b in zip(dates, dates[1:])
            )
        ):
            raise ValueError("Invalid weighted calendar")
        for p in index["points"]:
            for key in ("value", "normal"):
                if p[key] is not None and (not math.isfinite(p[key]) or p[key] < 0):
                    raise ValueError("Invalid weighted degree days")
    from backend.markets.energy.catalog import Catalog

    stored = read(root / "data/clean/weather/gas_storage.json", {})
    with Catalog(root).at(stored.get("generation")) as view:
        if stored != published_gas_comparison(view):
            raise ValueError(
                "Storage/weather comparison differs from published observations"
            )
