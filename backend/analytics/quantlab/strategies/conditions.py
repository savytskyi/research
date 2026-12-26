"""Trees of AND/OR conditions over registered signals, evaluated at decision instants.

Every node is true, false or unknown. AND is false when any part is false, OR is
true when any part is true, and otherwise an unknown part makes the node unknown.
Unknown never opens or closes a position.
"""

from dataclasses import dataclass, field
import re

import numpy as np

from backend.analytics.events.reactions.study import StudyError

from ..signals import alignment, engine
from ..signals import indicators as ta
from ..signals.model import EVENT, FEATURE, STATE, Observations, Unavailable
from ..signals.timeline import DAY, TIMEFRAMES, duration, iso

MAX_CONDITIONS = 16
MAX_DEPTH = 3
CROSSES = {"crosses_above": 1, "crosses_below": -1}
BARS = re.compile(r"bars:([1-9]\d{0,2})")
OPERAND = "signal params"


def _within(value, timeframe):
    if value is None:
        return None
    if match := BARS.fullmatch(str(value)):
        if timeframe is None:
            raise StudyError("A signal without a timeframe needs a validity such as 3d")
        return f"bars:{int(match[1])}"
    engine._duration(value, "validity window")
    return value


def _leaf(registry, history, raw, defaults):
    """One condition in the engine's form, plus crossings, a second signal and bar windows."""
    definition = registry.find(registry.signals, raw.get("signal"))
    crossing = raw.get("op") in CROSSES
    other = raw.get("other")
    window = raw.get("within")
    base = {k: v for k, v in raw.items() if k not in ("within", "other")}
    if window is not None and definition.kind != EVENT and not crossing:
        raise StudyError("Only events and crossings have a validity window")
    if definition.kind == FEATURE and (crossing or other):
        if raw.get("op") not in {**engine.COMPARE, **CROSSES}:
            raise StudyError(f"{definition.id} needs a comparison")
        base.update(op=engine.KNOWN)
        base.pop("value", None)
    elif crossing or other is not None:
        raise StudyError(f"{definition.id} has no numeric value to compare")
    resolved = engine._condition(registry, history, base, defaults)
    if definition.kind == EVENT or crossing:
        resolved["within"] = _within(window, resolved["timeframe"])
        resolved.pop("max_age", None)
    if definition.kind == FEATURE and (crossing or other):
        resolved["op"] = raw["op"]
        if other is None:
            resolved["value"] = engine._number(raw.get("value"), "value")
        else:
            if "value" in raw:
                raise StudyError(
                    "Compare with a value or with another signal, not both"
                )
            engine._known(other, OPERAND, "compared signal")
            second = engine._condition(
                registry,
                history,
                dict(
                    other,
                    op=engine.KNOWN,
                    instrument=resolved["instrument"],
                    **(dict(timeframe=resolved["timeframe"]) if resolved["timeframe"] else {}),
                ),
                defaults,
            )  # fmt: skip
            if registry.signals[second["signal"]].kind != FEATURE:
                raise StudyError(f"{second['signal']} has no numeric value to compare")
            resolved["other"] = {name: second[name] for name in OPERAND.split()}
    return resolved


def resolve(registry, history, raw, defaults, depth=1):
    """Validate a tree and fill its defaults. The result is itself a valid tree."""
    if not isinstance(raw, dict):
        raise StudyError("A condition is a JSON object")
    kinds = {"all", "any"} & set(raw)
    if not kinds:
        return _leaf(registry, history, raw, defaults)
    if len(raw) != 1:
        raise StudyError("A group holds either all or any")
    kind = kinds.pop()
    if depth > MAX_DEPTH:
        raise StudyError(f"Nest groups up to {MAX_DEPTH} levels")
    if not isinstance(raw[kind], list) or not raw[kind]:
        raise StudyError("A group needs at least one condition")
    group = {
        kind: [resolve(registry, history, r, defaults, depth + 1) for r in raw[kind]]
    }
    if len(list(leaves(group))) > MAX_CONDITIONS:
        raise StudyError(f"Use up to {MAX_CONDITIONS} conditions")
    return group


def leaves(tree):
    """Conditions in reading order."""
    for kind in ("all", "any"):
        if kind in tree:
            for child in tree[kind]:
                yield from leaves(child)
            return
    yield tree


@dataclass
class Evaluated:
    """Truth of a tree at each instant, with the evidence of every condition in order.

    ``fresh`` marks instants at which one of its events became known.
    """

    truth: np.ndarray
    fresh: np.ndarray
    parts: list = field(
        default_factory=list
    )  # (condition, observations, truth, index, reason)

    def evidence(self, i):
        """The observation behind every condition at one instant."""
        rows = []
        for _, observations, truth, index, _ in self.parts:
            j = int(index[i])
            rows.append(
                dict(
                    holds=None if truth[i] < 0 else bool(truth[i]),
                    value=engine._finite(observations.value[j]) if j >= 0 else None,
                    event_time=iso(observations.event_time[j]) if j >= 0 else None,
                    computed=iso(observations.computed[j]) if j >= 0 else None,
                )
            )
        return rows


