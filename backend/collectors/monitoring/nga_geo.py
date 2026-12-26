"""Source-described WGS84 warning geometry and reproducible local proximity rules."""

import math
import re
from pyproj import CRS, Geod, Transformer
from shapely.geometry import Point, Polygon, LineString, shape, mapping, box
from shapely.ops import transform
from shapely.affinity import translate
from functools import lru_cache

GEOD = Geod(ellps="WGS84")
DM = re.compile(
    r"(?<![\d.-])(\d{1,2})[-°](\d{2}(?:\.\d+)?)\s*([NS])\s*[,;]?\s*(\d{1,3})[-°](\d{2}(?:\.\d+)?)\s*([EW])\b",
    re.I,
)
DMS = re.compile(
    r"(?<!\d)(\d{1,2})[-°\s](\d{2})[-\u2032\x27\s](\d{2}(?:\.\d+)?)[\u2033\x22]?\s*([NS])\s*[,;]?\s*(\d{1,3})[-°\s](\d{2})[-\u2032\x27\s](\d{2}(?:\.\d+)?)[\u2033\x22]?\s*([EW])\b",
    re.I,
)
DECIMAL = re.compile(
    r"(?<![\d.-])(\d{1,2}\.\d+)\s*([NS])\s*[,;]?\s*(\d{1,3}\.\d+)\s*([EW])\b", re.I
)


def positions(text):
    items = []
    for pattern, kind in [(DMS, "dms"), (DM, "dm"), (DECIMAL, "decimal")]:
        for m in pattern.finditer(text):
            if any(a < m.end() and m.start() < b for _, a, b in items):
                continue
            v = m.groups()
            if kind == "dms":
                d1, m1, s1, ns, d2, m2, s2, ew = v
                if max(float(m1), float(m2), float(s1), float(s2)) >= 60:
                    continue
                lat = int(d1) + float(m1) / 60 + float(s1) / 3600
                lon = int(d2) + float(m2) / 60 + float(s2) / 3600
            elif kind == "dm":
                d1, m1, ns, d2, m2, ew = v
                if max(float(m1), float(m2)) >= 60:
                    continue
                lat = int(d1) + float(m1) / 60
                lon = int(d2) + float(m2) / 60
            else:
                lat, ns, lon, ew = v
                lat = float(lat)
                lon = float(lon)
            if lat > 90 or lon > 180:
                continue
            items.append(
                (
                    [
                        round(lon * (-1 if ew.upper() == "W" else 1), 7),
                        round(lat * (-1 if ns.upper() == "S" else 1), 7),
                    ],
                    m.start(),
                    m.end(),
                )
            )
    return sorted(items, key=lambda x: x[1])


def coordinates(text):
    return list(dict.fromkeys(tuple(p) for p, _, _ in positions(text)))


def unwrap(points):
    result = []
    for x, y in points:
        if result:
            while x - result[-1][0] > 180:
                x -= 360
            while x - result[-1][0] < -180:
                x += 360
        result.append([x, y])
    return result


@lru_cache(maxsize=512)
def metric_projection(center):
    crs = CRS.from_proj4(
        f"+proj=aeqd +lat_0={center[1]} +lon_0={center[0]} +datum=WGS84 +units=m"
    )
    return Transformer.from_crs("EPSG:4326", crs, always_xy=True), Transformer.from_crs(
        crs, "EPSG:4326", always_xy=True
    )


def distance_value(value, unit):
    words = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5, "TEN": 10}
    number = words.get(value.upper())
    if number is None:
        try:
            number = float(value)
        except ValueError:
            return None
    if not math.isfinite(number) or number <= 0 or number > 1000:
        return None
    factor = (
        1000
        if unit.upper().startswith(("KM", "KILOM"))
        else 1
        if unit.upper().startswith(("METER", "METRE"))
        else 1852
    )
    return number * factor


DIST = r"(\d+(?:\.\d+)?|ONE|TWO|THREE|FOUR|FIVE|TEN)\s*(NAUTICAL MILES?|N\.M\.|NM|MILES?|KILOMETERS?|KILOMETRES?|KM|METERS?|METRES?)"


