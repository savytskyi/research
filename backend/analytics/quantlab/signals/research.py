"""Research on one registered signal across instruments, timeframes and horizons.

``run`` answers three questions with the same engine and the same statistics:
``signal`` studies the occurrences of one signal, ``feature`` relates the size of a
numeric feature to what followed, and ``matrix`` compares one signal across
instruments and signal timeframes.
"""

from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from backend.analytics.events.reactions.study import StudyError
from backend.analytics.positioning_research.stats import bh, holm

from ..saved import digest
from . import engine, inference, outcomes
from .model import EVENT, FEATURE, STATE, Unavailable, resolve_params
from .timeline import DAY, HOUR, TIMEFRAMES, iso, nanoseconds

VERSION = 1
MODES = ("signal", "feature", "matrix")
FIELDS = (
    "mode instruments signal params condition timeframes horizons outcome side from to "
    "as_of availability holdout_from bins"
)
MAX_INSTRUMENTS = 16
MAX_HORIZONS = 12
MAX_OCCURRENCES = 50_000
EVENT_WIDTH = 20
MAX_WINDOW_BARS = 5000
DEFAULT_START = "1990-01-01"
RETURN = "forward.return"
INTRADAY = ("5m", "15m", "30m", "1h", "2h", "4h", "1d")
SESSIONS = tuple(f"sessions:{count}" for count in (1, 3, 5, 10, 20))
DAYS = ("4h", "1d", "3d", "7d", "14d", "30d")
WEEKS = tuple(f"bars:{count}" for count in (1, 2, 4, 8))
RANGES = {"0-100": [20, 30, 40, 50, 60, 70, 80]}
BEFORE_PRICES = "before_price_history"


def _choice(raw, name, allowed, default):
    value = raw.get(name, default)
    if value not in allowed:
        raise StudyError(f"Choose {name} from {', '.join(allowed)}")
    return value


def _list(raw, name, limit):
    value = raw.get(name)
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= limit
        or not all(isinstance(item, str) for item in value)
    ):
        raise StudyError(f"Choose 1 to {limit} {name}")
    return list(dict.fromkeys(value))


def _bins(raw, unit):
    default = RANGES.get(unit)
    raw = raw or (
        dict(type="edges", edges=default) if default else dict(type="quantile", count=5)
    )
    if not isinstance(raw, dict) or set(raw) - {"type", "count", "edges"}:
        raise StudyError("Invalid bins")
    if raw.get("type") == "edges":
        edges = raw.get("edges")
        if not isinstance(edges, list) or not 1 <= len(edges) <= 24:
            raise StudyError("Use 1 to 24 bin edges")
        edges = [engine._number(edge, "bin edge") for edge in edges]
        if edges != sorted(set(edges)):
            raise StudyError("Bin edges must increase")
        return dict(type="edges", edges=edges)
    count = raw.get("count", 5)
    if (
        raw.get("type") not in ("quantile", "width")
        or not isinstance(count, int)
        or not 2 <= count <= 20
    ):
        raise StudyError("Use 2 to 20 quantile or width bins, or bin edges")
    return dict(type=raw["type"], count=count)


def _condition(definition, raw, mode):
    """What counts as an occurrence, in the engine's condition fields."""
    if mode == "feature":
        if definition.kind != FEATURE:
            raise StudyError(
                f"{definition.id} has no numeric value. Use signal research."
            )
        if raw:
            raise StudyError("Feature research takes bins, not a condition")
        return dict(op=engine.KNOWN)
    raw = raw or {}
    if not isinstance(raw, dict):
        raise StudyError("Invalid condition")
    if definition.kind == EVENT:
        if raw:
            raise StudyError(f"{definition.id} is an event and takes no condition")
        return {}
    if definition.kind == STATE:
        if set(raw) - {"value"} or not isinstance(raw.get("value", True), bool):
            raise StudyError("A state takes a true or false value")
        return dict(value=raw.get("value", True))
    if set(raw) != {"op", "value"} or raw["op"] not in engine.COMPARE:
        raise StudyError(
            f"{definition.id} is a number. Add a condition such as >= 70, or use feature research."
        )
    return dict(op=raw["op"], value=engine._number(raw["value"], "value"))


