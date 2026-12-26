"""Adversarial checks added during the spec audit, beyond the initial happy paths."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.markets.energy.adapters import datasets, Dataset
from backend.markets.energy.models import Series, Observation
from backend.markets.energy.publish import publish
from backend.markets.energy.store import Store, read_raw_archive
from backend.markets.energy.time import period
from backend.markets.energy.units import convert
from backend.markets.energy.sync import sync
from tests import energy_published as published


def fixture_series():
    return Series(
        "fixture",
        "one",
        "US",
        "oil",
        "crude",
        "production",
        "monthly",
        "kb/d",
        "Production",
    )


class EnergyReviewRegressions(unittest.TestCase):
    def test_hourly_periods_preserve_offset_and_round_trip(self):
        normalized = period("2025-01-01T00:00:00+05:30", "hourly")
        self.assertEqual(normalized, "2024-12-31T18:30:00+00:00")
        self.assertEqual(period(normalized, "hourly"), normalized)
        self.assertEqual(
            period("2025-01-01T05:30:00+05:30", "hourly"), "2025-01-01T00:00:00+00:00"
        )

    def test_daily_labels_do_not_silently_discard_timezone(self):
        with self.assertRaises(ValueError):
            period("2025-01-01T00:00:00-12:00", "daily")

    def test_conversion_overflow_is_rejected(self):
        with self.assertRaises(ValueError):
            convert(1e308, "mb", "bbl")

    def test_missing_eia_config_does_not_prevent_jodi_registration(self):
        with tempfile.TemporaryDirectory() as tmp:
            registered = datasets(Path(tmp))
            self.assertTrue(any(d.source == "JODI" for d in registered))
            failed = next(d for d in registered if d.source == "EIA")
            with self.assertRaises(FileNotFoundError):
                list(failed.loader(b"period,series,value,units\n"))

    def test_unknown_schema_is_rejected_without_writing_to_database(self):
        # The catalog lives in fundamentals.duckdb; a schema step the code does not know (a newer release's) is refused.
        import backend.storage as storage

        with tempfile.TemporaryDirectory() as tmp:
            Store(Path(tmp)).close()
            st = storage.for_root(tmp)
            with st.write("fundamentals") as con:
                con.execute(
                    "INSERT INTO _schema_migrations VALUES ('energy', 99, 'future', 'x', '2026-01-01')"
                )
            path = st.database("fundamentals").path
            storage.reset_cache()
            try:
                before = path.read_bytes()
                with self.assertRaises(storage.SchemaError):
                    Store(Path(tmp))
                self.assertEqual(path.read_bytes(), before)
            finally:
                storage.reset_cache()

    def test_corrupt_cached_blobs_are_repaired_from_verified_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / "input.csv"
            file.write_text("native source bytes")
            store = Store(root)
            try:
                load = lambda _: [
                    (fixture_series(), [Observation("2025-01", 1, 1, "KBD", {})])
                ]
                self.assertTrue(store.ingest("fixture", "input", load, file))
                publish(store)
                raw = (
                    root
                    / "data/energy/raw"
                    / f"{hashlib.sha256(file.read_bytes()).hexdigest()}.bin.gz"
                )
                raw.write_text("corrupt")
                self.assertTrue(store.ingest("fixture", "input", load, file))
                catalog = publish(store)
                self.assertEqual(
                    read_raw_archive(root, raw.relative_to(root)), file.read_bytes()
                )
                self.assertEqual(
                    published.history(root, catalog["series"][0])["points"][0]["value"],
                    1,
                )
            finally:
                store.close()

    def test_new_raw_archives_are_gzip_and_existing_plain_archives_are_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            load = lambda _: [
                (fixture_series(), [Observation("2025-01", 1, 1, "KBD", {})])
            ]
            old = root / "old.csv"
            old.write_text("archived before 2026-11-22")
            old_hash = hashlib.sha256(old.read_bytes()).hexdigest()
            plain = root / "data/energy/raw" / f"{old_hash}.bin"
            plain.parent.mkdir(parents=True)
            plain.write_bytes(old.read_bytes())
            new = root / "new.csv"
            new.write_text("native source bytes " * 1000)
            new_hash = hashlib.sha256(new.read_bytes()).hexdigest()
            store = Store(root)
            try:
                self.assertTrue(store.ingest("fixture", "input", load, old))
                self.assertTrue(store.ingest("fixture", "input", load, new))
                rows = dict(
                    store.db.execute(
                        "SELECT sha256,archive_path FROM raw_inputs"
                    ).fetchall()
                )
            finally:
                store.close()
            self.assertEqual(rows[old_hash], f"data/energy/raw/{old_hash}.bin")
            self.assertFalse((root / f"data/energy/raw/{old_hash}.bin.gz").exists())
            self.assertEqual(rows[new_hash], f"data/energy/raw/{new_hash}.bin.gz")
            self.assertFalse((root / f"data/energy/raw/{new_hash}.bin").exists())
            self.assertLess((root / rows[new_hash]).stat().st_size, new.stat().st_size)
            for sha, path in rows.items():
                content = read_raw_archive(root, path)
                self.assertEqual(hashlib.sha256(content).hexdigest(), sha)

    def test_failed_dependency_preserves_history_but_reports_failed_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "input.csv").write_text("bytes")
            dataset = Dataset(
                "fixture",
                "input",
                "input.csv",
                lambda _: [
                    (fixture_series(), [Observation("2025-01", 1, 1, "KBD", {})])
                ],
                dependencies=("existing/collect.py",),
            )
            with (
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
                patch("backend.markets.energy.sync.run_sources", return_value=[]),
                patch("builtins.print"),
            ):
                self.assertEqual(sync(root, only_sources={"fixture"}), [])
                self.assertTrue(
                    sync(
                        root,
                        only_sources={"fixture"},
                        failed_steps=["existing/collect.py"],
                    )
                )
            catalog = published.catalog(root)
            self.assertEqual(catalog["series"][0]["sync_status"], "error")
            self.assertEqual(catalog["series"][0]["summary"]["latest_value"], 1)

    def test_outer_timeout_allows_all_sources_their_individual_budgets(self):
        from backend.markets.energy.registry import (
            SourcePipeline,
            pipeline_timeout_seconds,
        )

        with patch(
            "backend.markets.energy.registry.SOURCE_PIPELINES",
            (
                SourcePipeline("one", "c.py", "v.py", 900),
                SourcePipeline("two", "c2.py", "v2.py", 3600),
            ),
        ):
            self.assertEqual(pipeline_timeout_seconds(), 1800 + 2 * 900 + 2 * 3600)