def source_geometry(text, structured=None):
    features = []
    issues = []
    used = set()
    found = positions(text)

    def feature(geometry, method, raw, extra=None):
        if not geometry.is_valid or geometry.is_empty:
            issues.append("invalid_" + method)
            return
        features.append(
            {
                "type": "Feature",
                "geometry": mapping(geometry),
                "properties": {"method": method, "source_text": raw, **(extra or {})},
            }
        )

    markers = list(
        re.finditer(
            r"\b(AREAS?\s+(?:BOUND(?:ED)?|ENCLOSED)\s+BY|AREAS?\s*:|TRACKLINES?\s+JOINING|LINE\s+JOINING)",
            text,
            re.I,
        )
    )
    for i, marker in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        numbered = re.search(r"\n\s*\d+\.\s", text[marker.end() : end])
        if numbered:
            end = marker.end() + numbered.start()
        chunk = text[marker.end() : end]
        groups = re.split(r"(?:^|\n)\s*[A-Z]{1,3}\.\s*", chunk)
        prefix = text[max(0, marker.start() - 130) : marker.start()]
        width = re.search(r"WITHIN\s+" + DIST + r"\s+OF\s*$", prefix, re.I)
        for group in groups:
            pts = positions(group)
            if not pts:
                continue
            coords = unwrap([p for p, _, _ in pts])
            is_area = not re.search(r"TRACKLINE|LINE\s+JOINING", marker.group(0), re.I)
            if is_area and len(coords) >= 3:
                poly = Polygon(coords)
                feature(poly, "source_explicit_polygon", marker.group(0) + " " + group)
            elif not is_area and len(coords) >= 2:
                line = LineString(coords)
                feature(line, "source_explicit_track", marker.group(0) + " " + group)
                if width:
                    metres = distance_value(*width.groups())
                    if metres:
                        center = line.centroid.coords[0]
                        forward, reverse = metric_projection(tuple(center))
                        buffered = transform(
                            reverse.transform,
                            transform(forward.transform, line).buffer(
                                metres, quad_segs=16
                            ),
                        )
                        feature(
                            buffered,
                            "source_track_corridor",
                            width.group(0) + " " + group,
                            {
                                "radius_m": metres,
                                "distance_unit_basis": "maritime_mile_assumed_nautical"
                                if width.group(2).upper().startswith("MILE")
                                else "explicit_source_unit",
                            },
                        )
    # Radius applies only to a nearby coordinate following an explicit radius phrase.
    for m in re.finditer(
        r"(?:WITHIN\s+)?"
        + DIST
        + r"\s+(?:RADIUS\s+(?:OF|FROM|CENTERED (?:ON|AT))|OF)\s*",
        text,
        re.I,
    ):
        following = [(p, a, b) for p, a, b in found if m.end() <= a < m.end() + 90]
        if not following:
            continue
        center, a, b = following[0]
        if re.search(r"TRACKLINE|JOINING", text[m.end() : a], re.I):
            continue
        metres = distance_value(*m.groups())
        if metres is None:
            continue
        ring = [
            GEOD.fwd(center[0], center[1], bearing, metres)[:2]
            for bearing in range(0, 360, 5)
        ]
        feature(
            Polygon(unwrap(ring)),
            "source_explicit_radius",
            text[m.start() : b],
            {
                "radius_m": metres,
                "center": center,
                "distance_unit_basis": "maritime_mile_assumed_nautical"
                if m.group(2).upper().startswith("MILE")
                else "explicit_source_unit",
            },
        )
    # Positions remain facts even when a polygon is invalid or wording is ambiguous.
    for p, _, _ in found:
        if tuple(p) not in used:
            feature(Point(p), "source_position", str(p))
            used.add(tuple(p))
    if structured is not None and tuple(structured) not in used:
        feature(Point(structured), "source_structured_position", str(structured))
    return {"type": "FeatureCollection", "features": features}, issues


def shifted_geometry(geometry, center_lon):
    """Shift the whole unwrapped feature; never draw a dateline track across Greenwich."""
    return translate(
        geometry, xoff=360 * round((center_lon - geometry.centroid.x) / 360)
    )


def region_geometry(region):
    area = shape(region["geometry"]) if region.get("geometry") else box(*region["bbox"])
    for excluded in region.get("excluded_bboxes", []):
        area = area.difference(box(*excluded))
    return area


def geometry_matches(collection, region):
    area = region_geometry(region)
    center = area.centroid.x
    methods = []
    for f in collection["features"]:
        geometry = shifted_geometry(shape(f["geometry"]), center)
        if geometry.intersects(area):
            # Difference includes its cut boundary; enforce excluded boxes separately.
            if any(box(*e).covers(geometry) for e in region.get("excluded_bboxes", [])):
                continue
            method = f["properties"]["method"]
            if method not in methods:
                methods.append(method)
    return methods


def proximity(collection, assets, threshold_nm=10):
    matches = []
    features = [
        (geometry, geometry.centroid.x, geometry.bounds, f["properties"]["method"])
        for f in collection["features"]
        for geometry in [shape(f["geometry"])]
    ]
    for asset in assets:
        target = shape(asset["geometry"])
        center = target.centroid.coords[0]
        target_metric = None
        distances = []
        methods = []
        for geometry, centroid_x, (minx, miny, maxx, maxy), method in features:
            # Same shift as shifted_geometry; disjoint bounds cannot intersect the window.
            xoff = 360 * round((center[0] - centroid_x) / 360)
            if (
                minx + xoff > center[0] + 3
                or maxx + xoff < center[0] - 3
                or miny > center[1] + 3
                or maxy < center[1] - 3
            ):
                continue
            if xoff:
                geometry = translate(geometry, xoff=xoff)
            # A local coarse window avoids projecting antipodal world-scale hazards.
            if not geometry.intersects(
                box(center[0] - 3, center[1] - 3, center[0] + 3, center[1] + 3)
            ):
                continue
            if target_metric is None:
                forward, _ = metric_projection(tuple(center))
                target_metric = transform(forward.transform, target)
            projected = transform(forward.transform, geometry)
            if projected.is_empty or not projected.is_valid:
                continue
            distance = target_metric.distance(projected)
            if math.isfinite(distance):
                distances.append(distance)
                methods.append(method)
        if not distances:
            continue
        metres = min(distances)
        if metres <= threshold_nm * 1852:
            matches.append(
                {
                    "id": asset["id"],
                    "name": asset["name"],
                    "kind": asset.get("kind", "infrastructure"),
                    "distance_nm": round(metres / 1852, 3),
                    "relation": "intersects_geometry"
                    if metres < 0.01
                    else "within_screening_distance",
                    "threshold_nm": threshold_nm,
                    "method": "WGS84_local_azimuthal_equidistant_geometry_distance",
                    "geometry_accuracy": asset.get(
                        "geometry_method", "source geometry"
                    ),
                    "references": asset.get("references", []),
                    "warning_geometry_methods": sorted(set(methods)),
                    "market_impact": "not_established",
                }
            )
    return matches
