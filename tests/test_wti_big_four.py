"""WTI price vs Big Four inventories (Market Pulse): point-in-time monthly alignment, source dates and the fit."""

from datetime import date, timedelta
import math
import unittest

from backend.analytics.inventory_intel import api, wti_big_four
from backend.analytics.inventory_intel.data import Obs, SeriesData
from tests.test_inventory_intel import CFG


def week(period, kb, released=None):
    """A week ending Friday, released the next Wednesday 10:30 ET (14:30Z in summer, 15:30Z in winter) unless given."""
    return Obs(
        period,
        kb,
        released
        or f"{(date.fromisoformat(period) + timedelta(days=5)).isoformat()}T14:30:00Z",
    )


def series(sid, points):
    return SeriesData(
        key=sid,
        title=sid,
        source="EIA",
        source_series_id=sid,
        frequency="weekly",
        unit="kb",
        points=points,
    )


class AlignmentTests(unittest.TestCase):
    def test_price_on_release_day_sees_that_release_and_the_day_before_does_not(self):
        known = wti_big_four.Known(
            [week("2026-10-09", 1_050_000), week("2026-10-16", 1_047_000)]
        )  # released 14 and 21 Oct
        before = wti_big_four.pair("2026-10-20", 90.0, known)
        same_day = wti_big_four.pair("2026-10-21", 91.0, known)
        self.assertEqual(before["week_ending"], "2026-10-09")
        self.assertEqual(
            same_day["week_ending"], "2026-10-16"
        )  # 10:30 ET release precedes the 14:30 ET settlement
        self.assertEqual(same_day["stocks"], 1.047)
        self.assertEqual(same_day["lag_days"], 5)

    def test_release_after_settlement_is_not_used_that_day(self):
        known = wti_big_four.Known(
            [
                week("2026-10-09", 1_050_000),
                week("2026-10-16", 1_047_000, "2026-10-21T19:00:00Z"),
            ]
        )
        self.assertEqual(
            wti_big_four.pair("2026-10-21", 91.0, known)["week_ending"], "2026-10-09"
        )
        self.assertEqual(
            wti_big_four.pair("2026-10-22", 91.0, known)["week_ending"], "2026-10-16"
        )

    def test_holiday_delayed_release_uses_the_recorded_instant(self):
        known = wti_big_four.Known(
            [
                week("2026-11-20", 1_000_000),
                week("2026-11-27", 1_001_000, "2026-12-03T16:00:00Z"),
            ]
        )
        self.assertEqual(
            wti_big_four.pair("2026-12-02", 60.0, known)["week_ending"], "2026-11-20"
        )
        self.assertEqual(
            wti_big_four.pair("2026-12-03", 60.0, known)["week_ending"], "2026-11-27"
        )

    def test_no_published_week_yet_gives_no_pair(self):
        self.assertIsNone(
            wti_big_four.pair(
                "2026-10-01", 90.0, wti_big_four.Known([week("2026-10-02", 1_000_000)])
            )
        )

    def test_month_uses_its_last_priced_session_and_the_current_month_is_only_the_latest_point(
        self,
    ):
        prices = {
            "2026-08-28": 70.0,
            "2026-08-31": 71.0,
            "2026-09-29": 72.0,
            "2026-09-30": None,
            "2026-10-01": 73.0,
            "2026-10-27": 74.0,
        }
        points = [
            week(f"2026-{m:02d}-{d:02d}", 1_000_000 + m)
            for m, d in ((8, 14), (8, 21), (9, 18), (10, 16))
        ]
        monthly, latest = wti_big_four.observations(prices, points, "2026-08")
        self.assertEqual(
            [(r["month"], r["price_date"], r["price"]) for r in monthly],
            [("2026-08", "2026-08-31", 71.0), ("2026-09", "2026-09-29", 72.0)],
        )  # null 30 Sep skipped
        self.assertEqual(monthly[0]["week_ending"], "2026-08-21")
        self.assertEqual(
            (latest["month"], latest["price_date"], latest["week_ending"]),
            ("2026-10", "2026-10-27", "2026-10-16"),
        )

    def test_months_before_start_are_left_out(self):
        prices = {"2014-12-31": 53.0, "2015-01-30": 48.0, "2015-02-27": 50.0}
        monthly, _ = wti_big_four.observations(
            prices, [week("2014-12-19", 1_000_000)], "2015-01"
        )
        self.assertEqual([r["month"] for r in monthly], ["2015-01"])