def _difference(first, second, level):
    """The first operand minus the second, on bars where both exist."""
    if second is None:
        return first.event_time, first.available, first.computed, first.expires, first.value - level, first.value  # fmt: skip
    _, a, b = np.intersect1d(first.event_time, second.event_time, return_indices=True)
    return (
        first.event_time[a],
        np.maximum(first.available[a], second.available[b]),
        np.maximum(first.computed[a], second.computed[b]),
        np.minimum(first.expires[a], second.expires[b]),
        first.value[a] - second.value[b],
        first.value[a],
    )


def _compared(condition, first, second):
    """(truth rows as observations, the first operand's values) for one comparison."""
    event, available, computed, expires, gap, value = _difference(
        first, second, condition.get("value", 0.0)
    )
    side = CROSSES.get(condition["op"])
    if side:
        order = np.argsort(event, kind="stable")
        event, available, computed, expires, gap, value = (
            column[order]
            for column in (event, available, computed, expires, gap, value)
        )
        held = ta.crossed(side * gap, 0.0)
        # The previous value must still describe the market when this one arrives.
        joined = np.append(False, expires[:-1] >= event[1:])
        held = np.where(joined, held, np.nan)
        kind = EVENT
    else:
        known = ~np.isnan(gap)
        held = np.where(known, engine.COMPARE[condition["op"]](gap, 0.0), np.nan)
        kind = STATE
    rows = Observations(
        event, available, held, expires, computed, provenance=first.provenance
    )
    order = np.lexsort((event, computed))
    return rows, value[order], kind


def _lead(condition, step):
    own = TIMEFRAMES.get(condition["timeframe"], DAY)
    within = condition.get("within")
    if within and within.startswith("bars:"):
        held = 2 * int(within[5:]) * own
    else:
        held = duration(within) if within else 0
    return held + 5 * max(own, step) + 5 * DAY


def _window(condition, observations, at, default):
    """Nanoseconds before each instant in which an event still counts."""
    within = condition.get("within")
    if not within:
        return default
    if not within.startswith("bars:"):
        return duration(within)
    count = int(within[5:])
    newest = alignment.latest(observations.event_time, observations.computed, at)
    before = np.maximum(newest - count, 0)
    known = observations.computed[before] if len(observations.value) else at - 1
    return np.where(newest >= count, np.maximum(at - known, 1), default)


def _condition(registry, history, condition, at, default, start, end, step):
    first = start - _lead(condition, step)
    observed = engine.observe(registry, history, condition, first, end)
    definition = registry.signals[condition["signal"]]
    second = condition.get("other")
    if definition.kind == FEATURE and (second or condition["op"] in CROSSES):
        if second:
            second = engine.observe(
                registry, history, dict(condition, **second), first, end
            )
        rows, value, kind = _compared(condition, observed, second)
        definition = type("Derived", (), dict(kind=kind, id=condition["signal"]))
        rows = rows.validated(definition)
        condition = dict(condition, value=True)
    else:
        rows, value = observed, observed.value
    window = _window(condition, rows, at, default)
    if definition.kind == EVENT:
        truth, index, reason = alignment.occurred(rows, at, window)
        # Without a hit, show the latest value that was checked.
        latest = alignment.latest(rows.event_time, rows.computed, at)
        index = np.where(index >= 0, index, latest)
    else:
        truth, index, reason = engine.evaluate_condition(
            definition, condition, rows, at, window
        )
    shown = Observations(
        rows.event_time, rows.available, value, rows.expires, rows.computed,
        provenance=rows.provenance,
    )  # fmt: skip
    return shown, truth, index, reason, definition.kind == EVENT


def evaluate(registry, history, tree, at, default, start, end, step):
    """Evaluate a tree at ``at``. ``default`` is the event window of each instant."""
    for kind in ("all", "any"):
        if kind not in tree:
            continue
        children = [
            evaluate(registry, history, child, at, default, start, end, step)
            for child in tree[kind]
        ]
        table = np.array([child.truth for child in children])
        decided = (table == (0 if kind == "all" else 1)).any(axis=0)
        unknown = (table < 0).any(axis=0)
        truth = np.where(decided, kind == "any", np.where(unknown, -1, kind == "all"))
        fresh = np.any([child.fresh for child in children], axis=0)
        parts = [part for child in children for part in child.parts]
        return Evaluated(truth.astype(int), fresh, parts)
    try:
        found = _condition(registry, history, tree, at, default, start, end, step)
    except Unavailable as error:
        raise Unavailable(f"{tree['signal']}: {error}") from error
    observations, truth, index, reason, event = found
    fresh = np.zeros(len(at), bool)
    if event and len(observations.value):
        fresh = (truth == 1) & (observations.computed[index] > at - default)
    return Evaluated(truth, fresh, [(tree, observations, truth, index, reason)])
