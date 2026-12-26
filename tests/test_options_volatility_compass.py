"""IV rank / 25-delta risk-reversal rank compass (options/volatility/compass.py).

Constant-maturity ATM IV and RR25 (sign, shared brackets, quality), session windows, IV rank vs IV
percentile, RR percentile, incomplete windows, point-in-time trails, changes, quadrants, daily sampling
and the published block. No IBKR or network access.
"""

from datetime import date
import json
import math
import unittest

from backend.markets.options.volatility import compass as c
from backend.markets.options.volatility import metrics as m
from backend.markets.pricing.cme_calendar import is_session, previous_session

from tests.test_options_volatility_metrics import PublishedMetricsTests as _Published

T30 = {"days": 30, "min_dte": 7.0, "max_flat_days": 10.0}


def pt(con_id, symbol, dte, atm, quality="good"):
    return dict(
        future_con_id=con_id,
        future_local_symbol=symbol,
        option_trading_class="LO",
        option_expiry=f"2026{con_id:04d}",
        dte=dte,
        atm_volatility=atm,
        future_price=60.0 + con_id,
        quality=quality,
    )


def sk(put, call):
    return dict(put_iv=put, call_iv=call)


def sessions_until(end, count):
    day, out = date.fromisoformat(end), []
    while not is_session(day):
        day = previous_session(day)
    while len(out) < count:
        out.insert(0, day.isoformat())
        day = previous_session(day)
    return out


class ObservationTests(unittest.TestCase):
    def test_rr_sign_is_call_minus_put(self):
        points = [pt(1, "CLZ6", 30.0, 40.0)]
        call_rich = c.tenor_observation(points, {1: sk(38.0, 42.0)}, T30)
        put_rich = c.tenor_observation(points, {1: sk(45.0, 41.0)}, T30)
        self.assertAlmostEqual(call_rich["rr"], 4.0)
        self.assertAlmostEqual(put_rich["rr"], -4.0)

    def test_wings_interpolate_in_total_variance_on_the_same_expiries(self):
        points = [pt(1, "CLZ6", 20.0, 40.0), pt(2, "CLF7", 50.0, 36.0)]
        obs = c.tenor_observation(points, {1: sk(44.0, 41.0), 2: sk(39.0, 38.0)}, T30)

        def cm(v1, v2):
            w = (v1 / 100) ** 2 * 20 + ((v2 / 100) ** 2 * 50 - (v1 / 100) ** 2 * 20) * (
                30 - 20
            ) / (50 - 20)
            return 100 * math.sqrt(w / 30)

        self.assertAlmostEqual(obs["atmIv"], cm(40.0, 36.0))
        self.assertAlmostEqual(obs["putIv"], cm(44.0, 39.0))
        self.assertAlmostEqual(obs["callIv"], cm(41.0, 38.0))
        self.assertAlmostEqual(obs["rr"], cm(41.0, 38.0) - cm(44.0, 39.0))
        self.assertEqual([l["contract"] for l in obs["rrLegs"]], ["CLZ6", "CLF7"])
        self.assertAlmostEqual(sum(l["weight"] for l in obs["rrLegs"]), 1.0)
        self.assertAlmostEqual(obs["rrLegs"][1]["weight"], (30 - 20) / (50 - 20))
        self.assertEqual(obs["quality"], "good")

    def test_30_day_atm_matches_the_published_atm_iv_30d(self):
        points = [
            pt(1, "CLZ6", 6.0, 50.0),
            pt(2, "CLF7", 35.0, 45.0),
            pt(3, "CLG7", 64.0, 42.0),
        ]
        published = m.constant_maturity(
            [(p["dte"], p["atm_volatility"]) for p in points],
            30,
            min_dte=7,
            max_flat_days=10,
        )
        obs = c.tenor_observation(points, {}, T30)
        self.assertAlmostEqual(obs["atmIv"], published["value"])
        self.assertIn(
            "flat_short_end", obs["flags"]
        )  # 6-DTE expiry is excluded under min_dte 7
        self.assertEqual(obs["quality"], "degraded")
        self.assertEqual(
            obs["rrStatus"], "no_eligible_expiry"
        )  # no skew rows: RR unavailable, not zero
        self.assertIsNone(obs["rr"])

    def test_one_sided_skew_expiry_is_excluded_from_both_wings(self):
        points = [
            pt(1, "CLZ6", 20.0, 40.0),
            pt(2, "CLF7", 50.0, 36.0),
            pt(3, "CLG7", 80.0, 34.0),
        ]
        obs = c.tenor_observation(
            points, {1: sk(44.0, None), 2: sk(39.0, 38.0), 3: sk(37.0, 36.0)}, T30
        )
        # CLZ6 has no call wing: RR is not bracketed below 30 days, ATM still is.
        self.assertEqual(obs["rrStatus"], "not_bracketed")
        self.assertIsNone(obs["rr"])
        self.assertEqual(obs["atmStatus"], "ok")

    def test_invalid_and_degraded_inputs(self):
        points = [
            pt(1, "CLZ6", 25.0, 40.0, "invalid"),
            pt(2, "CLF7", 32.0, 36.0, "degraded"),
        ]
        obs = c.tenor_observation(points, {1: sk(44.0, 41.0), 2: sk(39.0, 38.0)}, T30)
        self.assertEqual(
            [l["contract"] for l in obs["rrLegs"]], ["CLF7"]
        )  # invalid expiry never used
        self.assertIn("degraded_input", obs["flags"])
        self.assertEqual(obs["quality"], "degraded")

    def test_short_tenor_from_monthly_curve_is_flagged_wide(self):
        points = [pt(1, "CLZ6", 6.0, 50.0), pt(2, "CLF7", 35.0, 45.0)]
        obs = c.tenor_observation(
            points,
            {1: sk(52.0, 53.0), 2: sk(46.0, 48.0)},
            {"days": 7, "min_dte": 2, "max_flat_days": 3},
        )
        self.assertEqual(obs["rrStatus"], "ok")
        self.assertIn("wide_bracket", obs["flags"])


