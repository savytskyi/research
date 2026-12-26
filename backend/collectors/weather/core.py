"""Pure, quality-screened calculations; all dates are source observation dates."""

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta
import math
import re

METRICS = ("temperature", "hdd", "cdd")


def days(start, end):
    while start <= end:
        yield start
        start += timedelta(days=1)


def validate_config(cfg):
    if not math.isfinite(cfg["base_c"]) or not -10 < cfg["base_c"] < 40:
        raise ValueError("Invalid degree-day base")
    if not 0 < cfg["minimum_coverage"] <= 1 or not 0 < cfg["grid_degrees"] <= 10:
        raise ValueError("Invalid coverage or grid")
    a, b = cfg["normal_years"]
    if a > b or not 1 <= cfg["minimum_normal_years"] <= b - a + 1:
        raise ValueError("Invalid normal period")
    if (
        not isinstance(cfg.get("station_candidates_per_cell", 5), int)
        or not 1 <= cfg.get("station_candidates_per_cell", 5) <= 20
    ):
        raise ValueError("Station candidate limit must be 1–20")
    if (
        not isinstance(cfg.get("minimum_stations", 1), int)
        or cfg.get("minimum_stations", 1) < 1
    ):
        raise ValueError("Invalid minimum station count")
    date.fromisoformat(cfg["start_date"])
    supplemental = cfg.get("supplemental", {}).get("regions", [])
    identities = {}
    for region in supplemental:
        sample = region["stations"]
        if len(sample) < 2 or len({s["id"] for s in sample}) != len(sample):
            raise ValueError("Invalid supplemental station sample")
        west, south, east, north = region["bbox"]
        if any(
            not re.fullmatch(r"\d{5}", s["id"])
            or s["weight"] != 1
            or not west <= s["longitude"] <= east
            or not south <= s["latitude"] <= north
            for s in sample
        ):
            raise ValueError(
                "Invalid CADB station identity/coordinates/equal sample weight"
            )
        for station in sample:
            location = (station["latitude"], station["longitude"])
            if station["id"] in identities and identities[station["id"]] != location:
                raise ValueError("Conflicting CADB station coordinates across regions")
            identities[station["id"]] = location
    if supplemental:
        date.fromisoformat(cfg["supplemental"]["start_date"])
    ids = [r["id"] for r in cfg["regions"] + supplemental]
    if (
        len(ids) != len(set(ids))
        or not ids
        or any(not re.fullmatch(r"[a-z0-9-]+", rid) for rid in ids)
    ):
        raise ValueError("Duplicate/empty regions")
    for r in cfg["regions"] + cfg["storm_regions"] + supplemental:
        west, south, east, north = r["bbox"]
        if not -180 <= west < east <= 180 or not -90 <= south < north <= 90:
            raise ValueError("Invalid region bounds")


def select_stations(
    stations_text, inventory_text, region, cfg, year, *, candidates=False
):
    inventory = defaultdict(dict)
    for line in inventory_text.splitlines():
        if line[31:35] in ("TMIN", "TMAX"):
            inventory[line[:11]][line[31:35]] = (int(line[36:40]), int(line[41:45]))
    bins = defaultdict(list)
    w, s, e, n = region["bbox"]
    grid = cfg["grid_degrees"]
    for line in stations_text.splitlines():
        sid = line[:11]
        lat, lon = float(line[12:20]), float(line[21:30])
        if not w <= lon <= e or not s <= lat <= n:
            continue
        if region.get("states") and (
            sid[:2] != "US" or line[38:40] not in region["states"]
        ):
            continue
        if region.get("fips") and sid[:2] not in region["fips"]:
            continue
        coverage = inventory[sid]
        if any(
            k not in coverage
            or coverage[k][0] > cfg["normal_years"][0]
            or coverage[k][1] < year - 1
            for k in ("TMIN", "TMAX")
        ):
            continue
        cell = (math.floor(lat / grid), math.floor(lon / grid))
        # Prefer operational synoptic stations, then stable station ID. Freeze selection on disk.
        rank = (
            sid[:3] != "USW" if sid[:2] == "US" else not bool(line[80:85].strip()),
            not bool(line[80:85].strip()),
            sid,
        )
        entry = dict(
            id=sid,
            name=line[41:71].strip(),
            latitude=lat,
            longitude=lon,
            weight=math.cos(math.radians((cell[0] + 0.5) * grid)),
        )
        bins[cell].append((rank, entry))
    groups = [
        [
            entry
            for _, entry in sorted(bins[k], key=lambda item: item[0])[
                : cfg.get("station_candidates_per_cell", 5)
            ]
        ]
        for k in sorted(bins)
    ]
    return groups if candidates else [group[0] for group in groups]


