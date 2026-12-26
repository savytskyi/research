"""Bridge snapshots into the existing revision-aware energy catalog."""

import calendar
import json
import math
from backend.collectors.official_production.validate import validate_payload

ADAPTER_VERSION = 3


def load(content):
    from backend.markets.energy.models import Series, Observation
    from backend.markets.energy.units import convert

    data = json.loads(content)
    validate_payload(data)
    for row in data["series"]:
        area = row["area"]
        key = row["source_series_id"].split("/")[1]
        component = (
            row["source"] == "Statistics Canada"
            and row["metric"] == "production"
            and key not in ("Crude oil production", "Condensate")
        )
        scope = (
            ("official_component:" + key if component else "national")
            if area == "national"
            else "official:" + area
        )
        if component and area != "national":
            scope = "official_component:" + key + ":" + area
        # Export scopes retain destination/product boundaries.
        if row["source"] == "DESNZ" and row["metric"] == "exports":
            scope = "desnz_crude_ngl_exports:" + area
        if row["source"] == "DESNZ" and row["product"] == "ngl":
            scope = "desnz_ngl_including_onshore_condensates"
        destination = None
        if row["source"] == "Statistics Canada" and row["metric"] == "exports":
            if key == "Export to the United States":
                destination = "US"
            elif key == "Export to other countries":
                scope = "official_exports_excluding_us:" + area
        definition = Series(
            row["source"],
            row["source_series_id"],
            row["country"],
            "oil",
            row["product"],
            row["metric"],
            "monthly",
            row["unit"],
            row["title"] + " · " + area,
            scope=scope,
            destination_country=destination,
            facility=area if area.startswith("field:") else None,
            stale_after_days=150,
            priority=30,
            metadata={
                "adapter_version": ADAPTER_VERSION,
                "source_url": data["url"],
                "definition_note": row["definition"],
                "area": area,
                "raw_sha256": data["raw_sha256"],
                "availability": "Latest revised history; capture time is not original release time",
            },
        )
        points = []
        units = {
            "m3/month": "m3 oil",
            "million Sm3/month": "million Sm3 oil",
            "bbl/month": "bbl",
            "bbl/day": "bbl/day",
            "kt/month": "kt",
        }
        for p in row["points"]:
            native = units[p["original_unit"]]
            params = (
                {
                    "days": calendar.monthrange(
                        int(p["period"][:4]), int(p["period"][5:])
                    )[1]
                }
                if p["original_unit"].endswith("/month") and row["unit"] == "kb/d"
                else {}
            )
            result = convert(p["original_value"], native, row["unit"], **params)
            if (result.value is None) != (p["value"] is None) or (
                result.value is not None
                and not math.isclose(
                    result.value, p["value"], rel_tol=1e-10, abs_tol=1e-8
                )
            ):
                raise ValueError("Native volume and prepared rate disagree")
            points.append(
                Observation(
                    p["period"],
                    result.value,
                    p["original_value"],
                    native,
                    params,
                    metadata={
                        "status": p["status"],
                        "contributors": p["contributors"],
                        "reported_unit": p["original_unit"],
                    },
                )
            )
        yield definition, points
