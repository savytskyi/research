import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.collectors.steo.build import balance, build_pages
from backend.collectors.steo.collector import discover, parse_release
from backend.collectors.steo.sync import sync
from tests.synthetic_documents import steo_market, steo_publication, steo_release

FIXTURE = steo_release()
RELEASE = {
    "vintage": "2026-09",
    "archive_listed_date": "2026-09-09",
    "url": "https://www.eia.gov/outlooks/steo/archives/sep26_base.xlsx",
}
HTML = '<table><tr><td>September 2026</td><td>09/09/2026</td><td><a href="archives/sep26_base.xlsx">data</a></td></tr></table>'


class SteoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = parse_release(
            FIXTURE, {**RELEASE, "publication": steo_publication("2026-09-09")}
        )

    def test_verified_units_shading_missing_and_deduplication(self):
        r = self.release
        self.assertEqual(len(r["series"]), 7)
        for code, unit in [
            ("papr_world", "mb/d"),
            ("patc_world", "mb/d"),
            ("pasc_oecd_t3", "million bbl"),
            ("cops_opec", "mb/d"),
            ("brepuus", "USD/bbl"),
        ]:
            self.assertEqual(r["series"][code]["unit"], unit)
            self.assertEqual(
                len({p["period"] for p in r["values"][code]}), len(r["values"][code])
            )
        self.assertEqual(r["values"]["brepuus"][0]["status"], "historical")
        self.assertEqual(r["values"]["brepuus"][-1]["status"], "estimate_forecast")
        self.assertFalse(any(p["period"] >= "2026-09" for p in r["values"]["papr_sa"]))

    def test_balance_sign_and_calendar_volume(self):
        r = copy.deepcopy(self.release)
        r["values"]["papr_world"] = [
            {"period": "2024-02", "value": 102, "status": "historical"}
        ]
        r["values"]["patc_world"] = [
            {"period": "2024-02", "value": 100, "status": "estimate_forecast"}
        ]
        self.assertEqual(
            balance(r),
            [
                {
                    "period": "2024-02",
                    "value": 2,
                    "volume": 58,
                    "status": "estimate_forecast",
                }
            ],
        )

    def test_revision_errors_definition_gates_and_missing_month(self):
        old = copy.deepcopy(self.release)
        old["vintage"] = "2026-08"
        old["publication"] = steo_publication("2026-08-11")
        current = copy.deepcopy(self.release)
        point = old["values"]["papr_world"][-1]
        point["value"] -= 1
        pages = build_pages([old, current])
        self.assertAlmostEqual(
            pages["2026-09"]["curves"]["papr_world"][-1]["revision"], 1
        )
        self.assertEqual(pages["2026-09"]["spreads"][0]["count"], 2)
        self.assertAlmostEqual(
            pages["2026-09"]["curves"]["balance"][-1]["volume_revision"], 31
        )
        current["series"]["papr_world"]["definition"] = "changed-membership"
        self.assertIsNone(
            build_pages([old, current])["2026-09"]["curves"]["papr_world"][-1][
                "revision"
            ]
        )
        old["vintage"] = "2026-07"
        self.assertIsNone(build_pages([old, current])["2026-09"]["previous_vintage"])
        old = copy.deepcopy(self.release)
        old["vintage"] = "2025-12"
        old["publication"] = steo_publication("2025-12-09")
        old["values"]["brepuus"][0]["status"] = (
            "estimate_forecast"  # Jan 2026, subsequently historical
        )
        old["values"]["brepuus"][0]["value"] += 5
        page = build_pages([old, self.release])["2025-12"]
        self.assertEqual(
            next(e["error"] for e in page["errors"] if e["series"] == "brepuus"), 5
        )

    def test_prepared_comparisons_use_shared_boundary_receipt_order(self):
        original = copy.deepcopy(self.release)
        original["publication"]["retrieved_at_utc"] = "2026-09-09T15:00:00+00:00"
        corrected = parse_release(steo_release(brent_revision=1), RELEASE)
        corrected["publication"] = {
            **original["publication"],
            "retrieved_at_utc": "2026-09-09T18:00:00+00:00",
        }
        later = copy.deepcopy(original)
        later["vintage"] = "2026-10"
        later["publication"] = steo_publication("2026-10-06")
        prepared = build_pages([original, corrected, later])
        shuffled = build_pages([later, corrected, original])
        self.assertEqual(prepared, shuffled)
        self.assertEqual(prepared["2026-09"]["sha256"], corrected["sha256"])
        self.assertEqual(
            prepared["2026-10"]["curves"]["brepuus"][-1]["previous"],
            corrected["values"]["brepuus"][-1]["value"],
        )
        corrected["publication"] = original["publication"]
        ambiguous = build_pages([later, original, corrected])
        self.assertNotIn("2026-09", ambiguous)
        self.assertIsNone(ambiguous["2026-10"]["previous_vintage"])

    def test_corrected_source_keeps_both_versions(self):
        corrected = steo_release(brent_revision=1)

        class Response:
            text = HTML
            content = FIXTURE

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.steo.sync.get", return_value=Response()),
        ):
            root = Path(tmp)
            self.assertEqual(sync(root, include_market=False), 0)
            original = json.loads((root / "data/clean/steo/manifest.json").read_text())[
                "releases"
            ]["2026-09"]["file"]
            Response.content = corrected
            self.assertEqual(sync(root, include_market=False), 0)
            row = json.loads((root / "data/clean/steo/manifest.json").read_text())[
                "releases"
            ]["2026-09"]
            self.assertEqual(len(row["revisions"]), 2)
            self.assertNotEqual(row["file"], original)
            self.assertTrue((root / "data/clean/steo" / original).exists())

    def test_discovery_and_failure_recovery_preserve_last_good(self):
        self.assertEqual(discover(HTML)[0], RELEASE)

        class Response:
            text = HTML
            content = FIXTURE

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.steo.sync.get", return_value=Response()),
        ):
            root = Path(tmp)
            self.assertEqual(sync(root, include_market=False), 0)
            self.assertEqual(sync(root, include_market=False), 0)
            manifest = json.loads((root / "data/clean/steo/manifest.json").read_text())
            self.assertEqual(len(manifest["releases"]["2026-09"]["revisions"]), 1)
            with patch(
                "backend.collectors.steo.sync.get",
                side_effect=RuntimeError("network down"),
            ):
                self.assertEqual(sync(root, include_market=False), 1)
            index = json.loads((root / "data/derived/steo/index.json").read_text())
            self.assertEqual(index["latest"], "2026-09")
            self.assertTrue(index["failures"])
            raw = next((root / "data/raw/steo").glob("*.xlsx"))
            raw.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "Corrupt"):
                sync(root, rebuild=True, include_market=False)


