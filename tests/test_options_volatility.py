"""WTI futures implied volatility: pure math, quote filtering, quality, persistence and CLI.

No IBKR connection: the snapshot path uses the mocked gateway from tests.test_options with
synthetic Black-76 option chains, so expected volatilities are known in advance.
"""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import io
import json
import math
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from backend.storage.path_io import atomic_write_bytes
from backend.markets.options.models import MarketDataResult
from backend.markets.options.rates import (
    ChainedRate,
    FixedRate,
    CsvRate,
    continuous_rate,
    growth_factor,
    rate_provider,
    refresh_sources,
)
from backend.markets.options.duck import OneShot
from backend.markets.options.store import OptionsStore
from backend.markets.options.volatility.calculator import (
    StripPolicy,
    atm_volatility,
    black76_implied_vol,
    black76_price,
    build_strip,
    forward_variance,
    select_k0,
    strike_intervals,
    model_free_variance,
)
from backend.markets.options.volatility.job import run_volatility
from backend.markets.options.volatility.pipeline import (
    VolatilitySettings,
    calculate_forwards,
    expiry_datetime,
    futures_forward,
)
from backend.markets.options.volatility.publish import build
from backend.markets.options.volatility.quality import assess, feed_flags
from backend.markets.options.volatility.quotes import (
    OptionQuote,
    QuotePolicy,
    StrikeRow,
    exclusion_reason,
    filter_chain,
)
from backend.markets.options.volatility.store import VolatilityStore
import scripts.sync_options as sync_options
from tests.test_options import (
    NOON,
    ROOT,
    FakeGateway,
    frozen_collector_clock,
    future,
    option,
)

RATE = 0.04


def rows(spec):
    """{strike: (call_mid, put_mid)} -> sorted StrikeRow list."""
    return [StrikeRow(k, c, p) for k, (c, p) in sorted(spec.items())]


def flat_chain(forward, years, vol, strikes, rate=RATE):
    discount = math.exp(-rate * years)
    return [
        StrikeRow(
            k,
            black76_price(forward, k, years, discount, vol, "C"),
            black76_price(forward, k, years, discount, vol, "P"),
        )
        for k in strikes
    ]


# Hand-checkable chain: F=100.5, T=0.5, no discounting, K0=100.
HAND_F, HAND_T = 100.5, 0.5
HAND = {
    90.0: (None, 0.5),
    95.0: (None, 1.5),
    97.5: (None, 2.4),
    100.0: (3.6, 3.1),
    102.5: (2.5, None),
    105.0: (1.6, None),
    110.0: (0.6, None),
}


class StrikeSelectionTests(unittest.TestCase):
    def test_k0_is_first_strike_at_or_below_forward(self):
        strikes = [90.0, 95.0, 100.0, 105.0]
        self.assertEqual(select_k0(strikes, 101.2), 100.0)
        self.assertEqual(select_k0(strikes, 100.0), 100.0)  # at the forward
        self.assertEqual(select_k0(strikes, 99.99), 95.0)
        self.assertIsNone(select_k0(strikes, 80.0))  # forward below the chain

    def test_strike_intervals_regular_irregular_and_boundaries(self):
        self.assertEqual(strike_intervals([90, 95, 100, 105]), [5, 5, 5, 5])
        self.assertEqual(
            strike_intervals([90, 95, 97.5, 100, 110]), [5, 3.75, 2.5, 6.25, 10]
        )
        self.assertEqual(strike_intervals([100]), [0.0])
        self.assertEqual(strike_intervals([]), [])

    def test_otm_puts_below_calls_above_and_k0_average(self):
        picked, excluded, low, high, warnings = build_strip(
            rows(HAND), 100.0, StripPolicy()
        )
        kinds = {k: (kind, q) for k, kind, q in picked}
        self.assertEqual([kinds[k][0] for k in (90, 95, 97.5)], ["put"] * 3)
        self.assertEqual([kinds[k][0] for k in (102.5, 105, 110)], ["call"] * 3)
        self.assertEqual(kinds[100.0], ("k0", 3.35))  # (3.6 + 3.1) / 2
        self.assertEqual(warnings, [])
        self.assertTrue(low and high)  # wings still quoted at the last strike

    def test_k0_single_sided_uses_available_side_and_warns(self):
        chain = {**HAND, 100.0: (None, 3.1)}
        picked, _, _, _, warnings = build_strip(rows(chain), 100.0, StripPolicy())
        self.assertIn((100.0, "k0", 3.1), picked)
        self.assertEqual(warnings, ["k0_put_only"])
        picked, _, _, _, warnings = build_strip(
            rows({**HAND, 100.0: (None, None)}), 100.0, StripPolicy()
        )
        self.assertNotIn(100.0, [p[0] for p in picked])
        self.assertEqual(warnings, ["k0_unquoted"])

    def test_stop_after_two_consecutive_missing_strikes(self):
        # 85 and 80 have no usable put, so the isolated 75 quote must not enter the strip.
        chain = {
            **HAND,
            85.0: (None, None),
            80.0: (None, None),
            75.0: (None, 0.2),
            115.0: (None, None),
            120.0: (0.1, None),
        }
        picked, excluded, low, high, _ = build_strip(rows(chain), 100.0, StripPolicy())
        strikes = [p[0] for p in picked]
        self.assertNotIn(75.0, strikes)
        self.assertIn(120.0, strikes)  # one gap only: the walk continues
        self.assertEqual(excluded["beyond_stop"], 1)
        self.assertFalse(low)

    def test_garbage_far_otm_quote_is_excluded_as_non_monotonic(self):
        chain = {**HAND, 85.0: (None, 0.9)}  # dearer than the nearer 90 put
        picked, excluded, _, _, _ = build_strip(rows(chain), 100.0, StripPolicy())
        self.assertNotIn(85.0, [p[0] for p in picked])
        self.assertEqual(excluded["non_monotonic"], 1)

    def test_missing_strike_uses_neighbours_for_delta_k(self):
        chain = {k: v for k, v in HAND.items() if k != 95.0}  # 95 not listed at all
        result = model_free_variance(
            HAND_F, HAND_T, 1.0, rows(chain), StripPolicy(min_total_strikes=4)
        )
        by_strike = {s.strike: s for s in result.strip}
        self.assertEqual(by_strike[90.0].delta_k, 7.5)
        self.assertEqual(by_strike[97.5].delta_k, 5.0)  # (100 - 90) / 2


