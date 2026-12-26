import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.markets.energy.models import Series, Observation
from backend.markets.energy.store import Store
from backend.markets.energy.pit import as_of, import_alfred, HistoricalAvailabilityError
from backend.common.snapshots import capture


class PointInTimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.series = Series(
            "FRED", "TEST", "US", "oil", "crude", "price", "daily", "USD/bbl", "Test"
        )
        self.path = self.root / "input.csv"
        self.path.write_text("original")
        self.ingest(10, "2026-01-05T12:00:00+00:00")

    def ingest(self, value, now):
        point = Observation("2026-01-01", value, value, "USD/bbl", {})
        with patch("backend.markets.energy.store.utc_now", return_value=now):
            self.assertTrue(
                self.store.ingest(
                    "FRED", "test", lambda _: [(self.series, [point])], self.path
                )
            )

    def payload(self, observations):
        return dict(
            realtime_start="1776-07-04",
            realtime_end="9999-12-31",
            output_type=1,
            units="lin",
            count=len(observations),
            observations=observations,
        )

    def row(self, value, start, end="9999-12-31"):
        return dict(
            date="2026-01-01", value=value, realtime_start=start, realtime_end=end
        )

    def archive(self, payload):
        receipt = capture(
            self.root,
            "fred",
            "alfred_TEST",
            json.dumps(payload).encode(),
            "https://api.stlouisfed.org/fred/series/observations",
            retrieved_at="2026-02-01T12:00:00Z",
        )
        return json.loads((self.root / receipt).read_text())

    def import_history(self):
        payload = self.payload(
            [self.row("10", "2026-01-03", "2026-01-09"), self.row("12", "2026-01-10")]
        )
        receipt = self.archive(payload)
        import_alfred(self.store, self.series.id, payload, receipt)
        with self.store.db:
            self.store.db.execute(
                "INSERT OR REPLACE INTO vintage_checks VALUES (?,?,?,?)",
                (self.series.id, "2026-02-01T12:00:00Z", "2026-02-01", "fixture"),
            )
        return payload, receipt

    def query(self, at, **kwargs):
        return as_of(
            self.store,
            self.series.id,
            ["2026-01-01"],
            at,
            allow_legacy_alfred=True,
            **kwargs,
        )[0]

    def test_before_publication_between_revisions_and_after_revision(self):
        self.import_history()
        for cutoff in (
            "2026-01-02T23:59:59Z",
            "2026-01-03T14:00:00Z",
            "2026-01-10T14:00:00Z",
        ):
            with self.assertRaises(HistoricalAvailabilityError):
                self.query(cutoff)
        self.assertEqual(self.query("2026-01-06T12:00:00Z")["value"], 10)
        revised = self.query("2026-01-12T12:00:00Z")
        self.assertEqual(revised["value"], 12)
        self.assertEqual(revised["availability_quality"], "verified_vintage_date")
        self.assertIsNone(revised["publication_date"])
        self.assertIsNone(revised["revision_date"])
        with self.assertRaises(HistoricalAvailabilityError):
            self.query("2026-02-02T12:00:00Z")

    def test_replay_preserves_original_units_for_each_vintage_metadata_era(self):
        self.import_history()
        payload = {
            "seriess": [
                {
                    "id": "TEST",
                    "realtime_start": "2026-01-03",
                    "realtime_end": "2026-01-09",
                    "units": "Index 2012=100",
                    "frequency": "Daily",
                    "seasonal_adjustment_short": "NSA",
                },
                {
                    "id": "TEST",
                    "realtime_start": "2026-01-10",
                    "realtime_end": "9999-12-31",
                    "units": "Index 2017=100",
                    "frequency": "Daily",
                    "seasonal_adjustment_short": "SA",
                },
            ]
        }
        receipt = capture(
            self.root,
            "fred",
            "alfred_metadata_TEST",
            json.dumps(payload).encode(),
            "https://api.stlouisfed.org/fred/series",
        )
        self.store.db.execute(
            "UPDATE vintage_checks SET detail=? WHERE series_id=?",
            (json.dumps({"series_metadata_receipt": receipt}), self.series.id),
        )
        original = self.query("2026-01-06T12:00:00Z")
        revised = self.query("2026-01-12T12:00:00Z")
        self.assertEqual(
            (original["value"], original["unit"], original["seasonal_adjustment"]),
            (10, "Index 2012=100", "NSA"),
        )
        self.assertEqual(
            (revised["value"], revised["unit"], revised["seasonal_adjustment"]),
            (12, "Index 2017=100", "SA"),
        )
        self.assertTrue(original["unit_verified"] and revised["unit_verified"])
        self.assertEqual(
            self.store.db.execute(
                "SELECT COUNT(*) FROM historical_vintages"
            ).fetchone()[0],
            2,
        )

    def test_first_seen_is_explicit_and_never_backdated(self):
        self.path.write_text("revised")
        self.ingest(20, "2026-01-10T12:00:00Z")
        with self.assertRaises(HistoricalAvailabilityError):
            self.query("2026-01-06T12:00:00Z")
        with self.assertRaises(HistoricalAvailabilityError):
            self.query("2026-01-04T12:00:00Z", allow_first_seen=True)
        original = self.query("2026-01-06T12:00:00Z", allow_first_seen=True)
        self.assertEqual(original["value"], 10)
        self.assertEqual(original["availability_quality"], "first_seen_only")
        self.assertEqual(
            self.query("2026-01-11T12:00:00Z", allow_first_seen=True)["value"], 20
        )
        # A -> B -> A must retain all transitions.
        self.path.write_text("original")
        self.ingest(10, "2026-01-12T12:00:00Z")
        self.ingest(10, "2026-01-13T12:00:00Z")
        self.assertEqual(
            self.store.db.execute(
                "SELECT COUNT(*) FROM observation_revisions"
            ).fetchone()[0],
            3,
        )

    def test_idempotent_immutable_vintages_null_and_zero(self):
        payload = self.payload(
            [self.row(".", "2026-01-03", "2026-01-09"), self.row("0", "2026-01-10")]
        )
        receipt = self.archive(payload)
        self.assertEqual(import_alfred(self.store, self.series.id, payload, receipt), 2)
        self.assertEqual(import_alfred(self.store, self.series.id, payload, receipt), 0)
        values = self.store.db.execute(
            "SELECT value FROM historical_vintages ORDER BY id"
        ).fetchall()
        self.assertEqual([r[0] for r in values], [None, 0])
        self.assertEqual(self.archive(payload), receipt)

    def test_reject_clipped_current_history_incomplete_and_nonfinite(self):
        for change in (
            dict(realtime_start="2026-01-10"),
            dict(count=9),
            dict(units="chg"),
        ):
            payload = dict(self.payload([self.row("1", "2026-01-03")]), **change)
            with self.assertRaises(ValueError):
                import_alfred(
                    self.store, self.series.id, payload, self.archive(payload)
                )
        payload = self.payload([self.row("NaN", "2026-01-03")])
        with self.assertRaises(ValueError):
            import_alfred(self.store, self.series.id, payload, self.archive(payload))
        self.assertEqual(
            self.store.db.execute(
                "SELECT COUNT(*) FROM historical_vintages"
            ).fetchone()[0],
            0,
        )

    def test_missing_period_and_naive_time_rejected(self):
        self.import_history()
        with self.assertRaises(HistoricalAvailabilityError):
            as_of(self.store, self.series.id, ["1900-01-01"], "2026-01-20T12:00:00Z")
        with self.assertRaises(ValueError):
            self.query("2026-01-20")

    def test_wrong_series_and_conflicting_versions_fail_atomically(self):
        payload = self.payload(
            [self.row("10", "2026-01-03"), self.row("12", "2026-01-03")]
        )
        receipt = self.archive(payload)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            import_alfred(self.store, self.series.id, payload, receipt)
        self.assertEqual(
            self.store.db.execute(
                "SELECT COUNT(*) FROM historical_vintages"
            ).fetchone()[0],
            0,
        )
        receipt["dataset"] = "alfred_OTHER"
        with self.assertRaisesRegex(ValueError, "different series"):
            import_alfred(self.store, self.series.id, payload, receipt)


