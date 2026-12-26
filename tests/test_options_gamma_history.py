"""Historical and price-profile gamma analytics (gamma_history*.py, gamma_profile.py, black76.py).

Explicit fixtures, no IBKR. Expected values are hand-computed or closed-form (comments). The
fixture chain of test_options_gamma is reused: mult = 1000, move = 0.01, so at F = 100 a row's
gross exposure is |Γ|·OI·100,000 USD.
"""

import math
import unittest

from backend.markets.options.analytics import black76
from backend.markets.options.analytics import gamma_history as h
from backend.markets.options.analytics import gamma_profile as gp
from backend.markets.options.analytics import gamma_store
from backend.markets.options.volatility.calculator import black76_price
from test_options_gamma import F7, X6, Z6, Fixture, chain


class IVFixture(Fixture):
    """Rows may carry a 5th value: the option's model IV (default 0.4, as in Fixture)."""

    def run(self, trading_date, rows, time="19:00:00", spec=None, futures_oi=None):
        plain = {k: v[:4] for k, v in rows.items()}
        run_id = super().run(trading_date, plain, time, spec)
        at = f"{trading_date}T{time}.000Z"
        with self.db:
            for key, value in rows.items():
                if len(value) > 4:
                    self.db.execute(
                        "UPDATE option_observations SET model_iv = ? WHERE run_id = ? AND option_contract_id = ?",
                        (value[4], run_id, self.contracts[key]),
                    )
            for con_id, oi in (futures_oi or {}).items():
                self.db.execute(
                    "INSERT INTO option_underlying_quotes(run_id, future_con_id, captured_at, open_interest) "
                    "VALUES (?, ?, ?, ?)",
                    (run_id, con_id, at, oi),
                )
        return run_id


def bump(rows, key, oi=None, gamma=None, price=None):
    gamma0, oi0, delta0, price0, *rest = rows[key]
    out = dict(rows)
    out[key] = (
        gamma if gamma is not None else gamma0,
        oi if oi is not None else oi0,
        delta0,
        price if price is not None else price0,
        *rest,
    )
    return out


# 7. Black-76 -------------------------------------------------------------------------------
class Black76Tests(unittest.TestCase):
    def test_gamma_hand_value(self):
        # F = K = 100, σ = 0.2, T = 1: d1 = 0.1, φ(0.1) = 0.3969525, Γ = φ / (F σ √T) = 0.3969525 / 20
        self.assertAlmostEqual(black76.d1(100.0, 100.0, 1.0, 0.2), 0.1)
        self.assertAlmostEqual(
            black76.gamma(100.0, 100.0, 1.0, 0.2), 0.3969525474770118 / 20.0, places=12
        )
        self.assertAlmostEqual(
            black76.gamma(100.0, 100.0, 1.0, 0.2, 0.95),
            0.95 * 0.3969525474770118 / 20.0,
            places=12,
        )  # discount scales gamma linearly

    def test_gamma_is_second_derivative_of_black76_price(self):
        F, K, T, vol, D, step = 90.0, 95.0, 0.1, 0.4, 0.995, 1e-3
        for right in "CP":
            fd = (
                black76_price(F + step, K, T, D, vol, right)
                - 2 * black76_price(F, K, T, D, vol, right)
                + black76_price(F - step, K, T, D, vol, right)
            ) / step**2
            self.assertAlmostEqual(black76.gamma(F, K, T, vol, D), fd, places=6)

    def test_delta_and_put_call_parity(self):
        # Futures-option parity: delta_call - delta_put = D (not 1, not e^{-qT} as for spot)
        c = black76.delta(90.0, 95.0, 0.1, 0.4, "C", 0.99)
        p = black76.delta(90.0, 95.0, 0.1, 0.4, "P", 0.99)
        self.assertAlmostEqual(c - p, 0.99)
        step = 1e-4
        fd = (
            black76_price(90.0 + step, 95.0, 0.1, 0.99, 0.4, "C")
            - black76_price(90.0 - step, 95.0, 0.1, 0.99, 0.4, "C")
        ) / (2 * step)
        self.assertAlmostEqual(c, fd, places=6)

    def test_vector_matches_scalar_and_invalid_inputs(self):
        v = black76.gamma_array(
            [80.0, 100.0, 100.0],
            [95.0, 95.0, 95.0],
            [0.1, 0.1, 0.0],
            [0.4, 0.4, 0.4],
            0.99,
        )
        self.assertAlmostEqual(v[0], black76.gamma(80.0, 95.0, 0.1, 0.4, 0.99))
        self.assertAlmostEqual(v[1], black76.gamma(100.0, 95.0, 0.1, 0.4, 0.99))
        self.assertTrue(math.isnan(v[2]))  # T = 0 -> NaN, never 0
        self.assertIsNone(black76.gamma(100.0, 95.0, 0.1, None))
        self.assertIsNone(black76.gamma(100.0, 95.0, -1.0, 0.4))