def parse_daily(text, station):
    values = defaultdict(dict)
    for line in text.splitlines():
        if len(line) != 269 or line[:11] != station:
            raise ValueError("Invalid GHCN daily record")
        element = line[17:21]
        if element not in ("TMIN", "TMAX"):
            continue
        year, month = int(line[11:15]), int(line[15:17])
        for day in range(1, monthrange(year, month)[1] + 1):
            chunk = line[21 + (day - 1) * 8 : 29 + (day - 1) * 8]
            value = int(chunk[:5])
            if value != -9999 and chunk[6] == " " and -1000 <= value <= 650:
                values[date(year, month, day).isoformat()][element] = value / 10
    if not values:
        raise ValueError("No temperature records")
    return {
        d: (v["TMIN"] + v["TMAX"]) / 2
        for d, v in values.items()
        if "TMIN" in v and "TMAX" in v and v["TMIN"] <= v["TMAX"]
    }


def measures(t, base):
    return dict(temperature=t, hdd=max(base - t, 0), cdd=max(t - base, 0))


def regional_daily(stations, observations, cfg, end):
    """Degree days calculated at each station BEFORE spatial aggregation."""
    normals = {}
    first, last = cfg["normal_years"]
    for station in stations:
        groups = defaultdict(list)
        for d, t in observations[station["id"]].items():
            if first <= int(d[:4]) <= last:
                groups[d[5:]].append(measures(t, cfg["base_c"]))
        normals[station["id"]] = {
            md: {m: sum(v[m] for v in rows) / len(rows) for m in METRICS}
            for md, rows in groups.items()
            if len(rows)
            >= (
                max(1, math.ceil(cfg["minimum_normal_years"] / 4))
                if md == "02-29"
                else cfg["minimum_normal_years"]
            )
        }
    total = sum(s["weight"] for s in stations)
    result = []
    for day in days(date.fromisoformat(cfg["start_date"]), end):
        d = day.isoformat()
        present = [s for s in stations if d in observations[s["id"]]]
        reporting_weight = sum(s["weight"] for s in present)
        matched = [s for s in present if d[5:] in normals[s["id"]]]
        matched_weight = sum(s["weight"] for s in matched)
        normal_coverage = matched_weight / total if total else 0
        normal_valid = (
            matched_weight > 0
            and normal_coverage >= cfg["minimum_coverage"]
            and len(matched) >= cfg.get("minimum_stations", 1)
        )
        # Where the baseline has adequate spatial coverage, use exactly the same
        # stations for actual and normal. Otherwise retain observed-only weather.
        if normal_valid:
            present = matched
        weight = sum(s["weight"] for s in present)
        coverage = weight / total if total else 0
        row = dict(
            date=d,
            coverage=round(coverage, 4),
            station_count=len(present),
            reporting_coverage=round(reporting_weight / total if total else 0, 4),
            normal_coverage=round(normal_coverage, 4),
        )
        valid = (
            weight > 0
            and coverage >= cfg["minimum_coverage"]
            and len(present) >= cfg.get("minimum_stations", 1)
        )
        for m in METRICS:
            row[m] = (
                sum(
                    s["weight"] * measures(observations[s["id"]][d], cfg["base_c"])[m]
                    for s in present
                )
                / weight
                if valid
                else None
            )
            row[m + "_normal"] = (
                sum(s["weight"] * normals[s["id"]][d[5:]][m] for s in present) / weight
                if normal_valid
                else None
            )
        row["temperature_anomaly"] = (
            row["temperature"] - row["temperature_normal"] if normal_valid else None
        )
        result.append(row)
    return result


def summaries(rows):
    last = next((r for r in reversed(rows) if r["temperature"] is not None), None)
    if not last:
        return None
    end = date.fromisoformat(last["date"])
    lookup = {r["date"]: r for r in rows}
    result = dict(date=end.isoformat())
    for metric, month in [("hdd", 7), ("cdd", 1)]:
        season = date(end.year - (end.month < month), month, 1)
        result[metric] = {}
        for label, start in [
            ("current", end),
            ("7D", end - timedelta(days=6)),
            ("30D", end - timedelta(days=29)),
            ("season", season),
        ]:
            window = [lookup.get(d.isoformat(), {}) for d in days(start, end)]
            actual = [r.get(metric) for r in window]
            normal = [r.get(metric + "_normal") for r in window]
            value = sum(actual) if all(v is not None for v in actual) else None
            reference = sum(normal) if all(v is not None for v in normal) else None
            result[metric][label] = dict(
                value=value,
                normal=reference,
                deviation=value - reference
                if value is not None and reference is not None
                else None,
                partial_value=sum(v for v in actual if v is not None)
                if any(v is not None for v in actual)
                else None,
                status="complete" if value is not None else "incomplete",
                minimum_station_count=min(
                    (r.get("station_count", 0) for r in window), default=0
                ),
                minimum_coverage=min((r.get("coverage", 0) for r in window), default=0),
                start=start.isoformat(),
                end=end.isoformat(),
                complete_days=sum(v is not None for v in actual),
                normal_complete_days=sum(v is not None for v in normal),
                expected_days=len(window),
            )
    return result


