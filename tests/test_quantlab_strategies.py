"""Backtests on synthetic prices with trades and P&L worked out by hand. No database is opened."""

import gzip
import json
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from backend.analytics.events.reactions.study import StudyError
from backend.analytics.quantlab.signals.model import (
    EVENT,
    FEATURE,
    ExecutionModel,
    Observations,
    Signal,
    Unavailable,
)
from backend.analytics.quantlab.signals.registry import public_registry
from backend.analytics.quantlab.signals.timeline import (
    DAY,
    HOUR,
    MINUTE,
    Intervals,
    iso,
    nanoseconds,
)
from backend.analytics.quantlab.strategies import (
    backtest,
    conditions,
    funding,
    performance,
    store,
    templates,
    terms,
)
from backend.analytics.quantlab.strategies.execution import to_tick
from backend.analytics.quantlab.strategies.simulator import Plan, Settings, Simulator
from test_quantlab_signals import START, Fixture, minutes

NAME = "test:spot:A"
FREE = dict(
    costs=dict(per_unit=0, bps=0),
    execution=dict(params=dict(slippage_ticks=0, slippage_bps=0)),
)


def bars(rows, *, step=HOUR, **columns):
    """Bars from (open, high, low, close) rows."""
    o, h, low, c = (np.array(column, float) for column in zip(*rows))
    return minutes(c, step=step, open=o, high=h, low=low, **columns)


def flat(prices, **columns):
    """Bars whose four prices are equal."""
    return bars([(p, p, p, p) for p in prices], **columns)


def registry_with(**series):
    """Events or numbers known at the close of each hour, by signal name."""
    registry = public_registry()
    for name, (kind, values) in series.items():
        end = START + (np.arange(len(values)) + 1) * HOUR
        batch = Observations(end, end, np.asarray(values, float), end + HOUR)
        signal = Signal(f"test.{name}", kind, "test", "", lambda *_, b=batch: b, timeframes=("1h",))  # fmt: skip
        registry.signal(signal)
    return registry


def fires(count, *at):
    return EVENT, [float(i in at) for i in range(count)]


def strategy(**changes):
    base = dict(
        FREE,
        instrument=NAME,
        timeframe="1h",
        capital=10_000,
        sizing=dict(type="units", value=10),
        limits=dict(max_exposure_pct=1000),
        long=dict(
            entry=dict(all=[dict(signal="test.buy")]),
            exit=dict(any=[dict(signal="test.sell")]),
        ),
        **{"from": iso(START)},
    )
    return dict(base, **changes)


def run(registry, prices, history=None, **changes):
    return backtest.run(
        registry, history or Fixture({NAME: prices}), strategy(**changes)
    )


def only(result):
    assert len(result["trades"]) == 1, result["trades"]
    return result["trades"][0]


# Timing


def test_a_signal_fills_at_the_next_open_with_known_profit_and_costs():
    prices = bars(
        [
            (100, 101, 99, 100),
            (100, 106, 100, 105),  # buy signal at this close
            (110, 121, 109, 120),  # entry at 110
            (125, 126, 119, 120),  # sell signal at this close
            (118, 119, 110, 111),  # exit at 118
            (111, 111, 111, 111),
        ]
    )
    registry = registry_with(buy=fires(6, 1), sell=fires(6, 3))
    trade = only(run(registry, prices))
    assert (trade["entry_price"], trade["exit_price"]) == (110, 118)
    assert trade["entry_time"] == iso(START + 2 * HOUR)
    assert trade["exit_time"] == iso(START + 4 * HOUR)
    assert trade["net"] == 80 and trade["reason"] == "signal" and trade["bars"] == 2
    assert trade["entry_conditions"][0]["event_time"] == iso(START + 2 * HOUR)

    result = run(
        registry, prices,
        costs=dict(per_unit=0.5, bps=10),
        execution=dict(params=dict(slippage_ticks=0, slippage_bps=100)),
    )  # fmt: skip
    trade = only(result)
    # Buys at 110 + 1%, sells at 118 - 1%.
    assert trade["entry_price"] == pytest.approx(111.1)
    assert trade["exit_price"] == pytest.approx(116.82)
    commission = 2 * 10 * 0.5 + (1111 + 1168.2) * 0.001
    assert trade["gross"] == pytest.approx(80)
    assert trade["slippage"] == pytest.approx(11 + 11.8)
    assert trade["commission"] == pytest.approx(commission)
    assert trade["net"] == pytest.approx(80 - 22.8 - commission)
    metrics = result["periods"]["all"]["strategy"]
    assert metrics["final_equity"] == pytest.approx(10_000 + trade["net"])


