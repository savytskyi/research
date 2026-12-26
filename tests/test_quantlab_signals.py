"""Signal research on synthetic bars with known answers. No database is opened."""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from backend.analytics.events.reactions.study import StudyError
from backend.analytics.quantlab.signals import (
    alignment,
    engine,
    extensions,
    indicators,
    inference,
    outcomes,
    technical,
)
from backend.analytics.quantlab.signals.bars import assemble, resample, runs
from backend.analytics.quantlab.signals.history import History
from backend.analytics.quantlab.signals.model import (
    EVENT,
    FEATURE,
    STATE,
    Observations,
    Outcome,
    OutcomeValues,
    Param,
    Signal,
)
from backend.analytics.quantlab.signals.registry import public_registry
from backend.analytics.quantlab.signals.timeline import (
    DAY,
    HOUR,
    MINUTE,
    TIMEFRAMES,
    Intervals,
    globex_closures,
    iso,
    nanoseconds,
    session_closes,
)

START = nanoseconds("2026-03-02T00:00:00Z")
EXAMPLE = Path("docs/examples/quantlab-extension/signals.py")


def minutes(close, *, start=START, step=MINUTE, skip=(), delay=0, **columns):
    """Always-open bars. ``skip`` removes bars, as an archive gap would."""
    close = np.asarray(close, float)
    keep = np.setdiff1d(np.arange(len(close)), list(skip))
    begin = start + np.arange(len(close), dtype=np.int64) * step
    opening = np.append(close[0], close[:-1])
    rows = dict(
        start=begin,
        open=opening,
        high=np.maximum(opening, close),
        low=np.minimum(opening, close),
        close=close,
        volume=np.ones(len(close)),
        available=begin + step + delay,
        contract=np.full(len(close), "TEST", object),
    )
    rows.update({name: np.asarray(value) for name, value in columns.items()})
    rows = {name: value[keep] for name, value in rows.items()}
    name = next(key for key, value in TIMEFRAMES.items() if value == step)
    observed = runs(rows["start"], step, Intervals(), 0)
    return assemble(rows, step, name, Intervals(), observed, delay, {"source": "test"})


class Fixture(History):
    """The real History with synthetic base bars in place of storage."""

    def __init__(self, sources, *, as_of=None, availability="reconstructed"):
        last = max(int(bars.end[-1]) for bars in sources.values())
        super().__init__(".", availability=availability, as_of=as_of or last + 60 * DAY)
        self.sources = sources

    def timeframes(self, instrument):
        return tuple(TIMEFRAMES)

    def _load(self, instrument, timeframe, start, end):
        base = self.sources[instrument]
        step = TIMEFRAMES[timeframe]
        if base.timeframe != timeframe:
            base = resample(base, timeframe, step, 0)
        return base.take(base.available <= self.as_of)


def config(**changes):
    return dict(
        dict(
            instrument="test:spot:A",
            timeframe="1m",
            horizons=["1m"],
            conditions=[{"signal": "technical.rsi_state", "params": {"period": 2}}],
        ),
        **{"from": iso(START), **changes},
    )


def registered(kind, rows, *, coverage=None, targets=None, **fields):
    """A registry with one extra signal that returns fixed rows."""
    registry = public_registry()
    event, available, value, expires = (np.array(column) for column in zip(*rows))
    batch = Observations(
        event, available, value.astype(float), expires, coverage=coverage, targets=targets
    )  # fmt: skip
    registry.signal(Signal("test.fixed", kind, "test", "", lambda *_: batch, **fields))
    return registry


# Time


def test_nanosecond_timestamps_are_exact_and_need_an_offset():
    assert iso(nanoseconds("2026-03-02T09:30:00.123456-05:00")).endswith("14:30:00.123456000Z")  # fmt: skip
    with pytest.raises(ValueError):
        nanoseconds("2026-03-02T09:30:00")


def test_globex_closures_follow_new_york_through_daylight_saving():
    closed = globex_closures(START, START + 14 * DAY)
    for day, hour in (("2026-03-04", 22), ("2026-03-11", 21)):
        close = nanoseconds(f"{day}T{hour}:00:00Z")
        assert closed.contains(np.array([close - 1, close, close + HOUR - 1, close + HOUR])).tolist() == [False, True, True, False]  # fmt: skip
    friday = nanoseconds("2026-03-06T22:00:00Z")
    sunday = nanoseconds("2026-03-08T22:00:00Z")
    assert closed.between(friday, sunday) == sunday - friday
    assert closed.leave(np.array([friday])).tolist() == [sunday]


