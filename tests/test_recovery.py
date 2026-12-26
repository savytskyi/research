"""Manual data recovery (docs/data-recovery.md): failure tracking, upload validation and OPEC ingestion."""

from datetime import date, datetime, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zipfile

from backend.recovery import api, filetypes, track
from backend.recovery.process import run as process_run
from backend.recovery.registry import RecoveryError, classify
from backend.recovery.store import Store
from backend.collectors.opec import sync as opec_sync
from backend.collectors.opec.collector import production_table
from backend.collectors.opec.schedule import missing_vintages

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 5, 14, tzinfo=timezone.utc)
BLOCKED = RuntimeError("curl: (22) The requested URL returned error: 403")


def pdf(marker):
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.add_metadata({"/Title": marker})
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def production_block(scale=100):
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
    total = scale * 12
    return "\n".join(
        [
            "sources  2024 2025 4Q25 1Q26 2Q26 May 26 Jun 26 Jul 26 Jul/Jun",
            *[
                f"{c}  {scale} {scale} {scale} {scale} {scale} {scale} {scale + 1} {scale + 2} 1"
                for c in countries
            ],
            f"Total OPEC  {total} {total} {total} {total} {total} {total} {total + 12} {total + 24} 12",
        ]
    )


# Files keyed by content: what the fake parser "reads" from each synthetic PDF.
FILES = {}


def report_file(vintage, day=12, scale=100):
    content = pdf(f"MOMR {vintage} {day} {scale}")
    FILES[content] = dict(vintage=vintage, released=f"{vintage}-{day:02}", scale=scale)
    return content


def fake_parse(content, vintage):
    info = FILES.get(content)
    if info is None:
        raise ValueError("Required MOMR table missing; OCR/layout needs review")
    if info["vintage"] != vintage:
        raise ValueError("Report date does not match requested vintage")
    return {
        "vintage": vintage,
        "released": info["released"],
        "parser_version": 1,
        "production": production_table(
            production_block(info["scale"]), "secondary", 66
        ),
        "forecasts": [
            {
                "definition": "world_oil_demand",
                "region": "Total World",
                "period": "2027",
                "value": 107.9,
            }
        ],
        "basket": [],
        "notes": [],
    }


def fake_identity(content, period=None):
    info = FILES.get(content)
    if info is None:
        raise RecoveryError(
            "validation",
            "wrong_report",
            "This PDF is not an OPEC Monthly Oil Market Report (title not found on the first pages).",
        )
    return info["released"], info["released"][:7]


class Root:
    """A temporary repository root with OPEC reports May-Aug 2026 stored (Sep/Oct overdue on NOW)."""

    def __init__(self):
        self.path = Path(tempfile.mkdtemp(prefix="recovery-test-"))
        (self.path / "config").mkdir()
        for name in ("recovery.json", "data_sources.json"):
            shutil.copy2(REPO / "config" / name, self.path / "config" / name)
        (self.path / "config/opec_sources.json").write_text(
            json.dumps(
                {
                    "index": opec_sync.INDEX,
                    "archive_years": [],
                    "policy_sources": [],
                    "target_announcements": [],
                    "bootstrap_reports": [
                        {
                            "vintage": v,
                            "pdf": f"https://www.opec.org/assets/assetdb/momr-{v}.pdf",
                        }
                        for v in ("2026-05", "2026-06", "2026-07", "2026-08")
                    ],
                }
            )
        )
        self.files = {
            v: report_file(v) for v in ("2026-05", "2026-06", "2026-07", "2026-08")
        }
        manifest = {"releases": [], "appendices": [], "targets": []}
        releases = []
        path = self.path / "data/clean/opec/manifest.json"
        for vintage, content in self.files.items():
            opec_sync.commit_report(
                self.path,
                manifest,
                path,
                releases,
                vintage,
                content,
                f"https://www.opec.org/assets/assetdb/momr-{vintage}.pdf",
                "2026-08-20T00:00:00+00:00",
            )
        opec_sync.sync(self.path)

    def index(self):
        return json.loads((self.path / "data/derived/opec/index.json").read_text())

    def tasks(self):
        with Store(self.path) as store:
            return {t["period"]: t for t in store.tasks()}

    def upload(self, task_id, content, filename="report.pdf", allow_revision=False):
        incoming = self.path / "data/recovery/incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        ref = uuid.uuid4().hex + ".part"
        (incoming / ref).write_bytes(content)
        out = api.handle(
            self.path,
            "register-upload",
            {
                "id": task_id,
                "incoming": ref,
                "filename": filename,
                "allow_revision": allow_revision,
            },
        )
        if out["ok"] and out["data"]["upload"]["status"] == "queued":
            process_run(self.path, out["data"]["upload"]["id"])
        with Store(self.path) as store:
            return out, store.uploads(task_id)[0], store.task(task_id)


