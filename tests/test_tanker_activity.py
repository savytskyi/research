"""Synthetic contract scenarios; never published as real Yanbu observations."""

import asyncio
import hashlib
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.analytics.tanker_activity.core import (
    Evidence,
    database,
    digest,
    imo_number,
    load_config,
    normalize,
    permission,
    replay,
    stamp,
    store,
    validate_movements,
)
from backend.analytics.tanker_activity.sync import import_file, process, publish
from backend.analytics.tanker_activity import stream, sync
import backend.storage as storage
from backend.analytics.tanker_activity.sanctions import (
    EVIDENCE,
    parse_ofac,
    parse_uk,
    payload_path,
    refresh,
    save_list,
    screen,
)

ROOT = Path(__file__).resolve().parents[1]
RECEIVED = "2026-10-10T12:00:00+00:00"
ASOF = "2026-10-10T12:10:00+00:00"


def synthetic_config():
    config = json.loads((ROOT / "config/tanker_activity.json").read_text())
    zones = {}
    for key, west, east in [
        ("terminal_zone", 38.22, 38.25),
        ("anchorage_zone", 38.18, 38.21),
    ]:
        zone_id = config["regions"][0][key]
        ring = [
            [west, 23.92],
            [east, 23.92],
            [east, 23.96],
            [west, 23.96],
            [west, 23.92],
        ]
        zones[zone_id] = dict(
            id=zone_id, geometry=dict(type="Polygon", coordinates=[ring])
        )
    config["zone_snapshots"] = zones
    config["source_permissions"]["aisstream"] = dict(
        enabled=True,
        storage_allowed=True,
        redistribution_allowed=False,
        internal_use_authorized=True,
        use_basis="user_authorized_private_research",
        rights_reference="synthetic-test",
    )
    return config


def observation(minute, zone="terminal", **extra):
    coords = {
        "terminal": (23.942, 38.235),
        "anchorage": (23.94, 38.195),
        "outside": (23.90, 38.23),
    }
    lat, lon = coords[zone]
    return dict(
        timestamp=f"2026-10-10T10:{minute:02}:00+00:00",
        mmsi="403123456",
        imo="9628025",
        ship_type=80,
        latitude=lat,
        longitude=lon,
        speed=0.2,
        **extra,
    )


def raws(payloads, received=RECEIVED):
    return [
        {
            "id": digest(p),
            "source": "local_receiver",
            "payload": json.dumps(p),
            "received_at": received,
        }
        for p in payloads
    ]


