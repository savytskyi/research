"""US petroleum inventory detail (Market Pulse): aggregate stocks, SPR double-count guard, gaps, seasonal alignment."""

from datetime import date
import copy
import unittest

from backend.analytics.inventory_intel import api, us_detail
from backend.analytics.inventory_intel.seasonal import SeasonalSeries
from backend.analytics.inventory_intel.data import Obs, SeriesData
from tests.test_inventory_intel import CFG, Repo, fridays, seasonal_values

DETAIL = CFG["us_detail"]


def series(sid, values, unit="kb"):
    return SeriesData(
        key=sid,
        title=sid,
        source="EIA",
        source_series_id=sid,
        frequency="weekly",
        unit=unit,
        points=[Obs(p, v, f"{p}T14:30:00Z") for p, v in sorted(values.items())],
    )


class AggregateTests(unittest.TestCase):
    def test_configured_charts_never_double_count_spr(self):
        us_detail.validate(DETAIL)
        counts = {
            c["id"]: us_detail.spr_count(c, DETAIL["series"]) for c in DETAIL["charts"]
        }
        self.assertEqual(
            counts,
            dict(
                big4_incl_spr=1,
                big4_ex_spr=0,
                crude_incl_spr=1,
                crude=0,
                gasoline=0,
                jet=0,
                distillate=0,
                distillate_jet=0,
                petroleum_ex_spr=0,
                petroleum_incl_spr=1,
            ),
        )

    def test_double_counted_spr_is_rejected(self):
        bad = copy.deepcopy(DETAIL)
        bad["charts"][0]["add"].append(
            "crude_total"
        )  # commercial + SPR + (crude incl. SPR)
        with self.assertRaisesRegex(ValueError, "SPR counted 2 times"):
            us_detail.validate(bad)

    def test_big_four_components_match_eia_definitions(self):
        # Big Four: crude (with / excl. SPR) + gasoline + distillate + jet fuel, nothing else.
        charts = {c["id"]: c for c in DETAIL["charts"]}
        ids = lambda cid: sorted(DETAIL["series"][k]["id"] for k in charts[cid]["add"])
        self.assertEqual(
            ids("big4_incl_spr"),
            sorted(["WCESTUS1", "WCSSTUS1", "WGTSTUS1", "WDISTUS1", "WKJSTUS1"]),
        )
        self.assertEqual(
            ids("big4_ex_spr"), sorted(["WCESTUS1", "WGTSTUS1", "WDISTUS1", "WKJSTUS1"])
        )
        for cid in ("big4_incl_spr", "big4_ex_spr"):
            self.assertEqual(charts[cid].get("subtract", []), [])
            # Neither the crude total (already holds the SPR) nor total petroleum (propane, resid, other oils) enters.
            self.assertNotIn("crude_total", charts[cid]["add"])
            self.assertNotIn("petroleum_total", charts[cid]["add"])
            self.assertIn("jet", charts[cid]["add"])

    def test_components_not_in_thousand_barrels_make_the_chart_unavailable(self):
        weeks = {"2026-10-09": 1.0, "2026-10-16": 1.0}
        data = us_detail.build(
            lambda sid: series(sid, weeks, unit="mb" if sid == "WKJSTUS1" else "kb"),
            copy.deepcopy(CFG),
        )
        charts = {c["id"]: c for c in data["charts"]}
        for cid in ("big4_incl_spr", "big4_ex_spr", "jet"):
            self.assertFalse(charts[cid]["available"], cid)
            self.assertIn("not all in thousand barrels", charts[cid]["reason"])
        self.assertTrue(charts["crude"]["available"])

    def test_sum_and_difference_for_the_same_week(self):
        a = series("A", {"2026-10-09": 100.0, "2026-10-16": 110.0})
        b = series("B", {"2026-10-09": 30.0, "2026-10-16": 25.0})
        points, missing = us_detail.combine([(1, a), (-1, b)])
        self.assertEqual(
            [(p.period, p.value) for p in points],
            [("2026-10-09", 70.0), ("2026-10-16", 85.0)],
        )
        self.assertEqual(points[-1].released_at, "2026-10-16T14:30:00Z")
        self.assertEqual(missing, [])

    def test_week_missing_from_one_component_is_dropped_not_filled(self):
        weeks = ["2026-10-02", "2026-10-09", "2026-10-16"]
        a = series("A", {w: 10.0 for w in weeks})
        b = series("B", {w: 1.0 for w in weeks if w != "2026-10-09"})
        points, missing = us_detail.combine([(1, a), (1, b)])
        self.assertEqual([p.period for p in points], ["2026-10-02", "2026-10-16"])
        self.assertEqual(missing, ["2026-10-09"])


class ChartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        weeks = list(fridays(date(2008, 1, 4), date(2026, 10, 16)))
        values = {
            "WCESTUS1": seasonal_values(weeks, base=430000, seed=1),
            "WCSSTUS1": seasonal_values(weeks, base=380000, amplitude=0, seed=2),
            "WGTSTUS1": seasonal_values(weeks, base=230000, seed=3),
            "WDISTUS1": seasonal_values(weeks, base=130000, seed=4),
            "WKJSTUS1": seasonal_values(
                weeks, base=42000, amplitude=2000, noise=300, seed=5
            ),
        }
        values["WCRSTUS1"] = {
            p: values["WCESTUS1"][p] + values["WCSSTUS1"][p] for p in values["WCESTUS1"]
        }
        values["WTTSTUS1"] = {
            p: values["WCRSTUS1"][p] + 600000 for p in values["WCESTUS1"]
        }
        del values["WKJSTUS1"]["2024-03-08"]  # one missing jet week
        cls.values = values
        cls.repo = Repo()
        for sid, v in values.items():
            cls.repo.ingest(sid, sid.lower(), v)
        cls.data = api.handle("us_detail", {}, root=cls.repo.root)
        cls.charts = {c["id"]: c for c in cls.data["charts"]}

    @classmethod
    def tearDownClass(cls):
        cls.repo.close()

    def test_latest_values_match_definitions(self):
        v, p = self.values, "2026-10-16"
        ex = v["WCESTUS1"][p] + v["WGTSTUS1"][p] + v["WDISTUS1"][p] + v["WKJSTUS1"][p]
        expected = dict(
            big4_ex_spr=ex,
            big4_incl_spr=ex + v["WCSSTUS1"][p],
            crude_incl_spr=v["WCRSTUS1"][p],
            distillate_jet=v["WDISTUS1"][p] + v["WKJSTUS1"][p],
            petroleum_ex_spr=v["WTTSTUS1"][p] - v["WCSSTUS1"][p],
            petroleum_incl_spr=v["WTTSTUS1"][p],
        )
        for cid, value in expected.items():
            latest = self.charts[cid]["latest"]
            self.assertEqual(latest["period"], p)
            self.assertAlmostEqual(latest["value"], value, places=3, msg=cid)
        self.assertAlmostEqual(
            self.charts["big4_ex_spr"]["latest"]["change"],
            ex
            - sum(
                v[s]["2026-10-09"]
                for s in ("WCESTUS1", "WGTSTUS1", "WDISTUS1", "WKJSTUS1")
            ),
            places=3,
        )
        self.assertEqual(
            self.charts["crude"]["latest"]["released_at"], "2026-10-21T14:30:00Z"
        )  # WPSR rule, not the week ending

    def test_missing_component_week_is_listed_only_where_it_is_used(self):
        self.assertEqual(self.charts["big4_ex_spr"]["missing_weeks"], ["2024-03-08"])
        self.assertEqual(self.charts["distillate_jet"]["missing_weeks"], ["2024-03-08"])
        self.assertEqual(self.charts["crude"]["missing_weeks"], [])
        row = next(
            r for r in self.charts["big4_ex_spr"]["rows"] if r["slot"] == "2026-03-06"
        )
        self.assertNotIn(
            "2024", row["values"]
        )  # a break in the 2024 line, not a filled value
        self.assertIn("2025", row["values"])

    def test_line_years(self):
        # Every stored year is a line in every group (Big Four included); the page picks how many to draw.
        self.assertEqual(self.charts["big4_incl_spr"]["years"], list(range(2008, 2027)))
        self.assertEqual(self.charts["gasoline"]["years"], list(range(2008, 2027)))
        self.assertEqual(self.data["first_year"], 2008)
        rows = self.charts["gasoline"]["rows"]
        current = [r["slot"] for r in rows if "2026" in r["values"]]
        self.assertEqual(
            current[-1], "2026-10-16"
        )  # the current year stops at the latest observation
        self.assertEqual(
            len([r for r in rows if not r["edge"]]), 52
        )  # 2026 week endings through December
        self.assertTrue(
            all(r["periods"][y][:4] == y for r in rows for y in r["periods"])
        )

    def test_five_year_average_uses_aligned_prior_weeks(self):
        chart = self.charts["crude"]
        self.assertEqual(chart["average_years"], [2021, 2022, 2023, 2024, 2025])
        row = next(r for r in chart["rows"] if r["slot"] == "2026-10-16")
        avg = row["average"]
        # Nearest week ending to 16 October in each prior year (never a fixed 52-week offset).
        prior = ["2025-10-17", "2024-10-18", "2023-10-13", "2022-10-14", "2021-10-15"]
        self.assertEqual([row["periods"][str(y)] for y in range(2025, 2020, -1)], prior)
        self.assertAlmostEqual(
            avg, sum(self.values["WCESTUS1"][p] for p in prior) / 5, places=3
        )
        self.assertAlmostEqual(chart["latest"]["average"], avg, places=3)
        self.assertAlmostEqual(
            chart["latest"]["deviation"],
            self.values["WCESTUS1"]["2026-10-16"] - avg,
            places=3,
        )
        self.assertTrue(
            all(r["average"] is not None for r in chart["rows"] if not r["edge"])
        )  # the average runs through December

    def test_53rd_week_is_drawn_in_its_own_year(self):
        # 2010 and 2021 have a Friday on 31 December; 2026's last week ending is 25 December.
        rows = self.charts["gasoline"]["rows"]
        end = rows[-1]
        self.assertTrue(end["edge"])
        self.assertEqual(
            (end["slot"], end["week"], end["average"]), ("2027-01-01", 53, None)
        )
        self.assertEqual(end["periods"]["2021"], "2021-12-31")
        self.assertEqual(end["periods"]["2010"], "2010-12-31")
        self.assertNotIn("2026", end["values"])
        self.assertNotIn("2021-12-31", self.charts["gasoline"]["unplaced"])
        self.assertEqual(
            rows[0]["periods"]["2021"], "2021-01-01"
        )  # no leading edge slot needed for 2026
        self.assertEqual(
            end["periods"]["2016"], "2016-12-30"
        )  # older years' late-December weeks share the week-53 slot
        used = [p for r in rows for p in r["periods"].values()]
        self.assertEqual(len(used), len(set(used)))  # no observation is drawn twice

    def test_including_minus_excluding_spr_is_exactly_the_spr(self):
        incl, ex = self.charts["big4_incl_spr"], self.charts["big4_ex_spr"]
        self.assertEqual(incl["unit"], "kb")
        compared = 0
        for a, b in zip(incl["rows"], ex["rows"]):
            for y, value in a["values"].items():
                if y in b["values"]:
                    self.assertEqual(a["periods"][y], b["periods"][y])
                    self.assertAlmostEqual(
                        value - b["values"][y],
                        self.values["WCSSTUS1"][a["periods"][y]],
                        places=3,
                    )
                    compared += 1
        self.assertGreater(compared, 200)

    def test_big_four_year_boundaries(self):
        rows = self.charts["big4_incl_spr"]["rows"]
        by_week = {r["week"]: r for r in rows}
        # Every stored year is sent (history overlays); the boundary checks below concern 2022-2026.
        self.assertEqual(self.charts["big4_incl_spr"]["years"], list(range(2008, 2027)))
        recent = lambda periods: {y: p for y, p in periods.items() if y >= "2022"}
        # Week 1 is 2026's first week ending; each year takes its week ending nearest the same calendar date.
        self.assertEqual(by_week[1]["slot"], "2026-01-02")
        self.assertEqual(
            recent(by_week[1]["periods"]),
            {"2024": "2024-01-05", "2025": "2025-01-03", "2026": "2026-01-02"},
        )
        # 2022-01-07 is 2 days from 9 January, 5 days from 2 January: it is drawn at week 2, never moved to week 1, and
        # 31 December 2021 never enters the 2022 line.
        self.assertEqual(by_week[2]["periods"]["2022"], "2022-01-07")
        self.assertEqual(by_week[2]["periods"]["2023"], "2023-01-06")
        self.assertTrue(all(p[:4] == y for r in rows for y, p in r["periods"].items()))
        # The 53rd week endings of 2022 and 2023 sit in the year-end edge slot, without an average.
        end = rows[-1]
        self.assertEqual((end["week"], end["edge"], end["average"]), (53, True, None))
        self.assertEqual(
            recent(end["periods"]), {"2022": "2022-12-30", "2023": "2023-12-29"}
        )
        # The current year stops at the latest week (16 October = week 42); nothing after it.
        current = [r["week"] for r in rows if "2026" in r["values"]]
        self.assertEqual(current[-1], 42)
        self.assertEqual(len(current), 42)
        # Only the slot of the dropped 2024-03-08 jet week lacks a five-year average (all five years required).
        self.assertEqual(self.charts["big4_incl_spr"]["average_weeks_unavailable"], 1)
        self.assertIsNone(next(r for r in rows if r["slot"] == "2026-03-06")["average"])

    def test_latest_percentile_is_against_the_previous_five_completed_years(self):
        for cid in ("big4_incl_spr", "big4_ex_spr"):
            latest = self.charts[cid]["latest"]
            self.assertEqual(latest["percentile_years"], [2021, 2022, 2023, 2024, 2025])
            self.assertEqual(
                latest["percentile_n"], 25
            )  # aligned week +/- 2 weeks in each of five years
            self.assertIn("(2021–2025)", latest["percentile_basis"])
            self.assertLessEqual(latest["percentile_min"], latest["percentile_max"])

    def test_missing_series_makes_chart_unavailable(self):
        cfg = copy.deepcopy(CFG)
        data = us_detail.build(
            lambda sid: None if sid == "WTTSTUS1" else series(sid, {"2026-10-16": 1.0}),
            cfg,
        )
        charts = {c["id"]: c for c in data["charts"]}
        self.assertFalse(charts["petroleum_incl_spr"]["available"])
        self.assertIn("WTTSTUS1", charts["petroleum_ex_spr"]["reason"])
        self.assertTrue(charts["crude"]["available"])


