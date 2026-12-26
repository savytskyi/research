"""Run QuantLab studies against current storage or a saved set of study inputs."""

from dataclasses import dataclass
from datetime import date, timedelta
import json
import sys

from backend.analytics.events.reactions.study import StudyError, _choice, _date, _number
from backend.common.common import ROOT

from . import data, saved, studies, weather

MARKETS = (*data.FUTURES, "real", "usd", "SPY", "XLE", "BTC")
INDICATORS = (
    "momentum",
    "crude",
    "gas",
    "real",
    "usd",
    "ratio",
    "cot",
    *weather.GFS_INDICATORS,
)
MODES = ("conditional", "events", "cross", "strategy", "analogs", "cl_options")
COMMON = {"study", "market", "start", "end"}
CONDITION = {
    "indicator",
    "mode",
    "op",
    "threshold",
    "horizon",
    "provenance",
    "forecast_region",
}
VALIDATION = {"validation_start", "validation_mode"}
PARAMS = {
    "conditional": CONDITION | VALIDATION | {"exploratory", "family_horizons"},
    "strategy": CONDITION | VALIDATION | {"side", "bps", "exit_op", "exit_threshold"},
    "cl_options": {"validation_start"},
    "analogs": {"indicator", "horizon", "target_date", "limit", "features"},
    "cross": {"other", "window", "provenance"},
    "events": {"event", "provenance"},
}


def bounded(raw, key, default, low, high):
    value = _number(raw, key)
    value = default if value is None else value
    if not low <= value <= high:
        raise StudyError(f"{key} must be between {low} and {high}")
    return value


class StudyInputs:
    """Inputs of one study: read from storage and recorded in ``capture``, or taken from a saved run's ``replay``."""

    def __init__(self, root, capture, replay):
        self.root, self.capture, self.replay = root, capture, replay
        # Publisher evidence is recorded only while a study is being saved.
        self.sources = (
            capture.setdefault("sources", {}) if capture is not None else None
        )

    def record(self, key, value):
        if self.capture is not None:
            self.capture[key] = value

    def get(self, key, fetch):
        if self.replay is not None:
            return self.replay[key]
        value = fetch()
        self.record(key, value)
        return value

    def prices(self, key, market, first, cutoff, *, strict=True, last=None):
        """``strict``: verified contract editions known at ``cutoff``; otherwise the stored history up to ``last``."""
        if self.replay is not None:
            return saved.decode_prices(self.replay[key])
        value = (
            data.futures(self.root, market, first, dated=True)
            if strict
            else data.observations(self.root, market, first, last)
        )
        if isinstance(value, data.DatedPrices):
            value = value.through(cutoff)
        if self.capture is not None:
            self.capture[key] = saved.encode_prices(value)
        return value


def request(root, raw, *, capture=None, replay=None, resolved=None):
    """Run one study. ``resolved`` receives its parameters with every default filled in."""
    inputs = StudyInputs(root, capture, replay)
    resolved = {} if resolved is None else resolved
    kind = _choice(raw, "study", MODES, "conditional")
    if set(raw) - COMMON - PARAMS[kind]:
        raise StudyError("Unknown study parameter")
    markets = {"cross": MARKETS, "cl_options": ("CL",)}.get(kind, data.FUTURES)
    market = _choice(raw, "market", markets, "CL")
    if kind == "analogs" and "market" not in raw and raw.get("indicator") == "gas":
        market = "NG"
    start = str(_date(raw, "start") or date(2025, 1, 1))
    end = str(_date(raw, "end") or date.today())
    if not "1900-01-01" <= start <= end <= str(date.today()):
        raise StudyError("Choose an ordered historical date range")
    resolved.update(study=kind, market=market, start=start, end=end)
    match kind:
        case "cl_options":
            return cl_options_study(raw, start, end, inputs, resolved)
        case "cross":
            return cross_market_study(raw, market, start, end, inputs, resolved)
        case "events":
            return event_study(raw, market, start, end, inputs, resolved)
        case "analogs":
            return analog_study(raw, market, start, end, inputs, resolved)
        case _:
            return signal_study(kind, raw, market, start, end, inputs, resolved)


