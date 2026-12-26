"""Read state of the change dots (orchestration/chart_reads.py)."""

from datetime import datetime, timedelta, timezone
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import backend.storage as storage
from backend.orchestration import chart_reads


def write_report(root, revisions):
    path = Path(root) / chart_reads.REPORT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "sources": [
                    {"id": source, "freshness": {"revision": revision}}
                    for source, revision in revisions.items()
                ]
            }
        )
    )


class ChartReadsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        write_report(self.root, {"eia_weekly": 6, "cftc_cot": 4, "opec": 0})

    def tearDown(self):
        self.tmp.cleanup()

    def ack(self, reads=(), pages=()):
        return chart_reads.handle(
            self.root, "ack", {"reads": list(reads), "pages": list(pages)}
        )

    def test_uses_the_operational_state_database(self):
        chart_reads.handle(self.root, "state", {})
        self.assertTrue(storage.for_root(self.root).database("system").path.exists())
        self.assertFalse((Path(self.root) / "data/recovery/recovery.sqlite3").exists())

    def test_baseline_is_recorded_once_from_the_status_report(self):
        state = chart_reads.handle(self.root, "state", {})
        self.assertEqual(state["baseline"], {"eia_weekly": 6, "cftc_cot": 4, "opec": 0})
        write_report(self.root, {"eia_weekly": 9, "cftc_cot": 4, "opec": 1})
        self.assertEqual(
            chart_reads.handle(self.root, "state", {})["baseline"]["eia_weekly"], 6
        )

    def test_state_uses_one_snapshot_for_baseline_charts_and_pages(self):
        db = chart_reads.connect(self.root)
        now = datetime.now(timezone.utc)
        at = now.isoformat(timespec="seconds")
        page = "/eia/overview"
        key = "/eia/overview|eia_weekly|0"

        def publish(revision, source):
            with db.write(chart_reads.SYSTEM) as con:
                con.execute(
                    "INSERT OR REPLACE INTO chart_read_baseline VALUES (?, ?, ?)",
                    ("eia_weekly", revision, at),
                )
                con.execute(
                    "INSERT OR REPLACE INTO chart_reads VALUES (?, ?, ?, ?)",
                    (key, page, json.dumps({"eia_weekly": revision}), at),
                )
                con.execute(
                    "INSERT OR REPLACE INTO chart_pages VALUES (?, ?, ?, ?)",
                    (page, key, json.dumps([source]), at),
                )

        publish(1, "eia_weekly")
        before = chart_reads.state(db, now=now)

        def decode(value):
            if value == json.dumps({"eia_weekly": 1}):
                # The chart rows are fetched, but the page query has yet to run.
                publish(2, "cftc_cot")
            return json.loads(value)

        with mock.patch.object(chart_reads, "json", wraps=json) as chart_json:
            chart_json.loads.side_effect = decode
            self.assertEqual(chart_reads.state(db, now=now), before)

        after = chart_reads.state(db, now=now)
        self.assertEqual(after["baseline"], {"eia_weekly": 2})
        self.assertEqual(after["charts"][key]["seen"], {"eia_weekly": 2})
        self.assertEqual(after["pages"][page], [{"key": key, "sources": ["cftc_cot"]}])

    def test_no_report_no_baseline_until_one_exists(self):
        (Path(self.root) / chart_reads.REPORT).unlink()
        self.assertEqual(chart_reads.handle(self.root, "state", {})["baseline"], {})
        write_report(self.root, {"eia_weekly": 2})
        self.assertEqual(
            chart_reads.handle(self.root, "state", {})["baseline"], {"eia_weekly": 2}
        )

    def test_a_report_without_revisions_gives_no_baseline(self):
        # The scheduler still running the code before freshness: an all-zero baseline would light every chart.
        path = Path(self.root) / chart_reads.REPORT
        path.write_text(
            json.dumps(
                {"sources": [{"id": "eia_weekly"}, {"id": "cftc_cot", "freshness": {}}]}
            )
        )
        self.assertEqual(chart_reads.handle(self.root, "state", {})["baseline"], {})
        write_report(self.root, {"eia_weekly": 3, "cftc_cot": 1})
        self.assertEqual(
            chart_reads.handle(self.root, "state", {})["baseline"],
            {"eia_weekly": 3, "cftc_cot": 1},
        )

    def test_a_source_added_later_gets_its_baseline_when_it_first_appears(self):
        chart_reads.handle(self.root, "state", {})
        write_report(self.root, {"eia_weekly": 9, "cftc_cot": 5, "opec": 1, "gie": 4})
        baseline = chart_reads.handle(self.root, "state", {})["baseline"]
        self.assertEqual(
            baseline, {"eia_weekly": 6, "cftc_cot": 4, "opec": 0, "gie": 4}
        )

    def test_ack_stores_viewed_revisions_and_never_lowers_them(self):
        write_report(self.root, {"eia_weekly": 8, "cftc_cot": 4})
        key = "/eia/overview|eia_weekly|0"
        state = self.ack(
            [{"key": key, "page": "/eia/overview", "seen": {"eia_weekly": 7}}]
        )
        self.assertEqual(state["charts"][key]["seen"], {"eia_weekly": 7})
        self.assertEqual(state["charts"][key]["page"], "/eia/overview")
        state = self.ack(
            [{"key": key, "page": "/eia/overview", "seen": {"eia_weekly": 5}}]
        )
        self.assertEqual(state["charts"][key]["seen"], {"eia_weekly": 7})
        state = self.ack(
            [{"key": key, "page": "/eia/overview", "seen": {"eia_weekly": 8}}]
        )
        self.assertEqual(state["charts"][key]["seen"], {"eia_weekly": 8})

    def test_ack_is_clamped_to_the_current_revision(self):
        """A page cannot mark a revision read that does not exist yet."""
        key = "/cot/wti/positioning|cftc_cot|0"
        state = self.ack(
            [
                {
                    "key": key,
                    "page": "/cot/wti/positioning",
                    "seen": {"cftc_cot": 99, "unknown_source": 3},
                }
            ]
        )
        self.assertEqual(state["charts"][key]["seen"], {"cftc_cot": 4})

    def test_pages_record_their_charts_and_expire(self):
        charts = [
            {"key": "/eia/overview|eia_weekly|0", "sources": ["eia_weekly"]},
            {
                "key": "/eia/overview|eia_weekly|1",
                "sources": ["eia_weekly", "eia_weekly"],
            },
        ]
        state = self.ack(pages=[{"page": "/eia/overview", "charts": charts}])
        self.assertEqual(
            state["pages"]["/eia/overview"],
            [{"key": c["key"], "sources": ["eia_weekly"]} for c in charts],
        )
        self.assertEqual(state["charts"], {})
        db = chart_reads.connect(self.root)
        later = datetime.now(timezone.utc) + timedelta(
            days=chart_reads.PAGE_RETENTION_DAYS + 1
        )
        self.assertEqual(chart_reads.state(db, now=later)["pages"], {})

    def test_invalid_bodies_are_rejected_without_writing(self):
        bad = [
            {"reads": [{"key": "k", "page": "no-slash", "seen": {"eia_weekly": 1}}]},
            {"reads": [{"key": "k", "page": "/p", "seen": {}}]},
            {"reads": [{"key": "k", "page": "/p", "seen": {"eia_weekly": -1}}]},
            {"reads": [{"key": "k", "page": "/p", "seen": {"eia_weekly": True}}]},
            {"reads": [{"key": "k", "page": "/p", "seen": {"bad id": 1}}]},
            {"reads": [{"key": "x" * 301, "page": "/p", "seen": {"eia_weekly": 1}}]},
            {
                "reads": [{"key": "k", "page": "/p", "seen": {"eia_weekly": 1}}]
                * (chart_reads.MAX_READS + 1)
            },
            {
                "pages": [
                    {"page": "/p", "charts": [{"key": "k", "sources": "eia_weekly"}]}
                ]
            },
            {"reads": "all"},
        ]
        for params in bad:
            with self.subTest(params=str(params)[:80]):
                with self.assertRaises(chart_reads.ApiError) as raised:
                    chart_reads.handle(self.root, "ack", params)
                self.assertEqual(raised.exception.status, 400)
        self.assertEqual(chart_reads.handle(self.root, "state", {})["charts"], {})

    def test_cli_envelope(self):
        out = io.StringIO()
        with (
            mock.patch.object(chart_reads, "ROOT", Path(self.root)),
            redirect_stdout(out),
        ):
            chart_reads.main(["state", "{}"])
        self.assertEqual(json.loads(out.getvalue())["ok"], True)
        out = io.StringIO()
        with (
            mock.patch.object(chart_reads, "ROOT", Path(self.root)),
            redirect_stdout(out),
        ):
            chart_reads.main(["mark-all-read", "{}"])
        self.assertEqual(
            json.loads(out.getvalue()),
            {"ok": False, "status": 404, "error": "Unknown action: mark-all-read"},
        )


if __name__ == "__main__":
    unittest.main()
