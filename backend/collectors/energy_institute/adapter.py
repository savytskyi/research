"""Annual EI snapshots enter the existing revision-aware energy catalog."""

import json
from backend.markets.energy.models import Series, Observation
from backend.markets.energy.units import convert


def load(content):
    data = json.loads(content)
    if data.get("schema_version") != 1 or data.get("source") != "Energy Institute":
        raise ValueError("Invalid EI snapshot")
    for row in data["series"]:
        historical = data.get("historical_primary", False)
        if historical and (
            data.get("edition") != 2024
            or row["commodity"] != "energy"
            or row["metric"] != "consumption"
            or row["unit"] != "EJ"
        ):
            raise ValueError("Invalid historical primary energy definition")
        definition = Series(
            "Energy Institute",
            row["source_series_id"],
            row["country"],
            row["commodity"],
            row["product"],
            row["metric"],
            "annual",
            row["unit"],
            row["title"] + (" · historical (2024 edition)" if historical else ""),
            scope="ei_primary_energy_fossil_fuel_equivalent_2024"
            if historical
            else "ei_statistical_review",
            stale_after_days=1000,
            metadata={
                k: row[k]
                for k in ("source_url", "original_unit", "source_country", "notes")
            }
            | {
                "source_title": row.get("source_title", row["title"]),
                "annual_structural": True,
                "availability": "Revised annual history; observation year is not publication date",
                "edition": data.get("edition"),
                "raw_sha256": data.get("raw_sha256"),
                "definitions": data.get("definitions", []),
                "historical_only": historical,
                "methodology_url": "https://www.energyinst.org/statistical-review/about",
                "methodology_id": "fossil_fuel_equivalent_2024"
                if historical
                else "source_workbook_definition",
                "definition_note": (
                    (
                        "Historical primary energy consumption, net calorific value, fossil-fuel equivalent method. "
                        "Non-fossil electricity is expressed as equivalent thermal inputs using time-dependent "
                        "efficiency assumptions. Frozen 2024 edition through 2023; incompatible with "
                        "physical-energy-content TES. Never splice these series."
                    )
                    if historical
                    else "Oil production and consumption have different coverage; their difference is an implied structural balance, not measured trade."
                    if row["commodity"] == "oil"
                    else "Total energy supply is distinct from primary energy consumption."
                    if row["metric"] == "supply"
                    else "Annual source definition; see original units and notes."
                ),
            },
        )
        points = []
        for point in row["points"]:
            value = point["value"]
            conversion = convert(
                value, row["original_unit"], row["unit"], source="Energy Institute"
            )
            points.append(
                Observation(
                    point["period"],
                    conversion.value,
                    value,
                    row["original_unit"],
                    {},
                    metadata={
                        "native": {
                            "value": point.get("raw_value"),
                            "country": row["source_country"],
                            "series": row["source_series_id"],
                        }
                    },
                )
            )
        yield definition, points