class VarianceTests(unittest.TestCase):
    def test_variance_matches_hand_calculation(self):
        result = model_free_variance(HAND_F, HAND_T, 1.0, rows(HAND))
        # dK/K^2 * Q with dK written out by hand.
        terms = [
            5 / 90**2 * 0.5,
            3.75 / 95**2 * 1.5,
            2.5 / 97.5**2 * 2.4,
            2.5 / 100**2 * 3.35,
            2.5 / 102.5**2 * 2.5,
            3.75 / 105**2 * 1.6,
            5 / 110**2 * 0.6,
        ]
        expected = 2 / HAND_T * sum(terms) - 1 / HAND_T * (HAND_F / 100 - 1) ** 2
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.k0, 100.0)
        self.assertAlmostEqual(result.variance, expected, places=12)
        self.assertAlmostEqual(
            result.implied_volatility, 100 * math.sqrt(expected), places=10
        )
        self.assertEqual(
            (result.strikes_used, result.puts_used, result.calls_used), (7, 3, 3)
        )
        put = 2 / HAND_T * (sum(terms[:3]) + terms[3] / 2)
        self.assertAlmostEqual(result.put_variance, put, places=12)
        self.assertAlmostEqual(result.put_share + result.call_share, 100.0, places=9)

    def test_growth_factor_scales_the_strip(self):
        base = model_free_variance(HAND_F, HAND_T, 1.0, rows(HAND))
        grown = model_free_variance(HAND_F, HAND_T, math.exp(RATE * HAND_T), rows(HAND))
        strip = base.variance + base.correction
        self.assertAlmostEqual(
            grown.variance, strip * math.exp(RATE * HAND_T) - base.correction, places=12
        )

    def test_annualization_scales_with_one_over_t(self):
        short = model_free_variance(HAND_F, 0.25, 1.0, rows(HAND))
        long = model_free_variance(HAND_F, 0.5, 1.0, rows(HAND))
        self.assertAlmostEqual(short.variance, 2 * long.variance, places=12)
        self.assertAlmostEqual(
            short.implied_volatility, 100 * math.sqrt(short.variance), places=12
        )

    def test_flat_volatility_chain_recovers_input_volatility(self):
        years, forward = 45 / 365, 93.2
        strikes = [k / 2 for k in range(80, 241)]  # 40..120 step 0.5
        chain = flat_chain(forward, years, 0.42, strikes)
        growth = math.exp(RATE * years)
        result = model_free_variance(forward, years, growth, chain)
        self.assertEqual(result.status, "ok")
        self.assertAlmostEqual(result.implied_volatility, 42.0, delta=0.25)
        atm = atm_volatility(forward, years, growth, chain)
        self.assertEqual(atm.method, "interpolated")
        self.assertAlmostEqual(atm.volatility, 42.0, places=4)

    def test_insufficient_chain_returns_no_volatility(self):
        thin = {100.0: (3.6, 3.1), 102.5: (2.5, None), 97.5: (None, 2.4)}
        result = model_free_variance(HAND_F, HAND_T, 1.0, rows(thin))
        self.assertEqual(result.status, "insufficient_strikes")
        self.assertIsNone(result.variance)
        self.assertIsNone(result.implied_volatility)

    def test_invalid_inputs_and_forward_below_chain(self):
        self.assertEqual(
            model_free_variance(None, HAND_T, 1.0, rows(HAND)).status, "invalid_inputs"
        )
        self.assertEqual(
            model_free_variance(HAND_F, 0.0, 1.0, rows(HAND)).status, "invalid_inputs"
        )
        self.assertEqual(
            model_free_variance(50.0, HAND_T, 1.0, rows(HAND)).status, "no_k0"
        )

    def test_black76_round_trip_and_arbitrage_bounds(self):
        price = black76_price(80.0, 85.0, 0.3, 0.99, 0.5, "C")
        self.assertAlmostEqual(
            black76_implied_vol(price, 80.0, 85.0, 0.3, 0.99, "C"), 0.5, places=7
        )
        self.assertIsNone(
            black76_implied_vol(4.0, 80.0, 85.0, 0.3, 0.99, "P")
        )  # below intrinsic
        self.assertIsNone(black76_implied_vol(None, 80.0, 85.0, 0.3, 0.99, "C"))


