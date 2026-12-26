"""Gamma / GEX analytics (options/analytics/gamma*.py): explicit numeric fixtures, no IBKR.

Expected values are worked out by hand in the comments. mult = 1000 (CL), move = 0.01, so at
F = 100 a row's gross exposure is |Γ|·OI·1000·100²·0.01 = |Γ|·OI·100,000 USD, and at F = 80 it is
|Γ|·OI·64,000 USD.
"""

import random
import unittest

from backend.markets.options.analytics import AnalyticsSettings, OptionsAnalytics
from backend.markets.options.analytics import formulas as f
from backend.markets.options.analytics import gamma as g
from backend.markets.options.analytics import gamma_store
from backend.markets.options.analytics.session import Session
from backend.markets.options.store import OptionsStore

X6, Z6, F7 = 1000, 1001, 1002  # CLX6 expires before CLZ6, CLF7 last
FUTURES = ((X6, "CLX6", "20261020"), (Z6, "CLZ6", "20261120"), (F7, "CLF7", "20261218"))


class Fixture:
    """Synthetic captures in a temporary storage root; ``db`` is an analytics Session (``with db:`` = one write)."""

    def __init__(self, path=":memory:"):
        self.store = OptionsStore(path)
        self.db = Session(self.store)
        self.contracts, self.run_id = {}, 0
        with self.db:
            for con_id, local, last in FUTURES:
                self.db.execute(
                    "INSERT INTO futures_contracts(con_id,symbol,local_symbol,exchange,currency,"
                    "last_trade_date,multiplier,trading_class,first_seen_at,last_seen_at) "
                    "VALUES (?,'CL',?,'NYMEX','USD',?,1000,'CL','t','t')",
                    (con_id, local, last),
                )
        self.z_lo = self.expiry(Z6, "LO", "20261117", [90.0, 100.0, 110.0])
        self.z_weekly = self.expiry(Z6, "LO1", "20261106", [100.0])
        self.f_lo = self.expiry(F7, "LO", "20261216", [80.0])
        self.x_lo = self.expiry(X6, "LO", "20261020", [95.0])

    def expiry(self, future, trading_class, expiry, strikes):
        with self.db:
            expiry_id = self.db.execute(
                "INSERT INTO option_expiries(underlying_con_id,trading_class,expiry,exchange,multiplier,first_seen_at,"
                "last_seen_at) VALUES (?,?,?,'NYMEX',1000,'t','t') RETURNING id",
                (future, trading_class, expiry),
            ).fetchone()[0]
            for strike in strikes:
                for right in "CP":
                    self.contracts[(expiry_id, strike, right)] = self.db.execute(
                        "INSERT INTO option_contracts(con_id,underlying_con_id,expiry_id,symbol,local_symbol,"
                        'trading_class,exchange,currency,expiry,strike,"right",multiplier,first_seen_at,last_seen_at) '
                        "VALUES (?,?,?,'CL',?,?,'NYMEX','USD',?,?,?,1000,'t','t') RETURNING id",
                        (
                            100_000 * expiry_id + int(strike * 10) * 2 + (right == "P"),
                            future,
                            expiry_id,
                            f"{trading_class} {right}{strike}",
                            trading_class,
                            expiry,
                            strike,
                            right,
                        ),
                    ).fetchone()[0]
        return expiry_id

    def run(self, trading_date, rows, time="19:00:00", spec=None):
        """rows: {(expiry_id, strike, right): (gamma, oi, delta, F)}."""
        at = f"{trading_date}T{time}.000Z"
        config = '{"spec": %s}' % (spec or "{}")
        with self.db:
            # The id comes from the table's sequence (later inserts without an id must not collide).
            self.run_id = self.db.execute(
                "INSERT INTO option_snapshot_runs(symbol,exchange,started_at,finished_at,trading_date,"
                "status,config) VALUES ('CL','NYMEX',?,?,?,'ok',?) RETURNING id",
                (at, at, trading_date, config),
            ).fetchone()[0]
            for (expiry_id, strike, right), (gamma, oi, delta, price) in rows.items():
                future = self.db.execute(
                    "SELECT underlying_con_id FROM option_expiries WHERE id=?",
                    (expiry_id,),
                ).fetchone()[0]
                self.db.execute(
                    "INSERT INTO option_observations(run_id,option_contract_id,captured_at,trading_date,"
                    "underlying_con_id,underlying_price,status,open_interest,model_gamma,model_delta,model_iv) "
                    "VALUES (?,?,?,?,?,?,'partial',?,?,?,0.4)",
                    (
                        self.run_id,
                        self.contracts[(expiry_id, strike, right)],
                        at,
                        trading_date,
                        future,
                        price,
                        oi,
                        gamma,
                        delta,
                    ),
                )
        return self.run_id

    def analytics(self):
        return OptionsAnalytics(self.db, AnalyticsSettings())


