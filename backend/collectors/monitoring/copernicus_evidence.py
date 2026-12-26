"""Spatial and artifact path validation for Copernicus evidence."""

import math

from shapely.geometry import shape


def polygon(value):
    geom = shape(value)
    if (
        geom.geom_type not in ("Polygon", "MultiPolygon")
        or geom.is_empty
        or not geom.is_valid
    ):
        raise ValueError("Expected a valid nonempty polygon")
    if not all(math.isfinite(v) for v in geom.bounds):
        raise ValueError("Nonfinite geometry")
    x0, y0, x1, y1 = geom.bounds
    if not (-180 <= x0 < x1 <= 180 and -85 <= y0 < y1 <= 85) or x1 - x0 > 180:
        raise ValueError(
            "Unsupported WGS84 geometry (polar/dateline polygons excluded)"
        )
    return geom


def checked_path(root, relative, base):
    path = (root / relative).resolve()
    if not path.is_relative_to((root / base).resolve()):
        raise ValueError("Unsafe Copernicus artifact path")
    return path
