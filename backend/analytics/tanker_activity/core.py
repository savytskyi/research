"""Deterministic replay over immutable received AIS evidence.

AIS tanker codes identify generic self-reported tankers, never crude cargo.
Committed transactions in the storage layer's physical database preserve raw messages (tables raw, reception,
sanctions; storage/schema/physical/tanker_activity); snapshots preserve event revisions.
"""

import hashlib
import json
import math
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from backend.storage.path_io import storage_root

METHOD = "ais_activity_v1"


def stamp(value):
    text = str(value).strip().replace("Z", "+00:00")
    if text.endswith(" UTC"):
        text = text[:-4].rstrip()
        if not re.search(r"[+-]\d{2}:?\d{2}$", text):
            text += "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("UTC offset required")
    return dt.astimezone(timezone.utc)


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def digest(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


DATASET = "tanker_activity"  # storage route -> physical database (config/storage.json)


class Evidence:
    """The AIS evidence tables (raw, reception, sanctions) of one application root, in the storage database the
    'tanker_activity' route names (physical.duckdb). Holds no connection: ``read()`` and ``write()`` open one
    short-lived read or transaction each (docs/storage.md), so a long-running stream never locks the database.

    ``schema`` names a DuckDB schema of that database holding another, separate copy of these tables (Russian
    seaborne: schema ``russian_seaborne``). Every connection handed out then has ``search_path`` set to that schema
    alone, so unqualified table names resolve there and never fall back to ``main``; the previous search_path is
    restored on exit, so a joined outer connection is left as it was. ``schema=None`` (tanker activity) scopes to
    ``main`` the same way, so a tanker-activity write joined inside a Russian seaborne one still reaches ``main``."""

    def __init__(self, root, schema=None, dataset=DATASET):
        import backend.storage as storage

        if schema is not None and not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
            raise ValueError(f"invalid schema name {schema!r}")
        self.root = Path(root)
        self.schema = schema
        self.storage = storage.for_root(self.root)
        self.name = self.storage.route(dataset)

    def read(self):
        return self._scoped(self.storage.read(self.name))

    def write(self, priority="normal", heavy=False):
        return self._scoped(
            self.storage.write(self.name, priority=priority, heavy=heavy)
        )

    @contextmanager
    def _scoped(self, opened):
        with opened as con:
            previous = con.execute("SELECT current_setting('search_path')").fetchall()[
                0
            ][0]
            con.execute(f"SET search_path = '{self.schema or 'main'}'")
            failed = False
            try:
                yield con
            except BaseException:
                failed = True
                raise
            finally:
                try:
                    con.execute(
                        f"SET search_path = '{previous}'"
                        if previous
                        else "RESET search_path"
                    )
                except Exception:
                    # An aborted transaction refuses SET; the exception already propagating rolls it back and the
                    # owner of the connection closes it. Never mask that exception.
                    if not failed:
                        raise

    def rows(self, sql, params=()):
        """[dict] of every row of one read."""
        with self.read() as con:
            return rows(con, sql, params)

    def close(self):
        pass  # nothing is held between operations


def rows(con, sql, params=()):
    cursor = con.execute(sql, list(params))
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, r)) for r in cursor.fetchall()]


# Legacy evidence files of other collectors that reuse this code, and the DuckDB schema now holding each one's tables.
LEGACY_SCHEMAS = {
    "russian_seaborne": "russian_seaborne"
}  # data/raw/russian_seaborne/evidence.sqlite


def database(path):
    """Evidence handle of the application root of ``path`` (a root directory or the legacy
    ``<root>/data/raw/tanker_activity/evidence.sqlite``; see ``storage_root``). The legacy Russian seaborne file
    ``<root>/data/raw/russian_seaborne/evidence.sqlite`` (e.g. ``stream.py --database``) names that collector's
    separate tables (schema russian_seaborne, see russian_seaborne/evidence.py), never tanker activity's."""
    legacy = Path(path)
    schema = (
        LEGACY_SCHEMAS.get(legacy.parent.name) if legacy.suffix == ".sqlite" else None
    )
    if schema:
        return Evidence(storage_root(path), schema=schema, dataset=legacy.parent.name)
    return Evidence(storage_root(path))


