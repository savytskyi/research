"""Inventory build/draw seasonality (inventory_intel/build_draw.py): period-over-period changes without bridging gaps,
calendar slots (week 53), year-to-date, historical baselines and their minimum samples, typical build/draw months,
JODI listing rules, and (when the production stores are reachable) agreement with the stored source observations."""

from datetime import date, timedelta
import json
from pathlib import Path
import unittest

from backend.analytics.inventory_intel import build_draw as bd
from backend.analytics.inventory_intel.data import Obs, SeriesData

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/inventory_intel.json").read_text())
BD = CFG["build_draw"]
TODAY = date(2026, 11, 18)


def fridays(start, end):
    d = start
    while d.weekday() != 4:
        d += timedelta(days=1)
    out = []
    while d <= end:
        out.append(d)
        d += timedelta(days=7)
    return out


def months(first, last):
    out, y, m = [], first.year, first.month
    while date(y, m, 1) <= last:
        out.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def dataset(points, frequency="weekly", unit="mb"):
    return bd.Dataset(
        id="t",
        source="EIA",
        geography="us",
        geography_label="United States",
        geography_group="region",
        product="crude",
        frequency=frequency,
        unit=unit,
        label="test",
        scope="test",
        source_url=None,
        freshness="eia_weekly",
        points=points,
    )


def seasonal_weekly(first_year, last_day, build_weeks=range(1, 20)):
    """Level rises 1 mb in weeks 1-19 and falls 1 mb otherwise, every year: a known seasonal pattern."""
    days = fridays(date(first_year - 1, 12, 1), last_day)
    level, out = 400.0, []
    for d in days:
        level += 1.0 if bd.week_slot(d) in build_weeks else -1.0
        out.append((d, level))
    return out


class SlotTests(unittest.TestCase):
    def test_week_slot_is_the_nth_week_ending_of_the_year(self):
        self.assertEqual(bd.week_slot(date(2021, 1, 1)), 1)
        self.assertEqual(bd.week_slot(date(2021, 1, 8)), 2)
        self.assertEqual(bd.week_slot(date(2021, 12, 31)), 53)  # 2021 has 53 Fridays
        self.assertEqual(bd.week_slot(date(2016, 12, 30)), 53)  # leap year, day 365
        self.assertEqual(bd.week_slot(date(2026, 12, 25)), 52)  # 2026 has 52 Fridays
        self.assertEqual(bd.week_slot(date(2026, 1, 2)), 1)
        for year in range(1990, 2031):
            slots = [
                bd.week_slot(d) for d in fridays(date(year, 1, 1), date(year, 12, 31))
            ]
            self.assertEqual(
                slots, list(range(1, len(slots) + 1)), year
            )  # consecutive, never a duplicate
            self.assertIn(len(slots), (52, 53))

    def test_year_end_is_the_last_week_ending_or_december(self):
        self.assertTrue(bd.is_year_end(date(2026, 12, 25), "weekly"))
        self.assertFalse(bd.is_year_end(date(2026, 12, 18), "weekly"))
        self.assertTrue(bd.is_year_end(date(2025, 12, 1), "monthly"))
        self.assertFalse(bd.is_year_end(date(2025, 11, 1), "monthly"))