# 9-12. Zero crossings (pure) --------------------------------------------------------------------
class ZeroCrossingTests(unittest.TestCase):
    def test_single_crossing_linear(self):
        c = gp.zero_crossings([1.0, 2.0, 3.0], [-2.0, -1.0, 3.0])
        self.assertEqual(len(c), 1)
        self.assertAlmostEqual(c[0]["x"], 2.25)  # -1 -> 3 over [2, 3]: 2 + 1/4
        self.assertEqual(c[0]["direction"], "negative_to_positive")
        self.assertEqual(c[0]["bracket"], [2.0, 3.0])

    def test_bisection_refines_on_the_exact_function(self):
        fn = lambda x: x * x - 4.0
        xs = [0.0, 1.5, 3.0]
        c = gp.zero_crossings(xs, [fn(x) for x in xs], fn, iterations=60)
        self.assertAlmostEqual(c[0]["x"], 2.0, places=10)
        self.assertNotAlmostEqual(
            c[0]["interpolated_x"], 2.0, places=2
        )  # linear alone is off
        self.assertEqual(c[0]["method"], "bisection")

    def test_no_crossing(self):
        self.assertEqual(gp.zero_crossings([1.0, 2.0, 3.0], [1.0, 2.0, 0.5]), [])
        self.assertEqual(
            gp.zero_crossings([1.0, 2.0, 3.0], [1.0, 0.0, 2.0]), []
        )  # a touch is not a crossing
        self.assertEqual(
            gp.zero_crossings([1.0, 2.0, 3.0], [0.0, 0.0, 2.0]), []
        )  # leading zeros: no sign change
        self.assertIsNone(gp.primary_crossing([], 2.0))

    def test_multiple_crossings_and_zero_run(self):
        c = gp.zero_crossings(
            [1, 2, 3, 4, 5, 6, 7], [-1.0, 1.0, 1.0, 0.0, 0.0, -1.0, 1.0]
        )
        self.assertEqual(
            [round(x["x"], 6) for x in c], [1.5, 4.5, 6.5]
        )  # zero run 4..5 -> midpoint
        self.assertEqual(
            [x["direction"] for x in c],
            ["negative_to_positive", "positive_to_negative", "negative_to_positive"],
        )
        self.assertEqual(c[1]["method"], "grid_zero")

    def test_gap_breaks_bracket(self):
        self.assertEqual(gp.zero_crossings([1.0, 2.0, 3.0], [-1.0, None, 1.0]), [])

    def test_nearest_crossing_selection(self):
        crossings = [dict(x=80.0), dict(x=95.0), dict(x=105.0)]
        self.assertEqual(gp.primary_crossing(crossings, 99.0)["x"], 95.0)
        self.assertEqual(
            gp.primary_crossing(crossings, 100.0)["x"], 95.0
        )  # tie -> lower level
        self.assertEqual(gp.primary_crossing(crossings, 104.0)["x"], 105.0)


class PeaksAndRegimeTests(unittest.TestCase):
    def test_gross_peaks(self):
        xs = [1, 2, 3, 4, 5, 6, 7]
        p = gp.gross_peaks(xs, [1.0, 5.0, 2.0, 9.0, 9.0, 3.0, 4.0], zone_share=0.8)
        self.assertEqual(p["global_max"]["x"], 4)  # ties -> lowest x
        self.assertEqual(
            [m["x"] for m in p["local_maxima"]], [2, 4]
        )  # plateau 4-5 once; edge 7 excluded
        self.assertEqual(
            [(z["low"], z["high"]) for z in p["zones"]], [(4, 5)]
        )  # >= 7.2
        self.assertTrue(
            gp.gross_peaks([1, 2], [3.0, 1.0], 0.8)["global_max"]["at_grid_edge"]
        )
        self.assertIsNone(gp.gross_peaks([1, 2], [0.0, 0.0], 0.8)["global_max"])

    # 16. Regime
    def test_regime(self):
        self.assertEqual(gp.regime(10.0, 100.0, 0.05), "positive_proxy")
        self.assertEqual(gp.regime(-10.0, 100.0, 0.05), "negative_proxy")
        self.assertEqual(
            gp.regime(5.0, 100.0, 0.05), "near_zero"
        )  # boundary is neutral
        self.assertEqual(gp.regime(-4.0, 100.0, 0.05), "near_zero")
        self.assertEqual(
            gp.regime(-10.0, 100.0, 0.2), "near_zero"
        )  # threshold is configurable
        self.assertIsNone(gp.regime(None, 100.0, 0.05))
        self.assertIsNone(gp.regime(0.0, 0.0, 0.05))  # no gamma -> no regime


