"""Contract and attribution safety cases; all AIS tracks here are synthetic."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.analytics.tanker_activity.core import (
    database as tanker_database,
    load_config,
    normalize,
    store,
)
from backend.analytics.russian_seaborne.evidence import database
from backend.analytics.russian_seaborne.ais import (
    backfill,
    decode,
    poll,
    store_observation,
)
from backend.analytics.russian_seaborne.prepare import (
    ais_report,
    build,
    customs_report,
    gfw_report,
    nullable,
)
from backend.analytics.russian_seaborne.sync import publish

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-10-12T12:00:00+00:00"


class RussianSeaborneTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = database(self.root / "evidence.sqlite")
        self.config = load_config(ROOT, ROOT / "config/russian_seaborne.json")

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def count(self, table):
        return self.db.rows(f"SELECT count(*) AS n FROM {table}")[0]["n"]

    def test_evidence_separate_from_tanker_activity(self):
        # Both legacy files (data/raw/{russian_seaborne,tanker_activity}/evidence.sqlite) map to one root and one
        # physical.duckdb; the tables stay separate (schema russian_seaborne vs main).
        russian = database(self.root / "data/raw/russian_seaborne/evidence.sqlite")
        tanker = tanker_database(self.root / "data/raw/tanker_activity/evidence.sqlite")
        self.assertEqual(
            (russian.storage.settings, russian.name),
            (tanker.storage.settings, tanker.name),
        )
        store(russian, self.observation(5), "digitraffic", NOW, {})
        store_observation(russian, self.observation(10), "digitraffic", NOW, {})
        store(tanker, self.observation(15), "aisstream", NOW, {})
        self.assertEqual(russian.rows("SELECT count(*) AS n FROM raw")[0]["n"], 2)
        self.assertEqual(tanker.rows("SELECT count(*) AS n FROM raw")[0]["n"], 1)
        # A tanker-activity write joined by a Russian seaborne handle (same thread, same database) is scoped to its
        # schema and leaves the outer connection's search_path as it was.
        with tanker.write() as con:
            store(russian, self.observation(20), "digitraffic", NOW, {})
            self.assertEqual(
                con.execute("SELECT count(*) FROM raw").fetchall()[0][0], 1
            )
        with russian.write() as con:
            store(tanker, self.observation(25), "aisstream", NOW, {})
            self.assertEqual(
                con.execute("SELECT count(*) FROM raw").fetchall()[0][0], 3
            )
        self.assertEqual(
            (self.count("raw"), tanker.rows("SELECT count(*) AS n FROM raw")[0]["n"]),
            (3, 2),
        )
        # The legacy Russian file given to shared tanker_activity code (stream.py --database) selects the same tables.
        legacy = tanker_database(
            self.root / "data/raw/russian_seaborne/evidence.sqlite"
        )
        self.assertEqual(legacy.schema, "russian_seaborne")
        self.assertEqual(legacy.rows("SELECT count(*) AS n FROM raw")[0]["n"], 3)
        # Tables Russian seaborne alone has are not visible to tanker activity, and vice versa nothing falls back.
        for table in ("import_files", "imports", "norwegian_transit"):
            self.assertEqual(self.count(table), 0)
            with self.assertRaises(Exception):
                tanker.rows(f"SELECT count(*) FROM {table}")

    def observation(self, minute, lat=60.34, lon=28.72, **fields):
        return dict(
            timestamp=f"2026-10-12T10:{minute:02}:00+00:00",
            mmsi="273123456",
            latitude=lat,
            longitude=lon,
            speed=0.2,
            ship_type=80,
            imo="9628025",
            **fields,
        )

    def test_backfill_resume_reuses_hash_and_changed_file_invalidates_it(self):
        import hashlib

        path = self.root / "history.jsonl"
        path.write_text(
            "\n".join(json.dumps(self.observation(m)) for m in (10, 15)) + "\n"
        )
        first = backfill(self.db, path, "digitraffic", self.config, NOW, max_rows=1)
        # The record ID uses core.digest, but unchanged files must not invoke
        # the archive hasher again on resume.
        original_hash = hashlib.sha256

        def hash_evidence(data=None):
            if data is None:
                raise AssertionError("rehashed archive")
            return original_hash(data)

        with patch(
            "backend.analytics.russian_seaborne.ais.hashlib.sha256",
            side_effect=hash_evidence,
        ):
            second = backfill(
                self.db, path, "digitraffic", self.config, NOW, max_rows=1
            )
        self.assertEqual(first["file_sha256"], second["file_sha256"])
        path.write_text(json.dumps(self.observation(20)) + "\n")
        third = backfill(self.db, path, "digitraffic", self.config, NOW, max_rows=1)
        self.assertNotEqual(first["file_sha256"], third["file_sha256"])
        self.assertEqual(
            hashlib.sha256(path.read_bytes()).hexdigest(), third["file_sha256"]
        )

    def test_gfw_summary_checks_hash_and_does_not_read_source_ledger(self):
        import hashlib

        folder = self.root / "data/clean/gfw_shipping"
        shard = folder / "versions/test/ru_primorsk.frontend.json"
        shard.parent.mkdir(parents=True)
        content = json.dumps(
            {
                "coverage": {
                    "region_id": "ru_primorsk",
                    "observed_vessel_count": 2,
                    "unknown_vessel_count": 2,
                }
            }
        ).encode()
        shard.write_bytes(content)
        manifest = {
            "schema_version": 1,
            "computed_at": NOW,
            "files": {"revisions": {"path": "missing-large-ledger"}},
            "frontend": {
                "ru_primorsk": {
                    "path": str(shard.relative_to(self.root)),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            },
        }
        (folder / "current.json").write_text(json.dumps(manifest))
        result = gfw_report(self.root, self.config)
        self.assertEqual("available", result["status"])
        self.assertEqual(2, result["regions"][0]["unknown_vessel_count"])
        shard.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            gfw_report(self.root, self.config)

    def test_digitraffic_millisecond_time_and_draught_units(self):
        metadata = [
            {
                "mmsi": 273123456,
                "timestamp": 1791799200000,
                "shipType": 80,
                "draught": 125,
                "imo": 9628025,
                "destination": "ROTTERDAM",
            }
        ]
        locations = {
            "type": "FeatureCollection",
            "features": [
                {
                    "mmsi": 273123456,
                    "geometry": {"coordinates": [28.72, 60.34]},
                    "properties": {
                        "timestamp": 59,
                        "timestampExternal": 1791799500000,
                        "sog": 0.2,
                    },
                }
            ],
        }
        rows = decode(
            locations,
            metadata,
            self.config,
            {"locations": "a" * 64, "vessels": "b" * 64},
        )
        self.assertEqual(rows[0]["draught_m"], 12.5)
        self.assertEqual(rows[1]["timestamp"], "2026-10-12T10:05:00+00:00")
        for row in rows:
            store(self.db, row, "digitraffic", NOW, {})
        result = ais_report(self.root, self.config, self.db, NOW)
        vessel = result["vessels"][0]
        self.assertEqual(vessel["classification"], "tanker")
        self.assertEqual(vessel["destination"], "ROTTERDAM")
        self.assertEqual(vessel["destination_timestamp"], "2026-10-12T10:00:00+00:00")
        self.assertIsNone(result["regions"][0]["confirmed_tanker_departures"])

    def test_static_metadata_cannot_join_backwards(self):
        rows = [
            self.observation(5),
            dict(
                kind="static",
                timestamp="2026-10-12T10:10:00+00:00",
                mmsi="273123456",
                destination="INDIA",
                ship_type=80,
            ),
        ]
        for row in rows:
            store(self.db, row, "digitraffic", NOW, {})
        result = ais_report(self.root, self.config, self.db, NOW)
        self.assertIsNone(result["vessels"][0]["destination"])

    def test_no_observation_is_not_zero_and_kozmino_not_vostochnyy(self):
        result = ais_report(self.root, self.config, self.db, NOW)
        self.assertEqual(result["daily"], [])
        for r in result["regions"]:
            self.assertIsNone(r["observed_vessels"])
            self.assertIsNone(r["confirmed_tanker_departures"])
        self.assertIsNone(
            next(r for r in result["regions"] if r["id"] == "ru_kozmino")[
                "portwatch_id"
            ]
        )

    def test_resumable_backfill_idempotent_and_chunk_rollback(self):
        path = self.root / "history.jsonl"
        path.write_text(
            "\n".join(json.dumps(self.observation(m)) for m in (0, 5, 10)) + "\n"
        )
        first = backfill(self.db, path, "digitraffic", self.config, NOW, 2)
        self.assertFalse(first["complete"])
        second = backfill(
            self.db, path, "digitraffic", self.config, "2026-10-13T12:00:00+00:00", 2
        )
        self.assertTrue(second["complete"])
        self.assertEqual(second["rows"], 3)
        self.assertEqual(second["received_at"], NOW)
        backfill(self.db, path, "digitraffic", self.config, NOW, 2)
        self.assertEqual(self.count("raw"), 3)
        bad = self.root / "bad.jsonl"
        bad.write_text(json.dumps(self.observation(15)) + '\n{"mmsi":"bad"}\n')
        with self.assertRaises(ValueError):
            backfill(self.db, bad, "digitraffic", self.config, NOW, 2)
        self.assertEqual(self.count("raw"), 3)

    def test_disabled_archive_source_cannot_import(self):
        with self.assertRaises(ValueError):
            backfill(self.db, self.root / "missing", "dma", self.config, NOW)

    def test_failed_poll_keeps_last_good_cursor(self):
        state = self.root / "state/russian_seaborne_ais.json"
        state.parent.mkdir()
        previous = {
            "last_success_at": "2026-10-12T10:00:00+00:00",
            "watermark_ms": 1791799200000,
            "poll_status": "ok",
        }
        state.write_text(json.dumps(previous))

        def fail(*a):
            raise TimeoutError()

        result = poll(self.root, self.db, self.config, NOW, fetch=fail)
        self.assertEqual(result["poll_status"], "failed")
        self.assertEqual(result["watermark_ms"], previous["watermark_ms"])
        self.assertEqual(result["last_success_at"], previous["last_success_at"])

    def test_new_batch_hash_does_not_duplicate_unchanged_vessel_fix(self):
        row = self.observation(5, raw_response_sha256="a" * 64)
        store_observation(self.db, row, "digitraffic", NOW, {})
        store_observation(
            self.db,
            {**row, "raw_response_sha256": "b" * 64},
            "digitraffic",
            "2026-10-12T12:01:00+00:00",
            {},
        )
        records = self.db.rows("SELECT * FROM raw")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["received_at"], NOW)
        self.assertEqual(
            json.loads(records[0]["payload"])["raw_response_sha256"], "a" * 64
        )

    def test_apparent_exit_not_confirmed_and_no_cargo_estimation(self):
        # Outside port area but still inside configured bounding box.
        rows = [
            self.observation(0, lon=28.81),
            self.observation(5, lon=28.81),
            self.observation(10),
            self.observation(15),
            self.observation(20, lon=28.81),
            self.observation(25, lon=28.81),
        ]
        for row in rows:
            store(self.db, row, "digitraffic", NOW, {})
        report = ais_report(self.root, self.config, self.db, NOW)
        departure = next(e for e in report["events"] if e["type"] == "tanker_departure")
        self.assertFalse(departure["independently_confirmed"])
        self.assertIsNone(departure["cargo_quantity"])
        self.assertEqual(report["daily"][0]["apparent_tanker_exits"], 1)
        self.assertIsNone(report["daily"][0]["confirmed_tanker_departures"])
        reference = dict(
            region_id="ru_primorsk",
            zone="terminal",
            type="tanker_departure",
            timestamp=departure["timestamp"],
            confirmed=True,
            confirmed_at=NOW,
            evidence_url="https://example.test/confirmed",
            reference_id="external-1",
            imo="9628025",
            independent_evidence=True,
            confirmation_basis="Synthetic official port movement record, test only",
        )
        matched = ais_report(self.root, self.config, self.db, NOW, [reference])
        self.assertEqual(matched["regions"][0]["confirmed_tanker_departures"], 1)
        self.assertTrue(
            all(
                r["confirmed_tanker_departures"] is None for r in matched["regions"][1:]
            )
        )
        self.assertIsNone(
            ais_report(
                self.root,
                self.config,
                self.db,
                NOW,
                [{**reference, "independent_evidence": False}],
            )["regions"][0]["confirmed_tanker_departures"]
        )
        self.assertIsNone(
            ais_report(
                self.root,
                self.config,
                self.db,
                NOW,
                [
                    {
                        **reference,
                        "evidence_url": "https://globalfishingwatch.org/vessel/1",
                    }
                ],
            )["regions"][0]["confirmed_tanker_departures"]
        )

    def test_matched_arrival_does_not_confirm_departures_anywhere(self):
        for minute, lon in [
            (0, 28.81),
            (5, 28.81),
            (10, 28.72),
            (15, 28.72),
            (20, 28.81),
            (25, 28.81),
        ]:
            store(self.db, self.observation(minute, lon=lon), "digitraffic", NOW, {})
        reference = dict(
            region_id="ru_primorsk",
            zone="terminal",
            type="tanker_arrival",
            timestamp="2026-10-12T10:10:00Z",
            confirmed=True,
            confirmed_at=NOW,
            evidence_url="https://example.test/port-call",
            reference_id="arrival",
            imo="9628025",
            independent_evidence=True,
            confirmation_basis="Synthetic arrival record",
        )
        result = build(
            self.root, self.config, self.db, NOW, {"poll_status": "ok"}, [reference]
        )
        self.assertEqual(result["ais"]["validation"]["matched"], 1)
        self.assertTrue(
            all(
                r["confirmed_tanker_departures"] is None
                for r in result["ais"]["regions"]
            )
        )
        self.assertTrue(
            all(
                r["confirmed_tanker_departures"] is None for r in result["ais"]["daily"]
            )
        )
        metric = next(
            m for m in result["metrics"] if m["metric"] == "confirmed_tanker_departures"
        )
        self.assertEqual(metric["status"], "unavailable")

    def test_poll_reception_time_is_after_fetch_and_future_fixes_do_not_poison_cursor(
        self,
    ):
        fetched = "2026-10-12T12:01:00+00:00"
        timestamp = 1791806430000  # 12:00:30, after request start
        locations = {
            "type": "FeatureCollection",
            "features": [
                {
                    "mmsi": 273123456,
                    "geometry": {"coordinates": [28.72, 60.34]},
                    "properties": {"timestampExternal": timestamp, "sog": 0.2},
                },
                {
                    "mmsi": 273123457,
                    "geometry": {"coordinates": [0, 0]},
                    "properties": {"timestampExternal": 2500000000000},
                },
            ],
        }
        metadata = []

        def fetch(url, *_):
            value = locations if url.endswith("locations") else metadata
            return json.dumps(value).encode(), value

        result = poll(
            self.root, self.db, self.config, NOW, fetch=fetch, clock=lambda: fetched
        )
        self.assertEqual(result["watermark_ms"], timestamp)
        self.assertEqual(result["last_success_at"], fetched)
        report = ais_report(self.root, self.config, self.db, fetched)
        self.assertEqual(report["rejected_count"], 0)
        self.assertEqual(report["regions"][0]["observed_vessels"], 1)

    def test_conflicting_labels_match_daily_and_regional_unknown_counts(self):
        store(self.db, self.observation(5), "digitraffic", NOW, {})
        store(
            self.db, {**self.observation(10), "ship_type": 70}, "digitraffic", NOW, {}
        )
        report = ais_report(self.root, self.config, self.db, NOW)
        self.assertEqual(report["daily"][0]["unclassified_vessels"], 1)
        self.assertEqual(report["regions"][0]["unclassified_vessels"], 1)
        self.assertIsNone(report["regions"][0]["tanker_vessels"])

    def test_simultaneous_static_types_and_destinations_fail_closed(self):
        for code, destination in [(80, "INDIA"), (70, "CHINA")]:
            store(
                self.db,
                dict(
                    kind="static",
                    timestamp="2026-10-12T10:00:00Z",
                    mmsi="273123456",
                    ship_type=code,
                    destination=destination,
                ),
                "digitraffic",
                NOW,
                {},
            )
        store(
            self.db, {**self.observation(5), "ship_type": None}, "digitraffic", NOW, {}
        )
        result = ais_report(self.root, self.config, self.db, NOW)
        self.assertEqual(result["vessels"][0]["classification"], "unknown")
        self.assertIsNone(result["vessels"][0]["destination"])

    def test_failed_generation_write_keeps_current_pointer(self):
        publish(self.root, {"version": "previous"})
        path = self.root / "data/derived/russian_seaborne/current.json"
        before = path.read_bytes()
        with patch(
            "backend.analytics.russian_seaborne.sync.atomic_write_bytes",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                publish(self.root, {"version": "new"})
        self.assertEqual(path.read_bytes(), before)

    def test_two_ais_sources_do_not_double_count_the_same_area_exit(self):
        for source in ("digitraffic", "aisstream"):
            for minute, lon in [
                (0, 28.81),
                (5, 28.81),
                (10, 28.72),
                (15, 28.72),
                (20, 28.81),
                (25, 28.81),
            ]:
                store(self.db, self.observation(minute, lon=lon), source, NOW, {})
        report = ais_report(self.root, self.config, self.db, NOW)
        self.assertEqual(
            len(
                [
                    e
                    for e in report["events"]
                    if e["type"] == "tanker_departure" and e.get("zone") == "terminal"
                ]
            ),
            2,
        )
        self.assertEqual(report["daily"][0]["apparent_tanker_exits"], 1)
        self.assertEqual(report["regions"][0]["terminal_departures"], 1)

    def test_customs_does_not_attribute_consignment_or_sum_mirrors(self):
        folder = self.root / "data/derived/petroleum_trade"
        (folder / "slices").mkdir(parents=True)
        entries = []
        for source in ("A", "B"):
            rows = [
                dict(
                    source=source,
                    reporter="TR",
                    product="crude",
                    flow="imports",
                    origin_country="RU",
                    partner="RU",
                    value=10,
                ),
                dict(
                    source=source,
                    reporter="TR",
                    product="crude",
                    flow="imports",
                    origin_country=None,
                    partner="RU",
                    value=100,
                ),
            ]
            content = json.dumps({"rows": rows}).encode()
            import hashlib

            sha = hashlib.sha256(content).hexdigest()
            (folder / "slices" / f"{source}.json").write_bytes(content)
            entries.append(
                dict(
                    source=source,
                    reporter="TR",
                    product="crude",
                    flow="imports",
                    unit="tonnes",
                    measure="weight",
                    district="national",
                    partners=["RU"],
                    file=f"slices/{source}.json",
                    sha256=sha,
                )
            )
        (folder / "index.json").write_text(
            json.dumps({"slices": entries, "published_at": NOW})
        )
        report = customs_report(self.root)
        self.assertEqual(len(report["series"]), 2)
        self.assertEqual([s["rows"][0]["value"] for s in report["series"]], [10, 10])
        self.assertEqual([len(s["rows"]) for s in report["series"]], [1, 1])

    def test_missing_model_features_are_null(self):
        self.assertIsNone(nullable(""))
        self.assertIsNone(nullable(float("nan")))
        self.assertEqual(nullable("0"), 0)

    def test_reserved_and_fractional_ais_types_do_not_become_tankers_or_known_types(
        self,
    ):
        for code, expected in [
            (80, "tanker"),
            (86, "tanker"),
            (89, "tanker"),
            (87, "unknown"),
            (88, "unknown"),
            (90, "other"),
            (1, "unknown"),
            (25.5, "unknown"),
            (80.5, "unknown"),
            (255, "unknown"),
        ]:
            row = normalize(
                {**self.observation(5), "ship_type": code}, "aisstream", NOW, "fixture"
            )
            self.assertEqual(row["classification"], expected)

    def test_available_source_with_missing_quantities_does_not_claim_available_quantities(
        self,
    ):
        for value, expected in [(None, "unavailable"), (0, "available")]:
            with (
                patch(
                    "backend.analytics.russian_seaborne.prepare.portwatch_report",
                    return_value={
                        "status": "available",
                        "daily": [{"estimated_tanker_payload_tonnes": value}],
                    },
                ),
                patch(
                    "backend.analytics.russian_seaborne.prepare.customs_report",
                    return_value={
                        "status": "available",
                        "series": [{"rows": [{"value": value}]}],
                    },
                ),
            ):
                result = build(
                    self.root, self.config, self.db, NOW, {"poll_status": "ok"}
                )
            metrics = {r["metric"]: r["status"] for r in result["metrics"]}
            self.assertEqual(metrics["estimated_tanker_payload"], expected)
            self.assertEqual(metrics["confirmed_customs_quantities"], expected)

    def test_backfill_file_modified_during_a_chunk_rolls_back(self):
        path = self.root / "changing.jsonl"
        path.write_text(json.dumps(self.observation(5)) + "\n")
        original_normalize = normalize

        def change_file(*args):
            path.write_text(path.read_text() + "\n")
            return original_normalize(*args)

        with patch(
            "backend.analytics.russian_seaborne.ais.normalize", side_effect=change_file
        ):
            with self.assertRaisesRegex(ValueError, "changed during import"):
                backfill(self.db, path, "digitraffic", self.config, NOW, 1)
        self.assertEqual(self.count("raw"), 0)
        self.assertEqual(self.count("imports"), 0)


if __name__ == "__main__":
    unittest.main()


class VersionPruneTests(unittest.TestCase):
    def test_prunes_old_superseded_versions_only(self):
        import os, time
        from backend.analytics.russian_seaborne.sync import prune_versions

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "versions").mkdir()
            now = time.time()

            def version(name, age_hours):
                f = folder / "versions" / f"{name}.json"
                f.write_text("{}")
                os.utime(f, (now - age_hours * 3600,) * 2)

            for i in range(6):
                version(f"old{i}", 100 + i)  # old0 newest of the old ones
            version("young", 1)  # superseded but inside the grace
            version("current", 500)  # oldest file, but live
            (folder / "current.json").write_text(json.dumps({"revision": "current"}))
            removed = prune_versions(folder, now)
            left = {p.stem for p in (folder / "versions").glob("*.json")}
            self.assertEqual(
                left, {"young", "old0", "old1", "current"}
            )  # newest 3 + live pointer
            self.assertEqual(sorted(removed), [f"old{i}.json" for i in range(2, 6)])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/derived/russian_seaborne"
            (folder / "versions").mkdir(parents=True)
            now = time.time()
            for name, age in (
                ("a", 1000),
                ("b", 900),
                ("c", 800),
                ("d", 700),
                ("e", 600),
                ("f", 500),
            ):
                f = folder / "versions" / f"{name}.json"
                f.write_text("{}")
                os.utime(f, (now - age * 3600,) * 2)
            (folder / "current.json").write_text(json.dumps({"revision": "f"}))
            (root / "state").mkdir()
            (root / "state/russian_seaborne_health.json").write_text(
                json.dumps({"revision": "e"})
            )
            (root / "data/backups/pre/state").mkdir(parents=True)
            (root / "data/backups/pre/state/russian_seaborne_health.json").write_text(
                json.dumps({"revision": "a"})
            )
            prune_versions(folder, now)
            # newest 3 by mtime: f, e, d; plus 'a' (named by a backup). b, c are deleted.
            self.assertEqual(
                {p.stem for p in (folder / "versions").glob("*.json")},
                {"a", "d", "e", "f"},
            )
        # publish() prunes after switching the pointer, never the version it just published.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            revision = publish(root, {"version": 1})
            self.assertTrue(
                (
                    root / "data/derived/russian_seaborne/versions" / f"{revision}.json"
                ).exists()
            )

    def test_missing_pointer_deletes_nothing(self):
        from backend.analytics.russian_seaborne.sync import prune_versions

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "versions").mkdir()
            for i in range(5):
                f = folder / "versions" / f"{i}.json"
                f.write_text("{}")
                import os

                os.utime(f, (0, 0))
            self.assertEqual(prune_versions(folder), [])
            self.assertEqual(len(list((folder / "versions").glob("*.json"))), 5)