class ChangeTests(unittest.TestCase):
    def test_weekly_change_is_the_level_difference_of_adjacent_weeks(self):
        tab = bd.table(
            [
                (date(2026, 1, 2), 100.0),
                (date(2026, 1, 9), 102.5),
                (date(2026, 1, 16), 101.0),
            ],
            "weekly",
        )
        self.assertIsNone(tab[2026][1]["change"])  # no earlier period stored
        self.assertEqual(tab[2026][2]["change"], 2.5)  # build
        self.assertEqual(tab[2026][3]["change"], -1.5)  # draw

    def test_a_gap_leaves_the_change_missing_never_zero_or_bridged(self):
        pts = [
            (date(2026, 1, 2), 100.0),
            (date(2026, 1, 9), 101.0),
            (date(2026, 1, 23), 110.0),
            (date(2026, 1, 30), 111.0),
        ]
        tab = bd.table(pts, "weekly")
        self.assertNotIn(3, tab[2026])  # the unreported week is absent, not 0
        self.assertIsNone(
            tab[2026][4]["change"]
        )  # 9 → 23 Jan spans two weeks: not a weekly change
        self.assertEqual(tab[2026][5]["change"], 1.0)
        self.assertEqual(
            [d.isoformat() for d in bd.missing_periods(pts, "weekly")], ["2026-01-16"]
        )

    def test_monthly_change_needs_the_previous_month(self):
        pts = [
            (date(2025, 11, 1), 50.0),
            (date(2025, 12, 1), 48.0),
            (date(2026, 2, 1), 47.0),
            (date(2026, 3, 1), 49.0),
        ]
        tab = bd.table(pts, "monthly")
        self.assertEqual(tab[2025][12]["change"], -2.0)
        self.assertIsNone(tab[2026][2]["change"])  # January missing
        self.assertEqual(tab[2026][3]["change"], 2.0)
        self.assertEqual(tab[2026][3]["ytd"], 1.0)  # against December 2025
        self.assertEqual(
            [d.isoformat() for d in bd.missing_periods(pts, "monthly")], ["2026-01-01"]
        )

    def test_change_across_the_year_boundary_and_year_to_date(self):
        pts = [
            (date(2025, 12, 19), 90.0),
            (date(2025, 12, 26), 92.0),
            (date(2026, 1, 2), 95.0),
            (date(2026, 1, 9), 94.0),
        ]
        tab = bd.table(pts, "weekly")
        self.assertEqual(
            tab[2026][1]["change"], 3.0
        )  # week 1 compares with the last week of 2025
        self.assertEqual(
            tab[2026][2]["ytd"], 2.0
        )  # 94 − 92 (2025-12-26 is the final week ending)

    def test_year_to_date_needs_the_previous_years_final_period(self):
        pts = [
            (date(2025, 12, 19), 90.0),
            (date(2026, 1, 2), 95.0),
            (date(2026, 1, 9), 94.0),
        ]
        tab = bd.table(pts, "weekly")
        self.assertIsNone(
            tab[2026][2]["ytd"]
        )  # 2025-12-26 missing: no base, nothing guessed
        self.assertIsNone(tab[2026][1]["change"])

    def test_non_finite_and_duplicate_values(self):
        pts = bd.clean_points(
            [
                (date(2026, 1, 9), float("nan")),
                (date(2026, 1, 2), 1.0),
                (date(2026, 1, 2), 2.0),
            ]
        )
        self.assertEqual(pts, [(date(2026, 1, 2), 2.0)])