class WindowTests(unittest.TestCase):
    def test_window_counts_cme_sessions(self):
        end = "2026-11-11"
        start = c.window_start(end, 252)
        self.assertEqual(c.sessions_between(start, end), 252)
        self.assertEqual(c.sessions_between("2026-11-09", "2026-11-11"), 3)
        self.assertEqual(c.sessions_between("2026-11-07", "2026-11-08"), 0)  # weekend

    def test_iv_rank_differs_from_iv_percentile(self):
        days = sessions_until("2026-11-11", 25)
        values = [20.0] * 23 + [
            60.0,
            30.0,
        ]  # one spike, then 30: rank 25 but percentile ~94
        stats = c.window_stats(
            list(zip(days, values)),
            days[-1],
            {"id": "all", "sessions": None, "min_observations": 20},
        )
        self.assertAlmostEqual(stats["rank"], 25.0)
        self.assertAlmostEqual(stats["percentile"], 100 * 23.5 / 25)
        self.assertEqual(stats["status"], "ok")

    def test_insufficient_and_provisional_windows(self):
        days = sessions_until("2026-11-11", 19)
        history = list(zip(days, range(19)))
        w252 = c.window_stats(
            history, days[-1], {"id": "252d", "sessions": 252, "min_observations": 200}
        )
        self.assertEqual(
            (w252["status"], w252["observations"], w252["required"], w252["rank"]),
            ("insufficient_history", 19, 200, None),
        )
        self.assertAlmostEqual(w252["coverage"], 19 / 252)
        days = sessions_until("2026-11-11", 30)
        history = list(zip(days, range(30)))
        all_ = c.window_stats(history, days[-1], c.DEFAULT_WINDOWS[2])
        self.assertEqual(all_["status"], "ok")
        self.assertTrue(all_["provisional"])
        self.assertEqual(all_["sessionsSpanned"], 30)
        self.assertEqual((w252["tier"], all_["tier"]), ("insufficient", "provisional"))

    def test_rank_tiers_follow_accumulating_history(self):
        """The tier changes by itself as daily values accumulate: insufficient -> provisional -> all_history, and
        the 252 / 504-session windows become standard / extended once they reach their minimum sample."""
        w252, w504, all_ = c.DEFAULT_WINDOWS
        days = sessions_until("2027-12-31", 520)
        history = [(d, float(i % 17)) for i, d in enumerate(days)]
        tier = lambda n, w: c.window_stats(history[:n], days[n - 1], w)
        self.assertEqual(
            (tier(19, all_)["tier"], tier(19, all_)["rank"]), ("insufficient", None)
        )
        self.assertEqual(tier(20, all_)["tier"], "provisional")
        self.assertIsNotNone(tier(20, all_)["percentile"])
        self.assertEqual(tier(251, all_)["tier"], "provisional")
        self.assertEqual(tier(252, all_)["tier"], "all_history")
        self.assertEqual(
            (tier(199, w252)["tier"], tier(199, w252)["rank"]), ("insufficient", None)
        )
        self.assertEqual(tier(200, w252)["tier"], "standard")
        self.assertEqual(tier(399, w504)["tier"], "insufficient")
        self.assertEqual(tier(400, w504)["tier"], "extended")
        # No value on the observation date: no rank at all, whatever the history length.
        gap = history[:299] + [(days[299], None)]
        self.assertEqual(c.window_stats(gap, days[299], w252)["tier"], "unavailable")
        # A configured window without an explicit tier is classified by its session count.
        self.assertEqual(c.rank_tier(dict(status="ok"), {"sessions": 126}), "standard")
        self.assertEqual(c.rank_tier(dict(status="ok"), {"sessions": 756}), "extended")

    def test_quadrant_names_are_relative_not_absolute(self):
        """Low RR percentile with a positive RR25: the quadrant says 'relatively more put-skewed', never plain
        'put-skewed', because calls are still richer in absolute terms."""
        days = sessions_until("2026-11-11", 21)
        rr = [
            (d, 6.0 - 0.1 * i) for i, d in enumerate(days)
        ]  # always positive (+6.0 .. +4.0), falling
        point = c.axes(
            [(d, 30.0) for d in days[:-1]] + [(days[-1], 20.0)],
            rr,
            days[-1],
            c.DEFAULT_WINDOWS[2],
        )[2]
        self.assertLess(point["rrPercentile"], 5)
        self.assertGreater(rr[-1][1], 0)
        self.assertIn("relatively more put-skewed", c.QUADRANTS[point["quadrant"]])
        self.assertTrue(all("relatively" in v for v in c.QUADRANTS.values()))

    def test_missing_days_are_gaps_not_filled(self):
        days = sessions_until("2026-11-11", 30)
        history = [
            (d, float(i)) for i, d in enumerate(days) if i % 3
        ]  # every third session missing
        stats = c.window_stats(
            history, days[-1], {"id": "all", "sessions": None, "min_observations": 1}
        )
        self.assertEqual(stats["observations"], 20)
        self.assertLess(stats["coverage"], 1.0)

    def test_flat_history_has_no_rank_but_a_percentile(self):
        days = sessions_until("2026-11-11", 20)
        stats = c.window_stats(
            [(d, 3.0) for d in days],
            days[-1],
            {"id": "all", "sessions": None, "min_observations": 20},
        )
        self.assertEqual(
            (stats["status"], stats["rank"], stats["percentile"]),
            ("flat_history", None, 50.0),
        )

    def test_rr_percentile_ends(self):
        days = sessions_until("2026-11-11", 21)
        low = c.axes(
            [(d, 40.0 + i) for i, d in enumerate(days)],
            [(d, 5.0 - i) for i, d in enumerate(days)],
            days[-1],
            {"id": "all", "sessions": None, "min_observations": 20},
        )[2]
        self.assertLess(
            low["rrPercentile"], 5
        )  # most negative RR of the window -> near 0
        self.assertAlmostEqual(low["ivRank"], 100.0)  # highest IV -> rank 100
        self.assertEqual(low["quadrant"], "top_left")
        self.assertEqual(
            c.QUADRANTS[low["quadrant"]],
            "Expensive volatility / relatively more put-skewed",
        )

    def test_quadrant_midline(self):
        self.assertEqual(c.quadrant(50.0, 49.9), "top_left")
        self.assertEqual(c.quadrant(49.9, 50.0), "bottom_right")
        self.assertIsNone(c.quadrant(None, 10))

    def test_changes_use_sessions_and_report_missing_base(self):
        days = sessions_until("2026-11-11", 6)
        history = [(d, 10.0 + i) for i, d in enumerate(days)]
        one, five = c.change(history, days[-1], 1), c.change(history, days[-1], 5)
        self.assertEqual((one["value"], five["value"]), (1.0, 5.0))
        self.assertEqual(
            c.change(history[:1] + history[2:], days[-1], 4)["status"], "missing_base"
        )


