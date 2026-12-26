"""CFTC / ICE futures-and-options combined COT reports (cftc/_sync.py, cftc/43_sync_combined.py).

Combined reports already contain the futures positions (options enter as delta-adjusted futures
equivalents), so they are kept in their own raw, manifest and clean files and must never be added
to, or substituted for, the futures-only reports.
"""

import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import requests
import pytest

from backend.analytics.asof import current_trading_snapshot
from backend.collectors.cftc import _sync as cot_sync
from backend.common import common
from backend.common.snapshots import capture
from backend.markets.energy.adapters import cot_loader
from backend.markets.energy.pit import HistoricalAvailabilityError, as_of
from backend.markets.energy.store import Store
from backend.storage import path_io
from storage_seed import seed_csv, seed_text

ROOT = Path(__file__).resolve().parents[1]
UNIT = "(CONTRACTS OF 1,000 BARRELS)"
WTI = "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE"
BRENT_FUT = "ICE Brent Crude Futures - ICE Futures Europe"
BRENT_FO = "ICE Brent Crude Futures and Options - ICE Futures Europe"


def cot_row(
    date,
    name=WTI,
    code="067651",
    flag="Combined",
    oi=1000,
    mm_long=300,
    mm_short=100,
    **extra,
):
    """One disaggregated row whose categories close the open-interest identity."""
    row = {
        "Market_and_Exchange_Names": name,
        "Report_Date_as_YYYY-MM-DD": date,
        "CFTC_Contract_Market_Code": code,
        "Open_Interest_All": oi,
        "Prod_Merc_Positions_Long_All": 100,
        "Prod_Merc_Positions_Short_All": 300,
        "Swap_Positions_Long_All": 100,
        "Swap__Positions_Short_All": 150,
        "Swap__Positions_Spread_All": 50,
        "M_Money_Positions_Long_All": mm_long,
        "M_Money_Positions_Short_All": mm_short,
        "M_Money_Positions_Spread_All": 40,
        "Other_Rept_Positions_Long_All": 120,
        "Other_Rept_Positions_Short_All": 80,
        "Other_Rept_Positions_Spread_All": 30,
        "NonRept_Positions_Long_All": 60,
        "NonRept_Positions_Short_All": 50,
        "Contract_Units": UNIT,
        "FutOnly_or_Combined": flag,
    }
    row.update(extra)
    return row


def zipped(rows):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("c_year.txt", pd.DataFrame(rows).to_csv(index=False))
    return payload.getvalue()