def optional_date(raw, key):
    value = _date(raw, key)
    return str(value) if value else None


def cl_options_study(raw, start, end, inputs, resolved):
    from . import options_data, options_study

    split = optional_date(raw, "validation_start")
    if split and not start < split <= end:
        raise StudyError(
            "Validation must start after the study begins and within its date range"
        )
    result = options_study.evaluate(
        inputs.get("cl_options", lambda: options_data.load(inputs.root, start, end)),
        start,
        end,
        split,
    )
    if start < result["validation_start"]:
        resolved["validation_start"] = result["validation_start"]
    return result


def price_provenance(raw, end, resolved):
    mode = _choice(raw, "provenance", ("strict", "retrospective"), "strict")
    resolved["provenance"] = mode
    return dict(mode=mode, price_cutoff=end) if mode == "strict" else dict(mode=mode)


def cross_market_study(raw, market, start, end, inputs, resolved):
    provenance = price_provenance(raw, end, resolved)
    strict = provenance["mode"] == "strict"
    default_other = "NG" if strict else "SPY"
    if market == default_other:
        default_other = "CL"
    other = _choice(raw, "other", MARKETS, default_other)
    window = int(_choice(raw, "window", ("20", "60", "120"), "60"))
    if market == other:
        raise StudyError("Choose two different markets")
    if strict:
        for symbol in (market, other):
            if symbol not in data.FUTURES:
                raise StudyError(
                    f"{symbol} has no verified price editions for Cross-market. "
                    "Choose retrospective pricing to use its stored history."
                )
    resolved.update(other=other, window=str(window))
    prices = inputs.prices("prices", market, start, end, strict=strict, last=end)
    other_prices = inputs.prices(
        "other_prices", other, start, end, strict=strict, last=end
    )
    result = studies.cross_market(
        prices, other_prices, start, end, window, market == "real", other == "real"
    )
    return dict(
        study="cross",
        provenance=provenance,
        coverage=studies.price_coverage(prices, start, end, market == "real"),
        other_coverage=studies.price_coverage(
            other_prices, start, end, other == "real"
        ),
        **result,
    )


def event_study(raw, market, start, end, inputs, resolved):
    provenance = price_provenance(raw, end, resolved)
    event = _choice(raw, "event", data.EVENTS, "eia_wpsr")
    resolved["event"] = event
    prices = inputs.prices(
        "prices", market, start, end, strict=provenance["mode"] == "strict"
    )
    evidence = (
        {} if inputs.sources is None else dict(source_inputs=inputs.sources, end=end)
    )
    releases = inputs.get(
        "releases", lambda: data.event_dates(inputs.root, event, **evidence)
    )
    result = studies.event_study(prices, releases, start, end)
    return dict(
        study="events",
        provenance=provenance,
        coverage=studies.price_coverage(prices, start, end),
        **result,
    )


def study_horizon(raw):
    return int(_choice(raw, "horizon", tuple(map(str, studies.HORIZONS)), "5"))


