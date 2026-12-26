"""Synthetic adversarial layouts and point-in-time OPEC policy tests."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.collectors.opec.collector import (
    CAPTION,
    parse_pages,
    production_table,
    forecast_table,
    parse_pdf,
)
from backend.collectors.opec.build import build_pages, target_for
from backend.collectors.opec.sync import immutable, load_releases, sync


def production_block():
    countries = [
        "Algeria",
        "Congo",
        "Equatorial Guinea",
        "Gabon",
        "IR Iran",
        "Iraq",
        "Kuwait",
        "Libya",
        "Nigeria",
        "Saudi Arabia",
        "UAE",
        "Venezuela",
    ]
    return "\n".join(
        [
            "sources  2024 2025 4Q25 1Q26 2Q26 May 26 Jun 26 Jul 26 Jul/Jun",
            *[f"{c}  100 100 100 100 100 100 101 102 1" for c in countries],
            "Total OPEC  1200 1200 1200 1200 1200 1200 1212 1224 12",
        ]
    )


def report():
    return {
        "vintage": "2026-08",
        "released": "2026-08-12",
        "parser_version": 1,
        "production": production_table(production_block(), "secondary", 66),
        "forecasts": [
            {
                "definition": "world_oil_demand",
                "region": "Total World",
                "period": "2027",
                "value": 107.9,
                "unit": "mb/d",
            }
        ],
        "basket": [],
    }


class OpecTest(unittest.TestCase):
    def test_production_and_rounding(self):
        rows = production_table(production_block(), "secondary", 66)
        self.assertEqual(len(rows), 39)
        self.assertEqual(rows[-1]["value"], 1224)
        self.assertEqual(rows[-1]["period"], "2026-07")
        self.assertEqual(
            next(r["country"] for r in rows if r["country"] == "United Arab Emirates"),
            "United Arab Emirates",
        )

    def test_caption_accepts_hyphen_en_and_em_dash(self):
        for sep in ["-", "\u2013", "\u2014"]:
            text = f"intro\nTable 5 {sep} 7: DoC crude oil production based on secondary sources, tb/d\nrows"
            self.assertEqual(
                CAPTION.search(text)[1],
                "DoC crude oil production based on secondary sources, tb/d",
            )
        self.assertIsNone(CAPTION.search("Table 5 : no number"))

    def test_layout_changes_and_wrong_totals_fail_closed(self):
        for bad in [
            production_block().replace("1224", "9999"),
            production_block().replace("102 1", "102 999"),
            production_block().replace("Jul 26", "Aug 27"),
            production_block().replace("102 1", "102 1 9"),
        ]:
            with self.subTest(bad=bad[-80:]):
                with self.assertRaises(ValueError):
                    production_table(bad, "secondary", 66)

    def test_direct_missing_and_starred_not_production(self):
        block = production_block().replace(
            "Saudi Arabia  100 100 100 100 100 100 101 102 1",
            "Saudi Arabia  100 100 100 100 100 .. 101* 102* 1",
        )
        rows = production_table(block, "direct", 66)
        saudi = [r for r in rows if r["country"] == "Saudi Arabia"]
        self.assertTrue(all(r["value"] is None for r in saudi))
        self.assertEqual(saudi[-1]["source_token"], "102*")
        self.assertEqual(saudi[-1]["quantity"], "footnoted_unclassified")
        double = production_block().replace("101 102 1", "101** 102** 1")
        self.assertTrue(
            all(
                r["value"] is None
                for r in production_table(double, "direct", 66)
                if r["period"] == "2026-07" and r["country"] != "Total OPEC"
            )
        )
        collapsed = production_block().replace(
            "Gabon  100 100 100 100 100 100 101 102 1",
            "Gabon   223..............    ..",
        )
        self.assertTrue(
            all(
                r["value"] is None
                for r in production_table(collapsed, "direct", 66)
                if r["country"] == "Gabon"
            )
        )
        with self.assertRaises(ValueError):
            production_table(
                collapsed.replace("223..............", "223............."), "direct", 66
            )

    def test_forecast_header_and_growth(self):
        regions = [
            "Americas",
            "of which US",
            "Europe",
            "Asia Pacific",
            "Total OECD",
            "China",
            "India",
            "Other Asia",
            "Latin America",
            "Middle East",
            "Africa",
            "Other Eurasia",
            "Other Europe",
            "Total Non-OECD",
            "Total World",
        ]
        block = "World oil demand  2025 1Q26 2Q26 3Q26 4Q26 2026 Growth\n" + "\n".join(
            f"{r}  100 101 101 101 101 101 1" for r in regions
        )
        self.assertEqual(
            len(forecast_table(block, "World oil demand in 2026, mb/d", 42)), 90
        )
        with self.assertRaises(ValueError):
            forecast_table(
                block.replace("2026 Growth", "2027 Growth"),
                "World oil demand in 2026, mb/d",
                42,
            )
        with self.assertRaises(ValueError):
            forecast_table(
                block.replace("101 1", "101 9"), "World oil demand in 2026, mb/d", 42
            )

    def test_no_pdf_ocr_or_error_page_is_accepted(self):
        with self.assertRaises(ValueError):
            parse_pdf(b"<html>please log in</html>", "2026-08")
        with self.assertRaises(ValueError):
            parse_pages(["12 August 2026", "unrecognized table"], "2026-08")
        with self.assertRaises(ValueError):
            parse_pages(["12 July 2026"], "2026-08")

    def test_target_time_bounds_exemptions_and_no_formal_fallback(self):
        base = {
            "country": "Algeria",
            "value": 100,
            "unit": "tb/d",
            "announced": "2026-06-07",
            "effective_from": "2026-07-01",
            "effective_to": "2026-07-31",
            "kind": "net_required",
            "source": "official",
        }
        self.assertEqual(target_for([base], "Algeria", "2026-07", "2026-08-12"), base)
        for update in [
            {"announced": "2026-09-01"},
            {"effective_from": "2026-07-15"},
            {"kind": "formal_ceiling"},
        ]:
            self.assertIsNone(
                target_for([{**base, **update}], "Algeria", "2026-07", "2026-08-12")
            )
        pages = build_pages([report()], [base])
        row = next(
            r
            for r in pages["2026-08"]["production"]
            if r["country"] == "Algeria" and r["period"] == "2026-07"
        )
        self.assertEqual(row["deviation"], 2)
        self.assertEqual(row["change"], 1)
        exempt = {**base, "kind": "exemption", "value": None}
        row = next(
            r
            for r in build_pages([report()], [exempt])["2026-08"]["production"]
            if r["country"] == "Algeria" and r["period"] == "2026-07"
        )
        self.assertIsNone(row["deviation"])
        self.assertEqual(row["target_status"], "exemption")
        with self.assertRaises(ValueError):
            target_for([base, base], "Algeria", "2026-07", "2026-08-12")

    def test_missing_units_are_not_a_matching_definition(self):
        earlier, current = report(), report()
        earlier.update(vintage="2026-07", released="2026-07-12")
        for edition in (earlier, current):
            edition["forecasts"][0].pop("unit")
        current["production"][0]["unit"] = "mb/d"
        page = build_pages([earlier, current], [])["2026-08"]
        self.assertIsNone(page["forecasts"][0]["revision"])
        self.assertIsNone(page["production"][1]["change"])

    def test_revisions_require_consecutive_reports_and_same_definition(self):
        earlier = report()
        earlier.update(vintage="2026-07", released="2026-07-13")
        earlier["forecasts"][0]["value"] = 107
        pages = build_pages([earlier, report()], [])
        self.assertAlmostEqual(pages["2026-08"]["forecasts"][0]["revision"], 0.9)
        earlier["forecasts"][0]["definition"] = "different_liquids_scope"
        self.assertIsNone(
            build_pages([earlier, report()], [])["2026-08"]["forecasts"][0]["revision"]
        )
        earlier["vintage"] = "2026-06"
        self.assertIsNone(
            build_pages([earlier, report()], [])["2026-08"]["previous_vintage"]
        )

    def test_rebuild_prepares_empty_dashboard_without_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/opec_sources.json").write_text(
                json.dumps({"bootstrap_reports": [], "target_announcements": []})
            )
            with patch(
                "requests.sessions.Session.request",
                side_effect=AssertionError("No network"),
            ):
                self.assertEqual(sync(root), 0)
            index = json.loads((root / "data/derived/opec/index.json").read_text())
            self.assertEqual(index["poll_status"], "unavailable")
            self.assertEqual(index["use_basis"], "personal_noncommercial_not_shared")
            self.assertNotIn("permission_reference", index)
            self.assertIsNone(index["latest"])
            self.assertFalse(index["vintages"])

    def test_immutable_evidence_and_archive_integrity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "evidence"
            immutable(path, b"original")
            immutable(path, b"original")
            with self.assertRaises(ValueError):
                immutable(path, b"revision must get a new filename")
            with self.assertRaises(ValueError):
                load_releases(
                    root,
                    {
                        "releases": [
                            {
                                "raw": "../.env",
                                "file": "test",
                                "sha256": "fake",
                                "normalized_sha256": "fake",
                            }
                        ]
                    },
                )

    def test_manual_revisions_are_retained_without_copying_pdfs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            def upload(content):
                return sync(
                    root,
                    local_reports=[
                        dict(
                            vintage="2026-08",
                            content=content,
                            url="https://www.opec.org/example.pdf",
                        )
                    ],
                )

            with patch("backend.collectors.opec.sync.parse_pdf", return_value=report()):
                self.assertEqual(upload(b"first PDF"), 0)
            revised = report()
            revised["forecasts"][0]["value"] = 108
            with patch("backend.collectors.opec.sync.parse_pdf", return_value=revised):
                self.assertEqual(upload(b"reissued PDF"), 0)
            manifest_path = root / "data/clean/opec/manifest.json"
            manifest = json.loads(manifest_path.read_text())
            self.assertEqual(len(manifest["releases"]), 2)
            self.assertFalse((root / "data/raw/opec").exists())
            stored = load_releases(root, manifest)
            self.assertEqual([r["forecasts"][0]["value"] for r in stored], [107.9, 108])

            # A pre-existing archived original still participates in integrity checks.
            from backend.collectors.opec.sync import digest

            original = b"first PDF"
            manifest["releases"][0]["raw"] = "legacy.pdf"
            immutable(root / "data/raw/opec/legacy.pdf", original)
            self.assertEqual(manifest["releases"][0]["sha256"], digest(original))
            self.assertEqual(load_releases(root, manifest), stored)
            manifest_path.write_text(json.dumps(manifest))
            with patch(
                "backend.collectors.opec.sync.parse_pdf",
                side_effect=ValueError("layout changed"),
            ):
                with self.assertRaisesRegex(ValueError, "layout changed"):
                    upload(b"bad layout")
            self.assertEqual(sync(root), 0)
            self.assertEqual(
                json.loads(manifest_path.read_text())["releases"], manifest["releases"]
            )
            self.assertEqual((root / "data/raw/opec/legacy.pdf").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