class ForwardVarianceTests(unittest.TestCase):
    def test_forward_variance_between_expiries(self):
        result = forward_variance(0.1, 0.25, 0.2, 0.2)
        self.assertAlmostEqual(result.variance, (0.2 * 0.2 - 0.1 * 0.25) / 0.1)
        self.assertAlmostEqual(result.volatility, 100 * math.sqrt(0.15))
        self.assertEqual(result.status, "ok")

    def test_spot_start_segment_equals_cumulative_variance(self):
        result = forward_variance(0.0, None, 0.2, 0.16)
        self.assertAlmostEqual(result.volatility, 40.0)

    def test_negative_forward_variance_is_flagged_not_nan(self):
        result = forward_variance(0.1, 0.5, 0.11, 0.3)  # steeply inverted, noisy
        self.assertEqual(result.status, "negative_forward_variance")
        self.assertLess(result.variance, 0)  # input-derived value retained
        self.assertIsNone(result.volatility)

    def test_invalid_forward_inputs(self):
        self.assertEqual(forward_variance(0.2, 0.1, 0.2, 0.1).status, "invalid_inputs")
        self.assertEqual(forward_variance(0.1, None, 0.2, 0.1).status, "invalid_inputs")
        self.assertEqual(
            forward_variance(0.1, float("nan"), 0.2, 0.1).status, "invalid_inputs"
        )

    def test_curve_forwards_propagate_quality(self):
        points = [
            dict(
                tenor_rank=1,
                future_con_id=1,
                future_local_symbol="A",
                time_to_expiry_years=0.1,
                variance=0.25,
                quality="good",
            ),
            dict(
                tenor_rank=2,
                future_con_id=2,
                future_local_symbol="B",
                time_to_expiry_years=0.2,
                variance=None,
                quality="invalid",
            ),
            dict(
                tenor_rank=3,
                future_con_id=3,
                future_local_symbol="C",
                time_to_expiry_years=0.3,
                variance=0.2,
                quality="degraded",
            ),
        ]
        forwards = calculate_forwards(points)
        self.assertEqual([f["near_local_symbol"] for f in forwards], [None, "A", "B"])
        self.assertAlmostEqual(forwards[0]["forward_volatility"], 50.0)
        self.assertEqual(
            [f["quality"] for f in forwards], ["good", "invalid", "invalid"]
        )
        self.assertIsNone(forwards[1]["forward_volatility"])


class QuoteFilterTests(unittest.TestCase):
    AS_OF = datetime(2026, 10, 12, 16, 0, tzinfo=timezone.utc)

    def quote(self, bid, ask, right="C", strike=100.0, age=0, mdt=1):
        return OptionQuote(
            strike,
            right,
            bid,
            ask,
            quote_time=self.AS_OF - timedelta(seconds=age),
            market_data_type=mdt,
        )

    def test_exclusion_reasons(self):
        policy = QuotePolicy()
        cases = {
            (None, None): "missing_bid_ask",
            (None, 1.0): "missing_bid",
            (1.0, None): "missing_ask",
            (-0.1, 1.0): "negative_price",
            (1.2, 1.0): "crossed",
            (0.0, 0.05): "zero_bid",
            (0.01, 0.5): "wide_spread",
            (1.0, 1.1): None,
        }
        for (bid, ask), reason in cases.items():
            self.assertEqual(
                exclusion_reason(self.quote(bid, ask), policy, self.AS_OF),
                reason,
                (bid, ask),
            )
        self.assertEqual(
            exclusion_reason(self.quote(1.0, 1.1, age=900), policy, self.AS_OF), "stale"
        )
        self.assertEqual(
            exclusion_reason(
                self.quote(1.0, 1.1, mdt=3),
                QuotePolicy(accepted_market_data_types=(1,)),
                self.AS_OF,
            ),
            "market_data_type",
        )
        self.assertIsNone(
            exclusion_reason(
                self.quote(0.01, 0.5), QuotePolicy(max_relative_spread=None), self.AS_OF
            )
        )

    def test_filter_chain_keeps_listed_strikes_and_counts_reasons(self):
        quotes = [
            self.quote(1.0, 1.2, "C", 100),
            self.quote(0.9, 1.1, "P", 100),
            self.quote(0.0, 0.05, "P", 90),
            self.quote(0.5, 0.6, "C", 110, age=3600),
            self.quote(0.5, 0.6, "C", 110),
        ]
        chain = filter_chain(quotes, QuotePolicy(), self.AS_OF)
        self.assertEqual([r.strike for r in chain.rows], [90.0, 100.0, 110.0])
        self.assertEqual(
            chain.rows[0], StrikeRow(90.0, None, None, "not_listed", "zero_bid")
        )
        self.assertAlmostEqual(chain.rows[1].call, 1.1)
        self.assertIsNone(chain.rows[2].call)  # stale first, duplicate ignored
        self.assertEqual(chain.rejected, Counter(zero_bid=1, stale=1, duplicate=1))
        self.assertEqual((chain.accepted, chain.stale), (2, 1))


class QualityTests(unittest.TestCase):
    def ok_result(self, **kw):
        result = model_free_variance(HAND_F, HAND_T, 1.0, rows(HAND))
        for key, value in kw.items():
            setattr(result, key, value)
        return result

    def grade(self, result=None, **kw):
        args = dict(
            forward_source="midpoint",
            market_data_types=Counter({1: 10}),
            stale=0,
            quoted=10,
            dte=30.0,
            range_limited=False,
            underlying_move_pct=0.1,
        )
        args.update(kw)
        return assess(result or self.ok_result(), **args)

    def test_good_live_result(self):
        self.assertEqual(self.grade(), ("good", ["live"]))

    def test_degrading_conditions(self):
        self.assertEqual(self.grade(market_data_types=Counter({3: 10}))[0], "degraded")
        self.assertIn("forward_fallback", self.grade(forward_source="last")[1])
        self.assertIn("stale_quotes", self.grade(stale=5, quoted=10)[1])
        self.assertIn("near_expiry", self.grade(dte=0.5)[1])
        self.assertIn("underlying_moved", self.grade(underlying_move_pct=2.0)[1])
        self.assertIn(
            "partial_chain", self.grade(range_limited=True)[1]
        )  # HAND wings still quoted at the edge
        self.assertNotIn("partial_chain", self.grade(range_limited=False)[1])

    def test_invalid_conditions(self):
        thin = model_free_variance(HAND_F, HAND_T, 1.0, rows({100.0: (3.6, 3.1)}))
        self.assertEqual(
            self.grade(thin), ("invalid", ["live", "insufficient_strikes"])
        )
        self.assertEqual(self.grade(forward_source=None)[0], "invalid")

    def test_feed_flags(self):
        self.assertEqual(feed_flags(Counter({1: 3})), ["live"])
        self.assertEqual(feed_flags(Counter({1: 3, 2: 1})), ["frozen"])
        self.assertEqual(feed_flags(Counter({4: 1})), ["delayed", "frozen"])


