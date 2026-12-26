"""Official public-domain BTS departure datasets (SODA API)."""

from datetime import date
import json
import math
from backend.markets.energy.models import Series, Observation

BASE = "https://data.transportation.gov"
DAILY = "hvq3-38u5"
MONTHLY = "jqx4-4iha"
DATASETS = (DAILY, MONTHLY)
INDICATORS = {
    "U.S. Domestic Commercial Flights (Departures)": "domestic",
    "U.S. International Commercial Flights (Departures)": "international",
}
FILTER = "indicator in (" + ",".join(f"'{name}'" for name in INDICATORS) + ")"


def row_key(row, dataset):
    return (row["date"], row["indicator"]) if dataset == DAILY else (row["date"],)


def count(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Boolean is not a departure count")
    value = float(value)
    if not math.isfinite(value) or value < 0 or not value.is_integer():
        raise ValueError("Invalid departure count")
    return value


def load(content):
    snapshot = json.loads(content)
    dataset = snapshot["dataset"]
    if snapshot.get("schema_version") != 1 or dataset not in DATASETS:
        raise ValueError("Unregistered BTS snapshot")
    if snapshot["source_metadata"].get("licenseId") != "USGOV_WORKS":
        raise ValueError("BTS public-domain licence has changed; review required")
    daily = dataset == DAILY
    grouped, seen = {}, set()
    for row in snapshot["rows"]:
        raw_date = row["date"]
        period = date.fromisoformat(raw_date[:10])
        if (
            raw_date[10:] not in ("", "T00:00:00.000")
            or period > date.today()
            or (not daily and period.day != 1)
        ):
            raise ValueError("Invalid BTS observation date")
        key = row_key(row, dataset)
        if key in seen:
            raise ValueError("Duplicate BTS observation")
        seen.add(key)
        if daily:
            if row["indicator"] not in INDICATORS:
                raise ValueError("Not a flight-count indicator")
            values = {INDICATORS[row["indicator"]]: count(row.get("current"))}
        else:
            domestic = count(row.get("domestic_departures"))
            outbound = count(row.get("outbound_international"))
            values = {
                "domestic": domestic,
                "outbound_international": outbound,
                "us_origin": domestic + outbound
                if domestic is not None and outbound is not None
                else None,
            }
        for scope, value in values.items():
            grouped.setdefault(scope, []).append(
                Observation(
                    period.isoformat(),
                    value,
                    value,
                    "departures",
                    {},
                    source_updated_at=snapshot.get("source_updated_at"),
                    metadata={"native": row},
                )
            )
    if not grouped or not any(
        o.value is not None for points in grouped.values() for o in points
    ):
        raise ValueError("Empty BTS flight snapshot")
    if daily and set(grouped) != set(INDICATORS.values()):
        raise ValueError("Incomplete BTS domestic/international coverage")
    for scope, points in grouped.items():
        title = f"U.S. {scope.replace('_', ' ')} commercial departures" + (
            " · daily archive" if daily else " · T-100 monthly"
        )
        definition = Series(
            "BTS",
            f"{dataset}/{scope}",
            "US",
            "economy",
            "aviation",
            "flights",
            "daily" if daily else "monthly",
            "departures",
            title,
            scope=f"bts:{dataset}:{scope}",
            stale_after_days=21 if daily else 210,
            metadata={
                "source_url": f"{BASE}/d/{dataset}",
                "dataset": dataset,
                "licence": "Public Domain U.S. Government",
                "licence_url": "https://www.usa.gov/government-works",
                "attribution": "U.S. DOT / Bureau of Transportation Statistics",
                "archival": daily,
                "activity_measure": "departures",
                "definition": (
                    "BTS daily commercial departure indicator. Domestic and international categories remain separate."
                    if daily
                    else "T-100 reported commercial flight segments. U.S.-origin total = domestic + outbound international; excludes foreign-origin inbound segments."
                ),
                "coverage_note": (
                    "Archived daily observations end September 2022 in the source checked October 2026. Not current activity."
                    if daily
                    else "Monthly U.S. activity with a publication lag; includes passenger and freight operations. Not a daily feed."
                ),
                "availability": "Source update is dataset-level, not the historical publication date",
                "retrieved_at": snapshot["retrieved_at"],
            },
        )
        yield definition, sorted(points, key=lambda p: p.period)