BIG_FOUR_IDS = {"WCESTUS1", "WGTSTUS1", "WDISTUS1", "WKJSTUS1"}


def weekly(start, end, base, step=0.0):
    """Synthetic weekly kb values: base + step per week, Fridays from start to end."""
    return {d.isoformat(): base + step * i for i, d in enumerate(fridays(start, end))}


class TotalPetroleumTests(unittest.TestCase):
    """Total petroleum (EIA WTTSTUS1 aggregate, incl./excl. SPR): definitions, units, SPR, alignment, gaps."""

    @classmethod
    def setUpClass(cls):
        start, end = date(2009, 1, 2), date(2026, 10, 30)
        cls.values = {
            "WTTSTUS1": weekly(start, end, 1_800_000, -10),
            "WCSSTUS1": weekly(start, end, 700_000, -100),
        }
        for sid, base in (
            ("WCESTUS1", 400_000),
            ("WGTSTUS1", 210_000),
            ("WDISTUS1", 100_000),
            ("WKJSTUS1", 42_000),
            ("WCRSTUS1", 1_000_000),
        ):
            cls.values[sid] = weekly(start, end, base)
        cls.data = us_detail.build(cls.loader(cls.values), CFG)
        cls.charts = {c["id"]: c for c in cls.data["charts"]}

    @staticmethod
    def loader(values, units=None):
        units = units or {}
        return lambda sid: (
            series(sid, values[sid], units.get(sid, "kb")) if sid in values else None
        )

    def test_definitions_use_the_eia_aggregate_not_big_four(self):
        incl, ex = self.charts["petroleum_incl_spr"], self.charts["petroleum_ex_spr"]
        self.assertEqual(
            (incl["group"], ex["group"]), ("total_petroleum", "total_petroleum")
        )
        self.assertEqual(incl["formula"], "WTTSTUS1")
        self.assertEqual(ex["formula"], "WTTSTUS1 − WCSSTUS1")
        for chart in (incl, ex):
            ids = {c["series_id"] for c in chart["components"]}
            self.assertFalse(ids & BIG_FOUR_IDS, chart["id"])
            self.assertIn("Total Petroleum", chart["title"])
            self.assertIn("crude oil + all petroleum products", chart["title"])
        for chart in (self.charts["big4_incl_spr"], self.charts["big4_ex_spr"]):
            self.assertNotIn("WTTSTUS1", chart["formula"])
        # Total petroleum holds products Big Four leaves out, so it is never equal to Big Four.
        self.assertNotAlmostEqual(
            incl["latest"]["value"], self.charts["big4_incl_spr"]["latest"]["value"]
        )

    def test_product_sum_cannot_stand_in_for_total_petroleum(self):
        for add, subtract in (
            (["crude", "gasoline", "distillate", "jet"], []),
            (["crude", "spr", "gasoline", "distillate", "jet"], []),
            (["petroleum_total"], ["crude_total"]),
            (["petroleum_total", "gasoline"], []),
        ):
            bad = copy.deepcopy(DETAIL)
            chart = next(c for c in bad["charts"] if c["id"] == "petroleum_ex_spr")
            chart.update(add=add, subtract=subtract)
            with self.assertRaisesRegex(ValueError, "total petroleum must be WTTSTUS1"):
                us_detail.validate(bad)

    def test_spr_included_once_or_not_at_all(self):
        incl, ex = self.charts["petroleum_incl_spr"], self.charts["petroleum_ex_spr"]
        self.assertTrue(incl["includes_spr"])
        self.assertFalse(ex["includes_spr"])
        p = "2026-10-30"
        self.assertEqual(incl["latest"]["value"], self.values["WTTSTUS1"][p])
        self.assertEqual(
            ex["latest"]["value"],
            self.values["WTTSTUS1"][p] - self.values["WCSSTUS1"][p],
        )
        self.assertEqual(
            incl["latest"]["value"] - ex["latest"]["value"], self.values["WCSSTUS1"][p]
        )
        self.assertEqual(incl["latest"]["change"], -10)
        self.assertEqual(
            ex["latest"]["change"], 90
        )  # total falls 10 kb, SPR falls 100 kb a week

    def test_units_stay_thousand_barrels_and_other_units_are_refused(self):
        self.assertEqual(self.charts["petroleum_incl_spr"]["unit"], "kb")
        self.assertGreater(
            self.charts["petroleum_incl_spr"]["latest"]["value"], 1_000_000
        )  # kb, not mb
        data = us_detail.build(self.loader(self.values, {"WTTSTUS1": "mb"}), CFG)
        charts = {c["id"]: c for c in data["charts"]}
        for cid in ("petroleum_incl_spr", "petroleum_ex_spr"):
            self.assertFalse(charts[cid]["available"])
            self.assertIn("thousand barrels", charts[cid]["reason"])

    def test_individual_years_and_five_year_reference(self):
        chart = self.charts["petroleum_incl_spr"]
        self.assertEqual(chart["years"], list(range(2009, 2027)))
        self.assertEqual(chart["average_years"], [2021, 2022, 2023, 2024, 2025])
        row = next(r for r in chart["rows"] if r["slot"] == "2026-10-30")
        prior = [row["periods"][str(y)] for y in range(2021, 2026)]
        self.assertEqual(
            prior,
            ["2021-10-29", "2022-10-28", "2023-10-27", "2024-11-01", "2025-10-31"],
        )
        values = [self.values["WTTSTUS1"][q] for q in prior]
        self.assertAlmostEqual(row["average"], sum(values) / 5)
        self.assertEqual(
            (row["average_min"], row["average_max"]), (min(values), max(values))
        )
        self.assertIsNotNone(chart["latest"]["percentile"])

    def test_year_on_year_uses_the_aligned_week(self):
        latest = self.charts["petroleum_incl_spr"]["latest"]
        self.assertEqual(
            latest["year_ago_period"], "2025-10-31"
        )  # nearest 30 October 2025, not 52 weeks back
        self.assertEqual(
            latest["year_change"],
            self.values["WTTSTUS1"]["2026-10-30"]
            - self.values["WTTSTUS1"]["2025-10-31"],
        )
        self.assertAlmostEqual(
            latest["year_change_pct"],
            latest["year_change"] / self.values["WTTSTUS1"]["2025-10-31"] * 100,
        )

    def test_missing_weeks_are_reported_not_filled(self):
        values = copy.deepcopy(self.values)
        del values["WCSSTUS1"][
            "2026-03-06"
        ]  # SPR gap: only the ex-SPR chart loses the week
        del values["WTTSTUS1"]["2025-10-31"]  # the year-ago week of the aggregate
        charts = {
            c["id"]: c for c in us_detail.build(self.loader(values), CFG)["charts"]
        }
        self.assertIn("2026-03-06", charts["petroleum_ex_spr"]["missing_weeks"])
        self.assertNotIn("2026-03-06", charts["petroleum_incl_spr"]["missing_weeks"])
        row = next(
            r for r in charts["petroleum_ex_spr"]["rows"] if r["slot"] == "2026-03-06"
        )
        self.assertNotIn("2026", row["values"])
        latest = charts["petroleum_incl_spr"]["latest"]
        self.assertIsNone(latest["year_change"])
        self.assertIsNone(latest["year_ago_period"])
        self.assertIn("2025", latest["year_change_reason"])
        row = next(
            r for r in charts["petroleum_incl_spr"]["rows"] if r["slot"] == "2026-10-30"
        )
        self.assertIsNone(
            row["average"]
        )  # the five-year reference needs all five years

    def test_absent_aggregate_makes_both_charts_unavailable_without_substitution(self):
        values = {k: v for k, v in self.values.items() if k != "WTTSTUS1"}
        charts = {
            c["id"]: c for c in us_detail.build(self.loader(values), CFG)["charts"]
        }
        for cid in ("petroleum_incl_spr", "petroleum_ex_spr"):
            self.assertFalse(charts[cid]["available"])
            self.assertIn("WTTSTUS1", charts[cid]["reason"])
            self.assertNotIn("latest", charts[cid])
        self.assertTrue(charts["big4_incl_spr"]["available"])


