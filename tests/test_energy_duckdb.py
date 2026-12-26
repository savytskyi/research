"""Energy catalog on DuckDB (fundamentals.duckdb): snapshot semantics of the set-based Store.ingest.

Synthetic data only, temporary roots only. Pins: identical re-ingest is a no-op; a changed value adds exactly one
revision; an omitted observation (or a whole omitted series) becomes a withdrawal and a restored one links back to
it; NULL and 0 stay distinct; a failing dataset rolls back alone while another dataset commits; revision ids stay
dense and ordered; observation_heads stays the latest revision of every key; nothing holds a connection.
"""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

import duckdb

import backend.storage as storage
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store, current_rows


def definition(sid="P", **kwargs):
    return Series(
        **{
            **dict(
                source="test",
                source_series_id=sid,
                country="USA",
                commodity="oil",
                product="crude",
                metric="production",
                frequency="monthly",
                unit="kb/d",
                title=f"Production {sid}",
            ),
            **kwargs,
        }
    )


def obs(period, value):
    return Observation(period, value, value, "KBD", {})


class EnergyDuckDBTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / "input.json"
        self.input.write_text("fixture")
        self.store = Store(self.root)

    def ingest(self, batches, dataset="fixture", source="test"):
        return self.store.ingest(source, dataset, lambda _: batches, self.input)

    def rows(self, sql, params=()):
        return self.store.db.execute(sql, params).fetchall()

    def count(self, table):
        return self.rows(f"SELECT COUNT(*) FROM {table}")[0][0]

    def current(self, sid):
        with self.store.read() as con:
            return {r["period"]: r["value"] for r in current_rows(con, sid)}

    def assert_heads_consistent(self):
        """observation_heads = latest revision per key; observations = the non-withdrawn heads."""
        latest = self.rows("""SELECT series_id, period, id, content_hash, is_deleted FROM observation_revisions r
            WHERE id = (SELECT MAX(id) FROM observation_revisions x WHERE x.series_id=r.series_id AND x.period=r.period)
            ORDER BY series_id, period""")
        heads = self.rows(
            "SELECT series_id, period, revision_id, content_hash, is_deleted FROM observation_heads "
            "ORDER BY series_id, period"
        )
        self.assertEqual([tuple(r) for r in heads], [tuple(r) for r in latest])
        current = self.rows(
            "SELECT series_id, period, revision_id FROM observations ORDER BY series_id, period"
        )
        self.assertEqual(
            [tuple(r) for r in current],
            [(s, p, i) for s, p, i, _, d in latest if not d],
        )

    def test_a_lock_timeout_fails_this_dataset_only_and_keeps_its_data(self):
        from contextlib import contextmanager
        from unittest import mock
        from backend.storage.locks import LockTimeout

        self.assertTrue(self.ingest([(definition(), [obs("2025-01", 1)])]))

        @contextmanager
        def busy(*args, **kwargs):
            raise LockTimeout(
                "timed out after 120.0s waiting for fundamentals write lock"
            )
            yield

        with mock.patch.object(
            self.store.db, "write", busy
        ):  # a long reader holds the catalog
            self.assertFalse(self.ingest([(definition(), [obs("2025-01", 9)])]))
        self.assertEqual(self.current(definition().id), {"2025-01-01": 1.0})
        self.assertTrue(
            self.ingest([(definition(), [obs("2025-01", 9)])])
        )  # the next run resumes
        self.assertEqual(self.current(definition().id), {"2025-01-01": 9.0})

    def test_failed_ingest_records_the_cause_not_the_aborted_cleanup(self):
        def failing_apply(con, *args, **kwargs):
            try:
                raise MemoryError("could not allocate block")
            finally:
                raise RuntimeError(
                    "TransactionContext Error: Current transaction is aborted (please ROLLBACK)"
                )

        with mock.patch.object(self.store, "_apply", failing_apply):
            self.assertFalse(self.ingest([(definition(), [obs("2025-01", 1)])]))
        self.assertEqual(
            self.rows("SELECT detail FROM sync_runs WHERE status='error'")[0][0],
            "MemoryError: could not allocate block",
        )

    def test_light_memory_failure_rolls_back_before_retry_with_heavy_slot(self):
        self.assertTrue(self.ingest([(definition(), [obs("2025-01", 1)])]))
        st = self.store.db.storage
        apply = self.store._apply
        admissions = []

        def pressure(con, *args):
            admissions.append((st.light_slots.in_use(), st.heavy_slots.in_use()))
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM observation_revisions").fetchone()[0],
                1,
            )
            apply(con, *args)
            if len(admissions) == 1:
                try:
                    raise duckdb.OutOfMemoryException("light memory exhausted")
                finally:
                    raise duckdb.TransactionException("Current transaction is aborted")

        with mock.patch.object(self.store, "_apply", pressure):
            self.assertTrue(self.ingest([(definition(), [obs("2025-01", 9)])]))

        self.assertEqual(admissions, [(1, 0), (0, 1)])
        self.assertEqual(self.count("sync_runs"), 2)
        self.assertEqual(self.count("observation_revisions"), 2)
        self.assertEqual(self.current(definition().id), {"2025-01-01": 9.0})
        self.assert_heads_consistent()

    def test_fatal_memory_failure_at_commit_is_retried_on_a_reopened_heavy_slot(self):
        self._commit_memory_failure_is_retried(
            duckdb.FatalException(
                "Failed to rollback transaction. Cannot continue operation.\n"
                "Original Error: Out of Memory Error: could not allocate block"
            )
        )

    def test_failed_commit_out_of_memory_is_retried_on_a_heavy_slot(self):
        # 2026-12-14 UN Comtrade/HR reported the same exhaustion as a TransactionException.
        self._commit_memory_failure_is_retried(
            duckdb.TransactionException(
                "TransactionContext Error: Failed to commit: could not allocate block of size 256.0 KiB"
            )
        )

    def test_failed_commit_block_pin_is_retried_on_a_heavy_slot(self):
        self._commit_memory_failure_is_retried(
            duckdb.TransactionException(
                "TransactionContext Error: Failed to commit: failed to pin block of size 256.0 KiB"
            )
        )

    def _commit_memory_failure_is_retried(self, failure):
        # 2026-12-14 UN Comtrade/CH: COMMIT ran out of light memory, its rollback failed and DuckDB invalidated the
        # database, so every later dataset of the run failed too.
        from backend.storage import engine

        self.assertTrue(self.ingest([(definition(), [obs("2025-01", 1)])]))
        st = self.store.db.storage
        apply, commit = self.store._apply, engine.Database._commit
        slots = []

        def tracked(con, *args):
            slots.append("heavy" if st.heavy_slots.in_use() else "light")
            apply(con, *args)

        def out_of_memory(con):
            if slots == ["light"]:
                slots.append("fatal")
                raise failure
            commit(con)

        with (
            mock.patch.object(self.store, "_apply", tracked),
            mock.patch.object(engine.Database, "_commit", staticmethod(out_of_memory)),
        ):
            self.assertTrue(self.ingest([(definition(), [obs("2025-01", 9)])]))
            # the next dataset of the run opens the database again
            self.assertTrue(
                self.ingest(
                    [
                        (definition(), [obs("2025-01", 9)]),
                        (definition("Q"), [obs("2025-01", 2)]),
                    ]
                )
            )

        self.assertEqual(slots, ["light", "fatal", "heavy", "light"])
        self.assertEqual(self.current(definition().id), {"2025-01-01": 9.0})
        self.assertEqual(self.current(definition("Q").id), {"2025-01-01": 2.0})
        self.assert_heads_consistent()

    def test_identical_reingest_is_a_no_op(self):
        self.assertTrue(
            self.ingest([(definition(), [obs("2025-01", 1), obs("2025-02", 2)])])
        )
        before = [
            tuple(r)
            for r in self.rows("SELECT * FROM observation_revisions ORDER BY id")
        ]
        self.assertTrue(
            self.ingest([(definition(), [obs("2025-01", 1), obs("2025-02", 2)])])
        )
        self.assertEqual(
            [
                tuple(r)
                for r in self.rows("SELECT * FROM observation_revisions ORDER BY id")
            ],
            before,
        )
        last = self.rows(
            "SELECT status, inserted, revised FROM sync_runs ORDER BY id DESC"
        )[0]
        self.assertEqual(tuple(last), ("ok", 0, 0))
        self.assert_heads_consistent()

    def test_changed_value_creates_exactly_one_revision(self):
        self.assertTrue(
            self.ingest([(definition(), [obs("2025-01", 1), obs("2025-02", 2)])])
        )
        first = dict(self.rows("SELECT period, id FROM observation_revisions"))
        self.assertTrue(
            self.ingest([(definition(), [obs("2025-01", 1), obs("2025-02", 5)])])
        )
        self.assertEqual(self.count("observation_revisions"), 3)
        new = self.rows(
            "SELECT id, period, value, supersedes, is_deleted FROM observation_revisions ORDER BY id DESC"
        )[0]
        self.assertEqual(tuple(new), (3, "2025-02-01", 5.0, first["2025-02-01"], 0))
        self.assertEqual(
            self.current(definition().id), {"2025-01-01": 1.0, "2025-02-01": 5.0}
        )
        self.assertEqual(
            tuple(
                self.rows("SELECT inserted, revised FROM sync_runs ORDER BY id DESC")[0]
            ),
            (0, 1),
        )
        self.assert_heads_consistent()

    def test_withdrawal_and_restoration_link_back(self):
        a, b = definition("A"), definition("B")
        self.assertTrue(
            self.ingest(
                [(a, [obs("2025-01", 1), obs("2025-02", 2)]), (b, [obs("2025-01", 7)])]
            )
        )
        # 2025-02 of A is omitted and series B is omitted entirely: both become withdrawals.
        self.assertTrue(self.ingest([(a, [obs("2025-01", 1)])]))
        withdrawn = self.rows(
            "SELECT id, series_id, period, value, original_value, metadata, supersedes FROM "
            "observation_revisions WHERE is_deleted=1 ORDER BY id"
        )
        self.assertEqual(
            [(r["series_id"], r["period"]) for r in withdrawn],
            [(a.id, "2025-02-01"), (b.id, "2025-01-01")],
        )
        self.assertTrue(
            all(
                r["value"] is None and r["metadata"] == '{"withdrawn":true}'
                for r in withdrawn
            )
        )
        self.assertEqual(
            withdrawn[1]["original_value"], 7.0
        )  # original evidence carried into the withdrawal
        self.assertEqual(self.count("observations"), 1)
        codes = [
            r[0] for r in self.rows("SELECT code FROM validation_warnings ORDER BY id")
        ]
        self.assertEqual(codes, ["withdrawn", "withdrawn"])
        self.assertEqual(
            tuple(
                self.rows("SELECT inserted, revised FROM sync_runs ORDER BY id DESC")[0]
            ),
            (0, 2),
        )
        # The same value comes back: a new revision that supersedes the withdrawal (restored, counted as inserted).
        self.assertTrue(self.ingest([(a, [obs("2025-01", 1), obs("2025-02", 2)])]))
        restored = self.rows(
            "SELECT period, value, supersedes, is_deleted FROM observation_revisions ORDER BY id DESC"
        )[0]
        self.assertEqual(tuple(restored), ("2025-02-01", 2.0, withdrawn[0]["id"], 0))
        self.assertEqual(
            tuple(
                self.rows("SELECT inserted, revised FROM sync_runs ORDER BY id DESC")[0]
            ),
            (1, 0),
        )
        # A withdrawn key that stays absent is not withdrawn again.
        self.assertEqual(
            self.count("observation_revisions WHERE series_id='%s'" % b.id), 2
        )
        ids = [
            r[0] for r in self.rows("SELECT id FROM observation_revisions ORDER BY id")
        ]
        self.assertEqual(ids, list(range(1, len(ids) + 1)))  # dense, like SQLite rowids
        self.assert_heads_consistent()

    def test_null_and_zero_stay_distinct(self):
        self.assertTrue(
            self.ingest(
                [
                    (
                        definition(),
                        [obs("2025-01", 0), obs("2025-02", None), obs("2025-03", 0.0)],
                    )
                ]
            )
        )
        values = self.rows(
            "SELECT period, value, original_value FROM observation_revisions ORDER BY period"
        )
        self.assertEqual(
            [tuple(r) for r in values],
            [
                ("2025-01-01", 0.0, 0.0),
                ("2025-02-01", None, None),
                ("2025-03-01", 0.0, 0.0),
            ],
        )
        # NULL -> 0 and 0 -> NULL are real changes; NULL -> NULL is not.
        self.assertTrue(
            self.ingest(
                [
                    (
                        definition(),
                        [obs("2025-01", None), obs("2025-02", 0), obs("2025-03", 0.0)],
                    )
                ]
            )
        )
        self.assertEqual(self.count("observation_revisions"), 5)
        self.assertEqual(
            self.current(definition().id),
            {"2025-01-01": None, "2025-02-01": 0.0, "2025-03-01": 0.0},
        )
        codes = [
            r[0] for r in self.rows("SELECT code FROM validation_warnings ORDER BY id")
        ]
        self.assertEqual(codes, ["missing_value", "missing_value"])
        self.assert_heads_consistent()

    def test_failing_dataset_rolls_back_alone(self):
        self.assertTrue(
            self.ingest([(definition("A"), [obs("2025-01", 1)])], dataset="first")
        )
        snapshot = [
            tuple(r)
            for r in self.rows("SELECT * FROM observation_revisions ORDER BY id")
        ]
        # A conflicting duplicate is detected before the catalog is opened; an ownership conflict (a series owned by
        # another dataset) inside the write transaction, after earlier statements of that transaction ran.
        self.assertFalse(
            self.ingest(
                [(definition("A"), [obs("2025-01", 2), obs("2025-01", 3)])],
                dataset="first",
            )
        )
        self.assertFalse(
            self.ingest(
                [
                    (definition("B"), [obs("2025-01", 9)]),
                    (definition("A"), [obs("2025-01", 4)]),
                ],
                dataset="second",
            )
        )
        self.assertEqual(
            [
                tuple(r)
                for r in self.rows("SELECT * FROM observation_revisions ORDER BY id")
            ],
            snapshot,
        )
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM dataset_series WHERE dataset='second'")[0][
                0
            ],
            0,
        )
        self.assertEqual(
            self.rows("SELECT COUNT(*) FROM series WHERE source_series_id='B'")[0][0], 0
        )
        errors = self.rows(
            "SELECT dataset, detail FROM sync_runs WHERE status='error' ORDER BY id"
        )
        self.assertEqual([r["dataset"] for r in errors], ["first", "second"])
        self.assertIn("exactly one snapshot owner", errors[1]["detail"])
        # Another dataset still commits.
        self.assertTrue(
            self.ingest([(definition("C"), [obs("2025-01", 5)])], dataset="third")
        )
        self.assertEqual(self.current(definition("C").id), {"2025-01-01": 5.0})
        self.assertEqual(self.current(definition("A").id), {"2025-01-01": 1.0})
        self.assert_heads_consistent()

    def test_revision_ids_follow_snapshot_order(self):
        a, b = definition("B2"), definition("A2")  # snapshot order, not id order
        self.assertTrue(
            self.ingest(
                [(a, [obs("2025-02", 2), obs("2025-01", 1)]), (b, [obs("2025-01", 3)])]
            )
        )
        order = [
            (r[0], r[1])
            for r in self.rows(
                "SELECT series_id, period FROM observation_revisions ORDER BY id"
            )
        ]
        self.assertEqual(
            order, [(a.id, "2025-01-01"), (a.id, "2025-02-01"), (b.id, "2025-01-01")]
        )

    def test_no_connection_is_held_once_released(self):
        self.assertTrue(self.ingest([(definition(), [obs("2025-01", 1)])]))
        storage.release_all()  # idle write leases close (also at exit / when others wait)
        st = storage.for_root(self.root)
        self.assertIsNone(st.database("fundamentals")._lease)
        path = st.database("fundamentals").path
        import duckdb

        other = duckdb.connect(
            str(path), read_only=True
        )  # would fail if any connection still held the file
        try:
            self.assertEqual(
                other.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1
            )
        finally:
            other.close()


if __name__ == "__main__":
    unittest.main()