class OpecRecoveryTest(unittest.TestCase):
    def setUp(self):
        for patcher in (
            patch("backend.collectors.opec.sync.parse_pdf", fake_parse),
            patch("backend.collectors.opec.collector.parse_pdf", fake_parse),
            patch(
                "backend.collectors.opec.recovery.MomrAdapter.identity",
                staticmethod(fake_identity),
            ),
            patch("backend.recovery.api.spawn_processor", lambda root, upload_id: None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.root = Root()

    def tearDown(self):
        shutil.rmtree(self.root.path)

    def create_manual_tasks(self):
        for period in ("2026-09", "2026-10"):
            result = api.handle(
                self.root.path,
                "create",
                {
                    "source": "opec",
                    "report": "momr",
                    "period": period,
                },
            )
            self.assertTrue(result["ok"])

    def test_automatic_retry_is_unavailable_for_manual_reports(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        reply = api.handle(self.root.path, "retry", {"id": task["id"]})
        self.assertEqual(reply["status"], 409)
        self.assertFalse(
            (self.root.path / "state/scheduler_requests/opec.json").exists()
        )

    def test_direct_upload_detects_and_publishes_report_month(self):
        incoming = self.root.path / "data/recovery/incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        staged = incoming / "auto-report.part"
        staged.write_bytes(report_file("2026-09", day=10))
        reply = api.handle(
            self.root.path,
            "register-upload",
            {
                "direct": True,
                "source": "opec",
                "report": "momr",
                "incoming": staged.name,
            },
        )
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["data"]["task"]["period"], "auto")
        upload_id = reply["data"]["upload"]["id"]
        self.assertEqual(process_run(self.root.path, upload_id), 0)
        self.assertEqual(self.root.tasks()["2026-09"]["status"], "completed")
        self.assertEqual(self.root.index()["latest"], "2026-09")
        manual = api.handle(self.root.path, "manual", {})["data"]
        opec = next(row for row in manual["sources"] if row["source"] == "opec")
        self.assertEqual(opec["last_upload"]["id"], upload_id)
        self.assertIsNotNone(opec["last_import"])

    def test_manual_upload_publishes_and_resolves(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        api.handle(self.root.path, "opened", {"id": task["id"]})
        self.assertEqual(self.root.tasks()["2026-09"]["status"], "pending_upload")
        out, upload, task = self.root.upload(
            task["id"], report_file("2026-09", day=10), "momr-sep-2026.pdf"
        )
        self.assertEqual(
            (upload["status"], task["status"], task["resolution"]),
            ("completed", "completed", "manual_upload"),
        )
        self.assertEqual(upload["result"]["outcome"], "published")
        self.assertEqual(upload["result"]["changes"]["latest_after"], "2026-09")
        index = self.root.index()
        self.assertEqual(index["latest"], "2026-09")
        page = json.loads(
            (
                self.root.path / "data/derived/opec" / index["vintages"][-1]["file"]
            ).read_text()
        )
        self.assertEqual(
            (page["acquisition"], page["sha256"]), ("manual_upload", upload["sha256"])
        )
        self.assertTrue(
            (self.root.path / upload["stored_path"]).exists()
        )  # one recovery copy kept with provenance
        self.assertEqual(upload["result"]["raw_file"], upload["stored_path"])
        self.assertFalse((self.root.path / "data/raw/opec").exists())
        # The published report reaches the assessment: a priority request is queued for the assessment lane.
        from backend.analytics.assessment import work_queue as assessment_queue

        with patch.dict("os.environ", {}, clear=False):
            for key in ("SR_SYNC_STATUS_PATH", "SR_ASSESSMENT_PENDING_PATH"):
                os.environ.pop(key, None)
            pending = assessment_queue.read(self.root.path)
        self.assertEqual([r["sources"] for r in pending["requests"]], [["opec"]])
        # An offline rebuild keeps the report and the resolved task.
        opec_sync.sync(self.root.path)
        tasks = self.root.tasks()
        self.assertEqual(tasks["2026-09"]["status"], "completed")
        self.assertEqual(
            len([t for t in tasks.values() if t["period"] == "2026-09"]), 1
        )

    def test_wrong_report_wrong_period_and_existing_data_preserved(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        index = (self.root.path / "data/derived/opec/index.json").read_bytes()
        manifest = (self.root.path / "data/clean/opec/manifest.json").read_bytes()
        _, upload, current = self.root.upload(
            task["id"], report_file("2026-10", day=14)
        )
        self.assertEqual(
            (upload["status"], upload["reason"], current["status"]),
            ("failed", "wrong_period", "validation_failed"),
        )
        self.assertIn("October 2026 report", upload["error"])
        _, upload, current = self.root.upload(task["id"], pdf("some other document"))
        self.assertEqual(
            (upload["reason"], current["status"]), ("wrong_report", "validation_failed")
        )
        self.assertEqual(
            (self.root.path / "data/derived/opec/index.json").read_bytes(), index
        )
        self.assertEqual(
            (self.root.path / "data/clean/opec/manifest.json").read_bytes(), manifest
        )
        # The task stays open and accepts another upload.
        _, upload, current = self.root.upload(
            task["id"], report_file("2026-09", day=10)
        )
        self.assertEqual(current["status"], "completed")

    def test_corrupt_files_are_rejected_before_processing(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        good = report_file("2026-09", day=10)
        for content, reason in [
            (good[: len(good) // 2], "invalid_file"),
            (b"<!DOCTYPE html><title>Just a moment...</title>", "html_instead_of_file"),
            (b"PK\x03\x04broken zip", "unsupported_type"),
        ]:
            _, upload, current = self.root.upload(task["id"], content)
            self.assertEqual(
                (upload["status"], upload["reason"], current["status"]),
                ("rejected", reason, "validation_failed"),
            )
            self.assertIsNone(upload["stored_path"])

    def test_duplicate_uploads(self):
        self.create_manual_tasks()
        tasks = self.root.tasks()
        content = report_file("2026-09", day=10)
        bad = pdf("unrecognised")
        self.root.upload(tasks["2026-09"]["id"], bad)
        _, upload, _ = self.root.upload(tasks["2026-09"]["id"], bad)
        self.assertEqual(
            (upload["status"], upload["reason"]), ("rejected", "duplicate")
        )
        self.root.upload(tasks["2026-09"]["id"], content)
        _, upload, current = self.root.upload(tasks["2026-10"]["id"], content)
        self.assertEqual(
            (upload["status"], upload["reason"], current["status"]),
            ("rejected", "duplicate", "pending_download"),
        )
        # A file the collector already stored is recognised by checksum and changes nothing.
        api.handle(self.root.path, "reopen", {"id": tasks["2026-09"]["id"]})
        _, upload, current = self.root.upload(
            tasks["2026-09"]["id"], self.root.files["2026-08"]
        )
        self.assertEqual(upload["reason"], "wrong_period")

    def test_existing_report_needs_explicit_revision(self):
        created = api.handle(
            self.root.path,
            "create",
            {"source": "opec", "report": "momr", "period": "2026-08"},
        )
        self.assertEqual(created["status"], 409)  # already stored
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        self.root.upload(task["id"], report_file("2026-09", day=10))
        api.handle(self.root.path, "reopen", {"id": task["id"]})
        revised = report_file("2026-09", day=10, scale=200)
        _, upload, current = self.root.upload(task["id"], revised)
        self.assertEqual(
            (upload["reason"], current["status"]),
            ("revision_conflict", "validation_failed"),
        )
        _, upload, current = self.root.upload(task["id"], revised, allow_revision=True)
        self.assertEqual(
            (upload["status"], current["status"], upload["result"]["revision"]),
            ("completed", "completed", True),
        )
        self.assertTrue(
            upload["result"]["warnings"]
        )  # doubled levels flagged against August, not blocking
        manifest = json.loads(
            (self.root.path / "data/clean/opec/manifest.json").read_text()
        )
        self.assertEqual(
            [r["vintage"] for r in manifest["releases"]].count("2026-09"), 2
        )  # both versions kept

    def test_parser_failure_keeps_task_open(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        content = pdf("cover ok, tables unknown")
        FILES[content] = dict(vintage="2026-09", released="2026-09-10", scale=100)
        with patch(
            "backend.collectors.opec.collector.parse_pdf",
            side_effect=ValueError("Production unit changed"),
        ):
            _, upload, current = self.root.upload(task["id"], content)
        self.assertEqual(
            (upload["stage"], upload["reason"], current["status"]),
            ("parsing", "parse_failure", "validation_failed"),
        )
        self.assertIn("Production unit changed", upload["error"])

    def test_publication_failure_rolls_back(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        paths = [
            self.root.path / p
            for p in (
                "data/derived/opec/index.json",
                "data/clean/opec/manifest.json",
                "state/opec_health.json",
            )
        ]
        before = [p.read_bytes() for p in paths]
        with patch(
            "backend.collectors.opec.sync.build_pages",
            side_effect=RuntimeError("disk full"),
        ):
            _, upload, current = self.root.upload(
                task["id"], report_file("2026-09", day=10)
            )
        self.assertEqual(
            (upload["status"], upload["stage"], current["status"]),
            ("failed", "publication", "processing_failed"),
        )
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertEqual(self.root.index()["latest"], "2026-08")
        opec_sync.load_releases(
            self.root.path, json.loads(paths[1].read_text())
        )  # archive still consistent
        # Verification after publication also rolls back.
        with patch(
            "backend.collectors.opec.recovery.MomrAdapter._verify",
            side_effect=RecoveryError("publication", "publication_failure", "mismatch"),
        ):
            self.root.upload(task["id"], report_file("2026-09", day=11))
        self.assertEqual([p.read_bytes() for p in paths], before)

    def test_upload_keeps_the_currently_published_targets(self):
        # manifest['targets'] lists each target file once, so its last entry is not the current list.
        target = {
            "country": "Algeria",
            "kind": "net_required",
            "announced": "2026-01-01",
            "effective_from": "2026-01-01",
            "effective_to": "2026-12-31",
            "value": 90,
            "change": None,
            "unit": "tb/d",
            "exemption_status": "not_verified",
            "source": "https://www.opec.org/pr-detail/x.html",
            "attachment": "https://www.opec.org/x.png",
        }
        index_path = self.root.path / "data/derived/opec/index.json"
        index = self.root.index()
        index["targets"] = [target]
        index_path.write_text(json.dumps(index))
        manifest_path = self.root.path / "data/clean/opec/manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["targets"].append("targets-stale.json")
        manifest_path.write_text(json.dumps(manifest))
        task = api.handle(
            self.root.path,
            "create",
            {"source": "opec", "report": "momr", "period": "2026-09"},
        )["data"]
        _, upload, _ = self.root.upload(task["id"], report_file("2026-09", day=10))
        self.assertEqual(upload["status"], "completed")
        self.assertEqual(self.root.index()["targets"], [target])

    def test_manual_creation_and_reopen(self):
        bad = api.handle(
            self.root.path,
            "create",
            {"source": "opec", "report": "momr", "period": "2030-01"},
        )
        self.assertEqual(bad["status"], 400)
        bad = api.handle(
            self.root.path,
            "create",
            {
                "source": "opec",
                "report": "momr",
                "period": "2026-09",
                "download_url": "https://evil.example/momr.pdf",
            },
        )
        self.assertEqual(bad["status"], 400)
        made = api.handle(
            self.root.path,
            "create",
            {
                "source": "opec",
                "report": "momr",
                "period": "2026-09",
                "download_url": "https://www.opec.org/assets/assetdb/momr-september-2026.pdf",
            },
        )
        self.assertTrue(made["ok"])
        again = api.handle(
            self.root.path,
            "create",
            {"source": "opec", "report": "momr", "period": "2026-09"},
        )
        self.assertTrue(again["data"]["existing"])
        self.assertEqual(
            api.handle(
                self.root.path,
                "create",
                {"source": "jodi", "report": "release", "period": "2026-09"},
            )["status"],
            400,
        )
        self.assertEqual(
            api.handle(self.root.path, "reopen", {"id": made["data"]["id"]})["status"],
            409,
        )  # still open
        listing = api.handle(self.root.path, "list", {})["data"]
        self.assertEqual(listing["summary"]["actions"], 1)

    def test_interrupted_processing_is_reported(self):
        self.create_manual_tasks()
        task = self.root.tasks()["2026-09"]
        incoming = self.root.path / "data/recovery/incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        (incoming / "abcdefgh12.part").write_bytes(report_file("2026-09", day=10))
        out = api.handle(
            self.root.path,
            "register-upload",
            {"id": task["id"], "incoming": "abcdefgh12.part", "filename": "x.pdf"},
        )
        with Store(self.root.path) as store:
            store.update_upload(
                out["data"]["upload"]["id"],
                status="processing",
                pid=999999,
                started_at="2026-11-05T00:00:00+00:00",
            )
        detail = api.handle(self.root.path, "task", {"id": task["id"]})["data"]
        self.assertEqual(
            (detail["status"], detail["upload_history"][0]["reason"]),
            ("validation_failed", "interrupted"),
        )


class TrackingTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="recovery-track-"))
        (self.root / "config").mkdir()
        shutil.copy2(REPO / "config/recovery.json", self.root / "config/recovery.json")

    def tearDown(self):
        shutil.rmtree(self.root)

    def report(
        self, health, attempts=1, failure=True, success="2026-11-01T00:00:00+00:00"
    ):
        return {
            "sources": [
                {
                    "id": "jodi",
                    "health": health,
                    "running": False,
                    "frozen": False,
                    "last_success": success,
                    "last_failure": {
                        "step": "jodi/01_sync_primary.py",
                        "reason": "HTTPError: 403 Client Error: Forbidden",
                        "at": "2026-11-04T12:00:00+00:00",
                    }
                    if failure
                    else None,
                    "scheduler": {
                        "attempts": attempts,
                        "last_attempt_at": f"2026-11-04T12:0{attempts}:00+00:00",
                    },
                    "schedule": {
                        "cycle": "2026-10-18T12:00:00+00:00",
                        "expected_from": None,
                    },
                },
                {
                    "id": "fred",
                    "health": "failed",
                    "running": False,
                    "last_success": None,
                    "last_failure": {
                        "reason": "timeout",
                        "at": "2026-11-04T00:00:00+00:00",
                    },
                    "scheduler": {"attempts": 5},
                    "schedule": {},
                },
            ]
        }

    def tasks(self):
        with Store(self.root) as store:
            return store.tasks()

    def test_source_status_failures(self):
        track.reconcile_sources(self.root, self.report("failed", attempts=1))
        self.assertEqual(self.tasks(), [])  # a single failed attempt is transient
        track.reconcile_sources(
            self.root, self.report("awaiting", attempts=3, failure=False)
        )
        self.assertEqual(self.tasks(), [])  # publisher late, no job failure
        track.reconcile_sources(self.root, self.report("failed", attempts=2))
        track.reconcile_sources(
            self.root, self.report("failed", attempts=2)
        )  # same attempt: no new event
        track.reconcile_sources(self.root, self.report("overdue", attempts=3))
        tasks = self.tasks()
        self.assertEqual(len(tasks), 1)  # fred is not a tracked file source
        task = tasks[0]
        self.assertEqual(
            (
                task["source"],
                task["status"],
                task["reason"],
                task["attempts"],
                task["upload_supported"],
            ),
            ("jodi", "download_failed", "http_403", 2, 0),
        )
        track.reconcile_sources(
            self.root,
            self.report("current", failure=False, success="2026-11-05T00:00:00+00:00"),
        )
        self.assertEqual(
            (self.tasks()[0]["status"], self.tasks()[0]["resolution"]),
            ("completed", "automatic"),
        )

    def test_tracking_never_raises(self):
        self.assertIsNone(
            track.record_failure(
                self.root,
                source="unknown",
                report="x",
                period="2026-01",
                stage="download",
                error="boom",
            )
        )

    def test_missing_vintages_uses_release_window(self):
        pages = {
            f"2026-{m:02}": {"released": f"2026-{m:02}-1{m % 4}"} for m in range(1, 9)
        }
        self.assertEqual(missing_vintages(pages, date(2026, 9, 12)), [])
        self.assertEqual(missing_vintages(pages, date(2026, 9, 25)), ["2026-09"])
        self.assertEqual(
            missing_vintages(pages, date(2027, 6, 1)), ["2026-09", "2026-10", "2026-11"]
        )


class ClassifyAndFileTypesTest(unittest.TestCase):
    def test_classify(self):
        cases = {
            "curl: (22) The requested URL returned error: 403": "http_403",
            "403 Client Error: Forbidden for url: https://x": "http_403",
            "Please complete the CAPTCHA": "captcha",
            "<title>Just a moment...</title>": "cloudflare",
            "HTTPSConnectionPool: Read timed out. (read timeout=60)": "timeout",
            "Expected PDF, received download/error page": "html_instead_of_file",
            "404 Client Error: Not Found": "http_404",
            "curl: (22) The requested URL returned error: 503": "http_5xx",
        }
        for text, reason in cases.items():
            self.assertEqual(classify(text), reason, text)
        self.assertEqual(classify("x", http_status=429), "http_429")

    def test_detect_and_verify(self):
        good = pdf("ok")
        self.assertEqual(filetypes.verify(good, ["pdf"]), "pdf")
        with self.assertRaises(RecoveryError) as raised:
            filetypes.verify(good, ["xlsx"])
        self.assertEqual(raised.exception.reason, "unsupported_type")
        archive = BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("data.csv", "a,b\n1,2\n")
        self.assertEqual(filetypes.verify(archive.getvalue(), ["zip"]), "zip")
        corrupt = bytearray(archive.getvalue())
        corrupt[40:44] = b"XXXX"
        with self.assertRaises(RecoveryError):
            filetypes.verify(bytes(corrupt), ["zip"])
        from openpyxl import Workbook

        book = BytesIO()
        Workbook().save(book)
        self.assertEqual(filetypes.verify(book.getvalue(), ["xlsx"]), "xlsx")
        broken = book.getvalue().replace(b"xl/workbook.xml", b"xl/workbook.xmX")
        with self.assertRaises(RecoveryError) as raised:
            filetypes.verify(broken, ["xlsx"])
        self.assertEqual(raised.exception.reason, "invalid_file")
        self.assertEqual(filetypes.verify(b"period,value\n2026-01,5\n", ["csv"]), "csv")
        renamed = good  # a PDF named .xlsx is still a PDF
        self.assertEqual(filetypes.detect(renamed), "pdf")
        with self.assertRaises(RecoveryError):
            filetypes.verify(b"", ["pdf"])


if __name__ == "__main__":
    unittest.main()
