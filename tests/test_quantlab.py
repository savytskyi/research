from datetime import date, timedelta
import math

import pytest

from backend.analytics.quantlab import data, studies
from backend.analytics.quantlab.api import request
from backend.markets.pricing.clprices_ibkr import sessions


DAYS = [f"2025-01-{i:02}" for i in range(1, 17)]


def test_missing_futures_history_returns_empty_studies(tmp_path):
    base = {"market": "NG", "start": DAYS[0], "end": DAYS[-1]}
    for kind in ("conditional", "strategy", "events", "cross"):
        result = request(tmp_path, {**base, "study": kind})
        assert result["coverage"] == dict(first=None, last=None, observed=0, expected=0)
        assert result["pairs" if kind == "cross" else "rows"] == []


def test_futures_switch_uses_outgoing_contract_and_keeps_missing_marks():
    days = sessions("2026-11-23", "2026-12-01")
    contracts = [
        dict(con_id=1, expiration_date="2026-12-03"),
        dict(con_id=2, expiration_date="2026-12-21"),
    ]
    bars = {(1, days[i]): 50 + i for i in (0, 1, 2)}
    bars.update({(2, days[i]): 70 + i for i in (2, 3, 5)})
    prices = data.futures_series(contracts, bars, days, days[-1])
    assert prices.roll[2]
    assert prices.price[2] == 72
    assert math.expm1(prices.trade_ret[2]) == pytest.approx(52 / 51 - 1)
    assert math.expm1(prices.forward(1, 2)[0]) == pytest.approx(52 / 51 * 73 / 72 - 1)
    assert prices.forward(2, 3) is None
    for end in days:
        prefix = data.futures_series(
            contracts,
            {key: value for key, value in bars.items() if key[1] <= end},
            sessions(days[0], end),
            end,
        )
        n = len(prefix.sessions)
        for field in ("held_contracts", "roll_marks"):
            expected = prices.lineage[field]
            if field == "roll_marks":
                expected = [mark for mark in expected if mark["day"] <= end]
            else:
                expected = expected[:n]
            assert prefix.lineage[field] == expected
        assert prefix.trade_ret.tolist() == pytest.approx(
            prices.trade_ret[:n], nan_ok=True
        )


def test_conditional_waits_for_next_close_and_rejects_outcomes_past_end():
    prices = data.level_series(DAYS, {d: 100 + i for i, d in enumerate(DAYS)})
    candidates = studies.entries(
        prices, [(DAYS[0], 1, 1), (DAYS[3], 2, 2)], DAYS[0], DAYS[6]
    )
    result = studies.conditional(prices, candidates, "above", 1, 3, DAYS[6])
    assert result["matched"] == 2
    assert result["summary"]["n"] == 1
    assert result["rows"][0]["entry"] == DAYS[1]
    assert result["rows"][0]["exit"] == DAYS[4]


def test_percentile_excludes_current_and_future_values():
    days = list(data.date_range("2025-01-01", "2025-02-01"))
    raw = [(str(day), float(i)) for i, day in enumerate(days)]
    scores = list(studies.score_signals(raw, "percentile"))
    assert scores[0] == (str(days[26]), 26.0, 100.0)
    assert list(studies.score_signals(raw[:27], "percentile")) == scores[:1]


@pytest.mark.parametrize(
    ("signal", "lower"),
    [
        ("2020-02-28", "2017-02-28"),
        ("2023-02-28", "2020-02-29"),
        ("2024-02-29", "2021-03-01"),
    ],
)
def test_percentile_requires_26_distinct_dates_in_fixed_day_window(signal, lower):
    signal_date = date.fromisoformat(signal)
    lower_date = date.fromisoformat(lower)
    # 25 eligible dates, including the day immediately before the signal.
    recent = [(str(signal_date - timedelta(days=i)), 0) for i in range(25, 0, -1)]
    raw = [(str(lower_date - timedelta(days=1)), 2), *recent, recent[-1], (signal, 1)]

    assert all(day != signal for day, _, _ in studies.score_signals(raw, "percentile"))

    # The exact lower bound supplies the 26th date. The older high value
    # and the signal itself would both lower the rank if included.
    raw.insert(1, (lower, 0))
    assert list(studies.score_signals(raw, "percentile"))[-1] == (signal, 1, 100.0)


def test_strategy_exits_on_later_signal_with_costs_and_preserves_intratrade_drawdown():
    prices = data.level_series(DAYS[:5], dict(zip(DAYS, [100, 100, 80, 110, 108])))
    candidates = {1: (DAYS[0], 5, 5), 3: (DAYS[2], -2, -2)}
    result = studies.strategy(
        prices, candidates, "above", 0, 4, DAYS[4], "long", 10, "below", 0
    )
    assert result["rows"][0]["exit"] == DAYS[3]
    assert result["summary"]["n"] == 1
    assert result["drawdown"] > 19
    assert result["cumulative"] == pytest.approx(100 * (1.1 * 0.999**2 - 1))


def test_strategy_drawdown_is_percentage_of_peak_equity():
    # Equity compounds 1.0 -> 3.0 (+200%) -> 1.5 (+50%): true peak-to-trough drawdown is 50%, not 150%.
    prices = data.level_series(DAYS[:4], dict(zip(DAYS, [100, 100, 300, 150])))
    result = studies.strategy(
        prices, {1: (DAYS[0], 1, 1)}, "above", 0, 5, DAYS[3], "long", 0, None, 0
    )
    assert result["cumulative"] == pytest.approx(50.0)
    assert result["drawdown"] == pytest.approx(50.0)