def chain(fx):
    """Snapshot of 2026-10-12. CLZ6 at F=100, CLF7 at F=80. (gamma, OI, delta, F)"""
    return {
        (fx.z_lo, 90.0, "C"): (0.01, 100.0, 0.9, 100.0),  # gross   100,000
        (fx.z_lo, 90.0, "P"): (0.01, 300.0, -0.1, 100.0),  # gross   300,000
        (fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0),  # gross 2,000,000
        (fx.z_lo, 100.0, "P"): (0.04, 400.0, -0.5, 100.0),  # gross 1,600,000
        (fx.z_lo, 110.0, "C"): (0.01, 200.0, 0.1, 100.0),  # gross   200,000
        (fx.z_lo, 110.0, "P"): (
            None,
            50.0,
            -0.9,
            100.0,
        ),  # NULL gamma -> NULL gross, delta still counts
        (fx.z_weekly, 100.0, "C"): (0.06, 100.0, 0.5, 100.0),  # gross 600,000
        (fx.z_weekly, 100.0, "P"): (0.06, 0.0, -0.5, 100.0),  # OI = 0 -> real 0
        (fx.f_lo, 80.0, "C"): (
            0.05,
            200.0,
            0.5,
            80.0,
        ),  # gross 0.05*200*64,000 = 640,000
        (fx.f_lo, 80.0, "P"): (0.05, None, -0.5, 80.0),  # NULL OI -> NULL
    }


