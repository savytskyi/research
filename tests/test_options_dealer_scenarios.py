"""Dealer gamma scenarios (options/analytics/dealer_scenarios.py, route gamma-dealer-scenarios).

Explicit numbers. Unit rows: Γ·OI with mult 1000 on a 1000-bbl future is futures contracts of delta per $1.
API fixture (tests/options_gamma_api_fixture.py), CLZ6 current snapshot, all expiries, F = 100:
  calls Γ·OI: 90C 0.01x100 = 1, 100C 0.04x500 = 20 (LO) + 0.06x100 = 6 (LO1), 110C 0.01x200 = 2  -> 29
  puts  Γ·OI: 90P 0.01x300 = 3, 100P 0.04x400 = 16 (LO) + OI 0 (LO1), 110P gamma NULL           -> 19
  A (calls +, puts -) = +10 futures per $1; B = -10. Gross 48.
"""

import math
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

from backend.markets.options import api  # noqa: E402
from backend.markets.options.analytics import black76  # noqa: E402
from backend.markets.options.analytics import dealer_scenarios as ds  # noqa: E402
from backend.markets.options.analytics import gamma as g  # noqa: E402
from backend.markets.options.analytics import gamma_profile as gp  # noqa: E402
from options_gamma_api_fixture import build  # noqa: E402

RATE = SimpleNamespace(rate=0.0, source="test", as_of=None, fallback=False)


def row(
    strike,
    right,
    gamma,
    oi,
    *,
    price=100.0,
    mult=1000.0,
    iv=None,
    captured="2026-10-21T19:00:00Z",
    expiry="20261117",
):
    r = dict(
        strike=strike,
        right=right,
        gamma=gamma,
        delta=None,
        open_interest=oi,
        multiplier=mult,
        future_price=price,
        iv=iv,
        captured_at=captured,
        option_expiry=expiry,
        trading_class="LO",
        future_con_id=1,
    )
    return g.measure(r)


def by_id(result):
    return {s["id"]: s for s in result["scenarios"]}