class BaselineTests(unittest.TestCase):
    def test_windows_use_the_years_before_the_latest_observation(self):
        pts = seasonal_weekly(2010, date(2026, 11, 6))
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        w5, w10 = out["windows"]
        self.assertEqual((w5["first"], w5["last"]), (2021, 2025))
        self.assertEqual((w10["first"], w10["last"]), (2016, 2025))
        self.assertEqual(out["current_year"], 2026)
        self.assertEqual(w10["change"]["mean"][0], 1.0)  # week 1 builds every year
        self.assertEqual(w10["change"]["mean"][29], -1.0)  # week 30 draws every year
        self.assertEqual(w10["change"]["n"][0], 10)
        self.assertEqual(w10["change"]["lo"][0], 1.0)  # band exists with 10 years
        self.assertIsNone(w5["change"]["lo"][0])  # 5 years < band_min_years
        latest = out["latest"]
        self.assertEqual(latest["period"], "2026-11-06")
        self.assertEqual(latest["slot"], 45)
        self.assertEqual(latest["change"], -1.0)
        self.assertEqual(latest["windows"]["10Y"]["difference"], 0.0)
        self.assertEqual(
            latest["windows"]["10Y"]["percentile"], 50.0
        )  # equal to all 10 years
        self.assertIsNone(latest["windows"]["5Y"]["percentile"])
        self.assertIn("needs 8", latest["windows"]["5Y"]["percentile_reason"])

    def test_week_53_has_no_average_without_enough_years(self):
        pts = seasonal_weekly(2010, date(2026, 11, 6))
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        w10 = out["windows"][1]
        n53 = w10["change"]["n"][52]
        self.assertEqual(
            n53,
            sum(
                1
                for y in range(2016, 2026)
                if bd.week_slot(
                    date(y, 12, 31)
                    - timedelta(days=(date(y, 12, 31).weekday() - 4) % 7)
                )
                == 53
            ),
        )
        self.assertLess(n53, 8)
        self.assertIsNone(w10["change"]["mean"][52])
        self.assertTrue(any("Week 53" in n for n in out["notes"]))

    def test_a_window_without_enough_covered_years_is_unavailable(self):
        pts = [
            p
            for p in seasonal_weekly(2010, date(2026, 11, 6))
            if not (2017 <= p[0].year <= 2019)
        ]
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        w5, w10 = out["windows"]
        self.assertTrue(w5["available"])
        self.assertFalse(w10["available"])  # 7 of 10 years < 8
        self.assertEqual(w10["years_missing"], [2017, 2018, 2019])
        self.assertIn("needs 8", w10["reason"])
        self.assertFalse(out["latest"]["windows"]["10Y"]["available"])

    def test_slot_average_needs_min_share_of_years(self):
        # Week 10 missing in 2 of the 5 years: 3 values < 4 required → no 5Y average for weeks 10 and 11 (its change).
        drop = {
            fridays(date(y, 1, 1), date(y, 12, 31))[9] for y in (2021, 2022)
        }  # week 10 of 2021 and 2022
        pts = [p for p in seasonal_weekly(2018, date(2026, 11, 6)) if p[0] not in drop]
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        w5 = out["windows"][0]
        self.assertEqual(w5["change"]["n"][9], 3)
        self.assertIsNone(w5["change"]["mean"][9])
        self.assertEqual(
            w5["change"]["n"][10], 3
        )  # the week after each gap has no change either
        self.assertEqual(w5["change"]["mean"][11], 1.0)

    def test_deviation_from_the_seasonal_average(self):
        pts = seasonal_weekly(2014, date(2026, 11, 6))
        pts = [
            (d, v + (5.0 if d >= date(2026, 6, 5) else 0.0)) for d, v in pts
        ]  # one-off +5 mb build on 2026-06-05
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        w5 = out["windows"][0]
        slot = bd.week_slot(date(2026, 6, 5)) - 1
        self.assertEqual(w5["deviation"][slot], 5.0)
        self.assertEqual(w5["deviation"][slot + 1], 0.0)
        self.assertEqual(
            w5["ytd_deviation"][slot + 3], 5.0
        )  # stays in the year-to-date deviation
        self.assertIsNone(w5["deviation"][50])  # weeks after the latest observation


class PatternTests(unittest.TestCase):
    def test_typical_months_come_from_the_data(self):
        pts = seasonal_weekly(2010, date(2026, 11, 6), build_weeks=range(1, 18))
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        p = out["pattern"]
        self.assertTrue(p["declared"])
        by = {m["month"]: m for m in p["months"]}
        self.assertEqual(by[2]["class"], "build")
        self.assertEqual(by[2]["build_share"], 1.0)
        self.assertEqual(by[8]["class"], "draw")
        self.assertEqual(p["draws"], [dict(start=5, end=12, months=8)])
        self.assertEqual(p["builds"][0]["start"], 1)

    def test_weekly_month_value_needs_every_week_of_the_month(self):
        pts = seasonal_weekly(2024, date(2025, 12, 31))
        pts = [p for p in pts if p[0] != date(2025, 3, 14)]
        values = bd.month_values(bd.table(pts, "weekly"), "weekly", 4)
        self.assertNotIn(3, values[2025])  # March 2025 lost a week
        self.assertEqual(values[2025][2], 1.0)  # February: average weekly change

    def test_short_history_is_shown_but_not_classified(self):
        pts = seasonal_weekly(2020, date(2026, 11, 6))
        p = bd.analyse(dataset(pts), BD, TODAY, 14)["pattern"]
        self.assertFalse(p["declared"])
        self.assertEqual(p["window"], "5Y")
        self.assertTrue(all(m["class"] is None for m in p["months"]))
        self.assertEqual(p["builds"], [])

    def test_ranges_wrap_december_to_january(self):
        cls = {1: "draw", 2: "build", 3: "build", 12: "draw"}
        months_ = [{"month": m, "class": cls.get(m, "mixed")} for m in range(1, 13)]
        self.assertEqual(bd.ranges(months_, "draw"), [dict(start=12, end=1, months=2)])
        self.assertEqual(bd.ranges(months_, "build"), [dict(start=2, end=3, months=2)])

    def test_monthly_dataset(self):
        level, pts = 100.0, []
        for d in months(
            date(2012, 12, 1), date(2026, 7, 1)
        ):  # +2 mb a month Jan-Jun, -2 mb Jul-Dec
            level += 2.0 if d.month <= 6 else -2.0
            pts.append((d, level))
        out = bd.analyse(dataset(pts, "monthly"), BD, TODAY, 150)
        self.assertEqual(out["slots"], 12)
        self.assertEqual(out["change_unit"], "mb/month")
        self.assertEqual(out["latest"]["change"], -2.0)
        self.assertEqual(out["latest"]["ytd"], 10.0)  # six +2 builds, one -2 draw
        self.assertEqual(out["pattern"]["builds"], [dict(start=1, end=6, months=6)])
        self.assertEqual(out["pattern"]["draws"], [dict(start=7, end=12, months=6)])