class SteoAuditRegressionTests(unittest.TestCase):
    def test_reported_comparison_searches_entire_archive_and_spreads_do_not_look_ahead(
        self,
    ):
        original = parse_release(FIXTURE, RELEASE)
        releases = []
        for vintage, value, status, period in [
            ("2025-01", 80, "estimate_forecast", "2025-03"),
            ("2025-02", 82, "estimate_forecast", "2025-03"),
            ("2025-04", 75, "historical", "2025-03"),
            ("2026-09", 60, "historical", "2026-01"),
        ]:
            r = copy.deepcopy(original)
            r.update(
                vintage=vintage,
                publication=steo_publication(f"{vintage}-10"),
                values={
                    "wtipuus": [{"period": period, "value": value, "status": status}]
                },
                series={"wtipuus": original["series"]["wtipuus"]},
            )
            releases.append(r)
        pages = build_pages(releases)
        self.assertEqual(pages["2025-01"]["errors"][0]["reported_vintage"], "2025-04")
        self.assertEqual(pages["2025-01"]["errors"][0]["error"], 5)
        self.assertEqual(pages["2025-01"]["spreads"], [])
        self.assertEqual(pages["2025-02"]["spreads"][0]["range"], 2)

    def test_market_source_vintages_units_and_missing_values(self):
        from backend.collectors.steo.market import number, parse_market

        p = parse_market(steo_market("wti_probabilities"), "wti_probabilities")
        self.assertEqual(p["vintage"], "2025-09")
        self.assertEqual(p["market_data_as_of"], "2025-09-04")
        self.assertEqual(p["probability_unit"], "fraction")
        self.assertTrue(
            all(
                0 <= q["probability"] <= 1
                for row in p["points"]
                for q in row["probabilities"]
            )
        )
        self.assertIsNone(number("(a)"))
        with self.assertRaises(ValueError):
            number("nan")
        m = parse_market(steo_market("wti_market"), "wti_market")
        self.assertEqual(m["vintage"], "2026-10")
        self.assertTrue(any(row["gap"] is not None for row in m["points"]))
        for row in m["points"]:
            if row["gap"] is not None:
                self.assertAlmostEqual(row["gap"], row["forecast"] - row["futures"])

    def test_corruption_cannot_be_blessed_by_redownload_and_generation_failure_is_visible(
        self,
    ):
        class Response:
            text = HTML
            content = FIXTURE

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.steo.sync.get", return_value=Response()),
        ):
            root = Path(tmp)
            self.assertEqual(sync(root, include_market=False), 0)
            manifest_path = root / "data/clean/steo/manifest.json"
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes)
            file = root / "data/clean/steo" / manifest["releases"]["2026-09"]["file"]
            saved = file.read_bytes()
            file.write_bytes(saved + b" ")
            index = root / "data/derived/steo/index.json"
            committed = index.read_bytes()
            with self.assertRaisesRegex(ValueError, "Corrupt"):
                sync(root, include_market=False)
            self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
            self.assertEqual(index.read_bytes(), committed)
            file.write_bytes(saved)
            with patch(
                "backend.collectors.steo.sync.build_pages",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaisesRegex(OSError, "disk full"):
                    sync(root, rebuild=True, include_market=False)
            self.assertEqual(index.read_bytes(), committed)
            self.assertEqual(
                json.loads((root / "state/steo_health.json").read_text())[
                    "poll_status"
                ],
                "failed",
            )

    def test_offline_rebuild_preserves_collection_failures_and_scope_is_strict(self):
        class Response:
            text = HTML
            content = FIXTURE

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.steo.sync.get", return_value=Response()),
        ):
            root = Path(tmp)
            sync(root, include_market=False)
            from backend.analytics.inventory_intel import global_stocks

            with patch.object(global_stocks, "read_steo_release") as read_page:
                self.assertTrue(global_stocks.load_releases(root))
                read_page.assert_not_called()
            with patch(
                "backend.collectors.steo.sync.get", side_effect=RuntimeError("offline")
            ):
                self.assertEqual(sync(root, include_market=False), 1)
            self.assertEqual(sync(root, rebuild=True, include_market=False), 1)
            self.assertTrue(
                json.loads((root / "data/derived/steo/index.json").read_text())[
                    "failures"
                ]
            )
            for start, end in [
                ("2026-1", None),
                ("2026-13", None),
                ("2026-09", "2026-08"),
            ]:
                with self.assertRaises(ValueError):
                    sync(root, start=start, end=end, include_market=False)

    def test_default_gap_fill_exceeds_24_releases_and_retries_bad_cached_response(self):
        import hashlib

        original = parse_release(FIXTURE, RELEASE)
        releases = [
            {
                **RELEASE,
                "vintage": f"{2023 + i // 12}-{i % 12 + 1:02d}",
                "url": f"https://www.eia.gov/outlooks/steo/archives/test{i}.xlsx",
            }
            for i in range(30)
        ]

        def parser(content, release):
            if content == b"transient failure":
                raise ValueError("Bad workbook")
            return {
                **copy.deepcopy(original),
                **release,
                "sha256": hashlib.sha256(content).hexdigest(),
            }

        class Response:
            text = HTML
            content = FIXTURE

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "backend.collectors.steo.sync.get", return_value=Response()
            ) as request,
            patch("backend.collectors.steo.sync.discover", return_value=releases),
            patch("backend.collectors.steo.sync.parse_release", side_effect=parser),
        ):
            root = Path(tmp)
            raw = root / "data/raw/steo"
            raw.mkdir(parents=True)
            bad = b"transient failure"
            (raw / f"2023-01-{hashlib.sha256(bad).hexdigest()}.xlsx").write_bytes(bad)
            self.assertEqual(sync(root, workers=1, include_market=False), 0)
            self.assertEqual(
                len(
                    json.loads((root / "data/clean/steo/manifest.json").read_text())[
                        "releases"
                    ]
                ),
                30,
            )
            self.assertTrue(
                any(
                    call.args[0] == releases[0]["url"]
                    for call in request.call_args_list
                )
            )

    def test_unshaded_future_cells_cannot_become_reported_observations(self):
        from backend.collectors.steo.collector import workbook

        sheets = workbook(FIXTURE)
        for row in sheets["2tab"]:
            if row.get("A", ("",))[0].lower() == "wtipuus":
                for col, (raw, status, cell) in list(row.items()):
                    if status == "estimate_forecast":
                        row[col] = (raw, "historical", cell)
        with patch("backend.collectors.steo.collector.workbook", return_value=sheets):
            result = parse_release(FIXTURE, RELEASE)
        future = [
            p for p in result["values"]["wtipuus"] if p["period"] >= RELEASE["vintage"]
        ]
        self.assertTrue(all(p["status"] == "estimate_forecast" for p in future))
        self.assertTrue(
            any(w["series"] == "wtipuus" for w in result["classification_warnings"])
        )
        with self.assertRaisesRegex(ValueError, "release month mismatch"):
            parse_release(FIXTURE, {**RELEASE, "vintage": "2026-08"})

    def test_discovery_repairs_official_orphan_rows(self):
        malformed = (
            HTML.replace("</table>", "")
            + '<td>March 2019</td><td>3/12/2019</td><td><a href="archives/mar19_base.xlsx">data</a></td></tr></table>'
        )
        self.assertEqual(
            [r["vintage"] for r in discover(malformed)], ["2019-03", "2026-09"]
        )

    def test_global_definition_ignores_membership_but_respects_liquids_scope(self):
        from backend.collectors.steo.collector import definition_signature

        meta = {
            "unit": "mb/d",
            "notes": [
                "(a) Includes crude oil and other liquids.",
                "(b) OPEC includes country A.",
            ],
        }
        changed = copy.deepcopy(meta)
        changed["notes"][1] = "(b) OPEC includes countries A and B."
        self.assertEqual(
            definition_signature("papr_world", meta),
            definition_signature("papr_world", changed),
        )
        self.assertNotEqual(
            definition_signature("papr_opec", meta),
            definition_signature("papr_opec", changed),
        )
        changed["notes"][0] = "(a) Includes crude oil only."
        self.assertNotEqual(
            definition_signature("papr_world", meta),
            definition_signature("papr_world", changed),
        )


