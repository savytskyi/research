from datetime import date, timedelta
import math

import pytest

from backend.analytics.quantlab import data, studies, validation
from backend.markets.pricing.clprices_ibkr import sessions


def sample_prices(count=160):
    days = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(count)]
    levels = {day: 100 + i * 0.1 + math.sin(i) for i, day in enumerate(days)}
    signals = [(day, i % 2, i % 2) for i, day in enumerate(days)]
    return days, levels, signals


def test_conditional_effect_uses_unmatched_controls_and_accounts_for_overlap():
    days, levels, signals = sample_prices()
    prices = data.level_series(days, levels)
    candidates = studies.entries(prices, signals, days[0], days[-1])
    result = studies.conditional(prices, candidates, "above", 1, 5, days[-1])

    assert result["summary"]["n"] + result["nonmatched"]["n"] == result["baseline"]["n"]
    assert result["overlap"]["eligible"] < result["baseline"]["n"]
    assert result["nonoverlap"] < result["summary"]["n"]
    difference = result["summary"]["mean"] - result["nonmatched"]["mean"]
    assert result["effect"]["mean_difference"] == pytest.approx(difference)
    assert result["effect"]["ci95"][0] < difference < result["effect"]["ci95"][1]
    assert result["effect"]["standardized_mean_difference"] is not None
    assert result["effect"]["lag_sessions"] >= 5


def test_holm_counts_untestable_horizons_in_the_family():
    days, levels, signals = sample_prices(60)
    prices = data.level_series(days, levels)
    candidates = studies.entries(prices, signals, days[0], days[-1])
    result = validation.family(
        prices, candidates, "above", 1, [1, 20], days[-1], scope="holdout"
    )
    short, long = result["comparisons"]

    assert result["scope"] == "holdout"
    assert short["p"] is not None
    assert short["adjusted_p"] == pytest.approx(min(1, 2 * short["p"]))
    assert long["ci95"] is None and long["adjusted_p"] is None


def test_walk_forward_excludes_outcomes_through_the_decision_date():
    days, levels, signals = sample_prices()

    def run(levels):
        prices = data.level_series(days, levels)
        candidates = studies.entries(prices, signals, days[0], days[-1])
        return validation.walk_forward(
            prices, candidates, "above", 1, 3, days[100], days[-1]
        )

    original = run(levels)
    changed = run(
        {
            day: value * 1.5 if day >= days[100] else value
            for day, value in levels.items()
        }
    )
    assert original["n"] > 0
    assert all(row["train_end"] < row["signal"] for row in original["rows"])
    assert original["rows"][0]["signal"] == days[100]
    assert original["rows"][0]["prediction"] == changed["rows"][0]["prediction"]
    assert original["rows"][0]["baseline"] == changed["rows"][0]["baseline"]


def test_holdout_begins_at_declared_cutoff_and_drops_crossing_development_outcomes():
    days, levels, signals = sample_prices()
    prices = data.level_series(days, levels)
    result = validation.evaluate(
        prices,
        signals,
        days[0],
        days[-1],
        days[80],
        kind="conditional",
        op="above",
        threshold=1,
        horizon=5,
        side="long",
        bps=5,
        exit_op=None,
        exit_threshold=0,
        mode="fixed",
    )

    assert result["development"]["end"] == days[79]
    assert all(
        row["exit"] < days[80] for row in result["development"]["result"]["rows"]
    )
    assert all(row["signal"] >= days[80] for row in result["holdout"]["result"]["rows"])


def test_passive_strategy_benchmark_uses_same_period_rolls_and_costs():
    days = sessions("2025-01-21", "2025-01-24")
    prices = data.series(
        days,
        [100, 103, 105, 110],
        [None, 0.03, 0.02, 0.05],
        [False, True, False, False],
    )
    result = studies.strategy(
        prices,
        {1: (days[0], 1, 1)},
        "above",
        1,
        20,
        days[-1],
        "long",
        10,
        None,
        0,
        start=days[0],
        planned_close=days[-1],
    )

    assert result["rows"][0]["exit"] == days[-1]
    assert result["benchmark"]["start"] == days[0]
    assert result["benchmark"]["end"] == days[-1]
    assert result["benchmark"]["cumulative"] == pytest.approx(
        100 * (math.exp(0.1) * 0.999**4 - 1)
    )
    assert result["cumulative"] == pytest.approx(100 * (math.exp(0.07) * 0.999**2 - 1))


def test_validation_does_not_liquidate_on_last_bar_when_cutoff_close_is_missing():
    days = sessions("2025-01-21", "2025-01-23")
    prices = data.level_series(days, dict(zip(days, [100, 103, 105], strict=True)))
    result = studies.strategy(
        prices,
        {1: (days[0], 1, 1)},
        "above",
        1,
        20,
        "2025-01-24",
        "long",
        10,
        None,
        0,
        start=days[0],
        planned_close="2025-01-24",
    )

    assert result["status"] == "open"
    assert result["rows"] == []
    assert result["benchmark"]["excess"] is None
