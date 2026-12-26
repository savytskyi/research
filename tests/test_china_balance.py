"""China crude balance (Market Pulse): unit conversion, January–February periods, gaps, duplicates, availability dates
and source selection (JODI China refinery intake is never used)."""

from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from backend.analytics.inventory_intel import api, china_balance as cb
from backend.storage.path_io import atomic_write_bytes
from tests.test_inventory_intel import CFG

BAL = CFG["china_balance"]
F = BAL["barrels_per_tonne"]
CALENDAR = {
    "2026": {
        "dates": [
            "2026-01-21",
            "2026-02-18",
            "2026-03-18",
            "2026-04-21",
            "2026-05-20",
            "2026-06-22",
            "2026-07-21",
            "2026-08-20",
            "2026-09-22",
            "2026-10-21",
            "2026-11-18",
            "2026-12-17",
        ]
    }
}


def gacc(period, tonnes, available, unit="metric_tonnes"):
    return dict(
        period=f"{period}-01",
        series="CHINA_CRUDE_OIL_IMPORTS",
        value=str(tonnes),
        canonical_unit=unit,
        available_date=available,
        published_at=available,
        availability_quality="posting date",
        source_url=f"http://customs/{period}",
        title=f"Imports {period}",
        derivation="reported_monthly",
    )


def nbs(metric, period, mt, release, kind="month", unit="Mt", status="reported"):
    return dict(
        metric=metric,
        product="crude",
        country="CN",
        period=period,
        period_kind=kind,
        value=mt,
        unit=unit,
        status=status,
        release_order=release.replace("-", ""),
        source_url=f"https://nbs/{period}",
        title=f"Energy production {period}",
        native_period_text="…",
    )


def jodi(period, kbd, flow="TOTEXPSB", unit="KBD"):
    return dict(
        REF_AREA="CN",
        TIME_PERIOD=period,
        ENERGY_PRODUCT="CRUDEOIL",
        FLOW_BREAKDOWN=flow,
        UNIT_MEASURE=unit,
        OBS_VALUE="" if kbd is None else str(kbd),
        ASSESSMENT_CODE="3",
        SOURCE_YEAR_FILE=period[:4],
    )


def month_inputs(period, imports_t, prod_mt, thr_mt, exp_kbd, gacc_day, nbs_day):
    return (
        [gacc(period, imports_t, gacc_day)],
        [
            nbs("production", period, prod_mt, nbs_day),
            nbs("throughput", period, thr_mt, nbs_day),
        ],
        [jodi(period, exp_kbd)],
    )


def run(gaccs, nbss, jodis, as_of=None, cfg=BAL):
    return cb.build(gaccs, nbss, jodis, dict(cfg, start="2019-08"), CALENDAR, as_of)


def row(result, period):
    return next(r for r in result["rows"] if r["period"] == period)


class ConversionTests(unittest.TestCase):
    def test_tonnes_and_kbd_become_mbd_over_calendar_days(self):
        g, n, j = month_inputs(
            "2026-06", 29_270_000, 18.12, 51.24, 62.0, "2026-07-22", "2026-07-17"
        )
        r = row(run(g, n, j), "2026-06")
        self.assertAlmostEqual(r["imports"], 29_270_000 * F / 30 / 1e6)
        self.assertAlmostEqual(r["production"], 18.12e6 * F / 30 / 1e6)
        self.assertAlmostEqual(r["throughput"], 51.24e6 * F / 30 / 1e6)
        self.assertAlmostEqual(r["exports"], 0.062)
        self.assertAlmostEqual(
            r["residual"],
            r["imports"] + r["production"] - r["throughput"] - r["exports"],
        )
        self.assertAlmostEqual(r["residual_mb"], r["residual"] * 30)
        self.assertAlmostEqual(
            r["residual"], -1.0014, places=4
        )  # the stored June 2026 draw
        self.assertEqual(r["inputs"]["production"][0]["native_value"], 18.12)
        self.assertEqual(r["inputs"]["production"][0]["native_unit"], "Mt")
        self.assertEqual(r["inputs"]["exports"][0]["native_unit"], "kb/d")

    def test_unexpected_units_are_rejected_not_converted(self):
        g, n, j = month_inputs(
            "2026-06", 29_270_000, 18.12, 51.24, 62.0, "2026-07-22", "2026-07-17"
        )
        g = [gacc("2026-06", 29_270, "2026-07-22", unit="10000T")]
        n[1] = nbs("throughput", "2026-06", 51_240, "2026-07-17", unit="kt")
        j = [jodi("2026-06", 62.0, unit="KBBL")]
        result = run(g, n, j)
        r = row(result, "2026-06")
        self.assertIsNone(r["imports"])
        self.assertIsNone(r["throughput"])
        self.assertIsNone(r["exports"])
        self.assertIsNone(r["residual"])
        self.assertEqual(
            {x["source"] for x in result["rejected"]}, {"GACC", "NBS", "JODI"}
        )