def resolve(registry, history, raw):
    """Validate a request and fill its defaults. The result repeats the research."""
    if not isinstance(raw, dict) or set(raw) - set(FIELDS.split()):
        raise StudyError("Unknown field in the research request")
    mode = _choice(raw, "mode", MODES, "signal")
    definition = registry.find(registry.signals, raw.get("signal"))
    names = _list(raw, "instruments", MAX_INSTRUMENTS)
    instruments = list(
        dict.fromkeys(history.resolve(engine._instrument(name)) for name in names)
    )
    timeframes = []
    if definition.timeframes:
        timeframes = _list(
            raw, "timeframes", len(TIMEFRAMES) if mode == "matrix" else 1
        )
        if set(timeframes) - set(definition.timeframes):
            raise StudyError(f"{definition.id} supports {', '.join(definition.timeframes)}")  # fmt: skip
        timeframes.sort(key=TIMEFRAMES.get)
    elif raw.get("timeframes"):
        raise StudyError(f"{definition.id} has its own clock and takes no timeframe")
    horizons = None  # each instrument gets its own defaults
    if raw.get("horizons") is not None or mode == "matrix":
        horizons = _list(raw, "horizons", 1 if mode == "matrix" else MAX_HORIZONS)
        for text in horizons:
            outcomes.Horizon.parse(text)
    chosen = raw.get("outcome") or dict(outcome=RETURN)
    if not isinstance(chosen, dict) or set(chosen) - {"outcome", "params"}:
        raise StudyError("Invalid outcome")
    outcome = registry.find(registry.outcomes, chosen.get("outcome"))
    start = engine._instant(raw.get("from") or DEFAULT_START, "from")
    end = min(engine._instant(raw.get("to") or iso(history.as_of), "to"), history.as_of)
    if not start < end:
        raise StudyError("The research range is empty")
    config = {
        "mode": mode,
        "instruments": instruments,
        "signal": definition.id,
        "params": resolve_params(definition, raw.get("params")),
        "timeframes": timeframes,
        "outcome": dict(
            outcome=outcome.id, params=resolve_params(outcome, chosen.get("params"))
        ),
        "side": _choice(raw, "side", ("long", "short"), "long"),
        "from": iso(start),
        "to": iso(end),
        "as_of": iso(history.as_of),
        "availability": history.availability,
    }
    condition = _condition(definition, raw.get("condition"), mode)
    if horizons:
        config["horizons"] = horizons
    if mode == "feature":
        config["bins"] = _bins(raw.get("bins"), definition.unit)
    elif raw.get("bins"):
        raise StudyError("Bins apply to feature research")
    elif condition:
        config["condition"] = condition
    if raw.get("holdout_from"):
        cut = engine._instant(raw["holdout_from"], "holdout_from")
        if not start < cut < end:
            raise StudyError("The holdout must start inside the research range")
        config["holdout_from"] = iso(cut)
    return config


def session_market(instrument):
    return instrument.startswith(engine.SESSION_MARKETS + ("depth:",))


def default_horizons(history, instrument, timeframe):
    """Horizons on the scale of the signal that the instrument's bars can measure."""
    if timeframe == "1w":
        return WEEKS
    if timeframe in (None, "1d"):
        return SESSIONS if session_market(instrument) else DAYS
    finest = TIMEFRAMES[history.timeframes(instrument)[0]]
    held = tuple(h for h in INTRADAY if outcomes.duration(h) >= finest)
    return (*held, "sessions:1") if session_market(instrument) else held


