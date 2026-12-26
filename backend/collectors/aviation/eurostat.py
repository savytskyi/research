"""Eurostat's own monthly passenger-flight departures, not EUROCONTROL data."""

from datetime import date
from backend.collectors.eurostat.jsonstat import categories, cells, geo_country
from backend.markets.energy.models import Series, Observation

FILTERS = {
    "unit": "FLIGHT",
    "tra_meas": "CAF_PAS_DEP",
    "tra_cov": "TOTAL",
    "schedule": "TOTAL",
}


def load(envelope):
    payload, geo = envelope["payload"], envelope["geo"]
    required = {"freq": "M", **FILTERS, "geo": geo}
    if set(payload["id"]) != {*required, "time"} or any(
        categories(payload, k) != [v] for k, v in required.items()
    ):
        raise ValueError(
            "Unexpected Eurostat aviation dimensions; refusing passenger/arrival mixing"
        )
    values = {}
    for native, value, flag in cells(payload):
        period = date.fromisoformat(native["time"] + "-01")
        if period > date.today() or (
            value is not None and (value < 0 or int(value) != value)
        ):
            raise ValueError("Invalid aviation month/count")
        values[native["time"]] = (value, flag)
    if not any(value is not None for value, _ in values.values()):
        return
    points = []
    for month in categories(payload, "time"):
        period = date.fromisoformat(month + "-01")
        if period > date.today():
            raise ValueError("Future aviation observation")
        value, flag = values.get(month, (None, None))
        points.append(
            Observation(
                period.isoformat(),
                value,
                value,
                "FLIGHT",
                {},
                metadata={"status": flag, "native": {**required, "time": month}},
            )
        )
    definition = Series(
        "Eurostat",
        f"avia_paoc/M/FLIGHT/CAF_PAS_DEP/TOTAL/TOTAL/{geo}",
        geo_country(geo),
        "economy",
        "aviation",
        "flights",
        "monthly",
        "departures",
        "Commercial passenger flight departures",
        scope="eurostat:avia_paoc:passenger_departures",
        stale_after_days=210,
        metadata={
            "dataset": "avia_paoc",
            "activity_measure": "departures",
            "native": required,
            "source_url": "https://ec.europa.eu/eurostat/databrowser/view/avia_paoc/default/table",
            "licence": "Eurostat statistical data reuse with attribution",
            "licence_url": "https://ec.europa.eu/eurostat/about-us/policies/copyright",
            "attribution": "Eurostat, avia_paoc (https://doi.org/10.2908/avia_paoc)",
            "definition": "Monthly departures of commercial passenger flights, scheduled and non-scheduled, domestic and international, at reporting airports.",
            "coverage_note": "European reporting countries; passenger flights only, excludes freight-only flights. Reporting thresholds and country coverage vary. Publication can lag six months.",
            "dataset_updated_at": payload.get("updated"),
            "retrieved_at": envelope.get("retrieved_at"),
            "availability": "Dataset update is not the historical publication date; revised monthly history.",
        },
    )
    yield definition, points
