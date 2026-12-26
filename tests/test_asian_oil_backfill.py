"""Synthetic publisher responses and resumable archive contracts."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from backend.collectors.asian_oil.sync import (
    backfill_progress,
    discover_meti,
    sha,
    sync,
)
from backend.collectors.asian_oil.sources import NBS


class BackfillTests(unittest.TestCase):
    def test_restricted_sources_never_requested(self):
        class HTTP:
            def get(self, *_):
                raise AssertionError("Disabled source requested")

        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(
                sync(
                    Path(folder),
                    only=["paj", "knoc", "petronet", "singapore", "fujairah"],
                    http=HTTP(),
                ),
                [],
            )
            state = json.loads((Path(folder) / "state/asian_oil.json").read_text())
            self.assertTrue(
                all(s["status"] == "restricted" for s in state["sources"].values())
            )

    def test_complete_rolling_index_is_not_complete_nbs_history(self):
        with tempfile.TemporaryDirectory() as folder:
            item = {"queue": [], "documents": {}, "discovery_complete": True}
            backfill_progress(Path(folder), item, "nbs")
            self.assertFalse(item["backfill"]["historical_complete"])
            self.assertTrue(item["backfill"]["older_history_unverified"])

    def test_discovery_checkpoint_survives_a_later_page_failure(self):
        def index(page):
            url = NBS + f"202509/t20250916_{page + 1}.html"
            return f'<script>var countPage = 3;</script><a href="{url}" title="Energy Production in August 2025">Report</a>'.encode()

        class HTTP:
            def get(self, url, headers=None):
                if "index_2" in url:
                    raise OSError("interrupted historical discovery")
                return index(1 if "index_1" in url else 0), 200, {}

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(
                sync(root, only=["nbs"], http=HTTP(), pages=3, prepare_output=False),
                ["nbs"],
            )
            item = json.loads((root / "state/asian_oil.json").read_text())["sources"][
                "nbs"
            ]
            self.assertEqual(item["discovery_page"], 1)
            self.assertEqual(len(item["queue"]), 2)
            self.assertFalse(item["discovery_complete"])
            self.assertEqual(len(item["discovery_snapshots"]), 2)
            for snapshot in item["discovery_snapshots"].values():
                raw = root / f"data/raw/asian_oil/{snapshot['raw_sha256']}.bin"
                self.assertEqual(sha(raw.read_bytes()), snapshot["raw_sha256"])

    def test_full_mode_expands_document_and_discovery_budgets(self):
        report = b"<title>Energy Production in August 2025</title><p>In August, crude oil production was 18 million tons.</p><p>In August, the processing volume of crude oil was 59 million tons.</p>"
        calls = []

        class HTTP:
            def get(self, url, headers=None):
                calls.append(url)
                if url == NBS or "index_" in url:
                    page = (
                        0 if url == NBS else int(url.split("index_")[1].split(".")[0])
                    )
                    return (
                        f'<script>var countPage = 3;</script><a href="{NBS}202509/t20250916_{page + 1}.html" title="Energy Production in August 2025">Report</a>'.encode(),
                        200,
                        {},
                    )
                return report, 200, {}

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(
                sync(
                    root,
                    only=["nbs"],
                    http=HTTP(),
                    budget=1,
                    pages=1,
                    full_backfill=True,
                ),
                [],
            )
            item = json.loads((root / "state/asian_oil.json").read_text())["sources"][
                "nbs"
            ]
            self.assertEqual(len(item["documents"]), 3)
            self.assertEqual(item["backfill"]["remaining_documents"], 0)
            self.assertTrue(item["discovery_complete"])
            self.assertFalse(item["backfill"]["historical_complete"])

    def test_unchanged_quarantined_pdf_is_not_downloaded_or_reparsed_daily(self):
        from backend.collectors.asian_oil.sources import PPAC

        url = "https://ppac.gov.in/download.php?file=rep_studies/old.pdf"
        listing = f'<a href="{url}">Industry Performance Review Report, April 2011</a>'.encode()
        calls = []

        class HTTP:
            def get(self, u, headers=None):
                calls.append(u)
                return (
                    (
                        listing
                        if u == PPAC
                        else b"%PDF- preserved unsupported layout %%EOF"
                    ),
                    200,
                    {},
                )

        with (
            tempfile.TemporaryDirectory() as folder,
            patch(
                "backend.collectors.asian_oil.sync.parse",
                side_effect=ValueError("unsupported table"),
            ) as parser,
        ):
            root = Path(folder)
            sync(root, only=["ppac"], http=HTTP(), prepare_output=False)
            self.assertEqual(parser.call_count, 1)
            calls.clear()
            sync(root, only=["ppac"], http=HTTP(), prepare_output=False)
            self.assertEqual(calls, [PPAC])
            self.assertEqual(parser.call_count, 1)
            with patch("backend.collectors.asian_oil.sync.PPAC_PARSER_VERSION", 999):
                sync(root, only=["ppac"], http=HTTP(), prepare_output=False)
            self.assertEqual(parser.call_count, 2)
            self.assertEqual(calls, [PPAC, PPAC])

    def test_local_nbs_index_adds_older_release_without_bundled_history(self):
        current = NBS + "202509/t20250916_1.html"
        archived = NBS + "202409/t20240916_1.html"

        class HTTP:
            def get(self, url, headers=None):
                if url == NBS:
                    return (
                        f'<script>var countPage = 1;</script><a href="{current}" title="Energy Production in August 2025">Report</a>'.encode(),
                        200,
                        {},
                    )
                year = "2024" if url == archived else "2025"
                return (
                    f"<title>Energy Production in August {year}</title><p>In August, crude oil production was 12 million tons.</p><p>In August, the processing volume of crude oil was 44 million tons.</p>".encode(),
                    200,
                    {},
                )

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            (root / "config/nbs_archive.local.json").write_text(
                json.dumps(
                    [
                        {
                            "title": "Energy Production in August 2024",
                            "url": archived,
                            "kind": "nbs",
                        }
                    ]
                )
            )
            assert sync(root, only=["nbs"], http=HTTP(), prepare_output=False) == []
            state = json.loads((root / "state/asian_oil.json").read_text())
            nbs = state["sources"]["nbs"]
            assert {entry["url"] for entry in nbs["queue"]} == {current, archived}
            assert len(nbs["documents"]) == 2

    def test_older_meti_label_is_discovered(self):
        body = (
            b'<article class="stat-resource_list-item-dataset"><span class="stat-resource_list-detail-item-text">old survey label '
            + "時系列表".encode()
            + b'</span><a href="/stat-search/file-download?statInfId=123&fileKind=0">Excel</a></article>'
        )
        self.assertEqual(len(discover_meti(body)), 1)


if __name__ == "__main__":
    unittest.main()
