"""WDI snapshots retain source metadata, nulls and original annual units."""

from datetime import datetime, timezone
import json
import math
from backend.markets.energy.countries import country
from backend.markets.energy.models import Series, Observation
from backend.collectors.world_bank.indicators import (
    INDICATORS,
    SOURCES,
    aggregate_region,
)


def load(content):
    data = json.loads(content)
    if data.get("schema_version") != 1 or data.get("source") != "World Bank":
        raise ValueError("Invalid World Bank snapshot")
    indicator = data["indicator"]
    title, unit, metric = INDICATORS[indicator]
    metadata = data["metadata"]
    if metadata["id"] != indicator:
        raise ValueError("Snapshot indicator metadata mismatch")
    for basis in ("2015", "2021"):
        if basis in unit and basis not in metadata["name"]:
            raise ValueError("Snapshot price basis mismatch")
    seen_countries = set()
    aviation = indicator == "IS.AIR.DPRT"
    if not data["series"]:
        raise ValueError("Empty World Bank snapshot")
    for row in data["series"]:
        region = aggregate_region(indicator, row["country"])
        code = row["country"] if region else country(row["country"])["iso2"]
        if code != row["country"] or code in seen_countries:
            raise ValueError("Noncanonical or duplicate country")
        seen_countries.add(code)
        points, periods = [], set()
        for p in row["points"]:
            period, value = p["period"], p["value"]
            if (
                not isinstance(period, str)
                or len(period) != 10
                or not period[:4].isdigit()
                or period[4:] != "-01-01"
                or not 1960 <= int(period[:4]) <= datetime.now(timezone.utc).year
            ):
                raise ValueError("Invalid World Bank annual period")
            if period in periods:
                raise ValueError("Duplicate World Bank annual period")
            periods.add(period)
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or not math.isfinite(value)
            ):
                raise ValueError("Invalid World Bank value")
            if aviation and value is not None and value < 0:
                raise ValueError("Negative departure count")
            points.append(
                Observation(
                    period,
                    value,
                    value,
                    unit,
                    {},
                    metadata={"footnote": p.get("footnote", "")},
                )
            )
        if not any(p.value is not None for p in points):
            raise ValueError("Empty numeric World Bank country history")
        definition = Series(
            "World Bank",
            indicator,
            None if region else code,
            "economy",
            "aviation" if aviation else "economy",
            metric,
            "annual",
            unit,
            title,
            region=region,
            scope=f"wdi:{indicator}",
            stale_after_days=1100,
            metadata={
                "source_url": f"https://data.worldbank.org/indicator/{indicator}",
                "definition": metadata["sourceNote"],
                "source_organization": metadata["sourceOrganization"],
                "world_bank_source_id": SOURCES.get(indicator, 2),
                "coverage_note": "Archived Africa Development Indicators; sparse road freight history, last source update 2013"
                if indicator in SOURCES
                else "World Development Indicators; coverage varies",
                "annual_structural": True,
                "availability": "Revised annual history; year is not release date",
                **(
                    {
                        "licence": "CC BY 4.0",
                        "licence_url": "https://creativecommons.org/licenses/by/4.0/",
                        "attribution": "World Bank, World Development Indicators / ICAO, IS.AIR.DPRT",
                        "activity_measure": "departures",
                        "retrieved_at": data.get("retrieved_at"),
                        "coverage_note": "Annual departures of carriers registered in this country, wherever operated. Not airport-location activity or fuel consumed. Global series is the provider WLD aggregate; national coverage varies.",
                    }
                    if aviation
                    else {}
                ),
            },
        )
        yield definition, points