def test_equity_is_marked_at_every_close():
    prices = flat([100, 100, 110, 90, 120, 120])
    result = run(registry_with(buy=fires(6, 0), sell=fires(6, 4)), prices)
    # Bought at bar 1 for 100 and sold at bar 5 for 120.
    assert result["curve"]["equity"] == [10_000, 10_000, 10_100, 9_900, 10_200, 10_200]
    metrics = result["periods"]["all"]["strategy"]
    assert metrics["max_drawdown"] == pytest.approx(100 * (9900 / 10100 - 1))
    assert metrics["time_in_market"] == pytest.approx(100 * 4 / 6)


def test_a_late_receipt_delays_the_trade():
    registry = public_registry()
    end = START + (np.arange(8) + 1) * HOUR
    known = end.copy()
    known[1] += 2 * HOUR + 1  # published while the fifth bar trades
    known = np.maximum.accumulate(known)
    for name, at in (("buy", 1), ("sell", 6)):
        value = (np.arange(8) == at).astype(float)
        batch = Observations(end, known, value, known + 9 * HOUR)
        registry.signal(Signal(f"test.{name}", EVENT, "test", "", lambda *_, b=batch: b, timeframes=("1h",)))  # fmt: skip
    trade = only(run(registry, flat([1, 2, 3, 4, 5, 6, 7, 8])))
    assert trade["entry_time"] == iso(START + 5 * HOUR) and trade["entry_price"] == 6


def test_changing_the_future_never_changes_earlier_trades():
    close = 100 + np.cumsum(np.random.default_rng(4).normal(size=1500))
    changed = close.copy()
    changed[1200:] = 100 + np.cumsum(np.random.default_rng(5).normal(size=300))
    rules = dict(
        templates.TEMPLATES[0]["strategy"],
        risk=dict(stop_loss=dict(type="atr", value=2)),
    )
    rows = []
    for values in (close, changed):
        result = run(public_registry(), minutes(values, step=HOUR), **rules)
        cut = iso(START + 1200 * HOUR)
        rows.append([t for t in result["trades"] if t["exit_time"] < cut])
    assert len(rows[0]) > 10 and rows[0] == rows[1]


def test_an_old_signal_does_not_trade_after_an_outage():
    prices = flat(range(100, 120), skip=[3, 4, 5])
    result = run(registry_with(buy=fires(20, 2), sell=fires(20)), prices)
    # The signal of bar 2 was first tradable during the outage.
    assert result["trades"] == []


# Stops and targets


RISK = dict(
    stop_loss=dict(type="price", value=5), take_profit=dict(type="price", value=10)
)


@pytest.mark.parametrize(
    "bar, price, reason, same_bar",
    [
        ((100, 104, 95, 99), 95, "stop_loss", None),
        ((93, 96, 92, 94), 93, "stop_loss", None),  # gapped through the stop
        ((100, 110, 96, 104), 110, "take_profit", None),
        ((112, 113, 111, 112), 112, "take_profit", None),  # a better open
        ((100, 111, 94, 100), 95, "stop_loss", "assumed_stop"),  # both touched
        ((94, 111, 93, 100), 94, "stop_loss", None),  # the open settles the order
        ((111, 112, 90, 100), 111, "take_profit", None),
    ],
)
def test_stops_and_targets_fill_conservatively(bar, price, reason, same_bar):
    prices = bars([(100, 100, 100, 100)] * 3 + [bar] + [(100, 100, 100, 100)] * 2)
    registry = registry_with(buy=fires(6, 0), sell=fires(6))
    trade = only(run(registry, prices, risk=RISK))
    assert (trade["exit_price"], trade["reason"], trade["same_bar"]) == (price, reason, same_bar)  # fmt: skip
    assert trade["net"] == 10 * (price - 100)


def test_a_short_position_mirrors_a_long_one():
    prices = bars([(100, 100, 100, 100)] * 2 + [(100, 106, 99, 100)] + [(100,) * 4] * 2)
    registry = registry_with(buy=fires(5, 0), sell=fires(5))
    rules = dict(entry=dict(all=[dict(signal="test.buy")]))
    trade = only(run(registry, prices, long=None, short=rules, risk=RISK))
    assert trade["side"] == "short" and trade["exit_price"] == 105
    assert trade["net"] == -50
    prices = bars([(100, 100, 100, 100)] * 2 + [(100, 101, 89, 95)] + [(95,) * 4] * 2)
    trade = only(run(registry, prices, long=None, short=rules, risk=RISK))
    assert trade["exit_price"] == 90 and trade["net"] == 100


