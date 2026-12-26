"""Independent fixtures for financial statistics, publication and exchange date boundaries."""

from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from backend.analytics.assessment import calculations, prepare
from backend.analytics.inventory_hedger.study import ols_cov
from backend.analytics.inventory_intel.build_draw import window_payload
from backend.analytics.market_signals.stats import Point, SeriesStats
from backend.analytics.market_structure.analysis import same_legs_weekly_changes
from backend.analytics.market_structure.stats import weekly_changes
from backend.analytics.positioning_research import stats as positioning
from backend.analytics.rank_stats import spearman
from backend.common.stats import in_sample_rank_percentile, midpoint_percentile
from backend.markets.options import values
from backend.markets.pricing import cme_calendar, contracts
from backend.markets.pricing.front_month import daily_front
from test_contract_prices import snapshot

UTC = timezone.utc


def test_percentile_definitions_are_distinct():
    sample = [1, 2, 2, 4]
    assert midpoint_percentile(2, sample) == 50
    assert midpoint_percentile(2, sample, ordered=True) == 50
    assert in_sample_rank_percentile(2, sample) == 62.5
    assert midpoint_percentile(3, sample) == 75
    assert midpoint_percentile(2, sample, minimum=5) is None


def test_contract_dashboard_uses_same_rank_for_both_horizons_and_history(
    tmp_path, monkeypatch
):
    end = date(2026, 10, 9)
    days = [end - timedelta(days=i) for i in range(365)]
    rows = [
        snapshot(day.isoformat(), prices=(81, 80))
        for day in reversed(days)
        if cme_calendar.is_session(day)
    ]
    # Supply the 5Y minimum and equal observations inside each lookback.
    rows = rows[-252:]
    while len(rows) < 252:
        day = cme_calendar.previous_session(date.fromisoformat(rows[0]["trading_date"]))
        rows.insert(0, snapshot(day.isoformat(), prices=(81, 80)))
    for row in rows:
        for leg in row["contracts"]:
            leg["quality"] = "final_settlement"
    monkeypatch.setattr(contracts, "load_snapshots", lambda *_: rows)
    dashboard = contracts.prepare_dashboard(
        tmp_path, datetime(2026, 10, 12, 12, tzinfo=UTC)
    )
    spread = next(row for row in dashboard["spreads"] if row["id"] == "cl1_cl2")
    assert (
        spread["percentile1y"]
        == spread["percentile5y"]
        == spread["history"][-1]["percentile5y"]
        == 50
    )


def test_weekly_season_uses_calendar_anniversary_across_53_week_year():
    # 2020 had ISO week 53. Fixed 52 weeks per year picks 10 Jan instead of 3 Jan.
    points = [Point("2020-01-03", 10), Point("2020-01-10", 90), Point("2025-01-03", 25)]
    window = dict(
        previous_tolerance_days=0, lookup_tolerance_days=0, min_coverage=0, years=5
    )
    series = SeriesStats(points, "weekly", window)
    last = len(points) - 1
    assert series.seasonal_level(last, years=5)["years_found"] == 1
    assert series.dates[series.seasonal_index(5)[last]] == "2020-01-03"
    assert series.dates[series.year_index(5)[last]] == "2020-01-10"


def test_spearman_uses_average_ties_and_caller_sample_requirements():
    x = [1, 1, 2, 3]
    y = [2, 2, 1, 3]
    assert spearman(x, y) == pytest.approx(1 / 3)
    assert positioning.spearman(x, y) is None
    assert spearman([3] * 4, y) is None


def test_hac_bartlett_covariance_matches_hand_calculation():
    # Intercept-only with alternating ±1 residuals: S = 12 - (11/2)*2 = 1 for lag 1.
    y = np.array([4.0, 2.0] * 6)
    x = np.empty((12, 0))
    expected = 1 / 132  # (1/12)^2 * S * 12/11
    for result in (positioning.ols_hac(y, x, 1), ols_cov(y, x, 1)):
        assert result["beta"][0] == pytest.approx(3)
        assert result["cov"][0, 0] == pytest.approx(expected)


def test_completed_period_is_unavailable_until_publication():
    meta = dict(id="test", source="EIA", title="Stocks", unit="bbl", frequency="weekly")
    points = [
        dict(date="2026-11-13", value=100, published_at="2026-11-18T15:30:00Z"),
        dict(date="2026-11-20", value=80, published_at="2026-11-25T15:30:00Z"),
        dict(date="2026-11-23", value=1),  # no availability evidence
    ]
    before = datetime(2026, 11, 25, 15, 29, 59, tzinfo=UTC)
    assert calculations.calculate(meta, points, before)["current"] == 100
    assert (
        calculations.calculate(meta, points, before + timedelta(seconds=1))["current"]
        == 80
    )