class BuildTests(unittest.TestCase):
    def daily(self, dates):
        return [
            dict(id=i, trading_date=d, as_of=f"{d}T15:00:00Z", snapshot_run_id=i)
            for i, d in enumerate(dates, 1)
        ]

    def test_trail_is_point_in_time(self):
        dates = sessions_until("2026-11-11", 25)
        runs = self.daily(dates)
        ivs = [30.0 + i for i in range(24)] + [
            10.0
        ]  # steadily rising, then a collapse on the last day
        summaries = {
            r["id"]: [pt(1, "CLZ6", 20.0, iv), pt(2, "CLF7", 50.0, iv)]
            for r, iv in zip(runs, ivs)
        }
        skews = {r["id"]: {1: sk(40.0, 42.0), 2: sk(40.0, 42.0)} for r in runs}
        block = c.build(runs, summaries, skews)
        t30 = next(t for t in block["tenors"] if t["days"] == 30)
        trail = {p["date"]: p for p in t30["trails"]["all"]}
        # Day 24 was the maximum of its own window -> rank 100 then, though today's window would place it lower.
        self.assertAlmostEqual(trail[dates[23]]["ivRank"], 100.0)
        self.assertAlmostEqual(trail[dates[-1]]["ivRank"], 0.0)
        self.assertIsNone(
            trail[dates[0]]["ivRank"]
        )  # 1 observation < 20: no point, never invented
        self.assertEqual(len(t30["trails"]["all"]), 25)
        self.assertEqual(t30["latest"]["rrLegs"][0]["contract"], "CLZ6")
        json.dumps(block)

    def test_no_data(self):
        block = c.build([], {}, {})
        self.assertEqual(block["status"], "no_data")
        self.assertTrue(
            all(t["latest"] is None and t["windows"] == [] for t in block["tenors"])
        )