class TankerActivityTest(unittest.TestCase):
    def setUp(self):
        self.config = synthetic_config()

    def trip(self, zone="terminal"):
        return [
            observation(0, "outside"),
            observation(5, "outside"),
            observation(10, zone),
            observation(15, zone),
            observation(20, "outside"),
            observation(25, "outside"),
        ]

    def run_replay(self, payloads):
        return replay(raws(payloads), self.config, ASOF)

    def test_trip_brackets_and_repeatable_replay(self):
        payloads = self.trip()
        a = self.run_replay(payloads)
        b = self.run_replay(list(reversed(payloads)))
        self.assertEqual(a, b)
        e = [e for e in a["events"] if e["type"].startswith("tanker_")]
        self.assertEqual(["tanker_arrival", "tanker_departure"], [x["type"] for x in e])
        self.assertEqual("2026-10-10T10:05:00+00:00", e[0]["time_bracket"][0])
        self.assertFalse(e[0]["terminal_call_verified"])
        self.assertEqual(1, a["regions"][0]["terminal_arrivals"])

    def test_anchorage_dwell_and_censoring(self):
        r = self.run_replay([observation(0, "anchorage"), observation(10, "anchorage")])
        self.assertEqual([], r["events"])
        self.assertAlmostEqual(1 / 6, r["visits"][0]["observed_dwell_hours"], places=4)
        self.assertTrue(r["visits"][0]["left_censored"])
        self.assertTrue(r["visits"][0]["right_censored"])

    def test_unknown_vessels_not_tankers_and_missing_is_not_zero(self):
        payloads = self.trip()
        for p in payloads:
            p["ship_type"] = 0
        r = self.run_replay(payloads)
        self.assertEqual([], r["visits"])
        self.assertEqual(0, r["regions"][0]["tanker_vessels"])
        empty = self.run_replay([])["regions"][0]
        self.assertIsNone(empty["terminal_arrivals"])
        self.assertIsNone(empty["tanker_presence"])
        self.assertIsNone(empty["classification_fraction"])

    def test_gap_breaks_transition_and_dwell(self):
        payloads = [
            observation(0, "outside"),
            observation(5, "outside"),
            observation(30),
            observation(35),
        ]
        r = self.run_replay(payloads)
        self.assertEqual(["reception_gap"], [e["type"] for e in r["events"]])
        self.assertTrue(r["visits"][0]["left_censored"])
        self.assertEqual(0, r["regions"][0]["terminal_arrivals"])

    def test_single_fix_high_speed_and_invalid_fix_do_not_confirm(self):
        self.assertFalse(
            self.run_replay(
                [observation(0, "outside"), observation(5), observation(10, "outside")]
            )["visits"]
        )
        payloads = self.trip()
        payloads[2]["speed"] = 15
        self.assertFalse(self.run_replay(payloads)["visits"])
        payloads[2]["latitude"] = 91
        self.assertEqual(1, len(self.run_replay(payloads)["rejected"]))

    def test_conflicting_fixes_and_changed_imo_break_continuity(self):
        payloads = self.trip()
        payloads.append(observation(10, "anchorage"))
        self.assertFalse(self.run_replay(payloads)["visits"])
        payloads = self.trip()
        payloads[3]["imo"] = "9270555"
        self.assertFalse(self.run_replay(payloads)["visits"])

    def test_asof_filters_late_identity_no_lookahead(self):
        positions = self.trip()
        for p in positions:
            p.pop("ship_type")
            p.pop("imo")
        static = dict(
            timestamp="2026-10-10T09:59:00+00:00",
            kind="static",
            mmsi="403123456",
            imo="9628025",
            ship_type=80,
        )
        rr = raws(positions) + raws([static], "2026-10-11T12:00:00+00:00")
        self.assertFalse(replay(rr, self.config, ASOF)["visits"])
        rr[-1]["received_at"] = RECEIVED
        self.assertEqual(1, len(replay(rr, self.config, ASOF)["visits"]))
        static["timestamp"] = "2026-10-10T11:00:00+00:00"
        self.assertFalse(
            replay(raws(positions + [static]), self.config, ASOF)["visits"]
        )
        static["timestamp"] = "2026-10-10T09:59:00+00:00"
        positions[2]["imo"] = (
            "9628026"  # Invalid explicit ID must not acquire cached IMO.
        )
        r = replay(raws(positions + [static]), self.config, ASOF)
        self.assertIsNone(
            next(
                p["imo"]
                for p in r["positions"]
                if p["timestamp"].endswith("10:10:00+00:00")
            )
        )

    def test_static_ais_message_never_creates_position_from_metadata(self):
        self.assertEqual(
            "2026-10-10T10:00:00.123456+00:00",
            stamp("2026-10-10 10:00:00.1234567 +0000 UTC").isoformat(),
        )
        p = {
            "MessageType": "ShipStaticData",
            "MetaData": {
                "MMSI": 403123456,
                "time_utc": "2026-10-10 10:00:00 UTC",
                "Latitude": 23.94,
                "Longitude": 38.23,
            },
            "Message": {
                "ShipStaticData": {
                    "UserID": 403123456,
                    "Type": 80,
                    "ImoNumber": 9628025,
                    "MaximumStaticDraught": 25.5,
                }
            },
        }
        r = normalize(p, "aisstream", RECEIVED, "sample")
        self.assertEqual("static", r["kind"])
        self.assertNotIn("latitude", r)
        self.assertIsNone(r["draught_m"])
        p["MessageType"] = "PositionReport"
        p["Message"]["PositionReport"] = {
            "UserID": 403123456,
            "Sog": 102.3,
            "TrueHeading": 511,
            "Cog": 360,
            "Latitude": 23.94,
            "Longitude": 38.23,
        }
        r = normalize(p, "aisstream", RECEIVED, "sample")
        self.assertIsNone(r["speed"])
        self.assertIsNone(r["heading"])
        self.assertIsNone(r["course"])

    def test_draught_change_experimental_and_same_imo_required(self):
        a, b = observation(10), observation(15)
        a["draught_m"], b["draught_m"] = 10, 11
        result = self.run_replay([a, b])
        e = result["events"][0]
        self.assertEqual("experimental_draught_change", e["type"])
        self.assertEqual(1, e["change_m"])
        self.assertIsNone(e["cargo_volume"])
        b["imo"] = "invalid"
        self.assertFalse(self.run_replay([a, b])["events"])

    def test_dated_configured_route_and_no_automatic_deviation(self):
        payloads = [observation(10), observation(15)]
        self.assertFalse(self.run_replay(payloads)["events"])
        self.config["route_corridors"] = [
            {
                "id": "sample",
                "mmsi": "403123456",
                "start": "2026-10-10T09:00:00Z",
                "end": "2026-10-10T11:00:00Z",
                "reference": "https://example.test/expected-route",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [38.1, 23.85],
                            [38.15, 23.85],
                            [38.15, 23.9],
                            [38.1, 23.9],
                            [38.1, 23.85],
                        ]
                    ],
                },
            }
        ]
        self.assertEqual(2, len(self.run_replay(payloads)["events"]))

    def test_archive_formats_timezone_and_imo(self):
        self.assertEqual("9628025", imo_number("IMO9628025"))
        self.assertIsNone(imo_number("9628026"))
        p = {
            "MMSI": "403123456",
            "BaseDateTime": "2026-10-10T10:00:00",
            "LAT": "23.94",
            "LON": "38.23",
            "VesselType": "80",
            "Draft": "12",
        }
        self.assertEqual(12, normalize(p, "noaa", RECEIVED, "sample")["draught_m"])
        p = {
            "MMSI": "403123456",
            "# Timestamp": "10/10/2026 10:00:00",
            "Latitude": "23.94",
            "Longitude": "38.23",
            "Ship type": "Tanker",
        }
        self.assertEqual(
            "tanker", normalize(p, "dma", RECEIVED, "sample")["classification"]
        )

    def test_permissions_idempotency_and_versions(self):
        private = permission(self.config, "aisstream")
        self.assertTrue(private["enabled"])
        self.assertFalse(private["redistribution_allowed"])
        with self.assertRaises(ValueError):
            permission(self.config, "dma")
        blocked = copy.deepcopy(self.config)
        blocked["source_permissions"]["aisstream"]["internal_use_authorized"] = False
        with self.assertRaises(ValueError):
            permission(blocked, "aisstream")
        blocked["source_permissions"]["aisstream"]["internal_use_authorized"] = True
        blocked["source_permissions"]["aisstream"]["storage_allowed"] = False
        with self.assertRaises(ValueError):
            permission(blocked, "aisstream")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = database(root / "evidence.sqlite")
            p = observation(10)
            store(
                db,
                p,
                "local_receiver",
                RECEIVED,
                {"rights_reference": "synthetic-test"},
            )
            store(
                db,
                p,
                "local_receiver",
                RECEIVED,
                {"rights_reference": "synthetic-test"},
            )
            self.assertEqual(1, db.rows("SELECT count(*) AS n FROM raw")[0]["n"])
            result = process(root, self.config, db, ASOF)
            revision = publish(root, result)
            saved = (root / "data/derived/tanker_activity/current.json").read_bytes()
            publish(
                root,
                process(root, self.config, db, "2026-10-10T09:00:00Z"),
                current=False,
            )
            self.assertEqual(
                saved, (root / "data/derived/tanker_activity/current.json").read_bytes()
            )
            self.assertTrue(
                (
                    root / f"data/derived/tanker_activity/versions/{revision}.json"
                ).exists()
            )
            db.close()

    def test_evidence_lives_in_physical_storage_and_holds_no_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = database(
                root / "data/raw/tanker_activity/evidence.sqlite"
            )  # legacy path names its application root
            self.assertIsInstance(db, Evidence)
            self.assertEqual((db.root, db.name), (root, "physical"))
            self.assertFalse(
                (root / "data/raw").exists()
            )  # the SQLite file is never created or opened
            store(
                db,
                observation(10),
                "local_receiver",
                RECEIVED,
                {"rights_reference": "synthetic-test"},
            )
            with patch(
                "backend.analytics.tanker_activity.stream.utcnow",
                return_value="2026-10-10T12:00:00+00:00",
            ):
                stream.reception(db, "connected", "synthetic")
                stream.reception(db, "disconnected", None)
            # Nothing is held between operations: another writer of the physical database gets in at once.
            with storage.for_root(root).write("physical") as con:
                self.assertEqual(
                    1, con.execute("SELECT count(*) FROM raw").fetchone()[0]
                )
            with patch(
                "backend.analytics.tanker_activity.stream.utcnow",
                return_value="2026-10-10T13:00:00+00:00",
            ):
                stream.reception(db, "stopped")  # after the cutoff: not in the log
            log = process(root, self.config, db, ASOF.replace("12:10", "12:59"))[
                "reception_log"
            ]
            self.assertEqual(
                [(r["id"], r["state"], r["detail"]) for r in log],
                [(1, "connected", "synthetic"), (2, "disconnected", None)],
            )

    def test_stream_stores_messages_with_their_rights(self):
        # Regression: stream() referred to run()'s ``rights`` and every message failed with a NameError that the
        # reconnect loop recorded as a disconnect, so nothing was ever stored.
        frames = [
            json.dumps({"MessageType": "SubscriptionConfirmation", "Message": {}}),
            json.dumps({"MessageType": "PositionReport", "Message": observation(10)}),
        ]

        class Socket:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def send(self, message):
                pass

            async def __aiter__(self):
                for frame in frames:
                    yield frame

        class Pacing:
            def __init__(self, *args, **kwargs):
                pass

            def acquire(self):
                pass

        async def stop(_delay):
            raise asyncio.CancelledError

        rights = {"rights_reference": "synthetic-test"}
        subscription = {"FilterMessageTypes": ["PositionReport"]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.dict("os.environ", {"DATA_SOURCE_AISSTREAM_ENABLED": "true"}),
                patch.object(stream, "Quota", Pacing),
                patch.object(stream.asyncio, "sleep", stop),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    asyncio.run(
                        stream.stream(
                            lambda *a, **k: Socket(), subscription, rights, root
                        )
                    )
            db = database(root)
            stored = db.rows("SELECT source, rights FROM raw")
            states = [
                r["state"] for r in db.rows("SELECT state FROM reception ORDER BY id")
            ]
            db.close()
        self.assertEqual(
            [("aisstream", rights)],
            [(r["source"], json.loads(r["rights"])) for r in stored],
        )
        self.assertEqual(
            ["connecting", "connected", "subscribed", "disconnected"], states
        )

    def test_import_file_batches_are_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "fixture.jsonl"
            path.write_text(
                "\n".join(
                    json.dumps(p)
                    for p in [observation(10), observation(15), observation(10)]
                )
            )
            db = database(root)
            with patch.object(sync, "IMPORT_BATCH", 2):
                self.assertEqual(
                    3, import_file(db, path, "aisstream", self.config, RECEIVED)
                )
                self.assertEqual(
                    3, import_file(db, path, "aisstream", self.config, RECEIVED)
                )
            self.assertEqual(2, db.rows("SELECT count(*) AS n FROM raw")[0]["n"])
            stored = db.rows("SELECT * FROM raw ORDER BY id")
            self.assertEqual(
                json.loads(stored[0]["payload"]),
                next(
                    p
                    for p in (observation(10), observation(15))
                    if digest({"source": "aisstream", "payload": p}) == stored[0]["id"]
                ),
            )

    def test_reference_validation_one_to_one(self):
        r = self.run_replay(self.trip())
        ref = {
            "reference_id": "synthetic-test-only",
            "confirmed": True,
            "evidence_url": "https://example.test/fixture",
            "confirmed_at": RECEIVED,
            "region_id": "yanbu",
            "zone": "terminal",
            "imo": "9628025",
            "type": "tanker_arrival",
            "timestamp": "2026-10-10T10:11:00Z",
        }
        v = validate_movements(r, [ref, dict(ref, reference_id="second")])
        self.assertEqual(1, v["matched"])
        self.assertEqual(60, v["checks"][0]["error_seconds"])
        self.assertIsNone(validate_movements(r, [])["recall"])
        self.assertEqual(
            0,
            validate_movements(r, [dict(ref, confirmed_at="2026-10-11T12:00:00Z")])[
                "reference_count"
            ],
        )
        with self.assertRaises(ValueError):
            validate_movements(r, [dict(ref, confirmed=False)])

    def test_distant_archive_does_not_create_yanbu_gaps(self):
        payloads = self.trip()
        for p in payloads:
            p["latitude"], p["longitude"] = 40, -70
        self.assertEqual([], self.run_replay(payloads)["events"])
        self.assertEqual(
            0, self.run_replay(payloads)["regions"][0]["observation_count"]
        )

    def test_saved_config_pins_geometry_and_failed_publish_preserves_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "saved-config.json"
            path.write_text(json.dumps(self.config))
            self.assertEqual(self.config, load_config(root, path))
            r = self.run_replay(self.trip())
            r["reception_log"] = []
            publish(root, r)
            current = root / "data/derived/tanker_activity/current.json"
            before = current.read_bytes()
            with patch(
                "backend.analytics.tanker_activity.sync.atomic_json",
                side_effect=OSError("disk full"),
            ):
                with self.assertRaises(OSError):
                    publish(root, r)
            self.assertEqual(before, current.read_bytes())


UK = b"Report Date: sample\nUnique ID,Designation Type,IMO number,Name 6,Regime Name\nTEST1,Ship,IMO9628025,SYNTHETIC,test\nTEST1,Ship,IMO9628025,SYNTHETIC ALIAS,test\nTEST2,Entity,9270555,NOT A VESSEL,test\n"
OFAC = b'<sdnList xmlns="urn:test"><sdnEntry><uid>123</uid><sdnType>Vessel</sdnType><lastName>SYNTHETIC</lastName><idList><id><idType>Vessel Registration Identification</idType><idNumber>IMO 9628025</idNumber></id></idList></sdnEntry></sdnList>'


class SanctionsTest(unittest.TestCase):
    def test_official_formats_vessels_only_and_schema_fail_closed(self):
        self.assertEqual(1, len(parse_uk(UK)))
        self.assertEqual("9628025", parse_ofac(OFAC)[0]["imo"])
        with self.assertRaises(ValueError):
            parse_uk(b"<html>service unavailable</html>")
        with self.assertRaises(ValueError):
            parse_ofac(b"<sdnList/>")

    def test_asof_snapshots_exact_matching_and_outage(self):
        cfg = synthetic_config()
        result = replay(raws([observation(10)]), cfg, ASOF)
        with tempfile.TemporaryDirectory() as tmp:
            db = database(Path(tmp) / "db")
            save_list(
                db,
                "uk",
                UK,
                "2026-10-10T12:00:00+00:00",
                "https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv",
            )
            self.assertEqual(1, len(screen(db, result)["matches"]))
            earlier = dict(result, as_of="2026-10-10T11:00:00+00:00")
            self.assertEqual([], screen(db, earlier)["matches"])
            with patch("urllib.request.urlopen", side_effect=OSError("offline")):
                status = refresh(db, cfg, "2026-10-12T12:00:00+00:00")
            self.assertEqual("refresh_failed", status["uk"]["status"])
            self.assertEqual(1, len(screen(db, result)["matches"]))
            db.close()

    def test_a_list_larger_than_the_light_memory_limit_is_kept_once_as_an_evidence_file(
        self,
    ):
        # The official UK list is ~50 MB. Kept whole in a row, every checkpoint of the table rewrote all stored lists
        # and failed at ~23 of them (2026-12-08): the raw list is an evidence file named by its SHA-256, the row keeps
        # the reference, and an unchanged re-fetch adds a small row but no second copy.
        cfg = synthetic_config()
        result = replay(raws([observation(10)]), cfg, ASOF)
        big = UK + b"\n" * (80 * 2**20)
        sha = hashlib.sha256(big).hexdigest()
        url = "https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv"
        with tempfile.TemporaryDirectory() as tmp:
            db = database(Path(tmp) / "db")
            with patch(
                "backend.analytics.tanker_activity.sanctions.parse_uk",
                return_value=parse_uk(UK),
            ):
                save_list(db, "uk", big, "2026-10-10T12:00:00+00:00", url)
                save_list(db, "uk", big, "2026-10-11T12:00:00+00:00", url)
            with db.read() as con:
                self.assertEqual(
                    [(None, sha), (None, sha)],
                    con.execute(
                        "SELECT payload, payload_sha256 FROM sanctions ORDER BY fetched_at"
                    ).fetchall(),
                )
            files = list((db.root / EVIDENCE / "uk").iterdir())
            self.assertEqual([sha], [f.name for f in files])
            self.assertEqual(big, files[0].read_bytes())
            self.assertEqual(1, len(screen(db, result)["matches"]))
            self.assertEqual(
                "2026-10-10T12:00:00+00:00",
                screen(db, result)["coverage"]["uk"]["fetched_at"],
            )  # point in time
            status = refresh(db, cfg, "2026-10-11T13:00:00+00:00")
            self.assertEqual("cached", status["uk"]["status"])
            db.close()

    def test_a_payload_stored_in_a_row_before_the_migration_moves_to_its_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = database(Path(tmp) / "db")
            with db.write() as con:
                con.execute(
                    "INSERT INTO sanctions (id, authority, fetched_at, source_url, payload, entries) VALUES "
                    "('old','uk','2026-10-09T12:00:00+00:00','u',?,'[]')",
                    [UK],
                )
            save_list(db, "uk", UK, "2026-10-10T12:00:00+00:00", "u")
            sha = hashlib.sha256(UK).hexdigest()
            with db.read() as con:
                self.assertEqual(
                    [("old", None, sha)],
                    con.execute(
                        "SELECT id, payload, payload_sha256 FROM sanctions WHERE id = 'old'"
                    ).fetchall(),
                )
            self.assertEqual(UK, payload_path(db.root, "uk", sha).read_bytes())
            db.close()


if __name__ == "__main__":
    unittest.main()
