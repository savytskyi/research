"""Multi-day gamma / OI heatmap (options/analytics/gamma_snapshot_heatmap.py, /api/options/gamma-snapshot-heatmap) and the snapshot cadence
(options/pipeline.py cadence_windows), no IBKR.

Future CLZ6 (test_options_gamma.Fixture): LO 20261117 at 90/100/110, LO1 weekly 20261106 at 100. At F = 100 one
option's gross exposure is |Γ|·1000·100²·0.01 = |Γ|·100,000 USD per 1% move. Runs (19:00Z unless noted):
  1  2026-11-04            LO 90/100 C+P, LO1 100 C+P
  2  2026-11-04 20:00Z     same OI and gamma as run 1 (second snapshot of the same OI session)
  3  2026-11-05            LO: 90C 100->160, 90P 300->120, 100P OI NULL, 110C/P new; LO1 unchanged
  4  2026-11-09            LO as run 3; LO1 absent (expired 2026-11-06 14:30 ET)
"""

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))

from backend.markets.options import api  # noqa: E402
from backend.markets.options.analytics import gamma_snapshot_heatmap as gsh  # noqa: E402
from backend.markets.options.pipeline import (
    cadence_windows,
    schedule_settings,
    window_instants,
    windows_on,
)  # noqa: E402
from test_options_gamma import F7, Z6, Fixture  # noqa: E402
from test_options_oi_changes import build  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
UNIT = 100_000.0  # USD per 1% move per unit of |Γ|·OI at F = 100


def heatmap(fx, **kw):
    a = fx.analytics()
    return gsh.heatmap(
        fx.db,
        "CL",
        settings=a.gamma_settings(),
        atm_band=a.settings.smile_atm_band,
        **dict(dict(future_con_id=Z6, days=5, range_pct=50), **kw),
    )


def layer(out, name, strike, run_id):
    col = [c["run_id"] for c in out["columns"]].index(run_id)
    return out["layers"][name][out["strikes"].index(strike)][col]


class HeatmapCase(unittest.TestCase):
    def setUp(self):
        self.fx = build()
        self.addCleanup(self.fx.db.close)
        self.out = heatmap(self.fx, end="2026-11-09")
        self.cols = {c["run_id"]: c for c in self.out["columns"]}


class ColumnsAndTotalsTests(HeatmapCase):
    def test_every_snapshot_is_a_column_at_its_capture_time(self):
        self.assertEqual(self.out["status"], "ok")
        self.assertEqual([c["run_id"] for c in self.out["columns"]], [1, 2, 3, 4])
        self.assertEqual(self.cols[2]["first_captured_at"], "2026-11-04T20:00:00.000Z")
        sessions = {s["trading_date"]: s["columns"] for s in self.out["sessions"]}
        self.assertEqual(
            sessions["2026-11-06"], []
        )  # no snapshot: a blank session, nothing invented
        self.assertEqual(sessions["2026-11-04"], [0, 1])

    def test_totals_equal_the_gamma_engine(self):
        a = self.fx.analytics()
        for unit, field in (
            ("usd_1pct", "gross_gamma_exposure"),
            ("futures_1usd", "abs_gamma_oi"),
        ):
            out = heatmap(self.fx, end="2026-11-09", unit=unit)
            for c in out["columns"]:
                ref = a.gamma_profile(
                    "CL", run_id=c["run_id"], futures=["CLZ6"], scenarios=[]
                )["futures"][0]["all_expiries"]
                self.assertAlmostEqual(
                    c["totals"]["gross"], ref[field], delta=abs(ref[field]) * 1e-5
                )
                self.assertAlmostEqual(
                    c["totals"]["call"],
                    ref[f"call_{field}"]
                    if unit == "usd_1pct"
                    else sum(s["call_abs_gamma_oi"] or 0 for s in ref["strikes"]),
                    delta=1e-3 * UNIT,
                )
                self.assertEqual(c["totals"]["call_oi"], ref["call_open_interest"])
                self.assertEqual(c["future_price"], ref["future_price"])

    def test_strike_values_and_signed_proxy(self):
        # run 1, strike 100: LO C 0.04*500 + LO1 C 0.06*70 ; puts LO 0.04*400 + LO1 0.06*30
        self.assertAlmostEqual(layer(self.out, "call", 100.0, 1), (20 + 4.2) * UNIT)
        self.assertAlmostEqual(layer(self.out, "put", 100.0, 1), (16 + 1.8) * UNIT)
        totals = self.cols[1]["totals"]
        self.assertAlmostEqual(
            totals["signed_proxy"], totals["call"] - totals["put"], delta=1
        )

    def test_missing_is_never_zero(self):
        self.assertIsNone(
            layer(self.out, "call", 110.0, 1)
        )  # strike not collected in run 1
        # run 3, strike 100 puts: LO 100P lost its OI (NULL, left out), LO1 100P 30 contracts still counts
        self.assertAlmostEqual(layer(self.out, "put", 100.0, 3), 0.06 * 30 * UNIT)
        self.assertEqual(layer(self.out, "put_oi", 100.0, 3), 30.0)

    def test_expiry_filter_and_mask(self):
        expiries = {
            e["index"]: (e["option_expiry"], e["trading_class"])
            for e in self.out["expiries"]
        }
        mask = layer(self.out, "expiries", 100.0, 1)
        self.assertEqual(
            sorted(expiries[i] for i in expiries if mask >> i & 1),
            [("20261106", "LO1"), ("20261117", "LO")],
        )
        lo = heatmap(self.fx, end="2026-11-09", expiry_id=self.fx.z_lo)
        self.assertAlmostEqual(
            lo["columns"][0]["totals"]["call"], (0.01 * 100 + 0.04 * 500) * UNIT
        )

    def test_strike_range_follows_listed_strikes(self):
        narrow = heatmap(self.fx, end="2026-11-09", range_pct=5)
        self.assertEqual(narrow["strikes"], [100.0])
        self.assertEqual(narrow["strike_range"]["listed_total"], 3)