class JanuaryFebruaryTests(unittest.TestCase):
    def inputs(self, with_feb_imports=True):
        g = [gacc("2026-01", 48_890_000, "2026-02-06")] + (
            [gacc("2026-02", 48_050_000, "2026-03-06")] if with_feb_imports else []
        )
        n = [
            nbs("production", "2026-02", 27.0, "2026-03-17", kind=cb.JAN_FEB),
            nbs("throughput", "2026-02", 122.63, "2026-03-17", kind=cb.JAN_FEB),
        ]
        j = [jodi("2026-01", 24.0), jodi("2026-02", 24.0)]
        return g, n, j

    def test_combined_release_is_one_period_over_59_days(self):
        result = run(*self.inputs())
        periods = [r["period"] for r in result["rows"]]
        self.assertEqual(periods, ["2026-01/02"])
        self.assertNotIn("2026-01", periods)
        r = result["rows"][0]
        self.assertEqual(
            (r["kind"], r["days"], r["start"], r["end"]),
            (cb.JAN_FEB, 59, "2026-01-01", "2026-02-28"),
        )
        self.assertAlmostEqual(r["imports"], (48_890_000 + 48_050_000) * F / 59 / 1e6)
        self.assertAlmostEqual(r["throughput"], 122.63e6 * F / 59 / 1e6)
        self.assertAlmostEqual(r["exports"], 0.024)
        self.assertEqual(len(r["inputs"]["imports"]), 2)
        self.assertEqual(
            r["available_date"], "2026-04-21"
        )  # JODI February in the April release

    def test_leap_year_combined_period_has_60_days(self):
        g = [gacc("2024-01", 1, "2024-02-07"), gacc("2024-02", 1, "2024-03-07")]
        n = [
            nbs("production", "2024-02", 1.0, "2024-03-18", kind=cb.JAN_FEB),
            nbs("throughput", "2024-02", 1.0, "2024-03-18", kind=cb.JAN_FEB),
        ]
        result = run(g, n, [jodi("2024-01", 0.0), jodi("2024-02", 0.0)])
        self.assertEqual(result["rows"][0]["days"], 60)

    def test_a_missing_month_inside_the_combined_period_leaves_it_empty(self):
        result = run(*self.inputs(with_feb_imports=False))
        r = result["rows"][0]
        self.assertIsNone(r["imports"])
        self.assertIsNone(r["residual"])
        self.assertEqual(r["missing"], {"imports": "2026-02 not stored"})
        self.assertFalse(result["available"])