class OpecCrudeSeasonalTests(unittest.TestCase):
    NOTE = "(b) OPEC = Organization of the Petroleum Exporting Countries: Algeria, Iran, Saudi Arabia{}, and Venezuela."

    @staticmethod
    def months(start_year, end, value):
        out, y, m = [], start_year, 1
        while f"{y}-{m:02d}" <= end:
            out.append(
                {
                    "period": f"{y}-{m:02d}",
                    "value": value(f"{y}-{m:02d}"),
                    "status": "historical",
                }
            )
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        return out

    def release(self, vintage, start_year, end, uae=True, forecast=None):
        members = ", United Arab Emirates" if uae else ""
        series = {
            "copr_opec": {
                "label": "Crude oil",
                "unit": "mb/d",
                "table": "3atab",
                "definition": f"def-{uae}",
                "notes": [self.NOTE.format(members)],
            },
            "copr_opecplus": {
                "label": "OPEC+ total (b)",
                "unit": "mb/d",
                "table": "3dtab",
                "definition": "plus",
                "notes": [],
            },
        }
        base = lambda month: 20 + int(month[:4]) - 2020 + int(month[5:]) / 100
        values = {
            "copr_opec": self.months(
                start_year, end, lambda m: base(m) + (3 if uae else 0)
            ),
            "copr_opecplus": self.months(start_year, end, lambda m: 99.0),
        }
        if uae:
            series["copr_tc"] = {
                "label": "United Arab Emirates",
                "unit": "mb/d",
                "table": "3dtab",
                "definition": "tc",
                "notes": [],
            }
            values["copr_tc"] = self.months(start_year, end, lambda m: 3.0)
        if forecast:
            values["copr_opec"].append(
                {"period": forecast, "value": 50.0, "status": "estimate_forecast"}
            )
        return {
            "vintage": vintage,
            "released": f"{vintage}-10",
            "url": f"https://eia.example/{vintage}.xlsx",
            "series": series,
            "values": values,
        }

    def test_one_membership_definition_spliced_only_when_verified(self):
        from backend.collectors.steo.build import opec_crude_seasonal

        old = self.release("2025-12", 2021, "2025-11")
        new = self.release("2026-11", 2022, "2026-10", uae=False, forecast="2026-11")
        # A recent-month revision in the old release does not block the splice; settled months verify it.
        old["values"]["copr_opec"][-1]["value"] += 0.5
        result = opec_crude_seasonal([new, old])
        self.assertEqual(
            (result["first_month"], result["latest_month"], result["vintage"]),
            ("2021-01", "2026-10", "2026-11"),
        )
        self.assertEqual(
            result["members"], ["Algeria", "Iran", "Saudi Arabia", "Venezuela"]
        )
        self.assertEqual(result["splice"]["removed_members"], ["United Arab Emirates"])
        self.assertEqual(result["splice"]["months"][0], "2021-01")
        self.assertEqual(result["splice"]["max_abs_difference"], 0)
        by = {p["period"]: p for p in result["points"]}
        self.assertAlmostEqual(
            by["2021-03"]["value"], 21.03
        )  # 24.03 OPEC-12 minus 3.0 UAE
        self.assertEqual(by["2021-03"]["vintage"], "2025-12")
        self.assertNotIn("2026-11", by)  # forecasts are never shown
        self.assertFalse(
            any(p["value"] == 99.0 for p in result["points"])
        )  # OPEC+ is never used
        # A definition difference in settled history refuses the splice and says so.
        old["values"]["copr_opec"][20]["value"] += 0.5
        result = opec_crude_seasonal([new, old])
        self.assertIsNone(result["splice"])
        self.assertEqual(result["first_month"], "2022-01")
        self.assertIn("differs from 2026-11", result["notes"][0])
        # No published crude row for a former member: no splice.
        old = self.release("2025-12", 2021, "2025-11")
        del old["series"]["copr_tc"]
        self.assertIn(
            "no crude row for United Arab Emirates",
            opec_crude_seasonal([new, old])["notes"][0],
        )
        self.assertIsNone(opec_crude_seasonal([]))

    def test_opec_plus_uses_its_own_footnotes_and_splice(self):
        from backend.collectors.steo.build import (
            opec_plus_crude_seasonal,
            opec_plus_members,
        )

        plus_notes = lambda uae: [
            "(b) OPEC+ total = OPEC members subject to OPEC+ agreements plus Azerbaijan, Russia, and Oman.",
            self.NOTE.replace("(b)", "(c)").format(
                ", United Arab Emirates" if uae else ""
            ),
            "(d) Iran and Venezuela are not sbuject to the OPEC+ agreements.",
        ]
        old = self.release("2025-12", 2021, "2025-11")
        new = self.release("2026-11", 2022, "2026-10", uae=False)
        for release, uae in ((old, True), (new, False)):
            release["series"]["copr_opecplus"]["notes"] = plus_notes(uae)
            plus = lambda m: 99.0 + (3 if uae else 0)
            release["values"]["copr_opecplus"] = self.months(
                int(release["values"]["copr_opec"][0]["period"][:4]),
                release["values"]["copr_opec"][-1]["period"],
                plus,
            )
        new["values"]["copr_opecplus"].append(
            {"period": "2026-11", "value": 1.0, "status": "estimate_forecast"}
        )
        self.assertEqual(
            opec_plus_members(new),
            ["Algeria", "Azerbaijan", "Oman", "Russia", "Saudi Arabia"],
        )
        self.assertIn("United Arab Emirates", opec_plus_members(old))
        result = opec_plus_crude_seasonal([old, new])
        self.assertEqual(
            (
                result["series"],
                result["table"],
                result["first_month"],
                result["latest_month"],
            ),
            ("copr_opecplus", "3dtab", "2021-01", "2026-10"),
        )
        self.assertEqual(result["splice"]["removed_members"], ["United Arab Emirates"])
        self.assertTrue(
            all(p["value"] == 99.0 for p in result["points"])
        )  # 2021: 102 minus 3.0 UAE; never copr_opec
        # Unverifiable splice: 2021 is omitted, not estimated.
        old["values"]["copr_opecplus"][15]["value"] += 1
        result = opec_plus_crude_seasonal([old, new])
        self.assertEqual(result["first_month"], "2022-01")
        self.assertIsNone(result["splice"])
        # Missing participant footnote: no member list, no splice.
        old["series"]["copr_opecplus"]["notes"] = plus_notes(True)[1:]
        self.assertIn("member list", opec_plus_crude_seasonal([old, new])["notes"][0])


