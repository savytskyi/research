"""Incremental petroleum-trade assessment input: exact equality with the full path, and no stale reuse."""

import gzip
import hashlib
import inspect
import json
import os
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from backend.analytics.assessment import trade_cache
from backend.analytics.assessment.context import store
from backend.analytics.assessment.storage import canonical
from backend.analytics.assessment.trade import prepare_trade
from backend.analytics.assessment.trade_cache import TradeCache

AS_OF = date(2026, 11, 16)


def slice_rows(seed, months=30, partners=("SA", "IQ", "US", "NO")):
    rows = []
    for m in range(months):
        y, mo = divmod(2024 * 12 + m, 12)
        period = f"{y}-{mo + 1:02d}"
        values = [
            float((seed * 31 + m * 7 + i * 13) % 997 + 1) for i in range(len(partners))
        ]
        total = sum(values)
        rows.append(
            dict(
                period=period,
                partner="WORLD",
                partner_kind="total",
                value=total,
                hhi_lower_bound=0.3 + seed / 1000,
                identified_coverage_pct=99.5,
                lineage=["x" * 64],
                inputs=[dict(code="270900", measure="m")],
                fetched_at="2026-11-01",
            )
        )
        for p, v in zip(partners, values):
            rows.append(
                dict(
                    period=period,
                    partner=p,
                    partner_name=p + " name",
                    partner_kind="country",
                    value=v,
                    share_pct=100 * v / total,
                    share_change_pp=None,
                    partner_basis="origin",
                    reexports=None,
                    partner_iso2=p,
                    lineage=["y" * 64],
                    raw_response_sha256=["z" * 64],
                )
            )
    return rows


