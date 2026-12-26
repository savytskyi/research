"""Regional crude inventory comparison (inventory_intel/regional_crude.py): per-region statistics on native frequency,
unit conversion, observation alignment, missing and stale data, estimated (China) versus observed data, and the rule
that regions are never summed."""

import copy
from datetime import date, timedelta
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

from backend.analytics.inventory_intel import api, regional_crude as rc
from backend.analytics.inventory_intel.data import Obs, SeriesData
from backend.analytics.inventory_intel.seasonal import SeasonalSeries

from tests.test_eu_crude_inventories import MEMBERS, envelope, months

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/inventory_intel.json").read_text())
TODAY = date(2026, 11, 17)
COM, EME = "STKCL_EUE_NAT_CEO_DIR", "STKCL_EUE_NAT"


def monthly(values, start="2019-01"):
    """{YYYY-MM: value} -> SeasonalSeries (monthly)."""
    pts = [Obs(f"{p}-01", v, None) for p, v in sorted(values.items())]
    return SeasonalSeries(pts, "monthly")


def seasonal_value(period, level=100.0, swing=10.0, trend=0.0):
    m, y = int(period[5:7]), int(period[:4])
    return level + (swing if m in (6, 7, 8) else 0.0) + trend * (y - 2019)


def weekly_points(start, end, value=lambda d: 400.0):
    d, out = start, []
    while d <= end:
        out.append(
            Obs(
                d.isoformat(),
                value(d),
                f"{(d + timedelta(days=5)).isoformat()}T14:30:00Z",
            )
        )
        d += timedelta(days=7)
    return out


class FakeInputs:
    """Inventory Intelligence Inputs stand-in: EIA weekly crude/SPR in kb and STEO OECD in million bbl."""

    def __init__(self, crude=None, spr=None, oecd=None):
        self.problems = {}
        self.data = {}
        if crude is not None:
            self.data["crude"] = SeriesData(
                "crude", "crude", "EIA", "WCESTUS1", "weekly", "kb", crude
            )
        if spr is not None:
            self.data["spr"] = SeriesData(
                "spr", "spr", "EIA", "WCSSTUS1", "weekly", "kb", spr
            )
        if oecd is not None:
            self.data["oecd"] = SeriesData(
                "oecd",
                "oecd",
                "STEO",
                "pasc",
                "monthly",
                "million bbl",
                oecd,
                vintage={"newest_release": "2026-11"},
            )

    def metric(self, metric):
        d = self.data.get(metric["id"])
        if d is None:
            self.problems[metric["id"]] = (
                f"series {metric['id']} not in the energy catalog"
            )
        return d