def analog_study(raw, market, start, end, inputs, resolved):
    """Releases, or with ``features`` market states, that resemble the target date."""
    horizon = study_horizon(raw)
    indicator = _choice(raw, "indicator", ("crude", "gas"), "crude")
    target_date = optional_date(raw, "target_date")
    if target_date and not start <= target_date <= end:
        raise StudyError("Choose a target release within the study date range")
    limit = bounded(raw, "limit", 10, 1, 25)
    if int(limit) != limit:
        raise StudyError("limit must be a whole number")
    limit = int(limit)
    cutoff = target_date or end
    if "features" in raw:
        from . import analog_features, market_analogs

        features = market_analogs.selection(market, raw["features"])
        resolved.update(horizon=str(horizon), limit=str(limit))
        prices = inputs.prices("prices", market, start, cutoff)
        feature_inputs = inputs.get(
            "features",
            lambda: analog_features.load(
                inputs.root, market, features, start, cutoff, prices
            ),
        )
        result = market_analogs.study(
            prices,
            feature_inputs,
            market,
            features,
            start,
            end,
            horizon,
            target_date=target_date,
            limit=limit,
        )
        basis = {}
    else:
        from . import analogs

        resolved.update(indicator=indicator, horizon=str(horizon), limit=str(limit))
        evidence = inputs.get("evidence", dict)
        prices = inputs.prices("prices", market, start, cutoff)
        observations = inputs.get(
            "releases",
            lambda: data.eia_observations(
                inputs.root,
                indicator,
                False,
                coverage=evidence,
                source_inputs=inputs.sources,
                end=cutoff,
            ),
        )
        result = analogs.study(
            prices,
            observations,
            indicator,
            start,
            end,
            horizon,
            target_date=target_date,
            limit=limit,
        )
        basis = dict(
            provenance=dict(
                mode="strict",
                indicator=indicator,
                pricing="verified_listed_contracts",
                **evidence,
            )
        )
    return dict(
        study="analogs",
        coverage=studies.price_coverage(
            prices, start, result["outcome_cutoff"] or cutoff
        ),
        **basis,
        **result,
    )


@dataclass(frozen=True)
class SignalParameters:
    indicator: str
    provenance: str
    mode: str
    op: str
    threshold: float
    horizon: int
    side: str
    bps: float
    exit_op: str
    exit_threshold: float
    validation_start: str | None
    validation_mode: str
    family_horizons: list

    @property
    def exit_rule(self):
        return None if self.exit_op == "hold" else self.exit_op

    @property
    def verified_prices(self):
        return (
            self.provenance == "strict"
            or self.validation_mode == "walk_forward"
            or self.indicator == "momentum"
        )

    def resolved(self, kind):
        values = dict(
            indicator=self.indicator,
            provenance=self.provenance,
            mode=self.mode,
            op=self.op,
            threshold=str(self.threshold),
            horizon=str(self.horizon),
        )
        if kind == "strategy":
            values.update(
                side=self.side,
                bps=str(self.bps),
                exit_op=self.exit_op,
                exit_threshold=str(self.exit_threshold),
            )
        if self.validation_start:
            values.update(
                validation_start=self.validation_start,
                validation_mode=self.validation_mode,
            )
        if self.family_horizons:
            values["family_horizons"] = ",".join(map(str, self.family_horizons))
        return values


def signal_parameters(kind, raw, start, end):
    """Validated parameters of a conditional or strategy study."""
    horizon = study_horizon(raw)
    indicator = _choice(raw, "indicator", INDICATORS, "momentum")
    exploratory = _choice(raw, "exploratory", ("0", "1"), "0") == "1"
    provenance = _choice(
        raw,
        "provenance",
        ("strict", "reconstructed"),
        "reconstructed" if exploratory else "strict",
    )
    exploratory = provenance == "reconstructed"
    if indicator == "cot" and not exploratory:
        raise StudyError(
            "CFTC positioning requires the revised-history research option"
        )
    mode = _choice(raw, "mode", ("threshold", "percentile"), "threshold")
    op = _choice(raw, "op", ("below", "above"), "below")
    low, high = (0, 100) if mode == "percentile" else (-1e6, 1e6)
    threshold = bounded(raw, "threshold", 10 if mode == "percentile" else 0, low, high)
    side = _choice(raw, "side", ("long", "short"), "long")
    bps = bounded(raw, "bps", 5, 0, 1000)
    exit_op = _choice(raw, "exit_op", ("hold", "below", "above"), "hold")
    exit_threshold = bounded(raw, "exit_threshold", 0, low, high)
    validation_start = optional_date(raw, "validation_start")
    validation_mode = _choice(
        raw, "validation_mode", ("fixed", "walk_forward"), "fixed"
    )
    if validation_start and not start < validation_start <= end:
        raise StudyError(
            "Validation must begin after the study start and by the study end"
        )
    if validation_mode == "walk_forward" and (
        kind != "conditional" or not validation_start
    ):
        raise StudyError(
            "Walk-forward requires a conditional study with a validation start"
        )
    if exploratory and (kind == "strategy" or validation_mode == "walk_forward"):
        raise StudyError(
            "Strategy and walk-forward studies require strict availability"
        )
    family = raw.get("family_horizons", "")
    family_values = family.split(",") if family else []
    if len(set(family_values)) != len(family_values) or any(
        item not in tuple(map(str, studies.HORIZONS)) for item in family_values
    ):
        raise StudyError("Choose distinct supported family horizons")
    return SignalParameters(
        indicator=indicator,
        provenance=provenance,
        mode=mode,
        op=op,
        threshold=threshold,
        horizon=horizon,
        side=side,
        bps=bps,
        exit_op=exit_op,
        exit_threshold=exit_threshold,
        validation_start=validation_start,
        validation_mode=validation_mode,
        family_horizons=sorted({horizon, *map(int, family_values)}) if family else [],
    )


