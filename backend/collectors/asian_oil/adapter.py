"""Bridge native monthly, weekly and annual observations into the catalog."""

import json
from backend.collectors.asian_oil.validate import validate_payload


def load(content):
    from backend.markets.energy.models import Series, Observation

    payload = json.loads(content)
    validate_payload(payload)
    grouped = {}
    for row in payload["records"]:
        # Combined Jan–Feb quantities remain in the native snapshot/prepared panel.
        if row.get("period_kind") == "jan_feb_combined":
            continue
        frequency = row.get("frequency", "monthly")
        key = "/".join(row[k] for k in ("scope", "product", "metric", "unit"))
        if frequency != "monthly":
            key += "/" + frequency
        if key not in grouped:
            definition = Series(
                row["source"],
                key,
                row["country"],
                "oil",
                row["product"],
                row["metric"],
                frequency,
                row["unit"],
                row["title"],
                scope=row["scope"],
                priority=40,
                stale_after_days={"monthly": 150, "weekly": 21, "annual": 800}[
                    frequency
                ],
                metadata={
                    "frequency": frequency,
                    "personal_use_only": row.get("personal_use_only", False),
                    "definition_note": row["definition"],
                    "source_url": row["source_url"],
                    "attribution": row["source"]
                    + "; processed official statistical data",
                    "availability": "Revised public releases; retrieval time is not historical release time",
                    "demand_proxy": row.get("demand_proxy", False),
                },
            )
            grouped[key] = (definition, [])
        grouped[key][1].append(
            Observation(
                row["period"],
                row["value"],
                row["original_value"],
                row["original_unit"],
                {},
                metadata={
                    k: row[k]
                    for k in (
                        "source_url",
                        "raw_sha256",
                        "status",
                        "period_start",
                        "period_end",
                        "precision",
                        "published_yoy_pct",
                        "release_order",
                        "omitted_metrics",
                        "extraction",
                        "ocr_page",
                        "ocr_confidence",
                    )
                    if k in row
                },
            )
        )
    yield from grouped.values()