def price_timeframe(history, instrument, timeframe, horizon, detailed):
    """The coarsest price bars that measure the horizon exactly from the signal's close.

    Coarse bars reach further back and hold the same extremes. ``detailed`` outcomes
    depend on the path inside the window and need at least twelve bars of it.
    """
    native = history.timeframes(instrument)
    horizon = outcomes.Horizon.parse(horizon)
    daily = "1d" if "1d" in native else None
    # Intraday buckets follow UTC. Only bars up to an hour meet a New York close.
    aligned = [name for name in native if TIMEFRAMES[name] <= HOUR]
    if horizon.mode == "bars":
        name = timeframe or daily or (aligned or native)[-1]
        if name not in native:
            raise Unavailable(f"No stored {name} bars")
        return name
    if horizon.mode == "sessions":
        if timeframe in (None, "1d", "1w") and daily:
            if not detailed or horizon.count >= 5 or not aligned:
                return daily
        usable = [n for n in aligned if not timeframe or TIMEFRAMES[n] <= TIMEFRAMES[timeframe]]  # fmt: skip
        if not usable:
            raise Unavailable("No stored bars that end at the session close")
        return usable[-1]
    if instrument.startswith("equity:"):
        raise Unavailable("Daily bars support session and bar horizons only")
    limit = TIMEFRAMES[timeframe] if timeframe else HOUR
    if session_market(instrument) and limit >= DAY:
        limit = HOUR
    usable = [
        name
        for name in native
        if TIMEFRAMES[name] <= min(limit, horizon.count)
        and horizon.count % TIMEFRAMES[name] == 0
    ]
    if not usable:
        raise Unavailable(f"The finest stored bars are {native[0]}")
    fine = [n for n in usable if 12 * TIMEFRAMES[n] <= horizon.count]
    return (fine or usable[:1])[-1] if detailed else usable[-1]


@dataclass
class Research:
    """One request with everything its analyses share."""

    registry: object
    history: object
    config: dict
    progress: object
    done: int = 0
    total: int = 1
    tests: list = field(default_factory=list)

    @property
    def definition(self):
        return self.registry.signals[self.config["signal"]]

    @property
    def start(self):
        return nanoseconds(self.config["from"])

    @property
    def end(self):
        return nanoseconds(self.config["to"])

    @property
    def sign(self):
        return 1 if self.config["side"] == "long" else -1

    def advance(self, label):
        self.done += 1
        self.progress(self.done, self.total, label)

    def study(self, instrument, timeframe, price, horizons):
        condition = dict(
            signal=self.definition.id,
            params=self.config["params"],
            **self.config.get(
                "condition",
                dict(op=engine.KNOWN) if self.config["mode"] == "feature" else {},
            ),
        )
        return engine.study(
            self.registry,
            self.history,
            {
                "instrument": instrument,
                "timeframe": timeframe or "1d",
                "price_timeframe": price,
                "from": self.config["from"],
                "to": self.config["to"],
                "conditions": [condition],
                "horizons": horizons,
                "side": self.config["side"],
                "outcomes": [
                    self.config["outcome"],
                    dict(outcome="forward.favorable_excursion"),
                    dict(outcome="forward.adverse_excursion"),
                ],
            },
        )


def _every_bar(job, study):
    """Anchors at the start of every price bar in the range, for the unconditional baseline."""
    path = study.anchors.path
    held = path.start[(path.start >= job.start) & (path.start < job.end)]
    return engine.price_anchors(path, held, [None] * len(held), job.sign, 0)


def _missing(study, values):
    reason = values.reason[study.truth == 1]
    path = study.anchors.path
    if len(path):
        early = study.anchors.time[study.truth == 1] < path.start[0]
        reason = np.where(early & (reason != ""), BEFORE_PRICES, reason)
    return dict(sorted(Counter(r for r in reason.tolist() if r).items()))


def _window_bars(anchors, horizon):
    stop, reason = outcomes.exits(anchors, horizon)
    usable = (reason == "") & (anchors.entry >= 0)
    return int((stop - anchors.entry)[usable].max()) + 1 if usable.any() else 1


