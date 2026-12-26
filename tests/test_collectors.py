import tempfile
import unittest
import json
import runpy
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from backend.collectors.eia import _sync as eia_sync
from backend.collectors.cftc import _sync as cot_sync
from backend.collectors.jodi import _sync as jodi_sync
from backend.collectors.jodi import _extract as jodi_extract
from backend.analytics.pipeline import build_features, build_monthly_model_table
from backend.common import common
from backend.storage import path_io
from backend.common.redaction import redact_sensitive_text
from backend.markets.pricing.spot_prices import CANONICAL_SPOT, spot_series
from storage_seed import seed_csv


class FakeResponse:
    def __init__(self, payload, url="https://example.test/?api_key=secret"):
        self._payload = payload
        self.url = url

    def json(self):
        return self._payload


class CollectorTests(unittest.TestCase):
    def test_merge_revisions_ignores_csv_float_round_trip_noise(self):
        old = pd.DataFrame([{"date": "2026-01-01", "value": 1.0 / 3.0}])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "values.csv"
            old.to_csv(path, index=False)
            reloaded = pd.read_csv(path)

        _, added, revised = common.merge_revisions(
            reloaded,
            pd.DataFrame(
                [
                    {
                        "date": "2026-01-01",
                        "value": (1.0 / 3.0) + 1e-16,
                    }
                ]
            ),
            ["date"],
        )

        self.assertEqual((added, revised), (0, 0))

    def test_merge_revisions_counts_real_numeric_change(self):
        old = pd.DataFrame([{"date": "2026-01-01", "value": 1.0}])
        new = pd.DataFrame([{"date": "2026-01-01", "value": 1.1}])

        _, added, revised = common.merge_revisions(old, new, ["date"])

        self.assertEqual((added, revised), (0, 1))

    def test_cftc_reader_accepts_official_report_date_column(self):
        raw = (
            pd.DataFrame(
                [
                    {
                        "Market_and_Exchange_Names": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
                        "Report_Date_as_YYYY-MM-DD": "2026-08-18",
                    }
                ]
            )
            .to_csv(index=False)
            .encode()
        )
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("f_year.txt", raw)

        frame = cot_sync._read_cftc_zip(payload.getvalue())

        self.assertEqual(cot_sync._date_column(frame), "Report_Date_as_YYYY-MM-DD")
        self.assertEqual(frame.iloc[0]["Report_Date_as_YYYY-MM-DD"], "2026-08-18")

    def test_cftc_contract_code_normalization_preserves_leading_zero(self):
        values = pd.Series(["067651", 67651, "067651.0"])
        self.assertEqual(
            cot_sync._normalized_contract_code(values).tolist(),
            ["067651", "067651", "067651"],
        )

    def test_cot_numeric_schema_variants_are_combined_row_by_row(self):
        frame = pd.DataFrame(
            {
                "old_spelling": [10, pd.NA],
                "new_spelling": [pd.NA, 20],
            }
        )

        values = cot_sync._numeric_column(frame, "old_spelling", "new_spelling")

        self.assertEqual(values.tolist(), [10, 20])

    def test_rig_html_parser_builds_valid_components(self):
        script = common.ROOT / "backend/collectors/rigs/baker_hughes_north_america.py"
        module = runpy.run_path(str(script), run_name="rig_parser_test")
        html = b"""
        <span class="rc-date">08/21/2026</span>
        <span class="tc-tot-curr"><span>-5</span> 588</span>
        <span class="rc-oik"><span>-3</span> (452)</span>
        <span class="rc-gas"><span>-1</span> (127)</span>
        <span class="rc-misc"><span>-1</span> (9)</span>
        """

        frame = module["parse_aogr_html"](html)

        self.assertEqual(frame.iloc[0]["observation_date"], "2026-08-21")
        self.assertEqual(frame.iloc[0]["total_rigs"], 588)
        self.assertEqual(frame.iloc[0]["oil_rigs"], 452)
        self.assertEqual(frame.iloc[0]["component_residual_rigs"], 0)

    def test_rig_parser_preserves_source_component_mismatch(self):
        script = common.ROOT / "backend/collectors/rigs/baker_hughes_north_america.py"
        module = runpy.run_path(str(script), run_name="rig_parser_mismatch_test")
        html = b"""
        <span class="rc-date">05/13/2011</span>
        <span class="tc-tot-curr"><span>-6</span> 1,830</span>
        <span class="rc-oik"><span>+13</span> (947)</span>
        <span class="rc-gas"><span>-16</span> (847)</span>
        <span class="rc-misc"><span>-3</span> (9)</span>
        """

        frame = module["parse_aogr_html"](html)

        self.assertEqual(frame.iloc[0]["total_rigs"], 1830)
        self.assertEqual(frame.iloc[0]["component_residual_rigs"], 27)

    def test_rig_parser_accepts_dot_thousands_separator(self):
        script = common.ROOT / "backend/collectors/rigs/baker_hughes_north_america.py"
        module = runpy.run_path(str(script), run_name="rig_parser_dot_test")
        html = b"""
        <span class="rc-date">09/21/2018</span>
        <span class="tc-tot-curr"><span>-2</span> 1.053</span>
        <span class="rc-oik"><span>-1</span> (866)</span>
        <span class="rc-gas"><span>-1</span> (186)</span>
        <span class="rc-misc"><span>0</span> (1)</span>
        """

        frame = module["parse_aogr_html"](html)

        self.assertEqual(frame.iloc[0]["total_rigs"], 1053)
        self.assertEqual(frame.iloc[0]["component_residual_rigs"], 0)

    def test_jodi_incremental_sync_checks_only_revision_window(self):
        with tempfile.TemporaryDirectory() as temp:
            raw_dir = Path(temp)
            for year in range(2002, 2027):
                (raw_dir / f"primary_{year}.csv").touch()

            years = jodi_sync._years_to_check(
                "primary", raw_dir, 2002, 2026, 2, full=False
            )

        self.assertEqual(years, [2025, 2026])

    def test_eia_pagination_combines_every_row(self):
        pages = {
            0: {"response": {"total": "3", "data": [{"period": "1"}, {"period": "2"}]}},
            2: {"response": {"total": "3", "data": [{"period": "3"}]}},
        }

        def get_page(url, params, api_key, timeout):
            return FakeResponse(pages[params["offset"]])

        with patch.object(eia_sync, "_get_page", side_effect=get_page):
            _, payload = eia_sync._fetch_all_pages("url", {}, "secret", 1)

        self.assertEqual(payload["response"]["total"], "3")
        self.assertEqual(
            [row["period"] for row in payload["response"]["data"]],
            ["1", "2", "3"],
        )

    def test_stock_change_conversion_uses_calendar_days(self):
        with tempfile.TemporaryDirectory() as temp:
            data_root = Path(temp)
            source_dir = data_root / "clean" / "jodi"
            source_dir.mkdir(parents=True)
            pd.DataFrame(
                [
                    {
                        "REF_AREA": "US",
                        "TIME_PERIOD": "2024-02",
                        "ENERGY_PRODUCT": "CRUDEOIL",
                        "FLOW_BREAKDOWN": "STOCKCH",
                        "UNIT_MEASURE": "KBBL",
                        "OBS_VALUE": 290.0,
                    },
                    {
                        "REF_AREA": "US",
                        "TIME_PERIOD": "2024-04",
                        "ENERGY_PRODUCT": "CRUDEOIL",
                        "FLOW_BREAKDOWN": "STOCKCH",
                        "UNIT_MEASURE": "KBBL",
                        "OBS_VALUE": -300.0,
                    },
                ]
            ).to_csv(source_dir / "stock_kbbl.csv", index=False)

            with (
                patch.object(jodi_extract, "DATA", data_root),
                patch.object(jodi_extract, "append_run_log"),
                patch.object(jodi_extract, "print_summary"),
            ):
                out = jodi_extract.monthly_kbbl_to_kbd("stock_kbbl", "stock_kbd")

        self.assertEqual(list(out["UNIT_MEASURE"]), ["KBD", "KBD"])
        self.assertEqual(list(out["OBS_VALUE"]), [10.0, -10.0])
        self.assertEqual(list(out["SOURCE_OBS_VALUE_KBBL"]), [290.0, -300.0])

    def test_api_keys_are_redacted_from_errors(self):
        message = redact_sensitive_text(
            "failed https://example.test/?api_key=abc123&offset=0",
            ["abc123"],
        )
        self.assertNotIn("abc123", message)
        self.assertIn("api_key=***", message)

    def test_model_table_gates_incomplete_jodi_months(self):
        with tempfile.TemporaryDirectory() as temp:
            data_root = Path(temp) / "data"
            jodi_dir = data_root / "clean" / "jodi"
            eia_dir = data_root / "clean" / "eia"
            macro_dir = data_root / "clean" / "us_macro"
            cftc_dir = data_root / "clean" / "cftc"
            rigs_dir = data_root / "clean" / "rigs"
            for folder in (jodi_dir, eia_dir, macro_dir, cftc_dir, rigs_dir):
                folder.mkdir(parents=True)

            jodi_rows = [
                {
                    "REF_AREA": "US",
                    "TIME_PERIOD": "2026-01",
                    "OBS_VALUE": 10.0,
                    "ASSESSMENT_CODE": 1,
                },
                {
                    "REF_AREA": "SA",
                    "TIME_PERIOD": "2026-01",
                    "OBS_VALUE": 20.0,
                    "ASSESSMENT_CODE": 3,
                },
                {
                    "REF_AREA": "US",
                    "TIME_PERIOD": "2026-02",
                    "OBS_VALUE": 12.0,
                    "ASSESSMENT_CODE": 1,
                },
                {
                    "REF_AREA": "SA",
                    "TIME_PERIOD": "2026-02",
                    "OBS_VALUE": pd.NA,
                    "ASSESSMENT_CODE": 3,
                },
            ]
            for name in (
                "crude_production_kbd",
                "crude_exports_kbd",
                "crude_imports_kbd",
                "total_products_demand_kbd",
            ):
                seed_csv(jodi_dir / f"{name}.csv", pd.DataFrame(jodi_rows))

            for name, cfg in common.load_json(
                common.CONFIG / "eia_series.json"
            ).items():
                seed_csv(
                    eia_dir / f"{name}.csv",
                    pd.DataFrame(
                        [
                            {
                                "period": "2026-01-02",
                                "series": cfg["series_id"],
                                "value": 1.0,
                                "units": cfg["expected_unit"],
                            }
                        ]
                    ),
                )

            for name, cfg in common.load_json(
                common.CONFIG / "fred_series.json"
            ).items():
                # Context-only additions may be absent without blocking the oil model.
                if not cfg.get("model_input", True):
                    continue
                if name in CANONICAL_SPOT:
                    dataset, series_id, _ = CANONICAL_SPOT[name]
                    seed_csv(
                        eia_dir / f"{dataset}.csv",
                        pd.DataFrame(
                            [
                                {
                                    "period": "2026-01-02",
                                    "series": series_id,
                                    "value": 100.0,
                                    "units": "$/BBL",
                                },
                                {
                                    "period": "2026-02-02",
                                    "series": series_id,
                                    "value": 110.0,
                                    "units": "$/BBL",
                                },
                            ]
                        ),
                    )
                    continue
                if not cfg.get("publisher"):
                    continue
                seed_csv(
                    macro_dir / f"{name}.csv",
                    pd.DataFrame(
                        [
                            {"observation_date": "2026-01-02", cfg["series_id"]: 100.0},
                            {"observation_date": "2026-02-02", cfg["series_id"]: 110.0},
                        ]
                    ),
                )

            for name, cfg in common.load_json(
                common.CONFIG / "cftc_markets.json"
            ).items():
                seed_csv(
                    cftc_dir / f"{name}.csv",
                    pd.DataFrame(
                        [
                            {
                                "source": cfg["source"],
                                "observation_date": "2026-01-06",
                                "open_interest": 1000,
                                "managed_money_net": 100,
                                "managed_money_net_pct_oi": 10.0,
                                "managed_money_net_z3y": 0.5,
                                "producer_merchant_net": -200,
                                "swap_dealer_net": 50,
                            },
                            {
                                "source": cfg["source"],
                                "observation_date": "2026-02-03",
                                "open_interest": 1100,
                                "managed_money_net": 120,
                                "managed_money_net_pct_oi": 10.9,
                                "managed_money_net_z3y": 0.6,
                                "producer_merchant_net": -210,
                                "swap_dealer_net": 55,
                            },
                        ]
                    ),
                )

            seed_csv(
                rigs_dir / "us_rig_count_weekly.csv",
                pd.DataFrame(
                    [
                        {
                            "observation_date": "2026-01-09",
                            "total_rigs": 540,
                            "oil_rigs": 400,
                            "gas_rigs": 130,
                            "misc_rigs": 10,
                        },
                        {
                            "observation_date": "2026-02-06",
                            "total_rigs": 550,
                            "oil_rigs": 410,
                            "gas_rigs": 130,
                            "misc_rigs": 10,
                        },
                    ]
                ),
            )

            brent_path = eia_dir / "pricing_brent_spot.csv"
            brent = path_io.read_dataset_csv(brent_path)
            history = brent.iloc[[0, 0]].assign(period=["2025-11-03", "2025-12-01"])
            original_brent = pd.concat([history, brent], ignore_index=True)
            seed_csv(brent_path, original_brent)
            final_quotes = brent.iloc[[1, 1]].assign(
                period=["2026-02-27", "2026-03-02"], value=[130.0, 125.0]
            )
            updated_brent = pd.concat([original_brent, final_quotes], ignore_index=True)
            brent_reads = []

            def read_spot_and_publish(root, name, data):
                series = spot_series(root, name, data)
                if name == "brent_daily":
                    brent_reads.append(name)
                    if len(brent_reads) == 1:
                        # Commit the rest of February after the builder has read 110.
                        seed_csv(brent_path, updated_brent)
                return series

            model_path = data_root / "model" / "oil_monthly_model_table.csv"
            feature_path = model_path.with_name("oil_monthly_features.csv")
            model_meta_path = model_path.with_suffix(".meta.json")
            feature_meta_path = feature_path.with_suffix(".meta.json")
            with (
                patch.object(common, "DATA", data_root),
                patch.object(common, "print_summary"),
                patch.object(build_monthly_model_table, "DATA", data_root),
                patch.object(build_monthly_model_table, "print_summary"),
                patch.object(build_features, "DATA", data_root),
                patch.object(build_features, "print_summary"),
            ):
                with patch.object(
                    build_monthly_model_table, "spot_series", read_spot_and_publish
                ):
                    self.assertIsNone(build_monthly_model_table.main())
                out = path_io.read_dataset_csv(model_path)
                self.assertIsNone(build_features.main())

                features = path_io.read_dataset_csv(feature_path)
                meta = common.read_json(model_meta_path)
                feature_meta = common.read_json(feature_meta_path)
                self.assertEqual(
                    meta["model_table_sha256"], path_io.data_digest(model_path)
                )
                feature_digest = path_io.data_digest(feature_path)
                saved_feature_metadata = feature_meta_path.read_bytes()
                with patch.object(
                    build_monthly_model_table,
                    "atomic_write_json",
                    side_effect=OSError("interrupted sidecar publication"),
                ):
                    with self.assertRaisesRegex(OSError, "interrupted"):
                        build_monthly_model_table.main()
                self.assertNotEqual(
                    meta["model_table_sha256"], path_io.data_digest(model_path)
                )
                self.assertEqual(common.read_json(model_meta_path), meta)
                self.assertIn("dataset fingerprint", build_features.main())
                self.assertEqual(path_io.data_digest(feature_path), feature_digest)
                self.assertEqual(feature_meta_path.read_bytes(), saved_feature_metadata)

                self.assertIsNone(build_monthly_model_table.main())
                self.assertIsNone(build_features.main())
                self.assertNotEqual(path_io.data_digest(feature_path), feature_digest)
                updated = path_io.read_dataset_csv(model_path).set_index("date")

                spot_monthly = build_monthly_model_table.spot_monthly
                brent_flag = "brent_usd_bbl_month_complete"
                for missing_flag in ("column", "value"):
                    with self.subTest(missing_flag=missing_flag):

                        def spot_with_missing_evidence(completeness, name, outname):
                            frames = spot_monthly(completeness, name, outname)
                            if name != "brent_daily":
                                return frames
                            if missing_flag == "column":
                                return [
                                    frame for frame in frames if brent_flag not in frame
                                ]
                            for frame in frames:
                                if brent_flag in frame:
                                    frame[brent_flag] = frame[brent_flag].astype(
                                        "boolean"
                                    )
                                    frame.loc[
                                        pd.Timestamp("2026-02-01"), brent_flag
                                    ] = pd.NA
                            return frames

                        with patch.object(
                            build_monthly_model_table,
                            "spot_monthly",
                            spot_with_missing_evidence,
                        ):
                            self.assertIsNone(build_monthly_model_table.main())
                        missing = path_io.read_dataset_csv(model_path).set_index("date")
                        self.assertEqual(
                            missing.loc["2026-02-01", "brent_usd_bbl"], 120.0
                        )
                        self.assertFalse(
                            bool(
                                missing.loc[
                                    "2026-02-01", "brent_observation_month_complete"
                                ]
                            )
                        )
                        for horizon, base in ((1, "2026-01-01"), (3, "2025-11-01")):
                            prefix = f"brent_return_fwd_{horizon}m"
                            self.assertFalse(
                                bool(missing.loc[base, f"{prefix}_target_complete"])
                            )
                            self.assertTrue(pd.isna(missing.loc[base, f"{prefix}_pct"]))

        # Month-to-date months are flagged: January COT is complete once a February
        # report exists; February (latest report 2026-02-03) is month-to-date.
        jan_flags = out[out["date"] == "2026-01-01"].iloc[0]
        feb_flags = out[out["date"] == "2026-02-01"].iloc[0]
        self.assertTrue(bool(jan_flags["cftc_wti_month_complete"]))
        self.assertFalse(bool(feb_flags["cftc_wti_month_complete"]))
        self.assertEqual(feb_flags["cftc_wti_obs_count"], 1)
        self.assertEqual(feb_flags["cftc_wti_last_obs_date"], "2026-02-03")
        self.assertEqual(
            meta["completeness"]["cftc_wti_managed_money_net_month_end"],
            "cftc_wti_month_complete",
        )
        self.assertIn("cftc_wti_managed_money_net_month_end", meta["partial_month"])
        # A single EIA week with nothing published after it leaves January month-to-date.
        self.assertFalse(
            bool(jan_flags["eia_us_crude_production_weekly_avg_month_complete"])
        )
        # Month-on-month changes never compare a month-to-date value with a full month.
        feb_features = features[features["date"] == "2026-02-01"].iloc[0]
        self.assertTrue(
            pd.isna(feb_features["cftc_wti_managed_money_net_month_end_mom_change"])
        )
        self.assertEqual(
            feature_meta["completeness"][
                "cftc_wti_managed_money_net_month_end_mom_change"
            ],
            "cftc_wti_month_complete",
        )

        feb = out[out["date"] == "2026-02-01"].iloc[0]
        self.assertEqual(feb["jodi_crude_production_reporting_country_count"], 1)
        self.assertEqual(feb["jodi_crude_production_reporting_country_ratio"], 0.5)
        self.assertFalse(bool(feb["jodi_crude_production_reporting_country_complete"]))
        self.assertTrue(pd.isna(feb["jodi_global_crude_production_coverage_gated_kbd"]))
        self.assertEqual(
            feb["jodi_global_crude_production_common_country_mom_change_kbd"],
            2.0,
        )
        self.assertEqual(feb["brent_usd_bbl"], 110.0)
        self.assertFalse(bool(feb["brent_usd_bbl_month_complete"]))
        self.assertEqual(updated.loc["2026-02-01", "brent_usd_bbl"], 120.0)
        self.assertTrue(
            bool(updated.loc["2026-02-01", "brent_observation_month_complete"])
        )
        self.assertTrue(bool(updated.loc["2026-02-01", "brent_usd_bbl_month_complete"]))
        original = out.set_index("date")
        for horizon, base in ((1, "2026-01-01"), (3, "2025-11-01")):
            with self.subTest(horizon=horizon):
                prefix = f"brent_return_fwd_{horizon}m"
                self.assertEqual(
                    original.loc[base, f"{prefix}_target_date"], "2026-02-01"
                )
                return_pct = original.loc[base, f"{prefix}_pct"]
                self.assertEqual(
                    (
                        bool(original.loc[base, f"{prefix}_target_complete"]),
                        None if pd.isna(return_pct) else round(return_pct, 8),
                    ),
                    (False, None),
                )
                self.assertEqual(
                    updated.loc[base, f"{prefix}_target_date"], "2026-02-01"
                )
                self.assertTrue(bool(updated.loc[base, f"{prefix}_target_complete"]))
                self.assertAlmostEqual(updated.loc[base, f"{prefix}_pct"], 20.0)
        self.assertFalse(bool(feb["brent_observation_month_complete"]))
        self.assertEqual(len(brent_reads), 1)
        self.assertEqual(feb["cftc_wti_managed_money_net_month_end"], 120)
        self.assertEqual(feb["ice_brent_managed_money_net_month_end"], 120)
        self.assertEqual(feb["baker_hughes_us_oil_rigs_weekly_avg"], 410)

    def test_sync_all_rebuilds_model_from_last_good_data_after_collector_failure(self):
        # Call main() under the mocks: running sync_all.py as __main__ (runpy) lets its launcher replace
        # the interpreter from another virtualenv, dropping every mock (orchestration/isolation.py).
        import scripts.sync_all as sync_all
        from backend.orchestration import runner

        called = []
        envs = {}

        def fake_run(args, cwd, **kwargs):
            step = kwargs["env"]["SR_STEP"].split()[0]
            called.append(step)
            envs[step] = kwargs.get("env") or {}
            return SimpleNamespace(
                returncode=1 if step == "eia/90_sync_all_eia.py" else 0
            )

        with tempfile.TemporaryDirectory() as temp:
            status_path = Path(temp) / "sync_status.json"
            with (
                patch(
                    "os.execv",
                    side_effect=AssertionError(
                        "the test must not replace its interpreter"
                    ),
                ),
                patch("subprocess.run", side_effect=fake_run),
                patch.object(
                    runner, "ibkr_reachable", return_value=(False, "IBKR closed (test)")
                ),
                patch.object(runner, "record_snapshot_skip"),
                patch("backend.markets.energy.health_report.write_health_report"),
                patch("backend.markets.energy.sync_report.watermark", return_value=0),
                patch("backend.markets.energy.sync_report.report", return_value=[]),
                patch(
                    "backend.collectors.monitoring.provider_state.report_noncollection"
                ),
                patch("backend.collectors.monitoring.registry.report_noncollection"),
                patch("builtins.print"),
                patch.dict(
                    "os.environ",
                    {
                        "SR_SYNC_STATUS_PATH": str(status_path),
                        "DATA_SOURCE_ICE_ENABLED": "true",
                    },
                ),
            ):
                code = sync_all.main([])
            status = json.loads(status_path.read_text())

        # The run still reports failure, but the model is rebuilt from the previous
        # clean EIA file and told which collector failed.
        self.assertEqual(code, 1)
        self.assertIn("pipeline/01_validate.py", called)
        self.assertIn("cftc/40_sync_disaggregated.py", called)
        self.assertIn("cftc/42_brent_ice.py", called)
        self.assertNotIn("rigs/50_baker_hughes_north_america.py", called)
        for step in (
            "pipeline/02_build_monthly_model_table.py",
            "pipeline/03_build_features.py",
            "pipeline/04_latest_snapshot.py",
            "asof/61_current_trading_snapshot.py",
        ):
            self.assertIn(step, called)
            self.assertEqual(
                json.loads(envs[step]["SR_SYNC_FAILED_STEPS"]),
                ["eia/90_sync_all_eia.py"],
            )
        self.assertTrue(status["model_built"])
        self.assertEqual(
            status["failed"], [{"step": "eia/90_sync_all_eia.py", "exit": 1}]
        )

    def test_latest_snapshot_uses_each_metrics_latest_available_value(self):
        script = common.ROOT / "backend/analytics/pipeline/latest_snapshot.py"
        with tempfile.TemporaryDirectory() as temp:
            temp_root = Path(temp)
            model_dir = temp_root / "data" / "model"
            model_dir.mkdir(parents=True)
            features = pd.DataFrame(
                [
                    {
                        "date": "2026-01-01",
                        "jodi_metric": 10.0,
                        "eia_metric": 100.0,
                        "brent_return_fwd_1m_pct": 5.0,
                    },
                    {
                        "date": "2026-02-01",
                        "jodi_metric": pd.NA,
                        "eia_metric": 101.0,
                        "brent_return_fwd_1m_pct": pd.NA,
                    },
                ]
            )
            source = model_dir / "oil_monthly_features.csv"
            features["eia_month_complete"] = [True, False]
            seed_csv(source, features)
            common.atomic_write_json(
                {
                    "features_sha256": path_io.data_digest(source),
                    "completeness": {"eia_metric": "eia_month_complete"},
                },
                source.with_suffix(".meta.json"),
            )

            with (
                patch.object(common, "ROOT", temp_root),
                patch.object(common, "DATA", temp_root / "data"),
                patch("builtins.print"),
            ):
                runpy.run_path(str(script), run_name="__main__")
                report_path = temp_root / "reports" / "latest_oil_snapshot.csv"
                prior_report = report_path.read_bytes()
                seed_csv(source, features.assign(eia_month_complete=True))
                with self.assertRaisesRegex(SystemExit, "dataset fingerprint"):
                    runpy.run_path(str(script), run_name="__main__")
                self.assertEqual(report_path.read_bytes(), prior_report)

            out = pd.read_csv(report_path)

        jodi = out[out["metric"] == "jodi_metric"].iloc[0]
        eia = out[out["metric"] == "eia_metric"].iloc[0]
        self.assertEqual(jodi["value"], 10.0)
        self.assertEqual(jodi["observation_date"], "2026-01-01")
        self.assertEqual(jodi["lag_months"], 1)
        self.assertEqual(eia["value"], 101.0)
        self.assertEqual(eia["observation_date"], "2026-02-01")
        self.assertEqual(eia["lag_months"], 0)
        self.assertFalse(eia["month_complete"])
        self.assertNotIn("brent_return_fwd_1m_pct", set(out["metric"]))


if __name__ == "__main__":
    unittest.main()