class ScenarioMathTests(unittest.TestCase):
    def test_weights(self):
        a, b = ds.BY_ID["A"], ds.BY_ID["B"]
        self.assertEqual((a.weight("C"), a.weight("P")), (1.0, -1.0))
        self.assertEqual((b.weight("C"), b.weight("P")), (-1.0, 1.0))
        self.assertIsNone(a.weight("X"))

    def test_gamma_in_futures_contracts_applies_the_multiplier_ratio_once(self):
        r = row(100.0, "C", 0.05, 200.0)
        self.assertAlmostEqual(
            ds.gamma_futures(r, 1000.0), 10.0
        )  # 0.05 x 200, 1 option = 1 future
        self.assertAlmostEqual(
            ds.gamma_futures(r, 100.0), 100.0
        )  # option 1000 bbl on a 100-bbl future
        self.assertIsNone(ds.gamma_futures(row(100.0, "C", None, 200.0), 1000.0))
        self.assertIsNone(ds.gamma_futures(row(100.0, "C", 0.05, None), 1000.0))
        self.assertIsNone(ds.gamma_futures(r, None))

    def test_net_gamma_regime_and_local_hedge(self):
        rows = [
            row(100.0, "C", 0.05, 300.0),
            row(95.0, "P", 0.04, 250.0),
        ]  # calls 15, puts 10
        out = ds.evaluate(rows, futures_multiplier=1000.0, neutral_ratio=0.05)
        a, b = by_id(out)["A"], by_id(out)["B"]
        self.assertAlmostEqual(a["net_gamma_futures"], 5.0)
        self.assertAlmostEqual(a["net_gamma_barrels"], 5000.0)
        self.assertAlmostEqual(b["net_gamma_futures"], -5.0)
        self.assertAlmostEqual(out["gross_gamma_futures"], 25.0)
        self.assertAlmostEqual(a["net_to_gross"], 0.2)
        self.assertEqual((a["regime"], b["regime"]), ("stabilizing", "destabilizing"))
        # USD per 1 %: |Γ|·OI·1000·100²·0.01 = Γ·OI·100,000
        self.assertAlmostEqual(a["net_dealer_gex"], 500_000.0)
        self.assertAlmostEqual(a["net_dealer_gex"], -b["net_dealer_gex"])
        self.assertEqual(out["moves"], [1.0, -1.0])
        up, down = (h["local"] for h in a["hedges"])
        # +$1: dealer delta +5 -> sell 5 futures (against the move); -$1: buy 5
        self.assertEqual(
            (
                up["move"],
                up["dealer_delta_change"],
                up["hedge_futures"],
                up["action"],
                up["with_move"],
            ),
            (1.0, 5.0, -5.0, "sell", False),
        )
        self.assertEqual(
            (down["hedge_futures"], down["action"], down["with_move"]),
            (5.0, "buy", False),
        )
        self.assertAlmostEqual(up["hedge_barrels"], -5000.0)
        b_up, b_down = (h["local"] for h in b["hedges"])
        self.assertEqual(
            (b_up["hedge_futures"], b_up["action"], b_up["with_move"]),
            (5.0, "buy", True),
        )
        self.assertEqual(
            (b_down["hedge_futures"], b_down["action"], b_down["with_move"]),
            (-5.0, "sell", True),
        )
        self.assertIsNone(
            a["hedges"][0]["static_iv"]
        )  # no settings/rate: no Black-76 check

    def test_near_neutral_and_missing(self):
        self.assertEqual(
            ds.hedge_regime(0.5, 20.0, 0.05), "near_neutral"
        )  # |0.5| <= 5 % of 20
        self.assertEqual(
            ds.hedge_regime(1.0, 20.0, 0.05), "near_neutral"
        )  # boundary is neutral
        self.assertEqual(ds.hedge_regime(-1.1, 20.0, 0.05), "destabilizing")
        self.assertIsNone(ds.hedge_regime(None, 20.0, 0.05))
        self.assertIsNone(ds.hedge_regime(1.0, 0.0, 0.05))
        self.assertEqual(ds.local_hedge(0.0, 1.0, 1000.0)["action"], "none")
        self.assertIsNone(ds.local_hedge(None, 1.0, 1000.0))

    def test_strikes_sum_to_net_and_skip_missing_gamma(self):
        rows = [
            row(100.0, "C", 0.05, 300.0),
            row(100.0, "P", 0.04, 250.0),
            row(110.0, "C", 0.01, 100.0),
            row(110.0, "P", None, 50.0),
        ]
        a = by_id(ds.evaluate(rows, futures_multiplier=1000.0, neutral_ratio=0.05))["A"]
        k = {s["strike"]: s for s in a["strikes"]}
        self.assertAlmostEqual(k[100.0]["dealer_gamma_futures"], 5.0)
        self.assertAlmostEqual(
            k[110.0]["dealer_gamma_futures"], 1.0
        )  # NULL put gamma excluded, not zero-signed
        self.assertIsNone(k[110.0]["put_dealer_gex"])
        self.assertAlmostEqual(k[100.0]["put_dealer_gex"], -1_000_000.0)
        self.assertAlmostEqual(
            sum(s["dealer_gamma_futures"] for s in a["strikes"]), a["net_gamma_futures"]
        )

    def test_black76_check_reprices_each_option_on_its_own_future(self):
        settings = gp.ProfileSettings()
        # two underlyings (rows of different futures prices), Black-76 gamma as the observed gamma
        specs = [(80.0, "C", 82.0, 0.35), (100.0, "C", 98.0, 0.30)]
        rows = []
        for strike, right, price, iv in specs:
            r = dict(
                strike=strike,
                right=right,
                multiplier=1000.0,
                future_price=price,
                iv=iv,
                open_interest=1000.0,
                captured_at="2026-10-21T19:00:00Z",
                option_expiry="20261117",
                trading_class="LO",
                future_con_id=1,
            )
            years = gp.time_to_expiry(r, settings)
            r["gamma"] = black76.gamma(price, strike, years, iv)
            rows.append(g.measure(dict(r, delta=None)))
        out = ds.evaluate(
            rows,
            futures_multiplier=1000.0,
            neutral_ratio=0.05,
            move=1.0,
            settings=settings,
            rate=RATE,
        )
        a = by_id(out)["A"]
        expected = {}
        for m in (1.0, -1.0):
            change = 0.0
            for (strike, right, price, iv), r in zip(specs, rows):
                years = gp.time_to_expiry(r, settings)
                d = black76.delta(price + m, strike, years, iv, right) - black76.delta(
                    price, strike, years, iv, right
                )
                change += (1.0 if right == "C" else -1.0) * d * 1000.0
            expected[m] = -change
        up, down = a["hedges"]
        self.assertAlmostEqual(
            up["static_iv"]["hedge_futures"], expected[1.0], places=6
        )
        self.assertAlmostEqual(
            down["static_iv"]["hedge_futures"], expected[-1.0], places=6
        )
        # a 30-35 % vol month-out option barely changes gamma over $1: the check stays close to the local estimate
        self.assertAlmostEqual(
            up["static_iv"]["hedge_futures"],
            up["local"]["hedge_futures"],
            delta=0.1 * abs(up["local"]["hedge_futures"]),
        )
        self.assertEqual(out["static_iv"]["rows_used"], 2)

    def test_local_sensitivities_match_black76_delta_differences(self):
        for style in ("premium_paid_upfront", "futures_style_margin"):
            settings = gp.ProfileSettings(discounting=style)
            rate = SimpleNamespace(rate=0.05)
            option = dict(
                row(95.0, "P", None, 100, iv=0.4, mult=500),
                trading_class="LO",
                expiry_id=10,
            )
            out = ds.evaluate(
                [option],
                futures_multiplier=1000.0,
                neutral_ratio=0.05,
                settings=settings,
                rate=rate,
                sensitivity_shock=(3, 0.5),
            )
            years = gp.time_to_expiry(option, settings)

            def delta(t, vol):
                discount = (
                    math.exp(-rate.rate * t) if style == "premium_paid_upfront" else 1
                )
                return black76.delta(100, 95, t, vol, "P", discount)

            total = by_id(out)["A"]["delta_sensitivity"]["total"]
            vol_step, time_step = 0.00001, 0.000001
            self.assertAlmostEqual(
                total["vanna"],
                -50
                * (delta(years, 0.4 + vol_step) - delta(years, 0.4 - vol_step))
                / (200 * vol_step),
            )
            self.assertAlmostEqual(
                total["charm"],
                -50
                * (delta(years - time_step, 0.4) - delta(years + time_step, 0.4))
                / (730 * time_step),
            )
            combined = -50 * (delta(years - 0.5 / 365, 0.43) - delta(years, 0.4))
            self.assertAlmostEqual(total["combined_delta_change"], combined)
            self.assertAlmostEqual(total["hedge_futures"], -combined)
            self.assertAlmostEqual(
                total["interaction_delta_change"],
                combined - total["iv_delta_change"] - total["time_delta_change"],
            )
            self.assertEqual(out["rows_with_gamma"], 0)
            self.assertEqual(out["delta_sensitivity"]["rows_used"], 1)

    def test_expiry_payoff_and_iv_floor(self):
        options = [
            dict(
                row(strike, right, None, 1, iv=0.1, expiry=expiry),
                trading_class="LO",
                expiry_id=i,
            )
            for i, (strike, right, expiry) in enumerate(
                [
                    (95, "C", "20261022"),
                    (105, "P", "20261022"),
                    (100, "C", "20261022"),
                    (100, "P", "20261022"),
                    (100, "C", "20261117"),
                ]
            )
        ]
        settings = gp.ProfileSettings()
        out = ds.evaluate(
            options,
            futures_multiplier=1000,
            neutral_ratio=0.05,
            settings=settings,
            rate=RATE,
            sensitivity_shock=(-20, 2),
        )
        self.assertEqual(out["delta_sensitivity"]["rows_reaching_expiry"], 4)
        self.assertEqual(out["delta_sensitivity"]["rows_iv_floored"], 1)
        expiries = by_id(out)["A"]["delta_sensitivity"]["expiries"]
        for option, contribution, terminal in zip(
            options, expiries, (1, -1, 0.5, -0.5, None)
        ):
            years = gp.time_to_expiry(option, settings)
            strike, right = option["strike"], option["right"]
            base = black76.delta(100, strike, years, 0.1, right)
            if terminal is None:
                terminal = black76.delta(100, strike, years - 2 / 365, 0.01, right)
            self.assertAlmostEqual(
                contribution["combined_delta_change"],
                ds.BY_ID["A"].weight(right) * (terminal - base),
            )

    def test_short_dated_share(self):
        rows = [
            row(100.0, "C", 0.05, 100.0, expiry="20261022"),
            row(100.0, "P", 0.05, 300.0),
        ]
        out = ds.evaluate(
            rows,
            futures_multiplier=1000.0,
            neutral_ratio=0.05,
            years_of=lambda r: gp.time_to_expiry(r, gp.ProfileSettings()),
        )
        self.assertAlmostEqual(
            out["short_dated_gamma_share"], 0.25
        )  # 5 of 20 futures/$1 expires next day