def _excursions(study, horizon):
    held = study.truth == 1
    result = {}
    for position, name in ((1, "favorable"), (2, "adverse")):
        value = study.measures[horizon, position].value[held]
        value = value[~np.isnan(value)]
        result[name] = (
            dict(
                mean=float(value.mean()),
                median=float(np.median(value)),
                p90=float(np.percentile(value, 90)),
            )
            if len(value)
            else None
        )
    return result


def _split(job, path, rows):
    """(development, holdout) masks. Windows that cross the split belong to neither."""
    cut = nanoseconds(job.config["holdout_from"])
    last = np.minimum(rows.entry + rows.bars - 1, len(path) - 1)
    return path.end[last] <= cut, path.start[rows.entry] >= cut


def _brief(row):
    return {key: row[key] for key in ("signal", "baseline", "excess", "excess_positive")}  # fmt: skip


def horizon_row(job, study, every, horizon, timeframe, detail):
    """Every statistic of one horizon."""
    anchors, path = study.anchors, study.anchors.path
    values = study.measures[horizon, 0]
    chosen, known = study.truth == 1, study.truth >= 0
    row = dict(
        horizon=horizon,
        price_timeframe=path.timeframe,
        occurrences=int(chosen.sum()),
        missing=_missing(study, values),
        excursions=_excursions(study, horizon),
    )
    if not len(path):
        return dict(row, status="unavailable", reason="No price bars in this range")
    bars = _window_bars(anchors, horizon)
    entry, value, mark, clock = anchors.entry, values.value, chosen, known
    if every is not None:
        # A publication has no bars of its own, so any entry time is the unconditional case.
        base = engine.measure(
            job.registry, job.history, every, study.config["outcomes"][0], horizon, study.config
        )  # fmt: skip
        entry = np.concatenate([entry, every.entry])
        value = np.concatenate([value, base.value])
        mark = np.concatenate([mark, np.zeros(len(every), bool)])
        clock = np.concatenate([known, np.ones(len(every), bool)])
        report = np.concatenate([known, np.zeros(len(every), bool)])
        bars = max(bars, _window_bars(every, horizon))
    rows = inference.sample(np.where(clock, entry, -1), value, mark, bars)
    if every is None:
        strata = inference.surroundings(path, rows.entry, TIMEFRAMES[timeframe])
    else:
        strata = np.where(report[rows.index], 0, -1)
    row.update(status="ok", window_bars=bars, **inference.compare(rows, strata))
    row["warnings"] = inference.warnings(row)
    if row["excess"]:
        job.tests.append(row["excess"])
    if "holdout_from" in job.config:
        row["holdout"] = {
            name: _brief(inference.compare(rows.take(mask)))
            for name, mask in zip(("development", "holdout"), _split(job, path, rows))
        }
    if detail:
        row["distribution"] = inference.distribution(rows)
    return row


def feature_row(job, study, horizon):
    """The outcome in each bin of the feature."""
    anchors, path = study.anchors, study.anchors.path
    values = study.measures[horizon, 0]
    row = dict(
        horizon=horizon,
        price_timeframe=path.timeframe,
        occurrences=int((study.truth == 1).sum()),
        missing=_missing(study, values),
    )
    if not len(path):
        return dict(row, status="unavailable", reason="No price bars in this range")
    known = study.truth == 1
    rows = inference.sample(
        np.where(known, anchors.entry, -1), values.value, known, _window_bars(anchors, horizon)
    )  # fmt: skip
    index = study.matches[0][1]
    feature = study.observations[0].value[index[rows.index]]
    parts = None
    if "holdout_from" in job.config:
        parts = dict(zip(("development", "holdout"), _split(job, path, rows)))
    # Data-driven edges must not see the holdout.
    source = feature[parts["development"]] if parts else feature
    edges = inference.bin_edges(source, job.config["bins"])

    def table(rows, feature):
        bins = inference.binned(rows, feature, edges)
        for item in bins:
            item["warnings"] = inference.warnings(item)
        return bins

    row.update(
        status="ok",
        window_bars=rows.bars,
        edges=edges,
        bins=table(rows, feature),
        association=inference.association(rows, feature),
    )
    job.tests.extend(item["excess"] for item in row["bins"] if item["excess"])
    if parts:
        row["holdout"] = {
            name: dict(
                bins=table(rows.take(mask), feature[mask]),
                association=inference.association(rows.take(mask), feature[mask]),
            )
            for name, mask in parts.items()
        }
    return row