def permission(config, source):
    rule = config["source_permissions"].get(source, {})
    private_use = (
        rule.get("use_basis") == "user_authorized_private_research"
        and rule.get("internal_use_authorized") is True
    )
    if not all(
        rule.get(k) for k in ("enabled", "storage_allowed", "rights_reference")
    ) or not (private_use or rule.get("redistribution_allowed")):
        raise ValueError(
            f"{source}: storage and applicable use scope are not documented/enabled"
        )
    return rule


def store(db, payload, source, received_at, rights):
    at = stamp(received_at).isoformat()
    rid = digest({"source": source, "payload": payload})
    with db.write() as con:
        con.execute(
            "INSERT OR IGNORE INTO raw VALUES (?,?,?,?,?)",
            [rid, source, at, json.dumps(payload, allow_nan=False), json.dumps(rights)],
        )
    return rid


def number(value, low, high):
    try:
        n = float(value)
        return n if math.isfinite(n) and low <= n <= high else None
    except (ValueError, TypeError):
        return None


def imo_number(value):
    text = re.sub(r"^IMO\s*", "", str(value or "").strip(), flags=re.I)
    return (
        text
        if re.fullmatch(r"\d{7}", text)
        and sum(int(c) * (7 - i) for i, c in enumerate(text[:6])) % 10 == int(text[-1])
        else None
    )


def normalize(payload, source, received_at, rid):
    """Return static or position report. Never use cached metadata as a new fix."""
    if "MessageType" in payload:
        kind = payload["MessageType"]
        if kind not in (
            "PositionReport",
            "StandardClassBPositionReport",
            "ExtendedClassBPositionReport",
            "ShipStaticData",
        ):
            raise ValueError("unsupported message type")
        p = payload["Message"][kind]
        if p.get("Valid") is False:
            raise ValueError("invalid AIS message")
        meta = payload.get("MetaData", {})
        at = meta.get("time_utc")
        mmsi = str(p.get("UserID") or meta.get("MMSI") or "")
        lat, lon = p.get("Latitude"), p.get("Longitude")
        data = {
            "imo": p.get("ImoNumber"),
            "ship_type": p.get("Type"),
            "name": p.get("Name"),
            "draught_m": p.get("MaximumStaticDraught"),
            "speed": p.get("Sog"),
            "heading": p.get("TrueHeading"),
            "course": p.get("Cog"),
            "navigation_status": p.get("NavigationalStatus"),
        }
        static = kind == "ShipStaticData"
        destination = p.get("Destination")
    else:
        # Modern MarineCadastre CSV, Danish CSV, or documented normalized JSONL.
        p = payload
        at = p.get("timestamp") or p.get("BaseDateTime") or p.get("# Timestamp")
        if (
            source in ("noaa", "dma")
            and at
            and not re.search(r"(Z|[+-]\d\d:\d\d)$", at)
        ):
            if source == "dma":
                at = datetime.strptime(at, "%d/%m/%Y %H:%M:%S").isoformat()
            at += "+00:00"  # Both archive dictionaries explicitly use UTC.
        mmsi = str(p.get("mmsi") or p.get("MMSI") or "")
        lat, lon = (
            p.get("latitude", p.get("LAT", p.get("Latitude"))),
            p.get("longitude", p.get("LON", p.get("Longitude"))),
        )
        data = {
            "imo": p.get("imo", p.get("IMO")),
            "ship_type": p.get("ship_type", p.get("VesselType", p.get("Ship type"))),
            "name": p.get("name", p.get("VesselName", p.get("Name"))),
            "draught_m": p.get("draught_m", p.get("Draft", p.get("Draught"))),
            "speed": p.get("speed", p.get("SOG")),
            "heading": p.get("heading", p.get("Heading")),
            "course": p.get("course", p.get("COG")),
            "navigation_status": p.get(
                "navigation_status", p.get("Status", p.get("Navigational status"))
            ),
        }
        static = p.get("kind") == "static"
        destination = p.get("destination", p.get("Destination"))
    if not re.fullmatch(r"[2-7]\d{8}", mmsi):
        raise ValueError("missing/invalid vessel MMSI")
    observed = stamp(at).isoformat()
    if stamp(observed) > stamp(received_at):
        raise ValueError("observation occurs after reception")
    raw_type = data["ship_type"]
    code = number(raw_type, 0, 99)
    # Text labels only come from the documented Danish ship-type column.
    integer_code = code is not None and code.is_integer()
    # ITU-R M.1371-6 Table 51 reserves 87/88; do not promote them to tankers.
    tanker = integer_code and (80 <= code <= 86 or code == 89)
    if source == "dma" and str(raw_type).lower() == "tanker":
        tanker = True
    other = integer_code and (20 <= code <= 79 or 90 <= code <= 94 or code == 99)
    classification = "tanker" if tanker else "other" if other else "unknown"
    result = dict(
        id=rid,
        source=source,
        timestamp=observed,
        received_at=received_at,
        mmsi=mmsi,
        imo=imo_number(data["imo"]),
        raw_imo=data["imo"],
        name=data["name"] or "",
        ship_type=raw_type,
        classification=classification,
        classification_basis="AIS self-report"
        if classification != "unknown"
        else "unresolved",
        draught_m=number(data["draught_m"], 0.1, 25.4),
        speed=number(data["speed"], 0, 102.2),
        heading=number(data["heading"], 0, 359),
        course=number(data["course"], 0, 359.9),
        navigation_status=data["navigation_status"],
        kind="static" if static else "position",
    )
    result["identity_conflict"] = (
        data["imo"] not in (None, "", 0, "0") and result["imo"] is None
    )
    if source == "digitraffic" and classification != "unknown":
        result["classification_basis"] = (
            "Digitraffic-modified AIS type group; original cargo subcode unavailable"
        )
    result.update(
        destination=str(destination or "").strip(" @") or None,
        destination_timestamp=observed if destination else None,
        destination_basis="AIS self-reported intended destination; not confirmed discharge",
        source_url=payload.get("source_url"),
        raw_response_sha256=payload.get("raw_response_sha256"),
    )
    if not static:
        result.update(latitude=number(lat, -90, 90), longitude=number(lon, -180, 180))
        if result["latitude"] is None or result["longitude"] is None:
            raise ValueError("missing/invalid position")
    return result