class DealerScenarioApiTests(unittest.TestCase):
    def setUp(self):
        self.fx = build()
        self.a = self.fx.analytics()
        self.addCleanup(self.fx.db.close)

    def call(self, **params):
        return api.handle(self.a, "gamma-dealer-scenarios", params)

    def test_fixture_numbers(self):
        out = self.call(future="CLZ6")
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["hypothetical"])
        self.assertFalse(out["positioning_observed"])
        self.assertEqual(
            (
                out["future"]["contract"],
                out["futures_multiplier"],
                out["futures_multiplier_source"],
            ),
            ("CLZ6", 1000.0, "futures_contract"),
        )
        self.assertAlmostEqual(out["future_price"], 100.0)
        self.assertAlmostEqual(out["gross_gamma_futures"], 48.0)
        a, b = by_id(out)["A"], by_id(out)["B"]
        self.assertAlmostEqual(a["net_gamma_futures"], 10.0)
        self.assertAlmostEqual(b["net_gamma_futures"], -10.0)
        self.assertEqual((a["regime"], b["regime"]), ("stabilizing", "destabilizing"))
        self.assertEqual(
            [h["local"]["hedge_futures"] for h in a["hedges"]], [-10.0, 10.0]
        )
        self.assertEqual(
            [h["local"]["hedge_futures"] for h in b["hedges"]], [10.0, -10.0]
        )
        self.assertIsNotNone(a["hedges"][0]["static_iv"])
        k = {s["strike"]: s for s in a["strikes"]}
        self.assertAlmostEqual(k[90.0]["dealer_gamma_futures"], -2.0)
        self.assertAlmostEqual(k[100.0]["dealer_gex"], 1_000_000.0)
        # the existing signed GEX proxy is returned as a separate reference, equal to scenario A
        self.assertEqual(out["reference"]["equals_scenario"], "A")
        self.assertAlmostEqual(out["reference"]["signed_gex_proxy"], 1_000_000.0)
        self.assertAlmostEqual(
            a["net_dealer_gex"], out["reference"]["signed_gex_proxy"]
        )

    def test_one_expiry_rank_and_move(self):
        out = self.call(rank="1", expiry="20261106", move="2")
        a = by_id(out)["A"]
        self.assertAlmostEqual(
            a["net_gamma_futures"], 6.0
        )  # LO1: 100C 0.06x100, 100P OI 0
        self.assertEqual(out["moves"], [2.0, -2.0])
        self.assertEqual(a["hedges"][0]["local"]["hedge_futures"], -12.0)

    def test_iv_time_query_contributions_and_zero_shock(self):
        out = self.call(future="CLZ6", iv_shift="-3.5", elapsed_days="0.5")
        coverage = out["delta_sensitivity"]
        self.assertEqual((coverage["iv_shift"], coverage["elapsed_days"]), (-3.5, 0.5))
        self.assertEqual(coverage["rows_used"], out["static_iv"]["rows_used"])
        a, b = (s["delta_sensitivity"] for s in out["scenarios"])
        self.assertEqual({e["trading_class"] for e in a["expiries"]}, {"LO", "LO1"})
        for key, value in a["total"].items():
            self.assertAlmostEqual(value, -b["total"][key])
            for group in ("strikes", "expiries"):
                self.assertAlmostEqual(value, sum(r[key] for r in a[group]))
        zero = self.call(future="CLZ6", iv_shift="0", elapsed_days="0")
        total = by_id(zero)["A"]["delta_sensitivity"]["total"]
        for key in (
            "iv_delta_change",
            "time_delta_change",
            "combined_delta_change",
            "interaction_delta_change",
            "hedge_futures",
        ):
            self.assertEqual(total[key], 0.0)

    def test_iv_time_query_bounds(self):
        for params in (
            {"iv_shift": "21"},
            {"iv_shift": "nan"},
            {"elapsed_days": "-1"},
            {"elapsed_days": "31"},
        ):
            with self.assertRaises(api.ApiError) as ctx:
                self.call(future="CLZ6", **params)
            self.assertEqual(ctx.exception.status, 400)

    def test_invalid_move(self):
        for move in ("0", "-1", "25", "x"):
            with self.assertRaises(api.ApiError) as ctx:
                self.call(future="CLZ6", move=move)
            self.assertEqual(ctx.exception.status, 400)

    def test_no_snapshot(self):
        out = self.call(future="CLZ6", as_of="2026-10-01T00:00:00Z")
        self.assertEqual((out["status"], out["scenarios"]), ("no_data", []))


if __name__ == "__main__":
    unittest.main()
