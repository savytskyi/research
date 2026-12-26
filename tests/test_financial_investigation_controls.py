"""Independent comparison values for selected audit boundaries."""

from datetime import date

import pytest

from backend.analytics.quantlab import studies
from backend.markets.energy.units import convert
from backend.markets.macro_market.cross_asset import daily_returns
from tests.test_equity_valuation_basis import current, filing, split
from tests.test_options_strategy_engine import TODAY, StrategyEngine, chain, quote
from tests.test_quantlab_contract_availability import JAN_7, JAN_8, JAN_9, roll_prices


def test_volume_rates():
    assert convert(29, "mb", "kb/d", days=29).value == pytest.approx(1000)
    assert convert(-29000, "MMcf", "bcf/d", days=29).value == pytest.approx(-1)
    with pytest.raises(ValueError):
        convert(29, "mb", "kb/d")
    with pytest.raises(ValueError):
        convert(29, "mb", "bcf/d", days=29)


def test_signed_denominators():
    days = [date(2025, 1, i) for i in range(1, 8)]
    values = dict(zip(days, [10, 0, -5, 10, 12, None, 24]))
    assert [v for d, v in daily_returns(days, values)] == [
        None,
        None,
        None,
        None,
        pytest.approx(0.2),
        None,
        None,
    ]


def test_net_splits():
    actions = [split("2025-03-03", "3:2"), split("2025-08-01", "1:3")]
    for evidence in (actions, actions[::-1], actions + [actions[0]]):
        result = current(filing(), evidence, price=200)
        assert result["market_cap"] == 100000000 and result["pe"] == 10
    assert (
        current(filing(), [split("2025-03-03", "")], price=200).get("market_cap")
        is None
    )


def test_missing_wing():
    sell, buy = quote("C", 110, 9), quote("C", 125, 3)
    assert StrategyEngine(chain(sell, buy), TODAY).evaluate("credit_call").candidates
    assert not StrategyEngine(chain(sell), TODAY).evaluate("credit_call").candidates


def test_roll_and_fees():
    deliveries = [
        ("2025-01", "2024-12-27"),
        ("2025-02", "2025-01-15"),
        ("2025-03", "2025-02-26"),
    ]
    bars = [(2, JAN_7, 100), (2, JAN_8, 102), (3, JAN_8, 60), (3, JAN_9, 63)]

    def evaluate(rows):
        prices = roll_prices("NG", deliveries, rows, start=JAN_7, end=JAN_9)
        return studies.strategy(
            prices, {0: ("2025-01-06", 1, 1)}, "above", 1, 2, JAN_9, "long", 10, None, 0
        )

    for rows in (bars, bars[::-1]):
        result = evaluate(rows)
        assert result["status"] == "complete"
        assert result["cumulative"] == pytest.approx(100 * (1.02 * 1.05 * 0.999**4 - 1))
    for j in (1, 2):
        assert evaluate(bars[:j] + bars[j + 1 :])["status"] == "missing"
    for close in (0, -1):
        assert (
            evaluate([bars[0], (2, JAN_8, close), *bars[2:]])["status"]
            == "non_positive_price"
        )
