"""Gas-weighted features from dated operational GFS editions."""

from bisect import bisect_left
from hashlib import sha256
from itertools import pairwise
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import json
from zoneinfo import ZoneInfo

from backend.collectors.weather.gfs_source import CYCLE, LEADS

DIRECTORY = "data/clean/weather/gfs"
HEALTH = "state/gfs_forecast_health.json"
UTC = timezone.utc
DAY = timedelta(days=1)
METRICS = ("temperature", "hdd", "cdd")
POLL_AFTER = timedelta(hours=4)
LATE_AFTER = 2 * CYCLE
RETRY_CYCLES = 8
HORIZONS = (7, 14)


def cycle_id(initialized):
    return initialized.strftime("%Y%m%d%H")


def edition_paths(root):
    return sorted(
        (
            path
            for path in (root / DIRECTORY).glob("*.json")
            if len(path.stem) == 10 and path.stem.isascii() and path.stem.isdigit()
        ),
        reverse=True,
    )


def cycle_start(now):
    now = now.astimezone(UTC)
    return now.replace(hour=now.hour // 6 * 6, minute=0, second=0, microsecond=0)


def cycle_time(identifier):
    return datetime.strptime(identifier, "%Y%m%d%H").replace(tzinfo=UTC)


def cycle_coverage(editions, now):
    """Report retained coverage and keep recent publication grace visible."""
    newest = cycle_start(now)
    retained = set(editions)
    first, last = (editions[-1], editions[0]) if editions else (None, None)
    gaps = []
    for newer, older in pairwise(map(cycle_time, editions)):
        count = (newer - older) // CYCLE - 1
        if count > 0:
            gaps.append(
                dict(
                    first=cycle_id(older + CYCLE),
                    last=cycle_id(newer - CYCLE),
                    count=count,
                )
            )
    recent = []
    for i in range(RETRY_CYCLES):
        initialized = newest - i * CYCLE
        identifier = cycle_id(initialized)
        age = now - initialized
        status = (
            "stored"
            if identifier in retained
            else "missing"
            if age >= LATE_AFTER
            else "awaiting"
            if age >= POLL_AFTER
            else "scheduled"
        )
        recent.append(dict(id=identifier, status=status))
    return dict(
        first=first,
        last=last,
        records=len(editions),
        historical_gaps=sum(gap["count"] for gap in gaps),
        gaps=gaps,
        recent=recent,
        latest_due=cycle_id(cycle_start(now - LATE_AFTER)),
    )


def station_regions(sites):
    return {
        rid: [
            i
            for i, site in enumerate(sites)
            if rid == "us"
            or rid == site["region"]
            or rid == "texas"
            and site["state"] == "TX"
        ]
        for rid in ("us", *sorted({s["region"] for s in sites}), "texas")
    }


def load_edition(root, identifier):
    if len(identifier) != 10 or not identifier.isascii() or not identifier.isdigit():
        raise ValueError("Invalid GFS edition")
    path = root / DIRECTORY / f"{identifier}.json"
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def local_temperature(times, values, start, end):
    """Mean of the sampled daily high and low, with interpolated local boundaries."""
    i, j = bisect_left(times, start), bisect_left(times, end)
    if start < times[0] or end > times[-1]:
        return None

    def boundary(instant, k):
        if times[k] == instant:
            return values[k]
        fraction = (instant - times[k - 1]) / (times[k] - times[k - 1])
        return values[k - 1] + fraction * (values[k] - values[k - 1])

    extrema = [boundary(start, i), *values[i:j], boundary(end, j)]
    return (min(extrema) + max(extrema)) / 2


def round_metrics(values):
    return {key: round(value, 3) for key, value in values.items()}


def build_daily(initialized, samples, sites):
    times = [initialized + timedelta(hours=lead) for lead in LEADS]
    columns = list(zip(*samples, strict=True))
    zones = [ZoneInfo(site["timezone"]) for site in sites]
    memberships = station_regions(sites)
    regions = {rid: [] for rid, indices in memberships.items() if indices}
    day = times[0].date() - DAY
    while day <= times[-1].date():
        boundaries = [
            (
                datetime.combine(day, time.min, tz).astimezone(UTC),
                datetime.combine(day + DAY, time.min, tz).astimezone(UTC),
            )
            for tz in zones
        ]
        temperatures = [
            local_temperature(times, values, *bounds)
            for values, bounds in zip(columns, boundaries, strict=True)
        ]
        if all(value is not None for value in temperatures):
            for region, daily in regions.items():
                indices = memberships[region]
                weighted = dict.fromkeys(METRICS, 0.0)
                normal = dict.fromkeys(METRICS, 0.0)
                weight_sums = dict.fromkeys(METRICS, 0.0)
                for i in indices:
                    site, temperature = sites[i], temperatures[i]
                    values = (
                        temperature,
                        max(0, 65 - temperature),
                        max(0, temperature - 65),
                    )
                    weights = (site["hdd_bcf"], site["hdd_bcf"], site["cdd_bcf"])
                    for metric, value, weight in zip(
                        METRICS, values, weights, strict=True
                    ):
                        weighted[metric] += weight * value
                        normal[metric] += (
                            weight * site["normals"][day.strftime("%m-%d")][metric]
                        )
                        weight_sums[metric] += weight
                daily.append(
                    {
                        "date": day.isoformat(),
                        "valid_from": min(
                            boundaries[i][0] for i in indices
                        ).isoformat(),
                        "valid_through": max(
                            boundaries[i][1] for i in indices
                        ).isoformat(),
                        "values": round_metrics(
                            {m: weighted[m] / weight_sums[m] for m in METRICS}
                        ),
                        "normal": round_metrics(
                            {m: normal[m] / weight_sums[m] for m in METRICS}
                        ),
                    }
                )
        day += DAY
    if len(regions["us"]) < 14:
        raise ValueError("GFS cycle does not cover 14 complete common local days")
    return regions


def window(rows, dates):
    indexed = {row["date"]: row for row in rows}
    if not all(day in indexed for day in dates):
        return None
    return {
        key: round_metrics(
            {
                metric: sum(indexed[day][key][metric] for day in dates)
                / (len(dates) if metric == "temperature" else 1)
                for metric in METRICS
            }
        )
        for key in ("values", "normal")
    }


def horizon_dates(daily, length):
    if not daily:
        return []
    start = date.fromisoformat(daily[0]["date"])
    return [(start + i * DAY).isoformat() for i in range(length)]


def horizons(daily, previous=()):
    output = []
    for length in HORIZONS:
        dates = horizon_dates(daily, length)
        totals = window(daily, dates) if dates else None
        if totals is None:
            continue
        prior = window(previous, dates)
        values, normals = totals["values"], totals["normal"]
        output.append(
            dict(
                days=length,
                start_date=dates[0],
                end_date=dates[-1],
                **totals,
                anomaly=round_metrics({m: values[m] - normals[m] for m in METRICS}),
                revision=round_metrics(
                    {m: values[m] - prior["values"][m] for m in METRICS}
                )
                if prior
                else None,
            )
        )
    return output


def verified_cycle(edition, identifier, *, require_normal=True):
    """Return original publication time only for the identified cycle and known inputs."""
    from backend.common.timestamp import timestamp

    try:
        initialized = timestamp(edition["initialized_at"])
        available = timestamp(edition["available_at"])
        if (
            edition.get("availability_quality") == "nodd_cycle_objects"
            and initialized == cycle_time(identifier)
            and edition.get("id", identifier) == identifier
            and initialized <= available
            and timestamp(edition["weights_known_at"]) <= available
            and (
                not require_normal or timestamp(edition["normal_known_at"]) <= available
            )
        ):
            return available
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    return None


def comparable_previous(root, edition):
    expected = datetime.fromisoformat(edition["initialized_at"]).astimezone(UTC) - CYCLE
    previous = load_edition(root, cycle_id(expected))
    if not previous:
        return None, "Preceding six-hour cycle is absent from the local archive"
    if previous["methodology"] != edition["methodology"]:
        return None, "Preceding cycle uses different weights, normals or methodology"
    previous_at = verified_cycle(previous, cycle_id(expected))
    current_at = verified_cycle(
        edition, cycle_id(expected + CYCLE), require_normal=False
    )
    if previous_at is None or current_at is None:
        return None, "Original availability cannot be established for both editions"
    if previous_at > current_at:
        return None, "Preceding cycle became available after this edition"
    return previous, None


def previous_edition(root, edition):
    return comparable_previous(root, edition)[0]


def region_view(rows, prior_rows):
    actual_dates = {row["date"] for row in rows}
    previous = {row["date"]: row["values"] for row in prior_rows}
    completeness = []
    for length in HORIZONS:
        dates = actual_dates.intersection(horizon_dates(rows, length))
        completeness.append(
            dict(
                days=length,
                complete_days=len(dates),
                matched_days=len(previous.keys() & dates),
            )
        )
    return dict(
        daily=[dict(row, prior=previous.get(row["date"])) for row in rows],
        horizons=horizons(rows, prior_rows),
        completeness=completeness,
    )


def station_coverage(sites):
    return {
        region: [
            {
                key: sites[i][key]
                for key in ("state", "station", "name", "latitude", "longitude")
                if key in sites[i]
            }
            for i in indices
        ]
        for region, indices in station_regions(sites).items()
    }


def stored_station_coverage(root, edition):
    if "stations" in edition:
        return edition["stations"]

    # Older editions record the station IDs in the immutable receipt. Resolve
    # their geography only when the checkout's weights configuration matches.
    from backend.common.paths import CHECKOUT

    config = json.loads((CHECKOUT / "config/gfs_gas_weights.json").read_text())
    fingerprint = sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    if fingerprint != edition["methodology"].get("weights_sha256"):
        return {}
    raw = (
        root
        / "data/raw/gfs/cycles"
        / f"{edition['id']}-{edition['evidence_sha256']}.json"
    )
    try:
        receipt = json.loads(raw.read_text())
    except FileNotFoundError:
        return {}
    station_ids = set(receipt["stations"])
    sites = [dict(zip(config["columns"], row, strict=True)) for row in config["points"]]
    return station_coverage([site for site in sites if site["station"] in station_ids])


def forecast_view(root, selection=None, *, now=None):
    editions = [path.stem for path in edition_paths(root)]
    identifier = selection or next(iter(editions), None)
    edition = load_edition(root, identifier) if identifier else None
    if not edition:
        return None
    prior, reason = comparable_previous(root, edition)
    return {
        **edition,
        "previous_initialized_at": prior["initialized_at"] if prior else None,
        "previous_expected_at": (
            datetime.fromisoformat(edition["initialized_at"]) - CYCLE
        ).isoformat(),
        "previous_reason": reason,
        "regions": {
            rid: region_view(rows, prior["regions"].get(rid, []) if prior else [])
            for rid, rows in edition["regions"].items()
        },
        "editions": editions,
        "coverage": cycle_coverage(editions, now or datetime.now(UTC)),
        "stations": stored_station_coverage(root, edition),
        "lead_hours": list(LEADS),
    }


def main():
    import sys

    from backend.common.common import ROOT

    selection = sys.argv[1] or None
    print(json.dumps(forecast_view(Path(ROOT), selection), allow_nan=False))


if __name__ == "__main__":
    main()