def inside(point, geometry):
    """Polygon with holes; boundary included. EPSG:4326, lon/lat."""
    x, y = point

    def ring(vertices):
        hit = False
        for (ax, ay), (bx, by) in zip(vertices, vertices[1:]):
            cross = (x - ax) * (by - ay) - (y - ay) * (bx - ax)
            if (
                abs(cross) < 1e-10
                and min(ax, bx) <= x <= max(ax, bx)
                and min(ay, by) <= y <= max(ay, by)
            ):
                return True
            if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
                hit = not hit
        return hit

    return ring(geometry["coordinates"][0]) and not any(
        ring(r) for r in geometry["coordinates"][1:]
    )


def distance_km(a, b):
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 12742 * math.asin(min(1, math.sqrt(h)))


def proximity(point, geometry):
    """Local equirectangular distance to polygon segments; research proximity."""
    if inside(point, geometry):
        return 0.0
    x, y = point
    scale = math.cos(math.radians(y))
    distances = []
    for ring in geometry["coordinates"]:
        for a, b in zip(ring, ring[1:]):
            ax, ay = (a[0] - x) * scale, a[1] - y
            bx, by = (b[0] - x) * scale, b[1] - y
            dx, dy = bx - ax, by - ay
            fraction = (
                max(0, min(1, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
                if dx or dy
                else 0
            )
            distances.append(
                math.hypot(ax + fraction * dx, ay + fraction * dy) * 111.195
            )
    return round(min(distances), 3)


def load_config(root, path=None):
    config_dir = root / "config"
    config_path = Path(path or config_dir / "tanker_activity.json")
    cfg = json.loads(config_path.read_text())
    permission_path = config_dir / "aisstream_permissions.json"
    if (
        config_path
        in (config_dir / "tanker_activity.json", config_dir / "russian_seaborne.json")
        and permission_path.is_file()
    ):
        cfg["source_permissions"]["aisstream"] = json.loads(permission_path.read_text())
    if cfg["methodology_id"] != METHOD or not cfg["experimental"]:
        raise ValueError("unsupported methodology")
    if "zone_snapshots" not in cfg:
        zones = json.loads((root / cfg["zones_file"]).read_text())["zones"]
        cfg["zone_snapshots"] = {
            z["id"]: z
            for z in zones
            if any(
                z["id"] in (r["terminal_zone"], r["anchorage_zone"])
                for r in cfg["regions"]
            )
        }
    for r in cfg["regions"]:
        if (
            r["bounding_box"][0][0] >= r["bounding_box"][1][0]
            or r["bounding_box"][0][1] >= r["bounding_box"][1][1]
        ):
            raise ValueError(
                "bounding_box must be southwest/northeast latitude,longitude"
            )
        for key in ("terminal_zone", "anchorage_zone"):
            z = cfg["zone_snapshots"][r[key]]
            if z["geometry"]["type"] != "Polygon":
                raise ValueError("only Polygon zones supported")
    for k in (
        "max_gap_seconds",
        "minimum_dwell_seconds",
        "static_max_age_seconds",
        "draught_max_age_seconds",
        "presence_max_age_seconds",
    ):
        if cfg[k] <= 0:
            raise ValueError(f"{k} must be positive")
    return cfg


def replay(raw_rows, config, as_of):
    """As-of filters availability AND observation time before any identity join."""
    cutoff = stamp(as_of)
    normalized, rejected = [], []
    for raw in raw_rows:
        if stamp(raw["received_at"]) > cutoff:
            continue
        try:
            row = normalize(
                json.loads(raw["payload"]), raw["source"], raw["received_at"], raw["id"]
            )
            if stamp(row["timestamp"]) <= cutoff:
                normalized.append(row)
        except (ValueError, KeyError, TypeError) as exc:
            rejected.append({"raw_id": raw["id"], "reason": str(exc)})
    normalized.sort(key=lambda x: (x["timestamp"], x["kind"] != "static", x["id"]))
    # Equal-time reports must not acquire an arbitrary identity/type/destination
    # solely from content-hash sort order. Preserve evidence but fail closed.
    simultaneous = {}
    for row in normalized:
        simultaneous.setdefault(
            (row["source"], row["mmsi"], row["timestamp"], row["kind"]), []
        ).append(row)
    for group in simultaneous.values():
        imos = {r["imo"] for r in group if r["imo"]}
        types = {r["classification"] for r in group}
        destinations = {r["destination"] for r in group if r["destination"]}
        for row in group:
            if len(imos) > 1:
                row["identity_conflict"] = True
            if len(types) > 1 or len(imos) > 1:
                row["classification"] = "unknown"
                row["classification_basis"] = "conflicting simultaneous AIS reports"
            if len(destinations) > 1:
                row["destination"] = None
                row["destination_timestamp"] = None
    statics, tracks, draught_events, draught_reports = {}, {}, [], {}
    for row in normalized:
        key = (row["source"], row["mmsi"])
        previous = statics.get(key)
        age = (
            (stamp(row["timestamp"]) - stamp(previous["timestamp"])).total_seconds()
            if previous
            else math.inf
        )
        prior_draught = draught_reports.get(key)
        if row["draught_m"] is not None and row["imo"]:
            elapsed = (
                (
                    stamp(row["timestamp"]) - stamp(prior_draught["timestamp"])
                ).total_seconds()
                if prior_draught
                else math.inf
            )
            if (
                prior_draught
                and 0 < elapsed <= config["static_max_age_seconds"]
                and row["imo"] == prior_draught["imo"]
                and row["draught_m"] != prior_draught["draught_m"]
            ):
                draught_events.append(
                    {
                        "type": "experimental_draught_change",
                        "timestamp": row["timestamp"],
                        "previous_timestamp": prior_draught["timestamp"],
                        "source": row["source"],
                        "mmsi": row["mmsi"],
                        "imo": row["imo"],
                        "change_m": round(
                            row["draught_m"] - prior_draught["draught_m"], 2
                        ),
                        "evidence": [prior_draught["id"], row["id"]],
                        "cargo_volume": None,
                    }
                )
            draught_reports[key] = row.copy()
        if row["kind"] == "static":
            statics[key] = row
            continue
        if previous and age <= config["static_max_age_seconds"]:
            # An explicitly different IMO breaks identity carry-forward.
            if (
                not row["identity_conflict"]
                and not previous["identity_conflict"]
                and (
                    not row["imo"]
                    or not previous["imo"]
                    or row["imo"] == previous["imo"]
                )
            ):
                row["identity_evidence"] = previous["id"]
                for field in ("imo", "name", "ship_type"):
                    if not row[field]:
                        row[field] = previous[field]
                if not row["destination"]:
                    row["destination"] = previous["destination"]
                    row["destination_timestamp"] = previous["destination_timestamp"]
                if row["classification"] == "unknown":
                    row["classification"] = previous["classification"]
                    row["classification_basis"] = previous["classification_basis"]
                elif previous["classification_basis"].startswith("conflicting") or (
                    previous["classification"] != "unknown"
                    and row["classification"] != previous["classification"]
                ):
                    row["classification"] = "unknown"
                    row["classification_basis"] = "conflicting AIS reports"
                if (
                    row["draught_m"] is None
                    and age <= config["draught_max_age_seconds"]
                ):
                    row["draught_m"] = previous["draught_m"]
        tracks.setdefault(key, []).append(row)
    events, positions, visits = [], [], []
    for region in config["regions"]:
        terminal = config["zone_snapshots"][region["terminal_zone"]]["geometry"]
        anchorage = config["zone_snapshots"][region["anchorage_zone"]]["geometry"]
        for key, track in tracks.items():
            (south, west), (north, east) = region["bounding_box"]
            track = [
                p
                for p in track
                if south <= p["latitude"] <= north and west <= p["longitude"] <= east
            ]
            if not track:
                continue
            # Conflicting fixes at a timestamp are retained but break continuity.
            times = {}
            for p in track:
                times.setdefault(p["timestamp"], set()).add(
                    (p["latitude"], p["longitude"])
                )
            runs = []
            for original in track:
                p = dict(original, region_id=region["id"])
                point = p["longitude"], p["latitude"]
                p["terminal_distance_km"] = proximity(point, terminal)
                p["anchorage_distance_km"] = proximity(point, anchorage)
                # Terminal wins overlap; explicit berth speed required for visits.
                p["zone"] = (
                    "terminal"
                    if inside(point, terminal)
                    else "anchorage"
                    if inside(point, anchorage)
                    else "outside"
                )
                p["conflicting_fix"] = len(times[p["timestamp"]]) > 1
                positions.append(p)
                if runs:
                    prior = runs[-1]["points"][-1]
                    seconds = (
                        stamp(p["timestamp"]) - stamp(prior["timestamp"])
                    ).total_seconds()
                    gap = seconds > config["max_gap_seconds"]
                    identity_break = (
                        p["imo"] and prior["imo"] and p["imo"] != prior["imo"]
                    )
                    implausible = (
                        seconds > 0
                        and distance_km((prior["longitude"], prior["latitude"]), point)
                        / seconds
                        * 3600
                        / 1.852
                        > 60
                    )
                    broken = (
                        gap
                        or identity_break
                        or implausible
                        or p["conflicting_fix"]
                        or prior["conflicting_fix"]
                        or p["identity_conflict"]
                        or prior["identity_conflict"]
                    )
                    if gap:
                        events.append(
                            {
                                "type": "reception_gap",
                                "region_id": region["id"],
                                "mmsi": p["mmsi"],
                                "timestamp": p["timestamp"],
                                "start": prior["timestamp"],
                                "seconds": seconds,
                                "evidence": [prior["id"], p["id"]],
                                "meaning": "Missing reception; not proof AIS was disabled.",
                            }
                        )
                else:
                    broken = True
                if not runs or broken or runs[-1]["zone"] != p["zone"]:
                    runs.append(
                        {"zone": p["zone"], "points": [p], "broken_before": broken}
                    )
                elif p["timestamp"] != runs[-1]["points"][-1]["timestamp"]:
                    runs[-1]["points"].append(p)
            for i, run in enumerate(runs):
                pts = run["points"]
                first, last = pts[0], pts[-1]
                dwell = (
                    stamp(last["timestamp"]) - stamp(first["timestamp"])
                ).total_seconds()
                if (
                    run["zone"] == "outside"
                    or len(pts) < 2
                    or dwell < config["minimum_dwell_seconds"]
                ):
                    continue
                if any(
                    p["classification"] != "tanker"
                    or p["conflicting_fix"]
                    or p["identity_conflict"]
                    for p in pts
                ):
                    continue
                if run["zone"] == "terminal" and any(
                    p["speed"] is None
                    or p["speed"] > config["maximum_berth_speed_knots"]
                    for p in pts
                ):
                    continue
                before = runs[i - 1] if i else None
                after = runs[i + 1] if i + 1 < len(runs) else None
                arrival = bool(
                    before
                    and before["zone"] != run["zone"]
                    and not run["broken_before"]
                    and len(before["points"]) >= 2
                )
                departure = bool(
                    after
                    and after["zone"] != run["zone"]
                    and not after["broken_before"]
                    and len(after["points"]) >= 2
                )
                visit = {
                    "region_id": region["id"],
                    "mmsi": first["mmsi"],
                    "imo": first["imo"],
                    "zone": run["zone"],
                    "first_observed": first["timestamp"],
                    "last_observed": last["timestamp"],
                    "observed_dwell_hours": round(dwell / 3600, 4),
                    "dwell_kind": "observed_span_lower_bound",
                    "left_censored": not arrival,
                    "right_censored": not departure,
                    "classification": "generic AIS-reported tanker",
                    "evidence": [p["id"] for p in pts],
                }
                visits.append(visit)
                for confirmed, kind, edge, neighbor in (
                    (arrival, "arrival", first, before),
                    (departure, "departure", last, after),
                ):
                    if confirmed:
                        adjacent = (
                            neighbor["points"][-1]
                            if kind == "arrival"
                            else neighbor["points"][0]
                        )
                        events.append(
                            {
                                "type": "tanker_" + kind,
                                "region_id": region["id"],
                                "zone": run["zone"],
                                "mmsi": edge["mmsi"],
                                "imo": edge["imo"],
                                "timestamp": edge["timestamp"],
                                "time_bracket": sorted(
                                    [edge["timestamp"], adjacent["timestamp"]]
                                ),
                                "confidence": "observed_geofence_transition",
                                "terminal_call_verified": False,
                                "evidence": [adjacent["id"]] + visit["evidence"],
                            }
                        )
    # A deviation is relative to a dated, analyst-supplied expected corridor only.
    for p in positions:
        for corridor in config.get("route_corridors", []):
            if (
                not p["conflicting_fix"]
                and not p["identity_conflict"]
                and p["mmsi"] == corridor["mmsi"]
                and stamp(corridor["start"])
                <= stamp(p["timestamp"])
                <= stamp(corridor["end"])
                and not inside((p["longitude"], p["latitude"]), corridor["geometry"])
            ):
                events.append(
                    {
                        "type": "experimental_route_deviation",
                        "region_id": p["region_id"],
                        "mmsi": p["mmsi"],
                        "timestamp": p["timestamp"],
                        "corridor_id": corridor["id"],
                        "evidence": [p["id"]],
                        "reference": corridor["reference"],
                    }
                )
    # Only draught changes with an in-region positional fix in the time interval.
    for e in draught_events:
        matches = [
            p
            for p in positions
            if p["source"] == e["source"]
            and p["mmsi"] == e["mmsi"]
            and p["imo"] == e["imo"]
            and p["classification"] == "tanker"
            and not p["conflicting_fix"]
            and not p["identity_conflict"]
            and p["zone"] != "outside"
            and 0
            <= (stamp(e["timestamp"]) - stamp(p["timestamp"])).total_seconds()
            <= config["max_gap_seconds"]
        ]
        for region_id in sorted({p["region_id"] for p in matches}):
            events.append(dict(e, region_id=region_id))
    for e in events:
        e["event_id"] = digest({"method": METHOD, "config": digest(config), "event": e})
    regions = []
    for region in config["regions"]:
        pp = [
            p
            for p in positions
            if p["region_id"] == region["id"] and p["zone"] != "outside"
        ]
        latest = {}
        for p in positions:
            if p["region_id"] == region["id"]:
                latest[(p["source"], p["mmsi"])] = p
        seen = {p["mmsi"] for p in pp}
        classified = {p["mmsi"] for p in pp if p["classification"] != "unknown"}
        tankers = {p["mmsi"] for p in pp if p["classification"] == "tanker"}
        recent = [
            p
            for p in latest.values()
            if (cutoff - stamp(p["timestamp"])).total_seconds()
            <= config["presence_max_age_seconds"]
            and p["zone"] != "outside"
            and not p["conflicting_fix"]
        ]
        open_gaps = [
            p
            for p in latest.values()
            if p["zone"] != "outside"
            and (cutoff - stamp(p["timestamp"])).total_seconds()
            > config["max_gap_seconds"]
        ]
        ee = [e for e in events if e["region_id"] == region["id"]]
        regions.append(
            dict(
                region,
                observation_count=len(pp),
                observed_vessels=len(seen),
                tanker_vessels=len(tankers),
                classification_fraction=len(classified) / len(seen) if seen else None,
                tanker_classification_fraction=len(tankers) / len(seen)
                if seen
                else None,
                tanker_presence=len(
                    {p["mmsi"] for p in recent if p["classification"] == "tanker"}
                )
                if recent
                else None,
                latest_observation=max((p["timestamp"] for p in pp), default=None),
                freshness="recent_reception"
                if recent
                else "stale"
                if pp
                else "no_observations",
                terminal_arrivals=sum(
                    e["type"] == "tanker_arrival" and e["zone"] == "terminal"
                    for e in ee
                )
                if pp
                else None,
                terminal_departures=sum(
                    e["type"] == "tanker_departure" and e["zone"] == "terminal"
                    for e in ee
                )
                if pp
                else None,
                reception_gaps=sum(e["type"] == "reception_gap" for e in ee),
                open_reception_gap_vessels=len({p["mmsi"] for p in open_gaps}),
                reception_completeness=None,
                absence_means_zero=False,
            )
        )
    return {
        "methodology_id": METHOD,
        "experimental": True,
        "as_of": cutoff.isoformat(),
        "config_sha256": digest(config),
        "rule_parameters": config,
        "regions": regions,
        "events": sorted(events, key=lambda e: (e["timestamp"], e["event_id"])),
        "visits": visits,
        "positions": positions,
        "rejected": rejected,
        "raw_count": len(normalized) + len(rejected),
        "route_deviations_status": "configured"
        if config.get("route_corridors")
        else "unavailable_no_expected_routes",
        "limitations": [
            "Experimental estimates from observed vessel activity.",
            "Generic AIS-reported tankers are not verified crude tankers. No barrels or cargo volume inferred.",
            "Confirmed means sampled geofence transition; terminal calls need independent confirmation.",
            "Draught changes are unvalidated self-reports, not confirmed loading/discharge.",
            "Sparse reception cannot establish zero activity, AIS disabling, or complete arrival counts.",
            "Approximate north terminal geography excludes south terminal; no pipeline-operation inference.",
        ],
    }


def validate_movements(result, references, tolerance_seconds=1800):
    """One-to-one comparison to externally confirmed, evidenced movements."""
    predicted = [
        e
        for e in result["events"]
        if e["type"] in ("tanker_arrival", "tanker_departure")
    ]
    used, checks = set(), []
    for ref in references:
        if (
            not ref.get("confirmed")
            or not ref.get("evidence_url")
            or not ref.get("reference_id")
            or not ref.get("confirmed_at")
        ):
            raise ValueError(
                "movement reference must be confirmed and have evidence_url/reference_id/confirmed_at"
            )
        if stamp(ref["timestamp"]) > stamp(result["as_of"]) or stamp(
            ref["confirmed_at"]
        ) > stamp(result["as_of"]):
            continue
        candidates = [
            (abs((stamp(e["timestamp"]) - stamp(ref["timestamp"])).total_seconds()), i)
            for i, e in enumerate(predicted)
            if i not in used
            and e["region_id"] == ref["region_id"]
            and e["zone"] == ref["zone"]
            and e["type"] == ref["type"]
            and (
                (imo_number(ref.get("imo")) and e["imo"] == imo_number(ref["imo"]))
                or (not ref.get("imo") and e["mmsi"] == ref.get("mmsi"))
            )
        ]
        best = min(candidates, default=(math.inf, None))
        matched = best[0] <= tolerance_seconds
        if matched:
            used.add(best[1])
        checks.append(
            {
                "reference_id": ref["reference_id"],
                "matched": matched,
                "error_seconds": best[0] if matched else None,
                "event_id": predicted[best[1]]["event_id"] if matched else None,
                "evidence_url": ref["evidence_url"],
            }
        )
    return {
        "status": "sample_comparison"
        if checks
        else "unvalidated_no_confirmed_reference_movements",
        "reference_count": len(checks),
        "matched": len(used),
        "unmatched_predictions": len(predicted) - len(used),
        "recall": len(used) / len(checks) if checks else None,
        "checks": checks,
        "note": "Unmatched predictions are not necessarily false positives; reference sample may be incomplete. GFW shares AIS inputs and is not independent ground truth.",
    }