def test_session_ends_skip_weekends_and_holidays():
    closes = session_closes(
        nanoseconds("2026-07-02T00:00:00Z"), nanoseconds("2026-07-08T00:00:00Z")
    )
    # Friday 3 July 2026 is the observed Independence Day holiday.
    assert [iso(at)[:10] for at in closes] == ["2026-07-02", "2026-07-06", "2026-07-07"]


# Bars


def test_an_incomplete_bucket_is_dropped_and_breaks_continuity():
    bars = minutes(np.arange(20.0), skip=[7])
    grouped = resample(bars, "5m", 5 * MINUTE, 0)
    assert ((grouped.start - START) // MINUTE).tolist() == [0, 10, 15]
    assert grouped.segment.tolist() == [0, 1, 1]
    assert grouped.close.tolist() == [4, 14, 19]


def test_a_forming_bucket_never_appears():
    grouped = resample(minutes(np.arange(13.0)), "5m", 5 * MINUTE, 0)
    assert len(grouped) == 2 and grouped.end[-1] == START + 10 * MINUTE


def test_a_bucket_is_available_when_its_last_input_arrived():
    available = START + np.array([1, 2, 30, 4, 5]) * MINUTE
    grouped = resample(
        minutes(np.arange(5.0), available=available), "5m", 5 * MINUTE, 0
    )
    assert grouped.available.tolist() == [START + 30 * MINUTE]


def test_a_contract_change_without_a_shared_price_breaks_continuity():
    contract = np.array(["A"] * 5 + ["B"] * 5, object)
    price = np.array([10.0] * 5 + [20.0] * 5)
    bars = minutes(price, open=price, high=price, low=price, contract=contract)
    assert bars.segment.tolist() == [0] * 5 + [1] * 5
    history = Fixture({"test:spot:A": bars})
    result = engine.study(
        public_registry(), history,
        config(horizons=["2m"], conditions=[{"signal": "technical.momentum", "params": {"period": 2}, "op": ">", "value": 0}]),
    )  # fmt: skip
    # The ten-point difference between contracts is never read as momentum or return.
    assert not (result.truth == 1).any()
    values = result.measures["2m", 0]
    assert np.nanmax(np.abs(values.value), initial=0) == 0
    assert "gap_or_roll" in values.reason


# Indicators


def wave(count=600):
    steps = np.random.default_rng(7).normal(size=count)
    return 100 + np.cumsum(steps)


def test_indicators_match_direct_definitions():
    close = wave(60)
    assert indicators.sma(close, 5)[-1] == pytest.approx(close[-5:].mean())
    low, middle, high = indicators.bollinger(close, 20, 2)
    assert high[-1] - middle[-1] == pytest.approx(2 * close[-20:].std())
    assert indicators.rsi(np.arange(200.0), 14)[-1] == 100
    assert indicators.rsi(np.arange(200.0)[::-1], 14)[-1] == 0
    k, _ = indicators.stochastic(close, close, close, 14, 1, 3)
    window = close[-14:]
    assert k[-1] == pytest.approx(100 * (close[-1] - window.min()) / np.ptp(window))
    trend = np.arange(400.0)
    adx, plus, minus = indicators.adx(trend + 1, trend - 1, trend, 14)
    assert adx[-1] == pytest.approx(100) and plus[-1] > minus[-1] == 0


def test_recursive_averages_are_withheld_until_the_seed_is_negligible():
    close = wave()
    whole = indicators.ema(close, 20)
    later = indicators.ema(close[100:], 20)
    known = ~np.isnan(later)
    assert 0 < (~known).sum() < 80
    error = np.abs(whole[100:][known] - later[known])
    assert error.max() < 0.003 * np.ptp(close)


def test_flat_prices_have_unknown_ratios_not_false_ones():
    flat = np.full(100, 5.0)
    assert np.isnan(indicators.stochastic(flat, flat, flat, 14, 3, 3)[0]).all()
    assert np.isnan(indicators.rsi(flat, 14)).all()


def test_ichimoku_uses_the_cloud_projected_from_the_past():
    close = wave(200)
    lines = indicators.ichimoku(close + 1, close - 1, close, 9, 26, 52, 26)
    i = 150
    j = i - 26
    span_b = (close[j - 51 : j + 1].max() + close[j - 51 : j + 1].min()) / 2
    assert lines["cloud_b"][i] == pytest.approx(span_b)
    assert lines["cloud_b"][i] == lines["lead_b"][j]
    assert lines["lagging"][i] == pytest.approx(close[i] - close[i - 26])


PRICE_SIGNALS = [
    key for key in public_registry().signals if key.startswith("technical.")
]


@pytest.mark.parametrize("key", PRICE_SIGNALS)
def test_no_technical_signal_uses_a_later_bar(key):
    """Replacing every later bar must not change an earlier value."""
    close = wave(500)
    changed = close.copy()
    changed[400:] = changed[400:] * 3 + 50
    registry = public_registry()
    signal = registry.signals[key]
    params = {p.name: p.default for p in signal.params}
    for name in ("slow", "span"):
        if name in params:
            params[name] = 30
    if "fast" in params:
        params["fast"] = 10
    results = []
    for prices in (close, changed):
        history = Fixture({"test:spot:A": minutes(prices)})
        request = SimpleNamespace(
            instrument="test:spot:A", timeframe="1m", params=params, start=START, end=history.as_of,
        )  # fmt: skip
        results.append(signal.evaluate(history, request).validated(signal))
    before = results[0].event_time <= START + 400 * MINUTE
    np.testing.assert_array_equal(results[0].value[before], results[1].value[before])
    assert np.isfinite(results[0].value[before]).any()


# Alignment


def test_a_higher_timeframe_value_waits_for_its_bar_to_close():
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 181))})
    result = engine.study(
        public_registry(), history,
        config(
            conditions=[{"signal": "technical.momentum", "timeframe": "1h", "params": {"period": 2}, "op": ">", "value": 0}],
            clock={"type": "grid", "step": "1m"}, to=iso(START + 180 * MINUTE),
        ),
    )  # fmt: skip
    known = np.flatnonzero(result.truth >= 0)
    assert len(known) == 0  # three hourly closes exist only at minute 180
    late = config(
        conditions=[{"signal": "technical.momentum", "timeframe": "1h", "params": {"period": 2}, "op": ">", "value": 0}],
        clock={"type": "grid", "step": "1m"}, to=iso(START + 200 * MINUTE),
    )  # fmt: skip
    result = engine.study(public_registry(), history, late)
    known = np.flatnonzero(result.truth >= 0)
    assert known[0] == 180