# 8, 10. Static-IV profile on stored snapshots -------------------------------------------------------
class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.fx = IVFixture()
        self.addCleanup(self.fx.db.close)

    def test_static_iv_profile_recomputes_gamma_at_each_price(self):
        # One CLZ6 100 call: OI 500, IV 0.30 held at every grid price.
        self.fx.run(
            "2026-10-12", {(self.fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0, 0.30)}
        )
        a = self.fx.analytics()
        p = a.gamma_price_profile("CL")
        z6 = p["futures"][0]
        self.assertEqual(p["meta"]["label"], "static-IV gamma profile")
        self.assertTrue(
            p["meta"]["rate"]["fallback"]
        )  # no provider configured -> flagged
        grid = gp.shifts(a.profile_settings())
        self.assertEqual(len(grid), 161)  # -20 % .. +20 % in 0.25 % steps
        self.assertIn(0.0, grid)
        years = gp.time_to_expiry(
            dict(
                trading_class="LO",
                option_expiry="20261117",
                captured_at="2026-10-12T19:00:00.000Z",
            ),
            a.profile_settings(),
        )
        discount = math.exp(-0.04 * years)
        for point in (
            z6["points"][0],
            z6["points"][80],
            z6["points"][-1],
        ):  # P = 80, 100, 120
            P = point["price"]
            expected = (
                black76.gamma(P, 100.0, years, 0.30, discount)
                * 500
                * 1000
                * P
                * P
                * 0.01
            )
            self.assertAlmostEqual(
                point["gross_gamma_exposure"], expected, delta=expected * 1e-9
            )
            self.assertAlmostEqual(
                point["signed_gex_proxy"], expected, delta=expected * 1e-9
            )  # call: +
            self.assertAlmostEqual(point["put_gross_gamma_exposure"], 0.0)
        self.assertAlmostEqual(z6["points"][0]["price"], 80.0)
        self.assertAlmostEqual(z6["points"][80]["price"], 100.0)
        # observed IBKR gamma (0.04) is NOT what the profile uses: it recomputes Black-76 gamma
        self.assertAlmostEqual(
            z6["observed_at_current"]["gross_gamma_exposure"], 2_000_000.0
        )
        self.assertAlmostEqual(
            z6["model_to_observed_gross"],
            z6["at_current"]["gross_gamma_exposure"] / 2_000_000.0,
        )
        # calls only: signed proxy positive everywhere -> no zero crossing
        self.assertEqual(z6["signed_gex_zero_levels"], [])
        self.assertIsNone(z6["primary_signed_gex_zero_level"])
        self.assertEqual(z6["gross_gamma_peaks"]["global_max"]["at_grid_edge"], False)

    def test_abs_grid(self):
        self.fx.run(
            "2026-10-12", {(self.fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0)}
        )
        p = self.fx.analytics().gamma_price_profile(
            "CL", grid="abs", range_=5.0, step=2.5
        )
        self.assertEqual(
            [x["price"] for x in p["futures"][0]["points"]],
            [95.0, 97.5, 100.0, 102.5, 105.0],
        )

    def test_closed_form_zero_level(self):
        # 110 call and 90 put, equal OI and IV: signed ∝ P²(Γ(P;110) - Γ(P;90)) = 0 where
        # d1(110) = -d1(90), i.e. P = sqrt(110·90)·exp(-σ²T/2). Put gamma dominates below.
        rows = {
            (self.fx.z_lo, 110.0, "C"): (0.01, 1000.0, 0.2, 100.0, 0.35),
            (self.fx.z_lo, 90.0, "P"): (0.01, 1000.0, -0.2, 100.0, 0.35),
        }
        self.fx.run("2026-10-12", rows)
        a = self.fx.analytics()
        z6 = a.gamma_price_profile("CL")["futures"][0]
        years = gp.time_to_expiry(
            dict(
                trading_class="LO",
                option_expiry="20261117",
                captured_at="2026-10-12T19:00:00.000Z",
            ),
            a.profile_settings(),
        )
        expected = math.sqrt(110.0 * 90.0) * math.exp(-(0.35**2) * years / 2.0)
        crossings = z6["signed_gex_zero_levels"]
        self.assertEqual(len(crossings), 1)
        self.assertAlmostEqual(crossings[0]["price"], expected, places=8)
        self.assertEqual(crossings[0]["direction"], "negative_to_positive")
        primary = z6["primary_signed_gex_zero_level"]
        self.assertAlmostEqual(primary["distance"], expected - 100.0, places=8)
        self.assertAlmostEqual(
            primary["distance_pct"], (expected / 100.0 - 1) * 100, places=6
        )

    def test_total_profile_is_sum_of_futures_at_same_shift(self):
        self.fx.run("2026-10-12", chain(self.fx))
        p = self.fx.analytics().gamma_price_profile("CL")
        for i in (0, 80, 160):
            total = p["total"]["points"][i]["gross_gamma_exposure"]
            self.assertAlmostEqual(
                total,
                sum(x["points"][i]["gross_gamma_exposure"] for x in p["futures"]),
                delta=total * 1e-12,
            )
        excluded = p["total"][
            "excluded"
        ]  # 110P has no gamma but has OI and IV: the model still prices it
        self.assertEqual(
            excluded["no_open_interest"]["rows"], 1
        )  # F7 80P: OI NULL -> excluded, reason kept