class IsolatedData(unittest.TestCase):
    """Temporary DATA / STATE / CONFIG, with the real market configs copied in."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.state, self.config = (
            root / "data",
            root / "state",
            root / "config",
        )
        for path in (self.data / "clean" / "cftc", self.state, self.config):
            path.mkdir(parents=True)
        for name in ("cftc_markets.json", "cftc_combined_markets.json"):
            (self.config / name).write_text((ROOT / "config" / name).read_text())
        self.patches = [
            patch.object(cot_sync, "DATA", self.data),
            patch.object(cot_sync, "STATE", self.state),
            patch.object(cot_sync, "CONFIG", self.config),
            patch.object(cot_sync, "append_run_log"),
            patch.object(cot_sync, "print_summary"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in self.patches:
            item.stop()
        self.tmp.cleanup()

    def clean(self, name):
        return self.data / "clean" / "cftc" / name


class ReportParsingTests(unittest.TestCase):
    def test_combined_archive_parses_with_official_date_column(self):
        frame = cot_sync._read_cftc_zip(zipped([cot_row("2026-11-03")]))
        self.assertEqual(cot_sync._date_column(frame), "Report_Date_as_YYYY-MM-DD")
        self.assertIs(
            cot_sync._require_report(frame, cot_sync.FUTURES_OPTIONS_COMBINED, "t"),
            frame,
        )

    def test_swapped_archive_is_rejected_both_ways(self):
        futures = cot_sync._read_cftc_zip(
            zipped([cot_row("2026-11-03", flag="FutOnly")])
        )
        combined = cot_sync._read_cftc_zip(
            zipped([cot_row("2026-11-03", flag="Combined")])
        )
        with self.assertRaisesRegex(
            RuntimeError, "not a disaggregated_futures_options_combined"
        ):
            cot_sync._require_report(
                futures, cot_sync.FUTURES_OPTIONS_COMBINED, "cftc_combined"
            )
        with self.assertRaisesRegex(RuntimeError, "not a disaggregated_futures_only"):
            cot_sync._require_report(combined, cot_sync.FUTURES_ONLY, "cftc")

    def test_urls_are_the_official_combined_archives(self):
        self.assertEqual(
            cot_sync.CFTC_COMBINED_URL.format(year=2026),
            "https://www.cftc.gov/files/dea/history/com_disagg_txt_2026.zip",
        )
        self.assertTrue(
            cot_sync.CFTC_COMBINED_BASELINE_URL.endswith(
                "com_disagg_txt_hist_2006_2016.zip"
            )
        )
        self.assertIn("fut_disagg", cot_sync.CFTC_URL)


class MarketConfigTests(unittest.TestCase):
    def test_combined_markets_are_separate_from_futures_only(self):
        futures = common.load_json(ROOT / "config" / "cftc_markets.json")
        combined = common.load_json(ROOT / "config" / "cftc_combined_markets.json")
        # The model pipeline, as-of snapshot and validators iterate cftc_markets.json: no combined entry there.
        self.assertTrue(
            all(cfg["report"] == cot_sync.FUTURES_ONLY for cfg in futures.values())
        )
        self.assertFalse(set(futures) & set(combined))
        for name, cfg in combined.items():
            self.assertEqual(cfg["report"], cot_sync.FUTURES_OPTIONS_COMBINED, name)
            pair = futures[cfg["futures_only_series"]]
            self.assertEqual(pair["source"], cfg["source"], name)
            if cfg["source"] == "CFTC":
                self.assertEqual(
                    pair["contract_market_code"], cfg["contract_market_code"], name
                )

    def test_wrong_report_for_a_market_is_refused(self):
        with patch.object(cot_sync, "CONFIG", ROOT / "config"):
            with self.assertRaises(KeyError):
                cot_sync._market_config("cl_nymex_fo", cot_sync.FUTURES_ONLY)
            with self.assertRaises(KeyError):
                cot_sync._market_config("cl_nymex", cot_sync.FUTURES_OPTIONS_COMBINED)


class SelectionTests(unittest.TestCase):
    brent_cfg = {"market_name": BRENT_FO, "market_names": [BRENT_FO, BRENT_FUT]}

    def ice_frame(self, rows):
        frame = pd.DataFrame(rows)
        frame["observation_date"] = frame["Report_Date_as_YYYY-MM-DD"]
        return frame

    def test_ice_combined_follows_the_2013_rename_and_skips_futures_only_rows(self):
        frame = self.ice_frame(
            [
                cot_row("2013-03-05", BRENT_FUT, "", "FutOnly", oi=900),
                cot_row("2013-03-05", BRENT_FUT, "", "Combined", oi=1100),
                cot_row("2013-03-12", BRENT_FUT, "", "FutOnly", oi=950),
                cot_row("2013-03-12", BRENT_FO, "", "Combined", oi=1200),
            ]
        )
        combined = cot_sync.select_market_rows(
            frame, self.brent_cfg, "ICE", cot_sync.FUTURES_OPTIONS_COMBINED
        )
        self.assertEqual(combined["Open_Interest_All"].tolist(), [1100, 1200])
        futures = cot_sync.select_market_rows(
            frame, {"market_name": BRENT_FUT}, "ICE", cot_sync.FUTURES_ONLY
        )
        self.assertEqual(futures["Open_Interest_All"].tolist(), [900, 950])

    def test_two_combined_names_on_one_date_is_an_error_not_a_choice(self):
        frame = self.ice_frame(
            [
                cot_row("2013-03-12", BRENT_FUT, "", "Combined"),
                cot_row("2013-03-12", BRENT_FO, "", "Combined"),
            ]
        )
        with self.assertRaisesRegex(RuntimeError, "more than one market name"):
            cot_sync.select_market_rows(
                frame, self.brent_cfg, "ICE", cot_sync.FUTURES_OPTIONS_COMBINED
            )

    def test_cftc_selection_by_code_keeps_only_the_requested_report(self):
        frame = self.ice_frame(
            [
                cot_row("2026-11-03", flag="Combined", oi=2650948, code=67651),
                cot_row("2026-11-03", flag="FutOnly", oi=1908732, code="067651"),
                cot_row("2026-11-03", name="OTHER", code="067411", flag="Combined"),
            ]
        )
        rows = cot_sync.select_market_rows(
            frame,
            {"contract_market_code": "067651"},
            "CFTC",
            cot_sync.FUTURES_OPTIONS_COMBINED,
        )
        self.assertEqual(rows["Open_Interest_All"].tolist(), [2650948])


class CollectorTests(IsolatedData):
    def fake_get(self, archives):
        def get(url, timeout=None):
            if url not in archives:
                error = requests.HTTPError("404")
                error.response = SimpleNamespace(status_code=404)
                raise error
            return SimpleNamespace(content=archives[url])

        return get

    def run_combined(self, archives, today, *, full=False):
        clock = SimpleNamespace(now=lambda: today)
        with (
            patch.object(cot_sync, "get", side_effect=self.fake_get(archives)),
            patch.object(cot_sync, "datetime", clock),
            patch.object(cot_sync, "CFTC_START_YEAR", 2025),
            patch.object(
                cot_sync, "settings", return_value={"request_timeout_seconds": 5}
            ),
        ):
            cot_sync._sync_year_files(
                "CFTC",
                cot_sync.CFTC_COMBINED_URL,
                2025,
                ".zip",
                cot_sync._read_cftc_zip,
                full=full,
                baseline_url=cot_sync.CFTC_COMBINED_BASELINE_URL,
                file_key="cftc_combined",
                dataset=cot_sync.FUTURES_OPTIONS_COMBINED,
                report=cot_sync.FUTURES_OPTIONS_COMBINED,
            )

    def test_combined_files_never_touch_the_futures_only_paths(self):
        futures_clean = self.clean("cftc_disaggregated_all.csv")
        seed_text(futures_clean, "sentinel\n")
        archives = {
            cot_sync.CFTC_COMBINED_BASELINE_URL: zipped([cot_row("2016-12-27")]),
            cot_sync.CFTC_COMBINED_URL.format(year=2025): zipped(
                [cot_row("2025-12-30")]
            ),
            cot_sync.CFTC_COMBINED_URL.format(year=2026): zipped(
                [cot_row("2026-01-06")]
            ),
        }
        self.run_combined(archives, datetime(2026, 2, 1))
        out = path_io.read_dataset_csv(
            self.clean("cftc_combined_disaggregated_all.csv")
        )
        self.assertEqual(
            out["observation_date"].tolist(), ["2016-12-27", "2025-12-30", "2026-01-06"]
        )
        self.assertEqual(set(out["FutOnly_or_Combined"]), {"Combined"})
        self.assertEqual(cot_sync.print_summary.call_args.kwargs["new_rows"], 3)
        self.run_combined(archives, datetime(2026, 2, 1))
        self.assertEqual(cot_sync.print_summary.call_args.kwargs["new_rows"], 0)
        self.assertEqual(path_io.read_data_bytes(futures_clean), b"sentinel\n")
        self.assertTrue(
            (self.data / "raw" / "cftc" / "cftc_combined" / "cot_2026.zip").exists()
        )
        self.assertFalse((self.data / "raw" / "cftc" / "cftc").exists())
        manifest = json.loads(
            (self.state / "cftc_combined_cot_manifest.json").read_text()
        )
        self.assertEqual(set(manifest["files"]), {"baseline", "2025", "2026"})
        self.assertFalse((self.state / "cftc_cot_manifest.json").exists())

    def test_unpublished_new_year_is_skipped_in_january_only(self):
        archives = {
            cot_sync.CFTC_COMBINED_BASELINE_URL: zipped([cot_row("2016-12-27")]),
            cot_sync.CFTC_COMBINED_URL.format(year=2025): zipped(
                [cot_row("2025-12-30")]
            ),
        }
        self.run_combined(
            archives, datetime(2026, 1, 3)
        )  # first report of 2026 not out yet
        out = path_io.read_dataset_csv(
            self.clean("cftc_combined_disaggregated_all.csv")
        )
        self.assertEqual(out["observation_date"].max(), "2025-12-30")
        with self.assertRaises(
            requests.HTTPError
        ):  # a missing current-year file later is a failure
            self.run_combined(archives, datetime(2026, 3, 3))

    def test_a_futures_only_archive_under_the_combined_url_fails_before_saving(self):
        archives = {
            cot_sync.CFTC_COMBINED_BASELINE_URL: zipped(
                [cot_row("2016-12-27", flag="FutOnly")]
            )
        }
        with self.assertRaisesRegex(
            RuntimeError, "not a disaggregated_futures_options_combined"
        ):
            self.run_combined(archives, datetime(2026, 2, 1))
        self.assertFalse(
            (self.data / "raw" / "cftc" / "cftc_combined" / "cot_baseline.zip").exists()
        )


@pytest.mark.integration
class ArchiveCoverageTests(IsolatedData):
    fake_get = CollectorTests.fake_get
    run_combined = CollectorTests.run_combined

    date = datetime(2026, 12, 17)
    year_url = cot_sync.CFTC_COMBINED_URL.format(year=2026)
    baseline = cot_sync.CFTC_COMBINED_BASELINE_URL

    def setUp(self):
        super().setUp()
        self.now_rows = [
            cot_row("2026-12-01"),
            cot_row("2026-12-08"),
            cot_row("2026-12-08", name="OTHER", code="067411"),
        ]
        self.archives = {
            self.baseline: zipped([cot_row("2016-12-20"), cot_row("2016-12-27")]),
            cot_sync.CFTC_COMBINED_URL.format(year=2025): zipped(
                [cot_row("2025-12-30")]
            ),
            self.year_url: zipped(self.now_rows),
        }
        self.output = self.clean("cftc_combined_disaggregated_all.csv")
        self.raw = self.data / "raw/cftc/cftc_combined"
        self.manifest = self.state / "cftc_combined_cot_manifest.json"

    def test_shorter_archives_with_same_latest_date_are_quarantined(self):
        self.run_combined(self.archives, self.date)
        cot_sync.extract_market("cl_nymex_fo", cot_sync.FUTURES_OPTIONS_COMBINED)
        dates = self.clean("cl_nymex_fo.csv")
        before = tuple(
            path_io.read_data_bytes(p) for p in (self.output, dates, self.manifest)
        )
        for url, subset in (
            (self.year_url, self.now_rows[1:]),
            (self.year_url, self.now_rows[:2]),
            (self.baseline, [cot_row("2016-12-27")]),
        ):
            with self.subTest(url=url, subset=subset):
                candidate = zipped(subset)
                with self.assertRaisesRegex(ValueError, "historical coverage loss"):
                    self.run_combined(
                        {**self.archives, url: candidate}, self.date, full=True
                    )
                self.assertEqual(
                    tuple(
                        path_io.read_data_bytes(p)
                        for p in (self.output, dates, self.manifest)
                    ),
                    before,
                )
                key = "baseline" if url == self.baseline else "2026"
                immutable = self.data / "raw/cftc/snapshots"
                for expected in (self.archives[url], candidate):
                    saved = immutable / f"{cot_sync.sha256_bytes(expected)}.bin"
                    self.assertEqual(saved.read_bytes(), expected)
                self.assertEqual(
                    (self.raw / f"cot_{key}.zip").read_bytes(), self.archives[url]
                )

    def test_correction_recovers_after_interrupted_aggregate_write(self):
        self.run_combined(self.archives, self.date)
        corrected = zipped(
            [dict(self.now_rows[0], Open_Interest_All=1200), *self.now_rows[1:]]
        )
        with patch.object(
            cot_sync, "atomic_write_csv", side_effect=OSError("interrupted")
        ):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.run_combined(
                    {**self.archives, self.year_url: corrected}, self.date
                )
        self.assertTrue(json.loads(self.manifest.read_text())["pending"])
        self.assertEqual(
            (self.raw / "cot_2026.zip").read_bytes(), self.archives[self.year_url]
        )
        # The next fetch fails. The accepted correction must still be projected from
        # the pending manifest's archived bytes before contacting the publisher.
        with self.assertRaises(requests.HTTPError):
            self.run_combined({}, self.date)
        self.assertNotIn("pending", json.loads(self.manifest.read_text()))
        self.assertEqual((self.raw / "cot_2026.zip").read_bytes(), corrected)
        frame = path_io.read_dataset_csv(self.output)
        self.assertEqual(
            frame.loc[
                frame.observation_date.eq("2026-12-01"), "Open_Interest_All"
            ].item(),
            1200,
        )

    def test_reviewed_publisher_notice_allows_only_the_evidenced_withdrawal(self):
        self.run_combined(self.archives, self.date)
        report = cot_sync.FUTURES_OPTIONS_COMBINED
        cot_sync.extract_market("cl_nymex_fo", report)
        candidate = zipped(self.now_rows[1:])
        receipt = capture(
            self.data.parent,
            "cftc",
            "withdrawal_notices",
            b"2026-12-01 WTI row withdrawn",
            "https://www.cftc.gov/withdrawal-fixture",
        )
        (self.config / "cot_withdrawals.json").write_text(
            json.dumps(
                {
                    "cftc_combined": [
                        {
                            "archive": "2026",
                            "sha256": cot_sync.sha256_bytes(candidate),
                            "evidence_receipt": receipt,
                            "rows": [["code:067651", "2026-12-01", "combined"]],
                        }
                    ],
                }
            )
        )
        self.run_combined({**self.archives, self.year_url: candidate}, self.date)
        self.assertNotIn(
            "2026-12-01",
            cot_sync.extract_market("cl_nymex_fo", report).observation_date.tolist(),
        )

    def test_aggregate_and_normalization_reject_loss_without_a_raw_predecessor(self):
        self.run_combined(self.archives, self.date)
        report = cot_sync.FUTURES_OPTIONS_COMBINED
        cot_sync.extract_market("cl_nymex_fo", report)
        (self.raw / "cot_2026.zip").unlink()
        self.manifest.unlink()
        shortened = zipped(self.now_rows[1:])
        with self.assertRaisesRegex(ValueError, "historical coverage loss"):
            self.run_combined({**self.archives, self.year_url: shortened}, self.date)
        self.assertFalse((self.raw / "cot_2026.zip").exists())
        frame = path_io.read_dataset_csv(self.output)
        seed_csv(self.output, frame.loc[~frame.observation_date.eq("2026-12-01")])
        with self.assertRaisesRegex(ValueError, "historical coverage loss"):
            cot_sync.extract_market("cl_nymex_fo", report)

    def test_catalog_refuses_a_shortened_normalized_input(self):
        normal = self.clean("cl_nymex.csv")
        rows = [dict(row, FutOnly_or_Combined="FutOnly") for row in self.now_rows[:2]]
        frame = pd.DataFrame(rows)
        frame["observation_date"] = frame["Report_Date_as_YYYY-MM-DD"]
        seed_csv(self.clean("cftc_disaggregated_all.csv"), frame)
        out = cot_sync.extract_market("cl_nymex")
        store = Store(self.data.parent)
        loader = cot_loader("cl_nymex")
        self.assertTrue(store.ingest("CFTC", "cl_nymex", loader, normal))
        seed_csv(normal, out.iloc[1:])
        self.assertFalse(store.ingest("CFTC", "cl_nymex", loader, normal))
        with store.read() as con:
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 20
            )


class ExtractionTests(IsolatedData):
    dates = ["2026-10-13", "2026-10-20", "2026-11-03", "2026-11-10"]  # 27 Oct missing

    def write_cftc(self, flag, file, oi):
        rows = [
            cot_row(d, flag=flag, oi=oi, mm_long=300 + 10 * i, mm_short=100 + 5 * i)
            for i, d in enumerate(self.dates)
        ]
        frame = pd.DataFrame(rows)
        frame["observation_date"] = frame["Report_Date_as_YYYY-MM-DD"]
        seed_csv(self.clean(file), frame)

    def test_combined_series_units_changes_and_missing_week(self):
        self.write_cftc("Combined", "cftc_combined_disaggregated_all.csv", oi=1400)
        out = cot_sync.extract_market("cl_nymex_fo", cot_sync.FUTURES_OPTIONS_COMBINED)
        self.assertEqual(set(out["report"]), {cot_sync.FUTURES_OPTIONS_COMBINED})
        self.assertEqual(set(out["unit"]), {UNIT})
        self.assertEqual(out["managed_money_net"].tolist(), [200, 205, 210, 215])
        # A week-over-week change is never computed across the missing 27 Oct report.
        changes = out["managed_money_net_wow_change"].tolist()
        self.assertTrue(pd.isna(changes[0]))
        self.assertEqual(changes[1], 5)
        self.assertTrue(pd.isna(changes[2]))
        self.assertEqual(changes[3], 5)
        self.assertEqual(out["estimated_release_date"].tolist()[2], "2026-11-06")
        self.assertTrue(path_io.data_exists(self.clean("cl_nymex_fo.csv")))
        self.assertFalse(path_io.data_exists(self.clean("cl_nymex.csv")))

    def test_futures_only_output_keeps_its_schema(self):
        self.write_cftc("FutOnly", "cftc_disaggregated_all.csv", oi=1000)
        out = cot_sync.extract_market("cl_nymex")
        self.assertNotIn("report", out.columns)
        self.assertEqual(out["open_interest"].tolist(), [1000] * 4)

    def test_revision_timestamps_follow_values_and_derived_changes(self):
        self.dates = (
            pd.date_range("2025-11-18", periods=54, freq="W-TUE")
            .strftime("%Y-%m-%d")
            .tolist()
        )
        original_at = "2026-11-26T21:00:00Z"
        revision_at = "2026-12-01T21:00:00Z"
        retry_at = "2026-12-02T21:00:00Z"
        file = "cftc_disaggregated_all.csv"
        self.write_cftc("FutOnly", file, oi=1000)

        def extract(at):
            with patch.object(cot_sync, "utc_now", return_value=at):
                return cot_sync.extract_market("cl_nymex")

        original = extract(original_at)
        self.assertTrue(original["revision_first_seen_at"].eq(original_at).all())
        pd.testing.assert_frame_equal(original, extract(retry_at))
        frame = path_io.read_dataset_csv(self.clean(file))
        frame.loc[51, "M_Money_Positions_Long_All"] += 10
        seed_csv(self.clean(file), frame)

        revised = extract(revision_at)
        self.assertTrue(revised["downloaded_at"].eq(original_at).all())
        self.assertTrue(revised["available_date"].eq(original_at[:10]).all())
        self.assertEqual(
            revised.loc[51, "managed_money_net"],
            original.loc[51, "managed_money_net"] + 10,
        )
        self.assertEqual(
            revised.loc[52, "managed_money_net"], original.loc[52, "managed_money_net"]
        )
        self.assertEqual(revised.loc[52, "managed_money_net_wow_change"], -5)
        self.assertEqual(revised.loc[53, "managed_money_net_wow_change"], 5)
        self.assertNotEqual(
            revised.loc[53, "managed_money_net_z3y"],
            original.loc[53, "managed_money_net_z3y"],
        )
        self.assertEqual(
            revised["revision_first_seen_at"].tolist(),
            [original_at] * 51 + [revision_at] * 3,
        )
        pd.testing.assert_frame_equal(revised, extract(retry_at))

        with (
            patch.object(current_trading_snapshot, "DATA", self.data),
            patch("builtins.print"),
        ):
            self.assertIsNone(current_trading_snapshot.main())
        snapshot = path_io.read_dataset_csv(self.data / "asof/oil_current_snapshot.csv")
        latest = snapshot.loc[
            snapshot.series.eq("cl_nymex.managed_money_net_z3y")
        ].iloc[0]
        self.assertEqual(latest["downloaded_at"], original_at)
        self.assertEqual(latest["available_date"], revision_at[:10])
        self.assertEqual(latest["revision_first_seen_at"], revision_at)

    def test_legacy_rows_keep_unknown_revision_time_without_catalog_churn(self):
        self.write_cftc("FutOnly", "cftc_disaggregated_all.csv", oi=1000)
        path = self.clean("cl_nymex.csv")
        with patch.object(cot_sync, "utc_now", return_value="2026-11-13T21:00:00Z"):
            original = cot_sync.extract_market("cl_nymex")
        original = original.drop(columns="revision_first_seen_at")
        original.loc[0, ["downloaded_at", "available_date", "availability_quality"]] = (
            pd.NA
        )
        seed_csv(path, original)
        store = Store(self.data.parent)
        loader = cot_loader("cl_nymex")
        self.assertTrue(store.ingest("CFTC", "cl_nymex", loader, path))
        upgraded = cot_sync.extract_market("cl_nymex")
        self.assertTrue(upgraded["revision_first_seen_at"].isna().all())
        pd.testing.assert_frame_equal(original, upgraded[original.columns])
        self.assertTrue(store.ingest("CFTC", "cl_nymex", loader, path))
        with store.read() as con:
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM observation_revisions").fetchone()[0],
                40,
            )

    def test_adjacent_report_changes_for_both_report_types(self):
        dates_and_longs = [
            ("2026-10-13", 103),
            ("2026-10-20", None),
            ("2026-10-27", 104),
            ("2026-11-10", 100),  # Missing week.
            ("2026-11-17", 100),  # Flat at zero net.
            ("2026-11-27", 110),  # Ten-day holiday shift.
        ]
        for flag, filename, market, report in (
            (
                "FutOnly",
                "cftc_disaggregated_all.csv",
                "cl_nymex",
                cot_sync.FUTURES_ONLY,
            ),
            (
                "Combined",
                "cftc_combined_disaggregated_all.csv",
                "cl_nymex_fo",
                cot_sync.FUTURES_OPTIONS_COMBINED,
            ),
        ):
            with self.subTest(report=report):
                frame = pd.DataFrame(
                    [
                        cot_row(date, flag=flag, oi=1400, mm_long=long, mm_short=100)
                        for date, long in dates_and_longs
                    ]
                )
                frame["observation_date"] = frame["Report_Date_as_YYYY-MM-DD"]
                seed_csv(self.clean(filename), frame)
                out = cot_sync.extract_market(market, report)
                changes = out["managed_money_net_wow_change"].tolist()
                self.assertTrue(all(pd.isna(change) for change in changes[:4]))
                self.assertEqual(changes[4:], [0, 10])
                self.assertEqual(out["managed_money_net"].tolist()[3:], [0, 0, 10])

    def test_transition_backfill_and_verified_signal_revisions(self):
        from datetime import datetime
        from backend.analytics.trading_signals.metrics import verified_positioning
        from backend.analytics.trading_signals.reconstruct import Timeline

        (self.config / "risk_intel.json").write_bytes(
            (ROOT / "config/risk_intel.json").read_bytes()
        )
        store = Store(self.data.parent)
        filename = "cftc_disaggregated_all.csv"
        self.dates = ["2026-12-08", "2026-12-14"]

        def publish(stamp):
            with (
                patch.object(cot_sync, "utc_now", return_value=stamp),
                patch("backend.markets.energy.store.utc_now", return_value=stamp),
            ):
                frame = cot_sync.extract_market("cl_nymex")
                self.assertTrue(
                    store.ingest(
                        "CFTC",
                        "cl_nymex",
                        cot_loader("cl_nymex"),
                        self.clean("cl_nymex.csv"),
                    )
                )
                return frame

        self.write_cftc("FutOnly", filename, oi=1000)
        publish("2026-12-16T21:00:00Z")
        cutoff = datetime.fromisoformat("2026-12-17T17:00:00Z")

        def history(day):
            return Timeline(verified_positioning(self.data.parent, day))

        earlier = history(cutoff).at(cutoff)
        self.assertEqual(earlier["vintage"]["report"], "2026-12-14")
        self.dates.append("2026-12-16")
        self.write_cftc("FutOnly", filename, oi=1000)
        frame = publish("2026-12-18T22:00:00Z")
        self.assertEqual(frame["managed_money_net_wow_change"].iloc[-1], 10)
        pd.testing.assert_frame_equal(frame, publish("2026-12-19T22:00:00Z"))
        raw = path_io.read_dataset_csv(self.clean(filename))
        raw.loc[2, "M_Money_Positions_Long_All"] += 100
        seed_csv(self.clean(filename), raw)
        publish("2026-12-20T22:00:00Z")
        end = datetime.fromisoformat("2026-12-21T22:00:00Z")
        replay = history(end)
        self.assertEqual(history(cutoff).at(cutoff), earlier)
        self.assertEqual(replay.at(cutoff), earlier)
        self.assertEqual(
            replay.at(datetime.fromisoformat("2026-12-18T21:59:59Z")), earlier
        )
        self.assertEqual(
            replay.at(datetime.fromisoformat("2026-12-18T22:00:00Z"))["metrics"][0][
                "value"
            ],
            210,
        )
        self.assertEqual(replay.at(end)["metrics"][0]["value"], 310)

    def test_catalog_cutoff_selects_the_captured_cot_edition(self):
        store = Store(self.data.parent)
        path = self.clean("cl_nymex.csv")
        loader = cot_loader("cl_nymex")
        period = self.dates[0]
        for seen_at, captured_at, oi in (
            ("2026-11-13T20:00:00Z", "2026-11-13T21:00:00Z", 1000),
            ("2026-12-01T20:00:00Z", "2026-12-01T21:00:00Z", 1100),
        ):
            self.write_cftc("FutOnly", "cftc_disaggregated_all.csv", oi=oi)
            with patch.object(cot_sync, "utc_now", return_value=seen_at):
                cot_sync.extract_market("cl_nymex")
            with patch(
                "backend.markets.energy.store.utc_now", return_value=captured_at
            ):
                self.assertTrue(store.ingest("CFTC", "cl_nymex", loader, path))

        sid = store.db.execute(
            "SELECT id FROM series WHERE source=? AND source_series_id=?",
            ("CFTC", "cl_nymex/open_interest"),
        ).fetchone()[0]
        cutoff = "2026-11-20T21:00:00Z"
        with self.assertRaises(HistoricalAvailabilityError):
            as_of(store, sid, [period], cutoff)
        with self.assertRaises(HistoricalAvailabilityError):
            as_of(store, sid, [period], "2026-11-01T21:00:00Z", allow_first_seen=True)
        original = as_of(store, sid, [period], cutoff, allow_first_seen=True)[0]
        self.assertEqual(original["value"], 1000)
        self.assertEqual(original["available_at"], "2026-11-13T21:00:00Z")
        before_ingest = as_of(
            store, sid, [period], "2026-12-01T20:30:00Z", allow_first_seen=True
        )[0]
        self.assertEqual(before_ingest["value"], 1000)
        corrected = as_of(
            store, sid, [period], "2026-12-02T21:00:00Z", allow_first_seen=True
        )[0]
        self.assertEqual(corrected["value"], 1100)
        self.assertEqual(corrected["available_at"], "2026-12-01T21:00:00Z")
        self.assertTrue(path_io.read_dataset_csv(path)["open_interest"].eq(1100).all())

    def test_combined_is_read_from_its_own_file_only(self):
        self.write_cftc("FutOnly", "cftc_disaggregated_all.csv", oi=1000)
        with self.assertRaises(
            SystemExit
        ):  # no combined file: never fall back to futures only
            cot_sync.extract_market("cl_nymex_fo", cot_sync.FUTURES_OPTIONS_COMBINED)

    def test_rejected_combined_report_preserves_published_data_and_stamp(self):
        self.write_cftc("FutOnly", "cftc_disaggregated_all.csv", oi=1000)
        cot_sync.extract_market("cl_nymex")
        self.write_cftc("Combined", "cftc_combined_disaggregated_all.csv", oi=1400)
        cot_sync.extract_combined_market("cl_nymex_fo")
        path = self.clean("cl_nymex_fo.csv")
        published = path_io.read_dataset_csv(path)
        stamp = path_io.data_stamp(path)

        self.write_cftc("Combined", "cftc_combined_disaggregated_all.csv", oi=900)
        with self.assertRaisesRegex(RuntimeError, "possibly swapped"):
            cot_sync.extract_market("cl_nymex_fo", cot_sync.FUTURES_OPTIONS_COMBINED)
        pd.testing.assert_frame_equal(path_io.read_dataset_csv(path), published)
        self.assertEqual(path_io.data_stamp(path), stamp)

        self.write_cftc("Combined", "cftc_combined_disaggregated_all.csv", oi=1500)
        cot_sync.extract_combined_market("cl_nymex_fo")
        updated = path_io.read_dataset_csv(path)
        self.assertEqual(updated["open_interest"].tolist(), [1500] * len(self.dates))
        pd.testing.assert_series_equal(
            updated["downloaded_at"], published["downloaded_at"]
        )
        self.assertNotEqual(path_io.data_stamp(path), stamp)

    def test_check_combined_contains_futures(self):
        fut = pd.DataFrame(
            {"observation_date": ["a", "b", "c"], "open_interest": [10, 10, 10]}
        )
        com = pd.DataFrame(
            {"observation_date": ["a", "b", "d"], "open_interest": [12, 9, 1]}
        )
        self.assertEqual(cot_sync.check_combined_contains_futures(com, fut), ["b"])


if __name__ == "__main__":
    unittest.main()