def test_unknown_expired_and_late_observations_are_missing_not_false():
    batch = Observations(
        np.array([0, 100, 50]),
        np.array([10, 110, 120]),
        np.array([1.0, np.nan, 0.0]),
        np.array([60, 200, 200]),
    ).validated(Signal("t.t", STATE, "", "", lambda: None))
    at = np.array([5, 10, 59, 60, 115, 130, 250])
    value, index, reason = alignment.current(batch, at)
    names = [alignment.REASONS[code] for code in reason]
    assert names == ["no_observation", "", "", "expired", "undefined", "undefined", "expired"]  # fmt: skip
    # The backfilled event at 50 arrives last and must not displace the one at 100.
    assert index[5] == index[4]
    assert np.isnan(value[[0, 3, 4, 5, 6]]).all()


def test_an_event_fires_once_while_a_state_persists():
    rows = [(START + i * HOUR, START + i * HOUR, i == 2, START + (i + 1) * HOUR) for i in range(5)]  # fmt: skip
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 301))})
    grid = config(
        conditions=[{"signal": "test.fixed"}],
        clock={"type": "grid", "step": "15m"},
        to=iso(START + 5 * HOUR),
    )
    counts = {}
    for kind in (EVENT, STATE):
        truth = engine.study(registered(kind, rows), history, grid).truth
        counts[kind] = int((truth == 1).sum())
    assert counts == {EVENT: 1, STATE: 4}


def test_a_sparse_event_needs_coverage_before_silence_means_no_event():
    rows = [(START + HOUR, START + HOUR, 1, START + 2 * HOUR)]
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 301))})
    grid = config(
        conditions=[{"signal": "test.fixed"}],
        clock={"type": "grid", "step": "30m"},
        to=iso(START + 4 * HOUR),
    )
    covered = [(START, START + 2 * HOUR)]
    truth = engine.study(registered(EVENT, rows, coverage=covered), history, grid).truth
    assert truth.tolist() == [-1, 0, 1, 0, -1, -1, -1, -1]


