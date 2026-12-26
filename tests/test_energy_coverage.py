"""Source status from what fundamentals.duckdb stores, never from a publication (energy/coverage.py)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.markets.energy.coverage import catalog_coverage, CACHE
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store


def series(source="Test", name="a", **kw):
    return Series(
        source,
        name,
        "US",
        "oil",
        "crude",
        "production",
        "monthly",
        "kb/d",
        f"{source} {name}",
        **kw,
    )


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        (self.root / "input.json").write_bytes(b"input")

    def tearDown(self):
        self.tmp.cleanup()

    def ingest(self, source, dataset, batches, **kw):
        loader = lambda content: [
            (d, [Observation(p, v, v, "KBD", {}) for p, v in obs]) for d, obs in batches
        ]
        self.assertTrue(
            self.store.ingest(source, dataset, loader, self.root / "input.json", **kw)
        )

    def test_counts_and_coverage_without_any_publication(self):
        self.ingest(
            "Test",
            "ds",
            [
                (
                    series(name="a"),
                    [("2026-01", 1.0), ("2026-02", None), ("2026-03", 3.0)],
                ),
                (series(name="b"), [("2025-12", None)]),
            ],
            upstream_success_at="2026-04-01T00:00:00+00:00",
        )
        self.assertFalse((self.root / "data/energy/current.json").exists())
        result = catalog_coverage(self.root)
        rows = {r["title"]: r for r in result["series"]}
        a, b = rows["Test a"], rows["Test b"]
        self.assertEqual((a["observations"], a["numeric_observations"]), (3, 2))
        self.assertEqual(
            (a["first_period"], a["last_period"]), ("2026-01-01", "2026-03-01")
        )
        self.assertEqual(
            (a["first_value_period"], a["latest_value_date"]),
            ("2026-01-01", "2026-03-01"),
        )
        self.assertEqual(
            (b["observations"], b["numeric_observations"], b["latest_value_date"]),
            (1, 0, None),
        )
        self.assertEqual(a["sync_status"], "ok")
        self.assertEqual(a["last_upstream_success_at"], "2026-04-01T00:00:00+00:00")
        self.assertEqual(a["warning_counts"], {"missing_value": 1})
        self.assertEqual(result["watermarks"]["revision"], 4)

    def test_withdrawn_series_are_not_counted_and_a_later_failure_is_reported(self):
        self.ingest(
            "Test",
            "ds",
            [
                (series(name="a"), [("2026-01", 1.0)]),
                (series(name="b"), [("2026-01", 2.0)]),
            ],
        )
        self.ingest(
            "Test", "ds", [(series(name="a"), [("2026-01", 1.0), ("2026-02", 2.0)])]
        )  # b withdrawn
        self.store.record_failure("Test", "ds", "upstream down")
        rows = catalog_coverage(self.root)["series"]
        self.assertEqual([r["title"] for r in rows], ["Test a"])
        self.assertEqual(rows[0]["observations"], 2)
        self.assertEqual(rows[0]["sync_status"], "error")  # latest run of the dataset
        self.assertIsNotNone(
            rows[0]["last_success_at"]
        )  # but its data is still stored and counted

    def test_frozen_duplicates_and_disabled_sources_are_left_out(self):
        self.ingest(
            "FRED", "DCOILWTICO", [(series("FRED", "DCOILWTICO"), [("2026-01", 1.0)])]
        )
        self.ingest("FRED", "GDP", [(series("FRED", "GDP"), [("2026-01", 1.0)])])
        (self.root / "config").mkdir()
        (self.root / "config/fred_series.json").write_text(
            json.dumps({"DCOILWTICO": {"collect": False}, "GDP": {}})
        )
        self.assertEqual(
            [r["dataset"] for r in catalog_coverage(self.root)["series"]], ["GDP"]
        )

    def test_cached_by_catalog_watermarks(self):
        self.ingest("Test", "ds", [(series(), [("2026-01", 1.0)])])
        first = catalog_coverage(self.root)
        self.assertTrue((self.root / CACHE).exists())
        with patch(
            "backend.markets.energy.coverage._compute",
            side_effect=AssertionError("recomputed unchanged catalog"),
        ):
            self.assertEqual(catalog_coverage(self.root)["series"], first["series"])
        self.ingest("Test", "ds", [(series(), [("2026-01", 1.0), ("2026-02", 2.0)])])
        self.assertEqual(catalog_coverage(self.root)["series"][0]["observations"], 2)

    def test_a_busy_heavy_slot_serves_the_last_coverage_marked_stale(self):
        from backend.storage import LockTimeout

        self.ingest("Test", "ds", [(series(), [("2026-01", 1.0)])])
        first = catalog_coverage(self.root)
        self.ingest("Test", "ds", [(series(), [("2026-01", 1.0), ("2026-02", 2.0)])])
        with patch(
            "backend.markets.energy.coverage._compute",
            side_effect=LockTimeout("heavy slot busy"),
        ):
            stale = catalog_coverage(self.root)
            self.assertTrue(stale["stale"])
            self.assertEqual(stale["series"], first["series"])
            (self.root / CACHE).unlink()
            with self.assertRaises(
                LockTimeout
            ):  # nothing computed yet: the timeout is reported
                catalog_coverage(self.root)

    def test_source_status_is_not_no_data_when_the_catalog_stores_rows(self):
        from backend.markets.energy.health_report import build_health_report
        from backend.orchestration import source_status

        self.ingest("Test", "ds", [(series(), [("2026-01", 1.0), ("2026-02", 2.0)])])
        with patch(
            "backend.markets.energy.health_report.inventory",
            return_value={"Test": {"test/sync.py"}},
        ):
            report = build_health_report(self.root, dict(steps={"test/sync.py": 0}))
        provider = report["providers"][0]
        self.assertEqual(
            (
                provider["record_count"],
                provider["collected_series"],
                provider["published_series"],
            ),
            (2, 1, 0),
        )
        # Per-series detail stays in the catalog: the report keeps provider aggregates and a bounded gap sample.
        self.assertNotIn("series", provider)
        self.assertLessEqual(len(provider["missing_periods"]), 50)
        self.assertIn("missing_period_count", provider)
        path = self.root / "reports/provider_health.json"
        path.parent.mkdir()
        path.write_text(json.dumps(report))
        providers = source_status.provider_summary(path)["providers"]
        source = {"id": "test", "providers": ["Test"]}
        data = source_status.data_summary(source, providers)
        self.assertEqual((data["records"], data["published_series"]), (2, 0))
        decision = {"state": "current"}
        jobs = {"failure": None, "last_success": None}
        self.assertEqual(
            source_status.health_state(source, decision, data, None, jobs, False),
            "current",
        )
        empty = dict(data, records=0)
        self.assertEqual(
            source_status.health_state(source, decision, empty, None, jobs, False),
            "no_data",
        )
        self.assertEqual(
            source_status.health_state(source, decision, data, None, jobs, True),
            "running",
        )


class ArchiveChecksumTests(unittest.TestCase):
    def test_unchanged_archives_are_not_re_read_and_changes_are_detected(self):
        import hashlib, os
        from backend.markets.energy.health_report import ArchiveChecksums

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state").mkdir()
            path = root / "a.csv"
            path.write_bytes(b"one")
            self.assertEqual(
                ArchiveChecksums(root).sha256(path), hashlib.sha256(b"one").hexdigest()
            )
            cache = ArchiveChecksums(root)
            cache.sha256(path)
            cache.save()
            with patch(
                "hashlib.file_digest",
                side_effect=AssertionError("re-read an unchanged archive"),
            ):
                self.assertEqual(
                    ArchiveChecksums(root).sha256(path),
                    hashlib.sha256(b"one").hexdigest(),
                )
            path.write_bytes(b"two!")  # replaced: size and mtime change
            self.assertEqual(
                ArchiveChecksums(root).sha256(path), hashlib.sha256(b"two!").hexdigest()
            )
            stale = ArchiveChecksums(root)
            stale.sha256(path)
            stale.entries[str(path)]["verified_at"] -= ArchiveChecksums.MAX_AGE + 1
            stale.save()
            info = path.stat()
            path.write_bytes(b"bad!")  # damaged in place, same size; stat forced back
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
            self.assertEqual(
                ArchiveChecksums(root).sha256(path), hashlib.sha256(b"bad!").hexdigest()
            )  # daily re-hash


if __name__ == "__main__":
    unittest.main()
