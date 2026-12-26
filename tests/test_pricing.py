import json
from datetime import date
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import io
from contextlib import redirect_stdout

import pandas as pd

from backend.markets.pricing.build import analytics, calculate, delivery_month, prepare
from backend.markets.pricing.validation import validate_frame
from backend.markets.pricing.sync import main as pricing_main
from backend.collectors.eia import _sync as eia_sync
from storage_seed import seed_csv, seed_text
from backend.storage.path_io import read_data_bytes, read_dataset_csv

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/pricing_series.json").read_text())


def series(values, dates=("2024-04-04", "2024-04-05")):
    return pd.Series(values, index=pd.to_datetime(dates), dtype=float)


class PricingTests(unittest.TestCase):
    def test_conversion_and_crack_per_barrel_of_crude(self):
        output = calculate(
            {
                "wti_m1": series([80, -37.63]),
                "wti_m2": series([81, 20]),
                "rbob_m1": series([2, 1]),
                "ulsd_m1": series([3, 2]),
            }
        )
        self.assertAlmostEqual(output["rbob_crack_m1"][0].iloc[0], 4)
        self.assertAlmostEqual(output["ulsd_crack_m1"][0].iloc[0], 46)
        self.assertAlmostEqual(output["crack321_m1"][0].iloc[0], 18)
        self.assertAlmostEqual(output["rbob_crack_m1"][0].iloc[1], 79.63)
        self.assertEqual(output["wti_m1_m2"][0].iloc[0], -1)
        self.assertTrue(output["crack321_m1"][1]["archival"])

    def test_same_date_only_and_nulls_are_preserved(self):
        output = calculate(
            {
                "nyh_gasoline": series([2, None]),
                "usgc_gasoline": series([1.9, 2]),
                "wti_spot": series([80], ["2024-04-05"]),
            }
        )
        values = output["nyh_usgc_gasoline"][0]
        self.assertAlmostEqual(values.iloc[0], 4.2)
        self.assertTrue(pd.isna(values.iloc[1]))
        self.assertTrue(output["nyh_gasoline_crack"][0].isna().all())
        self.assertTrue(output["nyh_usgc_jet"][0].empty)
        points, seasons = analytics(values)
        self.assertIsNone(points[1]["value"])
        self.assertEqual(seasons[0]["count"], 1)

    def test_percentiles_have_minimum_and_no_future_leakage(self):
        values = pd.Series(
            range(300), index=pd.date_range("2020-01-01", periods=300), dtype=float
        )
        short, _ = analytics(values.iloc[:252])
        long, _ = analytics(values)
        self.assertIsNone(short[250]["percentile5y"])
        self.assertEqual(short[251]["percentile5y"], 100)
        self.assertEqual(short, long[:252])
        tie, _ = analytics(values * 0)
        self.assertAlmostEqual(tie[251]["percentile5y"], 100 * 126.5 / 252)

    def write_source(self, root, name, periods, values):
        cfg = CONFIG[name]
        path = root / "data/clean/eia" / f"{name}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(
            dict(
                period=periods,
                value=values,
                series=cfg["series_id"],
                units=cfg["expected_unit"],
            )
        ).pipe(lambda frame: seed_csv(path, frame))

    def test_publication_identity_spec_transition_and_status(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_source(
                root,
                "pricing_ulsd_m1",
                ["2013-03-28", "2013-04-01", "2024-04-05"],
                [3, 3.1, 2.773],
            )
            self.write_source(root, "pricing_wti_m1", ["2024-04-05"], [86.91])
            self.write_source(root, "pricing_wti_spot", ["2026-10-06"], [96.24])
            index = prepare(
                root,
                CONFIG,
                [{"series": "pricing_rbob_m1", "error": "outage"}],
                date(2026, 10, 11),
            )
            entries = {entry["id"]: entry for entry in index["series"]}
            self.assertEqual(entries["wti_m1"]["status"], "archival")
            self.assertEqual(entries["wti_spot"]["status"], "current")
            self.assertEqual(entries["rbob_m1"]["status"], "unavailable")
            self.assertEqual(index["liveCurves"]["status"], "unavailable")
            # No options database: the bar-close series is published as unavailable, never built from settlements.
            bars = entries["contract_cl1_cl2_bars"]
            self.assertEqual(
                (bars["status"], bars["basis"], bars["latestDate"]),
                ("unavailable", "historical_bar", None),
            )
            self.assertIn("options database", bars["reason"])
            for product in ("cl", "bz"):
                for far in (2, 6, 12):
                    entry = entries[f"contract_{product}1_{product}{far}_bars"]
                    self.assertEqual(
                        (
                            entry["status"],
                            entry["basis"],
                            entry["ranks"],
                            entry["sessions"],
                        ),
                        ("unavailable", "historical_bar", far, 0),
                    )
                    self.assertIn("not a settlement", entry["note"])
            self.assertFalse((root / "data/options/options.sqlite3").exists())
            self.assertEqual(index["failures"][0]["error"], "outage")
            directory = root / "data/derived/pricing"
            curve = json.loads(
                (directory / index["curves"]["ulsd"]["file"]).read_text()
            )
            self.assertEqual(curve["curves"][0]["date"], "2013-04-01")
            self.assertEqual(
                curve["curves"][0]["contracts"][0]["deliveryMonth"], "2013-05"
            )
            self.assertIsNone(curve["curves"][0]["contracts"][0]["rolloverDate"])
            wti = json.loads((directory / index["curves"]["wti"]["file"]).read_text())
            self.assertIsNone(wti["curves"][0]["contracts"][0]["deliveryMonth"])
            self.assertEqual(
                len(read_dataset_csv(root / "data/clean/eia/pricing_ulsd_m1.csv")), 3
            )
            old_index = (directory / "index.json").read_bytes()
            self.write_source(root, "pricing_wti_m1", ["2024-04-08"], [90])
            with self.assertRaisesRegex(ValueError, "cutoff changed"):
                prepare(root, CONFIG, as_of=date(2026, 10, 11))
            self.assertEqual((directory / "index.json").read_bytes(), old_index)

    def test_stale_missing_future_and_units(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_source(root, "pricing_wti_spot", ["2020-01-01"], [60])
            index = prepare(root, CONFIG, as_of=date(2026, 10, 11))
            self.assertEqual(
                next(e for e in index["series"] if e["id"] == "wti_spot")["status"],
                "stale",
            )
            self.write_source(root, "pricing_wti_spot", ["2027-01-01"], [60])
            with self.assertRaisesRegex(ValueError, "future"):
                prepare(root, CONFIG, as_of=date(2026, 10, 11))
            path = root / "data/clean/eia/pricing_wti_spot.csv"
            seed_text(path, "period,value,series,units\n2020-01-01,60,RWTC,$/GAL\n")
            with self.assertRaisesRegex(ValueError, "identity or units"):
                prepare(root, CONFIG)

    def test_delivery_month_year_boundary_and_sync_registration(self):
        self.assertEqual(delivery_month("2023-12-29", 4), "2024-04")
        from backend.orchestration.tiers import FAST

        self.assertIn("pricing/sync.py", [step.script for step in FAST.collection])

    def test_provider_validation_precedes_clean_commit_and_revisions_preserve_history(
        self,
    ):
        name = "pricing_wti_m1"
        cfg = CONFIG[name]
        good = dict(period="2024-04-05", value=86.91, series="RCLC1", units="$/BBL")
        malformed = [
            [{**good, "units": None}],
            [{**good, "series": None}],
            [{**good, "value": "corrupt"}],
            [{**good, "value": "Infinity"}],
            [{**good, "period": "2024-04-08"}],
            [good, good],
            [{**good, "period": "2099-01-01", "value": None}],
            [{**good, "period": "2024-04-05T12:00:00"}],
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.write_source(root, name, ["2024-04-04", "2024-04-05"], [86.59, 86.91])
            path = root / "data/clean/eia" / f"{name}.csv"
            config_path = root / "pricing.json"
            config_path.write_text(json.dumps(CONFIG))
            original = read_data_bytes(path)
            response = SimpleNamespace(
                url="https://api.eia.gov/v2/petroleum/pri/fut/data/"
            )
            with (
                patch.object(eia_sync, "DATA", root / "data"),
                patch.dict("os.environ", {"EIA_API_KEY": "test-key"}),
                patch.object(eia_sync, "append_run_log"),
                patch.object(eia_sync, "print_summary"),
                redirect_stdout(io.StringIO()),
            ):
                for rows in malformed:
                    with (
                        self.subTest(rows=rows),
                        patch.object(
                            eia_sync,
                            "_fetch_all_pages",
                            return_value=(response, {"response": {"data": rows}}),
                        ),
                    ):
                        with self.assertRaises((ValueError, RuntimeError)):
                            eia_sync.sync_eia(
                                name,
                                config_path=config_path,
                                validate_frame=validate_frame,
                            )
                        self.assertEqual(read_data_bytes(path), original)
                revised = [{**good, "value": 87}]
                with patch.object(
                    eia_sync,
                    "_fetch_all_pages",
                    return_value=(response, {"response": {"data": revised}}),
                ):
                    eia_sync.sync_eia(
                        name, config_path=config_path, validate_frame=validate_frame
                    )
                saved = read_dataset_csv(path)
                self.assertEqual(len(saved), 2)
                self.assertEqual(saved["value"].tolist(), [86.59, 87])

    def test_offline_prepare_retains_collection_failures_and_does_not_poll(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "config").mkdir()
            (root / "config/pricing_series.json").write_text(json.dumps(CONFIG))
            (root / "state").mkdir()
            failures = [dict(series="pricing_wti_spot", error="upstream outage")]
            last_collection = dict(
                status="partial",
                finishedAt="2026-10-11T09:00:00+00:00",
                failures=failures,
            )
            health_path = root / "state/pricing_health.json"
            health_path.write_text(
                json.dumps(dict(status="partial", lastCollection=last_collection))
            )
            with (
                patch("backend.markets.pricing.sync.sync_eia") as collector,
                patch(
                    "backend.markets.pricing.sync.collect", return_value={"sources": []}
                ) as contracts,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(pricing_main(["--prepare-only"], root=root), 1)
                collector.assert_not_called()
                contracts.assert_not_called()
            index = json.loads((root / "data/derived/pricing/index.json").read_text())
            health = json.loads(health_path.read_text())
            self.assertEqual(index["failures"], failures)
            self.assertEqual(index["collectionMode"], "not_polled")
            self.assertEqual(health["lastCollection"], last_collection)
            with (
                patch("backend.markets.pricing.sync.sync_eia") as collector,
                patch(
                    "backend.markets.pricing.sync.collect", return_value={"sources": []}
                ) as contracts,
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(pricing_main([], root=root), 0)
                contracts.assert_called_once_with(root)
                self.assertCountEqual(
                    [request.args for request in collector.call_args_list],
                    [(name,) for name in CONFIG],
                )
            self.assertEqual(
                json.loads(health_path.read_text())["lastCollection"]["status"], "ok"
            )

    def test_all_four_rank_cracks_and_regime_signs(self):
        prices = {}
        for rank in range(1, 5):
            prices[f"wti_m{rank}"] = series([80 + rank, 80 - rank])
            prices[f"rbob_m{rank}"] = series([2 + rank / 10, 2 + rank / 10])
            prices[f"ulsd_m{rank}"] = series([3 + rank / 10, 3 + rank / 10])
        output = calculate(prices)
        for rank in range(1, 5):
            self.assertAlmostEqual(
                output[f"rbob_crack_m{rank}"][0].iloc[0],
                42 * (2 + rank / 10) - (80 + rank),
            )
            self.assertAlmostEqual(
                output[f"ulsd_crack_m{rank}"][0].iloc[0],
                42 * (3 + rank / 10) - (80 + rank),
            )
            self.assertAlmostEqual(
                output[f"crack321_m{rank}"][0].iloc[0],
                (84 * (2 + rank / 10) + 42 * (3 + rank / 10)) / 3 - (80 + rank),
            )
        for rank in (2, 3, 4):
            self.assertEqual(
                output[f"wti_m1_m{rank}"][0].tolist(), [1 - rank, rank - 1]
            )

    def test_missing_identity_on_one_row_and_invalid_future_null_date_are_rejected(
        self,
    ):
        cfg = CONFIG["pricing_wti_spot"]
        base = dict(period="2020-01-01", value=60, series="RWTC", units="$/BBL")
        for row in [
            {**base, "series": None},
            {**base, "units": None},
            {**base, "period": "2099-01-01", "value": None},
        ]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                validate_frame(pd.DataFrame([base, row]), cfg, "pricing_wti_spot")


if __name__ == "__main__":
    unittest.main()
