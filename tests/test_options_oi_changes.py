"""Option OI change breakdown (options/analytics/oi_changes.py, /api/options/gamma-oi-changes), no IBKR.

Future CLZ6 (test_options_gamma.Fixture): LO 20261117 at 90/100/110, LO1 weekly 20261106 at 100. Runs (19:00Z):
  1  2026-11-04            LO 90/100 C+P, LO1 100 C+P  (LO 110 not collected -> no base later)
  2  2026-11-04 20:00Z     same OI as run 1 (a second snapshot of the same trading date)
  3  2026-11-05            LO: 90C 100->160, 90P 300->120, 100C 500->500, 100P 400->NULL, 110C/P new; LO1 unchanged
  4  2026-11-09            LO as run 3; LO1 absent (expired 2026-11-06 14:30 ET)
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))

from backend.markets.options import api  # noqa: E402
from backend.markets.options.analytics import oi_changes as oc  # noqa: E402
from test_options_gamma import Z6, Fixture  # noqa: E402

DAY3 = "2026-11-05T23:00:00Z"


def build():
    fx = Fixture()
    lo, wk = fx.z_lo, fx.z_weekly
    base = {
        (lo, 90.0, "C"): (0.01, 100.0, 0.9, 100.0),
        (lo, 90.0, "P"): (0.01, 300.0, -0.1, 100.0),
        (lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0),
        (lo, 100.0, "P"): (0.04, 400.0, -0.5, 100.0),
        (wk, 100.0, "C"): (0.06, 70.0, 0.5, 100.0),
        (wk, 100.0, "P"): (0.06, 30.0, -0.5, 100.0),
    }
    fx.run("2026-11-04", base)
    fx.run("2026-11-04", base, time="20:00:00")
    day3 = dict(base)
    day3.update(
        {
            (lo, 90.0, "C"): (0.01, 160.0, 0.9, 100.0),
            (lo, 90.0, "P"): (0.01, 120.0, -0.1, 100.0),
            (lo, 100.0, "P"): (0.04, None, -0.5, 100.0),
            (lo, 110.0, "C"): (0.01, 250.0, 0.1, 100.0),
            (lo, 110.0, "P"): (0.01, 40.0, -0.9, 100.0),
        }
    )
    fx.run("2026-11-05", day3)
    fx.run("2026-11-09", {k: v for k, v in day3.items() if k[0] != wk})
    with fx.db:  # volume: current-session cumulative volume, distinct per run
        fx.db.execute("UPDATE option_observations SET volume = run_id * 10")
    return fx


class OiChangeCase(unittest.TestCase):
    def setUp(self):
        self.fx = build()
        self.a = self.fx.analytics()
        self.addCleanup(self.fx.db.close)

    def call(self, **params):
        return api.handle(
            self.a, "gamma-oi-changes", dict(dict(future="CLZ6", sort="oi"), **params)
        )

    def rows(self, out, key):
        return [(r["strike"], r["right"], r["oi_change"]) for r in out[key]]


class DailyChangeTests(OiChangeCase):
    def test_previous_day_matches_the_same_contract(self):
        out = self.call(as_of=DAY3)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(
            (out["current"]["run_id"], out["comparison"]["snapshot"]["run_id"]), (3, 2)
        )
        self.assertTrue(out["compatibility"]["compatible"])
        self.assertEqual(out["comparison"]["sessions_spanned"], 1)
        self.assertEqual(self.rows(out, "increases"), [(90.0, "C", 60.0)])
        self.assertEqual(self.rows(out, "decreases"), [(90.0, "P", -180.0)])
        up = out["increases"][0]
        self.assertEqual(
            (
                up["oi_base"],
                up["oi_current"],
                up["oi_change_pct"],
                up["option_expiry"],
                up["dte"],
            ),
            (100.0, 160.0, 60.0, "20261117", 12),
        )
        self.assertEqual(
            up["option_con_id"],
            self.fx.db.execute(
                "SELECT con_id FROM option_contracts WHERE expiry_id=? AND strike=90 AND \"right\"='C'",
                (self.fx.z_lo,),
            ).fetchone()[0],
        )
        # the current session's intraday volume and the base snapshot's volume are reported apart
        self.assertEqual((up["volume_current"], up["volume_base"]), (30.0, 20.0))

    def test_totals_keep_unmatched_contracts_apart(self):
        t = self.call(as_of=DAY3)["totals"]
        self.assertEqual(
            (t["call_added"], t["call_removed"], t["put_added"], t["put_removed"]),
            (60.0, 0.0, 0.0, 180.0),
        )
        self.assertEqual((t["added"], t["removed"], t["net"]), (60.0, 180.0, -120.0))
        # 110 C/P had no base: their 290 contracts are not "added"; 100P lost its OI value: excluded, not zero
        self.assertEqual(
            (t["no_base_contracts"], t["no_base_oi"], t["excluded_oi_missing"]),
            (2, 290.0, 1),
        )
        self.assertEqual(
            t["matched"], 5
        )  # LO 90C, 90P, 100C + LO1 100C, 100P (zero change)

    def test_side_and_expiry_filters(self):
        puts = self.call(as_of=DAY3, side="puts")
        self.assertEqual(puts["increases"], [])
        self.assertEqual(self.rows(puts, "decreases"), [(90.0, "P", -180.0)])
        self.assertEqual(self.call(as_of=DAY3, side="calls")["decreases"], [])
        weekly = self.call(as_of=DAY3, expiry="20261106")
        self.assertEqual((weekly["increases"], weekly["decreases"]), ([], []))
        self.assertEqual(weekly["totals"]["matched"], 2)
        # the per-expiry summary always lists every expiry of the contract
        self.assertEqual(
            [e["option_expiry"] for e in weekly["expiries"]], ["20261106", "20261117"]
        )

    def test_net_change_by_strike_per_side(self):
        strikes = {s["strike"]: s for s in self.call(as_of=DAY3)["strikes"]}
        self.assertEqual(sorted(strikes), [90.0, 100.0])  # 110 has no matched contract
        self.assertEqual(
            (strikes[90.0]["call_net"], strikes[90.0]["put_net"]), (60.0, -180.0)
        )
        self.assertEqual(
            (strikes[90.0]["put_added"], strikes[90.0]["put_removed"]), (0.0, 180.0)
        )
        self.assertEqual(
            strikes[100.0]["call_net"], 0.0
        )  # LO 100C + LO1 100C, both unchanged
        self.assertEqual(strikes[100.0]["put_net"], 0.0)
        self.assertEqual(
            strikes[100.0]["put_contracts"], 1
        )  # LO1 100P only; LO 100P has no current OI

    def test_limit(self):
        self.assertEqual(
            len(self.call(as_of=DAY3, limit="1", side="all", sort="oi")["decreases"]), 1
        )


class CompatibilityTests(OiChangeCase):
    def test_same_trading_date_is_refused(self):
        out = self.call(as_of="2026-11-04T21:00:00Z", compare="prior")
        self.assertEqual(out["status"], "incompatible")
        self.assertTrue(out["compatibility"]["same_trading_date"])
        self.assertIn("once per trading day", out["reason"])
        self.assertEqual(
            (out["increases"], out["decreases"], out["strikes"]), ([], [], [])
        )

    def test_no_earlier_trading_date(self):
        out = self.call(as_of="2026-11-04T21:00:00Z")
        self.assertEqual(out["status"], "no_data")
        self.assertIsNone(out["totals"])

    def test_market_data_type_mismatch_is_excluded(self):
        with self.fx.db:
            self.fx.db.execute("UPDATE option_observations SET market_data_type = 1")
            self.fx.db.execute(
                "UPDATE option_observations SET market_data_type = 2 WHERE run_id = 3 AND option_contract_id = ?",
                (self.fx.contracts[(self.fx.z_lo, 90.0, "P")],),
            )
        out = self.call(as_of=DAY3)
        self.assertEqual(out["decreases"], [])
        self.assertEqual(out["totals"]["excluded_source_mismatch"], 1)
        self.assertTrue(
            any("market-data types" in w for w in out["quality"]["warnings"])
        )

    def test_multi_session_change_is_flagged(self):
        out = self.call(compare="2026-11-04")
        self.assertEqual(
            (out["current"]["run_id"], out["comparison"]["sessions_spanned"]), (4, 3)
        )
        self.assertTrue(
            any("spans 3 trading sessions" in w for w in out["quality"]["warnings"])
        )

    def test_parameters(self):
        for params in (
            dict(side="bullish"),
            dict(rank="1", future=None),
            dict(limit="0"),
            dict(unit="usd"),
            dict(sort="dealer"),
        ):
            with self.assertRaises(api.ApiError) as ctx:
                self.call(**params)
            self.assertEqual(ctx.exception.status, 400)


class ExpirationTests(OiChangeCase):
    def test_expired_options_are_not_reductions(self):
        out = self.call(compare="2026-11-05")
        self.assertEqual(out["status"], "ok")
        expiries = {e["option_expiry"]: e for e in out["expiries"]}
        weekly = expiries["20261106"]
        self.assertEqual(
            (weekly["state"], weekly["expired_contracts"], weekly["expired_oi"]),
            ("expired", 2, 100.0),
        )
        self.assertEqual((weekly["removed"], weekly["matched"]), (0.0, 0))
        self.assertNotIn("20261106", {r["option_expiry"] for r in out["decreases"]})
        self.assertEqual(expiries["20261117"]["state"], "live")
        self.assertEqual(out["totals"]["expired_oi"], 100.0)

    def test_negative_change_is_never_labelled_bearish(self):
        text = self.call(as_of=DAY3)["definitions"]["negative_change"]
        self.assertIn("not a bearish signal", text)
        self.assertIn("not customer liquidation", text)


def set_obs(fx, run_id, key, **values):
    with fx.db:
        fx.db.execute(
            f"UPDATE option_observations SET {', '.join(f'{k} = ?' for k in values)} "
            f"WHERE run_id = ? AND option_contract_id = ?",
            (*values.values(), run_id, fx.contracts[key]),
        )


class GammaChangeTests(OiChangeCase):
    """F = 100, multipliers 1000: USD scale = 1000·100²·0.01 = 100,000 per |Γ|·OI; futures scale = 1000/1000 = 1."""

    def by_strike(self, out):
        return {
            (r["strike"], r["right"]): r for r in out["increases"] + out["decreases"]
        }

    def test_oi_only_change_is_all_oi_driven(self):
        out = self.call(as_of=DAY3, sort="gamma")
        rows = self.by_strike(out)
        c90 = rows[(90.0, "C")]  # Γ 0.01 unchanged, OI 100 -> 160
        self.assertEqual(
            (c90["gex_base"], c90["gex_current"], c90["gex_change"]),
            (100_000.0, 160_000.0, 60_000.0),
        )
        self.assertAlmostEqual(c90["gex_change_oi"], 60_000.0)
        self.assertAlmostEqual(c90["gex_change_reprice"], 0.0)
        self.assertEqual(rows[(90.0, "P")]["gex_change"], -180_000.0)
        self.assertEqual(out["units"]["gex"][:3], "USD")

    def test_split_into_oi_driven_and_repricing(self):
        set_obs(self.fx, 3, (self.fx.z_lo, 90.0, "C"), model_gamma=0.02)
        c90 = self.by_strike(self.call(as_of=DAY3, sort="gamma"))[(90.0, "C")]
        # base 100·0.01·1e5, current 160·0.02·1e5; OI part at today's gamma 60·0.02·1e5; the rest is repricing
        self.assertAlmostEqual(c90["gex_change"], 220_000.0)
        self.assertAlmostEqual(c90["gex_change_oi"], 120_000.0)
        self.assertAlmostEqual(c90["gex_change_reprice"], 100_000.0)
        self.assertAlmostEqual(
            c90["gex_change_oi"] + c90["gex_change_reprice"], c90["gex_change"]
        )

    def test_futures_price_move_is_repricing(self):
        set_obs(
            self.fx, 3, (self.fx.z_lo, 100.0, "C"), underlying_price=110.0
        )  # OI 500 unchanged
        out = self.call(as_of=DAY3, sort="gamma")
        c100 = self.by_strike(out)[(100.0, "C")]
        self.assertAlmostEqual(
            c100["gex_change"], 0.04 * 500 * 1000 * (110.0**2 - 100.0**2) * 0.01
        )
        self.assertAlmostEqual(c100["gex_change_oi"], 0.0)
        self.assertEqual(c100["future_price_current"], 110.0)
        # in futures-contract units F does not enter: no change at all
        fut = self.call(as_of=DAY3, sort="gamma", unit="futures_1usd")
        self.assertNotIn((100.0, "C"), self.by_strike(fut))

    def test_futures_equivalent_units(self):
        set_obs(self.fx, 3, (self.fx.z_lo, 90.0, "C"), model_gamma=0.02)
        out = self.call(as_of=DAY3, sort="gamma", unit="futures_1usd")
        c90 = self.by_strike(out)[(90.0, "C")]
        self.assertAlmostEqual(c90["gex_base"], 1.0)  # 100 options · 0.01 · 1000/1000
        self.assertAlmostEqual(c90["gex_current"], 3.2)
        self.assertAlmostEqual(c90["gex_change_oi"], 1.2)
        self.assertAlmostEqual(c90["gex_change_reprice"], 1.0)
        self.assertIn("futures contracts", out["units"]["gex"])
        # a 100-barrel option on a 1000-barrel future is a tenth of a future per unit of gamma
        with self.fx.db:
            self.fx.db.execute("UPDATE option_contracts SET multiplier = 100")
        c90 = self.by_strike(self.call(as_of=DAY3, sort="gamma", unit="futures_1usd"))[
            (90.0, "C")
        ]
        self.assertAlmostEqual(c90["gex_current"], 0.32)

    def test_totals_signed_proxy_and_gross(self):
        t = self.call(as_of=DAY3)["totals"]
        self.assertEqual(
            (t["call_gex_change"], t["put_gex_change"]), (60_000.0, -180_000.0)
        )
        self.assertEqual(t["gross_gex_change"], -120_000.0)
        # signed proxy = calls − puts: the put decrease RAISES the proxy (assumption, not dealer gamma)
        self.assertEqual(t["signed_gex_change"], 240_000.0)
        self.assertEqual(
            t["gross_gex_current"], t["call_gex_current"] + t["put_gex_current"]
        )
        self.assertEqual(
            t["signed_gex_current"], t["call_gex_current"] - t["put_gex_current"]
        )
        self.assertEqual(t["gamma_compared"], 5)
        # new 110 strikes have gamma but no base: reported apart, not as an increase
        self.assertEqual(t["no_base_gex"], 290_000.0)

    def test_gamma_ranking_and_top_ten(self):
        out = self.call(as_of=DAY3, sort="gamma")
        self.assertEqual(
            [(r["strike"], r["right"], r["rank"]) for r in out["increases"]],
            [(90.0, "C", 1)],
        )
        self.assertEqual(
            [(r["strike"], r["right"]) for r in out["decreases"]], [(90.0, "P")]
        )
        self.assertEqual(
            api.handle(self.a, "gamma-oi-changes", dict(future="CLZ6"))["requested"],
            dict(
                future="CLZ6",
                expiry="all",
                side="all",
                compare="previous",
                limit=10,
                unit="usd_1pct",
                sort="gamma",
            ),
        )

    def test_strike_gamma_per_side(self):
        strikes = {s["strike"]: s for s in self.call(as_of=DAY3)["strikes"]}
        s90 = strikes[90.0]
        self.assertEqual(
            (s90["call_gex_base"], s90["call_gex_current"], s90["put_gex_change"]),
            (100_000.0, 160_000.0, -180_000.0),
        )
        self.assertEqual(s90["signed_gex_change"], 240_000.0)
        self.assertAlmostEqual(
            strikes[100.0]["put_gex_current"], 0.06 * 30 * 100_000
        )  # LO1 100P only

    def test_gamma_source_mismatch_keeps_oi_but_not_gamma(self):
        set_obs(
            self.fx,
            3,
            (self.fx.z_lo, 90.0, "P"),
            model_gamma=None,
            bid_gamma=0.01,
            ask_gamma=0.01,
        )
        out = self.call(as_of=DAY3, sort="gamma")
        self.assertEqual(out["decreases"], [])
        self.assertEqual(out["totals"]["gamma_excluded"], {"gamma_source_mismatch": 1})
        self.assertEqual(out["totals"]["put_removed"], 180.0)  # the OI change stays
        self.assertTrue(
            any("gamma source mismatch" in w for w in out["quality"]["warnings"])
        )
        oi = self.call(as_of=DAY3)
        self.assertEqual(
            [
                (r["strike"], r["gamma_status"], r["gex_change"])
                for r in oi["decreases"]
            ],
            [(90.0, "gamma_source_mismatch", None)],
        )

    def test_missing_price_has_no_usd_gamma(self):
        set_obs(self.fx, 2, (self.fx.z_lo, 90.0, "C"), underlying_price=None)
        out = self.call(as_of=DAY3)
        self.assertEqual(out["totals"]["gamma_excluded"], {"price_missing": 1})
        # futures units need no price
        self.assertEqual(
            self.call(as_of=DAY3, unit="futures_1usd")["totals"]["gamma_excluded"], {}
        )

    def test_expired_gamma_is_not_a_decrease(self):
        out = self.call(compare="2026-11-05", sort="gamma")
        self.assertAlmostEqual(
            out["totals"]["expired_gex"], 0.06 * 100 * 100_000
        )  # LO1 100C+P, OI 70+30
        self.assertEqual(out["totals"]["gross_gex_change"], 0.0)
        self.assertEqual(out["decreases"], [])

    def test_same_date_base_has_no_gamma_change(self):
        out = self.call(as_of="2026-11-04T21:00:00Z", compare="prior", sort="gamma")
        self.assertEqual((out["status"], out["totals"]), ("incompatible", None))

    def test_signed_proxy_is_labelled_an_assumption(self):
        out = self.call(as_of=DAY3)
        self.assertIn("ASSUMPTION", out["definitions"]["signed_gex_proxy"])
        self.assertEqual(out["positioning"], "inferred_not_observed")


class CoverageTests(OiChangeCase):
    def setUp(self):
        super().setUp()
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_expiries SET first_seen_at = '2026-10-01T00:00:00Z'"
            )
            self.fx.db.execute(
                "UPDATE option_expiries SET declared_strike_count = 3 WHERE id = ?",
                (self.fx.z_lo,),
            )
        # a weekly first listed on 2026-11-05 and never collected
        self.late = self.fx.expiry(Z6, "LO2", "20261113", [100.0])
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_expiries SET first_seen_at = '2026-11-05T00:00:00Z' WHERE id = ?",
                (self.late,),
            )

    def coverage(self, **params):
        return api.handle(
            self.a, "gamma-oi-coverage", dict(dict(future="CLZ6", days="5"), **params)
        )

    def test_daily_expected_captured_and_missing(self):
        out = self.coverage()
        self.assertEqual(out["status"], "ok")
        days = {d["trading_date"]: d for d in out["days"]}
        self.assertEqual(
            list(days),
            ["2026-11-09", "2026-11-06", "2026-11-05", "2026-11-04", "2026-11-03"],
        )
        nov5 = days["2026-11-05"]
        self.assertEqual((nov5["run_id"], nov5["oi_trading_date"]), (3, "2026-11-04"))
        by = {(e["option_expiry"], e["trading_class"]): e for e in nov5["expiries"]}
        # LO: 3 declared strikes x 2 rights, 100P has no OI value -> captured 5, missing 1 (not zero OI)
        self.assertEqual(
            tuple(
                by[("20261117", "LO")][k] for k in ("expected", "captured", "missing")
            ),
            (6, 5, 1),
        )
        self.assertEqual(by[("20261106", "LO1")]["captured"], 2)
        late = by[("20261113", "LO2")]
        self.assertEqual(
            (late["state"], late["expected"], late["captured"], late["missing"]),
            ("not_collected", 2, 0, 2),
        )
        self.assertEqual(
            (nov5["state"], nov5["collected_expiries"], nov5["expected_expiries"]),
            ("partial", 2, 3),
        )
        self.assertEqual(
            (nov5["expected"], nov5["captured"], nov5["missing"], nov5["coverage"]),
            (10, 7, 3, 0.7),
        )

    def test_latest_run_of_a_date_expired_and_unknown_expiries(self):
        days = {d["trading_date"]: d for d in self.coverage()["days"]}
        nov4 = days["2026-11-04"]
        self.assertEqual(
            nov4["run_id"], 2
        )  # the later of the two 11-04 snapshots, as 'previous' resolves
        self.assertNotIn(
            "LO2", {e["trading_class"] for e in nov4["expiries"]}
        )  # not listed yet
        self.assertEqual(
            {e["trading_class"]: e["missing"] for e in nov4["expiries"]},
            {"LO": 2, "LO1": 0},
        )
        nov9 = days["2026-11-09"]
        self.assertNotIn(
            "LO1", {e["trading_class"] for e in nov9["expiries"]}
        )  # expired 11-06 14:30 ET
        self.assertEqual(days["2026-11-06"]["state"], "no_snapshot")
        self.assertIsNone(days["2026-11-06"]["coverage"])
        self.assertEqual(days["2026-11-06"]["oi_trading_date"], "2026-11-05")

    def test_oi_changes_report_the_oi_sessions(self):
        compat = self.call(as_of=DAY3)["compatibility"]
        self.assertEqual(
            (compat["current_oi_trading_date"], compat["base_oi_trading_date"]),
            ("2026-11-04", "2026-11-03"),
        )


class PureTests(unittest.TestCase):
    def test_gamma_change_decomposition_is_exact(self):
        then = dict(
            gamma=0.03,
            open_interest=200.0,
            multiplier=1000.0,
            future_multiplier=1000.0,
            future_price=70.0,
            gamma_source="model",
            underlying_con_id=1,
        )
        now = dict(
            then, gamma=-0.05, open_interest=150.0, future_price=72.5
        )  # negative noise: |Γ| is used
        status, parts = oc.gamma_change(now, then, "usd_1pct")
        self.assertEqual(status, "ok")
        self.assertAlmostEqual(
            parts["gex_change_oi"] + parts["gex_change_reprice"], parts["gex_change"]
        )
        self.assertAlmostEqual(
            parts["gex_change_oi"], -50 * 0.05 * 1000 * 72.5**2 * 0.01
        )
        self.assertEqual(
            oc.gamma_change(dict(now, gamma=None), then, "usd_1pct"),
            ("gamma_missing", None),
        )
        self.assertEqual(
            oc.gamma_change(dict(now, underlying_con_id=2), then, "usd_1pct"),
            ("spec_mismatch", None),
        )
        self.assertEqual(
            oc.gamma_change(
                dict(now, future_multiplier=None),
                dict(then, future_multiplier=None),
                "futures_1usd",
            ),
            ("spec_missing", None),
        )

    def test_expired_by_uses_the_1430_et_cutoff(self):
        self.assertFalse(oc.expired_by("20261106", "2026-11-06T19:29:00Z"))  # 14:29 EST
        self.assertTrue(oc.expired_by("20261106", "2026-11-06T19:30:00Z"))

    def test_absent_live_contract_is_not_expired(self):
        ref = dict(
            local_symbol="LO P90",
            expiry_id=1,
            option_expiry="20261117",
            trading_class="LO",
            strike=90.0,
            right="P",
            open_interest=10.0,
            volume=1.0,
            market_data_type=1,
        )
        rows = oc.match(
            {},
            {7: ref},
            dict(
                run_id=2, trading_date="2026-11-05", captured_at="2026-11-05T19:00:00Z"
            ),
        )
        self.assertEqual(rows[0]["status"], "not_in_current")
        self.assertIsNone(rows[0]["oi_change"])

    def test_from_zero_has_no_percentage(self):
        mk = lambda oi: dict(
            local_symbol="x",
            expiry_id=1,
            option_expiry="20261117",
            trading_class="LO",
            strike=90.0,
            right="C",
            open_interest=oi,
            volume=None,
            market_data_type=None,
        )
        rows = oc.match(
            {1: mk(50.0)},
            {1: mk(0.0)},
            dict(
                run_id=2, trading_date="2026-11-05", captured_at="2026-11-05T19:00:00Z"
            ),
        )
        self.assertEqual(
            (rows[0]["oi_change"], rows[0]["oi_change_pct"], rows[0]["flag"]),
            (50.0, None, "from_zero"),
        )

    def test_oi_trading_date_is_the_previous_session(self):
        from backend.markets.options.values import oi_trading_date

        self.assertEqual(
            [oi_trading_date(d) for d in ("2026-11-05", "2026-11-09", "2026-11-08")],
            ["2026-11-04", "2026-11-06", "2026-11-06"],
        )

    def test_oi_trading_date_skips_cme_holidays(self):
        from backend.markets.options.values import oi_trading_date

        cases = {
            "2026-11-27": "2026-11-25",  # Friday after Thanksgiving: Thursday never settled
            "2026-12-28": "2026-12-24",  # Monday after Christmas (Friday)
            "2027-01-19": "2027-01-15",  # Tuesday after MLK Day
            "2026-11-26": "2026-11-25",
        }  # a snapshot on the holiday itself
        self.assertEqual({d: oi_trading_date(d) for d in cases}, cases)

    def test_sessions_between_skips_cme_holidays(self):
        from backend.markets.options.gamma_api import _sessions_between

        self.assertEqual(
            _sessions_between("2026-11-25", "2026-11-26"), 0
        )  # Thanksgiving: not a session
        self.assertEqual(_sessions_between("2026-11-25", "2026-11-27"), 1)
        self.assertEqual(
            _sessions_between("2026-11-24", "2026-11-30"), 3
        )  # Wed, Fri, Mon


class HolidayCoverageTests(unittest.TestCase):
    def setUp(self):
        self.fx = build()
        self.addCleanup(self.fx.db.close)
        lo = self.fx.f_lo  # CLF7 LO 20261216: live across Thanksgiving
        self.fx.run("2026-11-25", {(lo, 80.0, "C"): (0.04, 500.0, 0.5, 80.0)})
        self.fx.run("2026-11-27", {(lo, 80.0, "C"): (0.04, 520.0, 0.5, 80.0)})

    def test_holiday_is_labelled_not_a_gap(self):
        out = api.handle(
            self.fx.analytics(), "gamma-oi-coverage", dict(future="CLF7", days="3")
        )
        days = {d["trading_date"]: d for d in out["days"]}
        self.assertEqual(list(days), ["2026-11-27", "2026-11-26", "2026-11-25"])
        holiday = days["2026-11-26"]
        self.assertEqual(
            (
                holiday["state"],
                holiday["holiday"],
                holiday["oi_trading_date"],
                holiday["run_id"],
            ),
            ("holiday", "thanksgiving", None, None),
        )
        self.assertEqual(
            (days["2026-11-27"]["oi_trading_date"], days["2026-11-27"]["holiday"]),
            ("2026-11-25", None),
        )
        self.assertIn("holiday", out["definitions"])

    def test_stored_runs_carry_the_holiday_aware_oi_session(self):
        # Formerly test_migration_015_relabels_stored_sessions: SQLite migration 015 repaired runs that migration 013
        # / the old collector had labelled with the weekday before. The DuckDB options schema
        # (storage/schema/options/capture/0001_capture.sql) has no such data repair because OptionsStore.start_run
        # writes the holiday-aware session directly; this checks the same stored result.
        store = self.fx.store
        ids = {
            day: store.start_run(
                "CL", "NYMEX", f"{day}T19:00:00.000Z", day, {}, "paper", 1
            )
            for day in ("2026-11-25", "2026-11-27")
        }
        with store.read() as con:
            got = dict(
                con.execute(
                    "SELECT trading_date, oi_trading_date FROM option_snapshot_runs WHERE id IN (?, ?)",
                    list(ids.values()),
                ).fetchall()
            )
        self.assertEqual(got, {"2026-11-25": "2026-11-24", "2026-11-27": "2026-11-25"})


if __name__ == "__main__":
    unittest.main()