def test_an_outage_inside_the_window_hides_a_possible_event():
    rows = [
        (START + m * MINUTE, START + m * MINUTE, 0, START + (m + 5) * MINUTE)
        for m in range(0, 120, 5)
        if not 30 <= m < 45
    ]
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 121))})
    grid = config(
        conditions=[{"signal": "test.fixed", "within": "20m"}],
        clock={"type": "grid", "step": "10m"},
        to=iso(START + 110 * MINUTE),
    )
    truth = engine.study(registered(EVENT, rows), history, grid).truth
    assert truth.tolist() == [-1, -1, 0, -1, -1, -1, -1, 0, 0, 0, 0]


def test_a_stale_book_is_missing_after_its_age_limit():
    rows = [(START, START, 5, START + HOUR), (START + 2 * MINUTE, START + 2 * MINUTE, 7, START + HOUR)]  # fmt: skip
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 61))})
    result = engine.study(
        registered(FEATURE, rows), history,
        config(
            conditions=[{"signal": "test.fixed", "op": ">", "value": 0, "max_age": "90s"}],
            clock={"type": "grid", "step": "1m"}, to=iso(START + 6 * MINUTE),
        ),
    )  # fmt: skip
    assert result.truth.tolist() == [1, 1, 1, 1, -1, -1]


def test_a_feed_interruption_is_unknown_not_a_false_condition():
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 61), skip=range(20, 30))})
    result = engine.study(
        public_registry(), history,
        config(
            conditions=[{"signal": "technical.momentum", "params": {"period": 2}, "op": ">", "value": 0}],
            clock={"type": "grid", "step": "1m"}, to=iso(START + 60 * MINUTE),
        ),
    )  # fmt: skip
    assert (result.truth[21:33] == -1).all()  # the gap and the new warm-up
    assert (result.truth[4:20] == 1).all() and (result.truth[34:] == 1).all()
    assert not (result.truth == 0).any()


def test_unknown_conditions_combine_without_becoming_false():
    rows = [(START, START, np.nan, START + DAY)]
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 61))})
    momentum = {"signal": "technical.momentum", "params": {"period": 2}, "value": 0}
    for op, expected in ((">", -1), ("<", 0)):
        result = engine.study(
            registered(STATE, rows), history,
            config(conditions=[{**momentum, "op": op}, {"signal": "test.fixed"}]),
        )  # fmt: skip
        assert result.truth[-1] == expected


def test_two_instruments_compare_only_simultaneous_closes():
    history = Fixture(
        {
            "test:spot:A": minutes(np.full(30, 101.0)),
            "test:spot:B": minutes(np.full(30, 100.0), skip=[10, 11], delay=0),
        }
    )
    result = engine.study(
        public_registry(), history,
        config(conditions=[{"signal": "cross.price_spread", "params": {"other": "test:spot:B"}, "op": ">", "value": 99}],
               clock={"type": "grid", "step": "1m"}, to=iso(START + 30 * MINUTE)),
    )  # fmt: skip
    assert result.truth[11] == result.truth[12] == -1
    assert (np.delete(result.truth, [0, 11, 12]) == 1).all()


# Prices and outcomes


def anchored(bars, at, sign=1, targets=None):
    at = np.array(at, np.int64)
    return engine.price_anchors(bars, at, targets or [None] * len(at), sign, MINUTE)


def ask(horizon, **params):
    return SimpleNamespace(horizon=horizon, params=params)


def test_entry_is_the_first_open_after_the_decision():
    bars = minutes([10.0, 12, 15, 11, 16, 20])
    anchors = anchored(bars, [START + MINUTE, START + MINUTE + 1])
    assert anchors.reference.tolist() == [10, 10]
    assert anchors.entry_time.tolist() == [START + MINUTE, START + 2 * MINUTE]
    assert anchors.entry_price.tolist() == [10, 12]


