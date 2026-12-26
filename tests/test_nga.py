from datetime import datetime, timedelta
import copy
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import requests
from backend.collectors.monitoring import nga
from storage_seed import seed_text

CONFIG = json.loads((nga.ROOT / "config/nga_regions.json").read_text())
NOW = "2026-10-12T12:00:00Z"


class NgaTests(unittest.TestCase):
    def setUp(self):
        self.raw = {
            "msgText": "HYDROPAC 711/26.\nGULF OF OMAN.\nFICTIONAL DRILL NEAR 24-30.00N 056-30.00E.",
            "msgType": "HYDROPAC",
            "msgSqncNumber": 711,
            "createdOn": "112237Z OCT 2026",
            "status": "INFORCE",
            "category": "OTHER",
            "navArea": "NAVAREA IX",
            "oceans": "GULF OF OMAN",
            "msgID": "fixture-only",
            "outgoingID": "fixture-transport",
        }
        self.row = nga.normalize(self.raw, CONFIG)

    def test_response_fields_and_publication(self):
        self.assertEqual(self.row["record_id"], "nga:HYDROPAC:711/2026")
        self.assertEqual(self.row["published_at"], "2026-10-11T22:37:00Z")
        self.assertEqual(self.row["original_text"], self.raw["msgText"])
        self.assertEqual(self.row["market_impact"], "not_established")
        self.assertIn(
            "gulf_oman", [r["id"] for r in json.loads(self.row["region_matches_json"])]
        )
        self.assertEqual(self.row["valid_from"], "")
        self.assertEqual(self.row["valid_until"], "")

    def test_coordinates_hemispheres_and_invalid_minutes(self):
        self.assertEqual(nga.coordinates("25-30.0S 040-15.0W."), [[-40.25, -25.5]])
        self.assertEqual(
            nga.coordinates("91-00N 055-00E 25-60N 056-00E 25-00N 181-00E"), []
        )
        self.assertEqual(len(nga.coordinates("26-00N 056-00E 26-00N 056-00E")), 1)

    def test_deterministic_geographic_matching_and_boundaries(self):
        regions = nga.matching("", [[55.5, 25.5]], CONFIG)
        self.assertIn("hormuz", [r["id"] for r in regions])
        regions = nga.matching("BAB EL-MANDEB.", [], CONFIG)
        self.assertEqual([r["id"] for r in regions], ["bab_el_mandeb"])
        self.assertEqual(regions[0]["basis"], ["explicit_place_name"])
        self.assertEqual(nga.matching("HORMUZISH", [[0, 0]], CONFIG), [])
        # Independent hazard coordinates do not imply coverage of the space between them.
        self.assertEqual(nga.matching("", [[0, 26], [90, 26]], CONFIG), [])

    def test_duplicate_poll_has_no_new_revision(self):
        ledger = nga.merge([], [self.row, self.row], NOW, {"raw_path": "first"})
        again = nga.merge(ledger, [self.row], NOW, {"raw_path": "second"})
        self.assertEqual(ledger, again)
        changed = copy.deepcopy(self.row)
        changed["outgoing_id"] = "different-transport-id"
        self.assertEqual(nga.merge(ledger, [changed], NOW, {}), ledger)

    def test_revisions_and_reversion_preserved(self):
        a = nga.merge([], [self.row], NOW, {})
        changed = copy.deepcopy(self.row)
        changed["original_text"] += "\nUPDATED POSITION."
        b = nga.merge(a, [changed], NOW, {})
        c = nga.merge(b, [self.row], NOW, {})
        self.assertEqual(len(c), 3)
        self.assertEqual(c[1]["supersedes_revision_id"], c[0]["revision_id"])
        self.assertEqual(c[2]["supersedes_revision_id"], c[1]["revision_id"])
        self.assertNotEqual(c[0]["revision_id"], c[2]["revision_id"])
        self.assertEqual(c[1]["revision_kind"], "source_update")
        derived = {**self.row, "validity_basis": "updated_calendar_parser"}
        labelled = nga.merge(a, [derived], NOW, {})
        self.assertEqual(labelled[-1]["revision_kind"], "normalization_update")

    def test_source_cancellation_and_missing_snapshot(self):
        ledger = nga.merge([], [self.row], NOW, {})
        absent = nga.current_rows(ledger, set(), NOW)[0]
        self.assertEqual(absent["effective_status"], "not_in_latest_active_snapshot")
        canceled = {**self.raw, "status": "CANCELED", "cancelledOn": "121200Z OCT 2026"}
        new = nga.normalize(canceled, CONFIG)
        ledger = nga.merge(ledger, [new], NOW, {})
        current = nga.current_rows(ledger, {self.row["record_id"]}, NOW)[0]
        self.assertEqual(current["effective_status"], "cancelled")
        self.assertEqual(current["cancelled_at"], NOW)
        self.assertEqual(len(ledger), 2)

    def test_explicit_cancellation_reference_and_expiry(self):
        raw = {
            **self.raw,
            "msgSqncNumber": 3000,
            "msgText": "HYDROPAC 3000/26.\nCANCEL HYDROPAC 711/26 AND THIS MSG.",
            "category": "CANCEL MSG",
        }
        cancellation = nga.normalize(raw, CONFIG)
        ledger = nga.merge([], [self.row, cancellation], NOW, {})
        current = next(
            r
            for r in nga.current_rows(ledger, {self.row["record_id"]}, NOW)
            if r["record_id"] == self.row["record_id"]
        )
        self.assertEqual(current["effective_status"], "cancelled")
        self.assertTrue(current["cancellation_revision_id"])
        raw = {
            **self.raw,
            "msgText": self.raw["msgText"] + "\nCANCEL THIS MSG 121100Z OCT 26.",
        }
        expiry = nga.normalize(raw, CONFIG)
        self.assertEqual(expiry["valid_until"], "2026-10-12T11:00:00Z")
        current = nga.current_rows(
            nga.merge([], [expiry], NOW, {}), {expiry["record_id"]}, NOW
        )[0]
        self.assertEqual(current["effective_status"], "expired_by_explicit_time")
        self.assertEqual(current["source_status"], "INFORCE")
        current = nga.current_rows(
            nga.merge([], [expiry], NOW, {}),
            {expiry["record_id"]},
            "2026-10-12T11:00:00+00:00",
        )[0]
        self.assertEqual(current["effective_status"], "expired_by_explicit_time")

    def test_date_only_validity_range_keeps_calendar_assumption_visible(self):
        row = nga.normalize(
            {**self.raw, "msgText": "BLACK SEA. OPERATIONS 08 OCT THRU 08 OCT 27."},
            CONFIG,
        )
        self.assertEqual(row["valid_from"], "2026-10-08T00:00:00Z")
        self.assertEqual(row["valid_until"], "2027-10-08T23:59:59Z")
        self.assertIn("publication_year_assumption", row["validity_basis"])
        row = nga.normalize(
            {**self.raw, "msgText": "OPERATIONS 30 DEC THRU 02 JAN."}, CONFIG
        )
        self.assertEqual(row["valid_until"], "2027-01-02T23:59:59Z")

    def test_overlapping_status_snapshots_do_not_create_revisions_on_replay(self):
        cancelled = {**self.row, "source_status": "CANCELED", "cancelled_at": NOW}
        ledger = nga.merge([], [self.row, cancelled], NOW, {})
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["source_status"], "CANCELED")
        self.assertEqual(nga.merge(ledger, [cancelled, self.row], NOW, {}), ledger)
        with self.assertRaisesRegex(ValueError, "Conflicting NGA revisions"):
            nga.merge(
                [],
                [self.row, {**self.row, "original_text": "different content"}],
                NOW,
                {},
            )

    def test_operation_window_end_does_not_expire_inforce_warning(self):
        row = nga.normalize(
            {**self.raw, "msgText": "GULF OF OMAN. OPERATIONS 01 OCT THRU 02 OCT."},
            CONFIG,
        )
        self.assertTrue(row["valid_until"])
        self.assertEqual(row["warning_expires_at"], "")
        current = nga.current_rows(
            nga.merge([], [row], NOW, {}), {row["record_id"]}, NOW
        )[0]
        self.assertEqual(current["effective_status"], "active")
        legacy = {k: v for k, v in row.items() if k != "warning_expires_at"}
        current = nga.current_rows(
            nga.merge([], [legacy], NOW, {}), {row["record_id"]}, NOW
        )[0]
        self.assertEqual(current["effective_status"], "active")

    def test_structured_coordinates_and_wrapped_security_phrase(self):
        row = nga.normalize(
            {
                **self.raw,
                "msgText": "SECURITY\nINCIDENT.",
                "oceans": "null",
                "latitude": "26.0",
                "longitude": 56.0,
            },
            CONFIG,
        )
        self.assertEqual(json.loads(row["geographic_coordinates_json"]), [[56.0, 26.0]])
        self.assertEqual(row["coordinate_basis"], "source_structured_and_text")
        self.assertEqual(row["severity"], "high")
        self.assertIn(
            "hormuz", [r["id"] for r in json.loads(row["region_matches_json"])]
        )
        self.assertIsNone(
            nga.structured_coordinate({"latitude": "nan", "longitude": 56})
        )

    def test_black_sea_is_not_mediterranean_coordinate_match(self):
        ids = [r["id"] for r in nga.matching("BLACK SEA.", [[30, 44]], CONFIG)]
        self.assertIn("black_sea", ids)
        self.assertNotIn("mediterranean", ids)
        self.assertNotIn(
            "mediterranean", [r["id"] for r in nga.matching("", [[27, 40.5]], CONFIG)]
        )
        ids = [r["id"] for r in nga.matching("", [[28, 36]], CONFIG)]
        self.assertIn("mediterranean", ids)

    def test_routine_warning_is_not_disruption(self):
        raw = {
            **self.raw,
            "category": "PIPELINE OPERATIONS",
            "msgText": "BLACK SEA. PIPELINE OPERATIONS BY SURVEY VESSEL.",
        }
        row = nga.normalize(raw, CONFIG)
        self.assertEqual(row["severity"], "low")
        self.assertEqual(row["market_impact"], "not_established")
        raw = {**raw, "category": "MINE"}
        self.assertEqual(nga.normalize(raw, CONFIG)["severity"], "high")

    def test_error_payload_and_unknown_status_rejected(self):
        for value in ["<html>403</html>", {"status": 404}, {"smaps": None}]:
            with self.assertRaises(ValueError):
                nga.parse(value, CONFIG)
        with self.assertRaises(ValueError):
            nga.normalize({**self.raw, "status": "mystery"}, CONFIG)
        self.assertEqual(nga.date_time("310000Z FEB 26"), "")

    def test_atomic_snapshot_failure_preserves_last_good_and_raw_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/nga_regions.json").write_text(json.dumps(CONFIG))

            def fetch(url, params, **kwargs):
                data = {"smaps": [self.raw] if params["status"] == "active" else []}
                return SimpleNamespace(
                    content=json.dumps(data).encode(),
                    url=url + "?status=" + params["status"],
                    status_code=200,
                    headers={"Content-Type": "application/json"},
                    json=lambda: data,
                )

            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, fetch), 0)
            self.assertEqual(nga.validate(root), 1)
            manifest = (root / "data/clean/nga/current.json").read_bytes()

            def fail(url, params, **kwargs):
                if params["status"] == "cancelled":
                    raise ValueError("404 missing")
                return fetch(url, params, **kwargs)

            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, fail), 1)
            self.assertEqual(
                (root / "data/clean/nga/current.json").read_bytes(), manifest
            )
            health = json.loads((root / "state/nga_health.json").read_text())
            self.assertEqual(health["poll_status"], "failed")
            self.assertTrue(health["last_success_at"])
            rows, ledger = nga.read_tables(root)
            receipt = json.loads(ledger[0]["raw_receipt_json"])
            self.assertEqual(
                nga.digest((root / receipt["raw_path"]).read_bytes()),
                receipt["raw_sha256"],
            )
            # Tampering must fail validation and preserve a visible read error in the UI.
            entry = json.loads(manifest)["files"]["warnings"]
            seed_text(root / entry["path"], "bad\n")
            with self.assertRaises(ValueError):
                nga.validate(root)

    def test_full_poll_overlap_and_conflict_preserve_deduplication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/nga_regions.json").write_text(json.dumps(CONFIG))
            cancelled = {
                **self.raw,
                "status": "CANCELED",
                "cancelledOn": "121200Z OCT 2026",
            }

            def fetch(url, params, **kwargs):
                data = {
                    "smaps": [self.raw] if params["status"] == "active" else [cancelled]
                }
                return SimpleNamespace(
                    content=json.dumps(data).encode(),
                    url=url + "?status=" + params["status"],
                    status_code=200,
                    headers={},
                    json=lambda: data,
                )

            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, fetch), 0)
            rows, ledger = nga.read_tables(root)
            self.assertEqual(len(ledger), 1)
            self.assertEqual(rows[0]["effective_status"], "cancelled")
            self.assertIn(
                "status=cancelled",
                json.loads(ledger[0]["raw_receipt_json"])["source_url"],
            )
            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, fetch), 0)
            self.assertEqual(len(nga.read_tables(root)[1]), 1)
            manifest = (root / "data/clean/nga/current.json").read_bytes()

            def conflict(url, params, **kwargs):
                data = {
                    "smaps": [self.raw, {**self.raw, "msgText": "Conflicting edition."}]
                    if params["status"] == "active"
                    else []
                }
                return SimpleNamespace(
                    content=json.dumps(data).encode(),
                    url=url,
                    status_code=200,
                    headers={},
                    json=lambda: data,
                )

            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, conflict), 1)
            self.assertEqual(
                (root / "data/clean/nga/current.json").read_bytes(), manifest
            )

    def test_retained_warning_reclassification_preserves_source_retrieval_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "data/raw/nga").mkdir(parents=True)
            content = json.dumps({"smaps": [self.raw]}).encode()
            path = "data/raw/nga/original.json"
            (root / path).write_bytes(content)
            receipt = {
                "raw_path": path,
                "raw_sha256": nga.digest(content),
                "source_url": nga.BASE,
                "retrieved_at": NOW,
            }
            old = {**self.row, "rule_version": "nga-v1"}
            ledger = nga.merge([], [old], NOW, receipt)
            upgraded = nga.reclassify_retained(
                root, ledger, CONFIG, None, set(), "2026-10-13T00:00:00Z"
            )
            self.assertEqual(len(upgraded), 2)
            self.assertEqual(upgraded[-1]["retrieved_at"], NOW)
            self.assertEqual(upgraded[-1]["normalized_at"], "2026-10-13T00:00:00Z")
            self.assertEqual(upgraded[-1]["revision_kind"], "normalization_update")
            self.assertEqual(json.loads(upgraded[-1]["raw_receipt_json"]), receipt)

    def test_changed_source_structured_coordinates_are_source_revisions(self):
        first = nga.normalize({**self.raw, "latitude": 26.0, "longitude": 56.0}, CONFIG)
        second = nga.normalize(
            {**self.raw, "latitude": 26.1, "longitude": 56.0}, CONFIG
        )
        ledger = nga.merge([], [first], NOW, {})
        ledger = nga.merge(ledger, [second], NOW, {})
        self.assertEqual(ledger[-1]["revision_kind"], "source_update")
        with self.assertRaisesRegex(ValueError, "Conflicting NGA revisions"):
            nga.merge([], [first, second], NOW, {})

    def good_fetch(self):
        raw = self.raw

        def fetch(url, params, **kwargs):
            data = {"smaps": [raw] if params["status"] == "active" else []}
            return SimpleNamespace(
                content=json.dumps(data).encode(),
                url=url + "?status=" + params["status"],
                status_code=200,
                headers={"Content-Type": "application/json"},
                json=lambda: data,
            )

        return fetch

    @staticmethod
    def http_error(status, text="", headers=None):
        response = SimpleNamespace(
            status_code=status,
            text=text,
            url=nga.BASE + "?status=active&output=json",
            headers=headers or {"Content-Type": "text/html"},
        )
        return requests.HTTPError(f"{status} Server Error", response=response)

    def test_transient_503_retries_with_bounded_jittered_backoff(self):
        calls = []
        waits = []
        fetch = self.good_fetch()

        def flaky(url, params, **kwargs):
            calls.append(kwargs)
            if len(calls) <= 2:
                raise self.http_error(503)
            return fetch(url, params, **kwargs)

        response = nga.fetch_snapshot(
            flaky,
            nga.BASE,
            {"status": "active", "output": "json"},
            sleep=waits.append,
            jitter=lambda a, b: b,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(calls), 3)
        self.assertTrue(
            all(c["retries"] == 1 for c in calls)
        )  # no nested retries in backend.common.http.get
        self.assertEqual(waits, [5 * 1.25, 15 * 1.25])

    def test_retry_after_is_honoured_and_attempts_are_bounded(self):
        waits = []
        calls = []

        def limited(url, params, **kwargs):
            calls.append(1)
            raise self.http_error(429, headers={"Retry-After": "7"})

        with self.assertRaises(nga.SourceUnavailable) as caught:
            nga.fetch_snapshot(
                limited, nga.BASE, {}, sleep=waits.append, jitter=lambda a, b: 0
            )
        self.assertEqual(len(calls), nga.MAX_ATTEMPTS)
        self.assertEqual(waits, [7, 7])
        self.assertEqual(caught.exception.failure["http_status"], 429)
        self.assertEqual(caught.exception.failure["retry_after"], "7")
        # A Retry-After beyond the cap ends the run at once; the scheduler's backoff takes over.
        waits.clear()
        calls.clear()

        def far(url, params, **kwargs):
            calls.append(1)
            raise self.http_error(503, headers={"Retry-After": "3600"})

        with self.assertRaises(nga.SourceUnavailable):
            nga.fetch_snapshot(far, nga.BASE, {}, sleep=waits.append)
        self.assertEqual((len(calls), waits), (1, []))
        # 404 is not transient.
        calls.clear()

        def missing(url, params, **kwargs):
            calls.append(1)
            raise self.http_error(404)

        with self.assertRaises(nga.SourceUnavailable):
            nga.fetch_snapshot(missing, nga.BASE, {}, sleep=waits.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            nga.retry_after_seconds(
                "Fri, 30 Oct 2026 06:00:30 GMT",
                nga.datetime(2026, 10, 30, 6, 0, tzinfo=nga.timezone.utc),
            ),
            30,
        )

    def test_failed_polls_preserve_history_and_record_exact_failure(self):
        maintenance = "<html><h1>MSI IS CURRENTLY UNDER MAINTENANCE</h1></html>"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/nga_regions.json").write_text(json.dumps(CONFIG))
            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, self.good_fetch()), 0)
            manifest = (root / "data/clean/nga/current.json").read_bytes()
            good = json.loads((root / "state/nga_health.json").read_text())
            calls = []

            def down(url, params, **kwargs):
                calls.append(1)
                raise self.http_error(
                    503,
                    maintenance,
                    {"Content-Type": "text/html", "Server": "AkamaiNetStorage"},
                )

            for attempt in (1, 2):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(
                        nga.run(
                            root,
                            down,
                            sleep=lambda s: self.fail(
                                "maintenance must not be retried"
                            ),
                        ),
                        1,
                    )
                health = json.loads((root / "state/nga_health.json").read_text())
                self.assertEqual(health["consecutive_failures"], attempt)
            self.assertEqual(
                len(calls), 2
            )  # one request per run during a maintenance outage
            # Confirmed maintenance holds the scheduler's next automatic attempt (3 h for a short streak).
            from backend.common.source_hold import read_hold

            hold = read_hold(root, "nga", health["last_attempt_at"])
            self.assertEqual(hold["kind"], "upstream_outage")
            self.assertEqual(
                hold["until"],
                (
                    datetime.fromisoformat(health["last_attempt_at"])
                    + timedelta(hours=3)
                ).isoformat(timespec="seconds"),
            )
            self.assertEqual(
                nga.hold_after_failure(root, {**health, "consecutive_failures": 93})[
                    "until"
                ],
                (
                    datetime.fromisoformat(health["last_attempt_at"])
                    + timedelta(hours=12)
                ).isoformat(timespec="seconds"),
            )
            # Observations and their provenance are untouched; no warning is added or cleared.
            self.assertEqual(
                (root / "data/clean/nga/current.json").read_bytes(), manifest
            )
            self.assertEqual(nga.validate(root), 1)
            self.assertEqual(health["poll_status"], "failed")
            self.assertEqual(health["freshness_status"], "stale")
            self.assertEqual(health["last_success_at"], good["last_success_at"])
            self.assertEqual(
                health["latest_observation_at"], good["latest_observation_at"]
            )
            self.assertEqual(health["last_failure"]["kind"], "source_maintenance")
            self.assertEqual(health["last_failure"]["http_status"], 503)
            self.assertEqual(health["last_failure"]["server"], "AkamaiNetStorage")
            self.assertIn("status=active", health["last_failure"]["url"])
            self.assertTrue(
                health["failing_since"]
                and health["failing_since"] <= health["last_attempt_at"]
            )
            # Recovery clears the failure state.
            with redirect_stdout(io.StringIO()):
                self.assertEqual(nga.run(root, self.good_fetch()), 0)
            health = json.loads((root / "state/nga_health.json").read_text())
            self.assertEqual(
                (health["poll_status"], health["freshness_status"]),
                ("ok", "current_snapshot"),
            )
            self.assertNotIn("last_failure", health)
            self.assertIsNone(read_hold(root, "nga", health["last_attempt_at"]))

    def test_sync_all_registration(self):
        from backend.collectors.monitoring.registry import SOURCE_PIPELINES

        pipeline = next(p for p in SOURCE_PIPELINES if p.source == "nga")
        self.assertEqual(pipeline.collect, "fast/collect_nga.py")
        self.assertEqual(pipeline.validate, "fast/validate_nga.py")


if __name__ == "__main__":
    unittest.main()