if __name__ == "__main__":
    unittest.main()


def test_unchanged_poll_and_market_metadata_reuse_edition_pages(tmp_path):
    from dataclasses import dataclass
    from importlib import import_module
    from io import BytesIO

    from openpyxl import load_workbook

    collector = import_module("backend.collectors.steo.sync")
    supplement = steo_market("wti_probabilities")
    book = load_workbook(BytesIO(supplement))
    book.active["B1"] = "Window ending September 5, 2025"
    output = BytesIO()
    book.save(output)
    revised_supplement = output.getvalue()
    index_path = tmp_path / "data/derived/steo/index.json"
    health_path = tmp_path / "state/steo_health.json"

    @dataclass
    class Response:
        text: str = HTML
        content: bytes = FIXTURE

    def request(url, **kwargs):
        return Response(content=supplement if url == "market" else FIXTURE)

    with (
        patch.object(collector, "SOURCES", {"wti_probabilities": "market"}),
        patch.object(collector, "get", side_effect=request),
    ):
        assert sync(tmp_path) == 0
        first_index = json.loads(index_path.read_text())
        first_health = json.loads(health_path.read_text())
        with (
            patch.object(
                collector, "_load_release", side_effect=AssertionError("archive read")
            ),
            patch.object(
                collector, "build_pages", side_effect=AssertionError("archive rebuild")
            ),
            patch.object(
                collector, "parse_market", wraps=collector.parse_market
            ) as parser,
        ):
            assert sync(tmp_path) == 0
            parser.assert_not_called()
            assert json.loads(index_path.read_text()) == first_index
            health = json.loads(health_path.read_text())
            assert health["last_poll_at"] > first_health["last_poll_at"]
            assert health["last_build_at"] == first_health["last_build_at"]
            supplement = revised_supplement
            assert sync(tmp_path) == 0
            parser.assert_called_once()
            updated = json.loads(index_path.read_text())
            assert updated["vintages"] == first_index["vintages"]
            assert updated["market_supplements"] != first_index["market_supplements"]
            assert (
                updated["market_availability"]["wti_probabilities"]["market_data_as_of"]
                == "2025-09-05"
            )

        # A true edition revision regenerates the affected research publication.
        with patch.object(
            collector,
            "get",
            return_value=Response(content=steo_release(brent_revision=2)),
        ):
            assert sync(tmp_path, include_market=False) == 0
        revised = json.loads(index_path.read_text())
        assert revised["vintages"][0]["source_revision_count"] == 2
        assert revised["vintages"][0]["file"] != first_index["vintages"][0]["file"]