def test_forward_measures_have_known_values():
    bars = minutes([10.0, 12, 15, 9, 16, 20])
    anchors = anchored(bars, [START + MINUTE])

    def value(name, horizon="3m", sign=1, **params):
        chosen = anchored(bars, [START + MINUTE], sign)
        definition = public_registry().outcomes["forward." + name]
        filled = {p.name: p.default for p in definition.params} | params
        return definition.evaluate(None, chosen, ask(horizon, **filled)).value[0]

    assert value("return", unit="price") == -1
    assert value("return") == pytest.approx(-10)
    assert value("return", sign=-1) == pytest.approx(10)
    assert value("return", "bars:4", unit="price") == 6
    assert value("positive") == 0
    assert value("exceeds", threshold=5, side="loss") == 1
    assert value("favorable_excursion", unit="price") == 5
    assert value("adverse_excursion", unit="price") == 1
    assert value("favorable_excursion", sign=-1, unit="price") == 1
    assert value("barrier_touch", distance=5, unit="price") == 1
    assert value("barrier_touch", distance=5.1, unit="price") == 0
    assert value("barrier_first", favorable=5, adverse=1, unit="price") == 1
    assert value("barrier_first", sign=-1, favorable=1, adverse=5, unit="price") == -1
    logs = np.diff(np.log([10, 12, 15, 9]))
    assert value("realized_volatility") == pytest.approx(100 * np.sqrt((logs**2).sum()))
    assert anchors.path is bars


def test_one_bar_that_holds_both_barriers_is_ambiguous():
    bars = minutes([10.0, 10, 10], high=np.array([10, 12, 10]), low=np.array([10, 8, 10]))  # fmt: skip
    result = outcomes.barrier_first(None, anchored(bars, [START + MINUTE]), ask("1m", favorable=1, adverse=1, unit="price"))  # fmt: skip
    assert np.isnan(result.value[0]) and result.reason[0] == "ambiguous_bar"


def test_missing_windows_report_why():
    bars = minutes(np.arange(1.0, 31), skip=[15])
    anchors = anchored(bars, [START + m * MINUTE for m in (5, 12, 15, 28, 40)])
    result = outcomes.forward_return(anchors, "5m")
    assert result.reason.tolist() == ["", "gap_or_roll", "no_executable_price", "unresolved", "no_executable_price"]  # fmt: skip
    assert np.isnan(result.value[1:]).all()


def test_a_horizon_inside_a_scheduled_closure_is_not_extended():
    friday = nanoseconds("2026-03-06T20:00:00Z")
    closed = globex_closures(friday - 5 * DAY, friday + 5 * DAY)
    starts = friday + np.arange(120) * MINUTE
    starts = np.append(starts, nanoseconds("2026-03-08T22:00:00Z") + np.arange(60) * MINUTE)  # fmt: skip
    rows = {name: np.arange(1.0, 181) for name in ("open", "high", "low", "close", "volume")}  # fmt: skip
    rows.update(start=starts, available=starts, contract=np.full(180, "X", object))
    bars = assemble(rows, MINUTE, "1m", closed, runs(starts, MINUTE, closed, 0), 0, {})
    assert (bars.segment == 0).all()
    anchors = anchored(bars, [friday + 90 * MINUTE])
    reasons = [outcomes.forward_return(anchors, h).reason[0] for h in ("30m", "2h", "bars:60")]  # fmt: skip
    assert reasons == ["", "market_closed", ""]
    session = outcomes.forward_return(anchors, "sessions:1", "price")
    assert session.value[0] == 120 - 91


def test_targets_keep_the_price_recorded_with_the_event():
    bars = minutes([10.0, 11, 12, 13, 12, 11, 10, 9])
    target = {"id": "level-1", "price": 12.5}
    anchors = anchored(bars, [START + MINUTE, START + 5 * MINUTE], targets=[target, None])  # fmt: skip
    result = outcomes.target_touched(None, anchors, ask("3m"))
    assert result.value[0] == 1 and result.resolved[0] == START + 4 * MINUTE
    assert result.reason[1] == "no_target"


# Engine


def test_the_same_study_has_the_same_digest():
    results = [
        engine.run(
            public_registry(),
            Fixture({"test:spot:A": minutes(wave())}),
            config(horizons=["5m", "bars:3"], strategy={"cost_bps": 1}),
        )
        for _ in range(2)
    ]
    assert results[0] == results[1]
    assert results[0]["coverage"]["matched"] > 10
    again = engine.run(
        public_registry(),
        Fixture({"test:spot:A": minutes(wave())}),
        results[0]["config"],
    )
    assert again == results[0]


def test_results_do_not_change_when_later_data_arrive():
    prices = wave()
    cutoff = START + 300 * MINUTE
    settings = config(to=iso(START + 250 * MINUTE), horizons=["5m"])
    outputs = []
    for close in (prices[:300], prices):
        history = Fixture({"test:spot:A": minutes(close)}, as_of=cutoff)
        outputs.append(engine.run(public_registry(), history, settings)["results"])
    assert outputs[0] == outputs[1]