def signal_inputs(market, start, end, chosen, region, inputs):
    """(prices, signals by day, evidence) of the chosen indicator."""
    indicator = chosen.indicator
    exploratory = chosen.provenance == "reconstructed"
    price_start = start
    if indicator == "momentum":
        warmup = 14
        if chosen.mode == "percentile":
            warmup += studies.PERCENTILE_LOOKBACK_DAYS
        price_start = str(date.fromisoformat(start) - timedelta(days=warmup))
    prices = inputs.prices(
        "prices", market, price_start, end, strict=chosen.verified_prices
    )
    if chosen.verified_prices:
        pricing = "verified_listed_contracts"
    else:
        pricing = "available_cl_history" if market == "CL" else "listed_contracts"
    evidence = inputs.get("evidence", lambda: {"pricing": pricing})

    options = {}
    if indicator == "ratio":
        options["price_cutoff"] = end
    if region:
        options["forecast_region"] = region
    if not exploratory and (
        indicator in ("crude", "gas", *data.MACRO, *weather.GFS_INDICATORS)
    ):
        options["end"] = end
    if inputs.sources is not None:
        options["source_inputs"] = inputs.sources
    signals = inputs.get(
        "signals",
        lambda: list(
            data.indicator_values(
                inputs.root,
                indicator,
                prices,
                exploratory,
                coverage=evidence,
                **options,
            )
        ),
    )
    if chosen.verified_prices:
        signals = [(day, value) for day, value in signals if day <= end]
        inputs.record("signals", signals)
    return prices, signals, evidence


def signal_study(kind, raw, market, start, end, inputs, resolved):
    """Outcomes after an indicator crosses a threshold (conditional), or the trades of that rule (strategy)."""
    from . import validation

    chosen = signal_parameters(kind, raw, start, end)
    resolved.update(chosen.resolved(kind))
    resolved.pop("exploratory", None)
    region = None
    if chosen.indicator in weather.GFS_INDICATORS:
        region = _choice(raw, "forecast_region", weather.REGIONS, "us")
        resolved["forecast_region"] = region
    elif "forecast_region" in raw:
        raise StudyError("Forecast region requires a GFS indicator")

    prices, raw_signals, evidence = signal_inputs(
        market, start, end, chosen, region, inputs
    )
    signals = list(studies.score_signals(raw_signals, chosen.mode))
    candidates = studies.entries(prices, signals, start, end)
    if kind == "strategy":
        result = studies.strategy(
            prices,
            candidates,
            chosen.op,
            chosen.threshold,
            chosen.horizon,
            end,
            chosen.side,
            chosen.bps,
            chosen.exit_rule,
            chosen.exit_threshold,
        )
    else:
        result = studies.conditional(
            prices, candidates, chosen.op, chosen.threshold, chosen.horizon, end
        )
    if chosen.validation_start:
        result["validation"] = validation.evaluate(
            prices,
            signals,
            start,
            end,
            chosen.validation_start,
            kind=kind,
            op=chosen.op,
            threshold=chosen.threshold,
            horizon=chosen.horizon,
            side=chosen.side,
            bps=chosen.bps,
            exit_op=chosen.exit_rule,
            exit_threshold=chosen.exit_threshold,
            mode=chosen.validation_mode,
        )
    if chosen.family_horizons:
        family_candidates = (
            studies.entries(prices, signals, chosen.validation_start, end)
            if chosen.validation_start
            else candidates
        )
        result["family"] = validation.family(
            prices,
            family_candidates,
            chosen.op,
            chosen.threshold,
            chosen.family_horizons,
            end,
            scope="holdout" if chosen.validation_start else "exploratory",
        )
    return dict(
        study=kind,
        coverage=studies.price_coverage(prices, start, end),
        candidates=len(candidates),
        provenance=dict(mode=chosen.provenance, indicator=chosen.indicator, **evidence),
        signal_first=signals[0][0] if signals else None,
        signal_last=signals[-1][0] if signals else None,
        signal_count=sum(start <= day <= end for day, _, _ in signals),
        **result,
    )