# 1, 18. Comparisons -----------------------------------------------------------------------------------
class CompareTests(unittest.TestCase):
    def setUp(self):
        self.fx = IVFixture()
        self.addCleanup(self.fx.db.close)
        first = chain(self.fx)
        self.r1 = self.fx.run("2026-10-12", first)
        self.r2 = self.fx.run(
            "2026-10-13", bump(first, (self.fx.z_lo, 100.0, "C"), oi=600.0)
        )  # +100 OI
        self.a = self.fx.analytics()

    def test_current_vs_previous_delta(self):
        c = self.a.gamma_compare("CL", level="future", future="CLZ6")
        self.assertEqual(c["current"]["snapshot"]["run_id"], self.r2)
        prev = c["comparisons"]["previous"]
        self.assertEqual(
            prev["resolution"]["snapshot"]["run_id"], self.r1
        )  # the snapshot actually used
        self.assertAlmostEqual(
            prev["changes"]["gross_gamma_exposure"]["change"], 400_000.0
        )  # 0.04*100*100,000
        self.assertAlmostEqual(prev["changes"]["signed_gex_proxy"]["change"], 400_000.0)
        strikes = {s["strike"]: s for s in prev["strikes"]}
        self.assertAlmostEqual(strikes[100.0]["gross_gamma_exposure_change"], 400_000.0)
        self.assertAlmostEqual(strikes[100.0]["signed_gex_proxy_change"], 400_000.0)
        self.assertAlmostEqual(strikes[100.0]["gamma_oi_change"], 4.0)  # 0.04 * 100
        self.assertAlmostEqual(strikes[100.0]["delta_oi_change"], 50.0)  # 0.5 * 100
        self.assertAlmostEqual(strikes[90.0]["gross_gamma_exposure_change"], 0.0)

    def test_missing_history_is_never_fabricated(self):
        c = self.a.gamma_compare(
            "CL", level="future", future="CLZ6", custom="2026-10-01"
        )
        for key in ("1w", "1m", "custom"):
            entry = c["comparisons"][key]
            self.assertEqual(entry["resolution"]["status"], "no_data")
            self.assertIsNone(entry["resolution"]["snapshot"])
            self.assertIsNone(entry["changes"])
        self.assertEqual(
            c["comparisons"]["custom"]["resolution"]["requested_date"], "2026-10-01"
        )
        c = self.a.gamma_compare(
            "CL", level="future", future="CLZ6", custom="2026-10-12"
        )
        self.assertEqual(
            c["comparisons"]["custom"]["resolution"]["snapshot"]["run_id"], self.r1
        )

    def test_strike_absent_on_one_side_is_null(self):
        rows = h.strike_changes(
            [dict(strike=100.0, distance_pct=0.0, gross_gamma_exposure=5.0)],
            [dict(strike=90.0, distance_pct=-10.0, gross_gamma_exposure=3.0)],
        )
        by = {r["strike"]: r for r in rows}
        self.assertEqual(by[100.0]["presence"], "current_only")
        self.assertIsNone(by[100.0]["gross_gamma_exposure_change"])
        self.assertEqual(by[90.0]["presence"], "base_only")
        self.assertIsNone(by[90.0]["gross_gamma_exposure_change"])
        self.assertEqual(
            h.summary_changes({"gross_gamma_exposure": 5.0}, None)[
                "gross_gamma_exposure"
            ]["flag"],
            "no_base",
        )

    def test_rank_compares_same_actual_contract(self):
        # On 10-21 CLZ6 is front; its previous snapshot (10-13) had CLZ6 as second: still CLZ6.
        self.fx.run("2026-10-21", chain(self.fx))
        c = self.fx.analytics().gamma_compare("CL", level="future", rank=1)
        self.assertEqual(c["selection"]["contract"], "CLZ6")
        self.assertEqual(
            c["comparisons"]["previous"]["resolution"]["snapshot"]["run_id"], self.r2
        )
        self.assertEqual(c["comparisons"]["previous"]["contract_rank_at_base"], 2)

    def test_no_snapshot(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        a = fx.analytics()
        self.assertEqual(a.gamma_compare("CL", level="total")["status"], "no_data")
        self.assertEqual(a.gamma_series("CL", rank=1)["status"], "no_data")
        self.assertEqual(a.gamma_price_profile("CL")["status"], "no_data")
        self.assertEqual(a.gamma_term_structure("CL")["status"], "no_data")


# 2, 3, 4, 13, 14, 15. Series ---------------------------------------------------------------------------
class SeriesTests(unittest.TestCase):
    """10-12 and 10-19: CLX6 front, CLZ6 second. 10-21: CLX6 expired, CLZ6 front."""

    def setUp(self):
        self.fx = IVFixture()
        self.addCleanup(self.fx.db.close)
        x = self.fx.x_lo
        day1 = dict(chain(self.fx))
        day1[(x, 95.0, "C")] = (0.02, 100.0, 0.5, 95.0)
        day1[(x, 95.0, "P")] = (
            0.02,
            300.0,
            -0.5,
            95.0,
        )  # CLX6 put wall 95, call wall 95
        day2 = bump(
            day1, (self.fx.z_lo, 90.0, "P"), oi=1700.0
        )  # 90P 1.7M > 100P 1.6M: put wall 100 -> 90
        self.r1 = self.fx.run("2026-10-12", day1, futures_oi={Z6: 200_000.0})
        self.r2 = self.fx.run("2026-10-19", day2)
        self.r3 = self.fx.run("2026-10-21", chain(self.fx))
        self.a = self.fx.analytics()

    def test_contract_history(self):
        s = self.a.gamma_series("CL", future="CLZ6")
        self.assertEqual(s["view"], "contract")
        self.assertEqual([p["contract"] for p in s["points"]], ["CLZ6"] * 3)
        self.assertEqual([p["contract_rank"] for p in s["points"]], [2, 2, 1])
        self.assertEqual(s["points"][2]["rank_change"], dict(from_rank=2, to_rank=1))
        self.assertEqual(s["rolls"], [])
        self.assertFalse(any(p["roll_event"] for p in s["points"]))
        # gross 4.8M -> +0.01*1400*100,000 = +1.4M on 10-19
        self.assertAlmostEqual(
            s["points"][1]["change_from_previous"]["gross_gamma_exposure"]["change"],
            1_400_000.0,
        )
        p0 = s["points"][0]
        self.assertAlmostEqual(p0["future_price"], 100.0)
        self.assertAlmostEqual(
            p0["normalized"]["gross_to_futures_oi_notional_pct"],
            4_800_000.0 / (200_000 * 1000 * 100.0) * 100,
        )
        self.assertIsNone(
            s["points"][1]["normalized"]["gross_to_futures_oi_notional_pct"]
        )  # no futures OI quote

    def test_rolling_front_history_and_roll_boundary(self):
        s = self.a.gamma_series("CL", rank=1)
        self.assertEqual(s["view"], "rank")
        self.assertEqual([p["contract"] for p in s["points"]], ["CLX6", "CLX6", "CLZ6"])
        self.assertEqual([p["roll_event"] for p in s["points"]], [False, False, True])
        roll = s["points"][2]
        self.assertEqual((roll["old_contract"], roll["new_contract"]), ("CLX6", "CLZ6"))
        self.assertEqual(
            s["rolls"],
            [
                dict(
                    snapshot_run_id=self.r3,
                    trading_date="2026-10-21",
                    old_contract="CLX6",
                    new_contract="CLZ6",
                    old_future_con_id=X6,
                    new_future_con_id=Z6,
                )
            ],
        )
        # two different contracts are never differenced
        for k, v in roll["change_from_previous"].items():
            self.assertIsNone(v["change"], k)
            self.assertEqual(v["flag"], "roll")
        self.assertIsNotNone(
            s["points"][1]["change_from_previous"]["future_price"]["change"]
        )

    def test_call_and_put_wall_history(self):
        w = self.a.gamma_wall_history("CL", future="CLZ6")
        put = [p["put_gamma_wall"] for p in w["points"]]
        call = [p["call_gamma_wall"] for p in w["points"]]
        self.assertEqual([p["strike"] for p in put], [100.0, 90.0, 100.0])
        self.assertEqual([c["strike"] for c in call], [100.0, 100.0, 100.0])
        self.assertAlmostEqual(put[1]["value"], 1_700_000.0)  # 0.01*1700*100,000
        self.assertAlmostEqual(
            put[1]["share"], 1.7 / (1.7 + 1.6)
        )  # of total put gross 3.3M
        self.assertAlmostEqual(put[1]["distance"], -10.0)
        self.assertAlmostEqual(put[1]["distance_pct"], -10.0)
        self.assertEqual(w["points"][1]["moves"]["put_gamma_wall"]["moved"], True)
        self.assertAlmostEqual(
            w["points"][1]["moves"]["put_gamma_wall"]["change"], -10.0
        )
        self.assertEqual(w["points"][1]["moves"]["call_gamma_wall"]["moved"], False)

    def test_wall_moves_not_reported_across_roll(self):
        w = self.a.gamma_wall_history("CL", rank=1)
        moves = w["points"][2]["moves"]["put_gamma_wall"]
        self.assertIsNone(moves["moved"])
        self.assertEqual(moves["flag"], "roll")

    def test_historical_gamma_flip_series(self):
        f = self.a.gamma_flip_history("CL", future="CLZ6")
        self.assertEqual(len(f["points"]), 3)
        for p, run in zip(f["points"], (self.r1, self.r2, self.r3)):
            profile = self.a.gamma_price_profile("CL", run_id=run, futures=["CLZ6"])[
                "futures"
            ][0]
            primary = profile["primary_signed_gex_zero_level"]
            self.assertEqual(p["profile_status"], "ok")
            if primary is None:
                self.assertIsNone(p["signed_gex_zero_level"])
                continue
            self.assertAlmostEqual(
                p["signed_gex_zero_level"], primary["price"], places=3
            )  # cache keeps 6 digits
            self.assertAlmostEqual(
                p["distance_to_zero_level"],
                primary["price"] - p["future_price"],
                places=3,
            )
        # 10-19 adds 1400 lots of 90P: more put gamma below -> the zero level is crossed somewhere
        self.assertIsNotNone(f["points"][1]["signed_gex_zero_level"])
        self.assertEqual(
            f["points"][0]["gamma_regime"], "positive_proxy"
        )  # 1.0M / 4.8M > 5 %
        self.assertEqual(
            f["points"][1]["gamma_regime"], "negative_proxy"
        )  # 1.0M - 1.4M = -0.4M / 6.2M = -6.5 %
        self.assertEqual(
            self.fx.analytics()
            .with_settings(gamma_regime_neutral_ratio=0.1)
            .gamma_flip_history("CL", future="CLZ6")["points"][1]["gamma_regime"],
            "near_zero",
        )
        self.assertEqual(
            f["points"][1]["zero_level_change"]["flag"] in (None, "no_base"), True
        )

    def test_profile_cache_reused(self):
        self.a.gamma_flip_history("CL", rank=1)
        count = self.fx.db.execute(
            "SELECT COUNT(*) FROM analytics_runs WHERE module='gamma_profile'"
        ).fetchone()[0]
        self.a.gamma_flip_history("CL", future="CLZ6")
        self.assertEqual(
            self.fx.db.execute(
                "SELECT COUNT(*) FROM analytics_runs WHERE module='gamma_profile'"
            ).fetchone()[0],
            count,
        )
        self.assertEqual(count, 3)

    def test_series_granularity(self):
        self.fx.run(
            "2026-10-21", chain(self.fx), time="20:00:00"
        )  # second snapshot on 10-21
        a = self.fx.analytics()
        self.assertEqual(
            len(a.gamma_series("CL", future="CLZ6", with_profile=False)["points"]), 3
        )
        self.assertEqual(
            len(
                a.gamma_series(
                    "CL", future="CLZ6", granularity="snapshot", with_profile=False
                )["points"]
            ),
            4,
        )


# 5, 6, 17. Contributions and term structure -------------------------------------------------------------
class ContributionTests(unittest.TestCase):
    def setUp(self):
        self.fx = IVFixture()
        self.addCleanup(self.fx.db.close)
        self.fx.run(
            "2026-10-12", chain(self.fx), futures_oi={Z6: 200_000.0, F7: 100_000.0}
        )
        self.a = self.fx.analytics()

    def test_futures_contribution_percentages(self):
        c = self.a.gamma_contributions("CL")["by_future"]
        gross = {x["future"]: x for x in c["gross_gamma_exposure"]["components"]}
        self.assertAlmostEqual(c["gross_gamma_exposure"]["total"], 5_440_000.0)
        self.assertAlmostEqual(gross["CLZ6"]["value"], 4_800_000.0)
        self.assertAlmostEqual(gross["CLZ6"]["share_of_total"], 4.8 / 5.44)
        self.assertAlmostEqual(gross["CLF7"]["share_of_total"], 0.64 / 5.44)
        signed = {x["future"]: x for x in c["signed_gex_proxy"]["components"]}
        self.assertAlmostEqual(signed["CLZ6"]["value"], 1_000_000.0)
        self.assertAlmostEqual(signed["CLF7"]["value"], 640_000.0)
        self.assertAlmostEqual(signed["CLZ6"]["share_of_total"], 1.0 / 1.64)
        put = {x["future"]: x for x in c["put_gross_gamma_exposure"]["components"]}
        self.assertIsNone(put["CLF7"]["value"])  # F7 put OI NULL -> NULL, not 0
        self.assertAlmostEqual(put["CLZ6"]["share_of_total"], 1.0)
        delta = {x["future"]: x for x in c["delta_oi"]["components"]}
        self.assertAlmostEqual(sum(x["share_of_absolute"] for x in delta.values()), 1.0)
        self.assertEqual(sum(x["share_of_total"] for x in gross.values()), 1.0)

    def test_others_bucket(self):
        c = self.a.gamma_contributions("CL", top=1)["by_future"]["gross_gamma_exposure"]
        self.assertEqual([x["future"] for x in c["components"]], ["CLZ6"])
        self.assertEqual(c["others"]["count"], 1)
        self.assertAlmostEqual(c["others"]["value"], 640_000.0)
        self.assertAlmostEqual(c["others"]["share_of_total"], 0.64 / 5.44)

    def test_expiry_contribution_percentages(self):
        z6 = self.a.gamma_contributions("CL")["by_expiry"]["CLZ6"][
            "gross_gamma_exposure"
        ]
        self.assertAlmostEqual(z6["total"], 4_800_000.0)
        parts = {x["option_expiry"]: x for x in z6["components"]}
        self.assertEqual(
            list(parts), ["20261106", "20261117"]
        )  # real expiries only, in date order
        self.assertAlmostEqual(parts["20261106"]["share_of_total"], 0.6 / 4.8)
        self.assertAlmostEqual(parts["20261117"]["share_of_total"], 4.2 / 4.8)
        self.assertEqual(
            parts["20261106"]["expiry_kind"], "weekly_friday"
        )  # trading class LO1
        self.assertEqual(parts["20261117"]["expiry_kind"], "monthly")  # LO
        self.assertEqual(parts["20261117"]["label"], "20261117 LO")
        self.assertIsNone(h.expiry_kind("ZZ9"))  # unknown class: no invented kind

    def test_term_structure(self):
        t = self.a.gamma_term_structure("CL")
        rows = t["rows"]
        self.assertEqual(
            [(r["contract_rank"], r["contract"]) for r in rows],
            [(2, "CLZ6"), (3, "CLF7")],
        )
        self.assertEqual(
            rows[0]["contract_rank_label"], "second"
        )  # CLX6 is front but has no data
        self.assertAlmostEqual(rows[0]["share_of_total_gross"], 4.8 / 5.44)
        self.assertAlmostEqual(rows[1]["cumulative_share_of_total_gross"], 1.0)
        self.assertAlmostEqual(
            rows[0]["call_gross_gamma_exposure"], 2_900_000.0
        )  # 2.3M LO + 0.6M LO1
        self.assertAlmostEqual(t["total"]["gross_gamma_exposure"], 5_440_000.0)
        n = rows[1][
            "normalized"
        ]  # CLF7: gross 640k, OI 200 (put OI NULL), mult 1000, F 80
        self.assertAlmostEqual(n["gross_per_1000_oi"], 640_000.0 / 200 * 1000)
        self.assertAlmostEqual(n["gamma_oi_per_1000_oi"], 0.05 * 200 / 200 * 1000)
        self.assertAlmostEqual(
            n["gross_to_option_notional_pct"], 640_000.0 / (200 * 1000 * 80) * 100
        )
        self.assertAlmostEqual(
            n["gross_to_futures_oi_notional_pct"],
            640_000.0 / (100_000 * 1000 * 80) * 100,
        )
        self.assertEqual(rows[0]["gamma_regime"], "positive_proxy")


# 6. Heatmap ---------------------------------------------------------------------------------------------
class HeatmapTests(unittest.TestCase):
    def test_heatmap_layers_and_deltas(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        first = chain(fx)
        fx.run("2026-10-12", first)
        second = bump(first, (fx.z_lo, 90.0, "P"), oi=900.0)  # 90P: 300k -> 900k
        del second[(fx.z_lo, 110.0, "C")]  # 110C not observed on day 2
        fx.run("2026-10-13", second)
        a = fx.analytics()
        hm = a.gamma_heatmap("CL", future="CLZ6", expiry="20261117")
        self.assertEqual(hm["y"], [90.0, 100.0, 110.0])
        self.assertEqual(
            [x["trading_date"] for x in hm["x"]], ["2026-10-12", "2026-10-13"]
        )
        put = hm["layers"]["put_gross_gamma_exposure"]
        self.assertAlmostEqual(put[0][1], 900_000.0)
        delta = hm["layers"]["gross_gamma_exposure_change"]
        self.assertIsNone(delta[0][0])  # first column: no previous
        self.assertAlmostEqual(delta[0][1], 600_000.0)
        call = hm["layers"]["call_gross_gamma_exposure"]
        self.assertAlmostEqual(call[2][0], 200_000.0)
        self.assertIsNone(call[2][1])  # 110C missing -> NULL, not 0
        all_expiries = a.gamma_heatmap(
            "CL", future="CLZ6", metrics=["gross_gamma_exposure"], start="2026-10-13"
        )
        self.assertEqual(len(all_expiries["x"]), 1)
        row100 = all_expiries["y"].index(100.0)
        self.assertAlmostEqual(
            all_expiries["layers"]["gross_gamma_exposure"][row100][0], 4_200_000.0
        )  # LO + LO1


# 15. Attribution ------------------------------------------------------------------------------------------
class AttributionTests(unittest.TestCase):
    def setUp(self):
        self.fx = IVFixture()
        self.addCleanup(self.fx.db.close)
        self.settings = gp.ProfileSettings()

    def model_rows(self, day, price, oi_100c, iv=0.30):
        """Rows whose IBKR gamma equals Black-76 gamma at the run's own F, T, IV (rate 4 %)."""
        rows = {}
        for strike, right, oi in ((100.0, "C", oi_100c), (90.0, "P", 400.0)):
            years = gp.time_to_expiry(
                dict(
                    trading_class="LO",
                    option_expiry="20261117",
                    captured_at=f"{day}T19:00:00.000Z",
                ),
                self.settings,
            )
            gamma = black76.gamma(price, strike, years, iv, math.exp(-0.04 * years))
            rows[(self.fx.z_lo, strike, right)] = (gamma, oi, 0.5, price, iv)
        return rows

    def check_identity(self, m):
        self.assertAlmostEqual(
            m["identity_error"], 0.0, delta=abs(m["base"] or 1) * 1e-9
        )
        self.assertAlmostEqual(
            sum(c["value"] for c in m["components"].values()),
            m["change"],
            delta=abs(m["base"]) * 1e-9,
        )

    def test_oi_only_change(self):
        self.fx.run("2026-10-12", self.model_rows("2026-10-12", 100.0, 500.0))
        rows = self.model_rows(
            "2026-10-12", 100.0, 700.0
        )  # day-1 Greeks reused: only OI moves
        self.fx.run("2026-10-13", rows)
        m = self.fx.analytics().gamma_attribution("CL", future="CLZ6")["measures"][
            "gross_gamma_exposure"
        ]
        self.check_identity(m)
        gamma = rows[(self.fx.z_lo, 100.0, "C")][0]
        self.assertAlmostEqual(
            m["components"]["oi_change"]["value"], gamma * 200 * 1000 * 100**2 * 0.01
        )
        self.assertAlmostEqual(m["components"]["repricing"]["value"], 0.0)

    def test_price_and_time_repricing_split(self):
        self.fx.run("2026-10-12", self.model_rows("2026-10-12", 100.0, 500.0))
        self.fx.run("2026-10-13", self.model_rows("2026-10-13", 95.0, 500.0))
        r = self.fx.analytics().gamma_attribution("CL", future="CLZ6")
        self.assertEqual(r["base"]["snapshot"]["run_id"], 1)
        for name in ("gross_gamma_exposure", "signed_gex_proxy", "gamma_oi"):
            m = r["measures"][name]
            self.check_identity(m)
            self.assertAlmostEqual(
                m["components"]["oi_change"]["value"], 0.0
            )  # OI unchanged
            split = m["repricing_split"]
            # IBKR gamma == Black-76 gamma here, so the model explains the repricing exactly
            self.assertAlmostEqual(
                split["model_residual"], 0.0, delta=abs(m["base"]) * 1e-9
            )
            self.assertAlmostEqual(
                split["implied_volatility"], 0.0, delta=abs(m["base"]) * 1e-12
            )  # IV unchanged
            self.assertNotAlmostEqual(split["future_price"], 0.0)
            self.assertNotAlmostEqual(split["time_to_expiry"], 0.0)
            self.assertAlmostEqual(
                split["future_price"]
                + split["time_to_expiry"]
                + split["implied_volatility"],
                m["components"]["repricing"]["value"],
                delta=abs(m["base"]) * 1e-9,
            )

    def test_appeared_and_expired(self):
        first = self.model_rows("2026-10-12", 100.0, 500.0)
        first[(self.fx.x_lo, 95.0, "C")] = (
            0.02,
            100.0,
            0.5,
            95.0,
        )  # CLX6 option, expires 10-20 14:30 ET
        self.fx.run("2026-10-12", first)
        second = self.model_rows("2026-10-12", 100.0, 500.0)
        second[(self.fx.z_weekly, 100.0, "C")] = (
            0.06,
            100.0,
            0.5,
            100.0,
        )  # new expiry (weekly)
        self.fx.run("2026-10-20", second)
        m = self.fx.analytics().gamma_attribution("CL", level="total")["measures"][
            "gross_gamma_exposure"
        ]
        self.check_identity(m)
        self.assertEqual(m["change"], 0.0)
        self.assertNotEqual(m["current"], m["base"])
        self.assertEqual(m["coverage"]["excluded"], {"missing_base": 1, "expired": 1})

    def test_custom_comparisons_reject_later_captures_in_replay(self):
        self.fx.run("2026-10-12", self.model_rows("2026-10-12", 100.0, 500.0))
        self.fx.run(
            "2026-10-12", self.model_rows("2026-10-12", 101.0, 500.0), time="20:00:00"
        )
        a = self.fx.analytics()
        for target in ("2026-10-12", "2026-10-12T20:01:00Z"):
            result = a.gamma_compare(
                "CL",
                future="CLZ6",
                as_of="2026-10-12T19:30:00Z",
                custom=target,
            )["comparisons"]["custom"]
            self.assertIsNone(result["resolution"]["snapshot"])
            self.assertIsNone(result["changes"])
            self.assertIn("after the current snapshot", result["resolution"]["reason"])

    def test_shapley_is_order_independent(self):
        # v(S) = a·b·c with base 1 and current 2 for each factor: total 7, symmetric -> 7/3 each
        value = lambda s: (
            (2 if "a" in s else 1) * (2 if "b" in s else 1) * (2 if "c" in s else 1)
        )
        out = h.shapley(value, ("a", "b", "c"))
        self.assertAlmostEqual(sum(out.values()), 7.0)
        for v in out.values():
            self.assertAlmostEqual(v, 7.0 / 3.0)


class StoreTests(unittest.TestCase):
    def test_resolve_run_rules(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        r1 = fx.run("2026-09-10", chain(fx))
        r2 = fx.run("2026-10-05", chain(fx))
        r3 = fx.run("2026-10-12", chain(fx), time="15:00:00")
        r4 = fx.run("2026-10-12", chain(fx), time="19:00:00")
        fx.analytics()  # catalogues the runs
        res = lambda p: gamma_store.resolve_run(fx.db, "CL", p)
        self.assertEqual(res("current")["snapshot"]["run_id"], r4)
        self.assertEqual(
            res("previous")["snapshot"]["run_id"], r2
        )  # earlier trading date, not r3
        self.assertEqual(res("1w")["snapshot"]["run_id"], r2)  # <= 10-05
        self.assertEqual(res("1m")["snapshot"]["run_id"], r1)  # <= 09-12
        self.assertEqual(
            res("2026-10-12")["snapshot"]["run_id"], r4
        )  # latest capture of the date
        self.assertEqual(res("2026-10-12T16:00:00Z")["snapshot"]["run_id"], r3)
        self.assertEqual(res("2026-09-01")["status"], "no_data")
        # only runs holding the selection qualify
        self.assertEqual(
            gamma_store.resolve_run(fx.db, "CL", "current", futures=[X6])["status"],
            "no_data",
        )


class AuditRegressionTests(unittest.TestCase):
    def setUp(self):
        self.fx = IVFixture()
        self.addCleanup(self.fx.db.close)

    def test_profile_cache_recomputed_when_rate_changes(self):
        from backend.markets.options.analytics import OptionsAnalytics
        from backend.markets.options.rates import FixedRate

        self.fx.run("2026-10-12", chain(self.fx))
        OptionsAnalytics(self.fx.db).gamma_flip_history(
            "CL", future="CLZ6"
        )  # fallback 4 %
        a = OptionsAnalytics(self.fx.db, rates=FixedRate(0.10, "fred:test"))
        a.gamma_flip_history("CL", future="CLZ6")
        a.gamma_flip_history("CL", future="CLZ6")  # reused, not recomputed again
        rows = self.fx.db.execute(
            "SELECT DISTINCT rate_source FROM gamma_profiles g JOIN analytics_runs r "
            "ON r.id = g.analytics_run_id ORDER BY r.id"
        ).fetchall()
        self.assertEqual([r[0] for r in rows], ["analytics_fallback", "fred:test"])
        self.assertEqual(
            self.fx.db.execute(
                "SELECT COUNT(*) FROM analytics_runs WHERE module='gamma_profile'"
            ).fetchone()[0],
            2,
        )

    def test_custom_equal_to_preset_does_not_collide(self):
        self.fx.run("2026-10-05", chain(self.fx))
        self.fx.run("2026-10-12", chain(self.fx))
        c = self.fx.analytics().gamma_compare(
            "CL", future="CLZ6", compare=("previous",), custom="2026-10-05"
        )
        self.assertEqual(list(c["comparisons"]), ["previous", "custom"])
        c = self.fx.analytics().gamma_compare(
            "CL", future="CLZ6", compare=("1w",), custom="1w"
        )
        self.assertEqual(list(c["comparisons"]), ["1w", "custom"])

    def test_explicit_run_without_selection_is_no_data(self):
        run = self.fx.run("2026-10-12", chain(self.fx))
        c = self.fx.analytics().gamma_compare(
            "CL", future="CLX6", run_id=run
        )  # CLX6 has no rows in this run
        self.assertEqual(c["status"], "no_data")
        self.assertEqual(c["comparisons"], {})

    def test_wall_share_of_total_gross(self):
        self.fx.run("2026-10-12", chain(self.fx))
        p = self.fx.analytics().gamma_series("CL", future="CLZ6", with_profile=False)[
            "points"
        ][0]
        # CLZ6 call wall 100: 2.0M LO + 0.6M LO1 = 2.6M; call total 2.9M; gross 4.8M
        self.assertAlmostEqual(p["call_gamma_wall"]["share"], 2.6 / 2.9)
        self.assertAlmostEqual(p["call_gamma_wall"]["share_of_total_gross"], 2.6 / 4.8)

    def test_base_only_strike_keeps_its_distance(self):
        rows = h.strike_changes(
            [], [dict(strike=90.0, distance_pct=-10.0, gross_gamma_exposure=3.0)]
        )
        self.assertEqual(rows[0]["distance_pct"], -10.0)


if __name__ == "__main__":
    unittest.main()