def test_current_evaluation_reports_age_and_absence():
    bars = minutes(np.arange(1.0, 61))
    ask_now = dict(
        instrument="test:spot:A",
        timeframe="1m",
        conditions=[{"signal": "technical.rate_of_change", "op": ">", "value": 0}],
    )
    at = int(bars.end[-1])
    (now,) = engine.current(
        public_registry(), Fixture({"test:spot:A": bars}, as_of=at), ask_now
    )["conditions"]
    assert now["holds"] is True and now["event_time"] == iso(at)
    (later,) = engine.current(
        public_registry(), Fixture({"test:spot:A": bars}, as_of=at + HOUR), ask_now
    )["conditions"]
    assert later["holds"] is None and later["missing"] == "expired"


def test_strategy_holds_one_position_and_charges_both_sides():
    rows = [(START + m * MINUTE, START + m * MINUTE, 1, START + DAY) for m in (1, 2, 5)]
    history = Fixture({"test:spot:A": minutes([10.0, 10, 11, 11, 11, 11, 22, 22, 22])})
    result = engine.run(
        registered(EVENT, rows), history,
        config(conditions=[{"signal": "test.fixed"}], horizons=["2m"], strategy={"cost_bps": 50}),
    )  # fmt: skip
    strategy = result["strategy"]
    assert [trade["net_return"] for trade in strategy["trades"]] == pytest.approx([9, 99])  # fmt: skip
    assert strategy["skipped"] == {"position_open": 1}


def test_strict_availability_moves_the_decision_after_the_receipt():
    bars = minutes(np.arange(1.0, 61), delay=10 * MINUTE)
    history = Fixture({"test:spot:A": bars}, availability="strict")
    result = engine.study(
        public_registry(), history,
        config(conditions=[{"signal": "technical.momentum", "params": {"period": 2}, "op": ">", "value": 0}]),
    )  # fmt: skip
    first = int(np.flatnonzero(result.truth == 1)[0])
    index = result.matches[0][1][first]
    assert result.anchors.time[first] - result.observations[0].event_time[index] == 10 * MINUTE  # fmt: skip


@pytest.mark.parametrize(
    "changes",
    [
        {"horizons": []},
        {"horizons": ["30s"]},
        {"clock": {"type": "grid", "step": "30s"}},
        {"conditions": [{"signal": "technical.unknown"}]},
        {"conditions": [{"signal": "technical.rsi", "op": "=", "value": 1}]},
        {"conditions": [{"signal": "technical.rsi", "op": ">", "value": 1, "params": {"period": 1}}]},
        {"conditions": [{"signal": "calendar.field", "timeframe": "1h", "op": ">", "value": 1}]},
        {"conditions": [{"signal": "cftc.managed_money", "op": ">", "value": 1}]},
        {"instrument": "../etc"},
        {"side": "both"},
        {"unexpected": 1},
    ],
)  # fmt: skip
def test_invalid_studies_are_rejected(changes):
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 61))})
    with pytest.raises(StudyError):
        engine.study(public_registry(), history, config(**changes))


# Extensions


def test_the_public_catalog_works_without_plugins():
    catalog = extensions.load(public_registry(), []).describe()
    assert catalog["extensions"] == []
    assert {row["owner"] for row in catalog["signals"] + catalog["outcomes"]} == {"core"}  # fmt: skip
    assert {row["kind"] for row in catalog["signals"]} == {EVENT, STATE, FEATURE}


def test_a_plugin_adds_a_signal_and_an_outcome_without_engine_changes():
    registry = extensions.load(public_registry(), [("org.example.levels", EXAMPLE)])
    assert registry.extensions == [{"id": "org.example.levels", "status": "loaded"}]
    # Day one peaks at 20. Day two reaches 20, leaves, and comes back.
    one = np.concatenate([np.linspace(10, 20, 12), np.linspace(19, 12, 12)])
    two = np.array([12.0, 15, 20, 24, 22, 20, 18] + [17] * 17)
    history = Fixture({"test:spot:A": minutes(np.append(one, two), step=HOUR)})
    result = engine.run(
        registry, history,
        config(
            timeframe="1h",
            conditions=[{"signal": "org.example.levels.previous_high_touch"}],
            horizons=["6h"],
            outcomes=[{"outcome": "org.example.levels.returned"}, {"outcome": "forward.target_touched"}],
        ),
    )  # fmt: skip
    assert result["coverage"]["matched"] == 1
    (row,) = result["rows"]
    assert row["target"] == {"id": "TEST:2026-03-03", "price": 20.0}
    assert row["outcomes"] == [1.0, 1.0]