class Fixture:
    def __init__(self, n=6):
        self.root = Path(tempfile.mkdtemp())
        self.dir = self.root / "data/derived/petroleum_trade"
        (self.dir / "slices").mkdir(parents=True)
        self.entries = []
        for i in range(n):
            self.add(i, slice_rows(i), unit=("kt", "USD", "tonnes")[i % 3])
        self.publish()

    def write_slice(self, slice_id, rows, unit):
        meta = dict(
            source="Comext",
            reporter=f"R{slice_id}",
            product="crude",
            flow="imports",
            district="national",
            measure="m",
            unit=unit,
        )
        content = json.dumps(
            dict(schema_version=1, meta=meta, rows=rows),
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        digest = hashlib.sha256(content).hexdigest()
        file = f"slices/{slice_id:020d}-{digest[:20]}.json"
        (self.dir / file).write_bytes(content)
        return dict(
            id=f"{slice_id:020d}",
            **meta,
            district_name="National",
            file=file,
            sha256=digest,
        )

    def add(self, slice_id, rows, unit="kt"):
        self.entries.append(self.write_slice(slice_id, rows, unit))

    def replace(self, position, rows, unit=None):
        old = self.entries[position]
        self.entries[position] = self.write_slice(
            int(old["id"]), rows, unit or old["unit"]
        )

    def publish(self):
        (self.dir / "index.json").write_text(
            json.dumps(dict(schema_version=1, slices=self.entries))
        )

    def full(self, as_of=AS_OF):
        hashes, objects = {}, {}
        result = prepare_trade(self.root, as_of, hashes, objects, cache=False)
        return canonical(dict(result, hashes=hashes, objects=objects))

    def incremental(self, as_of=AS_OF, **kwargs):
        cache = TradeCache(self.root, self.dir, store=store(self.root), **kwargs)
        hashes, objects = {}, {}
        result = prepare_trade(self.root, as_of, hashes, objects, cache=cache)
        return canonical(dict(result, hashes=hashes, objects=objects)), cache

    def index(self):
        return json.loads(
            gzip.decompress(
                (self.root / "state/oil_market_trade_cache/index.json.gz").read_bytes()
            )
        )

    def close(self):
        for path in self.root.rglob("*"):
            try:
                path.chmod(0o700 if path.is_dir() else 0o600)
            except OSError:
                pass
        shutil.rmtree(self.root, ignore_errors=True)


class TradeCacheTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        quiet = mock.patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def assertSame(self, as_of=AS_OF, **kwargs):
        # Incremental first: the full path re-freezes inputs and would mask a missing object.
        incremental, cache = self.f.incremental(as_of, **kwargs)
        full = self.f.full(as_of)
        self.assertEqual(incremental, full)
        return cache

    def test_empty_then_warm_cache_identical(self):
        cold = self.assertSame()
        self.assertEqual((cold.counts["reused"], cold.counts["recorded"]), (0, 6))
        warm = self.assertSame()
        self.assertEqual((warm.counts["reused"], warm.counts["recorded"]), (6, 0))
        self.assertEqual(json.loads(self.f.full())["errors"], [])

    def test_changed_added_deleted_replaced_and_corrected_slices(self):
        self.assertSame()
        rows = slice_rows(1)
        rows[3]["value"] += 1.0  # corrected historical observation
        self.f.replace(1, rows)
        self.f.replace(2, slice_rows(42))
        self.f.replace(4, slice_rows(4, months=31))  # newly published month
        self.f.add(99, slice_rows(99))
        del self.f.entries[0]
        self.f.publish()
        cache = self.assertSame()
        self.assertEqual((cache.counts["reused"], cache.counts["recorded"]), (2, 4))
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 6)
        self.assertEqual(
            len(self.f.index()["entries"]), 6
        )  # deleted slice's entry pruned

    def test_unchanged_cache_across_cutoffs(self):
        self.assertSame(date(2026, 6, 20))
        for as_of in (date(2025, 3, 1), date(2026, 1, 31), AS_OF, date(2027, 2, 1)):
            cache = self.assertSame(as_of)
            self.assertEqual(cache.counts["reused"], 6)

    def test_index_metadata_change_uses_live_metadata(self):
        self.assertSame()
        self.f.entries[1]["unit"] = "USD"
        self.f.entries[2]["reporter"] = "Renamed"
        self.f.publish()
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 6)

    def test_file_changed_without_index_update_is_rejected(self):
        self.assertSame()
        path = self.f.dir / self.f.entries[3]["file"]
        content = path.read_bytes().replace(b'"value":', b'"value": ', 1)
        path.write_bytes(content)
        full = json.loads(self.f.full())
        self.assertEqual(
            full["errors"],
            [
                dict(
                    id="trade/" + self.f.entries[3]["id"],
                    error="Input checksum mismatch",
                )
            ],
        )
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 5)

    def test_same_size_atomic_replacement_is_not_reused(self):
        self.assertSame()
        path = self.f.dir / self.f.entries[2]["file"]
        original = path.read_bytes()
        changed = original.replace(b'"value":1', b'"value":2', 1)
        self.assertEqual(len(changed), len(original))
        self.assertNotEqual(changed, original)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(changed)
        os.utime(
            tmp, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns)
        )  # even with the old mtime
        os.replace(tmp, path)
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 5)
        self.assertEqual(
            json.loads(self.f.full())["errors"][0]["error"], "Input checksum mismatch"
        )

    def test_manifest_sha_change_without_new_file_is_detected(self):
        self.assertSame()
        self.f.entries[1]["sha256"] = (
            "f" * 64
        )  # index disagrees with the content-addressed name and bytes
        self.f.publish()
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 5)
        self.assertEqual(
            json.loads(self.f.full())["errors"][0]["error"], "Input checksum mismatch"
        )

    def test_manifest_pointing_to_another_existing_file(self):
        self.assertSame()
        self.f.entries[0] = dict(
            self.f.entries[0],
            file=self.f.entries[1]["file"],
            sha256=self.f.entries[1]["sha256"],
        )
        self.f.publish()
        cache = (
            self.assertSame()
        )  # reuses slice 1's verified content under slice 0's live metadata
        self.assertEqual(json.loads(self.f.full())["errors"], [])

    def test_missing_source_file_matches_full_error(self):
        self.assertSame()
        (self.f.dir / self.f.entries[2]["file"]).unlink()
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 5)
        self.assertIn("No such file", json.loads(self.f.full())["errors"][0]["error"])

    def test_rotating_reverification_detects_forged_identity_and_distrusts_cache(self):
        self.assertSame()
        # Simulate a modification the identity check cannot see: content changes, the recorded identity is
        # rewritten to match, and the slice's last verification is old enough to be re-verified.
        path = self.f.dir / self.f.entries[0]["file"]
        path.write_bytes(path.read_bytes().replace(b'"value":', b'"value": ', 1))
        index = self.f.index()
        for file, e in index["entries"].items():
            e["verified_on"] = (
                "2026-01-01" if file == self.f.entries[0]["file"] else AS_OF.isoformat()
            )
        index["entries"][self.f.entries[0]["file"]]["identity"] = trade_cache.identity(
            os.stat(path)
        )
        (self.f.root / "state/oil_market_trade_cache/index.json.gz").write_bytes(
            gzip.compress(canonical(index))
        )
        cache = self.assertSame(today=AS_OF)
        self.assertEqual(cache.suspicious, self.f.entries[0]["file"])
        self.assertEqual(
            cache.counts["reused"], 0
        )  # every later slice took the full path
        self.assertEqual(
            self.f.index()["entries"], {}
        )  # the cache index is discarded, not merged

    def test_reverification_budget_and_age(self):
        self.assertSame()
        index = self.f.index()
        for e in index["entries"].values():
            e["verified_on"] = "2026-01-01"
        (self.f.root / "state/oil_market_trade_cache/index.json.gz").write_bytes(
            gzip.compress(canonical(index))
        )
        size = max(e["identity"][1] for e in index["entries"].values())
        with mock.patch.object(trade_cache, "VERIFY_BUDGET_BYTES", 2 * size):
            cache = self.assertSame(today=AS_OF)
        self.assertEqual(
            (cache.counts["reverified"], cache.counts["reused"], cache.overdue),
            (2, 4, 4),
        )
        self.assertEqual(
            sum(
                e["verified_on"] == AS_OF.isoformat()
                for e in self.f.index()["entries"].values()
            ),
            2,
        )

    def test_code_change_invalidates(self):
        self.assertSame()
        with mock.patch.object(trade_cache, "fingerprint", return_value="0" * 64):
            cache = self.assertSame()
        self.assertEqual((cache.counts["reused"], cache.counts["recorded"]), (0, 6))

    def test_fingerprint_follows_the_evaluated_fields_and_functions(self):
        before = trade_cache.fingerprint()
        with mock.patch.object(trade_cache, "ROW_FIELDS", ("period",)):
            self.assertNotEqual(trade_cache.fingerprint(), before)
        source = trade_cache.TRADE.read_text(encoding="utf-8")
        edited = self.f.root / "trade.py"
        for name, invalidates in (
            ("total_points", True),
            ("evaluate", True),
            # The loop that decides which slices to read does not change what an entry holds.
            ("prepare_trade", False),
        ):
            function = trade_cache.trade_source(name)
            edited.write_text(source.replace(function, function + "    pass\n"))
            with mock.patch.object(trade_cache, "TRADE", edited):
                self.assertEqual(trade_cache.fingerprint() != before, invalidates)

    def test_trade_source_is_the_text_of_the_loaded_function(self):
        from backend.analytics.assessment import trade

        for name in ("total_points", "evaluate"):
            self.assertEqual(
                trade_cache.trade_source(name), inspect.getsource(getattr(trade, name))
            )

    def test_methodology_version_is_part_of_fingerprint(self):
        before = trade_cache.fingerprint()
        with mock.patch(
            "backend.analytics.assessment.calculations.VERSION", "oil-evidence-test"
        ):
            self.assertNotEqual(trade_cache.fingerprint(), before)

    def test_corrupted_entry_and_index(self):
        self.assertSame()
        entries = self.f.index()["entries"]
        first = (
            self.f.root
            / "state/oil_market_trade_cache"
            / entries[self.f.entries[0]["file"]]["cache_file"]
        )
        first.write_bytes(gzip.compress(b'{"rows":[]}'))
        second = (
            self.f.root
            / "state/oil_market_trade_cache"
            / entries[self.f.entries[1]["file"]]["cache_file"]
        )
        second.write_bytes(second.read_bytes()[:20])  # truncated (interrupted) write
        cache = self.assertSame()
        self.assertEqual((cache.counts["reused"], cache.counts["cache_errors"]), (4, 2))
        (self.f.root / "state/oil_market_trade_cache/index.json.gz").write_bytes(
            b"\x1f\x8bgarbage"
        )
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 0)

    def test_missing_frozen_object_takes_full_path(self):
        self.assertSame()
        frozen = self.f.index()["entries"][self.f.entries[0]["file"]]["frozen"]
        import backend.storage as storage
        from backend.analytics.assessment import storage as module

        store(
            self.f.root
        ).flush()  # the earlier run's frozen slices, committed (a publication would)
        with storage.for_root(self.f.root).write("research") as con:
            con.execute(
                "DELETE FROM assessment_store.objects WHERE sha256 = ?", [frozen]
            )
        module._shared.clear()
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 5)
        self.assertTrue(store(self.f.root).has(frozen))

    def test_interrupted_run_keeps_progress_and_retry_matches(self):
        from backend.analytics.assessment import trade

        real = trade.evaluate
        calls = []

        def failing(entry, *args):
            calls.append(entry["id"])
            if len(calls) == 7:  # 4th slice (cold path evaluates each slice twice)
                raise KeyboardInterrupt("timeout")
            return real(entry, *args)

        # The interruption is simulated in ``evaluate``, whose code is part of the fingerprint.
        version = trade_cache.fingerprint()
        with (
            mock.patch.object(trade_cache, "FLUSH_SECONDS", -1),
            mock.patch.object(trade_cache, "fingerprint", return_value=version),
            mock.patch.object(trade, "evaluate", failing),
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.f.incremental()
        self.assertEqual(len(self.f.index()["entries"]), 3)
        cache = self.assertSame()
        self.assertEqual((cache.counts["reused"], cache.counts["recorded"]), (3, 3))

    def test_concurrent_flushes_merge(self):
        a = TradeCache(self.f.root, self.f.dir, store=store(self.f.root))
        b = TradeCache(self.f.root, self.f.dir, store=store(self.f.root))
        hashes, objects = {}, {}
        prepare_trade(
            self.f.root, AS_OF, hashes, objects, cache=a
        )  # b started before a finished
        some = next(iter(self.f.index()["entries"].values()))
        b.recorded = {"slices/other.json": dict(some)}
        b.flush()
        entries = self.f.index()["entries"]
        self.assertEqual(
            len(entries), 7
        )  # merged under the lock: b did not overwrite a's entries
        self.assertIn("slices/other.json", entries)
        cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 6)

    def test_unwritable_cache_never_fails_assessment(self):
        with mock.patch.object(
            trade_cache,
            "atomic_write_bytes",
            side_effect=PermissionError("read-only cache"),
        ):
            cache = self.assertSame()
        self.assertEqual(cache.counts["reused"], 0)
        self.assertEqual(cache.write_error, "read-only cache")

    def test_reduction_keeps_every_field_evaluate_reads(self):
        rows = slice_rows(3)
        reduced = trade_cache.reduce_rows(rows)
        self.assertEqual(
            [set(r) for r in reduced],
            [set(r) & set(trade_cache.ROW_FIELDS) for r in rows],
        )
        self.assertLess(len(canonical(reduced)), len(canonical(rows)))

    def test_disabled_by_environment(self):
        with mock.patch.dict(os.environ, {"ASSESSMENT_TRADE_CACHE": "0"}):
            hashes, objects = {}, {}
            prepare_trade(self.f.root, AS_OF, hashes, objects)
        self.assertFalse((self.f.root / "state/oil_market_trade_cache").exists())


if __name__ == "__main__":
    unittest.main()