class GapTests(unittest.TestCase):
    def test_missing_months_are_listed_never_filled(self):
        g, n, j = [], [], []
        for period, t, day in (
            ("2024-02", 1, "2024-03-20"),
            ("2024-04", 2, "2024-05-20"),
        ):
            a, b, c = month_inputs(period, 40_000_000, 18.0, 60.0, 10.0, day, day)
            g += a
            n += b
            j += c
        result = run(g, n, j)
        self.assertEqual(
            [r["period"] for r in result["rows"]], ["2024-02", "2024-03", "2024-04"]
        )
        gap = row(result, "2024-03")
        self.assertTrue(
            all(gap[f] is None for f in cb.FLOWS + ("residual", "residual_mb"))
        )
        self.assertEqual([x["period"] for x in result["gaps"]], ["2024-03"])
        self.assertEqual(result["coverage"]["residual"]["missing"], ["2024-03"])

    def test_missing_exports_keep_flows_but_no_residual(self):
        g, n, _ = month_inputs(
            "2026-09", 37_100_000, 18.6, 57.48, None, "2026-10-27", "2026-10-20"
        )
        r = run(g, n, [jodi("2026-09", None)])["rows"][-1]
        self.assertIsNotNone(r["imports"])
        self.assertIsNotNone(r["throughput"])
        self.assertIsNone(r["residual"])
        self.assertIsNone(r["available_date"])
        self.assertIn("exports", r["missing"])

    def test_trailing_months_with_no_flow_are_dropped(self):
        g, n, j = month_inputs(
            "2026-08", 37_930_000, 18.5, 59.07, 61.0, "2026-09-18", "2026-09-16"
        )
        result = run(g, n, j + [jodi("2002-01", 50.0)])
        self.assertEqual([r["period"] for r in result["rows"]], ["2026-08"])


class DuplicateTests(unittest.TestCase):
    def test_identical_duplicates_collapse_to_the_earliest_available(self):
        g, n, j = month_inputs(
            "2026-07", 35_730_000, 18.12, 53.11, 57.0, "2026-08-18", "2026-08-19"
        )
        n.append(nbs("throughput", "2026-07", 53.11, "2026-08-25"))
        result = run(g, n, j)
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(
            row(result, "2026-07")["inputs"]["throughput"][0]["available_date"],
            "2026-08-19",
        )

    def test_conflicting_duplicates_are_listed_and_the_period_left_empty(self):
        g, n, j = month_inputs(
            "2026-07", 35_730_000, 18.12, 53.11, 57.0, "2026-08-18", "2026-08-19"
        )
        g.append(gacc("2026-07", 35_700_000, "2026-08-08"))
        result = run(g, n, j)
        self.assertIsNone(row(result, "2026-07")["imports"])
        self.assertIsNone(row(result, "2026-07")["residual"])
        self.assertEqual(result["conflicts"][0]["flow"], "imports")
        self.assertEqual(result["conflicts"][0]["values"], [35_700_000.0, 35_730_000.0])


class AvailabilityTests(unittest.TestCase):
    def test_period_is_available_on_the_latest_input_date(self):
        g, n, j = month_inputs(
            "2026-05", 33_080_000, 18.57, 53.72, 89.0, "2026-06-22", "2026-06-17"
        )
        r = row(run(g, n, j), "2026-05")
        dates = {f: r["inputs"][f][0]["available_date"] for f in cb.FLOWS}
        self.assertEqual(
            dates,
            dict(
                imports="2026-06-22",
                production="2026-06-17",
                throughput="2026-06-17",
                exports="2026-07-21",
            ),
        )
        self.assertEqual(r["available_date"], "2026-07-21")
        self.assertIn("estimated", r["inputs"]["exports"][0]["availability_quality"])

    def test_jodi_without_a_schedule_uses_the_third_month(self):
        self.assertEqual(
            cb.jodi_available("2023-05", {}),
            ("2023-08-01", cb.jodi_available("2023-05", {})[1]),
        )
        self.assertEqual(cb.jodi_available("2026-11", CALENDAR)[0], "2027-02-01")
        self.assertEqual(cb.jodi_available("2026-08", CALENDAR)[0], "2026-10-21")

    def test_as_of_drops_inputs_not_yet_public(self):
        g, n, j = month_inputs(
            "2026-05", 33_080_000, 18.57, 53.72, 89.0, "2026-06-22", "2026-06-17"
        )
        before = run(g, n, j, as_of=datetime(2026, 7, 1, tzinfo=timezone.utc))
        r = row(before, "2026-05")
        self.assertIsNotNone(r["throughput"])
        self.assertIsNone(r["exports"])
        self.assertIsNone(r["residual"])
        self.assertTrue(before["point_in_time"])
        after = run(g, n, j, as_of=datetime(2026, 7, 21, tzinfo=timezone.utc))
        self.assertIsNotNone(row(after, "2026-05")["residual"])
        none = run(g, n, j, as_of=datetime(2026, 6, 1, tzinfo=timezone.utc))
        self.assertFalse(none["available"])


