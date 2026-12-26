"""Operational GFS indicators for QuantLab's daily decision clock."""

from datetime import datetime
import json
from zoneinfo import ZoneInfo

from backend.collectors.weather.gfs_features import (
    METRICS,
    edition_paths,
    horizons,
    previous_edition,
    verified_cycle,
)

GFS_INDICATORS = tuple(
    f"gfs_{days}d_{metric}{suffix}"
    for days in (7, 14)
    for metric in METRICS
    for suffix in ("", "_anomaly", "_revision")
)
REGIONS = ("us", "northeast", "midwest", "south", "west", "texas")
NY = ZoneInfo("America/New_York")


def indicators(root, name, region, *, coverage=None, source_inputs=None, end=None):
    _, horizon, metric, *derived = name.split("_")
    key = derived[0] if derived else "values"
    length = int(horizon.removesuffix("d"))
    by_day, excluded = {}, 0
    for path in edition_paths(root):
        edition = json.loads(path.read_text())
        if end:
            from backend.collectors.steo.publication import evidence_instant

            stamp = evidence_instant(edition.get("available_at"))
            if stamp is None or stamp.astimezone(NY).date().isoformat() > end:
                continue
        available = verified_cycle(edition, path.stem, require_normal=key == "anomaly")
        if available is None:
            excluded += 1
            continue
        previous = previous_edition(root, edition) if key == "revision" else None
        rows = edition["regions"].get(region, [])
        prior_rows = previous["regions"].get(region, []) if previous else []
        window = next(
            (w for w in horizons(rows, prior_rows) if w["days"] == length), None
        )
        if not window or window[key] is None:
            excluded += 1
            continue
        day = available.astimezone(NY).date().isoformat()
        old = by_day.get(day)
        if old is not None and datetime.fromisoformat(old["available_at"]) >= available:
            continue
        by_day[day] = {
            "id": edition["id"],
            "value": window[key][metric],
            "initialized_at": edition["initialized_at"],
            "available_at": edition["available_at"],
            "retrieved_at": edition["retrieved_at"],
            "valid_start": window["start_date"],
            "valid_end": window["end_date"],
            "evidence_sha256": edition["evidence_sha256"],
            "prior_sha256": previous["evidence_sha256"] if previous else None,
            "methodology": edition["methodology"],
        }
    if coverage is not None:
        coverage.update(eligible=len(by_day), later_vintage=0, excluded=excluded)
    if source_inputs is not None:
        source_inputs[f"NOAA/NODD GFS/{region}/{name}"] = by_day
    return [(day, by_day[day]["value"]) for day in sorted(by_day)]