class OpenInterestTests(HeatmapCase):
    def test_repeated_oi_session_is_not_new(self):
        self.assertEqual(
            [self.cols[r]["oi_new"] for r in (1, 2, 3, 4)], [True, False, True, True]
        )
        self.assertEqual(
            self.cols[2]["oi_trading_date"], self.cols[1]["oi_trading_date"]
        )
        self.assertIsNone(
            self.cols[2]["oi_base"]
        )  # nothing earlier than the 11-03 OI session

    def test_oi_change_against_the_previous_oi_session(self):
        self.assertEqual(self.cols[3]["oi_base"]["run_id"], 2)
        self.assertEqual(layer(self.out, "call_oi_change", 90.0, 3), 60.0)
        self.assertEqual(layer(self.out, "put_oi_change", 90.0, 3), -180.0)
        self.assertIsNone(
            layer(self.out, "call_oi_change", 110.0, 3)
        )  # new contracts have no base
        self.assertEqual(self.cols[3]["no_base_oi"], 290.0)
        # LO 100P has no current OI: excluded; LO1 100P unchanged -> 0, a real zero
        self.assertEqual(layer(self.out, "put_oi_change", 100.0, 3), 0.0)


class ChangeTests(HeatmapCase):
    def test_attribution_is_exact(self):
        c = self.cols[3]["change"]
        self.assertAlmostEqual(c["oi"], (60 * 0.01 - 180 * 0.01) * UNIT)
        self.assertAlmostEqual(c["repricing"], 0.0)
        excluded = c["coverage"]["excluded"]
        self.assertAlmostEqual(
            excluded["missing_base"]["current"], (0.01 * 250 + 0.01 * 40) * UNIT
        )
        self.assertAlmostEqual(
            excluded["open_interest_missing"]["base"], 0.04 * 400 * UNIT
        )
        self.assertAlmostEqual(c["identity_error"], 0.0, delta=1e-3)
        self.assertAlmostEqual(c["total"], c["oi"] + c["repricing"], delta=1)
        self.assertEqual(c["observed"]["current"], self.cols[3]["totals"]["gross"])
        self.assertEqual(c["observed"]["base"], self.cols[2]["totals"]["gross"])
        self.assertIsNone(layer(self.out, "gross_change", 110.0, 3))
        self.assertEqual(layer(self.out, "gross_change", 100.0, 3), 0.0)

    def test_expired_weekly_is_not_a_decrease(self):
        c = self.cols[4]["change"]
        self.assertAlmostEqual(
            c["coverage"]["excluded"]["expired"]["base"], 0.06 * 100 * UNIT
        )
        self.assertEqual((c["oi"], c["total"]), (0.0, 0.0))
        self.assertAlmostEqual(c["identity_error"], 0.0, delta=1e-3)

    def test_partial_strike_preserves_observed_levels_and_compares_only_common_right(
        self,
    ):
        fx = Fixture()
        self.addCleanup(fx.db.close)
        fx.run(
            "2026-11-04",
            {
                (fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0),
                (fx.z_lo, 100.0, "P"): (0.02, 250.0, -0.5, 100.0),
            },
        )
        fx.run("2026-11-05", {(fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0)})
        out = heatmap(fx, end="2026-11-05")
        self.assertIsNone(layer(out, "put", 100.0, 2))
        self.assertEqual(layer(out, "gross_change", 100.0, 2), 0.0)
        change = out["columns"][-1]["change"]
        self.assertEqual(
            change["coverage"],
            {
                "compared": 1,
                "excluded": {
                    "missing_current": {
                        "contracts": 1,
                        "current": None,
                        "base": 5 * UNIT,
                    }
                },
            },
        )
        self.assertGreater(change["observed"]["base"], change["observed"]["current"])

    def test_repricing_and_gamma_change_layer(self):
        fx = Fixture()
        self.addCleanup(fx.db.close)
        fx.run("2026-11-04", {(fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0)})
        fx.run(
            "2026-11-04",
            {(fx.z_lo, 100.0, "C"): (0.05, 500.0, 0.5, 100.0)},
            time="20:00:00",
        )
        out = heatmap(fx, end="2026-11-04")
        c = out["columns"][1]["change"]
        self.assertAlmostEqual(c["repricing"], 500 * 0.01 * UNIT)
        self.assertEqual(c["oi"], 0.0)
        self.assertAlmostEqual(layer(out, "gross_change", 100.0, 2), 500 * 0.01 * UNIT)
        self.assertIsNone(layer(out, "gross_change", 100.0, 1))  # no earlier snapshot

    def test_levels_and_distance_bands(self):
        levels = self.cols[3]["levels"]
        self.assertEqual(levels["largest_call_oi"]["strike"], 100.0)  # 500 + 70
        self.assertEqual(
            levels["largest_put_oi"]["strike"], 90.0
        )  # 120 vs 30 (LO 100P NULL)
        self.assertEqual(levels["largest_gross"]["strike"], 100.0)
        self.assertEqual(levels["largest_gross"]["distance_pct"], 0.0)
        bands = self.cols[3]["distance_bands"]
        self.assertAlmostEqual(
            sum(b["share"] or 0 for b in bands), 1.0, places=5
        )  # shares carry 6 significant digits
        self.assertEqual((bands[0]["low_pct"], bands[0]["high_pct"]), (0, 2))

    def test_implied_move(self):
        m = self.cols[3]["implied_move"]
        self.assertEqual(
            self.cols[3]["implied_move_expiry"],
            dict(option_expiry="20261117", trading_class="LO"),
        )
        years = (
            datetime(2026, 11, 17, 19, 30, tzinfo=timezone.utc)
            - datetime(2026, 11, 5, 19, 0, tzinfo=timezone.utc)
        ).total_seconds() / (365 * 86400)
        self.assertAlmostEqual(m["move"], 100 * 0.4 * math.sqrt(years), places=4)
        self.assertAlmostEqual(m["upper"] - m["lower"], 2 * m["move"], places=3)