def test_unchanged_wti_figure_is_rechecked_against_a_revised_base(tmp_path):
    from importlib import import_module
    from types import SimpleNamespace

    collector = import_module("backend.collectors.steo.sync")
    content = steo_market("wti_market")
    records, failures = {}, []
    release = {"normalized_sha256": "first"}
    releases = {"2026-10": release}
    values = {
        "wtipuus": [
            {"period": "2026-09", "value": 59},
            {"period": "2026-10", "value": 63},
        ]
    }
    with (
        patch.object(collector, "SOURCES", {"wti_market": "market"}),
        patch.object(collector, "get", return_value=SimpleNamespace(content=content)),
        patch.object(collector, "_load_normalized", return_value={"values": values}),
    ):
        for _ in range(2):
            collector._market_supplements(
                tmp_path / "clean",
                tmp_path / "raw",
                records,
                releases,
                True,
                failures,
            )
        assert not failures
        assert records["wti_market"]["2026-10"]["checked_base"] == "first"
        release["normalized_sha256"] = "revised"
        values["wtipuus"][1]["value"] = 64
        collector._market_supplements(
            tmp_path / "clean",
            tmp_path / "raw",
            records,
            releases,
            True,
            failures,
        )
        assert "forecast disagrees" in failures[0]["error"]
        assert records["wti_market"]["2026-10"]["checked_base"] == "first"


