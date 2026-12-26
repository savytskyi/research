"""An example extension: touches of the previous UTC day's high, and returns to it.

It shows a sparse event with a frozen target and an outcome that uses the target.
It is a teaching example and makes no claim about markets.
"""

import numpy as np

from backend.analytics.quantlab.plugin_api import (
    DAY,
    EVENT,
    Observations,
    Outcome,
    Param,
    Signal,
    exits,
    iso,
    measured,
)

PYTHON_API_VERSION = 1


def previous_high_touch(history, request):
    bars = history.bars(
        request.instrument, request.timeframe, request.start - 7 * DAY, request.end
    )
    value = np.zeros(len(bars))
    targets = [None] * len(bars)
    days = bars.start // DAY
    first = np.flatnonzero(np.diff(days, prepend=-1))
    bounds = list(zip(first, np.append(first[1:], len(bars))))
    if bounds:
        value[: bounds[0][1]] = np.nan  # the first loaded day has no known prior high
    for (a, b), (c, d) in zip(bounds, bounds[1:]):
        if bars.segment[a] != bars.segment[d - 1]:
            value[c:d] = np.nan  # a gap or a roll separates the two days
            continue
        level = bars.adjusted("high")[a:b].max()
        touched = np.flatnonzero(bars.adjusted("high")[c:d] >= level)
        if len(touched):
            i = c + touched[0]
            value[i] = 1
            # The price is quoted in the contract held now and never changes again.
            targets[i] = {
                "id": f"{bars.contract[i]}:{iso(days[c] * DAY)[:10]}",
                "price": float(level - bars.offset[i]),
            }
    known = np.maximum.accumulate(bars.available) if len(bars) else bars.available
    return Observations(
        event_time=bars.end,
        available=known,
        value=value,
        expires=np.maximum(bars.expires, known),
        targets=targets,
        provenance=bars.provenance,
    )


def returned(history, anchors, request):
    """Whether price is back at the target after leaving it by a minimum distance."""
    path = anchors.path
    stop, reason = exits(anchors, request.horizon)
    value = np.zeros(len(anchors))
    resolved = np.zeros(len(anchors), np.int64)
    for i, target in enumerate(anchors.targets):
        if target is None:
            reason[i] = reason[i] or "no_target"
        if reason[i]:
            continue
        away = False
        window = slice(anchors.entry[i], stop[i] + 1)
        resolved[i] = path.available[stop[i]]
        rows = zip(path.low[window], path.high[window], path.available[window])
        for low, high, available in rows:
            if away and low <= target["price"] <= high:
                value[i], resolved[i] = 1, available
                break
            gap = max(low - target["price"], target["price"] - high)
            away = away or 100 * gap >= request.params["distance"] * target["price"]
    return measured(anchors, stop, reason, value, resolved)


def register(registry):
    registry.signal(
        Signal(
            id="org.example.levels.previous_high_touch",
            kind=EVENT,
            category="example",
            description="First bar of a UTC day that reaches the previous day's high",
            evaluate=previous_high_touch,
            timeframes=("1m", "5m", "15m", "1h"),
            dependencies=("bars",),
        )
    )
    registry.outcome(
        Outcome(
            id="org.example.levels.returned",
            description="Price leaves the recorded target and trades there again",
            evaluate=returned,
            params=(Param("distance", 0.1, "Percent away from the target", minimum=0),),
            requires_target=True,
        )
    )
