import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.collectors.official_inventories.parsers import (
    UK_COLUMNS,
    numeric,
    uk_stocks,
)
from backend.collectors.official_inventories.sync import (
    annotate,
    keep_report_text,
    stored_report_texts,
    validate_payload,
    run,
    SOURCES,
    Downloads,
)
from backend.collectors.official_inventories.adapter import load

from tests.synthetic_documents import uk_monthly_stocks


def japan_report(text, sha="a" * 64):
    point = dict(period="2026-07", raw_sha256=sha, native=dict(report_text=text))
    return [dict(code="total", points=[point])]


def test_another_pdf_library_version_does_not_revise_archived_japan_reports(tmp_path):
    path = tmp_path / "japan.json"
    assert stored_report_texts(path) == {}
    published = japan_report("備蓄  \n原油 1 ,914万kl \n")
    path.write_text(json.dumps(dict(series=published)))
    stored = stored_report_texts(path)

    respaced = "備蓄 \n原油 1,914 万kl \n"
    assert keep_report_text(japan_report(respaced), stored) == published
    # Changed text and another report keep what was extracted.
    changed = respaced.replace("914", "915")
    for text, sha in ((changed, "a" * 64), (respaced, "b" * 64)):
        items = keep_report_text(japan_report(text, sha), stored)
        assert items == japan_report(text, sha)


def payload(items, source="uk"):
    cfg = SOURCES[source]
    return dict(
        schema_version=1,
        source=cfg["source"],
        country=cfg["country"],
        terms=cfg["terms"],
        series=items,
    )