def rows(pairs):
    return [
        dict(month=f"2020-{i + 1:02d}", stocks=x, price=p)
        for i, (x, p) in enumerate(pairs)
    ]


class FitTests(unittest.TestCase):
    def test_recovers_an_exact_exponential(self):
        xs = [1.1, 1.2, 1.3, 1.4, 1.5, 1.6]
        model = wti_big_four.fit(rows([(x, math.exp(6 - 1.5 * x)) for x in xs]), 2.5)
        self.assertAlmostEqual(model["a"], 6)
        self.assertAlmostEqual(model["b"], -1.5)
        self.assertAlmostEqual(model["r2"], 1)
        self.assertEqual((model["n"], model["x_min"], model["x_max"]), (6, 1.1, 1.6))
        self.assertAlmostEqual(model["pct_per_100mb"], (math.exp(-0.15) - 1) * 100)
        self.assertAlmostEqual(
            wti_big_four.predict(model, 1.25), math.exp(6 - 1.5 * 1.25)
        )

    def test_non_positive_price_is_listed_not_silently_dropped(self):
        pairs = [(1.1, 80.0), (1.2, 70.0), (1.3, -5.0), (1.4, 55.0), (1.5, 50.0)]
        model = wti_big_four.fit(rows(pairs), 2.5)
        self.assertEqual(model["n"], 4)
        self.assertEqual(
            model["excluded"],
            [
                dict(
                    month="2020-03",
                    price=-5.0,
                    reason="price not positive: no logarithm",
                )
            ],
        )

    def test_outlier_is_flagged_and_kept_in_the_fit(self):
        pairs = [
            (1.0 + i / 20, math.exp(5 - x) * (1 + 0.01 * (-1) ** i))
            for i, x in enumerate(1.0 + j / 20 for j in range(20))
        ]
        pairs[10] = (pairs[10][0], pairs[10][1] / 4)
        model = wti_big_four.fit(rows(pairs), 2.5)
        self.assertEqual(model["n"], 20)
        self.assertEqual([o["month"] for o in model["outliers"]], ["2020-11"])
        self.assertLess(model["outliers"][0]["z"], -2.5)

    def test_too_few_or_constant_stocks_give_no_model(self):
        self.assertIsNone(wti_big_four.fit(rows([(1.0, 50.0), (1.1, 45.0)]), 2.5))
        self.assertIsNone(
            wti_big_four.fit(rows([(1.0, 50.0), (1.0, 45.0), (1.0, 40.0)]), 2.5)
        )