def test_the_entry_bar_can_stop_the_trade():
    prices = bars([(100,) * 4, (100, 101, 94, 100), (100,) * 4])
    trade = only(run(registry_with(buy=fires(3, 0), sell=fires(3)), prices, risk=RISK))
    assert trade["exit_price"] == 95 and trade["exit_inside_bar"] and trade["bars"] == 1


def test_finer_bars_order_a_stop_and_a_target_inside_one_bar():
    minute = np.full(6 * 60, 100.0)
    minute[190:200], minute[220:230] = 111, 94  # the target trades first
    fine = minutes(minute, open=minute, high=minute, low=minute)
    registry = registry_with(buy=fires(6, 0), sell=fires(6))
    trade = only(run(registry, None, Fixture({NAME: fine}), risk=RISK))
    assert trade["same_bar"] == "finer_bars" and trade["reason"] == "take_profit"
    # Lost minutes before the first touch leave the order unknown.
    lost = minutes(minute, open=minute, high=minute, low=minute, skip=range(185, 195))
    history = Fixture({NAME: fine})
    history.bars(NAME, "1h", START, START + 6 * HOUR)
    history._bars.pop((NAME, "1m"), None)
    history.sources = {NAME: lost}
    held = history._bars[NAME, "1h"]
    history._bars[NAME, "1h"] = (START - 99 * DAY, START + 99 * DAY, held[2])
    trade = only(run(registry, None, history, risk=RISK))
    assert trade["same_bar"] == "assumed_stop" and trade["reason"] == "stop_loss"


def test_levels_round_to_ticks_against_the_order():
    assert to_tick(70.013, 0.01, 1) == pytest.approx(70.02)
    assert to_tick(70.017, 0.01, -1) == pytest.approx(70.01)
    assert to_tick(70.02, 0.01, 1) == pytest.approx(70.02)


@pytest.mark.parametrize("holding", ["bars:3", "3h"])
def test_the_holding_period_ends_at_an_open(holding):
    prices = flat(range(100, 110))
    registry = registry_with(buy=fires(10, 0), sell=fires(10))
    trade = only(run(registry, prices, risk=dict(max_holding=holding)))
    assert trade["reason"] == "max_holding"
    assert (trade["entry_price"], trade["exit_price"]) == (101, 104)


# Conditions


def tree(registry, raw, count, prices=None):
    history = Fixture({NAME: prices or flat([100.0] * count)})
    defaults = dict(instrument=NAME, timeframe="1h")
    resolved = conditions.resolve(registry, history, raw, defaults)
    at = START + np.arange(count) * HOUR
    end = START + count * HOUR
    found = conditions.evaluate(registry, history, resolved, at, HOUR, START, end, HOUR)
    return found.truth.tolist()


def test_unknown_values_follow_three_valued_logic():
    nan = np.nan
    registry = registry_with(
        a=(FEATURE, [1, 1, 1, 0, 0]), b=(FEATURE, [1, 0, nan, nan, 1])
    )
    a, b = (dict(signal=f"test.{n}", op=">", value=0.5) for n in "ab")
    # The value of hour i is known at the open of hour i + 1.
    assert tree(registry, dict(all=[a, b]), 6) == [-1, 1, 0, -1, 0, 0]
    assert tree(registry, dict(any=[a, b]), 6) == [-1, 1, 1, 1, -1, 1]
    nested = dict(all=[a, dict(any=[b, dict(all=[a, a])])])
    assert tree(registry, nested, 6) == [-1, 1, 1, 1, 0, 0]


def test_crossings_of_a_level_and_of_another_signal():
    registry = registry_with(
        a=(FEATURE, [1, 3, 5, 5, 1, 4]), b=(FEATURE, [2, 2, 6, 4, 4, 4])
    )
    up = dict(signal="test.a", op="crosses_above", value=2)
    assert tree(registry, up, 7) == [-1, -1, 1, 0, 0, 0, 1]
    pair = dict(signal="test.a", op="crosses_above", other=dict(signal="test.b"))
    assert tree(registry, pair, 7) == [-1, -1, 1, 0, 1, 0, 0]
    down = dict(pair, op="crosses_below")
    assert tree(registry, down, 7) == [-1, -1, 0, 1, 0, 1, 0]
    assert tree(registry, dict(pair, op=">"), 7) == [-1, 0, 1, 0, 1, 0, 0]


def test_an_event_stays_valid_for_its_window():
    registry = registry_with(a=fires(8, 2))
    event = dict(signal="test.a")
    assert tree(registry, event, 9)[1:] == [-1, 0, 1, 0, 0, 0, 0, 0]
    for within in ("3h", "bars:3"):
        assert tree(registry, dict(event, within=within), 9)[4:] == [1, 1, 0, 0, 0]


