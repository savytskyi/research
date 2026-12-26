"""Forward outcomes measured from the first executable price after each instant."""

from dataclasses import dataclass
import re

import numpy as np

from backend.analytics.events.reactions.study import StudyError

from .model import NEVER, Outcome, OutcomeValues, Param
from .timeline import DAY, duration

UNRESOLVED = "unresolved"
CLOSED = "market_closed"
BROKEN = "gap_or_roll"
NO_ENTRY = "no_executable_price"
AMBIGUOUS = "ambiguous_bar"
UNSUPPORTED = "non_positive_price"
NO_TARGET = "no_target"


@dataclass(frozen=True)
class Horizon:
    """``30m`` elapsed, ``bars:5`` of the price timeframe, or ``sessions:3`` ends.

    A session ends at 17:00 New York on a settlement date, or at UTC midnight for a
    market that never closes. The session in progress at entry is the first one.
    """

    text: str
    mode: str
    count: int

    @classmethod
    def parse(cls, text):
        match = re.fullmatch(r"(bars|sessions):([1-9]\d{0,3})", str(text))
        if match:
            return cls(text, match[1], int(match[2]))
        try:
            return cls(str(text), "elapsed", duration(text))
        except ValueError as error:
            raise StudyError(f"Invalid horizon: {text}") from error


def missing(count, reason=""):
    return OutcomeValues(
        np.full(count, np.nan),
        np.zeros(count, np.int64),
        np.full(count, reason, object),
    )