def event_study(job, study, timeframe):
    """The average path around the signal, in bars of the signal timeframe."""
    native = job.history.timeframes(study.config["instrument"])
    name = timeframe or ("1d" if "1d" in native else "1h")
    if name not in native:
        return None
    try:
        path = job.history.bars(
            study.config["instrument"], name, job.start - 60 * TIMEFRAMES[name], job.history.as_of
        )  # fmt: skip
    except Unavailable:
        return None
    if not len(path):
        return None
    delay = outcomes.duration(study.config["max_entry_delay"])
    delay = max(delay, TIMEFRAMES[name])

    def anchored(at):
        entry = engine.price_anchors(path, at, [None] * len(at), job.sign, delay).entry
        return np.unique(entry[entry >= 0])

    picked = anchored(study.anchors.time[study.truth == 1])
    if timeframe:
        every = anchored(study.anchors.time[study.truth >= 0])
    else:
        every = anchored(path.start[(path.start >= job.start) & (path.start < job.end)])
    every = np.union1d(every, picked)
    return inference.event_path(
        path, every, np.isin(every, picked), job.sign, EVENT_WIDTH
    )


def occurrence_table(job, studies):
    """The signal's occurrences as columns. Every study shares the same instants."""
    first = studies[0]
    at = np.flatnonzero(first.truth == 1)
    total, at = len(at), at[-MAX_OCCURRENCES:]
    observations, index = first.observations[0], first.matches[0][1][at]

    def pick(name):
        """The first study that has a price at the instant supplies it."""
        column = np.array([getattr(study.anchors, name)[at] for study in studies])
        priced = np.array([study.anchors.entry[at] >= 0 for study in studies])
        return column[priced.argmax(axis=0), np.arange(len(at))], priced.any(axis=0)

    def times(values, known=None):
        return [iso(v) if known is None or known[i] else None for i, v in enumerate(values.tolist())]  # fmt: skip

    def numbers(values):
        return [v if v == v else None for v in np.asarray(values, float).tolist()]

    reference, _ = pick("reference")
    entry, priced = pick("entry_price")
    entered, _ = pick("entry_time")
    columns = dict(
        evaluated=times(first.anchors.time[at]),
        event_time=times(observations.event_time[index]),
        value=numbers(observations.value[index]),
        reference_price=numbers(reference),
        entry_time=times(entered, priced),
        entry_price=numbers(entry),
    )
    results = {}
    for study in studies:
        for horizon in study.config["horizons"]:
            for position, name in enumerate(("outcome", "favorable", "adverse")):
                values = study.measures[horizon, position]
                results.setdefault(horizon, {})[name] = numbers(values.value[at])
                if name == "outcome":
                    results[horizon]["reason"] = values.reason[at].tolist()
    return dict(total=total, columns=columns, horizons=results)


def _coverage(study):
    observations = study.observations[0]
    known = ~np.isnan(observations.value)
    times = observations.event_time[known]
    match = study.matches[0]
    return dict(
        observations=int(known.sum()),
        first=iso(times.min()) if known.any() else None,
        last=iso(times.max()) if known.any() else None,
        instants=len(study.truth),
        occurrences=int((study.truth == 1).sum()),
        unknown=int((study.truth < 0).sum()),
        unknown_reasons=engine._reasons(
            np.array(engine.alignment.REASONS, object)[match[2] * (match[0] < 0)]
        ),
        provenance=observations.provenance,
        prices={},
    )


