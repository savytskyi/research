import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from backend.markets.energy.health_report import (
    build_health_report,
    calendar_periods,
    event_outputs,
    json_array_rows,
    _latest_upstream,
)
import io
from backend.collectors.mysteel._sync import Fetcher as MysteelFetcher
from backend.collectors.gacc._sync import Fetcher as GaccFetcher
from backend.common.http import retain_html_evidence
from backend.storage.path_io import data_digest
from storage_seed import seed_text


class PipelineHealthTests(unittest.TestCase):
    def test_a_shared_collector_does_not_hide_a_later_fetch_by_another_one(self):
        items = [{"last_upstream_success_at": "2026-12-23T17:10:06+00:00"}]
        state = {"last_success": "2026-12-22T14:38:32+00:00", "components": [{}]}
        self.assertEqual(
            _latest_upstream("DESNZ", state, items, "ok"), "2026-12-23T17:10:06+00:00"
        )
        self.assertEqual(
            _latest_upstream("DESNZ", state, [], "ok"), "2026-12-22T14:38:32+00:00"
        )

    def test_calendar_periods_count_the_frequency_grid_inclusively(self):
        self.assertEqual(calendar_periods("2018-01-01", "2022-12-01", "monthly"), 60)
        self.assertEqual(calendar_periods("1965-01-01", "2025-01-01", "annual"), 61)
        self.assertEqual(calendar_periods("2026-01-02", "2026-01-30", "weekly"), 5)
        self.assertEqual(calendar_periods("2026-01-01", "2026-01-31", "daily"), 31)
        self.assertEqual(calendar_periods("2026-01-01", "2026-10-01", "quarterly"), 4)
        self.assertIsNone(calendar_periods(None, "2026-01-01", "monthly"))
        self.assertIsNone(calendar_periods("2026-02-01", "2026-01-01", "monthly"))

    def test_shared_collector_failure_does_not_mark_healthy_sibling_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state").mkdir()
            (root / "state/official_production.json").write_text(
                json.dumps(
                    dict(
                        files={
                            "statcan": dict(
                                source="Statistics Canada",
                                status="ok",
                                last_success="2026-10-12T01:00:00Z",
                            ),
                            "anp": dict(
                                source="ANP",
                                status="error",
                                detail="Upstream unavailable",
                            ),
                        }
                    )
                )
            )
            registry = {
                "Statistics Canada": {"official_production/sync.py"},
                "ANP": {"official_production/sync.py"},
            }
            with patch(
                "backend.markets.energy.health_report.inventory", return_value=registry
            ):
                report = build_health_report(
                    root,
                    dict(
                        started_at="2026-10-12T00:00:00Z",
                        steps={"official_production/sync.py": 1},
                    ),
                )
            providers = {p["provider"]: p for p in report["providers"]}
            self.assertEqual(
                providers["Statistics Canada"]["current_status"],
                "successful_upstream_collection",
            )
            self.assertEqual(providers["ANP"]["current_status"], "failed")

    def test_long_catalog_reader_does_not_block_dataset_commit(self):
        # DuckDB readers hold the database file, so a long reader (publication, quality audit) exports one consistent
        # snapshot in a short read and works from it; dataset commits proceed meanwhile.
        from backend.markets.energy.store import Store
        from backend.markets.energy.publication_snapshot import Snapshot
        from backend.markets.energy.models import Series, Observation

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root)
            path = root / "input.json"
            path.write_bytes(b"input")
            definition = Series(
                "test",
                "one",
                "US",
                "oil",
                "crude",
                "production",
                "monthly",
                "kb/d",
                "Production",
            )

            def loader(value):
                return lambda content: [
                    (definition, [Observation("2026-01", value, value, "KBD", {})])
                ]

            self.assertTrue(store.ingest("test", "one", loader(1), path))
            snapshot = Snapshot(store)
            try:
                reading = snapshot.series()
                _, rows, _ = next(reading)  # the reader is mid-way through its snapshot
                self.assertEqual([r["value"] for r in rows], [1])
                self.assertTrue(store.ingest("test", "one", loader(2), path))
                self.assertEqual(snapshot.marks["revision"], 1)
                self.assertEqual(
                    next(snapshot.series())[1][0]["value"], 1
                )  # still the snapshot's committed state
                reading.close()
            finally:
                snapshot.close()
                store.close()
            self.assertEqual(
                store.db.execute(
                    "SELECT COUNT(*) FROM observation_revisions"
                ).fetchone()[0],
                2,
            )

    def test_routine_status_publication_writes_health_and_reports_health_failure(self):
        from backend.orchestration import runner
        from backend.orchestration.run_status import (
            publish_provider_health,
            write_finished,
        )
        from backend.orchestration.tiers import FAST

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status_path = root / "sync_status.json"
            health_path = root / "provider_health.json"
            with (
                patch.object(runner, "ROOT", root),
                patch.dict(
                    "os.environ",
                    {
                        "SR_SYNC_STATUS_PATH": str(status_path),
                        "SR_PROVIDER_HEALTH_PATH": str(health_path),
                    },
                ),
                patch(
                    "backend.markets.energy.health_report.inventory", return_value={}
                ),
            ):

                def publish():
                    run = runner.TierRun(FAST)
                    run.started_at = "2026-10-12T00:00:00Z"
                    run.model_built = True
                    publish_provider_health(run, root, write_finished(run))

                publish()
                self.assertEqual(json.loads(health_path.read_text())["providers"], [])
                with (
                    patch(
                        "backend.markets.energy.health_report.write_health_report",
                        side_effect=ValueError("audit failure"),
                    ),
                    patch("builtins.print"),
                ):
                    publish()
                status = json.loads(status_path.read_text())
                self.assertEqual(
                    status["failed"],
                    [{"step": "reports/provider_health.json", "exit": 1}],
                )
                self.assertIn("audit failure", status["reporting_warnings"][0])
                self.assertEqual(json.loads(health_path.read_text())["providers"], [])

    def test_streamed_partition_rows_handle_boundaries_and_reject_invalid_tables(self):
        rows = [{"value": "港口", "nested": {"n": i}} for i in range(200)]
        self.assertEqual(
            list(
                json_array_rows(
                    io.StringIO(json.dumps(rows, ensure_ascii=False)), chunk_size=7
                )
            ),
            rows,
        )
        for invalid in (
            '[{"a":1},]',
            '[{"a":1}{"b":2}]',
            '[{"a":1}',
            "[,{}]",
            "[{}] junk",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                list(json_array_rows(io.StringIO(invalid), chunk_size=3))

    def test_corrupt_provider_health_does_not_hide_other_providers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "state").mkdir()
            (root / "state/copernicus_health.json").write_text("incomplete JSON")
            with patch(
                "backend.markets.energy.health_report.inventory",
                return_value={"copernicus": set(), "other": set()},
            ):
                providers = {
                    r["provider"]: r for r in build_health_report(root)["providers"]
                }
            self.assertEqual(set(providers), {"copernicus", "other"})
            self.assertEqual(providers["copernicus"]["current_status"], "failed")
            self.assertIn(
                "copernicus_health.json", providers["copernicus"]["error_reason"]
            )
            self.assertEqual(providers["other"]["current_status"], "unknown")

    def test_health_report_never_reads_publication_objects(self):
        # Collection status comes from the catalog database; publication objects are neither read nor hashed (the
        # report used to re-hash every data/energy/objects file, ~4.4 GB of HDD reads per runner cycle).
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = root / "data/energy"
            base.mkdir(parents=True)
            (base / "broken.json").write_bytes(b"corrupt")
            items = [
                dict(
                    source="broken",
                    id="x",
                    title="x",
                    dataset="test",
                    frequency="daily",
                    observations=1,
                    summary=None,
                    file="broken.json",
                    sha256="0" * 64,
                )
            ]
            (base / "current.json").write_text(json.dumps(dict(series=items)))
            with patch(
                "backend.markets.energy.health_report.inventory",
                return_value={"broken": set()},
            ):
                report = build_health_report(root)
            provider = report["providers"][0]
            self.assertNotEqual(provider["current_status"], "failed")
            self.assertEqual(
                provider["record_count"], 0
            )  # nothing stored in the catalog database
            # A leftover current.json is not a publication: generations in fundamentals.duckdb are (none here).
            self.assertFalse(report["publication"]["available"])
            self.assertEqual((base / "broken.json").read_bytes(), b"corrupt")

    def test_cached_success_is_not_this_runs_upstream_fetch_and_null_summary_is_unknown(
        self,
    ):
        from backend.markets.energy.store import Store
        from backend.markets.energy.models import Series, Observation

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Store(root)
            (root / "input.json").write_bytes(b"input")
            definition = Series(
                "Test",
                "a",
                "US",
                "oil",
                "crude",
                "production",
                "monthly",
                "kb/d",
                "Test",
                stale_after_days=120,
            )
            months = [f"{2020 + i // 12}-{i % 12 + 1:02d}" for i in range(80)]
            loader = lambda content: [
                (definition, [Observation(m, None, None, "KBD", {}) for m in months])
            ]
            self.assertTrue(
                store.ingest(
                    "Test",
                    "test",
                    loader,
                    root / "input.json",
                    upstream_success_at="2026-10-01T00:00:00+00:00",
                )
            )
            with patch(
                "backend.markets.energy.health_report.inventory",
                return_value={"Test": {"test/sync.py"}},
            ):
                report = build_health_report(
                    root,
                    dict(
                        started_at="2026-10-12T00:00:00+00:00",
                        steps={"test/sync.py": 0},
                    ),
                    now=datetime(2026, 10, 12, tzinfo=timezone.utc),
                )
                provider = report["providers"][0]
                self.assertEqual(provider["current_status"], "cached_fallback")
                self.assertEqual(provider["freshness_status"], "unknown")
                self.assertEqual(
                    provider["historical_coverage"]["completeness"], "incomplete"
                )  # 80 source nulls
                self.assertEqual(
                    provider["record_count"], 80
                )  # no publication exists: still counted
                self.assertEqual(provider["published_series"], 0)
                self.assertFalse(report["publication"]["available"])
                failed = build_health_report(root, dict(steps={"test/sync.py": 1}))[
                    "providers"
                ][0]
                self.assertEqual(failed["current_status"], "failed")
                self.assertEqual(failed["record_count"], 80)

    def test_event_checksums_and_query_dates_cannot_be_observation_dates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # A routed source: event tables are datasets (DuckDB); the manifest records data_digest.
            base = root / "data/clean/gdacs"
            base.mkdir(parents=True)
            path = base / "coverage.csv"
            seed_text(path, "date,queried_at\n2026-10-12,2026-10-12\n")
            manifest = dict(
                files={
                    "coverage": dict(
                        path=str(path.relative_to(root)), sha256=data_digest(path)
                    )
                }
            )
            (base / "current.json").write_text(json.dumps(manifest))
            self.assertIsNone(event_outputs(root, "gdacs")[0]["latest_observation"])
            seed_text(path, "date,queried_at\ncorrupt,\n")
            with self.assertRaisesRegex(ValueError, "checksum"):
                event_outputs(root, "gdacs")

    def test_nested_port_outputs_count_rows_without_dating_missing_observations(self):
        import gzip

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = root / "data/clean/portwatch_global/objects"
            base.mkdir(parents=True)
            content = gzip.compress(
                b"date,observed,portcalls\n2026-10-02,True,0\n2026-10-03,False,\n"
            )
            path = base / "port.csv.gz"
            path.write_bytes(content)
            manifest = dict(
                files={
                    "series": {
                        "ports": {
                            "example": dict(
                                path=str(path.relative_to(root)),
                                sha256=hashlib.sha256(content).hexdigest(),
                            )
                        }
                    }
                }
            )
            (base.parent / "current.json").write_text(json.dumps(manifest))
            table = event_outputs(root, "portwatch_global")[0]
            self.assertEqual(table["dataset"], "series/ports/example")
            self.assertEqual(table["record_count"], 2)
            self.assertEqual(table["latest_observation"], "2026-10-02")

    def test_html_cache_hits_never_advance_upstream_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = "https://example.org/archive"
            from backend.collectors.mysteel.parser import TITLE

            # A saved page (Mysteel only reuses caches that are markup carrying its inventory title).
            page = f"<html><a>{TITLE}</a> retained evidence</html>"
            (root / (hashlib.sha256(url.encode()).hexdigest() + ".html")).write_text(
                page
            )
            for cls in (MysteelFetcher, GaccFetcher):
                fetch = cls(root)
                with patch(
                    "backend.common.http.requests.get",
                    side_effect=AssertionError("must use cache"),
                ):
                    self.assertEqual(fetch(url, 6), page)
                self.assertEqual(fetch.upstream_fetches, 0)
                self.assertIsNone(fetch.last_upstream_success_at)

    def test_steo_unreceipted_cache_has_unknown_fetch_time(self):
        from backend.collectors.steo.sync import fetch_evidence

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            content = b"cached workbook evidence"
            sha = hashlib.sha256(content).hexdigest()
            (root / f"2026-08-{sha}.xlsx").write_bytes(content)
            with patch(
                "backend.collectors.steo.sync.get",
                side_effect=AssertionError("cache only"),
            ):
                payload, fetched_at, cached = fetch_evidence(
                    dict(vintage="2026-08", url="https://www.eia.gov/test.xlsx"),
                    root,
                    True,
                )
            self.assertEqual(payload, content)
            self.assertTrue(cached)
            self.assertIsNone(fetched_at)

    def test_html_revisions_are_retained_and_legacy_capture_has_no_invented_fetch_time(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            old = retain_html_evidence(root, "https://example.org/article", b"old")
            new = retain_html_evidence(
                root, "https://example.org/article", b"new", "2026-10-12T00:00:00+00:00"
            )
            self.assertEqual((root / f"payloads/{old}.html").read_bytes(), b"old")
            self.assertEqual((root / f"payloads/{new}.html").read_bytes(), b"new")
            receipts = [
                json.loads(p.read_text()) for p in (root / "receipts").glob("*.json")
            ]
            self.assertEqual(
                {r["upstream_fetched_at"] for r in receipts},
                {None, "2026-10-12T00:00:00+00:00"},
            )
            (root / f"payloads/{old}.html").write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum"):
                retain_html_evidence(root, "https://example.org/article", b"old")


if __name__ == "__main__":
    unittest.main()
