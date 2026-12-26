"""Low-level Eurostat JSON-stat 2.0 decoding helpers shared across Eurostat adapters."""

import math

from backend.markets.energy.countries import country

API = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/"


def geo_country(code):
    return country({"EL": "GR", "UK": "GB"}.get(code, code))["iso2"]


def categories(payload, dim):
    category = payload["dimension"][dim]["category"]
    index = category["index"]
    codes = index if isinstance(index, list) else sorted(index, key=index.get)
    if len(codes) != payload["size"][payload["id"].index(dim)]:
        raise ValueError("Invalid JSON-stat category size")
    return codes


def cells(payload):
    if payload.get("class") != "dataset" or payload.get("version") != "2.0":
        raise ValueError(
            "Expected complete JSON-stat 2.0 dataset (not async/error response)"
        )
    dims, sizes = payload["id"], payload["size"]
    if len(dims) != len(sizes) or len(set(dims)) != len(dims):
        raise ValueError("Invalid dimensions")
    axes = [categories(payload, d) for d in dims]
    total = math.prod(sizes)
    values, flags = payload.get("value", {}), payload.get("status", {})

    def entries(obj):
        return (
            enumerate(obj)
            if isinstance(obj, list)
            else ((int(k), v) for k, v in obj.items())
        )

    if any(i < 0 or i >= total for obj in (values, flags) for i, _ in entries(obj)):
        raise ValueError("JSON-stat cell outside dimensions")
    # Include flagged missing values, but avoid materializing the entire sparse cube.
    indices = sorted(
        {i for obj in (values, flags) for i, v in entries(obj) if v is not None}
    )

    def get(obj, i):
        return (
            obj[i]
            if isinstance(obj, list) and i < len(obj)
            else obj.get(str(i))
            if isinstance(obj, dict)
            else None
        )

    for index in indices:
        remainder, coordinates = index, {}
        for dim, axis, size in reversed(list(zip(dims, axes, sizes))):
            remainder, offset = divmod(remainder, size)
            coordinates[dim] = axis[offset]
        value = get(values, index)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("Invalid numeric value")
        yield coordinates, value, get(flags, index)
