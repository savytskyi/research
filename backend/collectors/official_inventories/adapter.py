"""Normalize clean snapshots while retaining native values and immutable provenance."""

import json
from backend.markets.energy.models import Series, Observation
from backend.collectors.official_inventories.sync import SOURCES, validate_payload


def load(content):
    payload = validate_payload(json.loads(content))
    for item in payload["series"]:
        definition = Series(
            payload["source"],
            item["code"],
            payload["country"],
            "oil",
            item["product"],
            item["metric"],
            item["frequency"],
            item["unit"],
            item["title"],
            scope=item["scope"],
            stale_after_days=120,
            metadata={
                **item["metadata"],
                "terms_url": payload["terms"],
                "acquisition": payload.get("acquisition"),
            },
        )
        yield (
            definition,
            [
                Observation(
                    p["period"],
                    p["value"],
                    p.get("original_value", p["value"]),
                    p.get("original_unit", item["unit"]),
                    {},
                    metadata={
                        k: v for k, v in p.items() if k not in ("period", "value")
                    },
                )
                for p in item["points"]
            ],
        )


def datasets(root):
    from backend.markets.energy.models import Dataset

    return [
        Dataset(
            cfg["source"],
            name,
            f"data/clean/official_inventories/{name}.json",
            load,
            (
                f"official_inventories/{name}.py",
                f"official_inventories/{name}_validate.py",
            ),
        )
        for name, cfg in SOURCES.items()
        if (root / f"data/clean/official_inventories/{name}.json").exists()
    ]