def test_a_failing_plugin_leaves_the_public_catalog_intact(tmp_path):
    broken = tmp_path / "signals.py"
    broken.write_text(
        "from backend.analytics.quantlab.signals.model import Signal\n"
        "def register(registry):\n"
        "    registry.signal(Signal('org.broken.one', 'event', '', '', lambda *_: None))\n"
        "    registry.signal(Signal('technical.rsi', 'event', '', '', lambda *_: None))\n"
    )
    registry = extensions.load(public_registry(), [("org.broken", broken)])
    assert registry.extensions[0]["status"] == "failed"
    assert registry.signals.keys() == public_registry().signals.keys()


def test_python_plugin_api_version_is_checked_before_registration(tmp_path):
    from backend.analytics.quantlab import plugin_api

    assert plugin_api.API_VERSION == 1
    assert plugin_api.Signal is Signal
    incompatible = tmp_path / "signals.py"
    incompatible.write_text(
        "PYTHON_API_VERSION = 2\n"
        "def register(registry):\n"
        "    raise AssertionError('registration must not run')\n"
    )
    registry = extensions.load(public_registry(), [("org.future", incompatible)])
    assert registry.extensions == [
        {"id": "org.future", "status": "failed", "error": "RuntimeError"}
    ]
    assert registry.signals.keys() == public_registry().signals.keys()


@pytest.mark.parametrize(
    ("event", "available", "value"), [(10, 5, 1.0), (10, 10, 0.5), (10.5, 11, 1.0)]
)
def test_invalid_plugin_observations_are_refused(event, available, value):
    batch = Observations(np.array([event]), np.array([available]), np.array([value]))
    with pytest.raises(StudyError):
        batch.validated(Signal("t.t", EVENT, "", "", lambda: None))


def test_a_plugin_outcome_cannot_resolve_before_its_decision():
    def early(history, anchors, request):
        count = len(anchors)
        return OutcomeValues(np.ones(count), anchors.time - 1, np.full(count, "", object))  # fmt: skip

    registry = public_registry()
    registry.outcome(Outcome("test.early", "", early, (Param("x", 1),)))
    history = Fixture({"test:spot:A": minutes(np.arange(1.0, 61))})
    with pytest.raises(StudyError, match="before its evaluation"):
        engine.study(registry, history, config(outcomes=[{"outcome": "test.early"}]))


def test_relative_volume_never_compares_two_contracts():
    contract = np.array(["A"] * 30 + ["B"] * 30, object)
    volume = np.array([100.0] * 30 + [1000.0] * 30)
    parts = SimpleNamespace(volume=volume, contract=contract)
    value = technical.relative_volume(parts, SimpleNamespace(period=5))
    assert np.isnan(value[:5]).all() and np.isnan(value[30:35]).all()
    assert (value[5:30] == 1).all() and (value[35:] == 1).all()


def test_a_rank_correlation_needs_independent_windows_for_a_p_value():
    rng = np.random.default_rng(3)
    path = np.cumsum(rng.normal(size=1300))
    entry = np.arange(1000)
    few = inference.sample(
        entry, path[250:1250] - path[:1000], np.ones(1000, bool), 250
    )
    result = inference.association(few, path[:1000])
    assert result["p"] is None and result["independent"] == 4
    many = inference.sample(entry, rng.normal(size=1000), np.ones(1000, bool), 1)
    assert 0 < inference.association(many, path[:1000])["p"] <= 1


def test_strategy_charges_both_sides_of_a_contract_roll():
    rows = [(START + MINUTE, START + MINUTE, 1, START + DAY)]
    prices = minutes([10.0] * 8, contract=np.array(["A"] * 3 + ["B"] * 5, object))
    prices.segment[:] = 0  # joined at a close that both contracts share
    result = engine.run(
        registered(EVENT, rows), Fixture({"test:spot:A": prices}),
        config(conditions=[{"signal": "test.fixed"}], horizons=["4m"], strategy={"cost_bps": 50}),
    )  # fmt: skip
    (trade,) = result["strategy"]["trades"]
    assert trade["rolls"] == 1 and trade["net_return"] == pytest.approx(-2)