class OfficialInventoryTests(unittest.TestCase):
    def _uk_with_extra_column(self, header=None, value=None):
        import io, openpyxl

        workbook = openpyxl.load_workbook(io.BytesIO(uk_monthly_stocks()))
        sheet = workbook["Month"]
        width = sheet.max_column
        for column in (
            width + 1,
            width + 2,
        ):  # the 2026-10-30 release added two trailing blank columns
            sheet.cell(
                row=7, column=column, value=header if column == width + 1 else None
            )
        if value is not None:
            sheet.cell(row=9, column=width + 2, value=value)
        out = io.BytesIO()
        workbook.save(out)
        return out.getvalue()

    def test_uk_trailing_blank_columns_are_not_a_schema_change(self):
        expected = uk_stocks(uk_monthly_stocks())
        self.assertEqual(uk_stocks(self._uk_with_extra_column()), expected)

    def test_uk_header_spacing_around_slashes_is_not_a_schema_change(self):
        names = [
            (name.replace("diesel/ gas", "diesel / gas"), product, scope)
            for name, product, scope in UK_COLUMNS
        ]
        with patch("tests.synthetic_documents.UK_COLUMNS", names):
            content = uk_monthly_stocks()
        self.assertEqual(len(uk_stocks(content)), 22)

    def test_uk_named_or_populated_extra_column_still_fails_closed(self):
        for content in (
            self._uk_with_extra_column(header="New stock category"),
            self._uk_with_extra_column(value=123),
        ):
            with self.assertRaisesRegex(ValueError, "UK monthly stock schema changed"):
                uk_stocks(content)

    def test_uk_bilateral_adjustments_and_overlapping_totals_separate(self):
        items = uk_stocks(uk_monthly_stocks())
        self.assertEqual(len(items), 22)
        self.assertEqual(sum(s["metric"] == "stock_adjustment" for s in items), 3)
        self.assertEqual({s["unit"] for s in items}, {"kt"})
        self.assertTrue(all(s["points"][0]["period"] == "2024-01" for s in items))
        crude = [s for s in items if s["product"] == "crude"]
        self.assertEqual(len({s["scope"] for s in crude}), 3)
        self.assertEqual(numeric("-12.5", negative=True), -12.5)
        with self.assertRaises(ValueError):
            numeric("-12.5")

    def test_validation_rejects_duplicates_bad_dates_and_provenance(self):
        content = uk_monthly_stocks()
        p = payload(
            annotate(
                uk_stocks(content),
                content,
                "https://assets.publishing.service.gov.uk/official.xlsx",
            )
        )
        validate_payload(p)
        p["series"][0]["points"].append(p["series"][0]["points"][0])
        with self.assertRaises(ValueError):
            validate_payload(p)
        p["series"][0]["points"].pop()
        p["series"][0]["points"][0]["period"] = "2026-13"
        with self.assertRaises(ValueError):
            validate_payload(p)
        p["series"][0]["points"][0]["period"] = "2024-01"
        p["series"][0]["points"][0]["raw_sha256"] = "invalid"
        with self.assertRaises(ValueError):
            validate_payload(p)

    def test_fetch_failure_keeps_committed_snapshot_and_last_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean = root / "data/clean/official_inventories/uk.json"
            clean.parent.mkdir(parents=True)
            clean.write_bytes(b"previous valid snapshot")
            state = root / "state/official_inventories_uk.json"
            state.parent.mkdir()
            state.write_text(
                json.dumps({"status": "ok", "last_success_at": "2026-09-01"})
            )
            with (
                patch.object(
                    Downloads, "get", side_effect=PermissionError("robots disallow")
                ),
                patch("backend.collectors.official_inventories.sync.append_run_log"),
            ):
                with self.assertRaises(PermissionError):
                    run("uk", root)
            self.assertEqual(clean.read_bytes(), b"previous valid snapshot")
            health = json.loads(state.read_text())
            self.assertEqual(health["status"], "error")
            self.assertEqual(health["last_success_at"], "2026-09-01")

    def test_cached_normalization_checks_clean_and_raw_integrity(self):
        import hashlib
        from backend.markets.energy.adapters import Dataset
        from backend.markets.energy.store import Store
        from backend.markets.energy.sync import sync

        content = uk_monthly_stocks()
        items = annotate(
            uk_stocks(content),
            content,
            "https://assets.publishing.service.gov.uk/official.xlsx",
        )[:1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/official_inventories/uk.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(payload(items)))
            raw = (
                root
                / "data/raw/official_inventories/uk"
                / (hashlib.sha256(content).hexdigest() + ".bin")
            )
            raw.parent.mkdir(parents=True)
            raw.write_bytes(content)
            state = root / "state/official_inventories_uk.json"
            state.parent.mkdir()
            state.write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "clean_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                )
            )
            production_state = root / "state/official_production.json"
            production_state.write_text(json.dumps({"files": {}}))
            dataset = Dataset("DESNZ", "uk", str(path.relative_to(root)), load)
            with (
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
                patch("builtins.print"),
            ):
                self.assertEqual(
                    sync(root, normalize_only=True, only_sources=["DESNZ"]), []
                )
                production_state.write_text("{broken sibling production state")
                sibling_failures = sync(
                    root, normalize_only=True, only_sources=["DESNZ"]
                )
                self.assertIn(("DESNZ", "official_production", 1), sibling_failures)
                self.assertNotIn(("DESNZ", "uk", 1), sibling_failures)
                production_state.write_text(json.dumps({"files": {}}))
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                self.assertTrue(sync(root, normalize_only=True, only_sources=["DESNZ"]))
                path.write_bytes(original)
                raw.write_bytes(b"corrupt raw report")
                self.assertTrue(sync(root, normalize_only=True, only_sources=["DESNZ"]))
            store = Store(root)
            try:
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    len(items[0]["points"]),
                )
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM sync_runs WHERE status='error' AND dataset='uk'"
                    ).fetchone()[0],
                    2,
                )
            finally:
                store.close()

    def test_partial_history_download_cannot_erase_existing_observations(self):
        content = uk_monthly_stocks()
        items = annotate(
            uk_stocks(content),
            content,
            "https://assets.publishing.service.gov.uk/official.xlsx",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/official_inventories/uk.json"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(payload(items)))
            old = path.read_bytes()
            shortened = json.loads(json.dumps(items))
            shortened[0]["points"] = shortened[0]["points"][1:]
            with (
                patch.object(Downloads, "get", return_value=b"terms"),
                patch(
                    "backend.collectors.official_inventories.sync.collect_uk",
                    return_value=shortened,
                ),
                patch("backend.collectors.official_inventories.sync.append_run_log"),
            ):
                with self.assertRaisesRegex(ValueError, "truncate"):
                    run("uk", root)
            self.assertEqual(path.read_bytes(), old)

    def test_eia_days_and_subcategories_keep_distinct_identity(self):
        from backend.collectors.eia.petroleum import config
        from backend.collectors.eia.petroleum_adapter import loader

        cfg = config()["inventory_cover"]
        out = io.StringIO()
        w = csv.DictWriter(
            out,
            [
                "period",
                "series",
                "value",
                "units",
                "duoarea",
                "series-description",
                "product",
                "process",
                "source_url",
            ],
        )
        w.writeheader()
        for code, product in cfg["product_by_series"].items():
            w.writerow(
                dict(
                    period="2026-10-02",
                    series=code,
                    value=25,
                    units="DAYS",
                    duoarea="NUS",
                    **{"series-description": code},
                    product=product,
                    process="VSD",
                    source_url=cfg["release_page"],
                )
            )
        batches = list(loader("inventory_cover", cfg)(out.getvalue().encode()))
        self.assertEqual(len(batches), 5)
        self.assertEqual({s.unit for s, _ in batches}, {"days"})
        self.assertIn("propane_propylene", {s.product for s, _ in batches})
        self.assertEqual(len({s.scope for s, _ in batches}), 5)

    def test_australia_akamai_interstitial_sets_manual_import_hold_and_retains_snapshot(
        self,
    ):
        from backend.collectors.official_inventories.sync import AccessRestrictedError
        from backend.common.source_hold import read_hold

        challenge = (
            b'<!DOCTYPE html><html><head><meta http-equiv="refresh" '
            b"content=\"5; URL='/publications/australian-petroleum-statistics-2026?bm-verify=abc'\" />"
            b"</head><body><script>function triggerInterstitialChallenge() "
            b'{xhr.open("POST", "/_sec/verify?provider=interstitial", false);}</script></body></html>'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean = root / "data/clean/official_inventories/australia.json"
            clean.parent.mkdir(parents=True)
            clean.write_bytes(b"previous valid australia snapshot")
            state = root / "state/official_inventories_australia.json"
            state.parent.mkdir()
            state.write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "last_success_at": "2026-12-09T06:07:31+00:00",
                        "records": 6990,
                    }
                )
            )
            with (
                patch.object(
                    Downloads,
                    "get",
                    side_effect=[b"copyright page", challenge],
                ),
                patch("backend.collectors.official_inventories.sync.append_run_log"),
            ):
                with self.assertRaises(AccessRestrictedError):
                    run("australia", root)
            self.assertEqual(clean.read_bytes(), b"previous valid australia snapshot")
            health = json.loads(state.read_text())
            self.assertEqual(health["status"], "permission_required")
            self.assertEqual(health["last_success_at"], "2026-12-09T06:07:31+00:00")
            self.assertEqual(health["records"], 6990)
            hold = read_hold(root, "australia")
            self.assertIsNotNone(hold)
            self.assertEqual(hold["kind"], "manual_import")


if __name__ == "__main__":
    unittest.main()
