"""EIA Natural Gas Monthly observations and their published Energy series."""

from calendar import monthrange
from datetime import date
import json

from backend.common.paths import ROOT
from backend.common.release_schedule import NEW_YORK
from .adapter_csv import rows
from .catalog import SeriesNotFound
from .models import COLLECTION_TIMES, Dataset, Observation, Series
from .time import period
from .units import convert

CONFIG = "config/eia_gas_monthly.json"
SOURCE_URL = "https://www.eia.gov/naturalgas/monthly/"
UNIT = "bcf/d"


def definitions(root):
    path = root / CONFIG
    return json.loads((path if path.is_file() else ROOT / CONFIG).read_text())


def core(configured):
    return {
        name: cfg for name, cfg in configured.items() if cfg.get("group") != "terminal"
    }


def coverage(published, configured):
    by_period = {}
    for name in configured:
        for point in published.get(name, ()):
            if point["value"] is not None:
                by_period.setdefault(point["date"], set()).add(name)
    return by_period


def series(cfg):
    return Series(
        "EIA",
        cfg["series_id"],
        "US",
        "gas",
        "natural_gas",
        cfg["catalog_metric"],
        "monthly",
        UNIT,
        f"U.S. natural gas · {cfg['description']}",
        scope=cfg.get("catalog_scope", "national"),
        facility=cfg["description"] if cfg.get("group") == "terminal" else None,
        stale_after_days=120,
        priority=50,
        metadata={
            "source_url": SOURCE_URL,
            "release_schedule": "eia_ngm",
            "availability": "Historical releases unknown",
            "definition_note": "Monthly EIA volumes divided by calendar days and converted from MMcf to Bcf.",
        },
    )


def loader(definition, cfg):
    def load(content):
        points = []
        for row in rows(content):
            if (
                row["series"] != cfg["series_id"]
                or row["units"] != cfg["expected_unit"]
            ):
                raise ValueError(
                    f"Unexpected EIA source series or unit for {definition.title}"
                )
            month = date.fromisoformat(period(row["period"], "monthly"))
            days = monthrange(month.year, month.month)[1]
            raw = row["value"].strip()
            volume = None if raw in ("", ".", "NA") else float(raw)
            amount = convert(volume, row["units"], UNIT, source="EIA", days=days)
            points.append(
                Observation(
                    str(month),
                    amount.value,
                    volume,
                    row["units"],
                    {"days": days},
                    metadata={
                        "native": {
                            k: v for k, v in row.items() if k not in COLLECTION_TIMES
                        }
                    },
                )
            )
        yield definition, points

    return load


def datasets(root):
    # The collector commits each validated series separately. A failure on one
    # series must still let the stored snapshots of its siblings publish.
    return [
        Dataset("EIA", name, f"data/clean/eia/{name}.csv", loader(series(cfg), cfg))
        for name, cfg in definitions(root).items()
    ]


def published(view, configured, now, *, unavailable=None):
    """The same canonical periods and rates served by the Data Explorer."""
    definitions_by_id = {series(cfg).id: name for name, cfg in configured.items()}
    cutoff = now.astimezone(NEW_YORK).date().replace(day=1).isoformat()
    for sid, _, history, error in view.histories(definitions_by_id):
        if error is not None:
            if isinstance(error, SeriesNotFound):
                continue
            if unavailable is None:
                raise error
            unavailable.add(definitions_by_id[sid])
            continue
        yield (
            definitions_by_id[sid],
            [p for p in history["points"] if p["date"] < cutoff],
        )