def test_an_indicator_still_warming_up_is_reported():
    prices = flat([100] * 40)
    for unknown, warned in ((20, True), (1, False)):
        values = np.where(np.arange(40) < unknown, np.nan, 0)
        result = run(registry_with(buy=(EVENT, values), sell=fires(40)), prices)
        assert any("long entry conditions were unknown" in text for _, text in result["limits"]) is warned  # fmt: skip
    assert ["warning", "The strategy opened no position in this range."] in result["limits"]  # fmt: skip


def test_a_persistent_condition_enters_once_unless_asked():
    prices = flat([100] * 5 + [90] + [100] * 6)
    level = FEATURE, [0, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0]
    registry = registry_with(a=level)
    rules = dict(
        long=dict(entry=dict(all=[dict(signal="test.a", op=">", value=0.5)])),
        risk=dict(stop_loss=dict(type="price", value=5)),
    )
    once = run(registry, prices, **rules)
    assert only(once)["reason"] == "stop_loss"
    again = run(registry, prices, **rules, trigger="always")
    assert [t["entry_time"] for t in again["trades"]] == [iso(START + h * HOUR) for h in (2, 6)]  # fmt: skip


def test_a_condition_can_use_another_timeframe():
    close = np.concatenate([np.full(100, 100.0), np.linspace(100, 150, 100)])
    entry = dict(signal="technical.rate_of_change", timeframe="4h", params=dict(period=2), op=">", value=1)  # fmt: skip
    history = Fixture({NAME: minutes(close, step=HOUR)})
    found = tree(public_registry(), entry, 200, minutes(close, step=HOUR))
    first = found.index(1)
    assert first % 4 == 0 and first > 100  # known at the close of a four-hour bar
    assert history is not None


@pytest.mark.parametrize(
    "changes, message",
    [
        (dict(long=None), "Add an entry"),
        (dict(long=dict(entry=dict(all=[]))), "at least one"),
        (dict(long=dict(entry=dict(signal="test.none"))), "Unknown signal"),
        (dict(sizing=dict(type="risk", value=1)), "needs a stop loss"),
        (dict(risk=dict(stop_loss=dict(type="percent", value=100))), "below 100"),
        (dict(out_of_sample_from="2030-01-01"), "inside the range"),
        (dict(surprise=1), "Unknown field"),
        (dict(execution=dict(model="test.none")), "Unknown execution model"),
        (dict(long=dict(entry=dict(signal="test.buy", within="soon"))), "validity"),
        (dict(long=dict(entry=dict(all=[dict(all=[dict(all=[dict(all=[dict(signal="test.buy")])])])]))), "levels"),
    ],
)  # fmt: skip
def test_invalid_strategies_are_refused(changes, message):
    registry = registry_with(buy=fires(5, 1), sell=fires(5))
    with pytest.raises(StudyError, match=message):
        run(registry, flat([1, 2, 3, 4, 5]), **changes)


def test_a_resolved_strategy_repeats_the_same_result():
    close = 100 + np.cumsum(np.random.default_rng(8).normal(size=900))
    prices = minutes(close, step=HOUR)
    for template in templates.TEMPLATES:
        first = run(public_registry(), prices, **template["strategy"])
        again = backtest.run(
            public_registry(), Fixture({NAME: prices}), first["config"]
        )
        assert again["result_sha256"] == first["result_sha256"], template["id"]


# Sizing and limits


@pytest.mark.parametrize(
    "sizing, limits, units",
    [
        (dict(type="units", value=3), {}, 3),
        (dict(type="capital", value=2_550), {}, 25.5),
        (dict(type="equity", value=50), {}, 50),
        (dict(type="risk", value=1), {}, 20),  # 100 at risk over a distance of 5
        (dict(type="units", value=500), {}, 100),  # cut to the capital
        (dict(type="units", value=500), dict(max_exposure_pct=200), 200),
        (dict(type="units", value=500), dict(max_units=7), 7),
    ],
)
def test_position_sizes(sizing, limits, units):
    registry = registry_with(buy=fires(4, 0), sell=fires(4))
    stop = dict(stop_loss=dict(type="percent", value=5))
    trade = only(run(registry, flat([100] * 4), sizing=sizing, limits=limits, risk=stop))  # fmt: skip
    assert trade["units"] == pytest.approx(units)