class PublishedCompassTests(unittest.TestCase):
    """The compass block in volatility_cl.json, from stored runs (borrows the metrics fixture, not its tests)."""

    TRADING_DATE = _Published.TRADING_DATE
    setUp, tearDown, add_run, publish = (
        _Published.setUp,
        _Published.tearDown,
        _Published.add_run,
        _Published.publish,
    )

    def test_compass_matches_daily_metrics_and_uses_last_run_per_date(self):
        self.add_run("2026-10-12", [("CLZ6", 25, 40.0), ("CLF7", 55, 38.0)])
        self.add_run(self.TRADING_DATE, [("CLZ6", 24, 45.0), ("CLF7", 54, 41.0)])
        late = self.add_run(
            self.TRADING_DATE, [("CLZ6", 24, 47.0), ("CLF7", 54, 42.0)]
        )  # same date, later run
        metrics = self.publish()["metrics"]
        compass = metrics["compass"]
        t30 = next(t for t in compass["tenors"] if t["days"] == compass["defaultTenor"])
        self.assertEqual(
            [r["date"] for r in t30["series"]], ["2026-10-12", self.TRADING_DATE]
        )  # one per date
        self.assertEqual(t30["series"][-1]["runId"], late)
        by_date = {r["tradingDate"]: r for r in metrics["daily"]}
        for row in t30["series"]:
            self.assertAlmostEqual(row["atmIv"], by_date[row["date"]]["atmIv30d"])
            self.assertLess(
                row["rr"], 0
            )  # fixture smile: vol falls with strike -> puts richer -> negative RR
        windows = {w["id"]: w for w in t30["windows"]}
        self.assertEqual(windows["252d"]["iv"]["status"], "insufficient_history")
        self.assertIsNone(windows["252d"]["current"]["quadrant"])
        json.dumps(compass)

    def test_a_compass_failure_never_hides_the_existing_metrics(self):
        from unittest import mock

        self.add_run(self.TRADING_DATE, [("CLZ6", 24, 45.0), ("CLF7", 54, 41.0)])
        with (
            mock.patch(
                "backend.markets.options.volatility.compass.build",
                side_effect=ValueError("boom"),
            ),
            self.assertLogs("options.volatility"),
        ):
            metrics = self.publish()["metrics"]
        self.assertEqual(
            (metrics["status"], metrics["compass"]["status"]), ("ok", "failed")
        )
        self.assertIsNotNone(metrics["constantMaturity"]["atmIv"]["value"])


del _Published  # imported for its fixture only; its own tests run in their module

if __name__ == "__main__":
    unittest.main()