class RateTests(unittest.TestCase):
    def test_publisher_csv_then_fixed_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tbill.csv"
            path.write_text(
                "observation_date,DTB3\n2026-10-08,4.10\n2026-10-09,.\n2026-10-13,9.99\n"
            )
            chain = ChainedRate(
                [CsvRate(path, "DTB3", 10, source="fed:h15"), FixedRate(0.03)]
            )
            quote = chain.rate(date(2026, 10, 12), 0.2)
            self.assertAlmostEqual(quote.rate, math.log1p(0.041))
            self.assertEqual(
                (quote.source, quote.as_of), ("fed:h15:tbill", "2026-10-08")
            )
            fallback = chain.rate(date(2026, 12, 1), 0.2)  # FRED value too old
            self.assertEqual(
                (fallback.source, fallback.fallback, quote.fallback),
                ("configured", True, False),
            )
        self.assertEqual(rate_provider({"providers": []}, ".").providers, [])
        with self.assertRaises(ValueError):
            ChainedRate([]).rate(date(2026, 10, 12), 0.2)

    def test_tbill_discount_basis(self):
        # 4% discount, 91 days: price 0.989889 -> continuously compounded 4.076%.
        self.assertAlmostEqual(
            continuous_rate(4.0, "bank_discount", 91),
            -math.log(1 - 0.04 * 91 / 360) * 365 / 91,
        )
        self.assertAlmostEqual(
            continuous_rate(4.0, "bank_discount", 91), 0.040762, places=6
        )
        self.assertIsNone(continuous_rate(500.0, "bank_discount", 91))
        with self.assertRaises(ValueError):
            continuous_rate(4.0, "simple")
        with self.assertRaises(ValueError):
            CsvRate("x.csv", "DTB3", basis="bank_discount", source="fed:h15")
        provider = rate_provider(
            {
                "providers": [
                    {
                        "type": "fred_csv",
                        "dataset": "treasury_bill_3m_daily",
                        "column": "DTB3",
                        "basis": "bank_discount",
                        "maturity_days": 91,
                        "refresh_hours": 12,
                    }
                ]
            },
            "/r",
        )
        self.assertEqual(
            (provider.providers[0].dataset, provider.providers[0].maturity_days),
            ("treasury_bill_3m_daily", 91),
        )

    def test_refresh_only_missing_or_old_files_and_survive_failures(self):
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tbill.csv"
            chain = ChainedRate(
                [
                    CsvRate(path, "DTB3", refresh_hours=12, source="fed:h15"),
                    FixedRate(0.03),
                ]
            )
            calls = []
            self.assertEqual(
                refresh_sources(chain, calls.append, now), ["tbill"]
            )  # missing
            path.write_text("observation_date,DTB3\n")
            self.assertEqual(
                refresh_sources(chain, calls.append, now), []
            )  # just written
            old = (now - timedelta(hours=13)).timestamp()
            import os

            os.utime(path, (old, old))

            def fail(dataset):
                raise RuntimeError("publisher unavailable")

            with self.assertLogs("options.rates", "WARNING"):
                self.assertEqual(refresh_sources(chain, fail, now), [])
            self.assertEqual(calls, ["tbill"])
            self.assertEqual(
                refresh_sources(
                    ChainedRate([CsvRate(path, "DTB3", source="fed:h15")]),
                    calls.append,
                    now,
                ),
                [],
            )  # opt-in

    def test_discounting_conventions(self):
        self.assertAlmostEqual(
            growth_factor("premium_paid_upfront", 0.05, 0.5), math.exp(0.025)
        )
        self.assertEqual(growth_factor("futures_style_margin", 0.05, 0.5), 1.0)
        with self.assertRaises(ValueError):
            growth_factor("unknown", 0.05, 0.5)