if __name__ == "__main__":
    unittest.main()


class BoundedVintageImportTests(PointInTimeTests):
    """ALFRED imports commit in bounded batches (2026-12-07: one 417 s transaction for INDPRO's 40,668 rows)."""

    def history(self, count):
        rows = [
            dict(
                date=f"{1900 + i // 12:04d}-{i % 12 + 1:02d}-01",
                value=str(i),
                realtime_start="2020-01-01",
                realtime_end="9999-12-31",
            )
            for i in range(count)
        ]
        return self.payload(rows)

    def stored(self):
        return self.store.db.execute(
            "SELECT COUNT(*), COUNT(DISTINCT content_hash) FROM historical_vintages"
        ).fetchone()

    def test_large_history_commits_in_batches_and_is_idempotent(self):
        import backend.markets.energy.vintage_store as pit

        payload = self.history(2500)
        receipt = self.archive(payload)
        transactions = []
        original = self.store.db.write

        def counted(*args, **kwargs):
            transactions.append(kwargs.get("priority"))
            return original(*args, **kwargs)

        with (
            patch.object(pit, "VINTAGE_BATCH_ROWS", 1000),
            patch.object(self.store.db, "write", side_effect=counted),
        ):
            self.assertEqual(
                import_alfred(self.store, self.series.id, payload, receipt), 2500
            )
        self.assertEqual(transactions, ["bulk", "bulk", "bulk"])
        self.assertEqual(tuple(self.stored()), (2500, 2500))
        self.assertEqual(import_alfred(self.store, self.series.id, payload, receipt), 0)

    def test_crash_between_batches_resumes_without_duplicates(self):
        import backend.markets.energy.vintage_store as pit

        payload = self.history(2500)
        receipt = self.archive(payload)
        original, calls = pit._insert_vintages, []
        real_write = self.store.db.write

        def failing(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("killed mid-import")
            return real_write(*args, **kwargs)

        with (
            patch.object(pit, "VINTAGE_BATCH_ROWS", 1000),
            patch.object(self.store.db, "write", side_effect=failing),
        ):
            with self.assertRaises(RuntimeError):
                import_alfred(self.store, self.series.id, payload, receipt)
        self.assertEqual(
            tuple(self.stored()), (1000, 1000)
        )  # first batch committed, nothing of the second
        with patch.object(pit, "VINTAGE_BATCH_ROWS", 1000):
            self.assertEqual(
                import_alfred(self.store, self.series.id, payload, receipt), 1500
            )
        self.assertEqual(tuple(self.stored()), (2500, 2500))


class RecoveredHistoryTests(PointInTimeTests):
    """Revisions recovered from an earlier catalog (negative ids, maintenance/history_recovery/fam_catalog.py) are
    point-in-time history: never the current value, never part of a cutoff state, never re-classified as changes."""

    def recover(self, value, recorded_at, rid=-99_999_000, run=-999_000):
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO sync_runs (id, source, dataset, started_at, finished_at, input_sha256, status) "
                "VALUES (?, 'FRED', 'test', ?, ?, 'r', 'ok')",
                (run, recorded_at, recorded_at),
            )
            self.store.db.execute(
                """INSERT INTO observation_revisions (id, series_id, period, value, original_value,
                original_unit, conversion, metadata, recorded_at, content_hash, raw_sha256, run_id, is_deleted)
                VALUES (?, ?, '2026-01-01', ?, ?, 'USD/bbl', '{}', '{}', ?, 'h', 'r', ?, 0)""",
                (rid, self.series.id, value, value, recorded_at, run),
            )

    def test_recovered_revisions_are_history_only(self):
        from backend.markets.energy.catalog import points_rows
        from backend.analytics.market_signals.inputs import Catalog, classify_chain

        self.recover(7, "2025-12-20T12:00:00+00:00")
        # point in time: before this catalog's first capture the recovered value is the one known then
        self.assertEqual(
            self.query("2025-12-25T12:00:00Z", allow_first_seen=True)["value"], 7
        )
        self.assertEqual(
            self.query("2026-01-06T12:00:00Z", allow_first_seen=True)["value"], 10
        )
        with self.store.read():
            con = self.store.db
            head = con.execute("SELECT revision_id FROM observation_heads").fetchone()[
                0
            ]
            self.assertGreater(head, 0)
            self.assertEqual(
                [10], [r["value"] for r in points_rows(con, self.series.id, head)]
            )
            self.assertEqual(
                [], points_rows(con, self.series.id, head - 1)
            )  # cutoff before the first capture
        catalog = Catalog(self.root)
        self.addCleanup(catalog.close)
        kinds = [k for k, _, _ in classify_chain(catalog.chain(self.series.id))]
        self.assertEqual(["initial_load"], kinds)