def test_the_size_comes_from_the_last_close_not_the_fill():
    registry = registry_with(buy=fires(4, 0), sell=fires(4))
    trade = only(run(registry, flat([100, 125, 125, 125]), sizing=dict(type="equity", value=100)))  # fmt: skip
    assert trade["units"] == 100 and trade["entry_price"] == 125


# Futures


FUTURE = "futures:CL"


def daily_futures(rows, contract, roll_open=None):
    """Consecutive UTC days stand in for sessions, so the prices stay easy to follow."""
    prices = bars(rows, step=DAY, contract=np.array(contract, object))
    prices.segment[:] = 0
    if roll_open is not None:
        prices.roll_open = np.array(roll_open, float)
    return prices


def futures_run(prices, buy, sell, **changes):
    registry = public_registry()
    end = prices.end
    for name, at in (("buy", buy), ("sell", sell)):
        value = (np.arange(len(end)) == at).astype(float)
        batch = Observations(end, end, value, end + DAY)
        registry.signal(Signal(f"test.{name}", EVENT, "test", "", lambda *_, b=batch: b, timeframes=("1d",)))  # fmt: skip
    changes = dict(
        dict(instrument=FUTURE, timeframe="1d", sizing=dict(type="units", value=1), capital=1e6),
        **changes,
    )  # fmt: skip
    return backtest.run(registry, Fixture({FUTURE: prices}), strategy(**changes))


NAN = np.nan
ROLLED = [(70,) * 4, (71,) * 4, (72,) * 4, (76, 77, 76, 77), (78,) * 4, (79,) * 4]
CONTRACTS = ["CL 1"] * 3 + ["CL 2"] * 3


def test_a_roll_trades_both_contracts_at_their_own_prices():
    prices = daily_futures(ROLLED, CONTRACTS, [NAN, NAN, NAN, 73, NAN, NAN])
    result = futures_run(prices, 0, 4, costs=dict(per_unit=2, bps=0),
                         execution=dict(params=dict(slippage_ticks=1, slippage_bps=0)))  # fmt: skip
    trade = only(result)
    # 71 to 73 in the first contract, 76 to 79 in the second. The gap of 3 is no profit.
    assert trade["gross"] == pytest.approx(5000)
    assert trade["slippage"] == pytest.approx(4 * 0.01 * 1000)
    assert trade["commission"] == 8
    assert (trade["entry_contract"], trade["exit_contract"]) == ("CL 1", "CL 2")
    assert [r["sold_or_bought"] for r in trade["rolls"]] == pytest.approx([72.99])
    # The mark on the roll day values the new contract: 2 + (77 - 76), less costs.
    assert result["curve"]["equity"][3] == pytest.approx(1e6 + 3000 - 6 - 30)


def test_a_stop_keeps_its_distance_through_a_roll():
    rows = [*ROLLED[:3], (76, 76, 73.5, 74), (74,) * 4, (74,) * 4]
    prices = daily_futures(rows, CONTRACTS, [NAN, NAN, NAN, 73, NAN, NAN])
    trade = only(futures_run(prices, 0, 9, risk=dict(stop_loss=dict(type="price", value=0.5))))  # fmt: skip
    # Entry 71, stop 70.5. After the roll the stop is 73.5, three higher.
    assert trade["exit_price"] == pytest.approx(73.5)
    assert trade["gross"] == pytest.approx(2000 - 2500)


def test_a_position_can_leave_at_the_roll_or_at_the_last_bar_of_a_contract():
    prices = daily_futures(ROLLED, CONTRACTS, [NAN, NAN, NAN, 73, NAN, NAN])
    trade = only(futures_run(prices, 0, 4, execution=dict(FREE["execution"], roll="exit")))  # fmt: skip
    assert (trade["reason"], trade["exit_price"]) == ("contract_roll", 73)
    result = futures_run(daily_futures(ROLLED, CONTRACTS), 0, 4)
    trade = only(result)
    assert (trade["reason"], trade["exit_price"]) == ("contract_end", 72)
    assert result["curve"]["equity"][2] == pytest.approx(1e6 + 1000)
    assert any("expiring contract" in text for _, text in result["limits"])


def test_contract_terms_scale_profit_and_whole_contracts():
    prices = daily_futures([(p,) * 4 for p in (70, 70, 71, 72)], ["CL 1"] * 4)
    sized = dict(type="capital", value=150_000)
    trade = only(futures_run(prices, 0, 2, sizing=sized))
    assert trade["units"] == 2 and trade["gross"] == 2 * 1000 * 2
    result = futures_run(prices, 0, 2, sizing=dict(type="capital", value=50_000))
    assert result["trades"] == [] and result["skipped"] == {"below_minimum_size": 1}
    assert any("smallest tradable size, 1 contract" in text for _, text in result["limits"])  # fmt: skip
    # Corn is quoted in cents: a move of one cent is worth 50 dollars.
    corn = strategy(instrument="futures:ZC", timeframe="1d", long=dict(entry=dict(signal="technical.momentum", params=dict(period=2), op=">", value=0)))  # fmt: skip
    config, contract = backtest.resolve(public_registry(), Fixture({"futures:ZC": prices}), corn)  # fmt: skip
    assert contract.point_value == 50 and contract.tick == 0.25