class RealtimeTests(unittest.TestCase):
    def series_rows(self, n=12):
        return rows(
            [
                (
                    1.0 + i / 20,
                    math.exp(5 - 1.2 * (1.0 + i / 20)) * (1 + 0.05 * math.sin(i)),
                )
                for i in range(n)
            ]
        )

    def test_each_month_is_compared_with_the_fit_on_earlier_months_only(self):
        monthly = self.series_rows()
        summary = wti_big_four.realtime(monthly, 4, 2.5)
        self.assertEqual(
            [r["rt_model"] is None for r in monthly], [True] * 4 + [False] * 8
        )
        expected = wti_big_four.predict(
            wti_big_four.fit(monthly[:6], 2.5), monthly[6]["stocks"]
        )
        self.assertAlmostEqual(monthly[6]["rt_model"], expected)
        self.assertAlmostEqual(
            monthly[6]["rt_residual_pct"], (monthly[6]["price"] / expected - 1) * 100
        )
        self.assertEqual(
            (summary["n"], summary["start"], summary["end"], summary["min_months"]),
            (8, "2020-05", "2020-12", 4),
        )

    def test_later_months_do_not_change_earlier_real_time_values(self):
        monthly = self.series_rows()
        wti_big_four.realtime(monthly, 4, 2.5)
        before = [r["rt_model"] for r in monthly[:8]]
        changed = self.series_rows()
        for r in changed[8:]:
            r["price"] *= 3  # a shock after month 8 must not leak backwards
        wti_big_four.realtime(changed, 4, 2.5)
        self.assertEqual([r["rt_model"] for r in changed[:8]], before)
        # The full-sample (in-sample) fit, by contrast, does move.
        self.assertNotAlmostEqual(
            wti_big_four.fit(monthly, 2.5)["b"], wti_big_four.fit(changed, 2.5)["b"]
        )

    def test_no_month_qualifies_gives_no_summary(self):
        monthly = self.series_rows(4)
        self.assertIsNone(wti_big_four.realtime(monthly, 4, 2.5))
        self.assertTrue(all(r["rt_residual_pct"] is None for r in monthly))

    def test_percentile_is_a_mid_rank(self):
        history = [(-1) ** i * (i % 7) for i in range(40)]  # little autocorrelation
        out = wti_big_four.percentile(0, history, 10)
        below, ties = sum(h < 0 for h in history), sum(h == 0 for h in history)
        self.assertTrue(out["meaningful"])
        self.assertAlmostEqual(out["value"], (below + ties / 2) / 40 * 100)
        self.assertEqual(wti_big_four.percentile(100, history, 10)["value"], 100)

    def test_persistent_residuals_shrink_the_effective_sample_and_withhold_the_rank(
        self,
    ):
        history = [
            math.sin(i / 15) for i in range(60)
        ]  # slow wave: lag-1 autocorrelation near 1
        out = wti_big_four.percentile(0.5, history, 10)
        self.assertGreater(out["lag1_autocorrelation"], 0.9)
        self.assertLess(out["effective_n"], 10)
        self.assertFalse(out["meaningful"])
        self.assertIsNone(out["value"])
        self.assertIn("effectively independent", out["reason"])
        self.assertFalse(wti_big_four.percentile(1.0, [], 10)["meaningful"])

    def test_negative_autocorrelation_does_not_inflate_the_sample(self):
        out = wti_big_four.percentile(0, [(-1) ** i for i in range(20)], 10)
        self.assertLess(out["lag1_autocorrelation"], 0)
        self.assertEqual(out["effective_n"], 20)


