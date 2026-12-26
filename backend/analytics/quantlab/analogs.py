"""Similar EIA releases with outcomes known before the target release day."""

from datetime import date, timedelta
from statistics import fmean

from backend.analytics.positioning_research.stats import independent_count
from backend.analytics.trading_signals.robustness import clusters

from . import studies


METRICS = {
    "crude": dict(
        label="Commercial crude stocks vs 5-year seasonal average",
        unit="million barrels",
    ),
    "gas": dict(label="Weekly working gas storage change", unit="Bcf"),
}


def study(
    prices, observations, indicator, start, end, horizon, *, target_date=None, limit=10
):
    """Rank past releases by absolute signed indicator difference and summarize episodes equally."""
    by_day = {
        row["date"]: row
        for row in sorted(observations, key=lambda row: row["period"])
        if start <= row["date"] <= end
    }
    target = by_day.get(
        target_date if target_date is not None else max(by_day, default=None)
    )
    result = dict(
        target=target,
        rows=[],
        summary=studies.stats([]),
        candidates=0,
        overlap=dict(windows=0, episodes=0, nonoverlap=0),
        metric=METRICS[indicator],
        outcome_cutoff=None,
    )
    if target is None:
        return result

    # Date-only release evidence cannot prove that a settlement on that day was already observable.
    cutoff = str(date.fromisoformat(target["date"]) - timedelta(days=1))
    candidates = studies.entries(
        prices,
        [(day, row["value"], row["value"]) for day, row in sorted(by_day.items())],
        start,
        cutoff,
    )
    ranked = []
    for entry, (day, value, _) in candidates.items():
        outcome = studies.outcome(prices, entry, horizon, cutoff)
        if outcome is None:
            continue
        difference = value - target["value"]
        row = dict(
            by_day[day],
            distance=abs(difference),
            difference=difference,
            entry=prices.sessions[entry],
            exit=prices.sessions[entry + horizon],
            result=outcome,
        )
        ranked.append((entry, row))
    selected = dict(
        sorted(ranked, key=lambda pair: (pair[1]["distance"], -pair[0]))[:limit]
    )
    episodes = clusters(selected, horizon)
    for episode, entries in enumerate(episodes, 1):
        for entry in entries:
            selected[entry]["episode"] = episode
    result.update(
        rows=list(selected.values()),
        summary=studies.stats(
            [
                fmean(selected[entry]["result"] for entry in entries)
                for entries in episodes
            ]
        ),
        candidates=len(ranked),
        overlap=dict(
            windows=len(selected),
            episodes=len(episodes),
            nonoverlap=independent_count(selected, horizon),
        ),
        outcome_cutoff=cutoff,
    )
    return result