class RollTests(unittest.TestCase):
    def test_front_rolls_without_differencing(self):
        fx = build()
        self.addCleanup(fx.db.close)
        fx.run(
            "2026-11-23", {(fx.f_lo, 80.0, "C"): (0.05, 200.0, 0.5, 80.0)}
        )  # CLZ6 expired 2026-11-20
        out = heatmap(fx, future_con_id=None, end="2026-11-23", days=20)
        last = out["columns"][-1]
        self.assertEqual(
            [c["contract"] for c in out["columns"]], ["CLZ6"] * 4 + ["CLF7"]
        )
        self.assertTrue(last["roll"])
        self.assertEqual(
            (last["change"], last["previous"], last["oi_base"]), (None, None, None)
        )
        self.assertIsNone(out["layers"]["gross_change"][out["strikes"].index(80.0)][-1])
        self.assertEqual(last["future_con_id"], F7)

    def test_contract_mode_never_mixes_futures(self):
        fx = build()
        self.addCleanup(fx.db.close)
        fx.run(
            "2026-11-05",
            {(fx.f_lo, 80.0, "C"): (0.05, 200.0, 0.5, 80.0)},
            time="21:00:00",
        )
        out = heatmap(fx, end="2026-11-09")
        self.assertTrue(all(c["contract"] == "CLZ6" for c in out["columns"]))
        self.assertNotIn(80.0, out["strikes"])


