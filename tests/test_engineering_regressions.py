import math
import types
import unittest
from datetime import date, datetime, timedelta, timezone

from backend.analytics.assessment.policy import policy as assessment_policy
from backend.analytics.events.stats import standardized
from backend.analytics.events.units import convert, parse_expectation
from backend.analytics.market_signals.stats import period_end
from backend.analytics.market_structure.analysis import balance_reading
from backend.analytics.risk_intel.pricing import model_greeks
from backend.markets.energy.units import canonical_unit
from backend.markets.options.analytics.formulas import canonical_greek, canonical_iv
from backend.markets.options.analytics.gamma_calendar import implied_cone
from backend.markets.options.analytics.gamma_profile import gross_peaks
from backend.markets.pricing import cme_calendar, contracts
from backend.markets.pricing.ibkr_futures import expiry_moment
from backend.orchestration.scheduler import pid_alive
from backend.storage.migrations import split_statements


class EngineeringRegressionsTests(unittest.TestCase):
    def test_events_units_and_stats_non_finite_guards(self):
        self.assertEqual(parse_expectation("-2.5mmbbl", "million barrels"), -2.5)
        self.assertEqual(parse_expectation("1.2 mmb", "million barrels"), 1.2)
        self.assertEqual(parse_expectation("13.4 mmbd", "kb/d"), 13400.0)
        self.assertIsNone(convert(float("inf"), "MBBL", "million barrels"))
        self.assertIsNone(convert(float("-inf"), "MBBL", "million barrels"))
        self.assertEqual(
            standardized(float("nan"), [1.0, 2.0, 3.0], 2), (None, None, 3)
        )
        self.assertEqual(
            standardized(float("inf"), [1.0, 2.0, 3.0], 2), (None, None, 3)
        )

    def test_quarterly_period_end_handles_any_month_in_quarter(self):
        self.assertEqual(period_end("2026-01-15", "quarterly"), date(2026, 3, 31))
        self.assertEqual(period_end("2026-02-10", "quarterly"), date(2026, 3, 31))
        self.assertEqual(period_end("2026-05-01", "quarterly"), date(2026, 6, 30))
        self.assertEqual(period_end("2026-11-01", "quarterly"), date(2026, 12, 31))

    def test_options_edge_cases(self):
        # Equal expiry tenors in implied_cone must not raise ZeroDivisionError.
        cone = implied_cone(
            [(0.1, 0.3), (0.1, 0.35), (0.5, 0.25)],
            0.0,
            [0.1 * 365.25 * 86400],
            0.0,
        )
        self.assertEqual(len(cone), 1)
        self.assertTrue(math.isfinite(cone[0]))

        # None / NaN entries in gross_peaks must not raise TypeError.
        peaks = gross_peaks(
            [70.0, 75.0, 80.0, 85.0, 90.0],
            [None, 1.0, 5.0, None, 2.0],
            0.5,
        )
        self.assertEqual(peaks["global_max"]["x"], 80.0)

        # Non-finite model values must fall back instead of leaking inf/nan.
        iv, src = canonical_iv({"model_iv": float("inf"), "bid_iv": 0.3, "ask_iv": 0.4})
        self.assertEqual((iv, src), (0.35, "bid_ask_mid"))
        self.assertEqual(
            canonical_greek(
                {"model_gamma": float("nan"), "bid_gamma": 0.1, "ask_gamma": 0.3},
                "gamma",
            ),
            0.2,
        )

    def test_pid_alive_rejects_non_positive_pids(self):
        self.assertFalse(pid_alive(-1))
        self.assertFalse(pid_alive(0))
        self.assertFalse(pid_alive(None))
        self.assertFalse(pid_alive(False))

    def test_split_statements_handles_block_comments_and_escaped_quotes(self):
        sql = """
        /* Leading comment with ; and 'apostrophe' */
        CREATE TABLE t (a TEXT DEFAULT 'it''s; fine');
        /* Mid; comment */
        INSERT/* separator */INTO t VALUES ('ok');
        """
        stmts = split_statements(sql)
        self.assertEqual(len(stmts), 2)
        self.assertIn("'it''s; fine'", stmts[0])
        self.assertEqual(stmts[1], "INSERT INTO t VALUES ('ok')")

    def test_eurostat_iprd_crude_production_votes_in_assessment_policy(self):
        result = assessment_policy(
            {
                "source": "Eurostat",
                "metric": "production",
                "product": "crude",
                "scope": "eurostat:IPRD:O4100_TOT",
                "frequency": "monthly",
                "commodity": "oil",
                "country": "NO",
            }
        )
        self.assertEqual(result["role"], "vote")
        self.assertEqual(result["rule"], "production")

    def test_cme_sessions_between_and_rv20_reject_missing_trading_session(self):
        # Labor Day 2026-09-07 is a CME holiday: Fri Sep 4 -> Tue Sep 8 is 1 session.
        self.assertEqual(
            cme_calendar.sessions_between(date(2026, 9, 4), date(2026, 9, 8)), 1
        )
        # Missing Tuesday 2026-09-15 is 2 sessions between Mon Sep 14 and Wed Sep 16.
        self.assertEqual(
            cme_calendar.sessions_between(date(2026, 9, 14), date(2026, 9, 16)), 2
        )
        days, cursor = [], date(2026, 8, 1)
        while len(days) < 22:
            if cme_calendar.is_session(cursor):
                days.append(cursor)
            cursor += timedelta(days=1)
        rows = [
            {
                "trading_date": day.isoformat(),
                "contracts": [
                    {
                        "product": "CL",
                        "contract_id": "CLX26",
                        "price": 70.0 + (i % 3) * 0.5,
                    }
                ],
            }
            for i, day in enumerate(days)
        ]
        self.assertIsNotNone(
            contracts.realized_volatility(
                rows[:21], "CL", "CLX26", days[20].isoformat()
            )
        )
        with_gap = rows[:10] + rows[11:22]
        self.assertIsNone(
            contracts.realized_volatility(with_gap, "CL", "CLX26", days[21].isoformat())
        )

    def test_ibkr_expiry_moment_maps_est_to_iana_for_all_products(self):
        contract = types.SimpleNamespace(
            last_trade_date="20260720",
            real_expiration_date="",
            last_trade_time="14:30",
            time_zone="EST",
            trading_class="CL",
        )
        # July is EDT (UTC-4), so 14:30 America/New_York is 18:30 UTC.
        self.assertEqual(
            expiry_moment(contract), datetime(2026, 7, 20, 18, 30, tzinfo=timezone.utc)
        )

    def test_balance_reading_preserves_missing_uncertainty(self):
        reading = balance_reading(
            {
                "balance": {
                    "avg3": 500.0,
                    "uncertainty": None,
                    "period": "2026-05",
                },
                "release": {},
                "sources": [],
                "direction": "loosening",
            }
        )
        self.assertFalse(reading["decisive"])
        self.assertNotIn("±0", reading["text"])

    def test_low_vol_vega_uses_actual_finite_difference_span(self):
        greeks = model_greeks(
            70.0, 70.0, 0.25, 0.002, "C", "premium_paid_upfront", 0.04
        )
        self.assertIsNotNone(greeks)
        self.assertAlmostEqual(greeks["vega"], 0.1382, places=2)

    def test_energy_institute_unit_canonicalization_has_no_collector_cycle(self):
        self.assertEqual(canonical_unit("Million tonnes*", "Energy Institute"), "Mt")

    def test_common_stats(self):
        from backend.analytics.rank_stats import spearman as analytics_spearman
        from backend.common.stats import bootstrap_mean, spearman

        self.assertIs(spearman, analytics_spearman)
        self.assertEqual(spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertIsNone(spearman([1, 1, 1], [1, 2, 3]))
        lo, hi = bootstrap_mean([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], block=2, reps=200)
        self.assertLess(lo, hi)

    def test_black76_validates_option_right(self):
        from backend.markets.options.volatility.calculator import (
            black76_implied_vol,
            black76_price,
        )

        with self.assertRaises(ValueError):
            black76_price(70.0, 70.0, 0.25, 0.99, 0.3, "X")
        self.assertIsNone(black76_implied_vol(5.0, 70.0, 70.0, 0.25, 0.99, "X"))

    def test_portfolio_delta_source_matches_selected_computation(self):
        from decimal import Decimal

        from backend.markets.options.portfolio import market_values

        quotes = {"bid_delta": 0.25, "ask_delta": 0.5}
        model = market_values(dict(quotes, model_delta=Decimal("0.5")))
        self.assertEqual((model["delta"], model["greek_source"]), (0.5, "model"))
        midpoint = market_values(dict(quotes, model_delta=float("nan")))
        self.assertEqual(
            (midpoint["delta"], midpoint["greek_source"]), (0.375, "bid_ask_mean")
        )

    def test_realized_volatility_rejects_non_finite_settlements(self):
        from unittest.mock import patch

        dates = [f"2026-01-{day:02d}" for day in range(2, 23)]
        window = [
            (dt, float("inf") if idx == 5 else 70.0 + idx * 0.1)
            for idx, dt in enumerate(dates)
        ]
        with patch.object(contracts, "contract_series", return_value=window):
            self.assertIsNone(
                contracts.realized_volatility([], "CL", "CLH26", dates[-1])
            )


if __name__ == "__main__":
    unittest.main()


def test_retired_component_checks_existing_ledger_without_initializing_fresh_database(
    tmp_path,
):
    import pytest
    from backend.storage.migrations import MigrationError, check, pending, steps_for

    component = tmp_path / "physical" / "example"
    component.mkdir(parents=True)
    (component / "0001_create.retired").write_text("a" * 64 + "\n")
    steps = steps_for("physical", "duckdb", tmp_path)
    assert pending(steps, {}) == []
    assert check(steps, {("example", 1): ("create", "a" * 64)}) == []
    assert check(steps, {("example", 1): ("create", "b" * 64)})
    assert check(steps, {("example", 1): ("different", "a" * 64)})
    with pytest.raises(MigrationError, match="cannot execute"):
        _ = steps[0].sql
