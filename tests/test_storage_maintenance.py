import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.analytics.assessment.storage import Store, canonical, sha256
from scripts.maintenance import scratch_copies, storage_gc, storage_report


class GarbageCollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.root = Path(self.tmp.name)
        energy = root / "data/energy/objects"
        energy.mkdir(parents=True)
        old = time.time() - 72 * 3600

        def obj(value, age=old):
            content = canonical(value)
            sha = sha256(content)
            (energy / f"{sha}.json").write_bytes(content)
            os.utime(energy / f"{sha}.json", (age, age))
            return sha

        self.series = obj({"meta": {"id": "s"}, "points": []})
        self.frozen = obj({"meta": {"id": "f"}, "points": [1]})
        index_child = obj([{"commodity": "oil", "n": 1}])
        self.index = obj(
            {"groups": [{"file": f"objects/{index_child}.json", "sha256": index_child}]}
        )
        self.index_child = index_child
        self.garbage = obj([{"commodity": "oil", "n": 2}])
        self.recent = obj([{"commodity": "oil", "n": 3}], age=time.time())
        (root / "data/energy/current.json").write_text(
            json.dumps(
                dict(
                    series=[
                        dict(
                            id="s",
                            file=f"objects/{self.series}.json",
                            sha256=self.series,
                        )
                    ],
                    overview_index=dict(
                        file=f"objects/{self.index}.json", sha256=self.index
                    ),
                )
            )
        )
        output = root / "data/derived/oil_market"
        output.mkdir(parents=True)
        store = Store(root)
        manifest = store.put_value(
            dict(
                input_objects={
                    "f": dict(
                        directory="energy",
                        file=f"objects/{self.frozen}.json",
                        sha256=self.frozen,
                    )
                }
            )
        )
        snapshot = canonical(
            dict(
                assessment_id="a" * 64,
                input_manifest=dict(
                    directory="assessment",
                    file=f"objects/{manifest}.json",
                    sha256=manifest,
                ),
            )
        )
        (output / ("a" * 64 + ".json")).write_bytes(snapshot)
        store.put_bytes(snapshot)
        store.flush()
        (output / "history.json").write_text(
            json.dumps([dict(assessment_id="a" * 64, sha256=sha256(snapshot))])
        )
        (output / "objects").mkdir()
        (output / "objects" / f"{manifest}.json").write_bytes(store.get_bytes(manifest))

    def tearDown(self):
        self.tmp.cleanup()

    def test_report_only_plan_keeps_every_reference(self):
        report, candidates = storage_gc.plan(self.root, workers=1)
        names = {p.stem for p in candidates["energy_objects"]}
        self.assertEqual(names, {self.garbage})
        self.assertEqual(report["mode"], "report-only")
        self.assertEqual(
            report["classes"]["legacy_assessment"]["candidates"], 2
        )  # snapshot + manifest, both in the store
        self.assertTrue(all(p.exists() for c in candidates.values() for p in c))

    def test_apply_deletes_only_named_classes_and_logs(self):
        report, candidates = storage_gc.plan(
            self.root, workers=1, classes=("energy_objects",)
        )
        storage_gc.apply(
            self.root,
            report,
            candidates,
            ("energy_objects",),
            wait_for_assessments=False,
        )
        energy = self.root / "data/energy/objects"
        self.assertFalse((energy / f"{self.garbage}.json").exists())
        for kept in (
            self.series,
            self.frozen,
            self.index,
            self.index_child,
            self.recent,
        ):
            self.assertTrue((energy / f"{kept}.json").exists())
        self.assertTrue(any((self.root / "data/derived/oil_market").glob("*.json")))
        self.assertEqual(report["deleted"]["energy_objects"]["files"], 1)

    def test_worker_count_does_not_change_the_plan(self):
        one, _ = storage_gc.plan(self.root, workers=1, classes=("energy_objects",))
        two, candidates = storage_gc.plan(
            self.root, workers=2, classes=("energy_objects",)
        )
        self.assertEqual({p.stem for p in candidates["energy_objects"]}, {self.garbage})
        self.assertEqual(
            one["classes"]["energy_objects"], two["classes"]["energy_objects"]
        )

    def test_token_cache_replays_unchanged_files_and_rescans_changed_ones(self):
        cold, _ = storage_gc.plan(self.root, workers=1, classes=("energy_objects",))
        self.assertTrue((self.root / storage_gc.TOKEN_CACHE).exists())
        read = []
        real = storage_gc._scan_one
        with (
            unittest.mock.patch.object(storage_gc, "ProcessPoolExecutor", _InlinePool),
            unittest.mock.patch.object(
                storage_gc, "_scan_one", side_effect=lambda p: read.append(p) or real(p)
            ),
        ):
            warm, candidates = storage_gc.plan(
                self.root, workers=1, classes=("energy_objects",)
            )
            self.assertEqual(read, [])  # nothing changed: no file is read again
            self.assertEqual(
                cold["classes"]["energy_objects"], warm["classes"]["energy_objects"]
            )
            # A file that starts referencing the garbage object is re-read and now pins it.
            note = self.root / "state/note.json"
            note.parent.mkdir(exist_ok=True)
            note.write_text(json.dumps({"ref": self.garbage}))
            _, candidates = storage_gc.plan(
                self.root, workers=1, classes=("energy_objects",)
            )
            self.assertEqual(read, [str(note.resolve())])
            self.assertEqual(candidates["energy_objects"], [])
            note.write_text(
                '{"ref": null}  '
            )  # rewritten in place: new size/mtime -> re-read, unpinned
            _, candidates = storage_gc.plan(
                self.root, workers=1, classes=("energy_objects",)
            )
            self.assertEqual(
                {p.stem for p in candidates["energy_objects"]}, {self.garbage}
            )

    def test_token_cache_file_never_pins_objects(self):
        storage_gc.plan(self.root, workers=1, classes=("energy_objects",))
        cache = self.root / storage_gc.TOKEN_CACHE
        data = json.loads(cache.read_text())
        data["files"]["/elsewhere"] = [1, 1, 1, self.garbage]
        cache.write_text(json.dumps(data))
        _, candidates = storage_gc.plan(
            self.root, workers=1, classes=("energy_objects",)
        )
        self.assertEqual({p.stem for p in candidates["energy_objects"]}, {self.garbage})
        self.assertNotIn(
            self.garbage, cache.read_text()
        )  # only scanned files' entries are kept

    def test_assessment_store_is_scanned_incrementally_and_rebuilt_on_deletion(self):
        storage_gc.plan(self.root, workers=1, classes=("energy_objects",))
        store = Store(self.root)
        pin = store.put_value(
            {"input": {"file": f"objects/{self.garbage}.json", "sha256": self.garbage}}
        )
        store.flush()
        _, candidates = storage_gc.plan(
            self.root, workers=1, classes=("energy_objects",)
        )
        self.assertEqual(
            candidates["energy_objects"], []
        )  # the new database object pins it
        import backend.storage as storage

        with storage.for_root(self.root).write(
            "research"
        ) as con:  # that assessment object disappears
            con.execute("DELETE FROM assessment_store.objects WHERE sha256 = ?", [pin])
        _, candidates = storage_gc.plan(
            self.root, workers=1, classes=("energy_objects",)
        )
        self.assertEqual({p.stem for p in candidates["energy_objects"]}, {self.garbage})

    def test_token_cache_expires_weekly(self):
        storage_gc.plan(self.root, workers=1, classes=("energy_objects",))
        cache = self.root / storage_gc.TOKEN_CACHE
        data = json.loads(cache.read_text())
        data["created"] -= (storage_gc.CACHE_MAX_AGE_DAYS + 1) * 86400
        data["files"] = {
            k: v[:3] + [self.garbage] for k, v in data["files"].items()
        }  # stale entries would pin it
        cache.write_text(json.dumps(data))
        _, candidates = storage_gc.plan(
            self.root, workers=1, classes=("energy_objects",)
        )
        self.assertEqual({p.stem for p in candidates["energy_objects"]}, {self.garbage})
        self.assertGreater(json.loads(cache.read_text())["created"], data["created"])

    def test_storage_databases_are_never_touched(self):
        db = self.root / "data/db"
        db.mkdir(parents=True, exist_ok=True)
        files = {
            db / "x.duckdb": b"DUCK" + self.garbage.encode(),
            db / "x.duckdb.wal": b"wal" + self.garbage.encode(),
            db / "system.sqlite": b"SQLite format 3\x00",
            db / "system.sqlite-wal": b"w",
            self.root / "data/energy/objects/stray.duckdb": b"DUCK",
        }
        old = time.time() - 72 * 3600
        for path, content in files.items():
            path.write_bytes(content)
            os.utime(path, (old, old))
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files}
        report, candidates = storage_gc.plan(self.root, workers=1)
        # Database bytes are not scanned for references (the garbage token inside x.duckdb does not pin it) ...
        self.assertEqual({p.stem for p in candidates["energy_objects"]}, {self.garbage})
        listed = {str(p) for c in candidates.values() for p in c}
        self.assertFalse(
            any(
                "/data/db/" in p or p.endswith((".duckdb", ".duckdb.wal"))
                for p in listed
            )
        )
        # ... and even a candidate list that names them (a bug elsewhere) deletes nothing there.
        candidates["energy_objects"] += list(files)
        with unittest.mock.patch.object(
            storage_gc, "plan", return_value=(report, candidates)
        ):
            storage_gc.apply(
                self.root,
                report,
                candidates,
                ("energy_objects",),
                wait_for_assessments=False,
            )
        self.assertEqual(
            {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in files},
            before,
        )
        self.assertFalse(
            (self.root / f"data/energy/objects/{self.garbage}.json").exists()
        )
        self.assertTrue(
            storage_gc.is_protected(
                self.root / "data/db/anything.parquet",
                storage_gc.storage_protection(self.root),
            )
        )