def cl_options_coverage(root, raw, action):
    from . import options_coverage

    if action == "rerun" and set(raw) != {"id"}:
        raise StudyError("Choose a saved CL options study")
    run_id = raw.get("id")
    if not run_id and action == "coverage":
        run_id = saved.latest_id(root, "cl_options")
    artifact = saved.load(root, run_id) if run_id else None
    if artifact:
        parameters = dict(artifact["parameters"])
        if parameters["study"] != "cl_options":
            raise StudyError("Choose a saved CL options study")
        split = artifact["result"]["validation_start"]
        parameters["end"] = str(date.today())
        if action == "rerun":
            if split <= parameters["start"]:
                raise StudyError(
                    "Save a study with a fixed holdout start before rerunning"
                )
            parameters["validation_start"] = split
            return run(root, parameters, "save")
        start, end = parameters["start"], parameters["end"]
    else:
        start = str(_date(raw, "start") or date(2025, 1, 1))
        end = str(_date(raw, "end") or date.today())
        split_date = _date(raw, "validation_start")
        split = str(split_date) if split_date else None
        if not "1900-01-01" <= start <= end <= str(date.today()):
            raise StudyError("Choose an ordered historical date range")
        if split and not start < split <= end:
            raise StudyError("Choose a holdout start within the study date range")
    return options_coverage.inspect(root, start, end, split, artifact)


def run(root, raw, action):
    if action in ("coverage", "rerun"):
        return cl_options_coverage(root, raw, action)
    if action == "study":
        return request(root, raw)
    if action == "save":
        parameters, capture = dict(raw), {}
        result = request(root, raw, capture=capture, resolved=parameters)
        return saved.save(root, parameters, capture, result)
    if action == "list":
        return saved.list_runs(root)
    artifact = saved.load(root, raw.get("id"))
    if action == "replay":
        if artifact.get("obsolete"):
            raise StudyError(
                "This saved result uses obsolete availability rules. Run a new study to use the corrected methodology."
            )
        result = request(root, artifact["parameters"], replay=artifact["inputs"])
        artifact["replay"] = {
            "matches": saved.digest(result) == artifact["result_sha256"]
        }
    return artifact


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    raw = json.loads(arguments[0])
    action = arguments[1] if len(arguments) > 1 else "study"
    try:
        result = dict(ok=True, data=run(ROOT, raw, action))
    except FileNotFoundError:
        if action not in ("load", "replay", "coverage", "rerun"):
            raise
        result = dict(ok=False, status=404, error="Saved QuantLab study not found")
    except StudyError as error:
        result = dict(ok=False, status=400, error=str(error))
    except ValueError as error:
        if action not in ("load", "replay", "coverage", "rerun"):
            raise
        result = dict(ok=False, status=400, error=str(error))
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