def analyse(job, instrument, timeframe, detail=True):
    """Every horizon of one instrument and signal timeframe."""
    label = " ".join(filter(None, (instrument, timeframe)))
    result = dict(instrument=instrument, timeframe=timeframe, status="ok", horizons=[])
    detailed = job.config["outcome"]["outcome"] == "forward.realized_volatility"
    rows, groups, studies, reasons = {}, {}, [], []
    try:
        definition = job.definition
        if definition.instruments and instrument not in definition.instruments:
            raise Unavailable(f"{definition.id} does not support {instrument}")
        wanted = job.config.get("horizons") or default_horizons(job.history, instrument, timeframe)  # fmt: skip
        if timeframe and timeframe not in job.history.timeframes(instrument):
            raise Unavailable(f"No stored {timeframe} bars")
    except Unavailable as error:
        job.advance(label)
        return dict(result, status="unavailable", reason=str(error))
    for horizon in wanted:
        try:
            price = price_timeframe(job.history, instrument, timeframe, horizon, detailed)  # fmt: skip
            groups.setdefault(price, []).append(horizon)
        except Unavailable as error:
            rows[horizon] = dict(horizon=horizon, status="unavailable", reason=str(error))  # fmt: skip
            reasons.append(str(error))
    for price, horizons in groups.items():
        try:
            study = job.study(instrument, timeframe, price, horizons)
        except Unavailable as error:
            reasons.append(str(error))
            for horizon in horizons:
                rows[horizon] = dict(horizon=horizon, status="unavailable", reason=str(error))  # fmt: skip
            continue
        studies.append(study)
        if "coverage" not in result:
            result["coverage"] = _coverage(study)
        result["coverage"]["prices"][price] = engine.path_coverage(study.anchors.path)
        every = None
        if timeframe is None and job.config["mode"] != "feature":
            every = _every_bar(job, study)
        for horizon in horizons:
            rows[horizon] = (
                feature_row(job, study, horizon)
                if job.config["mode"] == "feature"
                else horizon_row(job, study, every, horizon, timeframe, detail)
            )
    if not studies:
        result.update(status="unavailable", reason=reasons[0])
    elif detail:
        studies.sort(key=lambda item: -TIMEFRAMES[item.config["price_timeframe"]])
        if job.config["mode"] == "signal":
            result["event_study"] = event_study(job, studies[0], timeframe)
        result["occurrences"] = occurrence_table(job, studies)
    result["horizons"] = [rows[horizon] for horizon in wanted]
    job.advance(label)
    return result


def _adjust(tests):
    """Account for every comparison of this run. Earlier runs are not counted."""
    raw = [test["p"] for test in tests]
    for test, family, rate in zip(tests, holm(raw), bh(raw)):
        test.update(p_holm=family, q=rate)
    return dict(
        tests=sum(p is not None for p in raw),
        methods="Holm family-wise p-values and Benjamini-Hochberg false discovery rates",
        scope="Differences in the mean between the signal and the unconditional baseline in this run only",
    )


def _comparability(config, analyses):
    """What a reader must not compare directly across the analyses."""
    notes, used = [], [item for item in analyses if item["status"] == "ok"]
    horizons = {row["horizon"] for item in used for row in item["horizons"]}
    if len(config["timeframes"]) > 1 and any(h.startswith("bars:") for h in horizons):
        notes.append("A bar horizon spans a different elapsed time in each timeframe.")
    if len(used) > 1 and any(h.startswith("sessions:") for h in horizons):
        notes.append(
            "Sessions end at 17:00 New York for futures, at the exchange close for equities and at UTC midnight for crypto. From an intraday signal, the first session is only the time left until that close."
        )
    markets = {session_market(item["instrument"]) for item in used}
    elapsed = any(":" not in h for h in horizons)
    if len(markets) > 1 and elapsed:
        notes.append(
            "Elapsed horizons that end while a futures market is closed are missing. Crypto markets have no such gaps."
        )
    spans = [
        (path["first"], path["last"])
        for item in used
        for path in item.get("coverage", {}).get("prices", {}).values()
        if path["bars"]
    ]
    if spans:
        first, latest = min(s[0] for s in spans), max(s[0] for s in spans)
        if nanoseconds(latest) - nanoseconds(first) > 60 * DAY:
            notes.append(
                f"The stored prices start between {first[:10]} and {latest[:10]}, so results cover different market conditions. Set a common start date to compare them."
            )
    return notes