def test_past_assessment_cannot_be_published_from_present_day_inputs(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(prepare, "utc_today", lambda: date(2026, 11, 26))
    with pytest.raises(prepare.AssessmentCutoffError):
        prepare.prepare(tmp_path, date(2026, 11, 25))


def test_cme_rollover_skips_thanksgiving_and_open_interest_uses_wednesday():
    before_roll = datetime(2026, 11, 25, 22, 59, tzinfo=UTC)
    after_roll = before_roll + timedelta(minutes=1)
    assert values.trading_date(before_roll, 18) == "2026-11-25"
    assert values.trading_date(after_roll, 18) == "2026-11-27"
    assert values.oi_trading_date("2026-11-27") == "2026-11-25"


def test_nymex_settlement_timestamp_can_cross_utc_midnight():
    day = "2026-11-25"
    snap = snapshot(day, prices=(80, 79))
    snap["observed_at"] = "2026-11-26T01:00:00Z"
    for row in snap["contracts"]:
        row["price_at"] = "2026-11-26T00:30:00Z"
        row["expiration_date"] = "2026-11-30"
    assert (
        contracts.validate_snapshot(snap, "test", datetime(2026, 11, 26, 2, tzinfo=UTC))
        == snap
    )
    assert values.trading_date(datetime(2026, 11, 26, 2, tzinfo=UTC)) == day


def test_settlement_freshness_ages_only_on_completed_sessions():
    snap = snapshot("2026-11-25")
    assert (
        contracts.freshness(snap, datetime(2026, 11, 30, 20, tzinfo=UTC)) == "current"
    )
    cutoff = datetime(2026, 12, 3, 19, 30, tzinfo=UTC)
    assert contracts.settlement_stale_at(snap) == cutoff
    assert contracts.freshness(snap, cutoff - timedelta(seconds=1)) == "current"
    assert contracts.freshness(snap, cutoff) == "stale"


def test_build_draw_excludes_sparse_year_from_all_slot_statistics():
    def cell(value):
        return dict(change=value, level=value + 10, ytd=value)

    tab = {
        2023: {1: cell(100)},
        2024: {m: cell(2) for m in range(1, 13)},
        2025: {m: cell(4) for m in range(1, 13)},
        2026: {1: cell(7)},
    }
    cfg = dict(min_year_share=0.66, band_min_years=2, band_percentiles=[25, 75])
    result = window_payload(tab, "monthly", 2026, 3, cfg)
    assert result["years_used"] == [2024, 2025]
    assert result["change"]["n"][0] == 2
    assert result["change"]["mean"][0] == 3
    assert result["change"]["lo"][0] == 2.5
    assert result["change"]["hi"][0] == 3.5
    assert result["level"]["mean"][0] == 13
    assert result["ytd"]["mean"][0] == 3
    assert result["deviation"][0] == 4


def test_weekly_scale_uses_same_legs_on_both_sides_of_roll():
    points = [
        dict(date="2026-10-02", value=1, legs=["A", "B"]),
        dict(date="2026-10-09", value=10, legs=["B", "C"]),
        dict(date="2026-10-16", value=11, legs=["B", "C"]),
    ]
    settlements = {
        "2026-10-02": {"A": 80, "B": 79, "C": 71},
        "2026-10-09": {"B": 80, "C": 70},
    }
    assert weekly_changes(points, 7, 0) == [9, 1]
    assert same_legs_weekly_changes(points, settlements, [1, -1], 7, 0) == [2, 1]
    assert np.std([2, 1], ddof=1) == pytest.approx(2**-0.5)


def test_calendar_gaps_keep_saturday_new_year_policy_and_known_holidays():
    assert cme_calendar.session_gaps(["2021-12-30", "2022-01-03"]) == {
        "holidayGaps": [],
        "missingSessions": ["2021-12-31"],
    }
    assert cme_calendar.session_gaps(["2026-11-25", "2026-11-30"]) == {
        "holidayGaps": ["2026-11-26"],
        "missingSessions": ["2026-11-27"],
    }


def bar(day, contract, delivery, expiry, close=70):
    return dict(
        session_date=day,
        contract_id=contract,
        delivery_month=delivery,
        expiration_date=expiry,
        close=close,
        open=close,
        high=close,
        low=close,
        volume=10,
    )


def test_daily_front_does_not_promote_a_later_month_over_missing_front_bar():
    rows = [
        bar("2024-11-19", "CLZ24", "202412", "20241120"),
        bar("2024-11-21", "CLF25", "202501", "20241219"),
        bar("2024-11-22", "CLG25", "202502", "20250121"),
        bar("2024-12-20", "CLG25", "202502", "20250121"),
    ]
    result = daily_front("CL", rows)
    assert [row["contract"] for row in result["bars"]] == ["CLF25", "CLG25"]
    assert result["missingFrontBars"] == ["2024-11-22"]
    assert result["coverageStart"] == "2024-11-21"


def test_grain_front_skips_unlisted_months_and_requires_scheduled_predecessor():
    rows = [
        bar("2026-12-14", "ZCZ26", "2026-12", "2026-12-14", 435),
        bar("2026-12-15", "ZCH27", "2027-03", "2027-03-12", 442),
        bar("2027-05-17", "ZCN27", "2027-07", "2027-07-14", 453),
    ]
    assert [row["c"] for row in daily_front("ZC", rows)["bars"]] == [442]