# Missing data


def test_a_long_gap_closes_the_position_and_is_reported():
    prices = flat(range(100, 160), skip=range(5, 40))
    registry = registry_with(buy=fires(60, 1), sell=fires(60))
    result = run(registry, prices)
    trade = only(result)
    assert (trade["reason"], trade["exit_price"]) == ("data_gap", 104)
    assert result["limits"][0][0] == "insufficient"
    held = only(run(registry, prices, execution=dict(FREE["execution"], max_gap="2d")))
    assert held["reason"] == "end_of_range" and held["unobserved_hours"] == 35


# Results


def test_annualized_results_count_the_days_without_prices():
    equity = 10_000 * np.exp(
        np.cumsum(np.random.default_rng(5).normal(0.001, 0.01, 200))
    )
    days = np.append(np.arange(100), np.arange(265, 365))  # a 165-day hole in one year
    calendar = SimpleNamespace(per_year=365, day=lambda end: (end - 1) // DAY)
    got = performance.summary(
        calendar, START + (days + 1) * DAY, equity, np.ones(200), [], 0, 10_000
    )
    assert got["trading_days"] == 200
    assert got["annualized_return"] == pytest.approx(got["total_return"])
    returns = np.diff(np.append(10_000, equity)) / np.append(10_000, equity)[:-1]
    assert got["annualized_volatility"] == pytest.approx(
        100 * returns.std(ddof=1) * 200**0.5
    )


def test_split_adjusted_prices_are_not_rounded_to_a_cent(tmp_path):
    shares = terms.load(tmp_path, "equity:PENNY")
    assert shares.tick is None
    assert to_tick(0.50 * 1.0001, shares.tick, 1) == pytest.approx(0.50005)


def test_metrics_match_direct_definitions():
    hours = 24 * 60
    close = 100 * np.exp(np.cumsum(np.random.default_rng(2).normal(0, 0.004, hours)))
    prices = minutes(close, step=HOUR)
    buys, sells = np.arange(10, hours - 50, 40), np.arange(30, hours - 30, 40)
    registry = registry_with(buy=fires(hours, *buys), sell=fires(hours, *sells))
    cut = START + 40 * DAY
    result = run(registry, prices, out_of_sample_from=iso(cut))
    trades = result["trades"]
    expected = [10 * (prices.open[s + 1] - prices.open[b + 1]) for b, s in zip(buys, sells)]  # fmt: skip
    assert [t["net"] for t in trades] == pytest.approx(expected)
    metrics = result["periods"]["all"]["strategy"]
    net = np.array(expected)
    assert metrics["profit_factor"] == pytest.approx(net[net > 0].sum() / -net[net < 0].sum())  # fmt: skip
    assert metrics["win_rate"] == pytest.approx(100 * np.mean(net > 0))
    assert metrics["expectancy"] == pytest.approx(net.mean())
    position = np.zeros(hours)
    for b, s in zip(buys, sells):
        position[b + 1 : s + 1] = 10
    equity = 10_000 + np.cumsum(position * (prices.close - prices.open))
    daily = equity[23::24]
    returns = np.diff(np.append(10_000, daily)) / np.append(10_000, daily)[:-1]
    assert metrics["sharpe"] == pytest.approx(returns.mean() / returns.std(ddof=1) * 365**0.5)  # fmt: skip
    downside = np.sqrt(np.mean(np.minimum(returns, 0) ** 2))
    assert metrics["sortino"] == pytest.approx(returns.mean() / downside * 365**0.5)
    assert metrics["annualized_return"] == pytest.approx(100 * ((equity[-1] / 10_000) ** (365 / 60) - 1))  # fmt: skip
    inside, outside = (result["periods"][k]["strategy"] for k in ("in_sample", "out_of_sample"))  # fmt: skip
    assert inside["trades"] + outside["trades"] == len(trades)
    assert (1 + inside["total_return"] / 100) * (1 + outside["total_return"] / 100) == pytest.approx(equity[-1] / 10_000)  # fmt: skip
    months = result["returns"]["monthly"]
    assert [m["period"] for m in months] == ["2026-03", "2026-04"]
    assert np.prod([1 + m["value"] / 100 for m in months]) == pytest.approx(equity[-1] / 10_000)  # fmt: skip
    passive = result["periods"]["all"]["benchmark"]["total_return"]
    assert passive == pytest.approx(100 * (close[-1] / prices.open[0] - 1))
    assert sum(result["distribution"]["counts"]) == len(trades)


def test_losing_everything_ends_the_test():
    prices = flat([100, 100, 50, 5, 200, 200])
    registry = registry_with(buy=fires(6, 0), sell=fires(6))
    result = run(registry, prices, sizing=dict(type="equity", value=150), limits=dict(max_exposure_pct=150))  # fmt: skip
    assert only(result)["reason"] == "depleted" and result["depleted"]
    assert result["curve"]["equity"][-1] < 0


# Extension and storage


def test_a_plugin_execution_model_prices_and_refuses_orders():
    seen = []

    def price(history, order):
        seen.append((order.kind, order.side, order.path.volume[order.bar]))
        return None if order.price > 104 and order.side > 0 else order.price + order.side  # fmt: skip

    registry = registry_with(buy=fires(10, 0, 5), sell=fires(10, 2))
    with pytest.raises(ValueError):
        registry.scoped("other").execution(ExecutionModel("mine.wide", "", price))
    registry.scoped("mine").execution(ExecutionModel("mine.wide", "", price))
    result = run(registry, flat(range(100, 110)), execution=dict(model="mine.wide"))
    trade = only(result)
    assert (trade["entry_price"], trade["exit_price"]) == (102, 102)
    assert result["skipped"] == {"not_filled": 1}
    assert seen[0] == ("market", 1, 1.0)
    registry.remove("mine")
    assert "mine.wide" not in registry.executions


def test_a_run_is_kept_with_its_summary(tmp_path):
    registry = registry_with(buy=fires(6, 1), sell=fires(6, 3))
    history = Fixture({NAME: flat([1, 2, 3, 4, 5, 6])})
    history.root = tmp_path
    request = dict(strategy=strategy(), name="Example", strategy_version=2)
    first = store.run(registry, history, request, lambda *_: None)
    folder = tmp_path / store.FOLDER
    whole = json.loads(gzip.decompress((folder / f"{first['id']}.json.gz").read_bytes()))  # fmt: skip
    summary = json.loads((folder / f"{first['id']}.json").read_bytes())
    assert whole["trades"] == first["trades"] and "trades" not in summary
    assert summary["name"] == "Example" and summary["strategy_version"] == 2
    again = store.run(registry, history, request, lambda *_: None)
    assert again["id"] == first["id"] and len(list(folder.iterdir())) == 2
    with pytest.raises(StudyError):
        store.run(registry, history, dict(request, name=""), lambda *_: None)


def test_templates_run_without_plugins_and_no_prices_is_an_error():
    close = 100 + np.cumsum(np.random.default_rng(8).normal(size=3000))
    for template in templates.TEMPLATES:
        result = run(public_registry(), minutes(close, step=HOUR), **template["strategy"])  # fmt: skip
        assert result["trades"], template["id"]
    with pytest.raises(Unavailable, match="no stored"):
        run(public_registry(), minutes(close, step=HOUR), **template["strategy"],
            **{"from": iso(START + 140 * DAY)})  # fmt: skip
    assert Intervals().pairs == [] and nanoseconds(iso(START)) == START


# Funding, exact ticks and unknown listings


def paid(trades, run_bars, times, rates):
    """Funding of every trade, worked out settlement by settlement from the definition."""
    totals = []
    for trade in trades:
        total = 0.0
        sign = 1 if trade["side"] == "long" else -1
        for at, rate in zip(times, rates):
            if not trade["entry_time"] < at <= trade["exit_time"]:
                continue
            inside = trade["exit_inside_bar"] and at > trade["exit_time"] - HOUR
            # The mark is the first close at or after the settlement, or the exit itself.
            level = trade["exit_price"] if inside else next(c for e, c in run_bars if e >= at)  # fmt: skip
            amount = sign * trade["units"] * level * rate
            if not inside or at < trade["exit_time"] and amount > 0:
                total += amount
        totals.append(total)
    return totals


@pytest.mark.parametrize("seed", range(6))
def test_funding_matches_an_independent_calculation(seed):
    rng = np.random.default_rng(seed)
    count = 400
    close = 100 + np.cumsum(rng.normal(size=count))
    path = minutes(close, step=HOUR, high=close + 2, low=close - 2)
    times = START + np.arange(1, count // 8) * 8 * HOUR + int(seed % 2) * 20 * MINUTE
    rates = rng.normal(0, 0.001, len(times))
    long, short = (rng.random(count) < 0.05 for _ in range(2))
    leave = rng.random(count) < 0.1
    plan = Plan(long & ~short, short & ~long, leave, leave, np.full(count, count))
    contract = replace(terms.load(None, "futures:CL"), point_value=1.0, tick=None, lot=1e-8, minimum=1e-8)  # fmt: skip
    settings = Settings(
        100_000, dict(type="units", value=3), contract, stop=dict(type="price", value=4),
        funding=funding.settlements(
            times, rates, np.full(len(times), np.nan), interval_hours=[8] * len(times),
        ),
    )  # fmt: skip
    result = Simulator(path, plan, settings, lambda kind, side, units, price, *_: price).run(0, count)  # fmt: skip
    trades = result.trades
    known = list(zip(path.end.tolist(), path.close.tolist()))
    expected = paid(trades, known, times.tolist(), rates.tolist())
    assert len(trades) > 10 and any(expected)
    assert [t["funding"] for t in trades] == pytest.approx(expected)
    assert result.equity[-1] == pytest.approx(100_000 + sum(t["net"] for t in trades))
    assert all(t["funding_known"] for t in trades if t["entry_time"] >= times[0] - 8 * HOUR and t["exit_time"] <= times[-1])  # fmt: skip


def test_missing_settlements_are_reported_and_never_assumed_to_be_zero():
    times = START + np.array([8, 16, 24, 48, 56, 64]) * HOUR
    stored = funding.settlements(
        times,
        np.zeros(6),
        np.full(6, np.nan),
        fixed_interval=8 * HOUR,
    )
    hour = lambda a, b: stored.covers(START + a * HOUR, START + b * HOUR)  # noqa: E731
    assert hour(1, 23) and hour(9, 24) and hour(49, 71)
    assert hour(20, 30) and hour(26, 30) and hour(41, 47)  # the next is due at 32
    assert not hour(20, 33) and not hour(26, 33) and not hour(23, 50)
    assert not hour(1, 90) and not hour(30, 39)
    assert not hour(60, 72) and not hour(80, 81)
    assert not funding.settlements([], [], []).covers(START, START + HOUR)


def test_sparse_funding_does_not_prove_a_slower_settlement_schedule():
    times = START + np.array([8, 24]) * HOUR
    start, end = START + 12 * HOUR, START + 21 * HOUR
    for cadence in ({}, {"fixed_interval": 8 * HOUR}, {"interval_hours": [8, 8]}):
        stored = funding.settlements(times, [0.01, 0.01], [100, 100], **cadence)
        assert not stored.covers(start, end)
        assert not stored.between(start, end)
    fixed = funding.settlements(
        times, [0.01, 0.01], [100, 100], fixed_interval=8 * HOUR
    )
    assert fixed.covers(start, START + 15 * HOUR)
    assert not fixed.covers(start, START + 16 * HOUR)
    assert fixed.covers(START + 16 * HOUR, end)


def test_variable_funding_only_certifies_the_recorded_intervals():
    times = START + np.array([8, 12, 14]) * HOUR
    stored = funding.settlements(
        times,
        [0, 0, 0],
        [100, 100, 100],
        interval_hours=[8, 4, 2],
    )
    assert stored.covers(START, times[-1])
    assert not stored.covers(START, times[-1] + HOUR)


@pytest.mark.parametrize("tick", [0.01, 0.001, 0.005, 0.1, 0.25, 0.00001])
def test_levels_are_the_decimal_prices_of_their_tick(tick):
    digits = 5
    for steps in range(1, 5000, 7):
        price = round(steps * tick, digits)
        assert to_tick(price, tick, 1) == to_tick(price, tick, -1) == price


def test_a_perpetual_future_outside_the_listings_is_refused(tmp_path):
    with pytest.raises(Unavailable, match="stored listings"):
        terms.load(tmp_path, "kraken:perp:PF_NOTLISTED")
    assert terms.load(tmp_path, "kraken:perp:PF_XBTUSD").describe()["position"] == "perpetual future"  # fmt: skip


def test_capital_that_a_bar_would_have_used_up_is_reported():
    prices = bars([(100,) * 4, (100, 101, 40, 100), (100,) * 4])
    settings = dict(sizing=dict(type="equity", value=200), limits=dict(max_exposure_pct=200))  # fmt: skip
    result = run(registry_with(buy=fires(3, 0), sell=fires(3)), prices, **settings)
    assert any("used up the whole capital" in text for _, text in result["limits"])