def test_strategy_stops_at_missing_bar_in_open_trade():
    prices = data.level_series(DAYS[:5], {DAYS[1]: 100, DAYS[3]: 110, DAYS[4]: 105})
    result = studies.strategy(
        prices, {1: (DAYS[0], 1, 1)}, "above", 0, 3, DAYS[4], "long", 10, None, 0
    )
    assert result["status"] == "missing"
    assert result["summary"]["n"] == 0
    assert result["curve"][-1]["date"] == DAYS[1]


@pytest.mark.parametrize("price", [-37.63, 0.0])
def test_strategy_reports_signed_prices_at_entry_and_during_trade(price):
    days = ["2020-04-17", "2020-04-20", "2020-04-21"]
    prices = data.level_series(days, dict(zip(days, [18.27, price, 10.01])))
    for entry in (0, 1):
        result = studies.strategy(
            prices,
            {entry: (days[entry], entry, 1)},
            "above",
            0,
            1,
            days[-1],
            "long",
            0,
            None,
            0,
        )
        assert result["status"] == "non_positive_price"
        assert not result["rows"]
        assert result["cumulative"] == (0 if entry == 0 else None)
    assert studies.outcome(prices, 0, 2, days[-1]) is None


def test_cross_market_compares_identical_dates_and_leaves_missing_returns_unpaired():
    a = data.level_series(
        [DAYS[i] for i in (0, 3, 4, 5, 6)],
        dict(zip(DAYS, [10, 11, 12, 13, 14, 15, 16])),
    )
    b = data.level_series(DAYS[:7], {DAYS[i]: 20 + i for i in (0, 1, 2, 3, 5, 6)})
    result = studies.cross_market(a, b, DAYS[0], DAYS[6], 2)
    assert result["expected"] == 4
    assert [p["date"] for p in result["pairs"]] == [DAYS[3], DAYS[6]]
    assert result["pairs"][0]["y"] == pytest.approx(15)
    assert all(r["value"] is None for r in result["rolling"])


def test_strategy_disallows_revised_history(tmp_path):
    with pytest.raises(ValueError, match="Unknown study parameter"):
        request(tmp_path, {"study": "strategy", "exploratory": "1"})
    with pytest.raises(ValueError, match="revised-history"):
        request(tmp_path, {"study": "strategy", "indicator": "cot"})


def test_release_study_uses_close_before_date_and_session_after():
    prices = data.level_series(DAYS, dict(zip(DAYS, range(100, 116))))
    result = studies.event_study(prices, [(DAYS[3], "Publisher")], DAYS[0], DAYS[7])
    assert result["releases"] == 1
    assert result["rows"][0]["basis"] == "Publisher"
    assert result["rows"][0]["values"]["1"] == pytest.approx(100 * (104 / 102 - 1))
    assert result["rows"][0]["values"]["5"] is None


@pytest.mark.parametrize(
    "study, settings",
    [
        ("strategy", {}),
        (
            "conditional",
            {"validation_start": DAYS[3], "validation_mode": "walk_forward"},
        ),
    ],
)
def test_chronological_studies_reject_reconstructed_inputs(tmp_path, study, settings):
    with pytest.raises(ValueError, match="require strict availability"):
        request(
            tmp_path,
            dict(study=study, provenance="reconstructed", start=DAYS[0], **settings),
        )


def test_overlapping_research_backtests_do_not_treat_signed_price_as_flat_pnl():
    import numpy as np

    from backend.analytics.inventory_hedger import study as hedger
    from backend.analytics.positioning_research import study as positioning

    marks = {day: 18.27 for day in DAYS}
    marks[DAYS[3]] = -37.63
    prices = data.level_series(DAYS, marks)
    assert np.isnan(prices.trade_ret[3])
    panel = dict(entry=[1])
    pos = np.array([1.0])
    for simulation in (
        positioning.simulate(prices, panel, pos, 5, positioning.COSTS["base"]),
        hedger.simulate(prices, {}, panel, [0], pos, "cl", 5, hedger.COSTS["base"]),
    ):
        assert simulation == {
            "reason": f"Percentage simulation requires positive futures prices ({DAYS[3]})."
        }


def test_a_bitcoin_day_carries_its_own_date(tmp_path, monkeypatch):
    """Cross-market pairs it with the session of that date, not with the one before."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    from backend.markets.crypto import api

    day = 86_400_000
    first = 1_767_571_200_000  # 2026-01-05 UTC
    rows = [(first + i * day, 0, 0, 0, 100.0 + i, 0, first + (i + 1) * day, 0) for i in range(3)]  # fmt: skip
    con = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: (first,)))
    database = SimpleNamespace(path=SimpleNamespace(exists=lambda: True), read=lambda: nullcontext(con))  # fmt: skip
    root = SimpleNamespace(database=lambda _name: database)
    monkeypatch.setattr(data.storage, "for_root", lambda _root: root)
    monkeypatch.setattr(api, "read_market", lambda *_: dict(bars=rows))
    prices = data.bitcoin(tmp_path, "2026-01-05", "2026-01-07")
    assert prices.sessions[:3] == ["2026-01-05", "2026-01-06", "2026-01-07"]
