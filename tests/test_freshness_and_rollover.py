"""Release-calendar staleness, year-file rollover, first-seen tracking and gated snapshots."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import json
import runpy
import tempfile
import unittest

import pandas as pd

from backend.collectors.cftc import _sync as cot_sync
from backend.common import common
from backend.storage import path_io
from backend.common.release_schedule import release_status


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


class ReleaseScheduleTests(unittest.TestCase):
    def test_eia_wpsr_matches_frontend_calendar(self):
        # Week ending 2026-09-25: Wednesday 2026-09-30 10:30 EDT, no holiday that week.
        self.assertEqual(
            release_status("eia_wpsr", "2026-09-18", utc("2026-09-30T14:29"))["state"],
            "current",
        )
        due = release_status("eia_wpsr", "2026-09-18", utc("2026-09-30T14:30"))
        self.assertEqual(due["state"], "awaiting")
        self.assertEqual(due["next_observation"], "2026-09-25")
        self.assertEqual(due["expected_at"], "2026-09-30T14:30:00+00:00")
        self.assertEqual(
            release_status("eia_wpsr", "2026-09-18", utc("2026-10-01T17:00"))["state"],
            "overdue",
        )
        # Columbus Day (Mon 2026-10-12) moves the next one to Thursday 11:00 per the configured eia_weekly rule
        # (the frontend gets the same instant from the backend calendar; on its own it applies the plain rule).
        self.assertEqual(
            release_status("eia_wpsr", "2026-10-02", utc("2026-10-14T14:30"))[
                "expected_at"
            ],
            "2026-10-15T15:00:00+00:00",
        )
        self.assertEqual(
            release_status("eia_wpsr", "2026-12-04", utc("2026-01-01T00:00"))[
                "expected_at"
            ],
            "2026-12-16T15:30:00+00:00",
        )

    def test_cot_gacc_and_jodi(self):
        cot = release_status("cftc_cot", "2026-09-29", utc("2026-10-09T19:30"))
        self.assertEqual(
            (cot["next_observation"], cot["state"]), ("2026-10-06", "awaiting")
        )
        self.assertEqual(
            release_status("cftc_cot", "2026-09-29", utc("2026-10-12T21:00"))["state"],
            "overdue",
        )
        self.assertEqual(
            release_status("gacc_monthly", "2026-12-01")["next_observation"],
            "2027-02-01",
        )
        self.assertEqual(
            release_status(
                "jodi_monthly", pd.Timestamp("2026-08-01"), utc("2026-11-21T00:00")
            )["state"],
            "awaiting",
        )


class YearRolloverTests(unittest.TestCase):
    def test_previous_year_is_rechecked_until_february(self):
        with tempfile.TemporaryDirectory() as temp:
            raw = Path(temp)
            for year in (2025, 2026):
                (raw / f"cot_{year}.zip").write_bytes(b"x")
            january = {
                "files": {"2025": {"checked_at_utc": "2026-01-03T10:00:00+00:00"}}
            }
            settled = {
                "files": {"2025": {"checked_at_utc": "2026-02-01T10:00:00+00:00"}}
            }
            december = {
                "files": {"2025": {"checked_at_utc": "2025-12-30T10:00:00+00:00"}}
            }
            self.assertEqual(
                cot_sync._years_to_check(raw, ".zip", 2025, 2026, False, december),
                [2025, 2026],
            )
            self.assertEqual(
                cot_sync._years_to_check(raw, ".zip", 2025, 2026, False, january),
                [2025, 2026],
            )
            self.assertEqual(
                cot_sync._years_to_check(raw, ".zip", 2025, 2026, False, settled),
                [2026],
            )

    def test_unpublished_new_year_only_tolerated_in_january(self):
        error = SimpleNamespace(response=SimpleNamespace(status_code=404))
        self.assertTrue(common.unpublished_new_year(error, 2027, datetime(2027, 1, 5)))
        self.assertFalse(common.unpublished_new_year(error, 2027, datetime(2027, 3, 5)))
        self.assertFalse(common.unpublished_new_year(error, 2026, datetime(2027, 1, 5)))
        server_error = SimpleNamespace(response=SimpleNamespace(status_code=500))
        self.assertFalse(
            common.unpublished_new_year(server_error, 2027, datetime(2027, 1, 5))
        )


class FirstSeenTests(unittest.TestCase):
    def test_existing_rows_keep_first_seen_and_new_rows_get_now(self):
        old = pd.DataFrame(
            {
                "period": ["2026-09-25", "2026-10-02"],
                "value": [1.0, 2.0],
                "first_seen_at": [None, "2026-10-07T15:00:00+00:00"],
            }
        )
        new = pd.DataFrame(
            {"period": ["2026-10-02", "2026-10-09"], "value": [2.0, 3.0]}
        )
        with patch.object(common, "utc_now", return_value="2026-10-14T15:00:00+00:00"):
            out = common.preserve_first_seen(new, old, "period")
        self.assertEqual(
            list(out.first_seen_at),
            ["2026-10-07T15:00:00+00:00", "2026-10-14T15:00:00+00:00"],
        )
        merged, added, revised = common.merge_revisions(old, out, ["period"])
        self.assertEqual((added, revised), (1, 0))

    def test_revision_gets_its_own_time_and_keeps_the_first_one(self):
        old = pd.DataFrame(
            {
                "period": ["2026-09-25", "2026-10-02", "2026-10-09"],
                "value": [1.0, 2.0, 3.0],
                "units": "MBBL",
                "first_seen_at": [
                    None,
                    "2026-10-07T15:00:00+00:00",
                    "2026-10-14T15:00:00+00:00",
                ],
            }
        )  # stored before revision_first_seen_at existed
        new = old[["period", "value", "units"]].assign(value=[1.5, 2.5, 3.0])

        def collect(frame, before, now):
            with patch.object(common, "utc_now", return_value=now):
                return common.preserve_first_seen(frame, before, "period")

        revised = collect(new, old, "2026-10-21T15:00:00+00:00")
        self.assertTrue(pd.isna(revised.first_seen_at[0]))
        self.assertEqual(list(revised.first_seen_at[1:]), list(old.first_seen_at[1:]))
        self.assertEqual(
            list(revised.revision_first_seen_at[:2]), ["2026-10-21T15:00:00+00:00"] * 2
        )
        # An unchanged older row has no known revision time; do not invent one.
        self.assertTrue(pd.isna(revised.revision_first_seen_at[2]))
        again = collect(new, revised, "2026-10-28T15:00:00+00:00")
        pd.testing.assert_frame_equal(again, revised)

    def test_rows_stored_before_tracking_stay_unknown(self):
        old = pd.DataFrame({"period": ["2026-10-02"], "value": [2.0]})
        new = pd.DataFrame({"period": ["2026-10-02"], "value": [2.0]})
        out = common.preserve_first_seen(new, old, "period")
        self.assertTrue(pd.isna(out.first_seen_at.iloc[0]))


# Other reportables, spreads and non-reportables (required by extract_market since Market Pulse shows all categories).
REMAINING_CATEGORIES = {
    "Other_Rept_Positions_Long_All": 0,
    "Other_Rept_Positions_Short_All": 0,
    "Swap__Positions_Spread_All": 0,
    "M_Money_Positions_Spread_All": 0,
    "Other_Rept_Positions_Spread_All": 0,
    "NonRept_Positions_Long_All": 0,
    "NonRept_Positions_Short_All": 0,
}


class CotWeeklyChangeTests(unittest.TestCase):
    def test_shared_contract_for_weekly_change_open_interest_and_level_z(self):
        fixture = json.loads(
            Path(__file__).with_name("calculation_vectors.json").read_text()
        )["cot"]
        first = date.fromisoformat(fixture["firstDate"])
        baseline = fixture["baseline"]
        count = fixture["baselineCount"]
        missing = fixture["missingIndex"]
        dates = [first + timedelta(weeks=i) for i in range(count)]
        positions = [baseline] * count
        positions[missing] = None
        interests = [baseline * 2] * count
        for entry in fixture["last"]:
            dates.append(dates[-1] + timedelta(days=entry["gapDays"]))
            positions.append(baseline + entry["offset"])
            interests.append(entry["openInterest"])
        frame = pd.DataFrame(
            {
                "Market_and_Exchange_Names": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                "CFTC_Contract_Market_Code": "067651",
                "observation_date": dates,
                "Open_Interest_All": interests,
                "Prod_Merc_Positions_Long_All": 1,
                "Prod_Merc_Positions_Short_All": 1,
                "Swap_Positions_Long_All": 1,
                "Swap__Positions_Short_All": "NaN",
                "Swap_Positions_Short_All": 2,
                "M_Money_Positions_Long_All": positions,
                "M_Money_Positions_Short_All": 0,
                **REMAINING_CATEGORIES,
            }
        )
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            (data / "clean" / "cftc").mkdir(parents=True)
            frame.to_csv(
                data / "clean" / "cftc" / "cftc_disaggregated_all.csv", index=False
            )
            with (
                patch.object(cot_sync, "DATA", data),
                patch.object(cot_sync, "STATE", data.parent / "state"),
                patch.object(cot_sync, "append_run_log"),
                patch.object(cot_sync, "print_summary"),
            ):
                out = cot_sync.extract_market("cl_nymex")
        self.assertTrue(pd.isna(out.iloc[missing]["managed_money_net"]))
        self.assertTrue(pd.isna(out.iloc[missing + 1]["managed_money_net_wow_change"]))
        self.assertTrue(pd.isna(out.iloc[count - 1]["managed_money_net_z3y"]))
        self.assertEqual(out.iloc[0]["swap_dealer_net"], -1)
        for i, entry in enumerate(fixture["last"], count):
            row = out.iloc[i]
            if entry["change"] is None:
                self.assertTrue(pd.isna(row["managed_money_net_wow_change"]))
            else:
                self.assertEqual(row["managed_money_net_wow_change"], entry["change"])
            if entry["openInterest"]:
                expected = positions[i] / entry["openInterest"] * 100
                self.assertAlmostEqual(row["managed_money_net_pct_oi"], expected)
            else:
                self.assertTrue(pd.isna(row["managed_money_net_pct_oi"]))
            self.assertAlmostEqual(row["managed_money_net_z3y"], entry["z"], delta=1e-6)

    def test_ice_wti_is_extracted_by_its_own_code_from_the_cftc_file(self):
        # Market Pulse positioning reads ICE WTI (067411) from this derived file, not from the full disaggregated CSV.
        frame = pd.DataFrame(
            {
                "Market_and_Exchange_Names": [
                    "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                    "CRUDE OIL, LIGHT SWEET-WTI - ICE FUTURES EUROPE",
                ],
                "CFTC_Contract_Market_Code": ["067651", "67411.0"],
                "observation_date": "2026-10-20",
                "Contract_Units": "(CONTRACTS OF 1,000 BARRELS)",
                "Open_Interest_All": [1000, 755018],
                "Prod_Merc_Positions_Long_All": 1,
                "Prod_Merc_Positions_Short_All": 1,
                "Swap_Positions_Long_All": 1,
                "Swap__Positions_Short_All": 1,
                "M_Money_Positions_Long_All": [100, 16334],
                "M_Money_Positions_Short_All": [0, 21047],
                **REMAINING_CATEGORIES,
            }
        )
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            (data / "clean" / "cftc").mkdir(parents=True)
            frame.to_csv(
                data / "clean" / "cftc" / "cftc_disaggregated_all.csv", index=False
            )
            with (
                patch.object(cot_sync, "DATA", data),
                patch.object(cot_sync, "STATE", data.parent / "state"),
                patch.object(cot_sync, "append_run_log"),
                patch.object(cot_sync, "print_summary"),
            ):
                out = cot_sync.extract_market("wti_ice")
            self.assertTrue((data / "clean" / "cftc" / "wti_ice.csv").exists())
        self.assertEqual(list(out.open_interest), [755018])
        self.assertEqual(list(out.managed_money_net), [-4713])
        self.assertEqual(list(out.unit), ["(CONTRACTS OF 1,000 BARRELS)"])


class CotCategoryColumnTests(unittest.TestCase):
    def test_all_four_categories_spreads_and_nonreportables_close_open_interest(self):
        # ICE files name the swap columns with one underscore in some years and two in others.
        frame = pd.DataFrame(
            {
                "Market_and_Exchange_Names": "ICE Brent Crude Futures - ICE Futures Europe",
                "FutOnly_or_Combined": "FutOnly",
                "observation_date": ["2026-10-20", "2026-10-27"],
                "Open_Interest_All": [1000, 1100],
                "Prod_Merc_Positions_Long_All": [300, 300],
                "Prod_Merc_Positions_Short_All": [450, 500],
                "Swap_Positions_Long_All": [150, 160],
                "Swap_Positions_Short_All": [None, 60],
                "Swap__Positions_Short_All": [50, None],
                "Swap_Positions_Spread_All": [None, 20],
                "Swap__Positions_Spread_All": [20, None],
                "M_Money_Positions_Long_All": [200, 250],
                "M_Money_Positions_Short_All": [80, 70],
                "M_Money_Positions_Spread_All": [100, 110],
                "Other_Rept_Positions_Long_All": [90, 100],
                "Other_Rept_Positions_Short_All": [120, 150],
                "Other_Rept_Positions_Spread_All": [90, 100],
                "NonRept_Positions_Long_All": [50, 60],
                "NonRept_Positions_Short_All": [90, 90],
            }
        )
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            (data / "clean" / "cftc").mkdir(parents=True)
            frame.to_csv(
                data / "clean" / "cftc" / "ice_disaggregated_all.csv", index=False
            )
            with (
                patch.object(cot_sync, "DATA", data),
                patch.object(cot_sync, "STATE", data.parent / "state"),
                patch.object(cot_sync, "append_run_log"),
                patch.object(cot_sync, "print_summary"),
            ):
                out = cot_sync.extract_market("brent_ice")
        self.assertEqual(list(out.other_reportable_net), [-30, -50])
        self.assertEqual(list(out.swap_dealer_short), [50, 60])
        self.assertEqual(list(out.swap_dealer_spread), [20, 20])
        spreads = (
            out.swap_dealer_spread
            + out.managed_money_spread
            + out.other_reportable_spread
        )
        long_side = (
            out.producer_merchant_long
            + out.swap_dealer_long
            + out.managed_money_long
            + out.other_reportable_long
            + spreads
            + out.nonreportable_long
        )
        short_side = (
            out.producer_merchant_short
            + out.swap_dealer_short
            + out.managed_money_short
            + out.other_reportable_short
            + spreads
            + out.nonreportable_short
        )
        self.assertEqual(list(long_side), list(out.open_interest))
        self.assertEqual(list(short_side), list(out.open_interest))

    def test_missing_other_reportable_columns_fail_loudly(self):
        frame = pd.DataFrame(
            {
                "Market_and_Exchange_Names": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                "CFTC_Contract_Market_Code": "067651",
                "observation_date": ["2026-10-20"],
                "Open_Interest_All": 1000,
                "Prod_Merc_Positions_Long_All": 1,
                "Prod_Merc_Positions_Short_All": 1,
                "Swap_Positions_Long_All": 1,
                "Swap__Positions_Short_All": 1,
                "M_Money_Positions_Long_All": 1,
                "M_Money_Positions_Short_All": 1,
            }
        )
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp)
            (data / "clean" / "cftc").mkdir(parents=True)
            frame.to_csv(
                data / "clean" / "cftc" / "cftc_disaggregated_all.csv", index=False
            )
            with (
                patch.object(cot_sync, "DATA", data),
                patch.object(cot_sync, "STATE", data.parent / "state"),
                patch.object(cot_sync, "append_run_log"),
                patch.object(cot_sync, "print_summary"),
                self.assertRaisesRegex(RuntimeError, "Other_Rept_Positions_Long_All"),
            ):
                cot_sync.extract_market("cl_nymex")


class IceDedupTests(unittest.TestCase):
    def test_futures_only_row_survives_combined_row_with_identical_market_name(self):
        # 2011-2013 ICE files list both report types under one market name; the
        # Combined row follows the FutOnly row.
        market = "ICE Brent Crude Futures - ICE Futures Europe"
        header = (
            "Market_and_Exchange_Names,As_of_Date_Form_MM/DD/YYYY,CFTC_Contract_Market_Code,"
            "FutOnly_or_Combined,Open_Interest_All,Prod_Merc_Positions_Long_All,"
            "Prod_Merc_Positions_Short_All,Swap_Positions_Long_All,Swap_Positions_Short_All,"
            "M_Money_Positions_Long_All,M_Money_Positions_Short_All,"
            + ",".join(REMAINING_CATEGORIES)
            + "\n"
        )
        rows = "".join(
            f"{market},{date},B,{kind},{oi},1,1,1,1,{long},0,0,0,0,0,0,0,0\n"
            for date in ("01/04/2011", "01/11/2011")
            for kind, oi, long in (("FutOnly", 870690, 100), ("Combined", 878891, 999))
        )
        content = (header + rows).encode()
        year = datetime.now().year
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with (
                patch.object(cot_sync, "DATA", root / "data"),
                patch.object(cot_sync, "STATE", root / "state"),
                patch.object(
                    cot_sync, "get", return_value=SimpleNamespace(content=content)
                ),
                patch.object(cot_sync, "append_run_log"),
                patch.object(cot_sync, "print_summary"),
                patch("builtins.print"),
            ):
                (root / "state").mkdir()
                cot_sync._sync_year_files(
                    "ICE",
                    "https://example.test/{year}",
                    year,
                    ".csv",
                    cot_sync._read_ice_csv,
                )
                out = cot_sync.extract_market("brent_ice")
        self.assertEqual(list(out.observation_date), ["2011-01-04", "2011-01-11"])
        self.assertEqual(list(out.open_interest), [870690, 870690])
        self.assertEqual(list(out.managed_money_net), [100, 100])


class CurrentSnapshotEiaRevisionTests(unittest.TestCase):
    def test_revised_value_is_available_from_its_revision(self):
        name = "us_commercial_crude_stocks_weekly"
        cfg = common.load_json(common.CONFIG / "eia_series.json")[name]
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "data"
            path_io.atomic_write_csv(
                pd.DataFrame(
                    [
                        {
                            "period": "2026-10-02",
                            "series": cfg["series_id"],
                            "value": 420500,
                            "units": cfg["expected_unit"],
                            "first_seen_at": "2026-10-07T15:00:00+00:00",
                            "revision_first_seen_at": "2026-10-14T15:00:00+00:00",
                        }
                    ]
                ),
                data / f"clean/eia/{name}.csv",
            )
            path_io.atomic_write_csv(
                pd.DataFrame(
                    [
                        {
                            "period": "2026-10-02",
                            "value": 70,
                            "first_seen_at": "2026-10-07T15:00:00+00:00",
                        }
                    ]
                ),
                data / "clean/eia/pricing_wti_spot.csv",
            )
            with patch.object(common, "DATA", data), patch("builtins.print"):
                runpy.run_path(
                    str(
                        common.ROOT
                        / "backend/analytics/asof/current_trading_snapshot.py"
                    ),
                    run_name="__main__",
                )
            result = path_io.read_dataset_csv(
                data / "asof/oil_current_snapshot.csv"
            ).set_index("series")
            row = result.loc[cfg["series_id"]]
            spot = result.loc["RWTC"]
        self.assertEqual(spot.value, 70)
        self.assertTrue(pd.isna(spot.available_date))
        self.assertEqual(spot.availability_quality, "first_seen_unknown")
        self.assertEqual(row.available_date, "2026-10-14")
        self.assertEqual(row.downloaded_at, "2026-10-07T15:00:00+00:00")
        self.assertEqual(row.revision_first_seen_at, "2026-10-14T15:00:00+00:00")


class CurrentSnapshotJodiGateTests(unittest.TestCase):
    def test_current_publication_calendar_cannot_hide_stale_gated_observation(self):
        latest = pd.Timestamp.now().to_period("M") - 2
        old = latest - 8
        rows = [
            dict(
                REF_AREA=area,
                TIME_PERIOD=str(period),
                OBS_VALUE=value,
                UNIT_MEASURE="KBD",
            )
            for period, values in [(old, {"US": 10, "SA": 20}), (latest, {"US": 40})]
            for area, value in values.items()
        ]
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory) / "data"
            (data / "clean/jodi").mkdir(parents=True)
            path_io.atomic_write_csv(
                pd.DataFrame(rows), data / "clean/jodi/crude_production_kbd.csv"
            )  # a stored dataset
            with patch.object(common, "DATA", data), patch("builtins.print"):
                runpy.run_path(
                    str(
                        common.ROOT
                        / "backend/analytics/asof/current_trading_snapshot.py"
                    ),
                    run_name="__main__",
                )
            row = path_io.read_dataset_csv(data / "asof/oil_current_snapshot.csv").iloc[
                0
            ]
        self.assertEqual(row.value, 30)
        self.assertEqual(row.release_state, "current")
        self.assertEqual(row.observation_freshness, "stale")
        self.assertGreater(row.age_days, row.stale_after_days)

    def test_global_value_uses_latest_month_passing_coverage_gate(self):
        rows = [
            dict(REF_AREA=area, TIME_PERIOD=period, OBS_VALUE=value, UNIT_MEASURE="KBD")
            for period, values in [
                ("2026-06", {"US": 10, "SA": 9, "RU": 8}),
                ("2026-07", {"US": 11, "SA": 9, "RU": 8}),
                ("2026-08", {"US": 12}),
            ]
            for area, value in values.items()
        ]
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            (data / "clean" / "jodi").mkdir(parents=True)
            path_io.atomic_write_csv(
                pd.DataFrame(rows), data / "clean" / "jodi" / "crude_production_kbd.csv"
            )  # a stored dataset
            with (
                patch.object(common, "DATA", data),
                patch("builtins.print"),
                patch.dict(
                    "os.environ",
                    {"SR_SYNC_FAILED_STEPS": '["jodi/01_sync_primary.py"]'},
                ),
            ):
                runpy.run_path(
                    str(
                        common.ROOT
                        / "backend/analytics/asof/current_trading_snapshot.py"
                    ),
                    run_name="__main__",
                )
            out = path_io.read_dataset_csv(data / "asof" / "oil_current_snapshot.csv")
        row = out[out.series == "global_crude_production_kbd"].iloc[0]
        # August has 1 of 3 reporters; the snapshot must not present 12 kb/d as global.
        self.assertEqual(row.value, 28)
        self.assertEqual(row.observation_date, "2026-07-31")
        self.assertEqual(row.latest_reported_period, "2026-08")
        self.assertEqual(row.coverage_ratio, 1.0)
        self.assertTrue(bool(row.collector_failed_this_run))
        self.assertIn(row.release_state, ("current", "awaiting", "overdue"))


if __name__ == "__main__":
    unittest.main()
