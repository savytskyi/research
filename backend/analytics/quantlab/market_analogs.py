"""Descriptive comparisons of market states observed at weekly EIA releases."""

from bisect import bisect_left
from datetime import date, timedelta
from math import sqrt
from statistics import fmean

from backend.analytics.events.reactions.study import StudyError
from backend.analytics.inventory_intel.seasonal import rank_percentile
from backend.analytics.positioning_research.stats import independent_count
from backend.analytics.trading_signals.robustness import clusters

from . import analog_features, studies

MIN_HISTORY = 8
MIN_FEATURES = 2
MAX_FEATURES = 4


def selection(market, raw):
    if market not in analog_features.FEATURES:
        raise StudyError("Choose WTI or natural gas for market analogs")
    keys = raw.split(",")
    if (
        not MIN_FEATURES <= len(keys) <= MAX_FEATURES
        or len(set(keys)) != len(keys)
        or any(key not in analog_features.FEATURES[market] for key in keys)
    ):
        raise StudyError("Choose 2 to 4 distinct features supported for this market")
    return keys


def feature_rows(inputs, keys, start, end):
    releases = {
        row["date"]: row
        for row in sorted(inputs["releases"], key=lambda row: row["period"])
        if row["date"] <= end
    }
    history = {key: {} for key in keys}
    market = {}
    for key, points in inputs["market"].items():
        ordered = sorted(points, key=lambda p: (p["period"], p["available"]))
        market[key] = (ordered, [p["period"] for p in ordered])
    for day, release in sorted(releases.items()):
        cutoff = date.fromisoformat(day)
        first = str(cutoff - analog_features.LOOKBACK)
        values = {}
        for key in keys:
            if key in market:
                age = 10 if key == "positioning" else 7
                earliest = str(cutoff - timedelta(days=age))
                points, periods = market[key]
                lo, hi = bisect_left(periods, earliest), bisect_left(periods, day)
                feature = next(
                    (p for p in reversed(points[lo:hi]) if p["available"] < day), None
                )
            else:
                feature = inputs["inventory"][key].get(release["period"])
                if feature is not None and feature["available"] > day:
                    feature = None
            if feature is None or feature["value"] is None:
                continue
            # One prior observation per feature period, even when reused at multiple releases.
            past = [
                p["value"]
                for p in history[key].values()
                if first <= p["period"] < feature["period"]
            ]
            if day >= start:
                values[key] = dict(
                    feature,
                    history=len(past),
                    percentile=rank_percentile(past, feature["value"])
                    if len(past) >= MIN_HISTORY
                    else None,
                )
            history[key].setdefault(feature["period"], feature)
        if day >= start:
            yield dict(date=day, period=release["period"], features=values)


def coverage(rows, keys):
    result = {}
    for key in keys:
        available = [r["date"] for r in rows if key in r["features"]]
        normalized = sum(
            key in r["features"] and r["features"][key]["percentile"] is not None
            for r in rows
        )
        result[key] = dict(
            available=len(available),
            normalized=normalized,
            first=available[0] if available else None,
            last=available[-1] if available else None,
        )
    return result


def compare(target, row, keys):
    differences = {}
    for key in keys:
        left, right = target["features"][key], row["features"][key]
        differences[key] = dict(
            raw=right["value"] - left["value"],
            percentile=right["percentile"] - left["percentile"],
        )
    distance = sqrt(fmean(delta["percentile"] ** 2 for delta in differences.values()))
    return dict(differences=differences, similarity=100 - distance)


def study(
    prices,
    inputs,
    market,
    keys,
    start,
    end,
    horizon,
    *,
    target_date,
    limit,
):
    rows = list(feature_rows(inputs, keys, start, target_date or end))
    complete = {
        row["date"]: row
        for row in rows
        if len(row["features"]) == len(keys)
        and all(p["percentile"] is not None for p in row["features"].values())
    }
    target = complete.get(target_date or max(complete, default=None))
    result = dict(
        comparison="market",
        target=target,
        target_date=target_date,
        latest_release=rows[-1]["date"] if rows else None,
        features=[
            dict(
                key=key,
                label=analog_features.FEATURES[market][key][0],
                unit=analog_features.FEATURES[market][key][1],
            )
            for key in keys
        ],
        min_history=MIN_HISTORY,
        release_count=len(rows),
        feature_coverage=coverage(rows, keys),
        target_feature_gaps={
            key: (
                "Insufficient prior observations"
                if key in row["features"]
                else "No verified stock level and seasonal comparison"
                if key == "seasonal"
                else "No verified weekly change"
                if key == "inventory"
                else "No eligible dated observation before release"
            )
            for row in rows
            if row["date"] == (target_date or rows[-1]["date"])
            for key in keys
            if key not in row["features"] or row["features"][key]["percentile"] is None
        },
        target_release_missing=bool(
            target_date and all(row["date"] != target_date for row in rows)
        ),
        comparable_count=len(complete),
        candidates=0,
        eligible_nonoverlap=0,
        overlap=dict(windows=0, episodes=0, nonoverlap=0),
        outcome_cutoff=None,
        rows=[],
        distribution=[],
        summary=studies.stats([]),
    )
    if target is None:
        return result

    cutoff = str(date.fromisoformat(target["date"]) - timedelta(days=1))
    entries = studies.entries(prices, [(day, 0, 0) for day in complete], start, cutoff)
    ranked = []
    for entry, (day, _, _) in entries.items():
        outcome = studies.outcome(prices, entry, horizon, cutoff)
        if outcome is None:
            continue
        row = dict(
            complete[day],
            **compare(target, complete[day], keys),
            entry=prices.sessions[entry],
            exit=prices.sessions[entry + horizon],
            result=outcome,
            path=[0.0]
            + [
                studies.outcome(prices, entry, h, cutoff) for h in range(1, horizon + 1)
            ],
        )
        ranked.append((entry, row))
    selected = dict(
        sorted(ranked, key=lambda pair: (-pair[1]["similarity"], -pair[0]))[:limit]
    )
    episodes = clusters(selected, horizon)
    for episode, indices in enumerate(episodes, 1):
        for entry in indices:
            selected[entry]["episode"] = episode
    distribution = [
        fmean(selected[i]["result"] for i in indices) for indices in episodes
    ]
    result.update(
        rows=list(selected.values()),
        candidates=len(ranked),
        eligible_nonoverlap=independent_count([entry for entry, _ in ranked], horizon),
        overlap=dict(
            windows=len(selected),
            episodes=len(episodes),
            nonoverlap=independent_count(selected, horizon),
        ),
        outcome_cutoff=cutoff,
        distribution=distribution,
        summary=studies.stats(distribution),
    )
    return result