def _notes(job):
    notes = [
        "A difference from the baseline is an association in past data. It is not a forecast."
    ]
    if "holdout_from" in job.config:
        notes.append(
            "The holdout is out-of-sample only if the configuration was fixed before looking at it. Outcomes that cross the split are excluded from both periods."
        )
    else:
        notes.append(
            "Exploratory in-sample research. The same data suggested and measured the result."
        )
    if job.config.get("bins", {}).get("type") in ("quantile", "width"):
        source = "the development period" if "holdout_from" in job.config else "the whole sample, which was not known at the time"  # fmt: skip
        notes.append(f"The bin edges were computed from {source}.")
    return notes + engine._notes(job.history)[2:]


def run(registry, history, raw, progress=lambda done, total, label: None):
    config = resolve(registry, history, raw)
    job = Research(registry, history, config, progress)
    cells = [(i, t) for i in config["instruments"] for t in config["timeframes"] or [None]]  # fmt: skip
    job.total = len(cells)
    progress(0, job.total, "Reading history")
    detail = config["mode"] != "matrix"
    analyses = [analyse(job, *cell, detail) for cell in cells]
    definition = job.definition
    outcome = registry.outcomes[config["outcome"]["outcome"]]
    unit = config["outcome"]["params"].get("unit", outcome.unit)
    data = dict(
        config=config,
        config_sha256=digest(config),
        methodology=dict(
            research=VERSION,
            engine=engine.VERSION,
            signal=definition.version,
            outcome=outcome.version,
        ),
        signal=dict(
            id=definition.id,
            kind=definition.kind,
            description=definition.description,
            unit=definition.unit,
            availability=definition.availability,
        ),
        outcome=dict(
            id=outcome.id,
            description=outcome.description,
            unit={"percent": "%"}.get(unit, unit),
            directional=outcome.id == RETURN,
        ),
        analyses=analyses,
        family=_adjust(job.tests),
        comparability=_comparability(config, analyses),
        notes=_notes(job),
    )
    return dict(data, result_sha256=digest(data))


def bars_around(history, raw):
    """Price bars around one instant or an interval, for the chart of an occurrence or trade."""
    if not isinstance(raw, dict) or set(raw) - set("instrument timeframe at to bars availability as_of".split()):  # fmt: skip
        raise StudyError("Unknown field in the price request")
    instrument = history.resolve(engine._instrument(raw.get("instrument")))
    timeframe, count = raw.get("timeframe") or "1d", raw.get("bars", 60)
    if timeframe not in TIMEFRAMES:
        raise StudyError("Invalid timeframe")
    if not isinstance(count, int) or not 5 <= count <= 300:
        raise StudyError("Request 5 to 300 bars on each side")
    if timeframe not in history.timeframes(instrument):
        timeframe = history.timeframes(instrument)[-1]
    at = engine._instant(raw.get("at"), "at")
    until = engine._instant(raw["to"], "to") if raw.get("to") else at
    if not 0 <= until - at <= MAX_WINDOW_BARS * TIMEFRAMES[timeframe]:
        raise StudyError("The price window is too long for these bars")
    reach = int(1.7 * count * TIMEFRAMES[timeframe]) + 5 * DAY
    path = history.bars(instrument, timeframe, at - reach, until + reach)
    middle, final = np.searchsorted(path.start, (at, until))
    path = path.take(slice(max(0, middle - count), final + count))
    return dict(
        instrument=instrument,
        timeframe=timeframe,
        provenance=path.provenance,
        start=[iso(v) for v in path.start.tolist()],
        end=[iso(v) for v in path.end.tolist()],
        **{
            name: [v if v == v else None for v in getattr(path, name).tolist()]
            for name in ("open", "high", "low", "close", "volume")
        },
        contract=path.contract.tolist(),
    )