class SourceSelectionTests(unittest.TestCase):
    def test_jodi_refinery_intake_and_stocks_never_enter_the_model(self):
        g, n, j = month_inputs(
            "2026-08", 37_930_000, 18.5, 59.07, 61.0, "2026-09-18", "2026-09-16"
        )
        base = run(g, n, j)
        noisy = run(
            g,
            n,
            j
            + [
                jodi("2026-08", 13247.0, flow="REFINOBS"),
                jodi("2026-08", 999.0, flow="CLOSTLV"),
                dict(jodi("2026-08", 5.0), ENERGY_PRODUCT="TOTCRUDE"),
            ],
        )
        self.assertEqual(row(base, "2026-08"), row(noisy, "2026-08"))
        self.assertAlmostEqual(
            row(base, "2026-08")["throughput"], 59.07e6 * F / 31 / 1e6
        )
        self.assertEqual(
            {s["source"] for s in base["sources"] if s["flow"] == "throughput"}, {"NBS"}
        )
        self.assertIn(
            "REFINOBS", " ".join(x["series"] for x in base["excluded_series"])
        )

    def test_nbs_imports_and_unreported_rows_are_ignored(self):
        g, n, j = month_inputs(
            "2026-08", 37_930_000, 18.5, 59.07, 61.0, "2026-09-18", "2026-09-16"
        )
        n += [
            nbs("imports", "2026-08", 1.0, "2026-09-16"),
            nbs("throughput", "2026-08", 1.0, "2026-09-16", status="quarantined"),
        ]
        result = run(g, n, j)
        self.assertAlmostEqual(
            row(result, "2026-08")["imports"], 37_930_000 * F / 31 / 1e6
        )
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(result["rejected"][0]["reason"], "status 'quarantined'")


class LabelTests(unittest.TestCase):
    def test_caveats_call_it_a_model_residual_and_name_the_missing_pieces(self):
        text = " ".join(cb.CAVEATS).lower()
        for phrase in (
            "model residual, not a reported inventory change",
            "no crude stock levels",
            "teapot",
            "customs timing",
            "missing flows",
        ):
            self.assertIn(phrase, text)
        self.assertIn(
            "refinery processing",
            run(*month_inputs("2026-08", 1, 1, 1, 1, "2026-09-18", "2026-09-16"))[
                "identity"
            ],
        )


class EndpointTests(unittest.TestCase):
    def test_endpoint_reads_clean_files_and_reports_missing_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/inventory_intel.json").write_text(json.dumps(CFG))
            with self.assertRaises(api.ApiError) as caught:
                api.handle("china_balance", {}, root)
            self.assertEqual(caught.exception.status, 503)
            g, n, j = month_inputs(
                "2026-08", 37_930_000, 18.5, 59.07, 61.0, "2026-09-18", "2026-09-16"
            )
            for name in (cb.GACC_FILE, cb.NBS_FILE, cb.JODI_FILE):
                (root / name).parent.mkdir(parents=True, exist_ok=True)
            import csv
            import io

            for name, rows in ((cb.GACC_FILE, g), (cb.JODI_FILE, j)):
                handle = io.StringIO(newline="")
                writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
                atomic_write_bytes(root / name, handle.getvalue().encode())
            (root / cb.NBS_FILE).write_text(json.dumps(dict(records=n)))
            result = api.handle("china_balance", {}, root)
            self.assertTrue(result["available"])
            self.assertEqual(result["latest_complete"], "2026-08")
            self.assertIn("china_balance", api.ENDPOINTS)


if __name__ == "__main__":
    unittest.main()
