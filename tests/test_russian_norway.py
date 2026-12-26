import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.analytics.russian_seaborne.norway import decode, poll, report
from backend.analytics.russian_seaborne.evidence import database

NOW = "2026-10-13T12:00:00+00:00"


class NorwayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = database(self.root / "evidence.sqlite")
        self.addCleanup(self.db.close)
        self.config = {
            "kystverket": {
                "enabled": True,
                "minimum_poll_seconds": 3600,
                "max_requests": 1,
                "initial_lookback_days": 14,
                "overlap_seconds": 300,
                "max_response_bytes": 10000,
                "mmsis": ["273123456"],
            },
            "source_permissions": {
                "kystverket": {
                    "enabled": True,
                    "storage_allowed": True,
                    "redistribution_allowed": True,
                    "rights_reference": "https://developer.barentswatch.no/docs/intro/",
                }
            },
        }

    def count(self, table):
        return self.db.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"]

    def response(self, mmsi, start, end, token, limit):
        return json.dumps(
            [
                {
                    "mmsi": int(mmsi),
                    "msgtime": start,
                    "latitude": 69.9,
                    "longitude": 28.0,
                    "shipType": 80,
                    "stream": "satellite",
                }
            ]
        ).encode(), "https://historic.ais.barentswatch.no/v1/historic/tracks/test"

    def test_missing_credentials_no_requests(self):
        with patch(
            "backend.analytics.russian_seaborne.norway.credentials",
            return_value=(None, None),
        ):
            result = poll(
                self.root,
                self.db,
                self.config,
                NOW,
                fetch=lambda *a: self.fail("unexpected request"),
            )
        self.assertEqual("credentials_required", result["status"])
        self.assertEqual([], report(self.root, self.db, NOW)["positions"])

    def test_resumable_windows_and_no_port_raw(self):
        with patch(
            "backend.analytics.russian_seaborne.norway.credentials",
            return_value=("id", "secret"),
        ):
            first = poll(
                self.root,
                self.db,
                self.config,
                NOW,
                self.response,
                lambda _: "token",
                lambda: NOW,
            )
            second = poll(
                self.root,
                self.db,
                self.config,
                "2026-10-13T14:00:00+00:00",
                self.response,
                lambda _: "token",
                lambda: "2026-10-13T14:00:00+00:00",
            )
        self.assertGreater(
            second["cursors"]["273123456"], first["cursors"]["273123456"]
        )
        self.assertEqual(0, self.count("raw"))
        points = report(self.root, self.db, "2026-10-13T14:00:00+00:00")["positions"]
        self.assertEqual(2, len(points))
        self.assertEqual("tanker", points[0]["classification"])
        self.assertEqual("satellite", points[0]["stream"])
        self.assertNotIn("imo", points[0])
        self.assertEqual(1, len(report(self.root, self.db, NOW)["positions"]))

    def test_failed_track_preserves_cursor_and_last_good(self):
        with patch(
            "backend.analytics.russian_seaborne.norway.credentials",
            return_value=("id", "secret"),
        ):
            first = poll(
                self.root,
                self.db,
                self.config,
                NOW,
                self.response,
                lambda _: "token",
                lambda: NOW,
            )

            def fail(*args):
                raise ValueError("private body must not appear")

            second = poll(
                self.root,
                self.db,
                self.config,
                "2026-10-13T14:00:00+00:00",
                fail,
                lambda _: "token",
            )
        self.assertEqual("failed", second["status"])
        self.assertEqual(first["cursors"], second["cursors"])
        self.assertEqual(first["last_success_at"], second["last_success_at"])
        self.assertEqual("ValueError", second["detail"])

    def test_reject_wrong_identity_and_future(self):
        content, _ = self.response("273123456", NOW, NOW, "", 10000)
        with self.assertRaises(ValueError):
            decode(content, "273654321", NOW, NOW, NOW, "url")
        with self.assertRaises(ValueError):
            decode(
                content,
                "273123456",
                "2026-10-12T00:00:00Z",
                "2026-10-12T23:00:00Z",
                NOW,
                "url",
            )

    def test_permission_gate(self):
        self.config["source_permissions"]["kystverket"]["storage_allowed"] = False
        with patch(
            "backend.analytics.russian_seaborne.norway.credentials",
            return_value=("id", "secret"),
        ):
            with self.assertRaises(ValueError):
                poll(self.root, self.db, self.config, NOW)


if __name__ == "__main__":
    unittest.main()
