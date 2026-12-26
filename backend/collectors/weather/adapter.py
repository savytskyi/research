"""Reuse the energy revision store for daily regional observations."""

import json
from hashlib import sha256
from backend.collectors.weather.core import validate_snapshot
from backend.markets.energy.models import Series, Observation


def load(content):
    data = json.loads(content)
    validate_snapshot(data)
    region = data["region"]
    sample = sorted(
        (s["id"], s["weight"], s.get("latitude"), s.get("longitude"))
        for s in data["stations"]
    )
    # Collection-only settings and other regions must not change this definition.
    method = {
        k: data["config"].get(k)
        for k in (
            "base_c",
            "normal_years",
            "minimum_normal_years",
            "minimum_stations",
            "minimum_coverage",
        )
    }
    definition_hash = sha256(
        json.dumps(
            [method, region, sample, data.get("source_url"), data.get("methodology")],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    for metric in ("temperature", "hdd", "cdd", "temperature_anomaly"):
        unit = "degC days" if metric in ("hdd", "cdd") else "degC"
        definition = Series(
            "NOAA Weather",
            f"{region['id']}/{metric}",
            region.get("country"),
            "weather",
            "weather",
            metric,
            "daily",
            unit,
            f"{region['name']} {metric.upper() if metric in ('hdd', 'cdd') else metric.replace('_', ' ')}",
            region=region["name"],
            scope=f"regional_station_sample:{definition_hash[:16]}",
            stale_after_days=7,
            metadata=dict(
                source_url=data.get(
                    "source_url", "https://www.ncei.noaa.gov/pub/data/ghcn/daily/"
                ),
                base_c=data["config"]["base_c"],
                normal_years=data["config"]["normal_years"],
                weighting=data.get(
                    "methodology",
                    "cosine-latitude weighted occupied grid-cell station sample; not demand weighted",
                ),
                stations=data["stations"],
                inputs=data["inputs"],
                normal_sources=data.get("normal_sources"),
                definition="Station daily (TMAX+TMIN)/2; degree days before regional aggregation",
            ),
        )
        yield (
            definition,
            [
                Observation(
                    p["date"],
                    p[metric],
                    p[metric],
                    unit,
                    {},
                    metadata=dict(
                        coverage=p["coverage"],
                        normal_coverage=p.get("normal_coverage"),
                        station_count=p["station_count"],
                        normal=p.get(metric + "_normal"),
                    ),
                )
                for p in data["points"]
            ],
        )