class _InlinePool:
    """ProcessPoolExecutor stand-in so patched functions are visible to the scan."""

    def __init__(self, *_):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def map(self, fn, items, chunksize=1):
        return map(fn, items)


class ReportTests(unittest.TestCase):
    def test_growth_and_status(self):
        now = datetime(2026, 11, 8, tzinfo=timezone.utc)
        rows = [
            dict(
                measured_at=(now - timedelta(days=7)).isoformat(),
                data_bytes=str(100 * 10**9),
            ),
            dict(
                measured_at=(now - timedelta(days=1)).isoformat(),
                data_bytes=str(160 * 10**9),
            ),
        ]
        day, week = storage_report.growth(rows, now, 170 * 10**9)
        self.assertAlmostEqual(day / 1e9, 10)
        self.assertAlmostEqual(week / 1e9, 10)
        self.assertEqual(storage_report.classify(60e9, 6), "critical")
        self.assertEqual(storage_report.classify(60e9, 20), "warning")
        self.assertEqual(storage_report.classify(200e9, 100), "ok")
        self.assertEqual(storage_report.classify(10e9, None), "critical")

    def test_report_writes_history(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "data/energy/objects").mkdir(parents=True)
            (Path(root) / "data/energy/objects/x.json").write_text("{}")
            first = storage_report.report(root, scratch_root=Path(root) / "no-scratch")
            self.assertEqual(first["areas"]["energy_objects"]["files"], 1)
            storage_report.report(root, scratch_root=Path(root) / "no-scratch")
            self.assertEqual(
                len(
                    (Path(root) / "reports/storage/storage_history.csv")
                    .read_text()
                    .splitlines()
                ),
                3,
            )

    def test_storage_databases_are_an_area(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / "data/db"
            db.mkdir(parents=True)
            (db / "options.duckdb").write_bytes(b"x" * 1000)
            (db / "options.duckdb.wal").write_bytes(b"x" * 500)
            (db / "system.sqlite").write_bytes(b"x" * 100)
            (db / "system.sqlite-wal").write_bytes(b"x" * 10)
            result = storage_report.report(root, scratch_root=Path(root) / "no-scratch")
            areas = result["areas"]
            self.assertEqual(areas["db_options"]["bytes"], 1500)
            self.assertEqual(areas["db_options"]["path"], "data/db/options.duckdb")
            self.assertEqual(areas["db_system"]["bytes"], 110)
            self.assertEqual(areas["db_fundamentals"]["bytes"], 0)
            self.assertEqual(areas["storage_databases"]["bytes"], 1610)
            self.assertEqual(areas["storage_databases"]["path"], "data/db")
            self.assertTrue(areas["energy_catalog_db"]["legacy"])
            self.assertIn(
                "storage_databases_bytes",
                (Path(root) / "reports/storage/storage_history.csv").read_text(),
            )

    def test_free_space_decline_drives_a_conservative_forecast(self):
        now = datetime(2026, 11, 16, tzinfo=timezone.utc)
        rows = [
            dict(
                measured_at=(now - timedelta(days=7)).isoformat(),
                free_bytes=str(165 * 10**9),
                data_bytes="1",
            ),
            dict(
                measured_at=(now - timedelta(days=1)).isoformat(),
                free_bytes=str(57 * 10**9),
                data_bytes="1",
            ),
            dict(
                measured_at=(now - timedelta(days=8)).isoformat(),
                free_bytes="",
                data_bytes="1",
            ),
        ]
        day, week = storage_report.free_decline(rows[:2], now, 39 * 10**9)
        self.assertAlmostEqual(day / 1e9, 18)
        self.assertAlmostEqual(week / 1e9, 18)
        days, rate = storage_report.forecast(39e9, (6.6e9, None, 18e9, -1e9))
        self.assertAlmostEqual(rate, 18e9)
        self.assertAlmostEqual(days, 39 / 18)
        self.assertEqual(storage_report.forecast(39e9, (None, -2e9)), (None, None))
        self.assertEqual(storage_report.free_decline([rows[2]], now, 1), (None, None))

    def test_history_gains_new_columns_without_losing_old_rows(self):
        with tempfile.TemporaryDirectory() as root:
            history = Path(root) / "reports/storage/storage_history.csv"
            history.parent.mkdir(parents=True)
            history.write_text(
                "measured_at,status,free_bytes,data_bytes\n2026-11-15T02:30:00+00:00,ok,100,5\n"
            )
            (Path(root) / "data").mkdir()
            result = storage_report.report(
                root,
                now=datetime(2026, 11, 16, tzinfo=timezone.utc),
                scratch_root=Path(root) / "no-scratch",
            )
            lines = history.read_text().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertIn("outside_dashboard_bytes", lines[0])
            self.assertIn("scratch_copies_not_in_production_bytes", lines[0])
            self.assertTrue(lines[1].startswith("2026-11-15T02:30:00+00:00,ok,100,5"))
            self.assertEqual(
                result["volume"]["used"],
                result["volume"]["capacity"] - result["volume"]["free"],
            )
            self.assertEqual(
                result["outside_dashboard_bytes"],
                result["volume"]["used"] - result["data_allocated_bytes"],
            )
            self.assertIn("outside the dashboard", storage_report.summary(result))


class ScratchCopyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.prod = base / "prod"
        objects = self.prod / "data/energy/objects"
        objects.mkdir(parents=True)
        (objects / "same.json").write_bytes(b"x" * 5000)
        (objects / "rewritten.json").write_bytes(b"new")
        self.scratch = base / "tmp"
        session = self.scratch / "claude-501/-proj/sess-1/scratchpad"
        self.copy = session / "int"
        copied = self.copy / "data/energy/objects"
        copied.mkdir(parents=True)
        (self.copy / ".git").write_text("gitdir: x")
        (copied / "same.json").write_bytes(b"x" * 5000)
        stamp = os.stat(objects / "same.json").st_mtime
        os.utime(copied / "same.json", (stamp, stamp))
        (copied / "rewritten.json").write_bytes(b"old version" * 1000)
        (copied / "deleted.json").write_bytes(b"gc deleted" * 1000)
        (self.copy / "state").mkdir()
        (self.copy / "state/cache.json").write_bytes(b"{}")
        # A second copy of the same old version shares blocks: counted once in the total.
        twin = session / "bench/root/data/energy/objects"
        twin.mkdir(parents=True)
        for name in ("rewritten.json", "deleted.json"):
            (twin / name).write_bytes((copied / name).read_bytes())
            stamp = os.stat(copied / name).st_mtime
            os.utime(twin / name, (stamp, stamp))
        # Read-only symlinked inputs (the recommended setup) are not copies.
        linked = self.scratch / "claude-501/-proj/sess-2/scratchpad/sb/data"
        linked.mkdir(parents=True)
        (linked / "energy").symlink_to(self.prod / "data/energy")

    def tearDown(self):
        self.tmp.cleanup()

    def test_finds_real_copies_only(self):
        found = {
            p.relative_to(self.scratch).as_posix()
            for p in scratch_copies.find(self.scratch)
        }
        self.assertEqual(
            found,
            {
                "claude-501/-proj/sess-1/scratchpad/int",
                "claude-501/-proj/sess-1/scratchpad/bench/root",
            },
        )

    def test_measures_bytes_held_only_by_copies(self):
        seen = {}
        item = scratch_copies.measure(self.copy, self.prod, seen=seen)
        self.assertEqual(item["files"], 4)
        self.assertEqual(item["nominal_bytes"], 5000 + 11000 + 10000 + 2)
        held = sum(
            os.stat(self.copy / "data/energy/objects" / n).st_blocks * 512
            for n in ("rewritten.json", "deleted.json")
        )
        held += os.stat(self.copy / "state/cache.json").st_blocks * 512
        self.assertEqual(item["not_in_production_bytes"], held)
        self.assertFalse(item["truncated"])

    def test_scan_dedupes_and_alerts(self):
        with (
            unittest.mock.patch.object(scratch_copies, "ALERT_NOT_IN_PRODUCTION", 1),
            unittest.mock.patch.object(scratch_copies, "ALERT_ALLOCATED", 10**15),
        ):
            result = scratch_copies.scan(self.prod, self.scratch)
        self.assertEqual(len(result["copies"]), 2)
        per_copy = sum(c["not_in_production_bytes"] for c in result["copies"])
        self.assertLess(
            result["not_in_production_bytes"], per_copy
        )  # the twin's identical versions count once
        self.assertEqual(len(result["alerts"]), 2)
        self.assertTrue(all("pins production blocks" in a for a in result["alerts"]))
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "data").mkdir()
            with unittest.mock.patch.object(
                scratch_copies, "ALERT_NOT_IN_PRODUCTION", 1
            ):
                report = storage_report.report(root, scratch_root=self.scratch)
            self.assertIn(report["status"], ("warning", "critical"))
            self.assertTrue(report["alerts"])

    def test_copied_storage_databases_are_copies(self):
        storage_dir = Path(self.tmp.name) / "hdd"  # production's SR_STORAGE_DIR
        storage_dir.mkdir()
        (storage_dir / "options.duckdb").write_bytes(b"d" * 4000)
        copy = self.scratch / "claude-501/-proj/sess-3/scratchpad/dbcopy"
        (copy / "data/db").mkdir(parents=True)
        (copy / "data/db/options.duckdb").write_bytes(b"d" * 4000)
        stamp = os.stat(storage_dir / "options.duckdb").st_mtime
        os.utime(copy / "data/db/options.duckdb", (stamp, stamp))
        (copy / "data/db/options.duckdb.wal").write_bytes(
            b"w" * 3000
        )  # gone from production: pinned by the copy
        self.assertIn(copy, scratch_copies.find(self.scratch))
        item = scratch_copies.measure(copy, self.prod, storage_dir=storage_dir)
        self.assertEqual(item["files"], 2)
        self.assertEqual(
            item["not_in_production_bytes"],
            os.stat(copy / "data/db/options.duckdb.wal").st_blocks * 512,
        )
        # Without the mapping production/data/db is the counterpart, where nothing exists.
        self.assertEqual(
            scratch_copies.measure(copy, self.prod)["not_in_production_bytes"],
            item["allocated_bytes"],
        )

    def test_time_budget_marks_truncation(self):
        item = scratch_copies.measure(
            self.copy, self.prod, deadline=time.monotonic() - 1
        )
        self.assertTrue(item["truncated"])

    @unittest.skipUnless(sys.platform == "darwin", "APFS private size is macOS-only")
    def test_private_size_of_a_clone_is_zero(self):
        reader = scratch_copies._private_size_reader()
        original = Path(self.tmp.name) / "original.bin"
        original.write_bytes(os.urandom(1 << 20))
        self.assertGreaterEqual(reader(original), 1 << 20)
        clone = Path(self.tmp.name) / "clone.bin"
        subprocess.run(["cp", "-c", str(original), str(clone)], check=True)
        self.assertEqual(reader(clone), 0)