class PipelineHelperTests(unittest.TestCase):
    def test_expiry_datetime_uses_configured_exchange_cutoff(self):
        moment = expiry_datetime("20261117", VolatilitySettings())
        self.assertEqual(
            moment.astimezone(timezone.utc).isoformat(), "2026-11-17T19:30:00+00:00"
        )

    def test_futures_forward_prefers_latest_midpoint(self):
        quotes = [
            dict(
                bid=60.0,
                ask=60.2,
                last=60.1,
                mark_price=None,
                close=59.0,
                captured_at="a",
            ),
            dict(
                bid=60.4,
                ask=60.6,
                last=60.5,
                mark_price=None,
                close=59.0,
                captured_at="b",
            ),
            dict(
                bid=None,
                ask=None,
                last=60.7,
                mark_price=None,
                close=59.0,
                captured_at="c",
            ),
        ]
        forward = futures_forward(quotes)
        self.assertEqual(
            (forward["price"], forward["source"], forward["quote_at"]),
            (60.5, "midpoint", "b"),
        )
        self.assertAlmostEqual(forward["move_pct"], 100 * 0.4 / 60.5)
        fallback = futures_forward(quotes[2:])
        self.assertEqual((fallback["price"], fallback["source"]), (60.7, "last"))
        self.assertEqual(futures_forward([])["source"], None)

    def test_futures_forward_is_synchronized_with_option_capture(self):
        stamp = lambda minute: f"2026-10-12T16:{minute:02d}:00.000Z"  # noqa: E731
        quotes = [
            dict(
                bid=60.0,
                ask=60.2,
                last=None,
                mark_price=None,
                close=None,
                captured_at=stamp(0),
            ),
            dict(
                bid=60.4,
                ask=60.6,
                last=None,
                mark_price=None,
                close=None,
                captured_at=stamp(1),
            ),
            dict(
                bid=62.0,
                ask=62.2,
                last=None,
                mark_price=None,
                close=None,
                captured_at=stamp(15),
            ),
        ]  # retry pass
        as_of = datetime(2026, 10, 12, 16, 1, tzinfo=timezone.utc)
        window = (datetime(2026, 10, 12, 16, 0, tzinfo=timezone.utc), as_of)
        forward = futures_forward(quotes, as_of, window)
        self.assertEqual((forward["price"], forward["quote_at"]), (60.5, stamp(1)))
        self.assertAlmostEqual(
            forward["move_pct"], 100 * 0.4 / 60.5
        )  # the later retry quote is outside the window

    def test_late_retry_does_not_make_the_strip_stale(self):
        t0 = datetime(2026, 10, 12, 16, 0, tzinfo=timezone.utc)
        snapshot_rows = [
            dict(
                underlying_con_id=3,
                trading_class="LO",
                expiry="20261117",
                captured_at=t0.isoformat(),
            )
            for _ in range(40)
        ] + [
            dict(
                underlying_con_id=3,
                trading_class="LO",
                expiry="20261117",
                captured_at=(t0 + timedelta(minutes=12)).isoformat(),
            )
        ]
        from backend.markets.options.volatility.pipeline import candidates

        snapshot = dict(
            observations=snapshot_rows,
            expiries=[],
            underlying_quotes={},
            futures=[dict(con_id=3, local_symbol="CLZ6")],
        )
        selected, _ = candidates(snapshot, VolatilitySettings())
        self.assertEqual(selected[0]["as_of"], t0)  # median, not the late retry
        quotes = [
            OptionQuote(k, r, 1.0, 1.1, quote_time=t0)
            for k in range(80, 100)
            for r in "CP"
        ]
        late = OptionQuote(100.0, "C", 1.0, 1.1, quote_time=t0 + timedelta(minutes=12))
        self.assertEqual(
            filter_chain(quotes + [late], QuotePolicy(), selected[0]["as_of"]).stale, 1
        )


# End-to-end snapshot -> calculation -> storage -> publication ------------------------------------
VOL_FUTURES = [
    future(2, "CLX6", "202611", "20261020"),
    future(3, "CLZ6", "202612", "20261120"),
    future(4, "CLF7", "202701", "20261221"),
    future(7, "CLG7", "202702", "20270120"),
    future(6, "CLJ7", "202704", "20270322"),
]
# Each LO expiry carries a known flat vol; CLX6's options expire in ~3 days (before the future).
EXPIRIES = {
    2: ("20261015", 0.60),
    3: ("20261117", 0.45),
    4: ("20261216", 0.40),
    7: ("20270114", 0.38),
}
STRIKES = [float(k) for k in range(50, 141)]
FORWARD = 93.0  # FakeGateway futures quote 92.9 / 93.1


def vol_chain():
    contracts, raws, con_id = [], {}, 1000
    settings = VolatilitySettings()
    for underlying, (expiry, vol) in EXPIRIES.items():
        years = (expiry_datetime(expiry, settings) - NOON).total_seconds() / (
            365 * 86400
        )
        discount = math.exp(-RATE * years)
        for strike in STRIKES:
            for right in ("C", "P"):
                contracts.append(
                    option(con_id, underlying, "LO", expiry, strike, right)
                )
                price = black76_price(FORWARD, strike, years, discount, vol, right)
                bid = max(round(price - 0.005, 6), 0.0)
                raws[con_id] = dict(
                    marketDataType=1,
                    bid=bid,
                    ask=round(price + 0.005, 6) if bid else 0.01,
                )
                con_id += 1
        contracts.append(
            option(con_id, underlying, "LO1", expiry, 93.0, "C")
        )  # weekly class: ignored
        con_id += 1
    return contracts, raws


def vol_config(**volatility):
    config = json.loads((ROOT / "config/options.json").read_text())
    config["collection"].update(batch_size=80, batch_min_wait_seconds=0)
    config["underlyings"]["CL"]["volatility"] = dict(
        option_trading_class="LO", strike_range_pct=None
    )
    config["volatility"]["rates"] = {"providers": [{"type": "fixed", "rate": RATE}]}
    config["volatility"].update(volatility)
    return config