class CacheTests(unittest.TestCase):
    def test_cached_once_and_matches(self):
        fx = build()
        self.addCleanup(fx.db.close)
        first = heatmap(fx, end="2026-11-09")
        count = fx.db.execute(
            "SELECT COUNT(*) FROM analytics_runs WHERE module = 'gamma_trace'"
        ).fetchone()[0]
        second = heatmap(fx, end="2026-11-09")
        self.assertEqual(count, 4)
        self.assertEqual(
            fx.db.execute(
                "SELECT COUNT(*) FROM analytics_runs WHERE module = 'gamma_trace'"
            ).fetchone()[0],
            4,
        )
        self.assertEqual(first["layers"], second["layers"])

    def test_no_data(self):
        fx = Fixture()
        self.addCleanup(fx.db.close)
        self.assertEqual(heatmap(fx)["status"], "no_data")


class SessionTests(unittest.TestCase):
    def test_sessions_skip_weekends_and_flag_holidays(self):
        s = gsh.sessions_back("2026-11-27", 2)
        self.assertEqual(
            [(x["trading_date"], x["session"], x["holiday"]) for x in s],
            [
                ("2026-11-25", True, None),
                ("2026-11-26", False, "thanksgiving"),
                ("2026-11-27", True, None),
            ],
        )
        self.assertEqual(
            [x["trading_date"] for x in gsh.sessions_back("2026-11-09", 2)],
            ["2026-11-06", "2026-11-09"],
        )

    def test_oi_session_across_thanksgiving(self):
        fx = Fixture()
        self.addCleanup(fx.db.close)
        lo = fx.f_lo  # CLF7 LO 20261216
        fx.run("2026-11-25", {(lo, 80.0, "C"): (0.04, 500.0, 0.5, 80.0)})
        fx.run("2026-11-27", {(lo, 80.0, "C"): (0.04, 520.0, 0.5, 80.0)})
        fx.run(
            "2026-11-27", {(lo, 80.0, "C"): (0.04, 520.0, 0.5, 80.0)}, time="20:00:00"
        )
        cols = heatmap(fx, future_con_id=F7, end="2026-11-27", days=3)["columns"]
        # Friday's snapshots carry Wednesday's OI (Thursday never settled), new once, then repeated
        self.assertEqual(
            [(c["oi_trading_date"], c["oi_new"]) for c in cols],
            [("2026-11-24", True), ("2026-11-25", True), ("2026-11-25", False)],
        )
        self.assertEqual(cols[1]["oi_base"]["oi_trading_date"], "2026-11-24")