class MiddleDistillateTests(unittest.TestCase):
    """Kerosene-type jet fuel, distillate fuel oil and their sum: definitions, units, alignment, statistics, gaps."""

    @classmethod
    def setUpClass(cls):
        start, end = date(2009, 1, 2), date(2026, 10, 30)
        cls.values = {
            sid: weekly(start, end, base, step)
            for sid, base, step in (
                ("WKJSTUS1", 40_000, 1),
                ("WDISTUS1", 130_000, -20),
                ("WCESTUS1", 400_000, 0),
                ("WCSSTUS1", 600_000, 0),
                ("WGTSTUS1", 220_000, 0),
                ("WCRSTUS1", 1_000_000, 0),
                ("WTTSTUS1", 1_800_000, 0),
            )
        }
        cls.charts = {
            c["id"]: c
            for c in us_detail.build(TotalPetroleumTests.loader(cls.values), CFG)[
                "charts"
            ]
        }

    def test_series_definitions(self):
        series = DETAIL["series"]
        self.assertEqual(
            (series["jet"]["id"], series["distillate"]["id"]), ("WKJSTUS1", "WDISTUS1")
        )
        self.assertEqual(
            [
                self.charts[c]["formula"]
                for c in ("jet", "distillate", "distillate_jet")
            ],
            ["WKJSTUS1", "WDISTUS1", "WDISTUS1 + WKJSTUS1"],
        )
        for cid in ("jet", "distillate", "distillate_jet"):
            chart = self.charts[cid]
            self.assertEqual(chart["group"], "middle_distillates")
            self.assertFalse(chart["includes_spr"])
            self.assertEqual(chart["unit"], "kb")
            self.assertTrue(chart["note"])
        self.assertIn("Kerosene-Type Jet Fuel", self.charts["jet"]["title"])
        # One chart per definition: the three are not also drawn in the month-of-year seasonal grid.
        ids = [c["id"] for c in DETAIL["charts"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(
            sorted(c["id"] for c in DETAIL["charts"] if c["group"] == "seasonal"),
            ["crude", "crude_incl_spr", "gasoline"],
        )

    def test_only_the_two_eia_totals_each_once(self):
        cases = (
            (["distillate", "jet", "jet"], []),
            (["distillate", "gasoline"], []),
            (["distillate_jet_extra"], []),
            (["distillate"], ["jet"]),
            ([], []),
        )
        for add, subtract in cases:
            bad = copy.deepcopy(DETAIL)
            bad["series"]["distillate_jet_extra"] = {
                "id": "WD0ST_NUS_1",
                "label": "ULSD",
                "includes_spr": False,
            }
            chart = next(c for c in bad["charts"] if c["id"] == "distillate_jet")
            chart.update(add=add, subtract=subtract)
            with self.assertRaisesRegex(
                ValueError, "middle distillates must be WKJSTUS1 and/or WDISTUS1"
            ):
                us_detail.validate(bad)

    def test_combined_is_the_same_week_sum(self):
        p = "2026-10-30"
        jet, dist, both = (
            self.charts[c]["latest"] for c in ("jet", "distillate", "distillate_jet")
        )
        self.assertEqual(
            both["value"], self.values["WKJSTUS1"][p] + self.values["WDISTUS1"][p]
        )
        self.assertEqual(both["value"], jet["value"] + dist["value"])
        self.assertEqual((jet["change"], dist["change"], both["change"]), (1, -20, -19))
        self.assertEqual(both["year_change"], jet["year_change"] + dist["year_change"])
        self.assertEqual(both["year_ago_period"], "2025-10-31")
        rows = {
            c: next(r for r in self.charts[c]["rows"] if r["slot"] == p)
            for c in ("jet", "distillate", "distillate_jet")
        }
        self.assertAlmostEqual(
            rows["distillate_jet"]["average"],
            rows["jet"]["average"] + rows["distillate"]["average"],
        )
        for cid in ("jet", "distillate", "distillate_jet"):
            row = rows[cid]
            self.assertLessEqual(row["average_min"], row["average"])
            self.assertLessEqual(row["average"], row["average_max"])

    def test_seasonal_alignment_and_five_year_window(self):
        chart = self.charts["distillate_jet"]
        self.assertEqual(chart["years"], list(range(2009, 2027)))
        self.assertEqual(chart["average_years"], [2021, 2022, 2023, 2024, 2025])
        row = next(r for r in chart["rows"] if r["slot"] == "2026-10-30")
        prior = [row["periods"][str(y)] for y in range(2021, 2026)]
        self.assertEqual(
            prior,
            ["2021-10-29", "2022-10-28", "2023-10-27", "2024-11-01", "2025-10-31"],
        )
        values = [
            self.values["WKJSTUS1"][q] + self.values["WDISTUS1"][q] for q in prior
        ]
        self.assertAlmostEqual(row["average"], sum(values) / 5)
        self.assertEqual(
            (row["average_min"], row["average_max"]), (min(values), max(values))
        )
        # Distillate falls 20 kb a week, so this week is below every prior year: 0th percentile.
        self.assertEqual(self.charts["distillate"]["latest"]["percentile"], 0)
        self.assertEqual(self.charts["jet"]["latest"]["percentile"], 100)

    def test_jet_gap_drops_the_week_from_the_sum_only(self):
        values = copy.deepcopy(self.values)
        del values["WKJSTUS1"]["2026-03-06"]
        charts = {
            c["id"]: c
            for c in us_detail.build(TotalPetroleumTests.loader(values), CFG)["charts"]
        }
        self.assertIn("2026-03-06", charts["distillate_jet"]["missing_weeks"])
        self.assertNotIn("2026-03-06", charts["distillate"]["missing_weeks"])
        row = next(
            r for r in charts["distillate_jet"]["rows"] if r["slot"] == "2026-03-06"
        )
        self.assertNotIn("2026", row["values"])
        self.assertIn(
            "2026",
            next(r for r in charts["distillate"]["rows"] if r["slot"] == "2026-03-06")[
                "values"
            ],
        )

    def test_non_kb_component_is_refused(self):
        charts = {
            c["id"]: c
            for c in us_detail.build(
                TotalPetroleumTests.loader(self.values, {"WKJSTUS1": "mb"}), CFG
            )["charts"]
        }
        for cid in ("jet", "distillate_jet"):
            self.assertFalse(charts[cid]["available"])
            self.assertIn("thousand barrels", charts[cid]["reason"])
        self.assertTrue(charts["distillate"]["available"])


class CompletedYearPercentileTests(unittest.TestCase):
    """Around New Year the +/- 2-week same-season window crosses calendar years; the Big Four percentile keeps only the
    five completed years before the latest week's year."""

    @classmethod
    def setUpClass(cls):
        weeks = list(fridays(date(2019, 1, 4), date(2027, 1, 8)))
        # Each observation's value is its calendar year, so the sample's years are visible in its values.
        cls.s = SeasonalSeries(
            [Obs(d.isoformat(), float(d.year), None) for d in weeks], "weekly"
        )

    def years_in_sample(self, d, completed):
        out = set()
        for t in self.s.neighbour_dates(d, 5):
            j = self.s.find(t)
            if j is not None and (
                not completed or d.year - 5 <= self.s.dates[j].year < d.year
            ):
                out.add(self.s.dates[j].year)
        return out

    def test_late_december_excludes_the_current_year(self):
        d = date(2026, 12, 25)
        self.assertIn(
            2026, self.years_in_sample(d, False)
        )  # 2025-12-25 + 2 weeks reaches January 2026
        pct = self.s.seasonal_percentile(d, 2025.5, 5, completed_years=True)
        self.assertEqual(self.years_in_sample(d, True), {2021, 2022, 2023, 2024, 2025})
        self.assertEqual(pct["maximum"], 2025.0)
        self.assertEqual(pct["percentile"], 100.0)
        self.assertLess(
            self.s.seasonal_percentile(d, 2025.5, 5)["percentile"], 100.0
        )  # unrestricted: 2026 weeks rank above

    def test_early_january_excludes_a_sixth_year(self):
        d = date(2027, 1, 1)
        self.assertIn(2021, self.years_in_sample(d, False))
        pct = self.s.seasonal_percentile(d, 2021.5, 5, completed_years=True)
        self.assertEqual(pct["minimum"], 2022.0)
        self.assertEqual(pct["percentile"], 0.0)
        self.assertIn("(2022–2026)", pct["basis"])

    def test_default_percentile_is_unchanged(self):
        pct = self.s.seasonal_percentile(date(2026, 10, 16), 2024.0, 5)
        self.assertEqual(set(pct), {"available", "n", "percentile", "basis"})
        self.assertNotIn("(", pct["basis"])


if __name__ == "__main__":
    unittest.main()


class HistoryWindowTests(unittest.TestCase):
    """Every stored year is sent; the reference window (average, range, percentile) is fixed and independent of it."""

    START, END = date(1990, 1, 5), date(2026, 10, 30)

    @classmethod
    def values(cls, drop_years=()):
        out = {}
        for i, (sid, base) in enumerate(
            (
                ("WCESTUS1", 400_000),
                ("WCSSTUS1", 600_000),
                ("WGTSTUS1", 220_000),
                ("WDISTUS1", 120_000),
                ("WKJSTUS1", 40_000),
                ("WCRSTUS1", 1_000_000),
                ("WTTSTUS1", 1_700_000),
            )
        ):
            v = seasonal_values(
                list(fridays(cls.START, cls.END)), base=base, seed=10 + i
            )
            out[sid] = {p: x for p, x in v.items() if int(p[:4]) not in drop_years}
        return out

    @staticmethod
    def build(values, **detail):
        cfg = copy.deepcopy(CFG)
        cfg["us_detail"].update(detail)
        return {
            c["id"]: c
            for c in us_detail.build(
                lambda sid: series(sid, values[sid]) if sid in values else None, cfg
            )["charts"]
        }

    def test_all_stored_years_are_lines(self):
        charts = self.build(self.values())
        for cid, chart in charts.items():
            self.assertEqual(chart["years"], list(range(1990, 2027)), cid)
            self.assertEqual(chart["missing_years"], [], cid)

    def test_reference_statistics_do_not_depend_on_history_depth(self):
        values = self.values()
        full = self.build(values)
        short = self.build(values, history_first_year=2015)
        for cid in full:
            a, b = full[cid], short[cid]
            self.assertEqual(b["years"][0], 2015)
            self.assertEqual(a["reference"]["years"], [2021, 2022, 2023, 2024, 2025])
            self.assertEqual(a["reference"], b["reference"], cid)
            self.assertEqual(a["average_years"], a["reference"]["years"])
            for key in (
                "value",
                "average",
                "deviation",
                "percentile",
                "percentile_basis",
                "year_change",
                "change",
            ):
                self.assertEqual(a["latest"][key], b["latest"][key], f"{cid} {key}")
            self.assertIn("prior 5 years", a["reference"]["percentile_basis"])
            stats = lambda c: [
                (r["slot"], r["average"], r.get("average_min"), r.get("average_max"))
                for r in c["rows"]
                if not r["edge"]
            ]
            self.assertEqual(stats(a), stats(b), cid)

    def test_reference_window_is_the_five_years_before_the_latest_week(self):
        # Truncating history so the latest week is in 2025 moves the window to 2020-2024, whatever history is sent.
        values = {
            sid: {p: x for p, x in v.items() if p <= "2025-06-27"}
            for sid, v in self.values().items()
        }
        chart = self.build(values)["crude"]
        self.assertEqual(chart["reference"]["years"], [2020, 2021, 2022, 2023, 2024])
        row = next(r for r in chart["rows"] if r["slot"] == "2025-06-27")
        prior = [row["periods"][str(y)] for y in range(2020, 2025)]
        self.assertAlmostEqual(
            row["average"], sum(values["WCESTUS1"][p] for p in prior) / 5
        )
        self.assertNotIn("2019", [p[:4] for p in prior])

    def test_missing_calendar_year_is_reported_not_filled(self):
        values = self.values(drop_years=(2003,))
        chart = self.build(values)["gasoline"]
        self.assertNotIn(2003, chart["years"])
        self.assertEqual(chart["missing_years"], [2003])
        self.assertTrue(all("2003" not in r["values"] for r in chart["rows"]))
        # Neighbouring years keep their own weeks: nothing from 2002 or 2004 is moved into the gap.
        self.assertTrue(
            all(p[:4] == y for r in chart["rows"] for y, p in r["periods"].items())
        )
        self.assertEqual(chart["missing_weeks"][:2], ["2003-01-03", "2003-01-10"])

    def test_missing_year_inside_the_reference_window_has_no_average(self):
        chart = self.build(self.values(drop_years=(2023,)))["crude"]
        self.assertEqual(chart["reference"]["years"], [2021, 2022, 2023, 2024, 2025])
        self.assertIsNone(chart["latest"]["average"])
        # Never a four-year average under a five-year label. (Within 3 days of New Year the ±3-day alignment can match a
        # neighbouring year's week ending, the documented Inventory Intelligence convention, so those slots are excluded.)
        inner = [r for r in chart["rows"] if "2026-01-09" <= r["slot"] <= "2026-12-18"]
        self.assertEqual(len(inner), 50)
        self.assertTrue(
            all(r["average"] is None and r.get("average_min") is None for r in inner)
        )