class Repo:
    """Temp root with METI, ANRE and Eurostat stored files (no catalog needed: inputs are faked)."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "data/clean/asian_oil").mkdir(parents=True)
        (self.root / "data/clean/official_inventories").mkdir(parents=True)
        (self.root / "data/clean/eurostat").mkdir(parents=True)

    def meti(self, values, extra=()):
        recs = [
            dict(
                metric="stocks",
                product="crude",
                scope="meti:crude_survey",
                unit="m3 oil",
                original_unit="kl",
                value=v,
                period=p,
                release_order="2026-11-16",
                retrieved_at="2026-11-16T07:00:00+00:00",
            )
            for p, v in values.items()
        ]
        recs += list(extra)
        (self.root / rc.METI_FILE).write_text(
            json.dumps(dict(source="METI", records=recs))
        )

    def anre(self, values, code="国家備蓄/physical_原油"):
        pts = [
            dict(period=p, value=v) for p, v in sorted(values.items(), reverse=True)
        ]  # stored newest first
        doc = dict(
            retrieved_at="2026-11-15T08:00:20+00:00",
            series=[dict(code=code, unit="m3 oil", points=pts)],
        )
        (self.root / rc.ANRE_FILE).write_text(json.dumps(doc))

    def eurostat(self, start="2019-01", end="2026-07", drop=None, extra=None):
        drop, extra = drop or {}, extra or {}
        for i, geo in enumerate(MEMBERS):
            periods = [
                p for p in months(start, end) if p not in drop.get(geo, [])
            ] + extra.get(geo, [])
            flows = {
                COM: {
                    p: 100.0 + i + (20 if p[5:] in ("06", "07", "08") else 0)
                    for p in periods
                },
                EME: {p: 300.0 + i for p in periods},
            }
            (self.root / f"data/clean/eurostat/nrg_stk_oilm_{geo}.json").write_text(
                json.dumps(envelope(geo, flows))
            )

    def close(self):
        shutil.rmtree(self.root)


def china_rows(years=range(2019, 2027), last="2026-08", skip=()):
    rows = []
    for y in years:
        for k in range(11):
            period = f"{y}-01/02" if k == 0 else f"{y}-{k + 2:02d}"
            end = f"{y}-02-28" if k == 0 else f"{y}-{k + 2:02d}-28"
            if (period if k else f"{y}-01") > last or period in skip:
                continue
            residual = 1.0 if y < 2026 else -0.5
            days = 59 if k == 0 else 30
            rows.append(
                dict(
                    period=period,
                    kind="jan_feb_combined" if k == 0 else "month",
                    end=end,
                    days=days,
                    residual=residual,
                    residual_mb=residual * days,
                    available_date=f"{y}-12-01",
                )
            )
    return rows


def china_balance_result(rows):
    return dict(
        available=True,
        rows=rows,
        gaps=[],
        identity="imports + production − throughput − exports",
        caveats=["a", "b", "c", "d"],
    )


class StatisticsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(CFG)

    def test_monthly_deviation_percentile_change_and_ytd(self):
        vals = {p: seasonal_value(p) for p in months("2019-01", "2026-07")}
        vals["2026-07"] = 80.0
        s = monthly(vals)
        st = rc.stats_at(s, len(s.points) - 1, self.cfg)
        self.assertEqual(st["period_label"], "2026-07")
        self.assertAlmostEqual(st["average"], 110.0)  # July in 2021–2025
        self.assertAlmostEqual(st["deviation"], -30.0)
        self.assertAlmostEqual(st["deviation_pct"], -30 / 110 * 100)
        self.assertEqual(st["percentile"], 0.0)
        self.assertEqual(st["level_class"], "below")
        self.assertEqual(st["range_position"], "below")
        self.assertAlmostEqual(st["change"], 80.0 - 110.0)
        self.assertEqual(st["ytd_base"], "2025-12-01")
        self.assertAlmostEqual(st["ytd_change"], 80.0 - 100.0)
        self.assertEqual(st["trend"]["periods"], 3)

    def test_missing_previous_month_and_december_are_never_filled(self):
        vals = {
            p: seasonal_value(p)
            for p in months("2019-01", "2026-07")
            if p not in ("2026-06", "2025-12")
        }
        s = monthly(vals)
        st = rc.stats_at(s, len(s.points) - 1, self.cfg)
        self.assertIsNone(st["change"])
        self.assertIn("2026-06-01 not reported", st["change_reason"])
        self.assertIsNone(st["ytd_change"])
        self.assertEqual(st["ytd_reason"], "no end-2025 observation")

    def test_seasonal_average_needs_all_five_prior_years(self):
        vals = {
            p: seasonal_value(p) for p in months("2019-01", "2026-07") if p != "2023-07"
        }
        s = monthly(vals)
        st = rc.stats_at(s, len(s.points) - 1, self.cfg)
        self.assertIsNone(st["average"])
        self.assertIsNone(st["deviation_pct"])
        self.assertIn("4 of 5", st["seasonal_reason"])

    def test_weekly_ytd_uses_last_week_of_previous_year(self):
        pts = weekly_points(date(2019, 1, 4), date(2026, 11, 6))
        s = SeasonalSeries(pts, "weekly")
        i = rc.ytd_base(s, len(pts) - 1)
        self.assertEqual(s.dates[i], date(2025, 12, 26))

    def test_common_month_weekly_uses_week_nearest_month_end_and_monthly_the_month(
        self,
    ):
        s = SeasonalSeries(weekly_points(date(2019, 1, 4), date(2026, 11, 6)), "weekly")
        i, week = rc.at_month(s, "2026-07")
        self.assertEqual(week, "2026-07-31")
        m = monthly({p: 1.0 for p in months("2019-01", "2026-07")})
        self.assertEqual(rc.at_month(m, "2026-07"), (len(m.points) - 1, None))
        self.assertEqual(
            rc.at_month(m, "2026-08"), (None, None)
        )  # never a later observation than exists

    def test_trend_labels(self):
        th = self.cfg["thresholds"]
        self.assertEqual(rc.vs_normal_class(-1.2, th), "tighter")
        self.assertEqual(rc.vs_normal_class(0.5, th), "in_line")
        self.assertEqual(rc.vs_normal_class(None, th), "unknown")
        self.assertEqual(rc.level_class(None, None, th), "unknown")
        self.assertEqual(rc.level_class(85, 1, th), "above")


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.rcfg = CFG["regional_crude"]
        self.jp = next(r for r in self.rcfg["regions"] if r["id"] == "japan")

    def tearDown(self):
        self.repo.close()

    def test_meti_kilolitres_to_million_barrels_and_latest_release(self):
        old = dict(
            metric="stocks",
            product="crude",
            scope="meti:crude_survey",
            unit="m3 oil",
            original_unit="kl",
            value=1.0,
            period="2026-09",
            release_order="2026-10-01",
        )
        self.repo.meti({"2026-08": 10_000_000.0, "2026-09": 2_000_000.0}, extra=[old])
        s, problem = rc.meti_series(self.repo.root, self.rcfg, self.jp["commercial"])
        self.assertIsNone(problem)
        self.assertEqual([p.period for p in s.points], ["2026-08-01", "2026-09-01"])
        self.assertAlmostEqual(
            s.points[0].value, 62.8981
        )  # 10 million kl x 6.28981 bbl/kl
        self.assertAlmostEqual(
            s.points[1].value, 2 * 6.28981
        )  # the later release wins over the older vintage
        self.assertEqual(s.published["2026-09-01"], date(2026, 11, 16))

    def test_meti_unexpected_unit_is_refused(self):
        bad = dict(
            metric="stocks",
            product="crude",
            scope="meti:crude_survey",
            unit="kt",
            original_unit="t",
            value=1.0,
            period="2026-09",
        )
        self.repo.meti({}, extra=[bad])
        with self.assertRaises(rc.InputError):
            rc.meti_series(self.repo.root, self.rcfg, self.jp["commercial"])

    def test_anre_points_sorted_and_only_latest_has_a_capture_date(self):
        self.repo.anre({"2026-07": 30_000_000.0, "2026-08": 28_900_000.0})
        s, problem = rc.anre_series(self.repo.root, self.rcfg, self.jp["strategic"])
        self.assertIsNone(problem)
        self.assertEqual([p.period for p in s.points], ["2026-07-01", "2026-08-01"])
        self.assertAlmostEqual(s.points[-1].value, 28.9 * 6.28981)
        self.assertIsNone(s.published["2026-07-01"])
        self.assertEqual(s.published["2026-08-01"], date(2026, 11, 15))

    def test_missing_files_are_reported_not_zero(self):
        s, problem = rc.meti_series(self.repo.root, self.rcfg, self.jp["commercial"])
        self.assertIsNone(s)
        self.assertIn("not stored", problem)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.repo.eurostat(extra={g: ["2026-08"] for g in MEMBERS if g != "RO"})
        self.repo.meti(
            {
                p: 10_000_000.0 + (1_000_000 if p[5:] in ("06", "07") else 0)
                for p in months("2019-01", "2026-09")
            }
        )
        self.repo.anre(
            {
                p: 45_000_000.0 if p < "2026-01" else 30_000_000.0
                for p in months("2019-01", "2026-08")
            }
        )
        self.cfg = copy.deepcopy(CFG)
        crude = weekly_points(
            date(2019, 1, 4),
            date(2026, 11, 6),
            lambda d: 430_000.0 if d.year < 2026 else 400_000.0,
        )
        spr = weekly_points(
            date(2019, 1, 4),
            date(2026, 11, 6),
            lambda d: 400_000.0 if d.year < 2026 else 280_000.0,
        )
        oecd = [Obs(f"{p}-01", 2800.0, None) for p in months("2019-01", "2026-10")]
        self.inputs = FakeInputs(crude, spr, oecd)
        patcher = mock.patch.object(
            rc.china_balance, "load", return_value=china_balance_result(china_rows())
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.repo.close()

    def build(self, today=TODAY):
        return rc.build(self.repo.root, self.cfg, self.inputs, today=today)

    def region(self, r, rid):
        return next(x for x in r["regions"] if x["id"] == rid)

    def test_rows_scopes_and_native_frequency(self):
        r = self.build()
        self.assertEqual(
            [x["id"] for x in r["regions"]], ["us", "eu", "japan", "china"]
        )
        us, eu, jp = (self.region(r, k) for k in ("us", "eu", "japan"))
        self.assertEqual(us["commercial"]["frequency"], "weekly")
        self.assertEqual(eu["commercial"]["frequency"], "monthly")
        self.assertEqual(jp["commercial"]["frequency"], "monthly")
        self.assertAlmostEqual(us["commercial"]["latest"]["value"], 400.0)  # kb -> mb
        self.assertAlmostEqual(us["commercial"]["latest"]["deviation"], -30.0)
        # EU-27: the sum of all members in kt x 7.32 / 1000; 2026-08 lacks RO, so July stays the latest month.
        self.assertEqual(eu["commercial"]["latest"]["period_label"], "2026-07")
        expected_kt = sum(120.0 + i for i in range(27))
        self.assertAlmostEqual(
            eu["commercial"]["latest"]["value"], expected_kt * 7.32 / 1000
        )
        self.assertTrue(
            any("2026-08 lacks RO" in n for n in eu["commercial"]["quality"]["notes"])
        )
        # Weekly charts stay weekly, monthly charts stay monthly: no manufactured weeks.
        self.assertGreaterEqual(len(us["commercial"]["chart"]["rows"]), 52)
        self.assertEqual(len(eu["commercial"]["chart"]["rows"]), 12)

    def test_regions_are_never_summed(self):
        r = self.build()
        text = json.dumps(r)
        for key in ('"total"', '"global"', '"sum"'):
            self.assertNotIn(key, text)
        self.assertNotIn("oecd", [x["id"] for x in r["regions"]])
        self.assertIn("Context only", r["oecd"]["note"])

    def test_china_is_estimated_without_a_level(self):
        cn = self.region(self.build(), "china")
        self.assertEqual(cn["commercial"]["kind"], "estimated")
        self.assertFalse(cn["commercial"]["level"]["available"])
        self.assertNotIn("value", cn["commercial"]["latest"])
        self.assertEqual(cn["commercial"]["quality"]["status"], "estimated")
        L = cn["commercial"]["latest"]
        self.assertEqual(L["period"], "2026-08")
        self.assertAlmostEqual(L["norm"], 1.0)
        self.assertAlmostEqual(L["ytd_mb"], -0.5 * (59 + 30 * 6))
        self.assertEqual(
            cn["commercial"]["chart"]["rows"][0]["label"], "Jan–Feb"
        )  # combined period stays one slot
        self.assertFalse(cn["strategic"]["available"])
        # China is excluded from the breadth count.
        breadth = next(
            i for i in self.build()["interpretation"] if i["kind"] == "breadth"
        )
        self.assertIn("China has no observed stock level", breadth["text"])

    def test_china_norm_needs_four_of_five_years(self):
        rows = china_rows(skip=("2021-08", "2022-08"))
        with mock.patch.object(
            rc.china_balance, "load", return_value=china_balance_result(rows)
        ):
            L = self.region(self.build(), "china")["commercial"]["latest"]
        self.assertIsNone(L["norm"])
        self.assertIn("3 of 5", L["norm_reason"])
        self.assertIsNone(L["ytd_norm_mb"])

    def test_common_month_aligns_to_the_oldest_latest_month(self):
        r = self.build()
        common = r["common"]["commercial"]
        self.assertEqual(
            common["month"], "2026-07"
        )  # EU-27 July; Japan has September, the US November
        us = next(x for x in common["rows"] if x["id"] == "us")
        self.assertEqual(us["period_label"], "week ending 2026-07-31")
        jp = next(x for x in common["rows"] if x["id"] == "japan")
        self.assertEqual(jp["period"], "2026-07-01")

    def test_stale_data_is_flagged(self):
        r = self.build(today=date(2027, 3, 1))
        eu = self.region(r, "eu")["commercial"]
        self.assertTrue(eu["freshness"]["stale"])
        self.assertEqual(eu["quality"]["status"], "stale")
        self.assertEqual(eu["freshness"]["period_end"], "2026-07-31")
        self.assertEqual(
            eu["freshness"]["age_days"], (date(2027, 3, 1) - date(2026, 7, 31)).days
        )

    def test_missing_region_input_is_unavailable_not_zero(self):
        (self.repo.root / rc.METI_FILE).unlink()
        jp = self.region(self.build(), "japan")
        self.assertFalse(jp["commercial"]["available"])
        self.assertIn("not stored", jp["commercial"]["reason"])
        self.assertTrue(jp["strategic"]["available"])
        self.assertTrue(
            all(
                x["id"] != "japan" for x in self.build()["common"]["commercial"]["rows"]
            )
        )

    def test_interpretation_describes_breadth_and_strategic_divergence(self):
        notes = {i["kind"]: i["text"] for i in self.build()["interpretation"]}
        self.assertIn("United States", notes["levels"])
        self.assertIn("Concentrated", notes["breadth"])
        self.assertIn("Levels:", notes["strategic"])
        for text in notes.values():
            for word in ("buy", "sell", "long ", "short "):
                self.assertNotIn(word, text.lower())

    def test_tightness_score_is_untouched(self):
        # The comparison never feeds the Inventory Tightness weights.
        from backend.analytics.inventory_intel import analysis

        self.assertEqual(
            analysis.TIGHTNESS_WEIGHTS,
            {
                "crude": 1.0,
                "cushing": 0.8,
                "gasoline": 0.6,
                "distillate": 0.6,
                "oecd": 0.8,
            },
        )


class ApiTests(unittest.TestCase):
    def test_no_point_in_time_view(self):
        with self.assertRaisesRegex(api.ApiError, "no as_of view"):
            api.handle("regional_crude", {"as_of": "2026-10-01"})

    def test_endpoint_registered(self):
        self.assertIn("regional_crude", api.ENDPOINTS)
        ts = (ROOT / "frontend/server/research/inventoryIntel.ts").read_text()
        self.assertIn("'regional_crude'", ts)

    def test_config_validation(self):
        bad = copy.deepcopy(CFG["regional_crude"])
        bad["window"] = 10
        with self.assertRaises(ValueError):
            rc.validate(bad)
        bad = copy.deepcopy(CFG["regional_crude"])
        bad["regions"] = bad["regions"][::-1]
        with self.assertRaises(ValueError):
            rc.validate(bad)


if __name__ == "__main__":
    unittest.main()