class HeatTableTests(unittest.TestCase):
    def test_weekly_month_change_runs_between_month_end_weeks(self):
        # +1 mb every week: a month's change equals its number of week endings (4 or 5), from the previous month-end.
        pts, level = [], 0.0
        for d in fridays(date(2024, 12, 1), date(2025, 11, 14)):
            level += 1.0
            pts.append((d, level))
        rows = {r["year"]: r for r in bd.month_rows(pts, "weekly", 4)}
        r25 = rows[2025]
        self.assertEqual(
            r25["values"][0], 5.0
        )  # Jan 2025: Dec 27 → Jan 31, five Fridays
        self.assertEqual(r25["weeks"][0], 5)
        self.assertEqual(r25["values"][1], 4.0)  # Feb 2025: four Fridays
        self.assertEqual(r25["status"][9], "complete")
        self.assertEqual(
            r25["status"][10], "provisional"
        )  # November in progress: Oct 31 → Nov 14
        self.assertEqual(r25["values"][10], 2.0)
        self.assertIsNone(r25["values"][11])
        self.assertEqual(r25["total_status"], "provisional")
        self.assertEqual(r25["total"], level - dict(pts)[date(2024, 12, 27)])

    def test_missing_month_end_week_leaves_two_months_blank(self):
        pts = [
            (d, float(i))
            for i, d in enumerate(fridays(date(2024, 12, 1), date(2025, 6, 30)))
            if d != date(2025, 2, 28)
        ]
        rows = {r["year"]: r for r in bd.month_rows(pts, "weekly", 4)}
        self.assertIsNone(rows[2025]["values"][1])  # February ends on the missing week
        self.assertIsNone(rows[2025]["values"][2])  # March starts from it
        self.assertIsNone(rows[2025]["status"][2])
        self.assertEqual(
            rows[2025]["values"][3], 4.0
        )  # April unaffected (Mar 28 → Apr 25)

    def test_monthly_rows_and_year_total(self):
        pts = [
            (d, 100.0 + i)
            for i, d in enumerate(months(date(2023, 12, 1), date(2025, 12, 1)))
        ]
        rows = {r["year"]: r for r in bd.month_rows(pts, "monthly", 0)}
        self.assertEqual(rows[2024]["values"], [1.0] * 12)
        self.assertEqual(
            (rows[2024]["total"], rows[2024]["total_status"]), (12.0, "complete")
        )
        self.assertIsNone(rows[2023]["total"])  # no December 2022

    def test_table_statistics_use_window_years_and_minimum_sample(self):
        pts = seasonal_weekly(2010, date(2026, 11, 6))
        out = bd.analyse(dataset(pts), BD, TODAY, 14)
        t = out["table"]
        w10 = t["stats"]["weekly"]["10Y"]
        self.assertEqual(len(w10["mean"]), 54)  # 53 weeks + year total
        self.assertEqual(w10["mean"][0], 1.0)
        self.assertEqual(w10["build_share"][0], 1.0)
        self.assertEqual(w10["n"][0], 10)
        self.assertIsNone(w10["mean"][52])  # week 53: too few years
        self.assertEqual(w10["largest_draw"][0], None)  # week 1 never draws
        m10 = t["stats"]["monthly"]["10Y"]
        self.assertEqual(len(m10["mean"]), 13)
        self.assertGreater(m10["mean"][1], 0)  # February builds
        self.assertLess(m10["mean"][7], 0)  # August draws
        self.assertEqual(m10["n"][12], 10)  # year totals of 2016–2025
        jan26 = next(r for r in t["months"] if r["year"] == 2026)["values"][0]
        self.assertEqual(jan26, 5.0)  # five week endings in January 2026
        self.assertAlmostEqual(
            t["deviation"]["monthly"]["10Y"][0], jan26 - m10["mean"][0], places=3
        )  # 4- and 5-week Januaries average 4.4
        self.assertIsNone(
            t["deviation"]["monthly"]["10Y"][10]
        )  # November in progress: not compared
        self.assertEqual(t["deviation"]["weekly"]["5Y"], out["windows"][0]["deviation"])


