"""Point-in-time evaluation of registered signals against forward outcomes."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
import math
import re

import numpy as np

from backend.analytics.events.reactions.study import StudyError

from ..saved import digest
from ..studies import conditional_comparison, stats
from . import alignment, outcomes
from .model import (
    EVENT,
    FEATURE,
    RECONSTRUCTED,
    STATE,
    Anchors,
    Request,
    resolve_params,
)
from .timeline import DAY, MINUTE, SECOND, TIMEFRAMES, duration, iso, nanoseconds

VERSION = 1
MAX_INSTANTS = 2_000_000
MAX_CONDITIONS = 8
MAX_MEASURES = 64
MAX_ROWS = 500
KNOWN = "known"  # holds whenever the feature has a value
INSTRUMENT = re.compile(r"[A-Za-z0-9][\w.:/@-]{0,79}")
SESSION_MARKETS = ("futures:", "equity:")
COMPARE = {
    ">": np.greater,
    ">=": np.greater_equal,
    "<": np.less,
    "<=": np.less_equal,
}


def _known(raw, allowed, name):
    if not isinstance(raw, dict) or set(raw) - set(allowed.split()):
        raise StudyError(f"Unknown field in {name}")
    return raw


def _duration(value, name):
    try:
        return duration(value)
    except ValueError as error:
        raise StudyError(f"Invalid {name}") from error


def _instant(value, name):
    try:
        return nanoseconds(value)
    except (TypeError, ValueError, AttributeError) as error:
        raise StudyError(f"Invalid {name}") from error


def _instrument(value):
    if not isinstance(value, str) or not INSTRUMENT.fullmatch(value):
        raise StudyError("Invalid instrument")
    return value


def _number(value, name):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
    ):
        raise StudyError(f"Invalid {name}")
    return float(value)


def _condition(registry, history, raw, defaults):
    _known(
        raw, "signal params instrument timeframe op value within max_age", "condition"
    )
    definition = registry.find(registry.signals, raw.get("signal"))
    instrument = history.resolve(
        _instrument(raw.get("instrument", defaults["instrument"]))
    )
    if definition.instruments and instrument not in definition.instruments:
        raise StudyError(f"{definition.id} does not support {instrument}")
    timeframe = None
    if definition.timeframes:
        timeframe = raw.get("timeframe", defaults["timeframe"])
        if timeframe not in definition.timeframes:
            raise StudyError(f"{definition.id} does not support {timeframe} bars")
    elif raw.get("timeframe"):
        raise StudyError(f"{definition.id} has its own clock and takes no timeframe")
    result = dict(
        signal=definition.id,
        params=resolve_params(definition, raw.get("params")),
        instrument=instrument,
        timeframe=timeframe,
        max_age=raw.get("max_age"),
    )
    if result["max_age"] is not None:
        _duration(result["max_age"], "max_age")
    if definition.kind == EVENT:
        _known(raw, "signal params instrument timeframe within", "event condition")
        del result["max_age"]
        result["within"] = raw.get("within")
        if result["within"] is not None:
            _duration(result["within"], "within")
    elif definition.kind == STATE:
        result["value"] = raw.get("value", True)
        if not isinstance(result["value"], bool) or "op" in raw or "within" in raw:
            raise StudyError("A state condition takes a true or false value")
    elif raw.get("op") == KNOWN:
        if "value" in raw or "within" in raw:
            raise StudyError(f"{definition.id} takes no value with {KNOWN}")
        result["op"] = KNOWN
    else:
        if raw.get("op") not in COMPARE or "within" in raw:
            raise StudyError(
                f"{definition.id} needs {KNOWN} or one of {' '.join(COMPARE)}"
            )
        result.update(op=raw["op"], value=_number(raw.get("value"), "value"))
    return result


def resolve(registry, history, raw):
    """Validate a study and fill every default, so that the result can be reproduced."""
    _known(
        raw,
        "instrument timeframe price_timeframe from to clock conditions horizons outcomes "
        "side max_entry_delay strategy as_of availability",
        "study",
    )
    instrument = history.resolve(_instrument(raw.get("instrument")))
    timeframe = raw.get("timeframe", "1d")
    price = raw.get("price_timeframe", timeframe)
    if timeframe not in TIMEFRAMES or price not in TIMEFRAMES:
        raise StudyError(f"Choose a timeframe from {', '.join(TIMEFRAMES)}")
    start = _instant(raw.get("from"), "from")
    end = min(_instant(raw.get("to", iso(history.as_of)), "to"), history.as_of)
    if not start < end:
        raise StudyError("The study range is empty")
    conditions = raw.get("conditions")
    if not isinstance(conditions, list) or not 1 <= len(conditions) <= MAX_CONDITIONS:
        raise StudyError(f"Use 1 to {MAX_CONDITIONS} conditions")
    defaults = dict(instrument=instrument, timeframe=timeframe)
    conditions = [_condition(registry, history, row, defaults) for row in conditions]
    clock = _known(raw.get("clock") or {"type": "signal"}, "type step", "clock")
    if clock.get("type") == "grid":
        if _duration(clock.get("step"), "clock step") < TIMEFRAMES[price]:
            raise StudyError("The evaluation grid cannot be finer than the price bars")
    elif clock.get("type") != "signal" or "step" in clock:
        raise StudyError("Use a signal clock, or a grid clock with a step")
    horizons = raw.get("horizons")
    measures = raw.get("outcomes") or [{"outcome": "forward.return"}]
    if (
        not isinstance(horizons, list)
        or not isinstance(measures, list)
        or not 1 <= len(horizons) * len(measures) <= MAX_MEASURES
    ):
        raise StudyError(f"Use 1 to {MAX_MEASURES} combinations of horizon and outcome")
    for text in horizons:
        horizon = outcomes.Horizon.parse(text)
        if horizon.mode == "elapsed":
            if horizon.count < TIMEFRAMES[price]:
                raise StudyError(f"{text} needs finer price bars")
            if price in ("1d", "1w") and instrument.startswith(SESSION_MARKETS):
                raise StudyError("Daily session prices need sessions:N or bars:N")
    resolved = []
    for row in measures:
        _known(row, "outcome params", "outcome")
        definition = registry.find(registry.outcomes, row.get("outcome"))
        resolved.append(
            dict(
                outcome=definition.id,
                params=resolve_params(definition, row.get("params")),
            )
        )
    side = raw.get("side", "long")
    if side not in ("long", "short"):
        raise StudyError("Choose long or short")
    delay = raw.get("max_entry_delay")
    if delay is None:
        delay = f"{max(TIMEFRAMES[price], 5 * MINUTE) // SECOND}s"
    _duration(delay, "max_entry_delay")
    # The resolved configuration is itself a valid request that repeats the study.
    config = {
        "instrument": instrument,
        "timeframe": timeframe,
        "price_timeframe": price,
        "from": iso(start),
        "to": iso(end),
        "as_of": iso(history.as_of),
        "availability": history.availability,
        "clock": dict(clock),
        "conditions": conditions,
        "horizons": horizons,
        "outcomes": resolved,
        "side": side,
        "max_entry_delay": delay,
    }
    if raw.get("strategy") is not None:
        strategy = _known(raw["strategy"], "horizon cost_bps", "strategy")
        horizon = strategy.get("horizon", horizons[0])
        if horizon not in horizons:
            raise StudyError("The strategy horizon must be one of the study horizons")
        cost = _number(strategy.get("cost_bps", 0), "cost_bps")
        if not 0 <= cost <= 1000:
            raise StudyError("Costs must be between 0 and 1,000 basis points")
        config["strategy"] = dict(horizon=horizon, cost_bps=cost)
    return config


@dataclass
class Study:
    """Everything measured by one run, as arrays, for further analysis in plugins.

    ``truth`` is 1, 0 or -1 for unknown, per instant. ``matches`` holds the same per
    condition with the index of the observation used and a reason code.
    ``measures`` maps (horizon, outcome position) to ``OutcomeValues``.
    """

    config: dict
    observations: list
    anchors: Anchors
    truth: np.ndarray
    matches: list
    measures: dict = field(default_factory=dict)


def observe(registry, history, condition, start, end):
    """Evaluate one signal once per run and validate what it returned."""
    definition = registry.signals[condition["signal"]]
    key = "signal", digest(
        [condition[name] for name in ("signal", "instrument", "timeframe", "params")]
    ), start, end  # fmt: skip
    request = Request(
        condition["instrument"], condition["timeframe"], dict(condition["params"]), start, end
    )  # fmt: skip
    return history.cached(
        key, lambda: definition.evaluate(history, request).validated(definition)
    )


def evaluate_condition(definition, condition, observations, at, window):
    """(truth, observation index, reason code) at each instant."""
    if definition.kind == EVENT:
        width = duration(condition["within"]) if condition["within"] else window
        return alignment.occurred(observations, at, width)
    value, index, reason = alignment.current(observations, at)
    if condition["max_age"]:
        age = at - observations.event_time[np.maximum(index, 0)] if len(value) and len(observations.value) else 0  # fmt: skip
        stale = (reason == 0) & (age > duration(condition["max_age"]))
        reason = np.where(stale, 2, reason)
    if definition.kind == FEATURE and condition["op"] == KNOWN:
        held = np.ones(len(at))
    elif definition.kind == FEATURE:
        held = COMPARE[condition["op"]](value, condition["value"])
    else:
        held = value == float(condition["value"])
    return np.where(reason == 0, held.astype(int), -1), index, reason


def price_anchors(path, at, targets, sign, max_delay):
    """Freeze the reference and the first executable price of every instant."""
    count = len(at)
    if not len(path):
        blank = np.full(count, np.nan)
        zero = np.zeros(count, np.int64)
        return Anchors(at, blank, zero, zero - 1, blank, zero, path, targets, sign)
    entry = np.searchsorted(path.start, at, "left")
    found = entry < len(path)
    entry = np.minimum(entry, len(path) - 1)
    begin = np.maximum(path.start[entry], at)
    waited = begin - at - path.closed.between(at, begin)
    found &= waited <= max_delay
    if path.observed is not None:
        found &= path.missing(at, begin) <= 0
    seen = np.searchsorted(path.end, at, "right") - 1
    held = np.maximum(seen, 0)
    joined = found & (seen >= 0) & (path.segment[held] == path.segment[entry])
    return Anchors(
        time=at,
        reference=np.where(
            joined, path.adjusted("close")[held] - path.offset[entry], np.nan
        ),
        reference_time=np.where(joined, path.end[held], 0),
        entry=np.where(found, entry, -1),
        entry_price=np.where(found, path.open[entry], np.nan),
        entry_time=np.where(found, path.start[entry], 0),
        path=path,
        targets=targets,
        sign=sign,
    )


def _instants(config, definitions, observed, path, start, end):
    """(times, row of the first signal for each time or None, default event window)"""
    if config["clock"]["type"] == "grid":
        step = duration(config["clock"]["step"])
        if (end - start) // step > MAX_INSTANTS:
            raise StudyError("The evaluation grid is too fine for this range")
        at = np.arange(-(-start // step) * step, end, step, dtype=np.int64)
        return at[~path.closed.contains(at)], None, step
    first = observed[0]
    chosen = (first.computed >= start) & (first.computed < end)
    if definitions[0].kind == EVENT and first.targets is not None:
        # Every event keeps its own identity, even when several share one instant.
        rows = np.flatnonzero(chosen & (first.computed < first.expires))
        return first.computed[rows], rows, 1
    return np.unique(first.computed[chosen]), None, 1


def study(registry, history, raw):
    """Evaluate the conditions at every instant and measure each forward outcome."""
    config = resolve(registry, history, raw)
    start, end = nanoseconds(config["from"]), nanoseconds(config["to"])
    definitions = [registry.signals[row["signal"]] for row in config["conditions"]]
    step = TIMEFRAMES[config["timeframe"]]
    observed = []
    for condition in config["conditions"]:
        own = TIMEFRAMES.get(condition["timeframe"], DAY)
        within = duration(condition["within"]) if condition.get("within") else 0
        lead = within + 5 * max(own, step) + 5 * DAY
        observed.append(observe(registry, history, condition, start - lead, end))
    path = history.bars(
        config["instrument"],
        config["price_timeframe"],
        start - 5 * DAY,
        end + _reach(config),
    )
    at, rows, window = _instants(config, definitions, observed, path, start, end)
    if len(at) > MAX_INSTANTS:
        raise StudyError("The study has too many evaluation instants")
    matches = []
    for position, item in enumerate(zip(definitions, config["conditions"], observed)):
        if rows is not None and position == 0:
            value = observed[0].value[rows]
            unknown = np.isnan(value)
            truth = np.where(unknown, -1, value == 1).astype(int)
            matches.append((truth, rows, np.where(unknown, 3, 0)))
        else:
            matches.append(evaluate_condition(*item, at, window))
    table = np.array([match[0] for match in matches])
    truth = np.where(
        (table == 0).any(axis=0), 0, np.where((table < 0).any(axis=0), -1, 1)
    )
    result = Study(
        config=config,
        observations=observed,
        anchors=price_anchors(
            path,
            at,
            _targets(observed, matches, truth),
            1 if config["side"] == "long" else -1,
            duration(config["max_entry_delay"]),
        ),
        truth=truth,
        matches=matches,
    )
    for horizon in config["horizons"]:
        for position, row in enumerate(config["outcomes"]):
            result.measures[horizon, position] = measure(
                registry, history, result.anchors, row, horizon, config
            )
    return result


def current(registry, history, raw):
    """The observation of each condition in force now, or why there is none."""
    _known(raw, "instrument timeframe conditions as_of availability", "request")
    defaults = dict(
        instrument=history.resolve(_instrument(raw.get("instrument"))),
        timeframe=raw.get("timeframe", "1d"),
    )
    conditions = raw.get("conditions")
    if not isinstance(conditions, list) or not 1 <= len(conditions) <= MAX_CONDITIONS:
        raise StudyError(f"Use 1 to {MAX_CONDITIONS} conditions")
    at, rows = np.array([history.as_of]), []
    for item in conditions:
        condition = _condition(registry, history, item, defaults)
        definition = registry.signals[condition["signal"]]
        if "current" not in definition.evaluation:
            raise StudyError(f"{definition.id} supports historical evaluation only")
        own = TIMEFRAMES.get(condition["timeframe"], DAY)
        window = duration(condition["within"]) if condition.get("within") else own
        begin = history.as_of - window - 5 * own - 5 * DAY
        observed = observe(registry, history, condition, begin, history.as_of)
        truth, index, reason = evaluate_condition(
            definition, condition, observed, at, window
        )
        i = int(index[0])
        rows.append(
            dict(
                condition,
                holds=None if truth[0] < 0 else bool(truth[0]),
                missing=alignment.REASONS[int(reason[0])] or None,
                value=_finite(observed.value[i]) if i >= 0 else None,
                event_time=iso(observed.event_time[i]) if i >= 0 else None,
                computed=iso(observed.computed[i]) if i >= 0 else None,
                provenance=observed.provenance,
            )
        )
    return dict(
        as_of=iso(history.as_of), availability=history.availability, conditions=rows
    )


def _reach(config):
    """Calendar time to load beyond the last instant for the longest horizon."""
    longest = 0
    for text in config["horizons"]:
        horizon = outcomes.Horizon.parse(text)
        unit = {
            "elapsed": 1,
            "bars": TIMEFRAMES[config["price_timeframe"]],
            "sessions": DAY,
        }[horizon.mode]
        longest = max(longest, horizon.count * unit)
    return 2 * longest + 10 * DAY


def _targets(observed, matches, truth):
    """The recorded target of the first condition that has one, copied at the event."""
    for observations, (_, index, _) in zip(observed, matches):
        if observations.targets is not None:
            return [
                deepcopy(observations.targets[i]) if match == 1 and i >= 0 else None
                for match, i in zip(truth.tolist(), index.tolist())
            ]
    return [None] * len(truth)


def measure(registry, history, anchors, row, horizon, config):
    """Run one outcome and check what a plugin returned."""
    definition = registry.outcomes[row["outcome"]]
    request = Request(
        config["instrument"],
        config["price_timeframe"],
        dict(row["params"]),
        nanoseconds(config["from"]),
        nanoseconds(config["to"]),
        horizon,
    )
    result = definition.evaluate(history, anchors, request)
    value = np.asarray(result.value, float)
    resolved = np.asarray(result.resolved, np.int64)
    reason = np.array(result.reason, object)
    if not len(value) == len(resolved) == len(reason) == len(anchors):
        raise StudyError(f"{definition.id} returned columns of different lengths")
    value = np.where(np.isfinite(value), value, np.nan)
    if (~np.isnan(value) & (resolved < anchors.time)).any():
        raise StudyError(f"{definition.id} resolved before its evaluation instant")
    late = ~np.isnan(value) & (resolved > history.as_of)
    value[late], reason[late] = np.nan, outcomes.UNRESOLVED
    reason[np.isnan(value) & (reason == "")] = "undefined"
    return outcomes.OutcomeValues(value, resolved, reason)


def _finite(value):
    return float(value) if np.isfinite(value) else None


def _reasons(reasons):
    return dict(sorted(Counter(r for r in reasons.tolist() if r).items()))


def compare(result, horizon, position):
    """Matched instants against every instant where the condition was known to be false."""
    values = result.measures[horizon, position]
    known = (result.truth >= 0) & ~np.isnan(values.value)
    matched = result.truth == 1
    summary = dict(
        matched=stats(values.value[known & matched].tolist()),
        baseline=stats(values.value[known].tolist()),
        missing=dict(
            matched=_reasons(values.reason[matched]),
            nonmatched=_reasons(values.reason[result.truth == 0]),
        ),
    )
    # Instants that share an entry bar are one trade, so they count once in inference.
    sample = {}
    entries = result.anchors.entry
    for i in np.flatnonzero(known & (entries >= 0)):
        entry = int(entries[i])
        if entry not in sample or (matched[i] and not sample[entry][1]):
            sample[entry] = entry, bool(matched[i]), float(values.value[i])
    if sample:
        stop, reason = outcomes.exits(result.anchors, horizon)
        usable = known & (reason == "") & (entries >= 0)
        bars = int((stop - entries)[usable].max()) + 1 if usable.any() else 1
        summary.update(
            conditional_comparison([sample[key] for key in sorted(sample)], bars),
            horizon_bars=bars,
        )
    return summary


def simulate(result):
    """One position at a time, entered at the first executable price, held to the horizon."""
    settings = result.config["strategy"]
    anchors = result.anchors
    path = anchors.path
    gain = outcomes.forward_return(anchors, settings["horizon"])
    trades, skipped, free = [], Counter(), -1
    equity = peak = 1.0
    drawdown = 0.0
    if len(path):
        stop, _ = outcomes.exits(anchors, settings["horizon"])
    for i in np.flatnonzero(result.truth == 1):
        if anchors.entry[i] <= free and anchors.entry[i] >= 0:
            skipped["position_open"] += 1
            continue
        if np.isnan(gain.value[i]):
            skipped[gain.reason[i]] += 1
            continue
        held = path.contract[anchors.entry[i] : int(stop[i]) + 1]
        # Each roll closes one contract and opens the next.
        rolls = int((held[1:] != held[:-1]).sum())
        net = gain.value[i] - 2 * (1 + rolls) * settings["cost_bps"] / 100
        equity *= max(0.0, 1 + net / 100)
        peak = max(peak, equity)
        drawdown = min(drawdown, equity / peak - 1)
        free = int(stop[i])
        trades.append(
            dict(
                signal=iso(anchors.time[i]),
                entry=iso(anchors.entry_time[i]),
                exit=iso(path.end[free]),
                contract=path.contract[anchors.entry[i]],
                rolls=rolls,
                net_return=net,
            )
        )
    return dict(
        settings,
        summary=stats([trade["net_return"] for trade in trades]),
        total_return=100 * (equity - 1),
        closed_trade_drawdown=100 * drawdown,
        skipped=dict(sorted(skipped.items())),
        trades=trades[-MAX_ROWS:],
        note=("" if settings["cost_bps"] else "No trading costs are included. ")
        + "Fixed holding period and collateralized compounding. Costs apply to each side and again to both sides of a contract roll. Funding of perpetual futures is not included. Drawdown is measured between closed trades. Trades with a missing exit are skipped, not assumed flat.",
    )


def _condition_report(registry, condition, observations, match):
    truth, _, reason = match
    known = ~np.isnan(observations.value)
    return dict(
        condition,
        kind=registry.signals[condition["signal"]].kind,
        observations=len(observations.value),
        known=int(known.sum()),
        first=iso(observations.event_time[known].min()) if known.any() else None,
        last=iso(observations.event_time[known].max()) if known.any() else None,
        true=int((truth == 1).sum()),
        false=int((truth == 0).sum()),
        missing=_reasons(np.array(alignment.REASONS, object)[reason * (truth < 0)]),
        provenance=observations.provenance,
    )


def _rows(result):
    anchors, rows = result.anchors, []
    for i in np.flatnonzero(result.truth == 1)[-MAX_ROWS:]:
        signals = []
        for observations, (_, index, _) in zip(result.observations, result.matches):
            j = index[i]
            signals.append(
                dict(
                    event_time=iso(observations.event_time[j]),
                    available=iso(observations.available[j]),
                    computed=iso(observations.computed[j]),
                    value=_finite(observations.value[j]),
                )
            )
        entered = anchors.entry[i] >= 0
        rows.append(
            dict(
                evaluated=iso(anchors.time[i]),
                signals=signals,
                reference_price=_finite(anchors.reference[i]),
                reference_time=iso(anchors.reference_time[i])
                if anchors.reference_time[i]
                else None,
                entry_price=_finite(anchors.entry_price[i]),
                entry_time=iso(anchors.entry_time[i]) if entered else None,
                contract=anchors.path.contract[anchors.entry[i]] if entered else None,
                target=anchors.targets[i],
                outcomes=[
                    _finite(values.value[i])
                    if not values.reason[i]
                    else values.reason[i]
                    for values in result.measures.values()
                ],
            )
        )
    return rows


def path_coverage(path):
    if not len(path):
        return dict(bars=0)
    timely = path.available < path.expires
    return dict(
        bars=len(path),
        # Bars that were known before the next one was due. Backfilled bars are not.
        timely=int(timely.sum()),
        first_timely=iso(path.start[timely][0]) if timely.any() else None,
        first=iso(path.start[0]),
        last=iso(path.end[-1]),
        continuous_runs=len(np.unique(path.segment)),
        contracts=len(set(path.contract)),
        provenance=path.provenance,
    )


def run(registry, history, raw):
    """A JSON-ready study. The same inputs, configuration and code give the same digest."""
    result = study(registry, history, raw)
    config, truth = result.config, result.truth
    data = dict(
        config=config,
        config_sha256=digest(config),
        methodology=_methodology(registry, config),
        coverage=dict(
            instants=len(truth),
            matched=int((truth == 1).sum()),
            nonmatched=int((truth == 0).sum()),
            unknown=int((truth < 0).sum()),
            prices=path_coverage(result.anchors.path),
            conditions=[
                _condition_report(registry, *item)
                for item in zip(
                    config["conditions"], result.observations, result.matches
                )
            ],
        ),
        results=[
            dict(
                horizon=horizon,
                **config["outcomes"][position],
                **compare(result, horizon, position),
            )
            for horizon, position in result.measures
        ],
        rows=_rows(result),
        notes=_notes(history),
    )
    if "strategy" in config:
        data["strategy"] = simulate(result)
    return dict(data, result_sha256=digest(data))


def _methodology(registry, config):
    """Versions that must match before two results can be compared."""
    signals = {row["signal"] for row in config["conditions"]}
    measures = {row["outcome"] for row in config["outcomes"]}
    return dict(
        engine=VERSION,
        signals={key: registry.signals[key].version for key in sorted(signals)},
        outcomes={key: registry.outcomes[key].version for key in sorted(measures)},
    )


def _notes(history):
    notes = [
        "Unknown instants are excluded. They are never counted as a signal that did not occur.",
        "Forward windows start at the open of the first complete price bar after the evaluation instant.",
    ]
    if history.availability == RECONSTRUCTED:
        notes.append(
            "Reconstructed availability assumes each market bar was usable at its close and may contain later corrections."
        )
    return notes