class CadenceTests(unittest.TestCase):
    BASE = dict(
        session_start="08:00",
        session_end="13:30",
        latest_start="14:10",
        window_minutes=45,
    )

    def slots(self, hours):
        return [
            (w["name"], w["start"], w["end"])
            for w in cadence_windows(dict(self.BASE, interval_hours=hours))
        ]

    def test_three_hours_is_open_middle_close(self):
        self.assertEqual(
            self.slots(3),
            [
                ("morning", "08:00", "08:45"),
                ("intraday_1045", "10:45", "11:30"),
                ("post_settlement", "13:30", "14:10"),
            ],
        )

    def test_intervals(self):
        self.assertEqual(
            [s[1] for s in self.slots(2)], ["08:00", "09:50", "11:40", "13:30"]
        )
        self.assertEqual([s[1] for s in self.slots(4)], ["08:00", "13:30"])
        self.assertEqual([s[1] for s in self.slots(6)], ["08:00", "13:30"])
        with self.assertRaises(ValueError):
            cadence_windows(dict(self.BASE, interval_hours=5))

    def test_maintenance_break_is_refused(self):
        with self.assertRaises(ValueError):
            cadence_windows(
                dict(
                    self.BASE,
                    interval_hours=3,
                    session_end="16:30",
                    latest_start="17:30",
                )
            )

    def test_config_and_holidays(self):
        config = json.loads((ROOT / "config/options.json").read_text())
        settings = schedule_settings(config)
        self.assertEqual(settings["cadence"]["interval_hours"], 3)
        self.assertEqual(
            [w["start"] for w in windows_on(settings, "2026-11-09")],
            [
                "2026-11-09T13:00:00.000Z",
                "2026-11-09T15:45:00.000Z",
                "2026-11-09T18:30:00.000Z",
            ],
        )
        self.assertEqual(windows_on(settings, "2026-11-26"), [])  # Thanksgiving
        now = datetime(2026, 11, 26, 16, 0, tzinfo=timezone.utc)
        self.assertFalse(
            any(
                w["start"].date().isoformat() == "2026-11-26"
                for w in window_instants(settings, now)
            )
        )
        disabled = dict(
            config,
            pipeline=dict(
                config["pipeline"],
                cadence=dict(config["pipeline"]["cadence"], enabled=False),
            ),
        )
        self.assertEqual(
            schedule_settings(disabled)["windows"], tuple(config["pipeline"]["windows"])
        )


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.fx = build()
        self.addCleanup(self.fx.db.close)
        self.a = self.fx.analytics()
        self.a.schedule = schedule_settings(
            json.loads((ROOT / "config/options.json").read_text())
        )

    def call(self, **params):
        return api.handle(self.a, "gamma-snapshot-heatmap", params)

    def test_route(self):
        out = self.call(future="CLZ6", end="2026-11-09", range_pct=50)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["schedule"]["interval_hours"], 3)
        self.assertEqual(
            out["columns"][0]["quotes"], []
        )  # no underlying quotes stored: no price line, not a guess
        self.assertIsNone(out["sessions"][-1]["price_range"])  # no daily bar stored
        with self.fx.store.write("ibkr") as ibkr:  # futures bars live in ibkr.duckdb
            ibkr.execute(
                "INSERT INTO futures_daily_bars(con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                "contract_id, delivery_month, expiration_date, high, low, close, first_fetched_at, fetched_at) "
                "VALUES (?, '2026-11-09', 'TRADES', 0, 'CL', 'CLZ6', 'CLZ26', '2026-12', '2026-11-20', 102, 97, 99, 't', 't')",
                (Z6,),
            )
        with self.fx.db:
            self.fx.db.execute(
                "INSERT INTO option_underlying_quotes(run_id, future_con_id, captured_at, bid, ask) "
                "VALUES (4, ?, '2026-11-09T19:00:01.000Z', 99.9, 100.1)",
                (Z6,),
            )
        out = self.call(future="CLZ6", end="2026-11-09", range_pct=50)
        self.assertEqual(
            out["sessions"][-1]["price_range"],
            dict(
                high=102.0,
                low=97.0,
                close=99.0,
                contract="CLZ6",
                source="IBKR daily TRADES bar, full Globex session",
            ),
        )
        self.assertEqual(
            out["columns"][-1]["quotes"], [["2026-11-09T19:00:01.000Z", 100.0]]
        )  # midpoint
        self.assertEqual(
            out["sessions"][-1]["expected_windows"], []
        )  # 2026-11-09 precedes the cadence's 'since'
        self.a.schedule["cadence"]["since"] = "2026-11-01"
        out = self.call(future="CLZ6", end="2026-11-09", range_pct=50)
        self.assertEqual(len(out["sessions"][-1]["expected_windows"]), 3)
        self.assertEqual(out["scenario"]["positioning"], "inferred_not_observed")
        self.assertTrue(
            any("without a full-chain snapshot" in w for w in out["warnings"])
        )
        one = self.call(future="CLZ6", expiry="20261117", end="2026-11-09")
        self.assertEqual(one["option_expiry"]["trading_class"], "LO")

    def test_expected_windows_carry_slot_states(self):
        from datetime import datetime, timezone

        self.a.schedule["cadence"]["since"] = "2026-11-01"
        # 2026-11-09 (Monday, EST) 15:50 UTC: 08:00 window closed without a run, 10:45 window open
        self.a.now = datetime(2026, 11, 9, 15, 50, tzinfo=timezone.utc)
        out = self.call(future="CLZ6", end="2026-11-09", range_pct=50)
        windows = {w["name"]: w for w in out["sessions"][-1]["expected_windows"]}
        self.assertEqual(windows["morning"]["status"], "missed")
        self.assertEqual(
            windows["intraday_1045"]["status"], "open"
        )  # open window: pending, never missed
        self.assertEqual(
            (
                windows["post_settlement"]["status"],
                windows["post_settlement"]["run_id"],
            ),
            ("completed", 4),
        )
        self.a.now = datetime(2026, 11, 9, 14, 0, tzinfo=timezone.utc)
        out = self.call(future="CLZ6", end="2026-11-09", range_pct=50)
        self.assertEqual(
            out["sessions"][-1]["expected_windows"][1]["status"], "upcoming"
        )

    def test_validation(self):
        for params in (
            dict(expiry="20261117"),
            dict(days=3),
            dict(unit="x"),
            dict(range_pct=0),
        ):
            with self.assertRaises(api.ApiError):
                self.call(**params)
        with self.assertRaises(api.ApiError) as error:
            self.call(future="CLQ9")
        self.assertEqual(error.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