def test_flow_rates_cover_leap_february_and_equivalent_daily_units():
    import pytest

    release = parse_release(FIXTURE, RELEASE)
    supply, demand = "papr_world", "patc_world"
    release["series"][supply]["unit"] = "bbl/day"
    release["series"][demand]["unit"] = "mb/month"
    release["values"][supply] = [
        {"period": "2024-02", "value": 102_000_000, "status": "historical"},
        {"period": "2025-02", "value": 102_000_000, "status": "estimate_forecast"},
    ]
    release["values"][demand] = [
        {"period": "2024-02", "value": 3016, "status": "historical"},
        {"period": "2025-02", "value": 2912, "status": "estimate_forecast"},
    ]
    rows = balance(release)
    assert [r["value"] for r in rows] == pytest.approx([-2, -2])
    assert [r["volume"] for r in rows] == pytest.approx([-58, -56])
    assert [r["status"] for r in rows] == ["historical", "estimate_forecast"]
    release["series"][demand]["unit"] = "kb/d"
    for point in release["values"][demand]:
        point["value"] = 104_000
    assert [r["value"] for r in balance(release)] == pytest.approx([-2, -2])


def test_flow_units_are_withheld_on_either_balance_leg():
    release = parse_release(FIXTURE, RELEASE)
    for code in ("papr_world", "patc_world"):
        for unit in ("USD/bbl", "Bcf/d", "tonnes", "unknown", "million bbl", None):
            invalid = copy.deepcopy(release)
            invalid["series"][code]["unit"] = unit
            assert balance(invalid) == []
            page = build_pages([invalid])["2026-09"]
            assert code not in page["curves"] and "balance" not in page["curves"]
            assert code in page["coverage_notes"][0]


