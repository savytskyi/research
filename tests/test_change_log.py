"""What each data revision changed: the `changes` log of the freshness block (orchestration/freshness.py)."""

from datetime import datetime, timezone
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import backend.storage as storage
from backend.orchestration import freshness  # noqa: E402


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


CATALOG_SOURCE = {
    "id": "fred",
    "catalog": ["FRED"],
    "providers": ["FRED"],
    "probe": {"kind": "provider"},
}


class ChangeLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        freshness._memo.clear()

    def tearDown(self):
        self.tmp.cleanup()

    def build(
        self, source, now, previous=None, latest=None, providers=None, catalog=None
    ):
        return freshness.build(
            self.root,
            source,
            now,
            latest=latest,
            providers=providers or {},
            catalog=catalog or {},
            previous=previous,
        )

    # ------------------------------------------------------------------ energy catalog
    def catalog(self):
        """The energy-catalog tables (storage/schema/fundamentals/energy) of the database holding dataset
        energy.catalog; each call is one short write transaction."""
        st = storage.for_root(self.root)
        name = st.route(freshness.CATALOG_DATASET)

        class Catalog:
            def execute(self, sql, args=()):
                with st.write(name) as con:
                    con.execute(sql, list(args))

            def executemany(self, sql, rows):
                with st.write(name) as con:
                    con.executemany(sql, [list(r) for r in rows])

            def commit(self):
                pass

        db = Catalog()
        return db

    def run_with(
        self,
        db,
        run,
        finished,
        rows,
        dataset="wti_daily",
        inserted=None,
        revised=None,
        status="ok",
    ):
        """rows: (series, period, supersedes)."""
        new = sum(1 for row in rows if row[2] is None)
        db.execute(
            "INSERT INTO sync_runs (id, source, dataset, started_at, finished_at, status, inserted, revised) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                run,
                "FRED",
                dataset,
                finished,
                finished,
                status,
                new if inserted is None else inserted,
                len(rows) - new if revised is None else revised,
            ),
        )
        db.executemany(
            "INSERT INTO observation_revisions (id, series_id, period, run_id, supersedes, original_unit, "
            "conversion, metadata, recorded_at, content_hash, raw_sha256) "
            "SELECT COALESCE((SELECT max(id) FROM observation_revisions), 0) + 1, ?, ?, ?, ?, 'u', '{}', '{}', ?, 'h', 'r'",
            [
                (series, period, run, supersedes, finished)
                for series, period, supersedes in rows
            ],
        )
        db.commit()

    def test_catalog_runs_split_new_observations_backfill_and_historical_revisions(
        self,
    ):
        db = self.catalog()
        self.run_with(
            db,
            1,
            "2026-11-01T00:00:00+00:00",
            [("wti", "2026-10-28", None), ("wti", "2026-10-29", None)],
        )
        first = self.build(
            CATALOG_SOURCE,
            at("2026-11-01T01:00"),
            catalog=freshness.catalog_changes(self.root),
        )
        self.assertEqual(
            first["changes"], []
        )  # the first report has nothing to compare with
        self.run_with(
            db,
            2,
            "2026-11-05T22:00:00+00:00",
            [
                ("wti", "2026-10-30", None),
                ("wti", "2026-11-02", None),  # after the latest: new
                ("wti", "2026-10-01", None),  # before it: backfill
                ("wti", "2026-10-28", 1),
            ],
        )  # replaced: revision
        self.run_with(
            db,
            3,
            "2026-11-05T22:01:00+00:00",
            [("brent", "2023-01-02", 9), ("brent", "2025-06-30", 9)],
            dataset="brent_daily",
        )
        self.run_with(
            db,
            4,
            "2026-11-05T22:02:00+00:00",
            [("x", "2026-11-04", None)],
            status="error",
        )
        freshness._memo.clear()
        second = self.build(
            CATALOG_SOURCE,
            at("2026-11-06T01:00"),
            previous=first,
            catalog=freshness.catalog_changes(self.root),
        )
        self.assertEqual(second["revision"], 2)
        entry = second["changes"][-1]
        self.assertEqual(entry["revision"], 2)
        self.assertEqual(entry["at"], "2026-11-05T22:01:00+00:00")
        self.assertEqual(
            entry["items"],
            [
                {
                    "kind": "observations",
                    "count": 2,
                    "from": "2026-10-30",
                    "to": "2026-11-02",
                },
                {
                    "kind": "backfill",
                    "count": 1,
                    "from": "2026-10-01",
                    "to": "2026-10-01",
                },
                {
                    "kind": "revision",
                    "count": 3,
                    "from": "2023-01-02",
                    "to": "2026-10-28",
                },
            ],
        )
        self.assertEqual(entry["datasets"], ["brent_daily", "wti_daily"])
        # Only runs after the change already logged are summarized next time.
        self.run_with(db, 5, "2026-11-06T22:00:00+00:00", [("wti", "2026-11-03", None)])
        freshness._memo.clear()
        third = self.build(
            CATALOG_SOURCE,
            at("2026-11-07T01:00"),
            previous=second,
            catalog=freshness.catalog_changes(self.root),
        )
        self.assertEqual(
            third["changes"][-1]["items"],
            [
                {
                    "kind": "observations",
                    "count": 1,
                    "from": "2026-11-03",
                    "to": "2026-11-03",
                }
            ],
        )
        self.assertEqual(len(third["changes"]), 2)

    def test_runs_whose_rows_cannot_be_located_keep_their_counts_without_periods(self):
        db = self.catalog()
        self.run_with(db, 1, "2026-11-01T00:00:00+00:00", [("wti", "2026-10-28", None)])
        first = self.build(
            CATALOG_SOURCE,
            at("2026-11-01T01:00"),
            catalog=freshness.catalog_changes(self.root),
        )
        self.run_with(
            db,
            2,
            "2026-11-05T22:00:00+00:00",
            [("wti", "2026-10-29", None)],
            inserted=4,
            revised=2,
        )
        freshness._memo.clear()
        second = self.build(
            CATALOG_SOURCE,
            at("2026-11-06T01:00"),
            previous=first,
            catalog=freshness.catalog_changes(self.root),
        )
        self.assertEqual(
            second["changes"][-1]["items"],
            [{"kind": "added", "count": 4}, {"kind": "revision", "count": 2}],
        )

    # ------------------------------------------------------------------ fingerprints
    def test_provider_growth_is_new_observations_or_backfill_and_a_calendar_makes_it_a_report(
        self,
    ):
        source = {
            "id": "jodi",
            "providers": ["JODI"],
            "probe": {"kind": "provider"},
            "publication": {"calendar": "jodi"},
        }
        row = {"record_count": 100, "latest_observation": "2026-08", "last": "2026-08"}
        with mock.patch.object(freshness, "publication", return_value={}):
            first = self.build(
                source,
                at("2026-11-01T00:00"),
                latest="2026-08",
                providers={"JODI": row},
            )
            grown = self.build(
                source,
                at("2026-11-02T00:00"),
                previous=first,
                latest="2026-09",
                providers={
                    "JODI": dict(
                        row,
                        record_count=160,
                        latest_observation="2026-09",
                        last="2026-09",
                    )
                },
            )
            entry = grown["changes"][-1]
            self.assertEqual(
                entry["items"],
                [{"kind": "report"}, {"kind": "observations", "count": 60}],
            )
            self.assertEqual(entry["through"], {"from": "2026-08", "to": "2026-09"})
            backfilled = self.build(
                source,
                at("2026-11-03T00:00"),
                previous=grown,
                latest="2026-09",
                providers={
                    "JODI": dict(
                        row,
                        record_count=200,
                        latest_observation="2026-09",
                        last="2026-09",
                    )
                },
            )
            self.assertEqual(
                backfilled["changes"][-1]["items"], [{"kind": "backfill", "count": 40}]
            )
            self.assertIsNone(backfilled["changes"][-1]["through"])

    def test_probed_file_that_changed_without_new_periods_is_a_revision(self):
        (self.root / "data").mkdir()
        (self.root / "data/series.csv").write_text("period,value\n2026-10-30,1\n")
        source = {
            "id": "cftc_cot",
            "probe": {"kind": "csv", "path": "data/series.csv", "column": "period"},
        }
        first = self.build(source, at("2026-11-01T00:00"), latest="2026-10-30")
        (self.root / "data/series.csv").write_text("period,value\n2026-10-30,2\n")
        freshness._memo.clear()
        revised = self.build(
            source, at("2026-11-02T00:00"), previous=first, latest="2026-10-30"
        )
        self.assertEqual(revised["changes"][-1]["items"], [{"kind": "revision"}])

    def test_content_digest_that_changed_without_new_periods_is_a_data_update(self):
        # New ledger records and corrections both move a digest; it cannot say which.
        (self.root / "data").mkdir()
        (self.root / "data/manifest.json").write_text('{"files": [{"sha256": "a"}]}')
        source = {
            "id": "pricing",
            "probe": {"kind": "provider"},
            "changes": [{"kind": "sha256", "path": "data/manifest.json"}],
        }
        first = self.build(source, at("2026-11-01T00:00"), latest="2026-10-30")
        (self.root / "data/manifest.json").write_text(
            '{"files": [{"sha256": "b"}], "x": 1}'
        )
        freshness._memo.clear()
        revised = self.build(
            source, at("2026-11-02T00:00"), previous=first, latest="2026-10-30"
        )
        self.assertEqual(revised["changes"][-1]["items"], [{"kind": "change"}])
        (self.root / "data/manifest.json").write_text('{"files": [{"sha256": "c"}]}')
        freshness._memo.clear()
        newer = self.build(
            source, at("2026-11-03T00:00"), previous=revised, latest="2026-11-02"
        )
        self.assertEqual(
            newer["changes"][-1]["items"], [{"kind": "observations"}]
        )  # no calendar: not a "report"

    def test_a_catalyst_calendar_records_a_new_released_report(self):
        source = {
            "id": "steo",
            "probe": {"kind": "provider"},
            "providers": ["STEO"],
            "publication": {"calendar": "catalyst", "type": "eia_steo"},
        }
        row = {"record_count": 10, "latest_observation": "2027-12", "last": "2027-12"}
        calendars = iter(
            [{"last_expected": "2026-10-07", "last_basis": "released"}]
            + [{"last_expected": "2026-11-06", "last_basis": "released"}] * 2
        )
        with mock.patch.object(
            freshness, "publication", side_effect=lambda *_: next(calendars)
        ):
            first = self.build(source, at("2026-11-01T00:00"), providers={"STEO": row})
            same = self.build(
                source,
                at("2026-11-06T18:00"),
                previous=first,
                providers={"STEO": dict(row, record_count=12)},
            )
        self.assertEqual(
            same["changes"][-1]["items"], [{"kind": "report", "released": "2026-11-06"}]
        )

    def test_the_log_keeps_the_latest_entries_only(self):
        source = {"id": "x", "providers": ["X"], "probe": {"kind": "provider"}}
        block = self.build(
            source,
            at("2026-11-01T00:00"),
            providers={
                "X": {"record_count": 0, "latest_observation": "1", "last": "1"}
            },
        )
        for count in range(1, freshness.CHANGE_LOG + 6):
            block = self.build(
                source,
                at("2026-11-01T00:00"),
                previous=block,
                providers={
                    "X": {"record_count": count, "latest_observation": "1", "last": "1"}
                },
            )
        self.assertEqual(len(block["changes"]), freshness.CHANGE_LOG)
        self.assertEqual(block["changes"][-1]["revision"], block["revision"])


if __name__ == "__main__":
    unittest.main()