if __name__ == "__main__":
    unittest.main()


class AssessmentRunningTest(unittest.TestCase):
    def check(self, ps_output):
        from unittest import mock

        result = mock.Mock(stdout=ps_output)
        with mock.patch.object(storage_gc.subprocess, "run", return_value=result):
            return storage_gc.assessment_running()

    def test_scheduler_command_line_naming_the_stage_is_not_an_assessment(self):
        self.assertFalse(
            self.check(
                " 59623 /repo/.venv/bin/python /repo/sync_daily.py --stage=assessment/prepare.py --stage=energy/sync.py\n"
            )
        )

    def test_running_prepare_script_is_detected(self):
        self.assertTrue(
            self.check(" 101 /repo/.venv/bin/python /repo/assessment/prepare.py\n")
        )
        self.assertTrue(self.check(" 102 python3 assessment/prepare.py --force\n"))


class ScratchGuardTests(unittest.TestCase):
    def test_refuses_whole_trees_and_low_space(self):
        from scripts.maintenance import scratch_guard

        with tempfile.TemporaryDirectory() as tmp:
            prod = Path(tmp) / "prod"
            (prod / "data/energy/objects").mkdir(parents=True)
            (prod / "data/clean/eia").mkdir(parents=True)
            (prod / "data/clean/eia/a.json").write_bytes(b"x" * 1000)
            empty = Path(tmp) / "scratch"
            errors, warnings, details = scratch_guard.check(
                ["data/clean/eia"], production=prod, scratch_root=empty, free=200e9
            )
            self.assertEqual((errors, warnings), ([], []))
            self.assertEqual(details["planned_bytes"], 1000)
            errors, _, _ = scratch_guard.check(
                ["data/energy", "state", "data"],
                production=prod,
                scratch_root=empty,
                free=200e9,
            )
            self.assertEqual(len(errors), 3)
            external = Path(tmp) / "external"
            (prod / "data").rename(external)
            (prod / "data").symlink_to(external, target_is_directory=True)
            errors, _, details = scratch_guard.check(
                ["data/energy", external / "energy/objects"],
                production=prod,
                scratch_root=empty,
                free=200e9,
            )
            self.assertEqual(len(errors), 2)
            self.assertEqual(details["planned_bytes"], 0)
            errors, _, _ = scratch_guard.check(
                [],
                planned_bytes=int(160e9),
                production=prod,
                scratch_root=empty,
                free=200e9,
            )
            self.assertIn("free space after the copy", errors[0])
