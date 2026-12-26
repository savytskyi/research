"""Latest-vintage analytics for EIA's published Lower 48 gas generation series."""

import csv
from datetime import datetime, time, timedelta, timezone
from math import isfinite
from statistics import fmean, median

from backend.collectors.eia.hourly import (
    DATASET as DATASET,
    SERIES,
    UNIT,
    parse_hour,
)

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)
UTC = timezone.utc


def observations(rows, now):
    hours = {}
    for row in rows:
        if row.get("series") != SERIES or row.get("units") != UNIT:
            continue
        hour = parse_hour(row.get("hour_ending_utc"))
        if hour is None or hour > now:
            continue
        try:
            value = float(row.get("value"))
        except (ValueError, TypeError):
            value = None
        # The clean series is already upserted by hour. If importing historic
        # duplicates, use the last valid value in the input's revision order.
        if value is not None and isfinite(value):
            hours[hour] = value
        else:
            hours.setdefault(hour, None)
    return hours


def published_points(view):
    """EIA-930 observations and revision evidence at the pinned Energy generation."""
    series = view.provider_series("EIA", [SERIES])
    for _, _, history, error in view.histories([item["id"] for item in series]):
        if error is not None:
            raise error
        return history["points"]
    return []


def published_hours(view, now):
    return {
        hour: point["value"]
        for point in published_points(view)
        if (hour := datetime.fromisoformat(point["date"])) <= now
    }


def daily_points(hours):
    if not hours:
        return
    day = (min(hours) - HOUR).date()
    last_day = (max(hours) - HOUR).date()
    while day <= last_day:
        midnight = datetime.combine(day, time.min, tzinfo=UTC)
        values = [hours.get(midnight + index * HOUR) for index in range(1, 25)]
        observed = [value for value in values if value is not None]
        yield dict(
            date=day.isoformat(),
            value=sum(observed) if len(observed) == 24 else None,
            observedHours=len(observed),
        )
        day += DAY


def window(hours, end, size):
    values = [hours.get(end - index * HOUR) for index in range(size)]
    observed = [value for value in values if value is not None]
    return dict(
        average=fmean(observed) if len(observed) / size >= 0.9 else None,
        observedHours=len(observed),
        expectedHours=size,
    )


def seasonal_comparison(hours, target):
    # Baseline hours: comparable weekday and UTC hour, ±21 ordinal
    # calendar days, at least 330 days ago, over the previous five years.
    candidates = []
    years = set()
    target_day = target.timetuple().tm_yday
    for weeks in range(48, 262):
        hour = target - timedelta(weeks=weeks)
        distance = abs(hour.timetuple().tm_yday - target_day)
        value = hours.get(hour)
        if value is not None and min(distance, 366 - distance) <= 21:
            candidates.append(value)
            years.add(hour.year)
    result = dict(baseline=None, anomaly=None, observedHours=len(candidates))
    if len(candidates) >= 24 and len(years) >= 2:
        baseline = median(candidates)
        sigma = 1.4826 * median(abs(value - baseline) for value in candidates)
        result["baseline"] = baseline
        current = hours.get(target)
        if current is not None and sigma > 1e-9:
            result["anomaly"] = (current - baseline) / sigma
    return result


def summarize(rows, now):
    return summarize_hours(observations(rows, now), now)


def summarize_hours(hours, now):
    days = list(daily_points(hours))
    daily_totals = {day["date"]: day["value"] for day in days}
    for day in days:
        prior = datetime.fromisoformat(day["date"]).date() - timedelta(days=364)
        day["priorYear"] = daily_totals.get(prior.isoformat())
    latest = max(
        (hour for hour, value in hours.items() if value is not None), default=None
    )
    if latest is None:
        return dict(daily=days, hourly=[], latest=None)

    windows = {
        label: window(hours, latest, size)
        for label, size in (("24h", 24), ("7d", 168), ("30d", 720))
    }
    prior = window(hours, latest - timedelta(days=364), 168)
    current, previous = windows["7d"]["average"], prior["average"]
    yoy = (
        (current / previous - 1) * 100
        if (current is not None and previous is not None and abs(previous) > 1e-12)
        else None
    )
    start = max(min(hours), latest - 167 * HOUR)
    hourly = []
    for index in range((latest - start) // HOUR + 1):
        hour = start + index * HOUR
        value = hours.get(hour)
        hourly.append(
            dict(
                date=hour.isoformat(),
                value=value,
                average7d=window(hours, hour, 168)["average"],
                average30d=window(hours, hour, 720)["average"],
                seasonalBaseline=seasonal_comparison(hours, hour)["baseline"],
            )
        )
    return dict(
        daily=days,
        hourly=hourly,
        latest=dict(
            date=latest.isoformat(),
            value=hours[latest],
            ageHours=(now - latest).total_seconds() / 3600,
            windows=windows,
            priorYearWindow=prior,
            yoy=yoy,
            seasonal=seasonal_comparison(hours, latest),
        ),
    )


if __name__ == "__main__":
    import json
    import sys

    print(
        json.dumps(
            summarize(csv.DictReader(sys.stdin), datetime.now(UTC)), allow_nan=False
        )
    )