class BuildTests(unittest.TestCase):
    def setUp(self):
        start = date(2014, 12, 5)
        self.weeks = [(start + timedelta(days=7 * i)).isoformat() for i in range(60)]
        # Stocks rise steadily; price falls with commercial stocks. SPR shrinks, so the two variants differ.
        crude = {w: 400_000 + 1_000 * i for i, w in enumerate(self.weeks)}
        spr = {w: 700_000 - 2_000 * i for i, w in enumerate(self.weeks)}
        flat = {w: 100_000 for w in self.weeks}
        self.store = {
            "WCESTUS1": crude,
            "WCSSTUS1": spr,
            "WGTSTUS1": flat,
            "WDISTUS1": flat,
            "WKJSTUS1": flat,
        }
        self.prices = {}
        d = date(2015, 1, 1)
        while d <= date(2016, 1, 20):
            if d.weekday() < 5:
                self.prices[d.isoformat()] = round(
                    120 - 0.0001 * (d - date(2015, 1, 1)).days * 500, 2
                )
            d += timedelta(days=1)

    def load(self, sid):
        values = self.store.get(sid)
        return values and series(sid, [week(p, v) for p, v in values.items()])

    def test_spr_variants_are_fitted_independently(self):
        out = wti_big_four.build(self.load, self.prices, CFG)
        incl, excl = out["variants"]
        self.assertEqual(
            (incl["id"], incl["includes_spr"], excl["id"], excl["includes_spr"]),
            ("big4_incl_spr", True, "big4_ex_spr", False),
        )
        self.assertEqual(
            incl["formula"], "WCESTUS1 + WCSSTUS1 + WGTSTUS1 + WDISTUS1 + WKJSTUS1"
        )
        self.assertEqual(
            [r["month"] for r in incl["monthly"]][:2], ["2015-01", "2015-02"]
        )
        self.assertEqual(incl["end"], "2015-12")
        self.assertEqual(incl["latest"]["month"], "2016-01")
        first = incl["monthly"][0]
        self.assertEqual(
            first["stocks_kb"] - excl["monthly"][0]["stocks_kb"],
            self.store["WCSSTUS1"][first["week_ending"]],
        )
        self.assertLess(
            excl["model"]["b"], 0
        )  # commercial stocks rise while price falls
        self.assertGreater(
            incl["model"]["b"], 0
        )  # total falls with the SPR draw: a different relationship
        self.assertEqual(out["price"]["series_id"], "RWTC")

    def test_latest_outside_the_sample_range_is_flagged(self):
        out = wti_big_four.build(self.load, self.prices, CFG)
        latest = out["variants"][1]["latest"]
        self.assertFalse(
            latest["in_sample_range"]
        )  # commercial stocks keep rising into the newest month
        self.assertAlmostEqual(latest["residual"], latest["price"] - latest["model"])

    def test_latest_carries_residual_percent_and_a_real_time_percentile(self):
        cfg = dict(
            CFG, wti_big_four=dict(CFG["wti_big_four"], realtime_min_months=4)
        )  # the fixture has 12 months
        out = wti_big_four.build(self.load, self.prices, cfg)
        self.assertTrue(out["descriptive"])
        incl = out["variants"][0]
        latest = incl["latest"]
        self.assertAlmostEqual(
            latest["residual_pct"], (latest["price"] / latest["model"] - 1) * 100
        )
        # The latest point is outside the fit, so its curve value equals the real-time fit on every completed month.
        self.assertAlmostEqual(
            latest["model"],
            wti_big_four.predict(
                wti_big_four.fit(incl["monthly"], 2.5), latest["stocks"]
            ),
        )
        history = [
            r["rt_residual_pct"]
            for r in incl["monthly"]
            if r["rt_residual_pct"] is not None
        ]
        self.assertEqual(latest["percentile"]["n"], len(history))
        self.assertEqual(len(history), len(incl["monthly"]) - 4)
        self.assertEqual(incl["realtime"]["n"], len(history))
        self.assertTrue(all(r["rt_model"] is None for r in incl["monthly"][:4]))

    def test_short_history_has_no_real_time_comparison(self):
        incl = wti_big_four.build(self.load, self.prices, CFG)["variants"][
            0
        ]  # 12 months < 36
        self.assertIsNone(incl["realtime"])
        self.assertFalse(incl["latest"]["percentile"]["meaningful"])

    def test_missing_component_makes_the_variant_unavailable(self):
        del self.store["WCSSTUS1"]
        incl, excl = wti_big_four.build(self.load, self.prices, CFG)["variants"]
        self.assertFalse(incl["available"])
        self.assertIn("WCSSTUS1", incl["reason"])
        self.assertTrue(excl["available"])

    def test_negative_sessions_are_reported(self):
        self.prices["2015-04-20"] = -36.98
        out = wti_big_four.build(self.load, self.prices, CFG)
        self.assertEqual(
            out["price"]["non_positive"], [dict(date="2015-04-20", price=-36.98)]
        )

    def test_endpoint_is_registered_without_an_as_of_view(self):
        self.assertIn("wti_big_four", api.ENDPOINTS)
        with self.assertRaisesRegex(api.ApiError, "no as_of"):
            api.handle("wti_big_four", {"as_of": "2026-01-01"})


if __name__ == "__main__":
    unittest.main()