def test_flow_revisions_compare_equivalent_units_and_skip_unverified_history():
    import pytest

    old = parse_release(
        FIXTURE, {**RELEASE, "publication": steo_publication("2026-08-11")}
    )
    old["vintage"] = "2026-08"
    latest = parse_release(
        FIXTURE, {**RELEASE, "publication": steo_publication("2026-09-09")}
    )
    old["series"]["papr_world"]["unit"] = "kb/d"
    for point in old["values"]["papr_world"]:
        point["value"] *= 1000
    page = build_pages([old, latest])["2026-09"]
    assert page["curves"]["papr_world"][-1]["revision"] == pytest.approx(0)
    assert page["curves"]["balance"][-1]["revision"] == pytest.approx(0)
    old["series"]["papr_world"]["unit"] = "mystery"
    page = build_pages([old, latest])["2026-09"]
    assert page["curves"]["papr_world"][-1]["revision"] is None
    assert page["curves"]["balance"][-1]["revision"] is None
    assert not any(row["series"] == "balance" for row in page["spreads"])


def test_workbook_unit_declarations_override_the_section_without_contaminating_siblings():
    from io import BytesIO

    from openpyxl import load_workbook

    from tests.synthetic_documents import workbook_bytes

    for declaration in (
        "dollars per barrel",
        "widgets",
        "million barrels per year",
        "billion cubic feet per day",
    ):
        book = load_workbook(BytesIO(FIXTURE))
        book["3atab"]["B6"] = f"World demand ({declaration})"
        release = parse_release(workbook_bytes(book), RELEASE)
        page = build_pages([release])["2026-09"]
        assert "patc_world" not in page["curves"]
        assert "balance" not in page["curves"]
        assert page["series"]["papr_sa"]["unit"] == "mb/d"
