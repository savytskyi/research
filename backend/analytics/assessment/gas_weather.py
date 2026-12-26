"""Independent forecast demand pressure from retained Lower 48 GFS editions."""

from datetime import datetime, timedelta, timezone

from backend.analytics.assessment.oil_components import anchored, component, point
from backend.collectors.weather.gfs_features import (
    comparable_previous,
    cycle_id,
    edition_paths,
    horizons,
    load_edition,
    verified_cycle,
)

GROUP = "Weather demand outlook"
STALE_DAYS = 1
SCORE_SCALE = 35
METHOD = (
    "Lower 48 base-65°F HDD plus CDD, each gas-weighted using its own sector exposure "
    "(residential and commercial for HDD, gas-fired power for CDD). The sum gives equal "
    "weight to each degree-day and is a weather pressure index."
)
LEVEL_METHOD = (
    " Forecast totals start on the first fully covered local date. The seasonal "
    "reference uses NOAA 1991–2020 normals over those same dates."
)
REVISION_METHOD = (
    " Change in the sum versus the exact preceding six-hour cycle for identical valid "
    "dates and matching source methodology. Positive means higher forecast demand pressure."
)


def degree_days(metrics):
    return round(metrics["hdd"] + metrics["cdd"], 3)


def readings(root, now):
    histories = {(days, revision): [] for days in (7, 14) for revision in (False, True)}
    now = now.astimezone(timezone.utc)
    cutoff = now - timedelta(days=365)
    oldest, newest = cycle_id(cutoff), cycle_id(now)
    latest_retained = None
    for path in reversed(edition_paths(root)):
        if not oldest <= path.stem <= newest:
            continue
        edition = load_edition(root, path.stem)
        if not edition:
            continue
        available = verified_cycle(edition, path.stem)
        if (
            available is None
            or available > now
            or datetime.fromisoformat(edition["initialized_at"]) < cutoff
        ):
            continue
        latest_retained = edition["initialized_at"]
        prior, prior_reason = comparable_previous(root, edition)
        prior_rows = prior["regions"].get("us", []) if prior else []
        evidence = dict(retrieved_at=edition.get("retrieved_at"))
        windows = {
            window["days"]: window
            for window in horizons(edition["regions"].get("us", []), prior_rows)
        }
        for (days, revision), history in histories.items():
            window = windows.get(days)
            stamp = edition["initialized_at"]
            if window is None:
                history.append(
                    point(
                        stamp,
                        edition["available_at"],
                        None,
                        None,
                        reason="Incomplete Lower 48 forecast window",
                        **evidence,
                    )
                )
                continue
            targets = [f"{window['start_date']} to {window['end_date']}"]
            if revision:
                changes = window["revision"]
                history.append(
                    point(
                        stamp,
                        edition["available_at"],
                        degree_days(changes) if changes is not None else None,
                        None,
                        targets=targets,
                        reason=None
                        if changes is not None
                        else prior_reason
                        or "Preceding cycle lacks the full set of matching valid dates",
                        **evidence,
                    )
                )
                continue
            value = degree_days(window["values"])
            baseline = degree_days(window["normal"])
            departure = degree_days(window["anomaly"])
            history.append(
                point(
                    stamp,
                    edition["available_at"],
                    value,
                    anchored(departure, SCORE_SCALE) if days == 7 else None,
                    baseline=baseline,
                    deviation=departure,
                    targets=targets,
                    **evidence,
                )
            )

    result = []
    for (days, revision), history in histories.items():
        scored = days == 7 and not revision
        method = METHOD + (REVISION_METHOD if revision else LEVEL_METHOD)
        if scored:
            method += (
                f" Normal scores 50. A departure of +{SCORE_SCALE} °F-days scores 100 "
                f"and −{SCORE_SCALE} scores 0. Scores are clipped at these endpoints."
            )
        current = history[-1] if history else None
        stale = bool(
            current
            and now - datetime.fromisoformat(current["date"])
            >= timedelta(days=STALE_DAYS)
        )
        if stale:
            current = dict(current, score=None, contribution=None)
        result.append(
            dict(
                component(
                    f"gfs_{days}d" + ("_revision" if revision else ""),
                    f"Lower 48 {days}-day "
                    + ("cycle revision" if revision else "weather demand"),
                    GROUP,
                    "°F-days",
                    method,
                    history,
                    current=current,
                    stale_days=STALE_DAYS,
                ),
                basis="NOAA/NCEP GFS · NOAA/NCEI normals · EIA gas weights",
                baseline_label="1991–2020 seasonal normal",
                forecast_cycle=True,
                context=not scored,
                stale=stale,
                latest_retained_cycle=latest_retained,
                reason=None if history else "No eligible Lower 48 GFS editions",
            )
        )
    return result
