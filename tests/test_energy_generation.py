"""Energy publication generations in fundamentals.duckdb (energy/generation.py) and their reader (energy/catalog.py)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.markets.energy import generation
from backend.markets.energy.catalog import (
    Catalog,
    IntegrityError,
    NotPublished,
    SeriesNotFound,
    reproduce,
)
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store


def series(source="Test", name="a", country="US", **kw):
    return Series(
        source,
        name,
        country,
        "oil",
        "crude",
        "production",
        "monthly",
        "kb/d",
        f"{source} {name}",
        **kw,
    )


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        (self.root / "input.json").write_bytes(b"input")
        self.catalog = Catalog(self.root)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def ingest(self, source, dataset, batches):
        (self.root / "input.json").write_bytes(
            repr(batches).encode()
        )  # a new input: never skipped as unchanged
        loader = lambda content: [
            (d, [Observation(p, v, v, "KBD", {}) for p, v in obs]) for d, obs in batches
        ]
        self.assertTrue(
            self.store.ingest(source, dataset, loader, self.root / "input.json")
        )

    def publish(self, **kw):
        return generation.publish(self.store, log=lambda *a: None, **kw)

    def ids(self, view):
        return {item["title"]: item["id"] for item in view.items()}

    def test_scoped_comtrade_flush_can_write_with_both_light_slots_occupied(self):
        source = "UN Comtrade"
        dataset = "US"
        definition = series(source, "trade", scope="national")
        self.ingest(source, dataset, [(definition, [("2026-01", 1.0)])])
        self.publish()
        self.ingest(source, dataset, [(definition, [("2026-01", 2.0)])])
        with (
            patch.object(generation, "BATCH_ROWS", 1),
            self.store.db.storage.light_slots.acquire(0),
        ):
            published = self.publish(sources={source})
        with self.catalog.at() as view:
            self.assertEqual(view.generation, published["generation"])
            self.assertEqual(view.items()[0]["summary"]["latest_value"], 2.0)

    # -- publication -------------------------------------------------------------------------------------------
    def test_publishes_without_any_file_and_reads_back_items_and_verified_histories(
        self,
    ):
        self.ingest(
            "Test",
            "ds",
            [
                (series(name="a"), [("2026-01", 1.0), ("2026-02", 2.0)]),
                (series(name="b", country="DE"), [("2026-01", 5.0)]),
            ],
        )
        summary = self.publish()
        self.assertEqual(
            (summary["derived"], summary["changed"], summary["files_written"]),
            (2, 2, 0),
        )
        self.assertFalse((self.root / "data/energy/objects").exists())
        self.assertFalse((self.root / "data/energy/current.json").exists())
        with self.catalog.at() as view:
            self.assertEqual(view.generation, summary["generation"])
            items = {i["title"]: i for i in view.items()}
            a = items["Test a"]
            self.assertEqual(
                (a["observations"], a["summary"]["latest_value"], a["sync_status"]),
                (2, 2.0, "ok"),
            )
            self.assertEqual(a["generation"], view.generation)
            payload, item = view.history(a["id"])
            self.assertEqual([p["value"] for p in payload["points"]], [1.0, 2.0])
            self.assertEqual(item["sha256"], a["sha256"])
            self.assertNotIn("quality", payload["meta"])
            self.assertEqual(
                {i["title"] for i in view.items("d.country = ?", ["DE"])}, {"Test b"}
            )
            with self.assertRaises(SeriesNotFound):
                view.history("missing")

    def test_no_generation_is_not_published_and_empty_catalog_publishes_empty(self):
        with self.assertRaises(NotPublished):
            with self.catalog.at():
                pass
        summary = self.publish()
        with self.catalog.at() as view:
            self.assertEqual((summary["derived"], view.items()), (0, []))

    def test_unchanged_republication_writes_no_rows_and_withdrawn_series_retire(self):
        self.ingest(
            "Test",
            "ds",
            [
                (series(name="a"), [("2026-01", 1.0)]),
                (series(name="b", country="DE"), [("2026-01", 2.0)]),
            ],
        )
        first = self.publish()
        second = self.publish()
        self.assertEqual((second["changed"], second["retired"]), (0, 0))
        self.ingest(
            "Test", "ds", [(series(name="a"), [("2026-01", 1.0)])]
        )  # b withdrawn
        third = self.publish()
        self.assertEqual(third["retired"], 1)
        with self.catalog.at() as view:
            self.assertEqual(set(self.ids(view)), {"Test a"})
        with self.catalog.at(
            first["generation"]
        ) as old:  # earlier generation unchanged
            self.assertEqual(set(self.ids(old)), {"Test a", "Test b"})

    def test_pinned_generation_reproduces_its_inputs_after_later_revisions(self):
        self.ingest(
            "Test", "ds", [(series(name="a"), [("2026-01", 1.0), ("2026-02", 2.0)])]
        )
        first = self.publish()
        with self.catalog.at(first["generation"]) as view:
            item = view.items()[0]
            reference = view.reference(item)
            before, _ = view.history(item["id"])
        self.ingest(
            "Test", "ds", [(series(name="a"), [("2026-01", 1.5), ("2026-03", 3.0)])]
        )  # revise, withdraw, add
        second = self.publish()
        self.assertGreater(second["generation"], first["generation"])
        self.assertEqual(reproduce(self.root, reference), before)
        with self.catalog.at(first["generation"]) as view:
            again, _ = view.history(item["id"])
        self.assertEqual(again, before)
        with self.catalog.at() as view:
            now, latest = view.history(item["id"])
        self.assertEqual(
            [(p["date"], p["value"]) for p in now["points"]],
            [("2026-01-01", 1.5), ("2026-03-01", 3.0)],
        )
        self.assertNotEqual(latest["sha256"], reference["sha256"])
        tampered = dict(reference, sha256="0" * 64)
        with self.assertRaises(IntegrityError):
            reproduce(self.root, tampered)

    def test_failed_publication_is_invisible_and_recovered_by_the_next(self):
        self.ingest("Test", "ds", [(series(name="a"), [("2026-01", 1.0)])])
        good = self.publish()
        self.ingest(
            "Test",
            "ds",
            [
                (series(name="a"), [("2026-01", 9.0)]),
                (series(name="c", country="DE"), [("2026-01", 3.0)]),
            ],
        )
        with patch.object(generation, "health_rows", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.publish()
        with (
            self.catalog.at() as view
        ):  # previous generation still current and complete
            self.assertEqual(view.generation, good["generation"])
            self.assertEqual(
                [i["summary"]["latest_value"] for i in view.items()], [1.0]
            )
        with self.store.db.read() as con:
            self.assertEqual(
                con.execute(
                    "SELECT status FROM energy_publications ORDER BY generation"
                ).fetchall()[-1][0],
                "failed",
            )
        recovered = self.publish()
        with self.catalog.at() as view:
            self.assertEqual(view.generation, recovered["generation"])
            self.assertEqual(
                sorted(i["summary"]["latest_value"] for i in view.items()), [3.0, 9.0]
            )
        with self.store.db.read() as con:
            orphans = con.execute(
                "SELECT count(*) FROM energy_series_derived d JOIN energy_publications p "
                "ON p.generation = d.generation WHERE p.status <> 'published'"
            ).fetchone()[0]
            self.assertEqual(orphans, 0)

    def test_building_generation_is_not_visible_to_readers(self):
        self.ingest("Test", "ds", [(series(name="a"), [("2026-01", 1.0)])])
        good = self.publish()
        self.ingest("Test", "ds", [(series(name="a"), [("2026-01", 2.0)])])
        seen = []

        def health(*args):
            with Catalog(
                self.root
            ).at() as view:  # rows are written; publication not yet switched
                seen.append(
                    (view.generation, view.items()[0]["summary"]["latest_value"])
                )
            return []

        with patch.object(generation, "health_rows", side_effect=health):
            new = self.publish()
        self.assertEqual(seen, [(good["generation"], 1.0)])
        with self.catalog.at() as view:
            self.assertEqual(
                (view.generation, view.items()[0]["summary"]["latest_value"]),
                (new["generation"], 2.0),
            )

    def test_catalog_change_during_publication_is_not_published(self):
        self.ingest("Test", "ds", [(series(name="a"), [("2026-01", 1.0)])])
        self.publish()

        def concurrent(*args):
            self.ingest("Test", "ds", [(series(name="a"), [("2026-01", 7.0)])])
            return []

        with patch.object(generation, "health_rows", side_effect=concurrent):
            with self.assertRaisesRegex(RuntimeError, "changed during publication"):
                self.publish()
        with self.catalog.at() as view:
            self.assertEqual(view.items()[0]["summary"]["latest_value"], 1.0)

    def test_scoped_publication_carries_other_sources_and_their_cutoffs(self):
        self.ingest("One", "ds", [(series("One", "a"), [("2026-01", 1.0)])])
        self.ingest("Two", "ds", [(series("Two", "b"), [("2026-01", 2.0)])])
        first = self.publish()
        self.ingest("Two", "ds", [(series("Two", "b"), [("2026-01", 2.5)])])
        self.ingest(
            "One", "ds", [(series("One", "a"), [("2026-01", 1.5)])]
        )  # not in the scope below
        second = self.publish(sources={"Two"})
        self.assertEqual(second["scope"], "sources")
        with self.catalog.at() as view:
            values = {i["source"]: i["summary"]["latest_value"] for i in view.items()}
            self.assertEqual(values, {"One": 1.0, "Two": 2.5})
            self.assertEqual(view.cutoffs["One"], first["revision_cutoff"])
            self.assertEqual(view.cutoffs["Two"], second["revision_cutoff"])
            one = next(i for i in view.items() if i["source"] == "One")
            payload, _ = view.history(
                one["id"]
            )  # read at One's cutoff: the later revision is not mixed in
            self.assertEqual(payload["points"][0]["value"], 1.0)

    def test_reports_read_the_published_generation_without_current_json(self):
        from backend.markets.energy.health_report import published_catalog
        from backend.markets.energy.quality_report import build as quality
        from scripts.maintenance.storage_gc import current_history_fingerprints

        self.assertIsNone(published_catalog(self.root))
        self.ingest(
            "Test",
            "ds",
            [
                (series(name="a"), [("2026-01", 1.0), ("2026-02", 2.0)]),
                (series(name="b", country="DE"), [("2026-01", 5.0)]),
            ],
        )
        summary = self.publish()
        publication = published_catalog(self.root)
        self.assertEqual(
            (publication["kind"], publication["generation"]),
            ("database", summary["generation"]),
        )
        self.assertEqual(len(publication["series"]), 2)
        self.assertEqual(publication["revision_watermark"], summary["revision_cutoff"])
        report = quality(self.root)
        self.assertEqual(
            (report["series"], report["generation"]), (2, summary["generation"])
        )
        self.assertEqual(quality(self.root, {"Other"})["series"], 0)
        with self.catalog.at() as view:
            self.assertEqual(
                current_history_fingerprints(self.root),
                {i["sha256"] for i in view.items()},
            )
        self.assertFalse((self.root / "data/energy/current.json").exists())

    def test_schema_revert_lets_code_from_before_the_migration_open_the_database(self):
        from scripts.maintenance.revert_energy_publication_schema import revert
        from backend.storage import migrations

        steps_for = migrations.steps_for

        def publication_steps(*args, **kwargs):
            return [
                step
                for step in steps_for(*args, **kwargs)
                if step.component != "energy" or step.version <= 2
            ]

        # A rollback of migration 0002 starts on the schema that shipped with it.
        registry = patch.object(migrations, "steps_for", side_effect=publication_steps)
        registry.start()
        self.addCleanup(registry.stop)
        self.root = self.root / "legacy"
        self.store.close()
        self.store = Store(self.root)
        self.catalog = Catalog(self.root)
        # Seed with the current writer, then restore the migration 0002 schema
        # before exercising the rollback.
        with self.store.write() as con:
            con.execute("ALTER TABLE sync_runs ADD COLUMN input_validated_at VARCHAR")
            con.execute("ALTER TABLE sync_runs ADD COLUMN input_acquired_at VARCHAR")
        self.ingest("Test", "ds", [(series(name="a"), [("2026-01", 1.0)])])
        with self.store.write() as con:
            con.execute("ALTER TABLE sync_runs DROP COLUMN input_validated_at")
            con.execute("ALTER TABLE sync_runs DROP COLUMN input_acquired_at")
        self.publish()
        self.assertEqual(
            revert(self.root)["generations"], {"published": 1}
        )  # report-only: nothing changed
        self.assertIsNotNone(self.catalog.latest())
        report = revert(self.root, apply=True)
        self.assertEqual((report["applied"], report["derived_rows"]), (True, 1))
        with self.store.db.read() as con:
            done = migrations.applied(con.con)
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables"
                ).fetchall()
            }
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1
            )
        self.assertNotIn(("energy", 2), done)
        self.assertIn(("energy", 1), done)
        self.assertFalse({"energy_publications", "energy_series_derived"} & tables)
        self.assertEqual(revert(self.root, apply=True)["applied"], False)

    def test_batched_histories_equal_single_reads_and_report_damage_per_series(self):
        self.ingest(
            "Test",
            "ds",
            [
                (series(name=n, country=c), [("2026-01", i), ("2026-02", i + 1)])
                for i, (n, c) in enumerate(
                    [("a", "US"), ("b", "DE"), ("c", "FR"), ("d", "GB")]
                )
            ],
        )
        self.publish()
        self.ingest(
            "Test",
            "ds",
            [
                (
                    series(name=n, country=c),
                    [("2026-01", 9), ("2026-02", 9)],
                )  # a later revision
                for n, c in [("a", "US"), ("b", "DE"), ("c", "FR"), ("d", "GB")]
            ],
        )
        with self.catalog.at(1) as view:
            ids = sorted(self.ids(view).values())
            batched = list(view.histories(ids + ["f" * 32], batch=3))
            self.assertEqual([b[0] for b in batched], ids + ["f" * 32])
            for sid, sha, payload, error in batched[:-1]:
                self.assertIsNone(error)
                self.assertEqual(
                    payload, view.history(sid)[0]
                )  # at generation 1's cutoff, not the revision
                self.assertEqual(sha, view.item(sid)["sha256"])
            self.assertIsInstance(batched[-1][3], SeriesNotFound)
            self.store.db.execute(
                "UPDATE observation_revisions SET value = 99 WHERE series_id = ?",
                [ids[1]],
            )
            damaged = {sid: error for sid, _, _, error in view.histories(ids)}
            self.assertIsInstance(damaged[ids[1]], IntegrityError)
            self.assertEqual(
                [sid for sid, e in damaged.items() if e is None],
                [ids[0], ids[2], ids[3]],
            )

    def test_a_batch_too_large_for_light_read_memory_is_split_not_failed(self):
        # 2026-12-08 resync: the first 200-series batch of a fresh catalog exceeded the 158 MiB light-read limit and
        # the assessment failed. A batch that runs out of memory is halved until it fits.
        import duckdb
        from backend.markets.energy import catalog as catalog_module

        self.ingest(
            "Test",
            "ds",
            [
                (series(name=n, country=c), [("2026-01", i)])
                for i, (n, c) in enumerate(zip("abcde", ("US", "DE", "FR", "GB", "JP")))
            ],
        )
        self.publish()
        real, calls = catalog_module.points_many, []

        def limited(con, group, cutoff, **kwargs):
            calls.append(len(group))
            if len(group) > 1:
                raise duckdb.OutOfMemoryException(
                    "Out of Memory Error: failed to pin block"
                )
            return real(con, group, cutoff, **kwargs)

        with (
            self.catalog.at() as view,
            patch.object(catalog_module, "points_many", limited),
        ):
            ids = sorted(self.ids(view).values())
            result = list(view.histories(ids, batch=5))
        self.assertEqual([r[0] for r in result], ids)
        self.assertTrue(
            all(error is None and payload for _, _, payload, error in result)
        )
        self.assertEqual(calls[0], 5)
        self.assertEqual(sum(1 for n in calls if n == 1), 5)

    def test_assessment_audit_reads_histories_in_batches(self):
        from datetime import date
        from backend.analytics.assessment import data
        from backend.analytics.assessment.audit import audit

        self.ingest(
            "Test",
            "ds",
            [
                (series(name=n, country=c), [("2026-01", 1.0), ("2026-02", 2.0)])
                for n, c in [("a", "US"), ("b", "DE"), ("c", "FR")]
            ],
        )
        self.publish()
        with patch.object(
            data, "energy_history", side_effect=AssertionError("per-series read")
        ):
            _, result = audit(self.root, date(2026, 3, 15), cache=False)
        self.assertEqual((result["audited_series"], result["audit_errors"]), (3, []))
        _, again = audit(
            self.root, date(2026, 3, 15), cache=False
        )  # the verified history cache serves the rest
        self.assertEqual(again["sources"], result["sources"])

    def test_reads_of_item_json_are_bounded_by_its_size(self):
        # Production: a light read connection has ~160 MiB; ranges sized as 64 bytes per row read all of item_json at
        # once (data-sources view: OutOfMemory on 2026-12-08). Every read of item_json is chunked by its length.
        self.ingest(
            "Test",
            "ds",
            [
                (series(name=n, country=c), [("2026-01", 1.0)])
                for n, c in [("a", "US"), ("b", "DE"), ("c", "FR"), ("d", "GB")]
            ],
        )
        self.publish()
        from backend.markets.energy import catalog as module

        with self.catalog.at(1) as view:
            shortest = self.store.db.execute(
                "SELECT min(length(item_json)) FROM energy_series_derived"
            ).fetchone()[0]
            view.source_summaries()  # warms the run and filter context
            reads, original = [], view.db.read

            def counted():
                reads.append(1)
                return original()

            with (
                patch.object(module, "CHUNK_BYTES", shortest + 64),
                patch.object(view.db, "read", counted),
            ):
                summaries = (
                    view.source_summaries()
                )  # one id index read, then one read per row
            self.assertEqual(len(reads), 1 + 4)
            self.assertEqual(summaries["Test"]["series_count"], 4)
            self.assertEqual(
                view.prepared_view("data-sources")["source_summaries"]["Test"][
                    "series_count"
                ],
                4,
            )

    def test_preferred_and_duplicate_flags_are_computed_at_read_time(self):
        history = [
            (f"2026-{m:02d}", float(m % 4)) for m in range(1, 8)
        ]  # long and varied enough to fingerprint
        self.ingest("One", "ds", [(series("One", "a", priority=1), history)])
        self.ingest("Two", "ds", [(series("Two", "a", priority=5), history)])
        self.publish()
        with self.catalog.at() as view:
            items = {i["source"]: i for i in view.items()}
        self.assertTrue(items["One"]["preferred"])
        self.assertFalse(items["Two"]["preferred"])
        self.assertEqual(items["One"]["quality"]["counts"].get("duplicate_series"), 1)

    def test_retained_fred_archive_is_never_the_preferred_series(self):
        history = [(f"2026-{m:02d}", float(m)) for m in range(1, 8)]
        self.ingest("FRED", "ds", [(series("FRED", "a", priority=100), history)])
        self.ingest(
            "Federal Reserve Board",
            "ds",
            [(series("Federal Reserve Board", "a", priority=100), history)],
        )
        self.publish()
        with self.catalog.at() as view:
            items = {i["source"]: i for i in view.items()}
        self.assertFalse(items["FRED"]["preferred"])
        self.assertTrue(items["Federal Reserve Board"]["preferred"])


class StaleTempTests(unittest.TestCase):
    def test_removes_dead_process_directories_and_keeps_live_ones(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            live = temp / f"energy_publish_{os.getpid()}_abc"
            dead = temp / "energy_publish_999999_abc"
            old = temp / "energy_publish_oldname"
            young = temp / "energy_publish_young"
            for path in (live, dead, old, young):
                path.mkdir()
                (path / "x.parquet").write_bytes(b"12345")
            past = time.time() - 7200
            os.utime(old, (past, past))
            with (
                patch.object(
                    generation, "_pid_alive", side_effect=lambda pid: pid == os.getpid()
                ),
                patch.object(generation, "_open_paths", return_value=set()),
            ):
                removed = generation.clean_stale_temp(temp, min_age=3600)
            self.assertEqual(
                sorted(Path(p).name for p, _ in removed), sorted([dead.name, old.name])
            )
            self.assertTrue(live.exists() and young.exists())

    def test_old_names_are_kept_while_open_or_without_lsof(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            old = temp / "energy_publish_oldname"
            old.mkdir()
            (old / "x.parquet").write_bytes(b"1")
            past = time.time() - 7200
            os.utime(old, (past, past))
            with patch.object(
                generation, "_open_paths", return_value={str(old / "x.parquet")}
            ):
                self.assertEqual(generation.clean_stale_temp(temp, min_age=3600), [])
            with patch.object(generation, "_open_paths", return_value=None):
                self.assertEqual(generation.clean_stale_temp(temp, min_age=3600), [])
            self.assertTrue(old.exists())


if __name__ == "__main__":
    unittest.main()


def test_entsog_batches_hold_publication_until_recovery(tmp_path, monkeypatch):
    import json

    import duckdb
    import pytest

    from backend.markets.energy import comtrade_ingest

    source = "ENTSOG"
    store = Store(tmp_path)
    catalog = Catalog(tmp_path)
    path = tmp_path / "input.json"

    def load(content):
        for name, value in json.loads(content).items():
            yield (
                series(source, name, country={"a": "US", "b": "DE", "c": "FR"}[name]),
                [Observation("2026-01", value, value, "KBD", {})],
            )

    monkeypatch.setattr(comtrade_ingest, "ENTSOG_DIFF_SERIES", 1)
    path.write_text('{"a": 1, "b": 2}')
    assert store.ingest(source, "flows", load, path)
    previous = generation.publish(store)["generation"]

    write_batch = comtrade_ingest._write_batch

    def interrupt(store, run, at, raw_hash, frame, inserts, withdrawals):
        if len(frame) > 1:
            raise duckdb.OutOfMemoryException("batch exceeded memory")
        write_batch(store, run, at, raw_hash, frame, inserts, withdrawals)
        raise RuntimeError("interrupted after committing a smaller batch")

    path.write_text('{"a": 3, "c": 4}')
    with monkeypatch.context() as patch:
        patch.setattr(comtrade_ingest, "_write_batch", interrupt)
        assert not store.ingest(source, "flows", load, path)
    with pytest.raises(ValueError, match="ENTSOG normalization incomplete"):
        generation.publish(store, sources={source})
    assert catalog.latest() == previous

    path.write_text('{"a": 5, "c": 4}')
    assert store.ingest(source, "flows", load, path)
    generation.publish(store, sources={source})
    with catalog.at() as view:
        assert {
            item["title"]: item["summary"]["latest_value"] for item in view.items()
        } == {
            "ENTSOG a": 5,
            "ENTSOG c": 4,
        }
    with catalog.at(previous) as view:
        assert {
            item["title"]: item["summary"]["latest_value"] for item in view.items()
        } == {
            "ENTSOG a": 1,
            "ENTSOG b": 2,
        }


def test_revision_gather_keeps_positions_across_arrow_input_batches():
    import pyarrow as pa

    from backend.markets.energy.comtrade_ingest import _revision_batches

    incoming = pa.Table.from_batches(
        [
            pa.record_batch({"series_ord": [0, 0], "metadata": ["a", "b"]}),
            pa.record_batch({"series_ord": [1, 1], "metadata": ["c", "d"]}),
        ]
    )
    changed = pa.table(
        {
            "idx": [3, 0, 2],
            "revision_id": [None, 7, 9],
            "is_insert": [True, False, False],
        }
    )
    assert [
        (frame.to_pydict(), inserts.to_pylist())
        for frame, inserts in _revision_batches(incoming, changed)
    ] == [
        ({"metadata": ["a"], "supersedes": [7]}, [False]),
        ({"metadata": ["c", "d"], "supersedes": [9, None]}, [False, True]),
    ]
