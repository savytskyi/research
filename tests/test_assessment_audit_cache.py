"""History-audit metrics reuse: identical audit output to a full load of every history, never stale."""

import gzip
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from backend.analytics.assessment import audit_cache
from backend.analytics.assessment.audit import audit
from backend.analytics.assessment.audit_cache import MetricsCache
from backend.analytics.assessment.data import Histories
from backend.analytics.assessment.storage import canonical

AS_OF = date(2026, 11, 16)


def weekly(n, end=date(2026, 11, 6), base=100.0, gap=None):
    return [
        dict(
            date=(end - timedelta(days=7 * (n - 1 - i))).isoformat(),
            value=None if i == gap else base + i % 5,
        )
        for i in range(n)
    ]


def monthly(n, last=(2026, 9), base=10.0):
    out = []
    for i in range(n):
        y, m = divmod(last[0] * 12 + last[1] - 1 - (n - 1 - i), 12)
        out.append(dict(date=f"{y}-{m + 1:02d}-01", value=base + i))
    return out


def daily(n, end=date(2026, 11, 14)):
    return [
        dict(date=(end - timedelta(days=n - 1 - i)).isoformat(), value=50.0 + i * 0.5)
        for i in range(n)
    ]


class Fixture:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "data/energy/objects").mkdir(parents=True)
        self.series = {}
        self.put("w1", "weekly", weekly(300))
        self.put("w2", "weekly", weekly(120, gap=118))
        self.put("m1", "monthly", monthly(60))
        self.put("d1", "daily", daily(400))
        self.put(
            "future", "monthly", monthly(30, last=(2027, 3))
        )  # forecast months beyond the cutoff
        self.put("empty", "weekly", [])
        self.publish()

    def put(self, sid, frequency, points, *, raw=None):
        meta = dict(
            id=sid,
            title=sid,
            source="EIA",
            dataset="test",
            commodity="oil",
            metric="production",
            product="crude",
            frequency=frequency,
            unit="kb/d",
            sync_status="ok",
        )
        content = (
            raw
            if raw is not None
            else json.dumps(dict(meta=dict(id=sid), points=points)).encode()
        )
        sha = hashlib.sha256(content).hexdigest()
        (self.root / f"data/energy/objects/{sha}.json").write_bytes(content)
        self.series[sid] = dict(meta, file=f"objects/{sha}.json", sha256=sha)

    def publish(self):
        (self.root / "data/energy/current.json").write_text(
            json.dumps(dict(series=list(self.series.values())))
        )

    def catalog(self, root, generation=None):
        # Legacy-format items (file + sha256, no generation): Histories reads them through the legacy object path that
        # saved inputs keep using. The cache under test is keyed by history fingerprint, whatever the publication.
        return json.loads((self.root / "data/energy/current.json").read_text())

    def run(self, as_of=AS_OF, cache=False):
        with mock.patch("backend.analytics.assessment.audit.catalog", self.catalog):
            _, result = audit(
                self.root, as_of, histories=Histories(self.root), cache=cache
            )
        return canonical(result)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


class AuditCacheTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.close)
        quiet = mock.patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def assertSame(self, as_of=AS_OF, **kwargs):
        cache = MetricsCache(self.f.root, **kwargs)
        incremental = self.f.run(as_of, cache)
        self.assertEqual(incremental, self.f.run(as_of, False))
        return cache

    def test_cold_warm_and_later_cutoffs(self):
        cold = self.assertSame()
        # 'future' has periods after the cutoff: measured at every cutoff, never recorded
        self.assertEqual((cold.counts["reused"], cold.counts["recorded"]), (0, 5))
        warm = self.assertSame()
        self.assertEqual((warm.counts["reused"], warm.counts["recorded"]), (5, 0))
        cache = self.assertSame(AS_OF + timedelta(days=1))
        self.assertEqual(cache.counts["reused"], 5)
        cache = self.assertSame(
            date(2027, 6, 1)
        )  # every forecast month has now ended: recorded from here
        self.assertEqual((cache.counts["reused"], cache.counts["recorded"]), (5, 1))
        cache = self.assertSame(date(2027, 6, 2))
        self.assertEqual(cache.counts["reused"], 6)
        cache = self.assertSame(
            date(2027, 1, 1)
        )  # back before its last period: recalculated, not reused
        self.assertEqual((cache.counts["reused"], cache.counts["not_complete"]), (5, 1))

    def test_earlier_cutoff_recalculates(self):
        self.assertSame()
        cache = self.assertSame(date(2026, 10, 1))
        self.assertEqual(
            cache.counts["reused"], 2
        )  # only the empty and Sept-ending monthly histories are complete

    def test_revised_new_removed_and_malformed_histories(self):
        self.assertSame()
        self.f.put("w1", "weekly", weekly(301))  # new observation
        points = monthly(60)
        points[10]["value"] = 999.0
        self.f.put("m1", "monthly", points)  # corrected historical observation
        self.f.put("new", "weekly", weekly(52))
        self.f.put(
            "bad",
            "weekly",
            None,
            raw=b'{"meta":{"id":"bad"},"points":[{"date":"2026-01-02","value":NaN}]}',
        )
        del self.f.series["d1"]
        self.f.publish()
        cache = self.assertSame()
        self.assertEqual(
            (cache.counts["reused"], cache.counts["recorded"]), (2, 3)
        )  # w1, m1, new
        errors = json.loads(self.f.run())["audit_errors"]
        self.assertEqual([e["id"] for e in errors], ["bad"])
        self.assertEqual(self.assertSame().counts["reused"], 5)

    def test_missing_object_still_fails_when_not_cached(self):
        self.assertSame()
        self.f.put("gone", "weekly", weekly(10))
        self.f.publish()
        (self.f.root / "data/energy" / self.f.series["gone"]["file"]).unlink()
        self.assertSame()
        self.assertEqual(
            [e["id"] for e in json.loads(self.f.run())["audit_errors"]], ["gone"]
        )

    def test_series_metadata_change_uses_live_catalog(self):
        self.assertSame()
        self.f.series["w1"]["stale_after_days"] = 3
        self.f.series["m1"]["title"] = "Renamed"
        self.f.publish()
        self.assertEqual(self.assertSame().counts["reused"], 5)

    def test_frequency_change_is_a_different_entry(self):
        self.assertSame()
        self.f.series["m1"]["frequency"] = "quarterly"
        self.f.publish()
        self.assertEqual(self.assertSame().counts["reused"], 4)

    def test_code_change_invalidates(self):
        self.assertSame()
        with mock.patch.object(audit_cache, "fingerprint", return_value="x"):
            self.assertEqual(self.assertSame().counts["reused"], 0)

    def test_methodology_version_is_part_of_fingerprint(self):
        before = audit_cache.fingerprint()
        with mock.patch(
            "backend.analytics.assessment.calculations.VERSION", "oil-evidence-test"
        ):
            self.assertNotEqual(audit_cache.fingerprint(), before)

    def test_forecast_points_never_cached_before_they_complete(self):
        cache = self.assertSame()
        index = json.loads(
            gzip.decompress(
                (
                    self.f.root / "state/oil_market_audit_cache/index.json.gz"
                ).read_bytes()
            )
        )
        self.assertNotIn("future", {k.split("|")[1] for k in index["entries"]})

    def test_corrupted_index_is_ignored(self):
        self.assertSame()
        (self.f.root / "state/oil_market_audit_cache/index.json.gz").write_bytes(
            b"\x1f\x8b\x08junk"
        )
        self.assertEqual(self.assertSame().counts["reused"], 0)

    def test_reverification_mismatch_discards_cache(self):
        self.assertSame()
        path = self.f.root / "state/oil_market_audit_cache/index.json.gz"
        index = json.loads(gzip.decompress(path.read_bytes()))
        for k, e in index["entries"].items():
            e[2] = "2026-01-01"
            if k.split("|")[1] == "w1":
                e[0]["numeric_observations"] += (
                    1  # what a stale reuse would have published
                )
        path.write_bytes(gzip.compress(canonical(index)))
        with mock.patch.object(audit_cache, "VERIFY_BUDGET", 100):
            cache = self.assertSame(today=AS_OF)
        self.assertIsNotNone(cache.suspicious)
        self.assertEqual(cache.counts["reused"], 0)
        self.assertEqual(json.loads(gzip.decompress(path.read_bytes()))["entries"], {})

    def test_reverification_budget(self):
        self.assertSame()
        path = self.f.root / "state/oil_market_audit_cache/index.json.gz"
        index = json.loads(gzip.decompress(path.read_bytes()))
        for e in index["entries"].values():
            e[2] = "2026-01-01"
        path.write_bytes(gzip.compress(canonical(index)))
        with mock.patch.object(audit_cache, "VERIFY_BUDGET", 2):
            cache = self.assertSame(today=AS_OF)
        self.assertEqual((cache.counts["reverified"], cache.overdue), (2, 3))

    def test_interrupted_audit_keeps_flushed_progress(self):
        from backend.analytics.assessment import audit as module

        real = module.history_metrics
        calls = []

        def failing(points, *args):
            calls.append(1)
            if len(calls) == 4:
                raise KeyboardInterrupt("timeout")
            return real(points, *args)

        with (
            mock.patch.object(audit_cache, "FLUSH_SECONDS", -1),
            mock.patch.object(module, "history_metrics", failing),
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.f.run(cache=MetricsCache(self.f.root))
        self.assertEqual(self.assertSame().counts["reused"], 3)

    def test_disabled_by_environment(self):
        with (
            mock.patch.dict("os.environ", {"ASSESSMENT_AUDIT_CACHE": "0"}),
            mock.patch("backend.analytics.assessment.audit.catalog", self.f.catalog),
        ):
            audit(self.f.root, AS_OF)
        self.assertFalse((self.f.root / "state/oil_market_audit_cache").exists())


if __name__ == "__main__":
    unittest.main()
