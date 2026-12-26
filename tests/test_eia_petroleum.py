import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import pandas as pd
from backend.collectors.eia.petroleum import (
    validate_api,
    config,
    parse_company,
    company_tag,
    sync_api,
)
from backend.collectors.eia.petroleum_build import indicators, company_series
from backend.collectors.eia.petroleum_adapter import loader
from backend.markets.energy.units import canonical_unit
from storage_seed import seed_csv, seed_text
from backend.storage.path_io import read_data_bytes, read_dataset_csv


class PetroleumTests(unittest.TestCase):
    def test_exact_gap_and_four_week_average(self):
        p = [
            {"date": d, "value": v}
            for d, v in [
                ("2025-01-03", 10),
                ("2025-01-10", 20),
                ("2025-01-24", 40),
                ("2025-01-31", None),
            ]
        ]
        indicators(
            p,
            "weekly",
            denominator={"2025-01-03": 100, "2025-01-10": 100, "2025-01-24": 200},
        )
        self.assertEqual(p[1]["change"], 10)
        self.assertIsNone(p[2]["change"])
        self.assertIsNone(p[2]["average4"])
        self.assertIsNone(p[3]["change"])
        self.assertEqual(p[1]["origin_share_pct"], 20)
        self.assertEqual(p[1]["share_change_pp"], 10)
        self.assertIsNone(p[3]["origin_share_pct"])

    def test_contiguous_average_zero_and_missing(self):
        p = [
            {"date": d, "value": v}
            for d, v in [
                ("2025-01-03", 0),
                ("2025-01-10", 20),
                ("2025-01-17", 40),
                ("2025-01-24", 60),
            ]
        ]
        indicators(p, "weekly")
        self.assertEqual(p[-1]["average4"], 30)
        self.assertIsNone(p[1]["change_pct"])

    def test_monthly_not_row_shifted(self):
        p = [
            {"date": "2024-01-01", "value": 10},
            {"date": "2025-01-01", "value": 15},
            {"date": "2025-03-01", "value": 20},
        ]
        indicators(p, "monthly")
        self.assertEqual(p[1]["yoy"], 5)
        self.assertIsNone(p[-1]["change"])
        self.assertIsNone(p[-1]["average3m"])

    def test_seasonal_requires_five_prior_years(self):
        p = [
            {"date": f"{y}-01-01", "value": float(y - 2000)} for y in range(2019, 2026)
        ]
        indicators(p, "monthly", stocks=True)
        self.assertIsNone(p[4]["seasonal_deviation"])
        self.assertEqual(p[-1]["seasonal_average"], 22)
        self.assertEqual(p[-1]["seasonal_deviation"], 3)

    def row(self, **kw):
        return dict(
            period="2025-01-03",
            series="WPRSTUS1",
            value="100",
            units="MBBL",
            duoarea="NUS",
            product="EPLLPZ",
            process="SAE",
            **{"series-description": "Propane"},
            **kw,
        )

    def test_schema_units_wrong_series_and_duplicates(self):
        cfg = {**config()["stocks"], "facets": {"series": ["WPRSTUS1"]}}
        r = self.row()
        self.assertEqual(validate_api([r], cfg).value.iloc[0], 100)
        for rows in [
            [{**r, "units": "MBBL/D"}],
            [{**r, "series": "WCESTUS1"}],
            [r, r],
            [{**r, "period": "2025-01"}],
            [{**r, "value": "oops"}],
        ]:
            with self.assertRaises(ValueError):
                validate_api(rows, cfg)
        missing = validate_api([{**r, "value": "W"}], cfg)
        self.assertTrue(pd.isna(missing.value.iloc[0]))

    def test_production_filters_overlapping_totals_and_volumes(self):
        r = {
            **self.row(),
            "period": "2025-01",
            "series": "MCRFPTX2",
            "units": "MBBL/D",
            "duoarea": "STX",
            "product": "EPC0",
            "process": "FPF",
        }
        d = validate_api(
            [
                r,
                {**r, "series": "MCRFPP32", "duoarea": "R30"},
                {**r, "series": "MCRFPTX1", "units": "MBBL"},
            ],
            config()["production"],
        )
        self.assertEqual(d.series.tolist(), ["MCRFPTX2"])

    def test_company_workbook_address_names_its_period(self):
        base = "https://www.eia.gov/petroleum/imports/companylevel/archive/"
        self.assertEqual(company_tag(base + "2025/data/impa25d.xlsx"), "2025")
        self.assertEqual(company_tag(base + "2026/2026_10/data/import.xlsx"), "2026-10")
        for url in (
            base + "2025/data/impa25d.html",
            "https://evil.test/petroleum/imports/companylevel/archive/2024/data/a.xls",
        ):
            with self.assertRaises(ValueError):
                company_tag(url)

    def test_company_old_codes_dates_missing_and_joint_dimensions(self):
        from io import BytesIO

        frame = pd.DataFrame(
            {
                "RPT_PERIOD": ["8601", "198602", "1986-02-28"],
                "R_S_NAME": ["A", "A", "B"],
                "LINE_NUM": ["1", "2", "1"],
                "PROD_NAME": ["CRUDE OIL"] * 3,
                "PROD_CODE": ["16", "20", "25"],
                "PORT_CODE": ["0001"] * 3,
                "PORT_CITY": ["Port"] * 3,
                "PORT_PADD": ["1"] * 3,
                "GCTRY_CODE": ["260"] * 3,
                "CNTRY_NAME": ["CANADA"] * 3,
                "QUANTITY": ["10", "W", "20"],
            }
        )
        stream = BytesIO()
        frame.to_excel(stream, index=False)
        result = parse_company(
            stream.getvalue(), "https://www.eia.gov/archive/1986/data/impa86d.xls"
        )
        self.assertEqual(result.period.tolist(), ["1986-01", "1986-02", "1986-02"])
        self.assertTrue(pd.isna(result.value.iloc[1]))
        self.assertEqual(result.PORT_CODE.iloc[0], "0001")
        grouped = list(company_series(result))
        port = next(x for x in grouped if x["dimension"] == "port")
        self.assertIsNone(port["points"][-1]["value"])
        self.assertEqual(port["points"][-1]["reported_rows"], 2)

    def test_error_preserves_cached_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/eia_petroleum/stocks.csv"
            path.parent.mkdir(parents=True)
            seed_text(path, "period,value\n2024-01-05,10\n")
            before = read_data_bytes(path)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.petroleum._fetch_all_pages",
                    side_effect=RuntimeError("outage"),
                ),
            ):
                with self.assertRaises(RuntimeError):
                    sync_api("stocks", config()["stocks"], root)
            self.assertEqual(read_data_bytes(path), before)

    def test_api_revision_first_seen_and_deleted_period(self):
        cfg = {**config()["stocks"], "facets": {"series": ["WPRSTUS1"]}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.petroleum._fetch_all_pages",
                    return_value=(None, {"response": {"data": [self.row()]}}),
                ),
            ):
                self.assertEqual(
                    sync_api("stocks", cfg, root), (1, 1, 0)
                )  # total, added, revised (run log)
            path = root / "data/clean/eia_petroleum/stocks.csv"
            first = read_dataset_csv(path).first_seen_at.iloc[0]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.petroleum._fetch_all_pages",
                    return_value=(
                        None,
                        {"response": {"data": [{**self.row(), "value": "110"}]}},
                    ),
                ),
            ):
                self.assertEqual(sync_api("stocks", cfg, root), (1, 0, 1))
            d = read_dataset_csv(path)
            self.assertEqual(d.first_seen_at.iloc[0], first)
            self.assertEqual(d.value.iloc[0], 110)
            self.assertGreater(
                len(list((root / "data/raw/eia_petroleum/snapshots").glob("*.bin"))), 1
            )

    def test_adapter_preserves_frequency_units_and_unknown_release(self):
        self.assertEqual(canonical_unit("$/GAL", "EIA"), "USD/gal")
        frame = pd.DataFrame(
            [{**self.row(), "source_url": "https://api.eia.gov", "release_date": None}]
        )
        definition, points = next(
            loader(
                "stocks", {**config()["stocks"], "facets": {"series": ["WPRSTUS1"]}}
            )(frame.to_csv(index=False).encode())
        )
        self.assertEqual(definition.frequency, "weekly")
        self.assertEqual(definition.unit, "kb")
        self.assertEqual(definition.product, "propane")
        self.assertIsNone(points[0].metadata["release_date"])

    def test_missing_requested_series_rejected(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            validate_api([self.row()], config()["stocks"])

    def test_propane_definition_cutoff(self):
        cfg = {**config()["stocks"], "facets": {"series": ["WPRSTUS1"]}}
        frame = validate_api([{**self.row(), "period": "2014-12-26"}, self.row()], cfg)
        self.assertEqual(frame.period.tolist(), ["2025-01-03"])

    def test_percentile_requires_history_and_ignores_current(self):
        from backend.markets.energy.analytics import percentile_5y

        points = [
            {"date": str(d.date()), "value": float(i)}
            for i, d in enumerate(pd.date_range("2020-01-01", "2025-01-01", freq="MS"))
        ]
        self.assertEqual(percentile_5y(points, "monthly"), 100)
        self.assertIsNone(percentile_5y(points[1:], "monthly"))

    def test_incremental_window_and_authoritative_deletion(self):
        cfg = {**config()["stocks"], "facets": {"series": ["WPRSTUS1"]}}
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [
                {**self.row(), "period": "2015-01-02"},
                {**self.row(), "period": "2025-01-10"},
                {**self.row(), "period": "2025-01-17"},
                self.row(),
            ]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.petroleum._fetch_all_pages",
                    return_value=(None, {"response": {"data": rows}}),
                ),
            ):
                sync_api("stocks", cfg, root)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.petroleum._fetch_all_pages",
                    return_value=(
                        None,
                        {
                            "response": {
                                "data": [
                                    self.row(),
                                    {**self.row(), "period": "2025-01-17"},
                                ]
                            }
                        },
                    ),
                ) as fetch,
            ):
                sync_api("stocks", cfg, root)
                self.assertEqual(fetch.call_args.args[1]["start"], "2023-01-17")
            frame = read_dataset_csv(root / "data/clean/eia_petroleum/stocks.csv")
            self.assertEqual(
                frame.period.tolist(), ["2015-01-02", "2025-01-03", "2025-01-17"]
            )

    def test_build_only_emits_nulls_and_latest_missing(self):
        from backend.collectors.eia.petroleum_build import build

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/eia_petroleum.json").write_text(
                json.dumps(
                    {
                        "stocks": {
                            **config()["stocks"],
                            "facets": {"series": ["WPRSTUS1"]},
                        }
                    }
                )
            )
            path = root / "data/clean/eia_petroleum/stocks.csv"
            path.parent.mkdir(parents=True)
            pd.DataFrame(
                [
                    {
                        **self.row(),
                        "source_url": "https://api.eia.gov",
                        "release_date": None,
                    },
                    {
                        **self.row(),
                        "period": "2025-01-10",
                        "value": None,
                        "source_url": "https://api.eia.gov",
                        "release_date": None,
                    },
                ]
            ).pipe(lambda f: seed_csv(path, f))
            catalog = build(root)
            self.assertIsNone(catalog[0]["latest_value"])
            self.assertIsNone(catalog[0]["summary"]["percentile_5y"])
            output = json.loads(
                (
                    root
                    / "data/derived/eia_petroleum/generations"
                    / catalog[0]["generation"]
                    / "series/WPRSTUS1.json"
                ).read_text()
            )
            self.assertIsNone(output["points"][-1]["value"])
            self.assertIsNone(output["points"][-1]["release_date"])
            # An unchanged generation is not rewritten on the next run (only the catalog, when collector health changes).
            series_file = (
                root
                / "data/derived/eia_petroleum/generations"
                / catalog[0]["generation"]
                / "series/WPRSTUS1.json"
            )
            before = series_file.stat().st_mtime_ns
            with patch(
                "backend.collectors.eia.petroleum_build.atomic_write_json"
            ) as write:
                self.assertEqual(build(root), catalog)
            write.assert_not_called()
            self.assertEqual(series_file.stat().st_mtime_ns, before)
            (root / "state").mkdir(exist_ok=True)
            (root / "state/eia_petroleum.json").write_text('{"status":"ok"}')
            with patch(
                "backend.collectors.eia.petroleum_build.atomic_write_json"
            ) as write:
                build(root)
            self.assertEqual(
                sorted(c.args[1].name for c in write.call_args_list),
                ["catalog.json", "catalog.json"],
            )

    def test_rail_geography_and_config_failure_boundary(self):
        from backend.collectors.eia.petroleum_adapter import datasets

        cfg = config()["rail"]
        row = {
            **self.row(),
            "period": "2025-01",
            "series": "ESM_EPC0_RAIL_NCA-NUS_MBBL",
            "duoarea": "NCA-NUS",
            "product": "EPC0",
            "process": "RAIL",
            "source_url": "https://api.eia.gov",
            "release_date": None,
        }
        definition, _ = next(
            loader("rail", cfg)(pd.DataFrame([row]).to_csv(index=False).encode())
        )
        self.assertEqual(definition.country, "CA")
        row.update(series="ESM_EPC0_RAIL_ZAMN-ZAMN_MBBL", duoarea="ZAMN-ZAMN")
        definition, _ = next(
            loader("rail", cfg)(pd.DataFrame([row]).to_csv(index=False).encode())
        )
        self.assertIsNone(definition.country)
        self.assertEqual(definition.region, "North America")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/eia_petroleum.json").write_text("{broken")
            path = root / "data/clean/eia_petroleum/rail.csv"
            path.parent.mkdir(parents=True)
            seed_text(path, "cached\n")
            jobs = datasets(root)
            self.assertEqual(len(jobs), 1)
            with self.assertRaises(ValueError):
                list(jobs[0].loader(b"cached"))


if __name__ == "__main__":
    unittest.main()