class VolatilityJobTests(unittest.TestCase):
    def setUp(self):
        clock = frozen_collector_clock()
        clock.start()
        self.addCleanup(clock.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "options.sqlite3")
        contracts, raws = vol_chain()
        self.gateway = FakeGateway(futures=VOL_FUTURES, options=contracts, raws=raws)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_job(self, contracts=3, **kw):
        config = vol_config(**kw.pop("volatility", {}))
        return run_volatility(
            lambda: self.gateway,
            self.store,
            config,
            "CL",
            root=self.root,
            contracts=contracts,
            **kw,
        )

    def test_curve_recovers_synthetic_term_structure(self):
        summary = self.run_job(contracts=3)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(
            [row["contract"] for row in summary["curve"]], ["CLX6", "CLZ6", "CLF7"]
        )
        for row, vol in zip(summary["curve"], (60, 45, 40)):
            self.assertAlmostEqual(row["atm"], vol, delta=0.05)
        clz6, clf7 = summary["curve"][1], summary["curve"][2]
        self.assertAlmostEqual(clz6["iv"], 45.0, delta=0.4)
        self.assertAlmostEqual(clf7["iv"], 40.0, delta=0.4)
        self.assertAlmostEqual(summary["curve"][0]["iv"], 60.0, delta=0.6)
        self.assertEqual(
            [row["quality"] for row in summary["curve"]], ["good", "good", "good"]
        )
        self.assertAlmostEqual(
            summary["curve"][0]["forward"], summary["curve"][0]["iv"]
        )  # now -> first
        # Weekly-class options are never requested; spare futures were.
        requested = {c for batch in self.gateway.batches for c in batch}
        self.assertFalse(
            any(
                c.trading_class != "LO"
                for c in self.gateway.options_list
                if c.con_id in requested
            )
        )

    def test_results_are_persisted_as_history(self):
        first = self.run_job(contracts=3)
        db = OneShot(self.store)
        points = db.execute(
            "SELECT * FROM volatility_points WHERE analytics_run_id=? ORDER BY tenor_rank",
            (first["analytics_run_id"],),
        ).fetchall()
        self.assertEqual(
            [p["future_local_symbol"] for p in points], ["CLX6", "CLZ6", "CLF7"]
        )
        clz6 = points[1]
        self.assertEqual(
            (
                clz6["option_trading_class"],
                clz6["option_expiry"],
                clz6["future_price_source"],
            ),
            ("LO", "20261117", "midpoint"),
        )
        self.assertAlmostEqual(clz6["future_price"], 93.0)
        self.assertEqual((clz6["future_bid"], clz6["future_ask"]), (92.9, 93.1))
        self.assertEqual((clz6["strikes_listed"], clz6["strikes_retrieved"]), (91, 91))
        self.assertGreater(clz6["strikes_used"], 40)
        self.assertEqual(clz6["rate_source"], "configured")
        self.assertAlmostEqual(clz6["put_share"] + clz6["call_share"], 100.0)
        self.assertIn("strip", json.loads(clz6["diagnostics"]))
        forwards = db.execute(
            "SELECT * FROM volatility_forwards WHERE analytics_run_id=? ORDER BY tenor_rank",
            (first["analytics_run_id"],),
        ).fetchall()
        self.assertEqual(
            [(f["near_local_symbol"], f["far_local_symbol"]) for f in forwards],
            [(None, "CLX6"), ("CLX6", "CLZ6"), ("CLZ6", "CLF7")],
        )
        expected = (
            forwards[2]["t2"] * forwards[2]["variance2"]
            - forwards[2]["t1"] * forwards[2]["variance1"]
        ) / (forwards[2]["t2"] - forwards[2]["t1"])
        self.assertAlmostEqual(forwards[2]["forward_variance"], expected)
        # Recalculating a stored snapshot appends a new result instead of overwriting.
        second = run_volatility(
            None,
            self.store,
            vol_config(),
            "CL",
            root=self.root,
            contracts=3,
            from_run=first["snapshot_run_id"],
        )
        self.assertEqual(second["status"], "ok")
        self.assertEqual(
            db.execute(
                "SELECT COUNT(*) FROM analytics_runs WHERE status='ok'"
            ).fetchone()[0],
            2,
        )
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM volatility_points").fetchone()[0], 6
        )
        payload = json.loads(
            (self.root / "data/derived/options/volatility_cl.json").read_text()
        )
        self.assertEqual(
            [h["runId"] for h in payload["history"]], [second["analytics_run_id"]]
        )  # superseded
        chain = json.loads(points[1]["diagnostics"])["chain"]
        self.assertEqual(len(chain), 91)
        self.assertEqual(
            len(chain[0]), 5
        )  # strike, call mid, put mid, call reason, put reason

    def test_legacy_rate_configuration_uses_publisher_without_refresh(self):
        path = self.root / "data/clean/us_macro/treasury_bill_3m_daily.csv"
        atomic_write_bytes(
            path,
            b"observation_date,DTB3,first_seen_at\n2026-10-09,4.00,2026-10-09T20:00:00Z\n",
        )
        refresh_calls = []

        rates = {
            "providers": [
                {
                    "type": "fred_csv",
                    "dataset": "treasury_bill_3m_daily",
                    "column": "DTB3",
                    "basis": "bank_discount",
                    "maturity_days": 91,
                    "refresh_hours": 12,
                },
                {"type": "fixed", "rate": 0.04, "source": "configured_fallback"},
            ]
        }
        summary = self.run_job(
            contracts=2, volatility=dict(rates=rates), rate_refresh=refresh_calls.append
        )
        self.assertEqual(summary["rates_refreshed"], [])
        self.assertEqual(refresh_calls, [])
        point = (
            OneShot(self.store)
            .execute("SELECT rate, rate_source, flags FROM volatility_points")
            .fetchone()
        )
        self.assertEqual(point["rate_source"], "fed:h15:treasury_bill_3m_daily")
        self.assertAlmostEqual(point["rate"], continuous_rate(4.0, "bank_discount", 91))
        self.assertNotIn("rate_fallback", json.loads(point["flags"]))

    def test_fallback_rate_is_flagged_without_degrading(self):
        point = (
            OneShot(self.store)
            .execute(
                "SELECT quality, flags FROM volatility_points WHERE analytics_run_id=?",
                (self.run_job(contracts=1)["analytics_run_id"],),
            )
            .fetchone()
        )
        self.assertEqual(point["quality"], "good")
        self.assertIn("rate_fallback", json.loads(point["flags"]))

    def test_killed_calculations_are_aborted_by_the_next_run(self):
        vstore = VolatilityStore(self.store)
        dead = vstore.start_run("CL", None, "vix-style-1", {})
        recent = vstore.start_run("CL", None, "vix-style-1", {})
        OneShot(self.store).execute(
            "UPDATE analytics_runs SET calculated_at='2026-01-01T00:00:00.000Z' WHERE id=?",
            (dead,),
        )
        OneShot(self.store).commit()
        self.run_job(contracts=1, dry_run=True)  # dry runs leave the database alone
        self.assertEqual(vstore.last_attempt("CL")["id"], recent)
        with self.assertLogs("options.volatility", "WARNING"):
            self.run_job(contracts=1)
        status = dict(
            OneShot(self.store).execute(
                "SELECT id, status FROM analytics_runs WHERE id IN (?,?)",
                (dead, recent),
            )
        )
        self.assertEqual(
            status, {dead: "failed", recent: "running"}
        )  # within stale_run_minutes: may be live
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT error FROM analytics_runs WHERE id=?", (dead,))
            .fetchone()[0],
            "aborted: run did not finish",
        )

    def test_expired_front_options_roll_to_spare_future(self):
        summary = self.run_job(
            contracts=3, volatility=dict(min_time_to_expiry_hours=96)
        )
        self.assertEqual(
            [row["contract"] for row in summary["curve"]], ["CLZ6", "CLF7", "CLG7"]
        )
        self.assertIn(
            dict(future="CLX6", reason="options_expired", expiry="20261015"),
            summary["excluded"],
        )

    def test_missing_quotes_degrade_to_partial_curve(self):
        for c in self.gateway.options_list:  # CLF7: no usable quotes at all
            if c.underlying_con_id == 4:
                self.gateway.raws[c.con_id] = MarketDataResult(
                    c.con_id, None, [{"code": 10090, "message": "x"}], NOON
                )
        summary = self.run_job(contracts=3)
        self.assertEqual(summary["status"], "partial")
        clf7 = summary["curve"][2]
        self.assertEqual(
            (clf7["contract"], clf7["quality"], clf7["iv"], clf7["forward"]),
            ("CLF7", "invalid", None, None),
        )

    def test_snapshot_failure_records_failed_run(self):
        self.gateway.account_mode_value = "paper"
        summary = self.run_job()
        self.assertEqual(summary["status"], "failed")
        row = (
            OneShot(self.store)
            .execute("SELECT status, error FROM analytics_runs")
            .fetchone()
        )
        self.assertEqual(row["status"], "failed")
        payload = json.loads(
            (self.root / "data/derived/options/volatility_cl.json").read_text()
        )
        self.assertIsNone(payload["latest"])
        self.assertEqual(payload["lastAttempt"]["status"], "failed")

    def test_published_json_latest_and_history(self):
        first = self.run_job(contracts=3)
        payload = json.loads(Path(first["published"]).read_text())
        self.assertEqual(
            (payload["id"], payload["underlying"], payload["schemaVersion"]),
            ("wti_futures_iv", "CL", 2),
        )
        # Skew is stored with the calculation; the synthetic chains have flat smiles: RR and fly ~ 0.
        skews = (
            OneShot(self.store)
            .execute(
                "SELECT future_local_symbol, status, risk_reversal, butterfly FROM volatility_skew "
                "WHERE analytics_run_id=? ORDER BY id",
                (first["analytics_run_id"],),
            )
            .fetchall()
        )
        self.assertEqual(
            [s["future_local_symbol"] for s in skews], ["CLX6", "CLZ6", "CLF7"]
        )
        for row in skews[1:]:
            self.assertEqual(row["status"], "ok")
            self.assertAlmostEqual(row["risk_reversal"], 0.0, delta=0.1)
            self.assertAlmostEqual(row["butterfly"], 0.0, delta=0.1)
        metrics = payload["metrics"]
        self.assertEqual(
            metrics["overview"]["contract"], "CLZ6"
        )  # CLX6 options expire in ~3 days
        self.assertEqual(
            metrics["overview"]["realized"]["rv20"]["status"], "no_settlements"
        )  # no pricing history
        self.assertIsNone(metrics["overview"]["ivRvSpread"])
        latest = payload["latest"]
        self.assertEqual(
            [c["contract"] for c in latest["contracts"]], ["CLX6", "CLZ6", "CLF7"]
        )
        clz6 = latest["contracts"][1]
        self.assertEqual((clz6["forwardFrom"], clz6["quality"]), ("CLX6", "good"))
        for key in (
            "dte",
            "futurePrice",
            "impliedVolatility",
            "atmVolatility",
            "variance",
            "forwardVolatility",
            "strikesUsed",
            "putShare",
            "callShare",
        ):
            self.assertIsNotNone(clz6[key], key)
        self.assertEqual(len(payload["history"]), 1)
        self.assertEqual(payload["history"][0]["granularity"], "intraday")

    def test_skew_failure_does_not_fail_the_iv_calculation(self):
        from unittest.mock import patch

        with (
            patch(
                "backend.markets.options.volatility.job.skew_rows",
                side_effect=ValueError("boom"),
            ),
            self.assertLogs("options.volatility", "ERROR"),
        ):
            summary = self.run_job(contracts=2)
        self.assertEqual(summary["status"], "ok")
        # publish backfilled the skew the job could not store
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM volatility_skew")
            .fetchone()[0],
            2,
        )

    def test_history_keeps_intraday_recent_and_daily_older(self):
        self.run_job(contracts=2)
        vstore = VolatilityStore(self.store)
        run = dict(
            OneShot(self.store).execute("SELECT * FROM analytics_runs").fetchone()
        )
        points = vstore.points([run["id"]])[run["id"]]
        for as_of, trading_date in (
            ("2026-09-01T15:00:00.000Z", "2026-09-01"),
            ("2026-09-01T18:00:00.000Z", "2026-09-01"),
            ("2026-10-12T15:00:00.000Z", "2026-10-12"),
        ):
            run_id = vstore.start_run(
                "CL", None, "vix-style-1", {}
            )  # distinct snapshots
            vstore.save(
                run_id, [dict(p, flags=p["flags"], diagnostics={}) for p in points], []
            )
            vstore.finish_run(run_id, "ok", as_of=as_of, trading_date=trading_date)
        payload = build(
            vstore,
            "CL",
            {"publish": {"history_days": 365, "intraday_days": 3}},
            now=datetime(2026, 10, 12, 17, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(
            [(h["timestamp"], h["granularity"]) for h in payload["history"]],
            [
                ("2026-09-01T18:00:00.000Z", "daily"),
                ("2026-10-12T15:00:00.000Z", "intraday"),
                (run["as_of"], "intraday"),
            ],
        )


class VolatilityCliTests(unittest.TestCase):
    def setUp(self):
        clock = (
            frozen_collector_clock()
        )  # the fixtures' contracts expire from 2026-10-15: pin "now" to NOON
        clock.start()
        self.addCleanup(clock.stop)

    def test_default_job_is_volatility(self):
        contracts, raws = vol_chain()
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "options.json"
            config_path.write_text(json.dumps(vol_config()))
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync_options.main(
                    ["--contracts", "3", "--config", str(config_path)],
                    root=tmp,
                    gateway_factory=lambda settings: FakeGateway(
                        VOL_FUTURES, contracts, raws
                    ),
                )
            self.assertEqual(code, 0)
            text = out.getvalue()
            for label in (
                "WTI futures implied volatility (ok)",
                "Model-free IV",
                "CLZ6",
                "Forward IV",
                "volatility_cl.json",
            ):
                self.assertIn(label, text)
            import backend.storage as storage

            self.assertTrue(
                storage.for_root(tmp).database("options").path.exists()
            )  # backend.markets.options.duckdb

    def test_publish_job_republishes_stored_results_without_ibkr(self):
        contracts, raws = vol_chain()
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "options.json"
            config_path.write_text(json.dumps(vol_config()))

            def no_gateway(settings):
                raise AssertionError("publish must not connect to IBKR")

            with redirect_stdout(
                io.StringIO()
            ) as out:  # no database yet: nothing to publish, none created
                self.assertEqual(
                    sync_options.main(
                        ["--job", "publish", "--config", str(config_path)],
                        root=tmp,
                        gateway_factory=no_gateway,
                    ),
                    0,
                )
            self.assertIn("nothing to publish", out.getvalue())
            self.assertFalse((Path(tmp) / "data").exists())
            with redirect_stdout(io.StringIO()):
                sync_options.main(
                    ["--contracts", "2", "--config", str(config_path)],
                    root=tmp,
                    gateway_factory=lambda settings: FakeGateway(
                        VOL_FUTURES, contracts, raws
                    ),
                )
            published = Path(tmp) / "data/derived/options/volatility_cl.json"
            published.unlink()
            with redirect_stdout(io.StringIO()) as out:
                code = sync_options.main(
                    ["--job", "publish", "--config", str(config_path)],
                    root=tmp,
                    gateway_factory=no_gateway,
                )
            self.assertEqual(code, 0)
            self.assertIn("volatility_cl.json", out.getvalue())
            self.assertEqual(
                len(json.loads(published.read_text())["latest"]["contracts"]), 2
            )

    def test_volatility_dry_run_writes_nothing(self):
        contracts, raws = vol_chain()
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "options.json"
            config_path.write_text(json.dumps(vol_config()))
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync_options.main(
                    ["--dry-run", "--contracts", "2", "--config", str(config_path)],
                    root=tmp,
                    gateway_factory=lambda settings: FakeGateway(
                        VOL_FUTURES, contracts, raws
                    ),
                )
            self.assertEqual(code, 0)
            self.assertIn(
                "Contracts qualified: 546", out.getvalue()
            )  # 3 futures (2 + spare) x 91 strikes x 2
            self.assertFalse((Path(tmp) / "data").exists())

    def test_chain_only_flags_rejected_for_volatility(self):
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            from contextlib import redirect_stderr

            with redirect_stderr(io.StringIO()):
                sync_options.main(["--limit", "5"])

    def test_symbol_without_volatility_settings_is_rejected(self):
        config = vol_config()
        config["underlyings"]["NG"] = dict(config["underlyings"]["CL"], symbol="NG")
        del config["underlyings"]["NG"]["volatility"]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "options.json"
            path.write_text(json.dumps(config))
            from contextlib import redirect_stderr

            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                sync_options.main(["--symbol", "NG", "--config", str(path)], root=tmp)

    def test_paper_port_refused_before_connecting(self):
        from unittest.mock import patch
        from backend.markets.options.ibkr import IbkrGateway
        from backend.markets.options.models import PaperAccountError

        with patch("ib_async.IB") as ib:
            with self.assertRaises(PaperAccountError):
                IbkrGateway(
                    dict(
                        host="127.0.0.1",
                        port=7497,
                        client_id=1,
                        require_live_account=True,
                        readonly=True,
                    )
                ).connect()
            ib.assert_not_called()


if __name__ == "__main__":
    unittest.main()