def deadline(anchors, horizon):
    if horizon.mode == "elapsed":
        return anchors.entry_time + horizon.count
    path = anchors.path
    closes = path.closes(int(path.start[0]), int(path.end[-1]))
    if closes is None:
        return (anchors.entry_time // DAY + horizon.count) * DAY
    index = np.searchsorted(closes, anchors.entry_time, "right") + horizon.count - 1
    return np.append(closes, NEVER)[np.minimum(index, len(closes))]


def exits(anchors, horizon):
    """(last path index, reason) of each forward window.

    The last bar must close at the horizon, or be the last trade of time that was
    observed throughout. A window is missing, not shortened, when the market is
    closed at the horizon, the data end first, or continuity breaks.
    """
    path, horizon = anchors.path, Horizon.parse(horizon)
    count, entry = len(anchors), anchors.entry
    reason = np.full(count, "", object)
    if not len(path):
        return np.full(count, -1), np.full(count, NO_ENTRY, object)
    held = np.maximum(entry, 0)
    if horizon.mode != "bars":
        target = deadline(anchors, horizon)
        stop = np.searchsorted(path.end, target, "right") - 1
        last = np.maximum(stop, 0)
        beyond = target > path.end[-1]
        target = np.where(beyond, path.end[-1], target)
        reason[(path.end[last] < target) & (path.missing(path.end[last], np.maximum(target, path.end[last])) > 0)] = BROKEN  # fmt: skip
        reason[path.closed.contains(target - 1)] = CLOSED
        reason[stop < entry] = BROKEN
        reason[beyond] = UNRESOLVED
    else:
        stop = entry + horizon.count - 1
        beyond = stop >= len(path)
        reason[beyond] = UNRESOLVED
        last = np.minimum(np.maximum(stop, 0), len(path) - 1)
    reason[~beyond & (path.segment[last] != path.segment[held])] = BROKEN
    reason[entry < 0] = NO_ENTRY
    return last, reason


def measured(anchors, stop, reason, value, resolved_at=None):
    ok = reason == ""
    path = anchors.path
    if not len(path):
        return missing(len(anchors), NO_ENTRY)
    known = path.available[stop] if resolved_at is None else resolved_at
    return OutcomeValues(
        np.where(ok, value, np.nan), np.where(ok, known, 0).astype(np.int64), reason
    )


def entry_level(anchors):
    path = anchors.path
    return path.adjusted("open")[np.maximum(anchors.entry, 0)] if len(path) else np.zeros(len(anchors))  # fmt: skip


def scaled(anchors, change, unit, reason):
    if unit == "price":
        return change
    positive = anchors.entry_price > 0
    reason[(reason == "") & ~positive] = UNSUPPORTED
    return 100 * change / np.where(positive, anchors.entry_price, np.nan)


def forward_return(anchors, horizon, unit="percent"):
    stop, reason = exits(anchors, horizon)
    if not len(anchors.path):
        return missing(len(anchors), NO_ENTRY)
    change = anchors.sign * (
        anchors.path.adjusted("close")[stop] - entry_level(anchors)
    )
    return measured(anchors, stop, reason, scaled(anchors, change, unit, reason))


def _binary(result, test):
    result.value = np.where(np.isnan(result.value), np.nan, test(result.value))
    return result


def value_return(history, anchors, request):
    return forward_return(anchors, request.horizon, request.params["unit"])


def value_positive(history, anchors, request):
    return _binary(forward_return(anchors, request.horizon, "price"), lambda v: v > 0)


def value_exceeds(history, anchors, request):
    p = request.params
    result = forward_return(anchors, request.horizon, p["unit"])
    if p["side"] == "gain":
        return _binary(result, lambda v: v > p["threshold"])
    return _binary(result, lambda v: v < -p["threshold"])


def range_extreme(values, first, last, largest):
    """Vectorized extreme of values[first..last], inclusive, from doubling windows."""
    pick = np.maximum if largest else np.minimum
    result = np.full(len(first), np.nan)
    length = last - first + 1
    level, table = 0, np.asarray(values, float)
    while len(length) and (1 << level) <= length.max():
        chosen = (length >= 1 << level) & (length < 1 << (level + 1))
        a, b = first[chosen], last[chosen] - (1 << level) + 1
        result[chosen] = pick(table[a], table[b])
        width = 1 << level
        if len(table) <= width:
            break
        table = pick(table[:-width], table[width:])
        level += 1
    return result


def excursion(favorable):
    def evaluate(history, anchors, request):
        stop, reason = exits(anchors, request.horizon)
        path = anchors.path
        if not len(path):
            return missing(len(anchors), NO_ENTRY)
        first = np.maximum(anchors.entry, 0)
        ok = reason == ""
        level = entry_level(anchors)
        upward = (anchors.sign > 0) == favorable
        extreme = np.full(len(anchors), np.nan)
        extreme[ok] = range_extreme(
            path.adjusted("high" if upward else "low"), first[ok], stop[ok], upward
        )
        change = np.abs(extreme - level)
        return measured(
            anchors,
            stop,
            reason,
            scaled(anchors, change, request.params["unit"], reason),
        )

    return evaluate


def realized_volatility(history, anchors, request):
    """Root sum of squared log changes over the window, starting at the entry price."""
    stop, reason = exits(anchors, request.horizon)
    path = anchors.path
    if not len(path):
        return missing(len(anchors), NO_ENTRY)
    first = np.maximum(anchors.entry, 0)
    change = np.diff(path.adjusted("close"), prepend=np.nan)
    before = path.close - change
    valid = (before > 0) & (path.close > 0)
    logs = np.where(valid, np.log(np.where(valid, path.close, 1) / np.where(valid, before, 1)), 0.0)  # fmt: skip
    total = np.concatenate([[0], np.cumsum(logs**2)])
    bad = np.concatenate([[0], np.cumsum(~valid)])
    positive = (path.open[first] > 0) & (path.close[first] > 0)
    opening = np.log(np.where(positive, path.close[first], 1) / np.where(positive, path.open[first], 1))  # fmt: skip
    broken = ~positive | (bad[stop + 1] - bad[first + 1] > 0)
    reason[(reason == "") & broken] = UNSUPPORTED
    variance = opening**2 + np.maximum(total[stop + 1] - total[first + 1], 0)
    return measured(anchors, stop, reason, 100 * np.sqrt(variance))


def first_hits(path, first, stop, ok, upper, lower):
    """Bars from entry to the first touch of each level, or -1."""
    high, low = path.adjusted("high"), path.adjusted("low")
    up, down = np.full(len(first), -1), np.full(len(first), -1)
    active = np.flatnonzero(ok)
    step = 0
    while len(active):
        bar = first[active] + step
        up[active[(high[bar] >= upper[active]) & (up[active] < 0)]] = step
        down[active[(low[bar] <= lower[active]) & (down[active] < 0)]] = step
        done = (up[active] >= 0) | (down[active] >= 0) | (bar >= stop[active])
        active = active[~done]
        step += 1
    return up, down


def _barriers(anchors, request, above, below):
    stop, reason = exits(anchors, request.horizon)
    level = entry_level(anchors)
    size = level * 0 + 1.0
    if request.params["unit"] == "percent":
        size = anchors.entry_price / 100
        reason[(reason == "") & ~(anchors.entry_price > 0)] = UNSUPPORTED
    if anchors.sign < 0:
        above, below = below, above
    first = np.maximum(anchors.entry, 0)
    up, down = first_hits(
        anchors.path,
        first,
        stop,
        reason == "",
        level + above * size,
        level - below * size,
    )
    if anchors.sign < 0:
        up, down = down, up
    return stop, reason, first, up, down


def barrier_touch(history, anchors, request):
    if not len(anchors.path):
        return missing(len(anchors), NO_ENTRY)
    p = request.params
    favorable = p["side"] == "favorable"
    distance = p["distance"]
    stop, reason, first, up, down = _barriers(
        anchors,
        request,
        distance if favorable else np.inf,
        np.inf if favorable else distance,
    )
    hit = up if favorable else down
    last = np.where(hit >= 0, first + hit, stop)
    return measured(anchors, stop, reason, (hit >= 0).astype(float), anchors.path.available[last])  # fmt: skip


def barrier_first(history, anchors, request):
    """1 favorable first, -1 adverse first, 0 neither. One bar holding both is unknown."""
    if not len(anchors.path):
        return missing(len(anchors), NO_ENTRY)
    p = request.params
    stop, reason, first, up, down = _barriers(anchors, request, p["favorable"], p["adverse"])  # fmt: skip
    reason[(reason == "") & (up >= 0) & (up == down)] = AMBIGUOUS
    value = np.where(up >= 0, 1.0, np.where(down >= 0, -1.0, 0.0))
    hit = np.maximum(up, down)
    last = np.where(hit >= 0, first + hit, stop)
    return measured(anchors, stop, reason, value, anchors.path.available[last])


def target_touched(history, anchors, request):
    """Whether price reached the price recorded with the event, which never moves."""
    path = anchors.path
    if not len(path):
        return missing(len(anchors), NO_ENTRY)
    stop, reason = exits(anchors, request.horizon)
    price = np.array(
        [
            np.nan if t is None or t.get("price") is None else t["price"]
            for t in anchors.targets
        ],
        float,
    )
    # The target was quoted in the contract held when the event was observed.
    seen = np.searchsorted(path.end, anchors.time, "right") - 1
    held = np.maximum(seen, 0)
    first = np.maximum(anchors.entry, 0)
    crossed = (path.contract[held] != path.contract[first]) & (path.segment[held] != path.segment[first])  # fmt: skip
    reason[(reason == "") & (seen >= 0) & crossed] = BROKEN
    reason[np.isnan(price)] = NO_TARGET
    offset = np.where(seen >= 0, path.offset[held], path.offset[first])
    level, start = price + offset, entry_level(anchors)
    rising = level >= start
    up, down = first_hits(
        path, first, stop, reason == "",
        np.where(rising, level, np.inf), np.where(rising, -np.inf, level),
    )  # fmt: skip
    hit = np.maximum(up, down)
    last = np.where(hit >= 0, first + hit, stop)
    return measured(
        anchors, stop, reason, (hit >= 0).astype(float), path.available[last]
    )


UNIT = Param("unit", "percent", choices=("percent", "price"))


def register(registry):
    for definition in (
        Outcome("forward.return", "Return from the first executable price to the horizon, in the direction of the study side", value_return, (UNIT,), "% or price"),
        Outcome("forward.positive", "Whether the forward return is above zero", value_positive),
        Outcome("forward.exceeds", "Whether the gain or loss exceeds a threshold", value_exceeds, (Param("threshold", 1.0, minimum=0, maximum=1e6), Param("side", "gain", choices=("gain", "loss")), UNIT)),
        Outcome("forward.favorable_excursion", "Largest move in the direction of the study side", excursion(True), (UNIT,), "% or price"),
        Outcome("forward.adverse_excursion", "Largest move against the study side, as a positive number", excursion(False), (UNIT,), "% or price"),
        Outcome("forward.realized_volatility", "Root sum of squared log changes of the path bars, not annualized", realized_volatility, (), "%"),
        Outcome("forward.barrier_touch", "Whether price reaches a distance from entry", barrier_touch, (Param("distance", 1.0, minimum=0, maximum=1e6), Param("side", "favorable", choices=("favorable", "adverse")), UNIT)),
        Outcome("forward.barrier_first", "Which barrier is reached first: 1 favorable, -1 adverse, 0 neither", barrier_first, (Param("favorable", 1.0, minimum=0, maximum=1e6), Param("adverse", 1.0, minimum=0, maximum=1e6), UNIT)),
        Outcome("forward.target_touched", "Whether price reaches the original price recorded with the event", target_touched, requires_target=True),
    ):  # fmt: skip
        registry.outcome(definition)
