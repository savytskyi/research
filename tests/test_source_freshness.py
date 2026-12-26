"""Chart freshness block of reports/source_status.json (orchestration/freshness.py)."""

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import backend.storage as storage
from backend.orchestration import freshness, source_status  # noqa: E402
from storage_seed import seed_text  # noqa: E402


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


WEEKLY = {
    "id": "eia_weekly",
    "catalog": ["EIA"],
    "catalog_datasets": "*_weekly",
    "providers": ["EIA"],
    "schedule": {
        "kind": "weekly",
        "weekday": 2,
        "time": "10:30",
        "timezone": "America/New_York",
        "holiday_delay": True,
        "holiday_time": "11:00",
    },
    "publication": {"calendar": "schedule"},
    "probe": {"kind": "csv", "path": "data/clean/eia/stocks.csv", "column": "period"},
}


class FreshnessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        freshness._memo.clear()
        source_status._cache.clear()
        (self.root / "data/clean/eia").mkdir(parents=True)
        self.write_csv("period\n2026-10-23\n2026-10-30\n")

    def tearDown(self):
        storage.reset_cache()  # close the temporary root's databases before removing it
        self.tmp.cleanup()

    def write_csv(self, text):
        seed_text(
            self.root / "data/clean/eia/stocks.csv", text
        )  # a dataset: stored in DuckDB, no file

    def build(
        self,
        source,
        now,
        previous=None,
        latest="2026-10-30",
        providers=None,
        catalog=None,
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

    def test_publisher_rule_gives_last_and_next_release_including_holiday_delay(self):
        result = self.build(WEEKLY, at("2026-11-06T12:00"))
        publication = result["publication"]
        self.assertEqual(publication["calendar"], "schedule")
        self.assertEqual(
            publication["last_expected"], "2026-11-04T15:30:00+00:00"
        )  # Wed 10:30 ET
        self.assertEqual(
            publication["next_expected"], "2026-11-12T16:00:00+00:00"
        )  # Veterans Day: Thu 11:00 ET
        self.assertEqual(result["data_through"], "2026-10-30")

    def test_without_a_publisher_calendar_publication_is_unknown(self):
        source = {
            **WEEKLY,
            "publication": None,
            "schedule": {"kind": "daily", "time": "06:00", "timezone": "UTC"},
        }
        publication = self.build(source, at("2026-11-06T12:00"))["publication"]
        self.assertIsNone(publication["calendar"])
        self.assertIsNone(publication["last_expected"])
        self.assertIsNone(publication["next_expected"])

    def test_last_updated_moves_only_when_the_data_changes(self):
        first = self.build(WEEKLY, at("2026-11-06T12:00"))
        self.assertIsNone(
            first["last_updated"]
        )  # never seen a change: unknown, not the sync time
        same = self.build(WEEKLY, at("2026-11-06T13:00"), previous=first)
        self.assertIsNone(same["last_updated"])
        self.write_csv(
            "period\n2026-10-23\n2026-10-30\n2026-10-30\n"
        )  # revision, same latest date
        freshness._memo.clear()
        revised = self.build(WEEKLY, at("2026-11-06T14:00"), previous=same)
        self.assertEqual(revised["last_updated"], "2026-11-06T14:00:00+00:00")
        later = self.build(WEEKLY, at("2026-11-06T15:00"), previous=revised)
        self.assertEqual(later["last_updated"], "2026-11-06T14:00:00+00:00")

    def test_a_provider_missing_from_the_health_report_is_not_a_change(self):
        source = {
            key: value for key, value in WEEKLY.items() if key != "catalog_datasets"
        }
        providers = {
            "EIA": {
                "record_count": 10,
                "latest_observation": "2026-10-30",
                "last": "2026-10-30",
            }
        }
        first = self.build(source, at("2026-11-06T12:00"), providers=providers)
        missing = self.build(
            source, at("2026-11-06T13:00"), previous=first, providers={}
        )
        self.assertIsNone(missing["last_updated"])
        grown = self.build(
            source,
            at("2026-11-06T14:00"),
            previous=missing,
            providers={"EIA": dict(providers["EIA"], record_count=11)},
        )
        self.assertEqual(grown["last_updated"], "2026-11-06T14:00:00+00:00")

    def test_a_source_scoped_to_catalog_datasets_ignores_its_shared_provider(self):
        # EIA weekly and EIA petroleum share the EIA provider: monthly petroleum data must not move the weekly source.
        providers = {
            "EIA": {
                "record_count": 10,
                "latest_observation": "2026-10-30",
                "last": "2026-10-30",
            }
        }
        monthly = {
            "id": "eia_petroleum",
            "catalog": ["EIA"],
            "catalog_datasets": "petroleum_*",
            "providers": ["EIA"],
            "probe": {"kind": "provider"},
        }
        for source, latest in ((WEEKLY, "2026-10-30"), (monthly, "2026-10-30")):
            first = self.build(
                source, at("2026-11-06T12:00"), providers=providers, latest=latest
            )
            grown = self.build(
                source,
                at("2026-11-06T13:00"),
                previous=first,
                latest="2026-11-03" if source is monthly else latest,
                providers={
                    "EIA": dict(
                        providers["EIA"],
                        record_count=99,
                        latest_observation="2026-11-03",
                    )
                },
            )
            self.assertIsNone(grown["last_updated"], source["id"])
            self.assertEqual(grown["revision"], 0, source["id"])

    def test_sha256_changes_can_be_limited_to_the_observation_files(self):
        pointer = self.root / "data/clean/gdacs/current.json"
        pointer.parent.mkdir(parents=True)
        spec = {
            "kind": "sha256",
            "path": "data/clean/gdacs/current.json",
            "files": ["observations"],
        }

        def write(observations, coverage):
            pointer.write_text(
                json.dumps(
                    {
                        "created_at": coverage,
                        "files": {
                            "observations": {
                                "path": "v/observations.csv",
                                "sha256": observations,
                            },
                            "coverage": {"path": "v/coverage.csv", "sha256": coverage},
                        },
                    }
                )
            )
            freshness._memo.clear()
            return freshness.content_digest(self.root, spec)

        first = write("aaa", "run-1")
        self.assertEqual(
            write("aaa", "run-2"), first
        )  # a new run stamped coverage only: no change
        self.assertNotEqual(write("bbb", "run-2"), first)  # new or revised observations

    def test_sha256_changes_can_be_limited_to_top_level_keys(self):
        index = self.root / "data/derived/pricing/index.json"
        index.parent.mkdir(parents=True)
        spec = {
            "kind": "sha256",
            "path": "data/derived/pricing/index.json",
            "under": ["series"],
        }

        def write(series, curve):
            index.write_text(
                json.dumps(
                    {
                        "series": [{"sha256": series}],
                        "curves": {"wti": {"sha256": curve}},
                    }
                )
            )
            freshness._memo.clear()
            return freshness.content_digest(self.root, spec)

        first = write("a", "live-1")
        self.assertEqual(write("a", "live-2"), first)  # live curve rebuilt: no change
        self.assertNotEqual(write("b", "live-2"), first)  # a daily series changed

    def test_catalog_value_changes_give_the_exact_time_filtered_by_dataset(self):
        self.assertEqual(
            freshness.catalog_changes(self.root), {}
        )  # no catalog database yet
        st = storage.for_root(self.root)
        with st.write(st.route(freshness.CATALOG_DATASET)) as db:
            db.executemany(
                "INSERT INTO sync_runs (source, dataset, started_at, finished_at, status, inserted, revised) "
                "VALUES (?,?,'2026-11-01',?,?,?,?)",
                [
                    ("EIA", "us_crude_weekly", "2026-11-04T19:30:00+00:00", "ok", 5, 0),
                    (
                        "EIA",
                        "us_crude_weekly",
                        "2026-11-05T19:30:00+00:00",
                        "ok",
                        0,
                        0,
                    ),  # ran, nothing changed
                    (
                        "EIA",
                        "petroleum_stocks",
                        "2026-11-06T07:00:00+00:00",
                        "ok",
                        3,
                        0,
                    ),  # another source's dataset
                    (
                        "EIA",
                        "us_gasoline_weekly",
                        "2026-11-05T01:00:00+00:00",
                        "error",
                        2,
                        0,
                    ),
                ],
            )
        changes = freshness.catalog_changes(self.root)
        result = self.build(WEEKLY, at("2026-11-06T12:00"), catalog=changes)
        self.assertEqual(result["last_updated"], "2026-11-04T19:30:00+00:00")
        self.assertIn("catalog", result["last_updated_basis"])

    def test_json_run_time_probes_are_neither_data_through_nor_a_change(self):
        source = {
            "id": "x",
            "schedule": {"kind": "interval", "hours": 1},
            "probe": {"kind": "json", "path": "state/x.json", "field": "checked_at"},
        }
        first = self.build(
            source, at("2026-11-06T12:00"), latest="2026-11-06T11:00:00+00:00"
        )
        second = self.build(
            source,
            at("2026-11-06T13:00"),
            latest="2026-11-06T12:00:00+00:00",
            previous=first,
        )
        self.assertIsNone(second["data_through"])
        self.assertIsNone(second["last_updated"])
        observed = {**source, "probe": {**source["probe"], "observation": True}}
        third = self.build(
            observed,
            at("2026-11-06T14:00"),
            latest="2026-11-06T13:00:00+00:00",
            previous=second,
        )
        self.assertEqual(third["data_through"], "2026-11-06T13:00:00+00:00")

    def test_jodi_uses_the_official_update_schedule(self):
        (self.root / "config").mkdir()
        (self.root / "config/jodi_release_calendar.json").write_text(
            json.dumps(
                {
                    "years": {
                        "2026": {
                            "status": "official",
                            "time": "12:00",
                            "timezone": "Europe/London",
                            "dates": ["2026-10-21", "2026-11-19"],
                        }
                    }
                }
            )
        )
        source = {
            "id": "jodi",
            "schedule": {"kind": "monthly", "day": 18, "time": "12:00"},
            "publication": {"calendar": "jodi"},
            "probe": {"kind": "provider"},
        }
        publication = self.build(source, at("2026-11-06T12:00"), latest="2026-08")[
            "publication"
        ]
        self.assertEqual(
            publication["last_expected"], "2026-10-21T11:00:00+00:00"
        )  # BST
        self.assertEqual(
            publication["next_expected"], "2026-11-19T12:00:00+00:00"
        )  # GMT

    def test_monthly_report_uses_the_catalyst_estimate(self):
        (self.root / "config").mkdir()
        (self.root / "config/catalysts.json").write_text(
            json.dumps(
                {
                    "types": {
                        "opec_momr": {
                            "title": "OPEC MOMR",
                            "short": "OPEC MOMR",
                            "source": "OPEC",
                            "index": "index.json",
                            "publisher_timezone": "Europe/Vienna",
                        }
                    },
                    "manual_events": [],
                }
            )
        )
        vintages = [
            dict(vintage=f"2026-{m:02d}", released=f"2026-{m:02d}-{d}")
            for m, d in ((5, 13), (6, 12), (7, 13), (8, 12), (9, 10))
        ]
        (self.root / "index.json").write_text(
            json.dumps({"latest": "2026-09", "vintages": vintages})
        )
        source = {
            "id": "opec",
            "schedule": {"kind": "daily", "time": "13:00"},
            "publication": {"calendar": "catalyst", "type": "opec_momr"},
            "probe": {"kind": "provider"},
        }
        publication = self.build(source, at("2026-11-06T12:00"), latest="2026-08")[
            "publication"
        ]
        # October's report is past its estimated day and not collected; November's is next.
        self.assertEqual(
            (publication["last_expected"], publication["last_basis"]),
            ("2026-10-12", "estimated"),
        )
        self.assertEqual(
            (publication["next_expected"], publication["next_basis"]),
            ("2026-11-12", "estimated"),
        )
        self.assertFalse(publication["time_known"])
        early = self.build(source, at("2026-10-02T12:00"), latest="2026-08")[
            "publication"
        ]
        self.assertEqual(
            (early["last_expected"], early["last_basis"]), ("2026-09-10", "released")
        )

    def test_revision_counts_data_changes_not_sync_runs(self):
        first = self.build(WEEKLY, at("2026-11-06T12:00"))
        self.assertEqual(first["revision"], 0)
        self.write_csv(
            "period\n2026-10-23\n2026-10-30\n"
        )  # rewritten by a sync, identical bytes
        freshness._memo.clear()
        same = self.build(WEEKLY, at("2026-11-06T13:00"), previous=first)
        self.assertEqual((same["revision"], same["last_updated"]), (0, None))
        self.write_csv(
            "period\n2026-10-16\n2026-10-23\n2026-10-30\n"
        )  # backfilled history
        freshness._memo.clear()
        backfill = self.build(WEEKLY, at("2026-11-06T14:00"), previous=same)
        self.assertEqual(backfill["revision"], 1)
        again = self.build(WEEKLY, at("2026-11-06T15:00"), previous=backfill)
        self.assertEqual(again["revision"], 1)

    def test_catalog_revisions_raise_the_revision_once_per_change(self):
        source = {**WEEKLY, "probe": {"kind": "provider"}}
        first = self.build(
            source,
            at("2026-11-06T12:00"),
            catalog={("EIA", "a_weekly"): "2026-11-04T19:30:00+00:00"},
        )
        self.assertEqual(first["revision"], 1)
        same = self.build(
            source,
            at("2026-11-06T13:00"),
            previous=first,
            catalog={("EIA", "a_weekly"): "2026-11-04T19:30:00+00:00"},
        )
        self.assertEqual(same["revision"], 1)
        revised = self.build(
            source,
            at("2026-11-06T14:00"),
            previous=same,
            catalog={("EIA", "a_weekly"): "2026-11-06T13:59:00+00:00"},
        )
        self.assertEqual(
            (revised["revision"], revised["last_updated"]),
            (2, "2026-11-06T13:59:00+00:00"),
        )

    def change(self, spec, mutate, previous):
        source = {
            "id": "x",
            "schedule": {"kind": "daily", "time": "06:00"},
            "probe": {"kind": "provider"},
            "changes": [spec],
        }
        mutate()
        freshness._memo.clear()
        return self.build(
            source, at("2026-11-06T12:00"), latest=None, previous=previous
        )

    def test_version_pointer_changes_only_when_a_content_hash_changes(self):
        spec = {"kind": "sha256", "path": "current.json"}
        pointer = lambda version, sha: (self.root / "current.json").write_text(
            json.dumps(
                {
                    "created_at": version,
                    "files": {
                        "observations": {
                            "path": f"versions/{version}/o.csv",
                            "sha256": sha,
                        }
                    },
                }
            )
        )
        first = self.change(spec, lambda: pointer("v1", "aaa"), None)
        same = self.change(
            spec, lambda: pointer("v2", "aaa"), first
        )  # new version directory, identical file
        self.assertEqual(same["revision"], 0)
        revised = self.change(
            spec, lambda: pointer("v3", "bbb"), same
        )  # a historical correction
        self.assertEqual(revised["revision"], 1)

    def test_json_content_ignores_run_times_at_any_depth(self):
        spec = {
            "kind": "json",
            "path": "d.json",
            "ignore": ["fetched_at", "checked_at"],
        }
        write = lambda fetched, value: (self.root / "d.json").write_text(
            json.dumps(
                {
                    "fetched_at": fetched,
                    "series": [{"checked_at": fetched, "points": [[2020, value]]}],
                }
            )
        )
        first = self.change(spec, lambda: write("t1", 1.0), None)
        same = self.change(spec, lambda: write("t2", 1.0), first)
        self.assertEqual(same["revision"], 0)
        revised = self.change(
            spec, lambda: write("t3", 1.5), same
        )  # 2020 value corrected
        self.assertEqual(revised["revision"], 1)

    def test_content_addressed_snapshot_names(self):
        spec = {"kind": "names", "glob": "snap/*.json"}
        (self.root / "snap").mkdir()
        first = self.change(
            spec, lambda: (self.root / "snap/aaa.json").write_text("{}"), None
        )
        same = self.change(
            spec, lambda: (self.root / "snap/aaa.json").write_text("{}"), first
        )
        self.assertEqual(same["revision"], 0)
        new = self.change(
            spec, lambda: (self.root / "snap/bbb.json").write_text("{}"), same
        )
        self.assertEqual(new["revision"], 1)

    def test_sql_row_counts_and_revision_counters(self):
        spec = {
            "kind": "sql",
            "database": "ibkr",
            "query": "SELECT COUNT(*), SUM(revisions) FROM bars",
        }
        self.assertIsNone(
            freshness.content_digest(self.root, spec)
        )  # database not created yet: unknown

        def run(sql):
            def apply():
                with storage.for_root(self.root).write("ibkr") as db:
                    db.execute(
                        "CREATE TABLE IF NOT EXISTS bars (day VARCHAR PRIMARY KEY, close DOUBLE, revisions INTEGER DEFAULT 0)"
                    )
                    db.execute(sql)

            return apply

        first = self.change(
            spec, run("INSERT INTO bars (day, close) VALUES ('2026-11-05', 60)"), None
        )
        refetched = self.change(
            spec, run("UPDATE bars SET close = 60 WHERE day = '2026-11-05'"), first
        )
        self.assertEqual(refetched["revision"], 0)
        corrected = self.change(
            spec,
            run("UPDATE bars SET close = 61, revisions = revisions + 1"),
            refetched,
        )
        self.assertEqual(corrected["revision"], 1)
        backfilled = self.change(
            spec,
            run("INSERT INTO bars (day, close) VALUES ('2026-11-04', 59)"),
            corrected,
        )
        self.assertEqual(backfilled["revision"], 2)

    def test_unreadable_content_is_unknown_not_a_change(self):
        spec = {"kind": "json", "path": "d.json"}
        first = self.change(
            spec, lambda: (self.root / "d.json").write_text('{"a": 1}'), None
        )
        partial = self.change(
            spec, lambda: (self.root / "d.json").write_text('{"a": '), first
        )  # mid-write
        self.assertEqual(partial["revision"], 0)
        back = self.change(
            spec, lambda: (self.root / "d.json").write_text('{"a": 1}'), partial
        )
        self.assertEqual(back["revision"], 0)

    def test_report_carries_the_fingerprint_forward(self):
        (self.root / "config").mkdir()
        (self.root / "config/data_sources.json").write_text(
            json.dumps(
                {
                    "defaults": {"retry": {"overdue_after_hours": 24}},
                    "sources": [dict(WEEKLY, tier="fast", name="EIA")],
                }
            )
        )
        first = source_status.write(
            self.root, at("2026-11-06T12:00"), scheduler_state={}
        )
        self.assertIsNone(first["sources"][0]["freshness"]["last_updated"])
        self.write_csv("period\n2026-10-23\n2026-10-30\n2026-11-06\n")
        source_status._cache.clear()
        freshness._memo.clear()
        second = source_status.write(
            self.root, at("2026-11-12T17:00"), scheduler_state={}
        )
        fresh = second["sources"][0]["freshness"]
        self.assertEqual(fresh["last_updated"], "2026-11-12T17:00:00+00:00")
        self.assertEqual(fresh["data_through"], "2026-11-06")
        self.assertEqual(fresh["revision"], 1)

    def test_scheduling_uses_reported_csv_observation_without_opening_the_database(
        self,
    ):
        source = dict(WEEKLY, tier="fast", name="EIA")
        source_status.write_json(
            self.root / source_status.CONFIG,
            {"defaults": {"retry": {"overdue_after_hours": 24}}, "sources": [source]},
        )
        source_status.write_json(
            self.root / source_status.REPORT,
            {
                "sources": [
                    dict(
                        id=source["id"],
                        latest_observation="2026-10-30",
                        latest_basis="published report",
                    )
                ],
            },
        )
        with patch.object(
            source_status, "csv_latest", side_effect=AssertionError("CSV probe opened")
        ):
            report = source_status.build(
                self.root, at("2026-11-06T12:00"), {}, include_freshness=False
            )
        self.assertEqual(report["sources"][0]["latest_observation"], "2026-10-30")

    def test_collector_success_dates_the_first_sighting_and_fills_a_missing_scheduler_record(
        self,
    ):
        """COT combined at deploy: its collector ran by hand, so the scheduler has no success and no report has dated
        the data. The collector's own fetch-health file supplies both; a publication estimate never does."""
        (self.root / "state").mkdir(exist_ok=True)
        (self.root / "state/combined_health.json").write_text(
            json.dumps(
                {
                    "status": "ok",
                    "attempted_at": "2026-11-14T12:34:38+00:00",
                    "last_success_at": "2026-11-14T12:34:38+00:00",
                }
            )
        )
        source = dict(
            WEEKLY,
            id="cot_combined",
            jobs=["cftc/43_sync_combined.py"],
            collector_health={
                "path": "state/combined_health.json",
                "job": "cftc/43_sync_combined.py",
            },
        )
        job, collected = source_status.collector_success(self.root, source)
        self.assertEqual(
            (job, collected), ("cftc/43_sync_combined.py", at("2026-11-14T12:34:38"))
        )
        jobs = source_status.job_summary(
            source, {"last_success": {}}, {}, (job, collected)
        )
        self.assertEqual(jobs["last_success"], at("2026-11-14T12:34:38"))
        # An older scheduler record does not hide the later manual run; a newer one is kept.
        older = source_status.job_summary(
            source,
            {"last_success": {job: "2026-11-06T20:57:30+00:00"}},
            {},
            (job, collected),
        )
        self.assertEqual(older["last_success"], at("2026-11-14T12:34:38"))
        newer = source_status.job_summary(
            source,
            {"last_success": {job: "2026-11-20T21:00:00+00:00"}},
            {},
            (job, collected),
        )
        self.assertEqual(newer["last_success"], at("2026-11-20T21:00:00"))
        # Without the declaration nothing changes.
        self.assertEqual(
            source_status.collector_success(self.root, WEEKLY), (None, None)
        )
        self.assertIsNone(
            source_status.job_summary(WEEKLY, {"last_success": {}}, {})["last_success"]
        )

        first = freshness.build(
            self.root,
            source,
            at("2026-11-14T13:00"),
            latest="2026-11-03",
            providers={},
            catalog={},
            previous=None,
            collected_at=collected,
        )
        self.assertEqual(first["last_updated"], "2026-11-14T12:34:38+00:00")
        self.assertEqual(
            first["last_updated_basis"], "collector: first successful collection"
        )
        self.assertEqual(first["data_through"], "2026-11-03")
        self.assertEqual(
            first["publication"]["next_expected"], "2026-11-18T15:30:00+00:00"
        )
        # Later reports keep it until the data changes; no data, no date.
        again = freshness.build(
            self.root,
            source,
            at("2026-11-14T14:00"),
            latest="2026-11-03",
            providers={},
            catalog={},
            previous=first,
            collected_at=collected,
        )
        self.assertEqual(again["last_updated"], "2026-11-14T12:34:38+00:00")
        empty = freshness.build(
            self.root,
            source,
            at("2026-11-14T13:00"),
            latest=None,
            providers={},
            catalog={},
            previous=None,
            collected_at=collected,
        )
        self.assertIsNone(empty["last_updated"])

    def test_collector_health_references_a_source_job_or_stage(self):
        sources = {s["id"]: s for s in source_status.load_sources(ROOT)}
        self.assertEqual(
            sources["cftc_cot_combined"]["collector_health"],
            {
                "path": "state/cftc_combined_fetch_health.json",
                "job": "cftc/43_sync_combined.py",
            },
        )
        self.assertEqual(
            sources["ice_cot"]["collector_health"]["job"], "cftc/42_brent_ice.py"
        )
        self.assertEqual(
            sources["noaa_gfs"]["collector_health"],
            {
                "path": "state/gfs_forecast_health.json",
                "job": "weather/gfs_sync.py",
            },
        )
        for source in sources.values():
            spec = source.get("collector_health")
            if spec:
                self.assertIn(
                    spec["job"], source_status.source_jobs(source), source["id"]
                )


IBKR_FUTURES = {
    "id": "ibkr_futures",
    "schedule": {"kind": "interval", "hours": 0.25},
    "probe": {"kind": "json", "path": "state/health.json", "field": "last_ok_at"},
    "through": {
        "path": "state/health.json",
        "field": "settlement_date",
        "status": "status",
        "basis": "Settled curve (prior CME session); live quotes are not counted",
    },
    "changes": [{"kind": "names", "glob": "snap/*.json"}],
}
IBKR_HISTORY = {
    "id": "ibkr_futures_history",
    "schedule": {"kind": "interval", "hours": 0.25},
    "probe": {"kind": "json", "path": "state/history.json", "field": "checked_at"},
    "through": {
        "path": "state/history.json",
        "field": "last_sessions.CL",
        "status": "status",
        "expected": "expected_session",
        "basis": "Newest stored CL daily bar",
    },
}


class ObservationDateTest(unittest.TestCase):
    """IBKR sources: data through is the market observation (settlement / stored bar), never the check time."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        freshness._memo.clear()
        (self.root / "state").mkdir()
        (self.root / "snap").mkdir()
        (self.root / "snap/s1.json").write_text("{}")

    def tearDown(self):
        self.tmp.cleanup()

    def state(self, name, **values):
        (self.root / f"state/{name}.json").write_text(json.dumps(values))
        freshness._memo.clear()

    def build(self, source, now, latest, previous=None):
        return freshness.build(
            self.root,
            source,
            at(now),
            latest=latest,
            providers={},
            catalog={},
            previous=previous,
        )

    def test_settlement_date_is_data_through_and_check_times_are_not(self):
        self.state(
            "health",
            status="ok",
            last_ok_at="2026-11-12T11:01:31Z",
            live_trading_date="2026-11-12",
            settlement_date="2026-11-11",
        )
        result = self.build(IBKR_FUTURES, "2026-11-12T11:05", "2026-11-12T11:01:31Z")
        self.assertEqual(
            result["data_through"], "2026-11-11"
        )  # not the live trading date, not last_ok_at
        self.assertIn("live quotes are not counted", result["data_through_basis"])
        self.assertFalse(result["data_through_stale"])
        self.assertIsNone(
            result["publication"]["next_expected"]
        )  # no publisher calendar for IBKR

    def test_checks_every_15_minutes_do_not_raise_the_revision(self):
        self.state(
            "health",
            status="ok",
            last_ok_at="2026-11-12T11:00:00Z",
            settlement_date="2026-11-11",
        )
        report = self.build(IBKR_FUTURES, "2026-11-12T11:00", "2026-11-12T11:00:00Z")
        first_revision = report["revision"]
        for minute in range(15, 180, 15):  # three hours of checks; only run times move
            clock = f"2026-11-12T{11 + minute // 60:02d}:{minute % 60:02d}"
            self.state(
                "health",
                status="ok",
                last_ok_at=f"{clock}:00Z",
                settlement_date="2026-11-11",
            )
            report = self.build(IBKR_FUTURES, clock, f"{clock}:00Z", previous=report)
        self.assertEqual(report["revision"], first_revision)
        self.assertEqual(len(report["changes"]), 0)
        # A new settlement snapshot is a change, summarized as new observations through the new session.
        (self.root / "snap/s2.json").write_text("{}")
        self.state(
            "health",
            status="ok",
            last_ok_at="2026-11-13T08:00:00Z",
            settlement_date="2026-11-12",
        )
        changed = self.build(
            IBKR_FUTURES, "2026-11-13T08:05", "2026-11-13T08:00:00Z", previous=report
        )
        self.assertEqual(changed["revision"], first_revision + 1)
        self.assertEqual(
            changed["changes"][-1]["through"],
            {"from": "2026-11-11", "to": "2026-11-12"},
        )

    def test_adding_the_observation_date_to_an_existing_report_is_not_a_change(self):
        self.state("health", status="ok", last_ok_at="2026-11-12T11:00:00Z")
        old = self.build(
            {k: v for k, v in IBKR_FUTURES.items() if k != "through"},
            "2026-11-12T11:00",
            "2026-11-12T11:00:00Z",
        )
        self.assertIsNone(old["data_through"])  # the Unknown this fixes
        old = dict(old, revision=5)
        self.state(
            "health",
            status="ok",
            last_ok_at="2026-11-12T11:15:00Z",
            settlement_date="2026-11-11",
        )
        new = self.build(
            IBKR_FUTURES, "2026-11-12T11:15", "2026-11-12T11:15:00Z", previous=old
        )
        self.assertEqual(new["data_through"], "2026-11-11")
        self.assertEqual(new["revision"], 5)

    def test_a_run_without_a_settlement_keeps_the_stored_date_and_says_so(self):
        self.state(
            "health",
            status="ok",
            last_ok_at="2026-11-12T11:00:00Z",
            settlement_date="2026-11-11",
        )
        first = self.build(IBKR_FUTURES, "2026-11-12T11:00", "2026-11-12T11:00:00Z")
        self.state(
            "health",
            status="partial",
            last_ok_at="2026-11-12T11:15:00Z",
            settlement_skipped="Closes unchanged from the previous retained session",
        )
        partial = self.build(
            IBKR_FUTURES, "2026-11-12T11:15", "2026-11-12T11:15:00Z", previous=first
        )
        self.assertEqual(partial["data_through"], "2026-11-11")
        self.assertIn("carried forward", partial["data_through_basis"])
        self.assertIn("partial", partial["data_through_basis"])
        self.assertEqual(partial["revision"], first["revision"])

    def test_market_closed_is_noted_not_hidden(self):
        self.state(
            "health",
            status="market_closed",
            last_ok_at="2026-11-14T12:00:00Z",
            settlement_date="2026-11-13",
        )
        result = self.build(IBKR_FUTURES, "2026-11-14T12:05", "2026-11-14T12:00:00Z")
        self.assertEqual(result["data_through"], "2026-11-13")
        self.assertIn("no live quotes", result["data_through_basis"])

    def test_daily_bars_use_last_cl_session_and_flag_a_stale_one(self):
        self.state(
            "history",
            status="ok",
            checked_at="2026-11-12T11:01:51Z",
            expected_session="2026-11-11",
            last_sessions={"CL": "2026-11-11", "BZ": "2026-11-10"},
        )
        current = self.build(IBKR_HISTORY, "2026-11-12T11:05", "2026-11-12T11:01:51Z")
        self.assertEqual(current["data_through"], "2026-11-11")
        self.assertFalse(current["data_through_stale"])
        self.state(
            "history",
            status="failed",
            checked_at="2026-11-13T11:01:51Z",
            expected_session="2026-11-12",
            last_sessions={"CL": "2026-11-11"},
        )
        stale = self.build(
            IBKR_HISTORY, "2026-11-13T11:05", "2026-11-13T11:01:51Z", previous=current
        )
        self.assertEqual(stale["data_through"], "2026-11-11")
        self.assertTrue(stale["data_through_stale"])
        self.assertIn("behind the expected 2026-11-12", stale["data_through_basis"])
        self.assertIn("last run failed", stale["data_through_basis"])
        self.assertEqual(stale["revision"], current["revision"])

    def test_a_missing_state_file_keeps_the_previous_report(self):
        previous = {
            "data_through": "2026-11-11",
            "data_through_basis": "Newest stored CL daily bar",
            "revision": 3,
        }
        result = self.build(IBKR_HISTORY, "2026-11-12T11:05", None, previous=previous)
        self.assertEqual(result["data_through"], "2026-11-11")
        self.assertEqual(result["revision"], 3)


class ConfigTest(unittest.TestCase):
    def test_publication_calendars_are_known(self):
        catalysts = json.loads((ROOT / "config/catalysts.json").read_text())["types"]
        for source in source_status.load_sources(ROOT):
            spec = source.get("publication")
            if not spec:
                continue
            self.assertIn(
                spec["calendar"],
                ("schedule", "jodi", "catalyst", "reported"),
                source["id"],
            )
            if spec["calendar"] == "schedule":
                self.assertIn(
                    source["schedule"]["kind"],
                    ("weekly", "monthly", "daily"),
                    source["id"],
                )
            if spec["calendar"] == "catalyst":
                self.assertEqual(
                    catalysts[spec["type"]]["kind"], "monthly_index", source["id"]
                )

    def test_run_time_probes_name_their_observation_date(self):
        sources = {source["id"]: source for source in source_status.load_sources(ROOT)}
        self.assertEqual(sources["ibkr_futures"]["through"]["field"], "settlement_date")
        self.assertEqual(
            sources["ibkr_futures_history"]["through"]["field"], "last_sessions.CL"
        )
        for source in sources.values():
            if source.get("through"):
                self.assertEqual(source["probe"]["kind"], "json", source["id"])
                self.assertTrue(
                    source["through"].get("path") and source["through"].get("field"),
                    source["id"],
                )

    def test_change_fingerprints_are_well_formed(self):
        for source in source_status.load_sources(ROOT):
            for spec in source.get("changes") or ():
                self.assertIn(
                    spec["kind"],
                    ("file", "sha256", "json", "names", "sql"),
                    source["id"],
                )
                if spec["kind"] == "sql":
                    # SQL checks name a storage database (config/storage.json), never a file.
                    self.assertIn(
                        spec.get("database"),
                        storage.for_root(ROOT).databases,
                        source["id"],
                    )
                    self.assertNotIn("path", spec, source["id"])
                    self.assertTrue(
                        spec["query"].lstrip().upper().startswith("SELECT"),
                        source["id"],
                    )
                else:
                    self.assertTrue(
                        spec.get("glob")
                        if spec["kind"] == "names"
                        else spec.get("path"),
                        source["id"],
                    )


if __name__ == "__main__":
    unittest.main()


def test_steo_uses_verified_editions_and_collection_watermark(tmp_path, monkeypatch):
    source = next(s for s in source_status.load_sources(ROOT) if s["id"] == "steo")
    monkeypatch.setattr(source_status, "load_sources", lambda root: [source])
    output = tmp_path / source["probe"]["path"]
    output.parent.mkdir(parents=True)
    output.write_text(
        json.dumps(
            {
                "vintages": [
                    {
                        "vintage": "2026-12",
                        "released": "2026-12-08",
                        "publication": {"available_at": "2026-12-09T05:00:00+00:00"},
                    },
                    {
                        "vintage": "2027-01",
                        "released": "2027-01-12",
                        "publication": {"available_at": "2027-01-13T05:00:00+00:00"},
                    },
                ]
            }
        )
    )
    health = tmp_path / source["collector_health"]["path"]
    health.parent.mkdir()
    health.write_text(
        json.dumps({"last_successful_poll_at": "2026-12-12T22:00:21+00:00"})
    )

    row = source_status.build(tmp_path, at("2026-12-13T15:00:00"))["sources"][0]
    assert row["health"] == "current"
    assert row["last_success"] == "2026-12-12T22:00:21+00:00"
    assert row["details"]["published_editions"] == 1
    assert row["details"]["latest_published_edition"] == "2026-12"
    assert row["freshness"]["data_through"] == "2026-12-08"


def test_steo_provider_health_reads_symlinked_runtime_root(tmp_path):
    import hashlib

    from backend.markets.energy.health_report import prepared_tables

    runtime = tmp_path / "runtime"
    external = tmp_path / "external"
    runtime.mkdir()
    external.mkdir()
    (runtime / "data").symlink_to(external, target_is_directory=True)
    store = external / "derived/steo"
    store.mkdir(parents=True)
    payload = (
        b'{"curves":{"test":[{"period":"2026-09","status":"historical","value":2}]}}'
    )
    (store / "edition.json").write_bytes(payload)
    index = {
        "vintages": [
            {
                "file": "edition.json",
                "vintage": "2026-12",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        ]
    }
    rows = prepared_tables(runtime, "STEO", index, "data/derived/steo/index.json")
    assert rows[0]["path"] == "data/derived/steo/edition.json"
    assert rows[0]["latest_observation"] == "2026-09"


def test_fred_daily_targets_respect_h15_lag_and_equity_sessions():
    from backend.markets.energy.health_report import freshness as series_freshness

    now = at("2026-12-13T15:00:00")
    for code, current in (("DGS10", "2026-12-10"), ("SP500", "2026-12-11")):
        assert series_freshness("2026-12-08", 10, now, "FRED", "daily", code) == "stale"
        assert series_freshness(current, 10, now, "FRED", "daily", code) == "fresh"


def publication_report(root, now, source_ids):
    sources = [s for s in source_status.load_sources(ROOT) if s["id"] in source_ids]
    source_status.write_json(root / source_status.CONFIG, {"sources": sources})
    source_status.write_json(
        root / source_status.SYNC_STATUS,
        {
            "last_success": {
                step: now.isoformat()
                for source in sources
                for job in source_status.source_jobs(source)
                for step in source_status.job_steps(job, source["tier"])
            }
        },
    )
    return {s["id"]: s for s in source_status.write(root, now)["sources"]}


def test_publication_probes_on_empty_root_after_successful_poll(tmp_path):
    source_ids = (
        "eia_930_gas_generation",
        "eia_wngsr_original",
        "cftc_bank_participation",
        "eia_gas_monthly",
        "equity_ownership",
    )
    rows = publication_report(tmp_path, at("2026-12-13T16:00"), source_ids)
    assert rows.keys() == set(source_ids)
    for source, row in rows.items():
        assert row["last_success"] == "2026-12-13T16:00:00+00:00", source
        assert row["latest_observation"] is None
        assert row["freshness"]["data_through"] is None
        assert row["health"] == "no_data"


def test_bank_participation_successful_poll_does_not_make_old_editions_current(
    tmp_path,
):
    source = "cftc_bank_participation"

    def seed(kind, *periods):
        rows = ["observation_date,sha256,market,bank_group"]
        rows.extend(
            f"{period},{period}-{kind},{market},{group}"
            for period in periods
            for market in ("GC", "SI")
            for group in ("us", "non_us", "total")
        )
        seed_text(
            tmp_path / f"data/clean/cftc/bank_participation_{kind}.csv",
            "\n".join(rows) + "\n",
        )

    def report(now):
        return publication_report(tmp_path, at(now), [source])[source]

    seed("futures", "2026-11-03")
    seed("gross_options", "2026-11-03")
    before = report("2026-12-04T20:29")
    assert before["health"] == "current"
    waiting = report("2026-12-04T20:31")
    assert waiting["health"] == "awaiting"
    overdue = report("2026-12-07T21:00")
    assert overdue["health"] == "overdue"
    assert overdue["freshness"]["data_through"] == "2026-11-03"
    assert overdue["freshness"]["revision"] == before["freshness"]["revision"]
    assert overdue["last_success"] > before["last_success"]

    seed("futures", "2026-11-03", "2026-12-01")
    partial = report("2026-12-08T21:00")
    assert partial["health"] == "partial"
    assert partial["freshness"]["data_through"] == "2026-12-01"
    assert partial["details"]["published_data"]["complete_through"] == "2026-11-03"
    assert partial["details"]["published_data"]["missing"] == ["gross options"]
    seed("gross_options", "2026-11-03", "2026-12-01")
    done = report("2026-12-09T21:00")
    assert done["health"] == "current"
    assert done["details"]["published_data"]["complete_through"] == "2026-12-01"


def test_original_wngsr_through_excludes_comparators_and_future_editions(tmp_path):
    from backend.analytics.asof import wngsr_archive as archive
    from backend.markets.energy.vintage_store import _insert_vintages
    from backend.markets.energy.store import SERIES_COLUMNS
    from backend.storage.ingest import upsert

    definition = archive.series_definition("lower48", "level").definition()
    db = archive.Database(tmp_path)
    with db.write() as con:
        upsert(
            con.con,
            "series",
            [
                {
                    **{key: definition[key] for key in SERIES_COLUMNS},
                    "definition": json.dumps(definition),
                }
            ],
            keys=["id"],
        )
    evidence = {
        "raw_sha256": "abc",
        "first_seen_at": "2026-12-11T00:00:00Z",
        "raw_path": "edition.html",
    }
    _insert_vintages(
        db,
        [
            *archive.vintage_rows(
                "2026-12-10",
                "2026-12-04",
                [("lower48", "level", "3000", 3000)],
                evidence,
                "report",
            ),
            *archive.vintage_rows(
                "2026-12-17",
                "2026-12-11",
                [("lower48", "level", "2990", 2990)],
                evidence,
                "report",
            ),
            *archive.vintage_rows(
                "2026-12-17",
                "2026-12-18",
                [("lower48", "prior", "2990", 2990)],
                evidence,
                "report",
            ),
        ],
    )
    row = publication_report(tmp_path, at("2026-12-13T16:00"), ["eia_wngsr_original"])[
        "eia_wngsr_original"
    ]
    assert row["freshness"]["data_through"] == "2026-12-04"
    assert row["details"]["published_data"]["edition_date"] == "2026-12-10"
