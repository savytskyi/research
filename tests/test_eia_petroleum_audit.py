"""Regression evidence for the second petroleum implementation audit."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
import json
import unittest
import pandas as pd
from backend.collectors.eia.petroleum import (
    config,
    sync_api,
    import_company,
    clean_path,
    read_company,
)
from backend.collectors.eia.petroleum_build import build, company_series, indicators
from backend.collectors.eia.petroleum_validate import validate_company
from backend.collectors.eia._sync import _fetch_all_pages
from storage_seed import seed_csv
from backend.storage.path_io import read_data_bytes
from tests import energy_published as published


class AuditTests(unittest.TestCase):
    def cfg(self):
        return {**config()["stocks"], "facets": {"series": ["WPRSTUS1"]}}

    def row(self, period="2025-01-03", value="100"):
        return {
            "period": period,
            "series": "WPRSTUS1",
            "value": value,
            "units": "MBBL",
            "duoarea": "NUS",
            "product": "EPLLPZ",
            "process": "SAXP",
            "series-description": "Propane stocks",
            "source_url": "https://api.eia.gov",
            "publication_status": "preliminary_weekly",
        }

    def company(
        self,
        period="2025-01",
        company="A",
        origin="260",
        name="CANADA",
        port="0401",
        value=10,
    ):
        return dict(
            period=period,
            R_S_NAME=company,
            LINE_NUM="1",
            PROD_NAME="CRUDE OIL",
            PORT_CODE=port,
            PORT_CITY="BOSTON",
            PORT_PADD="1",
            GCTRY_CODE=origin,
            CNTRY_NAME=name,
            value=value,
            QUANTITY=str(value),
            units="MBBL",
            source_url="https://www.eia.gov/source.xls",
            source_row=2,
            release_date=None,
            publication_status="monthly_revisable",
            first_seen_at="2025-03-01T00:00:00+00:00",
        )

    def setup(self, root):
        (root / "config").mkdir()
        (root / "config/eia_petroleum.json").write_text(
            json.dumps({"stocks": self.cfg()})
        )
        p = clean_path(root, "stocks")
        p.parent.mkdir(parents=True)
        pd.DataFrame([self.row()]).pipe(lambda f: seed_csv(p, f))

    def test_pagination_total_must_stay_constant_and_explicit(self):
        for pages in [
            [
                {"response": {"total": 3, "data": [{"a": 1}]}},
                {"response": {"total": 2, "data": [{"a": 2}]}},
            ],
            [{"response": {"data": [{"a": 1}]}}],
            [{"response": {"total": 0, "data": [{"a": 1}]}}],
            [
                {"response": {"total": 2, "data": [{"a": 1}]}},
                {"response": {"total": 2, "data": []}},
            ],
        ]:
            with (
                self.subTest(pages=pages),
                patch(
                    "backend.collectors.eia._sync._get_page",
                    side_effect=[SimpleNamespace(json=lambda p=p: p) for p in pages],
                ),
            ):
                with self.assertRaises(RuntimeError):
                    _fetch_all_pages("url", {}, "secret", 1)

    def test_nonfinite_api_values_rejected(self):
        from backend.collectors.eia.petroleum import validate_api

        for value in ["inf", "-inf", float("inf")]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_api([self.row(value=value)], self.cfg())

    def test_regressing_response_keeps_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup(root)
            before = read_data_bytes(clean_path(root, "stocks"))
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.petroleum._fetch_all_pages",
                    return_value=(
                        None,
                        {"response": {"data": [self.row("2024-01-05")]}},
                    ),
                ),
            ):
                with self.assertRaisesRegex(ValueError, "regresses"):
                    sync_api("stocks", self.cfg(), root)
            self.assertEqual(read_data_bytes(clean_path(root, "stocks")), before)

    def test_failed_artifact_build_keeps_published_generation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup(root)
            meta = build(root)[0]
            catalog = root / "data/derived/eia_petroleum/catalog.json"
            before = catalog.read_bytes()
            old_history = (
                root
                / "data/derived/eia_petroleum/generations"
                / meta["generation"]
                / "series/WPRSTUS1.json"
            )
            history = old_history.read_bytes()
            pd.DataFrame([self.row(value="110")]).pipe(
                lambda f: seed_csv(clean_path(root, "stocks"), f)
            )
            with patch(
                "backend.collectors.eia.petroleum_build.atomic_write_json",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    build(root)
            self.assertEqual(catalog.read_bytes(), before)
            self.assertEqual(old_history.read_bytes(), history)
            newer = build(root)[0]
            self.assertNotEqual(newer["generation"], meta["generation"])
            self.assertEqual(old_history.read_bytes(), history)

    URL = "https://www.eia.gov/petroleum/imports/companylevel/archive/2025/"
    ANNUAL = URL + "data/impa25d.xls"

    def imported(self, root, url, frame):
        workbook = root / "download.xlsx"
        workbook.write_bytes(url.encode())
        with (
            patch("backend.collectors.eia.petroleum.parse_company", return_value=frame),
            patch("requests.sessions.Session.request") as request,
        ):
            import_company(root, workbook, url)
        request.assert_not_called()
        return read_company(clean_path(root, "company"))

    def monthly(self, month, value=10):
        url = f"{self.URL}2025_{month:02d}/data/import.xlsx"
        row = self.company(period=f"2025-{month:02d}", value=value)
        return url, pd.DataFrame([{**row, "source_url": url}])

    def test_imported_annual_workbook_supersedes_its_months(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.imported(root, *self.monthly(1))
            history = self.imported(root, *self.monthly(2))
            self.assertEqual(history.period.tolist(), ["2025-01", "2025-02"])
            state = json.loads((root / "state/eia_company.json").read_text())
            self.assertEqual(state["latest_imported_period"], "2025-02")
            year = pd.DataFrame(
                [
                    {
                        **self.company(period=f"2025-{month:02d}", value=20),
                        "source_url": self.ANNUAL,
                        "source_row": month + 1,
                    }
                    for month in range(1, 13)
                ]
            )
            history = self.imported(root, self.ANNUAL, year)
            self.assertEqual(len(history), 12)
            self.assertEqual(set(history.value), {20})

    def test_incomplete_annual_workbook_keeps_the_stored_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.imported(root, *self.monthly(1))
            before = read_data_bytes(clean_path(root, "company"))
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                self.imported(root, self.ANNUAL, pd.DataFrame([self.company()]))
            self.assertEqual(read_data_bytes(clean_path(root, "company")), before)

    def test_missing_origin_codes_use_distinct_names_and_code_aliases_merge(self):
        rows = [
            self.company(origin=None, name="FORMER U.S.S.R.", value=10),
            self.company(
                company="B", origin=None, name="ABU ZABY", port="401", value=20
            ),
            self.company(company="C", origin="078", name="VIRGIN ISLANDS", value=30),
            self.company(
                company="D", origin="78", name="VIRGIN ISLANDS", port="401", value=40
            ),
        ]
        series = list(company_series(pd.DataFrame(rows)))
        origins = [s for s in series if s["dimension"] == "origin"]
        ports = [s for s in series if s["dimension"] == "port"]
        self.assertEqual(len(origins), 3)
        self.assertEqual(len(ports), 1)
        self.assertEqual(
            next(s for s in origins if s["dimension_key"] == "code:078")["points"][0][
                "value"
            ],
            70,
        )
        self.assertEqual(ports[0]["points"][0]["value"], 100)

    def test_inactive_company_is_missing_in_latest_month_not_zero(self):
        frame = pd.DataFrame(
            [self.company(company="A"), self.company(period="2025-02", company="B")]
        )
        a = next(
            s
            for s in company_series(frame)
            if s["dimension"] == "company" and s["dimension_key"] == "A"
        )
        self.assertEqual(a["latest_observed"]["date"], "2025-01-01")
        self.assertEqual(a["points"][-1]["date"], "2025-02-01")
        self.assertIsNone(a["points"][-1]["value"])
        self.assertEqual(a["points"][-1]["coverage_status"], "not_reported")

    def test_company_clean_validation_rejects_bad_periods_values_and_rows(self):
        for changes in [
            {"period": "2025-13"},
            {"value": float("inf")},
            {"source_row": 1},
            {"source_row": 2.5},
            {"publication_status": "final_weekly"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_company(pd.DataFrame([{**self.company(), **changes}]))

    def test_normalization_isolates_siblings_and_reports_cached_collection_errors(self):
        from backend.markets.energy.sync import sync
        from backend.markets.energy.adapters import Dataset
        from backend.markets.energy.models import Series, Observation

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "input.csv").write_text("source bytes")
            state = root / "state/eia_petroleum.json"
            state.write_text(json.dumps({"stocks": {"status": "ok"}}))
            (root / "state/eia_petroleum_validation.json").write_text(
                json.dumps({"groups": {"stocks": {"status": "ok"}}})
            )
            definition = Series(
                "EIA",
                "WPRSTUS1",
                "US",
                "oil",
                "propane",
                "stocks",
                "weekly",
                "kb",
                "Propane",
            )
            dataset = Dataset(
                "EIA",
                "petroleum_stocks",
                "input.csv",
                lambda _: [
                    (definition, [Observation("2025-01-03", 10, 10, "MBBL", {})])
                ],
                ("eia/petroleum.py", "eia/petroleum_validate.py"),
            )
            with (
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
                patch("builtins.print"),
            ):
                self.assertEqual(
                    sync(
                        root,
                        normalize_only=True,
                        only_sources={"EIA"},
                        failed_steps=["eia/petroleum.py", "eia/petroleum_validate.py"],
                    ),
                    [],
                )
                state.write_text(json.dumps({"stocks": {"status": "error"}}))
                self.assertTrue(sync(root, normalize_only=True, only_sources={"EIA"}))
            catalog = published.catalog(root)
            self.assertEqual(catalog["series"][0]["sync_status"], "error")
            self.assertEqual(catalog["series"][0]["summary"]["latest_value"], 10)

    def test_rolling_percentile_matches_shared_definition_and_handles_leap_day(self):
        from backend.markets.energy.analytics import percentile_5y

        points = [
            {"date": str(d.date()), "value": float(i % 9)}
            for i, d in enumerate(pd.date_range("2017-01-01", "2026-01-01", freq="MS"))
        ]
        indicators(points, "monthly")
        for i in range(len(points)):
            self.assertEqual(
                points[i]["percentile5y"], percentile_5y(points[: i + 1], "monthly")
            )
        leap = [{"date": "2024-02-29", "value": 1}]
        indicators(leap, "weekly")
        self.assertIsNone(leap[0]["percentile5y"])


if __name__ == "__main__":
    unittest.main()
