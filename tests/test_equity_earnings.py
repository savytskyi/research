from datetime import date, datetime

import pytest

from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.earnings import release, result_rows
from backend.markets.equities.earnings_reactions import (
    event_sessions,
    expected_move,
    results_for,
    returns,
)

AAPL = load_catalog()["301"]
PROFILE = {"cik": "0000320193"}


def test_legacy_filing_date_cannot_align_prices():
    original = dict(
        end="2026-09-26", announced="2026-11-03", earnings_accession="123-26-123456"
    )
    legacy = release(AAPL, PROFILE, original, {})
    assert legacy["earnings_filed"] == "2026-11-03" and "date" not in legacy
    event = dict(
        original,
        announced="2026-11-02",
        earnings_filed="2026-11-03",
        earnings_accepted="2026-11-03T13:00:00Z",
    )
    assert "date" not in release(AAPL, PROFILE, event, {})
    event["earnings_accepted"] = "2026-11-02T13:00:00Z"
    assert release(AAPL, PROFILE, event, {})["session"] == "before_market"
    event["earnings_accepted"] = "2026-11-02T22:00:00Z"
    event["earnings_filed"] = "2026-11-02"
    assert release(AAPL, PROFILE, event, {})["session"] is None


def test_reactions_use_exact_sessions_and_one_series():
    dates = list(
        map(
            date.fromisoformat,
            (
                "2026-11-24",
                "2026-11-25",
                "2026-11-27",
                "2026-11-30",
                "2026-12-01",
                "2026-12-02",
                "2026-12-03",
            ),
        )
    )
    assert event_sessions(dates[2], "before_market", dates) == 2
    assert event_sessions(dates[2], "after_market", dates) == 3
    assert event_sessions(dates[2], None, dates) is None
    assert event_sessions(date(2026, 11, 28), None, dates) == 3
    prices = dict(zip(dates, [95, 98, 100, 103, 105, 110, 120]))
    prices.pop(dates[3])
    values = returns(prices, dates, 3, dates[-2])
    assert values["previous"] == pytest.approx((100 / 98 - 1) * 100)
    assert values["1"] is None and values["3"] == pytest.approx(10)
    mixed = results_for(
        {
            ("ibkr", "123", "regular"): prices,
            ("fmp", "AAPL", "publisher"): {dates[3]: 103},
        },
        dates,
        3,
        dates[-2],
    )
    assert mixed["1"] is None and mixed["provider"] == "ibkr"


def test_expected_move_needs_a_matched_real_time_pair_after_earnings():
    reaction = date(2026, 11, 3)
    snapshot = dict(
        captured_at=datetime.fromisoformat("2026-11-02T19:55:00+00:00"),
        underlying_price=100,
        underlying_status="real-time",
        rows=[],
    )
    leg = dict(
        expiry=reaction,
        strike=100,
        trading_class="AAPL",
        exchange="SMART",
        multiplier=100,
        bid=1,
        ask=2,
        status="real-time",
        right="C",
    )
    snapshot["rows"] = [leg, dict(leg, right="P", expiry=date(2026, 11, 2))]
    assert expected_move(snapshot, reaction) is None
    snapshot["rows"][1] = dict(leg, right="P", status="stale")
    assert expected_move(snapshot, reaction) is None
    snapshot["rows"][1]["status"] = "real-time"
    assert expected_move(snapshot, reaction)["percent"] == 3
    for row in snapshot["rows"]:
        row["expiry"] = date(2026, 11, 6)
    snapshot["rows"].extend([dict(leg, strike=110), dict(leg, strike=110, right="P")])
    assert expected_move(snapshot, reaction)["expiry"] == "2026-11-06"


def test_growth_does_not_skip_over_missing_fiscal_quarters():
    def row(end, quarter, eps, sales):
        return dict(
            end=end,
            fiscal_year=int(end[:4]),
            quarter=quarter,
            metrics=dict(eps=eps, revenue=sales),
            accession="123-26-123456",
            filed=end,
        )

    results = result_rows(
        AAPL,
        PROFILE,
        [
            row("2025-09-27", 4, 2, 100),
            row("2026-03-28", 2, 3, 110),
            row("2026-09-26", 4, 4, 120),
        ],
        {},
    )
    assert results[-1]["eps_yoy"] == 100
    assert results[-1]["revenue_yoy"] == pytest.approx(20)
    assert results[-1]["eps_qoq"] is None