class ExpiryCutoffTests(unittest.TestCase):
    """An expiry captured at/after its 14:30 ET cut-off holds dead options: never usable gamma."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.db.close)

    def snapshot_expiries(self, time):
        rows = dict(chain(self.fx))
        rows[(self.fx.x_lo, 95.0, "C")] = (
            0.02,
            100.0,
            0.5,
            95.0,
        )  # CLX6 LO expires 2026-10-20 14:30 EDT
        run = self.fx.run("2026-10-20", rows, time=time)
        a = self.fx.analytics()
        profile = a.gamma_profile("CL", run_id=run, scope="any")
        expiries = {
            e["option_expiry"] for f in profile["futures"] for e in f["expiries"]
        }
        return expiries, a.gamma_missing_expiries("CL", run, ["CLX6"])

    def test_before_cutoff_counts(self):
        expiries, _ = self.snapshot_expiries("18:29:00")  # 14:29 EDT
        self.assertIn("20261020", expiries)

    def test_after_cutoff_is_excluded_and_not_reported_missing(self):
        expiries, missing = self.snapshot_expiries("18:30:00")  # 14:30 EDT
        self.assertNotIn("20261020", expiries)
        self.assertEqual(missing, [])


class FormulaTests(unittest.TestCase):
    """Γ=0.05, OI=200, mult=1000, F=80 (F != 100 so F and F² cannot be confused)."""

    def test_gamma_oi(self):
        self.assertAlmostEqual(
            f.gamma_oi(0.05, 200.0), 10.0
        )  # 10 futures of delta per +$1
        self.assertAlmostEqual(f.abs_gamma_oi(-0.05, 200.0), 10.0)
        self.assertAlmostEqual(
            f.gamma_oi(-0.05, 200.0), -10.0
        )  # raw sign is never altered

    def test_delta_change_per_price_unit(self):
        self.assertAlmostEqual(
            f.delta_change_1usd_bbl(0.05, 200.0, 1000.0), 10_000.0
        )  # barrels
        self.assertAlmostEqual(
            f.delta_notional_change_1usd(0.05, 200.0, 1000.0, 80.0), 800_000.0
        )  # USD

    def test_multiplier_applied_exactly_once(self):
        one = f.gamma_notional_1pct(0.05, 200.0, 1.0, 80.0)
        thousand = f.gamma_notional_1pct(0.05, 200.0, 1000.0, 80.0)
        self.assertAlmostEqual(one, 640.0)  # 0.05*200*6400*0.01
        self.assertAlmostEqual(thousand / one, 1000.0)
        row = g.measure(
            dict(
                strike=80.0,
                right="C",
                gamma=0.05,
                delta=0.5,
                open_interest=200.0,
                multiplier=1000.0,
                future_price=80.0,
            )
        )
        self.assertAlmostEqual(row["gross_gamma_exposure"], 640_000.0)
        self.assertAlmostEqual(
            row["delta_notional"], 8_000_000.0
        )  # 0.5*200*1000*80, not x1000 again

    def test_gamma_notional_1pct(self):
        # 0.05 * 200 * 1000 * 80^2 * 0.01 = 640,000 USD of delta notional per 1% move
        self.assertAlmostEqual(
            f.gamma_notional_1pct(0.05, 200.0, 1000.0, 80.0), 640_000.0
        )
        # = delta change per $1 (in USD notional) x the 1% move in $ (0.8)
        self.assertAlmostEqual(
            f.gamma_notional_1pct(0.05, 200.0, 1000.0, 80.0),
            f.delta_notional_change_1usd(0.05, 200.0, 1000.0, 80.0) * 0.8,
        )

    def test_gamma_curvature_pnl_1pct(self):
        # 0.5 * 0.05 * 200 * 1000 * (0.01*80)^2 = 0.5 * 10,000 * 0.64 = 3,200 USD
        self.assertAlmostEqual(
            f.gamma_curvature_pnl_1pct(0.05, 200.0, 1000.0, 80.0), 3_200.0
        )
        self.assertAlmostEqual(
            f.gamma_curvature_pnl_1pct(0.05, 200.0, 1000.0, 80.0),
            0.5 * 0.01 * f.gamma_notional_1pct(0.05, 200.0, 1000.0, 80.0),
        )
        self.assertIsNone(f.gamma_curvature_pnl_1pct(0.05, 200.0, 1000.0, None))

    def test_gross_is_absolute(self):
        self.assertAlmostEqual(
            f.gross_gamma_exposure(-0.05, 200.0, 1000.0, 80.0), 640_000.0
        )
        self.assertAlmostEqual(
            f.gamma_notional_1pct(-0.05, 200.0, 1000.0, 80.0), -640_000.0
        )

    def test_signed_gex_proxy(self):
        self.assertEqual(f.signed_gex_proxy(640_000.0, "C"), 640_000.0)
        self.assertEqual(f.signed_gex_proxy(640_000.0, "P"), -640_000.0)
        self.assertIsNone(f.signed_gex_proxy(None, "P"))

    def test_delta_exposure(self):
        self.assertAlmostEqual(f.delta_oi(0.6, 200.0), 120.0)
        self.assertAlmostEqual(f.delta_notional(0.6, 200.0, 1000.0, 80.0), 9_600_000.0)
        self.assertAlmostEqual(
            f.delta_notional(-0.4, 100.0, 1000.0, 80.0), -3_200_000.0
        )

    def test_null_gamma(self):
        row = g.measure(
            dict(
                strike=80.0,
                right="C",
                gamma=None,
                delta=0.5,
                open_interest=200.0,
                multiplier=1000.0,
                future_price=80.0,
            )
        )
        self.assertIsNone(row["raw_gamma"])
        for key in (
            "gamma_oi",
            "abs_gamma_oi",
            "delta_change_1usd_bbl",
            "gamma_notional_1pct",
            "gamma_curvature_pnl_1pct",
            "gross_gamma_exposure",
            "signed_gex_proxy",
        ):
            self.assertIsNone(row[key], key)  # never 0
        self.assertAlmostEqual(row["delta_oi"], 100.0)

    def test_null_and_zero_oi(self):
        self.assertIsNone(f.gamma_oi(0.05, None))
        self.assertIsNone(f.gross_gamma_exposure(0.05, None, 1000.0, 80.0))
        self.assertEqual(f.gamma_oi(0.05, 0.0), 0.0)
        self.assertEqual(f.gross_gamma_exposure(0.05, 0.0, 1000.0, 80.0), 0.0)
        self.assertIsNone(f.gross_gamma_exposure(0.05, 200.0, None, 80.0))

    def test_sql_twins_match_python(self):
        db = Session(OptionsStore(":memory:"))
        self.addCleanup(db.close)
        row = db.execute(
            f"SELECT {f.gross_gamma_exposure_sql('o', '1000.0')} AS gross, {f.gamma_notional_1pct_sql('o', '1000.0')} "
            f"AS notional, {f.signed_gex_proxy_sql('o', 'o', '1000.0')} AS signed FROM (SELECT -0.05 AS model_gamma, "
            f"NULL AS bid_gamma, NULL AS ask_gamma, 200.0 AS open_interest, 80.0 AS underlying_price, 'P' AS \"right\") o"
        ).fetchone()
        self.assertAlmostEqual(
            row["gross"], f.gross_gamma_exposure(-0.05, 200.0, 1000.0, 80.0)
        )
        self.assertAlmostEqual(
            row["notional"], f.gamma_notional_1pct(-0.05, 200.0, 1000.0, 80.0)
        )
        self.assertAlmostEqual(row["signed"], -640_000.0)


class ScenarioTests(unittest.TestCase):
    rows = [
        g.measure(
            dict(
                strike=100.0,
                right=r,
                gamma=0.04,
                delta=d,
                open_interest=oi,
                multiplier=1000.0,
                future_price=100.0,
            )
        )
        for r, oi, d in (("C", 500.0, 0.5), ("P", 400.0, -0.5))
    ]

    def scenario(self, name):
        return g.totals(self.rows)["scenarios"][name]

    def test_scenario_a_matches_signed_proxy(self):
        a = self.scenario("calls_positive_puts_negative")
        self.assertEqual(
            (a["calls"], a["puts"], a["total"]), (2_000_000.0, -1_600_000.0, 400_000.0)
        )
        self.assertAlmostEqual(a["total"], g.totals(self.rows)["signed_gex_proxy"])

    def test_scenario_b_dealers_short_all(self):
        b = self.scenario("dealers_short_all")
        self.assertEqual(
            (b["calls"], b["puts"], b["total"]),
            (-2_000_000.0, -1_600_000.0, -3_600_000.0),
        )

    def test_scenario_c_dealers_long_all(self):
        self.assertEqual(self.scenario("dealers_long_all")["total"], 3_600_000.0)

    def test_custom_scenario_unknown_weight_excluded(self):
        half_calls = g.Scenario(
            "half_calls",
            "test",
            "dealers long half of call OI, puts unknown",
            lambda r: 0.5 if r["right"] == "C" else None,
            basis="inferred",
        )
        s = g.totals(self.rows, [half_calls])["scenarios"]["half_calls"]
        self.assertEqual((s["total"], s["puts"], s["count"]), (1_000_000.0, None, 1))


class ConcentrationTests(unittest.TestCase):
    """F=100, cluster width 2% of F. gross: 95:10P 99:30P 100:20C+20P 101:35C 105:50C 110:5C (total 170)."""

    def strikes(self):
        split = {
            95.0: (0, 10),
            99.0: (0, 30),
            100.0: (20, 20),
            101.0: (35, 0),
            105.0: (50, 0),
            110.0: (5, 0),
        }
        return [
            dict(
                strike=k,
                distance_pct=f.moneyness_pct(k, 100.0),
                call_gross_gamma_exposure=c,
                put_gross_gamma_exposure=p,
                gross_gamma_exposure=c + p,
            )
            for k, (c, p) in split.items()
        ]

    def test_walls(self):
        c = g.concentration(self.strikes(), 100.0, 170.0)
        self.assertEqual(c["largest_gross_gamma_strike"], 105.0)  # one bar of 50
        self.assertEqual(c["largest_call_gamma_strike"], 105.0)
        self.assertEqual(c["largest_put_gamma_strike"], 99.0)
        self.assertEqual(c["call_gamma_wall"]["strike"], 105.0)
        self.assertAlmostEqual(
            c["call_gamma_wall"]["share"], 50 / 110
        )  # of call gross (110)
        self.assertEqual(c["put_gamma_wall"]["strike"], 99.0)
        self.assertAlmostEqual(c["put_gamma_wall"]["share"], 30 / 60)
        wall = c["gross_gamma_wall"]
        self.assertEqual(
            (wall["neighbourhood_low"], wall["neighbourhood_high"]), (104.0, 106.0)
        )
        self.assertEqual(
            wall["peak_share_of_neighbourhood"], 1.0
        )  # isolated bar, not a zone

    def test_dominant_cluster_is_not_the_single_largest_bar(self):
        c = g.concentration(self.strikes(), 100.0, 170.0)
        cluster = c["dominant_gamma_cluster"]
        # 99 + 100 + 101 = 30 + 40 + 35 = 105 > the 50 bar at 105
        self.assertEqual(
            (cluster["low"], cluster["high"], cluster["strikes"]), (99.0, 101.0, 3)
        )
        self.assertAlmostEqual(cluster["value"], 105.0)
        self.assertAlmostEqual(cluster["center"], (99 * 30 + 100 * 40 + 101 * 35) / 105)
        self.assertEqual(cluster["peak_strike"], 100.0)
        self.assertAlmostEqual(cluster["share"], 105 / 170)
        self.assertEqual(
            [x["low"] for x in c["clusters"]], [99.0, 105.0, 95.0]
        )  # non-overlapping, greedy

    def test_sliding_window_matches_brute_force(self):
        def brute(strikes, width):
            remaining, out = [s for s in strikes if s["gross_gamma_exposure"]], []
            while remaining and len(out) < 3:
                best = None
                for i, start in enumerate(remaining):
                    window = [
                        s
                        for s in remaining[i:]
                        if s["strike"] - start["strike"] <= width
                    ]
                    value = sum(s["gross_gamma_exposure"] for s in window)
                    if best is None or value > best[0]:
                        best = (value, window)
                out.append((best[1][0]["strike"], best[1][-1]["strike"], best[0]))
                used = {s["strike"] for s in best[1]}
                remaining = [s for s in remaining if s["strike"] not in used]
            return out

        rng = random.Random(7)
        for _ in range(200):
            ks = sorted(rng.sample(range(500, 1500), rng.randint(1, 40)))
            strikes = [
                dict(
                    strike=k / 10,
                    distance_pct=0.0,
                    gross_gamma_exposure=float(rng.choice([0, rng.randint(1, 99)])),
                )
                for k in ks
            ]
            got = [
                (c["low"], c["high"], c["value"])
                for c in g.clusters(strikes, 100.0, 1.0)
            ]
            self.assertEqual(got, brute(strikes, 2.0))

    def test_top_strikes(self):
        c = g.concentration(self.strikes(), 100.0, 170.0)
        self.assertEqual(
            [t["strike"] for t in c["top_strikes"]], [105.0, 100.0, 101.0, 99.0, 95.0]
        )
        self.assertAlmostEqual(c["top_strikes_share"], 165 / 170)

    def test_ties_go_to_lower_strike_and_zero_never_wins(self):
        rows = [
            dict(
                strike=k,
                distance_pct=0.0,
                gross_gamma_exposure=v,
                call_gross_gamma_exposure=v,
                put_gross_gamma_exposure=0.0,
            )
            for k, v in ((99.0, 7.0), (101.0, 7.0))
        ]
        c = g.concentration(rows, 100.0, 14.0)
        self.assertEqual(c["largest_gross_gamma_strike"], 99.0)
        self.assertIsNone(c["put_gamma_wall"])

    def test_distance_bands(self):
        rows = [
            dict(
                gross_gamma_exposure=v,
                distance_pct=f.moneyness_pct(k, 100.0),
                moneyness=k / 100.0,
            )
            for k, v in (
                (90.0, 400_000.0),
                (100.0, 3_600_000.0),
                (110.0, 200_000.0),
                (115.0, 100_000.0),
            )
        ]
        d = g.distance_stats(rows)  # total 4.3M; exactly 10% away is NOT beyond 10%
        self.assertAlmostEqual(d["share_within_2pct"], 3.6 / 4.3)
        self.assertAlmostEqual(d["share_within_5pct"], 3.6 / 4.3)
        self.assertAlmostEqual(d["share_beyond_10pct"], 0.1 / 4.3)
        self.assertAlmostEqual(
            d["gamma_weighted_absolute_distance_pct"],
            (0.4 * 10 + 0.2 * 10 + 0.1 * 15) / 4.3,
        )
        self.assertAlmostEqual(
            d["gamma_weighted_distance_pct"], (-0.4 * 10 + 0.2 * 10 + 0.1 * 15) / 4.3
        )


class RankTests(unittest.TestCase):
    futures = [dict(con_id=c, last_trade_date=d) for c, _, d in FUTURES]

    def test_rank_as_of_snapshot(self):
        self.assertEqual(
            g.contract_ranks(self.futures, "2026-10-12"), {X6: 1, Z6: 2, F7: 3}
        )
        self.assertEqual(
            g.contract_ranks(self.futures, "2026-10-20"), {X6: 1, Z6: 2, F7: 3}
        )  # last trade day
        self.assertEqual(g.contract_ranks(self.futures, "2026-10-21"), {Z6: 1, F7: 2})
        self.assertEqual(g.rank_label(1), "front")
        self.assertEqual(g.rank_label(None), "expired")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.db.close)
        self.run = self.fx.run("2026-10-12", chain(self.fx))
        self.a = self.fx.analytics()
        self.p = self.a.gamma_profile("CL")
        self.futures = {x["future"]: x for x in self.p["futures"]}

    def expiry(self, future, option_expiry):
        return next(
            e
            for e in self.futures[future]["expiries"]
            if e["option_expiry"] == option_expiry
        )

    def test_call_put_aggregation(self):
        lo = self.expiry("CLZ6", "20261117")
        self.assertAlmostEqual(
            lo["call_gross_gamma_exposure"], 2_300_000.0
        )  # 100k + 2.0M + 200k
        self.assertAlmostEqual(
            lo["put_gross_gamma_exposure"], 1_900_000.0
        )  # 300k + 1.6M (110P NULL)
        self.assertAlmostEqual(lo["gross_gamma_exposure"], 4_200_000.0)
        self.assertAlmostEqual(lo["signed_gex_proxy"], 400_000.0)
        self.assertEqual(lo["gross_gamma_exposure_count"], 5)
        self.assertAlmostEqual(lo["call_gamma_share"], 2.3 / 4.2)
        self.assertAlmostEqual(lo["put_gamma_share"], 1.9 / 4.2)
        self.assertAlmostEqual(lo["call_put_gamma_ratio"], 2.3 / 1.9)
        self.assertAlmostEqual(
            lo["gamma_oi"],
            0.01 * 100 + 0.01 * 300 + 0.04 * 500 + 0.04 * 400 + 0.01 * 200,
        )
        # delta: calls 90+250+20 = 360, puts -30-200-45 = -275 (110P has delta without gamma)
        self.assertAlmostEqual(lo["call_delta_oi"], 360.0)
        self.assertAlmostEqual(lo["put_delta_oi"], -275.0)
        self.assertAlmostEqual(lo["delta_oi"], 85.0)
        self.assertAlmostEqual(lo["delta_notional"], 85.0 * 1000 * 100)

    def test_strike_profile_and_concentration(self):
        lo = self.expiry("CLZ6", "20261117")
        by_strike = {s["strike"]: s for s in lo["strikes"]}
        self.assertAlmostEqual(by_strike[100.0]["gross_gamma_exposure"], 3_600_000.0)
        self.assertAlmostEqual(
            by_strike[110.0]["gross_gamma_exposure"], 200_000.0
        )  # put NULL, call kept
        self.assertIsNone(by_strike[110.0]["put_gross_gamma_exposure"])
        self.assertEqual(
            (
                lo["largest_gross_gamma_strike"],
                lo["largest_call_gamma_strike"],
                lo["largest_put_gamma_strike"],
            ),
            (100.0, 100.0, 100.0),
        )
        self.assertAlmostEqual(lo["top_strikes_share"], 1.0)
        self.assertAlmostEqual(lo["share_within_2pct"], 3.6 / 4.2)
        self.assertAlmostEqual(lo["share_beyond_10pct"], 0.0)
        self.assertAlmostEqual(lo["gamma_weighted_absolute_distance_pct"], 6.0 / 4.2)

    def test_zero_put_denominator(self):
        weekly = self.expiry("CLZ6", "20261106")
        self.assertEqual(
            weekly["put_gross_gamma_exposure"], 0.0
        )  # OI = 0 is a real zero
        self.assertEqual(weekly["put_gamma_share"], 0.0)
        self.assertIsNone(weekly["call_put_gamma_ratio"])  # x / 0 -> NULL

    def test_null_oi_side_is_null_not_zero(self):
        f7 = self.expiry("CLF7", "20261216")
        self.assertIsNone(f7["put_gross_gamma_exposure"])
        self.assertEqual(f7["put_gross_gamma_exposure_count"], 0)
        self.assertAlmostEqual(f7["gross_gamma_exposure"], 640_000.0)
        self.assertIsNone(f7["put_gamma_share"])

    def test_expiry_aggregation(self):
        z6 = self.futures["CLZ6"]
        self.assertEqual(
            [e["option_expiry"] for e in z6["expiries"]], ["20261106", "20261117"]
        )
        self.assertAlmostEqual(
            z6["all_expiries"]["gross_gamma_exposure"], 4_800_000.0
        )  # 4.2M + 0.6M
        self.assertAlmostEqual(z6["all_expiries"]["signed_gex_proxy"], 1_000_000.0)
        strikes = {s["strike"]: s for s in z6["all_expiries"]["strikes"]}
        self.assertAlmostEqual(
            strikes[100.0]["gross_gamma_exposure"], 4_200_000.0
        )  # 3.6M LO + 0.6M LO1

    def test_futures_aggregation_keeps_components(self):
        self.assertEqual(
            [x["future"] for x in self.p["futures"]], ["CLZ6", "CLF7"]
        )  # rank order, no CLX6 data
        total = self.p["total"]
        self.assertAlmostEqual(total["gross_gamma_exposure"], 5_440_000.0)
        self.assertAlmostEqual(total["call_gross_gamma_exposure"], 3_540_000.0)
        self.assertAlmostEqual(total["put_gross_gamma_exposure"], 1_900_000.0)
        self.assertAlmostEqual(total["signed_gex_proxy"], 1_640_000.0)
        self.assertNotIn(
            "strikes", total
        )  # strikes of different futures share no price axis
        components = {c["future"]: c for c in total["components"]}
        self.assertAlmostEqual(components["CLZ6"]["gross_gamma_exposure"], 4_800_000.0)
        self.assertAlmostEqual(components["CLF7"]["gross_gamma_exposure"], 640_000.0)
        self.assertAlmostEqual(components["CLF7"]["share_of_gross"], 640 / 5440)
        self.assertAlmostEqual(
            sum(c["gross_gamma_exposure"] for c in components.values()),
            total["gross_gamma_exposure"],
        )
        scenarios = total["scenarios"]
        self.assertAlmostEqual(
            scenarios["calls_positive_puts_negative"]["total"], 1_640_000.0
        )
        self.assertAlmostEqual(scenarios["dealers_short_all"]["total"], -5_440_000.0)
        self.assertAlmostEqual(scenarios["dealers_long_all"]["total"], 5_440_000.0)

    def test_contract_rows(self):
        p = self.a.gamma_profile(
            "CL", futures=["CLZ6"], expiries=["20261117"], with_contracts=True
        )
        lo = p["futures"][0]["expiries"][0]
        self.assertEqual(lo["contracts"], 6)  # the count stays a count
        rows = {(r["strike"], r["right"]): r for r in lo["option_rows"]}
        put_110 = rows[(110.0, "P")]
        self.assertIsNone(put_110["raw_gamma"])
        self.assertIsNone(put_110["gamma_source"])
        self.assertIsNone(put_110["gross_gamma_exposure"])
        self.assertAlmostEqual(put_110["delta_oi"], -45.0)
        put_100 = rows[(100.0, "P")]
        self.assertEqual(
            (put_100["raw_gamma"], put_100["gamma_source"]), (0.04, "model")
        )
        self.assertAlmostEqual(put_100["gamma_notional_1pct"], 1_600_000.0)
        self.assertAlmostEqual(
            put_100["gamma_curvature_pnl_1pct"], 8_000.0
        )  # 0.5 * 0.04*400*1000 * 1^2
        self.assertAlmostEqual(put_100["delta_change_1usd_bbl"], 16_000.0)
        self.assertEqual(
            put_100["dealer_gamma"],
            {
                "calls_positive_puts_negative": -1_600_000.0,
                "dealers_short_all": -1_600_000.0,
                "dealers_long_all": 1_600_000.0,
            },
        )
        self.assertNotIn(
            "option_rows", self.expiry("CLZ6", "20261117")
        )  # off by default

    def test_total_has_no_single_future_price(self):
        self.assertIsNone(
            self.p["total"]["future_price"]
        )  # CLZ6 at 100 and CLF7 at 80 share no axis
        self.assertEqual(self.futures["CLZ6"]["all_expiries"]["future_price"], 100.0)
        with self.assertRaises(ValueError):
            g.summarize(
                [
                    g.measure(dict(r, future_con_id=c))
                    for c, r in (
                        (Z6, dict(strike=1.0, right="C", future_price=1.0)),
                        (F7, dict(strike=1.0, right="C")),
                    )
                ]
            )

    def test_history_rejects_contradictory_arguments(self):
        with self.assertRaises(ValueError):
            self.a.gamma_history("CL", level="future", future="CLZ6", expiry="20261117")
        with self.assertRaises(ValueError):
            self.a.gamma_history("CL", level="future", future="CLZ6", rank=1)

    def test_rank_in_profile(self):
        self.assertEqual(
            self.futures["CLZ6"]["contract_rank_at_snapshot"], 2
        )  # CLX6 still trades
        self.assertEqual(self.futures["CLZ6"]["actual_contract"], "CLZ6")
        self.assertEqual(self.futures["CLF7"]["contract_rank_label"], "third")

    def test_selection(self):
        p = self.a.gamma_profile("CL", ranks=[3])
        self.assertEqual([x["future"] for x in p["futures"]], ["CLF7"])
        p = self.a.gamma_profile("CL", futures=["CLZ6"], expiries=["20261117"])
        self.assertAlmostEqual(p["total"]["gross_gamma_exposure"], 4_200_000.0)
        p = self.a.gamma_profile(
            "CL", trading_classes=["LO1"], scenarios=["dealers_short_all"]
        )
        self.assertEqual(list(p["total"]["scenarios"]), ["dealers_short_all"])
        with self.assertRaises(ValueError):
            self.a.gamma_profile("CL", scenarios=["dealer_gex"])

    def test_metadata_never_claims_dealer_gamma(self):
        self.assertIn("PROXY", self.p["definitions"]["signed_gex_proxy"])
        self.assertTrue(all(s["hypothetical"] for s in self.p["scenarios"]))
        self.assertNotIn("dealer_gex", str(self.p["total"]))

    def test_no_data_and_scope(self):
        fx = Fixture()
        self.addCleanup(fx.db.close)
        fx.run("2026-10-12", chain(fx), spec='{"option_trading_classes": ["LO"]}')
        a = fx.analytics()
        self.assertEqual(
            a.gamma_profile("CL")["status"], "no_data"
        )  # only a narrowed run
        self.assertEqual(a.gamma_profile("CL", scope="any")["status"], "ok")

    def test_snapshot_rows_filters(self):
        # (The SQLite EXPLAIN QUERY PLAN index assertions do not apply to DuckDB.)
        sql_rows = gamma_store.snapshot_rows(self.fx.db, self.run, "CL")
        self.assertEqual(len(sql_rows), 10)
        narrowed = gamma_store.snapshot_rows(
            self.fx.db, self.run, "CL", futures=[Z6], trading_classes=["LO"]
        )
        self.assertTrue(narrowed)
        self.assertEqual(
            {(r["future_con_id"], r["trading_class"]) for r in narrowed}, {(Z6, "LO")}
        )


class HistoryTests(unittest.TestCase):
    """Two snapshots: 2026-10-12 (CLX6 front, CLZ6 second) and 2026-10-21 (after CLX6 expired)."""

    def setUp(self):
        self.fx = Fixture()
        self.addCleanup(self.fx.db.close)
        first = chain(self.fx)
        first[(self.fx.x_lo, 95.0, "C")] = (
            0.02,
            100.0,
            0.5,
            95.0,
        )  # CLX6: 0.02*100*1000*95^2*0.01
        self.r1 = self.fx.run("2026-10-12", first)
        self.r2 = self.fx.run("2026-10-21", chain(self.fx))
        self.a = self.fx.analytics()

    def test_as_of_never_reads_a_run_still_being_captured(self):
        late = self.fx.run(
            "2026-10-22", chain(self.fx)
        )  # CLZ6 rows at 19:00, CLF7 rows at 19:20
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_observations SET captured_at = '2026-10-22T19:20:00.000Z' WHERE run_id = ? "
                "AND underlying_con_id = ?",
                (late, F7),
            )
        a = self.fx.analytics()
        p = a.gamma_profile("CL", as_of="2026-10-22T19:10:00Z")
        self.assertEqual(p["snapshot"]["run_id"], self.r2)  # not the half-captured run
        self.assertEqual(
            a.gamma_profile("CL", as_of="2026-10-22T19:30:00Z")["snapshot"]["run_id"],
            late,
        )

    def test_rank_series_rolls_without_rewriting_history(self):
        front = self.a.gamma_history("CL", level="future", rank=1)["points"]
        self.assertEqual(
            [(p["future_local_symbol"], p["contract_rank"]) for p in front],
            [("CLX6", 1), ("CLZ6", 1)],
        )
        self.assertAlmostEqual(
            front[0]["gross_gamma_exposure"], 0.02 * 100 * 1000 * 95**2 * 0.01
        )
        z6 = self.a.gamma_history("CL", level="future", future="CLZ6")["points"]
        self.assertEqual(
            [p["contract_rank"] for p in z6], [2, 1]
        )  # was second on 10-12, front on 10-21

    def test_cache_reused_and_scenarios_kept(self):
        self.a.gamma_history("CL", level="total")
        count = self.fx.db.execute(
            "SELECT COUNT(*) FROM analytics_runs WHERE module='gamma'"
        ).fetchone()[0]
        total = self.a.gamma_history("CL", level="total")["points"]
        self.assertEqual(
            self.fx.db.execute(
                "SELECT COUNT(*) FROM analytics_runs WHERE module='gamma'"
            ).fetchone()[0],
            count,
        )
        self.assertEqual(count, 2)
        self.assertAlmostEqual(total[1]["gross_gamma_exposure"], 5_440_000.0)
        self.assertAlmostEqual(
            total[1]["scenarios"]["dealers_short_all"]["total"], -5_440_000.0
        )

    def test_expiry_history(self):
        points = self.a.gamma_history(
            "CL", level="expiry", future="CLZ6", expiry="20261117"
        )["points"]
        self.assertEqual([p["snapshot_run_id"] for p in points], [self.r1, self.r2])
        self.assertAlmostEqual(points[0]["gross_gamma_exposure"], 4_200_000.0)
        self.assertEqual(points[0]["call_gamma_wall"]["strike"], 100.0)
        self.assertAlmostEqual(
            points[0]["dominant_cluster_center"],
            points[0]["dominant_gamma_cluster"]["center"],
        )

    def test_recatalogued_run_is_recomputed(self):
        self.a.gamma_history("CL", level="total")
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_catalog_runs SET catalogued_at = '9999-01-01T00:00:00.000Z' "
                "WHERE run_id = ?",
                (self.r1,),
            )
        self.assertEqual(
            gamma_store.cached_runs(
                self.fx.db, [self.r1, self.r2], self.a.gamma_settings()
            ).keys(),
            {self.r2},
        )


if __name__ == "__main__":
    unittest.main()