def parse_atcf(text, storm_id=None):
    """NHC preliminary BEST records only, deduplicating wind-radius quadrant rows."""
    points = {}
    for line in text.splitlines():
        v = [x.strip() for x in line.split(",")]
        if len(v) < 11 or v[0] != "AL" or v[4] != "BEST":
            continue
        stamp = v[2]
        if len(stamp) != 10:
            raise ValueError("Invalid ATCF timestamp")
        minute = int(v[3] or "0")
        when = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[8:10]}:{minute:02d}:00Z"
        datetime.fromisoformat(when.replace("Z", "+00:00"))

        def coord(value, positive, negative):
            if value[-1] not in (positive, negative):
                raise ValueError("Invalid ATCF coordinate")
            return int(value[:-1]) / 10 * (1 if value[-1] == positive else -1)

        lat, lon = coord(v[6], "N", "S"), coord(v[7], "E", "W")
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError("Invalid storm location")
        sid = storm_id or f"AL{v[1]}{stamp[:4]}"
        if not re.fullmatch(r"AL\d{6}", sid) or sid[2:4] != v[1]:
            raise ValueError("ATCF storm ID does not match its file")
        wind, pressure = int(v[8]), int(v[9])
        points[(sid, when)] = dict(
            id=sid,
            time=when,
            latitude=lat,
            longitude=lon,
            wind_kt=wind if wind > 0 else None,
            pressure_mb=pressure if pressure > 0 else None,
            status=v[10],
            name=v[27] if len(v) > 27 else sid,
            kind="preliminary_best_track",
        )
    if not points:
        raise ValueError("No Atlantic BEST records")
    return sorted(points.values(), key=lambda p: (p["id"], p["time"]))


def storm_context(points, regions):
    for p in points:
        p["regions"] = [
            r["id"]
            for r in regions
            if r["bbox"][0] <= p["longitude"] <= r["bbox"][2]
            and r["bbox"][1] <= p["latitude"] <= r["bbox"][3]
        ]
    return points


def parse_hurdat(text):
    """Post-analysis HURDAT2 Atlantic track, including named storms and depressions."""
    points, sid, name, remaining = [], None, None, 0
    for line in text.splitlines():
        v = [s.strip() for s in line.split(",")]
        if v[0].startswith("AL"):
            if remaining:
                raise ValueError("Truncated HURDAT storm")
            sid, name, remaining = v[0], v[1], int(v[2])
            continue
        if not sid or remaining <= 0 or len(v) < 8:
            raise ValueError("Invalid HURDAT record")
        stamp = v[0]
        when = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{v[1][:2]}:{v[1][2:4]}:00Z"
        datetime.fromisoformat(when.replace("Z", "+00:00"))
        if v[4][-1] not in ("N", "S") or v[5][-1] not in ("E", "W"):
            raise ValueError("Invalid HURDAT hemisphere")
        lat = float(v[4][:-1]) * (1 if v[4][-1] == "N" else -1)
        lon = float(v[5][:-1]) * (1 if v[5][-1] == "E" else -1)
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ValueError("Invalid HURDAT coordinates")
        wind, pressure = int(v[6]), int(v[7])
        points.append(
            dict(
                id=sid,
                name=name,
                time=when,
                latitude=lat,
                longitude=lon,
                wind_kt=wind if wind >= 0 else None,
                pressure_mb=pressure if pressure > 0 else None,
                status=v[3],
                kind="post_analysis_best_track",
            )
        )
        remaining -= 1
    if remaining or not points:
        raise ValueError("Incomplete HURDAT history")
    return points


def validate_snapshot(data):
    dates = [p["date"] for p in data["points"]]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("Duplicate/unsorted daily observations")
    if any(
        (date.fromisoformat(b) - date.fromisoformat(a)).days != 1
        for a, b in zip(dates, dates[1:])
    ):
        raise ValueError("Missing calendar rows; retain missing days as null")
    import math

    for p in data["points"]:
        date.fromisoformat(p["date"])
        for key in (
            "temperature",
            "temperature_normal",
            "temperature_anomaly",
            "hdd",
            "cdd",
            "hdd_normal",
            "cdd_normal",
        ):
            v = p[key]
            if v is not None and (
                not math.isfinite(v) or (key.startswith(("hdd", "cdd")) and v < 0)
            ):
                raise ValueError("Invalid weather observation")