class SourceRuleTests(unittest.TestCase):
    def test_jodi_zero_placeholders_are_not_reported_values(self):
        row = dict(
            observations=[
                ("2024-01", 10.0, {}),
                ("2024-02", 0.0, {}),
                ("2024-03", None, {}),
                ("2024-04", 12.0, {}),
            ]
        )
        self.assertEqual(bd.jodi_values(row), {"2024-01": 10.0, "2024-04": 12.0})
        self.assertEqual(
            bd.jodi_values(dict(observations=[("2024-01", 0.0, {})])), {"2024-01": 0.0}
        )

    def test_jodi_listing_needs_recent_coverage(self):
        j = BD["jodi"]
        full = {
            f"{y}-{m:02d}": 5.0
            for y in range(2019, 2027)
            for m in range(1, 13)
            if f"{y}-{m:02d}" <= "2026-08"
        }
        self.assertIsNone(bd.jodi_listing(full, "2026-08", j))
        sparse = {k: v for k, v in full.items() if not k.startswith(("2022", "2023"))}
        self.assertIn("of 60 months", bd.jodi_listing(sparse, "2026-08", j))
        old = {k: v for k, v in full.items() if k <= "2025-06"}
        self.assertIn("months behind", bd.jodi_listing(old, "2026-08", j))
        self.assertEqual(bd.jodi_listing({}, "2026-08", j), "no reported stocks")

    def test_dataset_ids(self):
        self.assertEqual(bd.parse_id("eia_us_crude"), ("EIA", {}))
        self.assertEqual(
            bd.parse_id("eurostat_eu27_jet"), ("Eurostat", {"product": "jet"})
        )
        self.assertEqual(
            bd.parse_id("jodi_reporting_crude"), ("JODI", {"product": "crude"})
        )
        self.assertEqual(
            bd.parse_id("jodi_JP_total_products"),
            ("JODI", {"country": "JP", "product": "total_products"}),
        )
        self.assertEqual(bd.parse_id("nope"), (None, {}))

    def test_eia_total_excl_spr_is_the_same_week_difference(self):
        total = SeriesData(
            "a",
            "t",
            "EIA",
            "WTTSTUS1",
            "weekly",
            "kb",
            points=[Obs("2026-01-02", 1500.0, None), Obs("2026-01-09", 1510.0, None)],
        )
        spr = SeriesData(
            "b",
            "s",
            "EIA",
            "WCSSTUS1",
            "weekly",
            "kb",
            points=[Obs("2026-01-09", 400.0, None)],
        )
        series = {"WTTSTUS1": total, "WCSSTUS1": spr}
        spec = next(s for s in BD["eia"] if s["id"] == "eia_us_total_ex_spr")
        out = bd.eia_datasets(series.get, dict(BD, eia=[spec]))
        self.assertEqual(
            out[0].points, [(date(2026, 1, 9), 1.11)]
        )  # 2026-01-02 lacks SPR: left out, not filled
        self.assertEqual(out[0].unit, "mb")

    def test_every_eia_spec_names_a_known_product_and_geography(self):
        products = {p["id"] for p in BD["products"]}
        for s in BD["eia"]:
            self.assertIn(s["product"], products)
            self.assertIn(s["geography"], BD["geographies"])
        for p in BD["eurostat"]["products"]:
            self.assertIn(p["product"], products)
        for p in BD["jodi"]["codes"]:
            self.assertIn(p, products)


if __name__ == "__main__":
    unittest.main()
