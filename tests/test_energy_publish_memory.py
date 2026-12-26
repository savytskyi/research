"""Energy publication streams its exports with bounded memory (2026-12-07 production OutOfMemory regression).

Every energy/sync.py publication on 2026-12-07 failed with ``Out of Memory Error: could not allocate block of size
256.0 KiB (157.9 MiB/158.0 MiB used)``: ``Snapshot.series()`` sorted the whole observations export (millions of wide
revision rows) in an in-memory DuckDB capped at the light per-connection limit. The exports are now written in
``_ord, period`` order by the heavy-slot export and only scanned sequentially here.
"""

import tempfile
import unittest
from pathlib import Path

import duckdb

from backend.markets.energy.publication_snapshot import Snapshot, _PARQUET
from backend.storage.locks import Slots


def _snapshot(directory, memory_limit, slots):
    snap = Snapshot.__new__(
        Snapshot
    )  # the export itself is covered by the publication tests
    snap.directory = str(directory)
    snap.memory_limit, snap.temp_dir = memory_limit, Path(directory)
    snap.slots, snap.lock_timeout = slots, 5
    snap.files = {
        name: f"{directory}/{name}.parquet"
        for name in ("series", "warnings", "overview")
    }
    snap.observation_files = [f"{directory}/observations.parquet"]
    return snap


class StreamingExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.slots = Slots(self.dir / "locks", "light", 1)
        (self.dir / "locks").mkdir()
        con = duckdb.connect()
        series, rows = (
            4000,
            150,
        )  # 600k wide rows (~250 MB of text), far above the 64 MiB limit below
        con.execute(
            f"COPY (SELECT i AS _ord, 'S' || lpad(i::VARCHAR, 6, '0') AS id, "
            f"CASE WHEN i % 3 = 0 THEN NULL ELSE 'XX' END AS country FROM range(1, {series}+1) t(i) "
            f"ORDER BY i) TO '{self.dir}/series.parquet' {_PARQUET}"
        )
        con.execute(
            f"COPY (SELECT s AS _ord, 'S' || lpad(s::VARCHAR, 6, '0') AS series_id, "
            f"'P' || lpad(p::VARCHAR, 4, '0') AS period, (s * 1000 + p)::DOUBLE AS value, s * 1000 + p AS revision_id, "
            f"repeat('m', 400) AS metadata FROM range(1, {series}+1) a(s), range({rows}) b(p) "
            f"ORDER BY s, p) TO '{self.dir}/observations.parquet' {_PARQUET}"
        )
        con.execute(
            f"COPY (SELECT _ord, series_id, period, value, revision_id FROM "
            f"read_parquet('{self.dir}/observations.parquet') WHERE _ord % 3 <> 0 ORDER BY _ord, period) "
            f"TO '{self.dir}/overview.parquet' {_PARQUET}"
        )
        con.execute(
            f"COPY (SELECT 1::BIGINT AS id, 1::BIGINT AS run_id, 'S000001' AS series_id, 'P0000' AS period, "
            f"'code' AS code, 'detail' AS detail) TO '{self.dir}/warnings.parquet' {_PARQUET}"
        )
        con.close()
        self.series, self.rows = series, rows

    def tearDown(self):
        self.tmp.cleanup()

    def test_series_streams_every_row_in_order_under_a_small_memory_limit(self):
        snap = _snapshot(self.dir, 64 * 2**20, self.slots)
        seen, total = 0, 0
        for record, rows, warnings in snap.series():
            seen += 1
            self.assertEqual(len(rows), self.rows)
            self.assertTrue(all(r["series_id"] == record["id"] for r in rows))
            self.assertEqual(
                [r["period"] for r in rows], sorted(r["period"] for r in rows)
            )
            if record["id"] == "S000001":
                self.assertEqual(len(warnings), 1)
            total += len(rows)
        self.assertEqual((seen, total), (self.series, self.series * self.rows))

    def test_overview_streams_country_series_only(self):
        snap = _snapshot(self.dir, 64 * 2**20, self.slots)
        records = list(snap.overview())
        self.assertEqual(len(records), self.series - self.series // 3)
        self.assertTrue(all(len(rows) == self.rows for _, rows in records))

    def test_reader_holds_a_light_slot(self):
        snap = _snapshot(self.dir, 64 * 2**20, self.slots)
        iterator = snap.series()
        next(iterator)
        self.assertEqual(self.slots.in_use(), 1)
        iterator.close()
        self.assertEqual(self.slots.in_use(), 0)

    def test_out_of_order_export_is_refused_not_misgrouped(self):
        con = duckdb.connect()
        con.execute(
            f"COPY (SELECT * FROM read_parquet('{self.dir}/observations.parquet') ORDER BY _ord DESC) "
            f"TO '{self.dir}/observations.parquet.tmp' {_PARQUET}"
        )
        con.close()
        Path(f"{self.dir}/observations.parquet.tmp").replace(
            self.dir / "observations.parquet"
        )
        snap = _snapshot(self.dir, 64 * 2**20, self.slots)
        with self.assertRaisesRegex(RuntimeError, "not in _ord order"):
            for _ in snap.series():
                pass


if __name__ == "__main__":
    unittest.main()
