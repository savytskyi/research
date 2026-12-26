import copy
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile
from urllib.parse import urlencode

from backend.collectors.monitoring import gfw
from backend.common.common import ROOT
from backend.storage.path_io import atomic_write_bytes
from storage_seed import seed_text, stored_text

FIXTURES = Path(__file__).with_name("synthetic_gfw.json")


def fixture(name):
    return json.loads(FIXTURES.read_text())[name]


class GFWTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = json.loads((ROOT / "config/gfw.json").read_text())
        self.config.pop("history_start", None)
        self.config.pop("max_chunks", None)
        self.zone = dict(
            id="test-port",
            geometry_method="Synthetic test geometry",
            references=["synthetic"],
            geometry=dict(
                type="Polygon",
                coordinates=[
                    [
                        [38.2, 23.9],
                        [38.3, 23.9],
                        [38.3, 24.0],
                        [38.2, 24.0],
                        [38.2, 23.9],
                    ]
                ],
            ),
        )
        self.raw = fixture("events")["entries"][0]
        content = json.dumps(self.raw).encode()
        self.receipt = dict(
            source_url=gfw.BASE + "/events",
            retrieved_at="2026-10-01T12:00:00+00:00",
            raw_path="data/raw/gfw/fixture.json",
            raw_sha256=gfw.digest(content),
        )
        atomic_write_bytes(self.root / self.receipt["raw_path"], content)
        self.identity_receipt = self.archive(fixture("identity"), "/vessels/vessel-1")

    def archive(self, body, endpoint="/events"):
        content = json.dumps(body).encode()
        sha = gfw.digest(content)
        receipt = dict(
            self.receipt,
            raw_path="data/raw/gfw/" + sha + ".json",
            raw_sha256=sha,
            source_url=gfw.BASE + endpoint,
        )
        atomic_write_bytes(self.root / receipt["raw_path"], content)
        return receipt

    def normalized(self, raw=None):
        native = raw or self.raw
        return gfw.normalize(
            native,
            self.archive(native),
            "public-global-port-visits-events:v4",
            self.zone,
            "port_visits",
            96,
            fixture("identity"),
            self.identity_receipt,
        )

    def test_dedup_and_revisions_first_capture(self):
        row = self.normalized()
        ledger = gfw.merge([], [row, row])
        self.assertEqual(len(ledger), 1)
        later = dict(row, retrieved_at="2026-10-02T00:00:00+00:00")
        self.assertEqual(gfw.merge(ledger, [later]), ledger)
        native = copy.deepcopy(self.raw)
        native["port_visit"]["confidence"] = 3
        revised = gfw.merge(ledger, [self.normalized(native)])
        self.assertEqual(len(revised), 2)
        self.assertEqual(revised[1]["supersedes_revision_id"], ledger[0]["revision_id"])
        gfw.validate(self.root, revised)

    def test_exact_classification_no_size_or_name_guess(self):
        for label, subtype in [
            ("TANKER", ""),
            ("CRUDE_OIL_TANKER", "crude_tanker"),
            ("VLCC", "VLCC"),
            ("Suezmax", "Suezmax"),
            ("Aframax", "Aframax"),
        ]:
            result = gfw.classify({"vessel_type": label}, {}, "v", 2026)
            self.assertEqual(result[:2], ("tanker", subtype))
        self.assertEqual(
            gfw.classify({"shipName": "VLCC OIL", "length": 330}, {}, "v", 2026)[0],
            "unknown",
        )
        identity = fixture("identity")
        self.assertEqual(gfw.classify({}, identity, "vessel-1", 2025)[0], "unknown")
        self.assertEqual(
            gfw.classify({"vessel_type": "cargo"}, identity, "vessel-1", 2026)[0],
            "unknown",
        )

    def test_utc_boundaries_and_confidence(self):
        row = self.normalized()
        self.assertEqual(row["observation_date"], "2026-09-19")
        self.assertEqual(row["observation_end_at"], "2026-09-20T21:30:00+00:00")
        rows = gfw.merge([], [row])
        daily = gfw.daily(rows, self.receipt["retrieved_at"])
        self.assertEqual(
            next(r for r in daily if r["metric"] == "tanker_departures")[
                "observation_date"
            ],
            "2026-09-20",
        )
        low = copy.deepcopy(self.raw)
        low["port_visit"]["confidence"] = 2
        metrics = {
            r["metric"]
            for r in gfw.daily(
                gfw.merge([], [self.normalized(low)]), self.receipt["retrieved_at"]
            )
        }
        self.assertNotIn("tanker_arrivals", metrics)
        self.assertNotIn("large_tanker_arrivals", metrics)
        with self.assertRaises(ValueError):
            gfw.timestamp("2026-09-20T12:00:00")

    def test_missing_credentials_no_requests(self):
        client = Mock()
        self.assertIsNone(
            gfw.sync(self.root, self.config, [self.zone], token="", client=client)
        )
        client.report.assert_not_called()
        self.assertFalse((self.root / "data/clean/gfw/current.json").exists())
        self.assertEqual(
            json.loads((self.root / "state/gfw_health.json").read_text())[
                "poll_status"
            ],
            "skipped",
        )

    def test_api_errors_and_retries_no_secret_logging(self):
        for status, attempts in [(401, 1), (403, 1), (429, 1), (500, 3), (302, 1)]:
            request = Mock(return_value=SimpleNamespace(status_code=status))
            client = gfw.Client(
                self.root, "secret", request=request, sleep=lambda n: None
            )
            with self.assertRaisesRegex(ValueError, f"HTTP {status}") as caught:
                client.call("POST", "/events")
            self.assertNotIn("secret", str(caught.exception))
            self.assertEqual(request.call_count, attempts)
            self.assertFalse(request.call_args.kwargs["allow_redirects"])
            (self.root / "state/gfw_rate_limit.json").unlink(missing_ok=True)

    def test_report_schemas_and_matching_filter(self):
        client = gfw.Client(self.root, "fixture")
        client.call = Mock(
            return_value=(fixture("presence"), dict(self.receipt, resolved_datasets=""))
        )
        rows = client.report(
            self.zone, "ais_presence", "2026-09-20", "2026-09-21", self.config
        )
        r = gfw.normalize(*rows[0], self.zone, "ais_presence", 96)
        self.assertEqual(r["vessel_type"], "tanker")
        self.assertEqual(r["observation_at"], "")
        self.assertEqual(r["time_precision"], "day")
        client.call = Mock(
            return_value=(fixture("sar"), dict(self.receipt, resolved_datasets=""))
        )
        rows = client.report(
            self.zone, "sar_unmatched", "2026-09-20", "2026-09-21", self.config
        )
        self.assertEqual(client.call.call_args.args[2]["filters[0]"], "matched='false'")
        r = gfw.normalize(*rows[0], self.zone, "sar_unmatched", 120)
        self.assertEqual(r["ais_match"], "unmatched")
        self.assertEqual(r["vessel_type"], "unknown")
        d = gfw.daily(gfw.merge([], [r]), self.receipt["retrieved_at"])
        self.assertEqual(
            next(v for v in d if v["metric"] == "sar_detection_count")["value"], 2
        )

    def test_verified_live_null_report_is_unknown_not_zero(self):
        payload = {
            "total": 1,
            "limit": None,
            "offset": None,
            "nextOffset": None,
            "metadata": {},
            "entries": [{"public-global-presence:v4.0": None}],
        }
        client = gfw.Client(self.root, "fixture")
        client.call = Mock(
            return_value=(
                payload,
                dict(self.receipt, resolved_datasets="public-global-presence:v4.0"),
            )
        )
        rows = client.report(
            self.zone, "ais_presence", "2026-09-19", "2026-09-26", self.config
        )
        self.assertEqual(rows, [])
        self.assertEqual(gfw.daily(rows, self.receipt["retrieved_at"]), [])
        payload["entries"] = [{"public-global-presence:v4.0": "invalid"}]
        with self.assertRaises(ValueError):
            client.report(
                self.zone, "ais_presence", "2026-09-19", "2026-09-26", self.config
            )

    def test_physical_backfill_resumes_without_replaying_completed_history(self):
        config = dict(
            self.config,
            history_start="2026-08-01",
            chunk_days=7,
            max_chunks=1,
            products={"ais_presence": self.config["products"]["ais_presence"]},
        )
        client = Mock()
        client.receipts = []
        client.report.return_value = []
        for expected in [
            ("2026-09-20", "2026-09-27"),
            ("2026-09-13", "2026-09-20"),
            ("2026-09-06", "2026-09-13"),
        ]:
            gfw.sync(
                self.root,
                config,
                [self.zone],
                token="fixture",
                client=client,
                now="2026-10-01T12:00:00Z",
            )
            self.assertEqual(client.report.call_args.args[2:4], expected)
            gfw.validate_committed(self.root)
        manifest, ledger = gfw.read_generation(self.root)
        self.assertEqual(ledger, [])
        self.assertEqual(
            next(iter(manifest["watermarks"].values()))["start"], "2026-09-06"
        )
        # Every completed query window is logged, so empty days inside it are observed.
        self.assertEqual(
            [(c["start"], c["end"]) for c in manifest["coverage_log"]],
            [
                ("2026-09-20", "2026-09-27"),
                ("2026-09-13", "2026-09-20"),
                ("2026-09-06", "2026-09-13"),
            ],
        )
        self.assertTrue(
            all(
                c["product"] == "ais_presence" and c["queried_at"]
                for c in manifest["coverage_log"]
            )
        )

    def test_pagination_duplicates_and_stall(self):
        client = gfw.Client(self.root, "fixture")
        first = fixture("events")
        first.update(total=2, nextOffset=1)
        second = fixture("events")
        second.update(total=2, offset=1, nextOffset=2)
        client.call = Mock(side_effect=[(first, self.receipt), (second, self.receipt)])
        with self.assertRaisesRegex(ValueError, "repeated"):
            client.events(self.zone, "2026-09-01", "2026-10-01", self.config)
        first["nextOffset"] = 0
        client.call = Mock(return_value=(first, self.receipt))
        with self.assertRaisesRegex(ValueError, "pagination"):
            client.events(self.zone, "2026-09-01", "2026-10-01", self.config)

    def test_zip_and_running_response_rejected(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr("report.json", json.dumps(fixture("presence")))
        self.assertEqual(gfw.decode_response(stream.getvalue()), fixture("presence"))
        client = gfw.Client(self.root, "fixture")
        client.call = Mock(return_value=({"status": "running"}, self.receipt))
        with self.assertRaisesRegex(ValueError, "running report"):
            client.report(
                self.zone, "ais_presence", "2026-09-20", "2026-09-21", self.config
            )

    def test_incremental_atomic_failure_new_zone_and_config(self):
        config = copy.deepcopy(self.config)
        config.update(initial_days=10, revision_days=2, chunk_days=30)
        config["products"] = {"port_visits": config["products"]["port_visits"]}
        client = Mock()
        client.receipts = []
        client.events.return_value = [
            (self.raw, self.receipt, "public-global-port-visits-events:v4")
        ]
        client.identity.return_value = (fixture("identity"), self.identity_receipt)
        first = gfw.sync(
            self.root,
            config,
            [self.zone],
            token="fixture",
            client=client,
            now="2026-10-01T12:00:00Z",
        )
        self.assertEqual(
            client.events.call_args.args[1:3], ("2026-09-17", "2026-09-27")
        )
        client.events.return_value = []
        second = gfw.sync(
            self.root,
            config,
            [self.zone],
            token="fixture",
            client=client,
            now="2026-10-02T12:00:00Z",
        )
        self.assertEqual(
            client.events.call_args.args[1:3], ("2026-09-25", "2026-09-28")
        )
        _, ledger = gfw.read_generation(self.root)
        self.assertEqual(len(ledger), 1)
        pointer = (self.root / "data/clean/gfw/current.json").read_bytes()
        client.events.side_effect = ValueError("fixture API failure")
        with self.assertRaises(ValueError):
            gfw.sync(
                self.root,
                config,
                [self.zone],
                token="fixture",
                client=client,
                now="2026-10-03T12:00:00Z",
            )
        self.assertEqual(
            (self.root / "data/clean/gfw/current.json").read_bytes(), pointer
        )
        client.events.side_effect = None
        client.events.return_value = [
            (self.raw, self.receipt, "public-global-port-visits-events:v4")
        ]
        zone = copy.deepcopy(self.zone)
        zone["id"] = "new-zone"
        gfw.sync(
            self.root,
            config,
            [zone],
            token="fixture",
            client=client,
            now="2026-10-02T12:00:00Z",
        )
        self.assertEqual(
            client.events.call_args.args[1:3], ("2026-09-18", "2026-09-28")
        )

    def test_committed_features_and_withdrawal_guard(self):
        config = copy.deepcopy(self.config)
        config.update(initial_days=30, chunk_days=40)
        config["products"] = {"port_visits": config["products"]["port_visits"]}
        client = Mock()
        client.receipts = []
        client.events.return_value = [
            (self.raw, self.receipt, "public-global-port-visits-events:v4")
        ]
        client.identity.return_value = (fixture("identity"), self.identity_receipt)
        gfw.sync(
            self.root,
            config,
            [self.zone],
            token="fixture",
            client=client,
            now="2026-10-01T12:00:00Z",
        )
        manifest = gfw.validate_committed(self.root)
        pointer = (self.root / "data/clean/gfw/current.json").read_bytes()
        client.events.return_value = []
        with self.assertRaisesRegex(ValueError, "disappeared"):
            gfw.sync(
                self.root,
                config,
                [self.zone],
                token="fixture",
                client=client,
                now="2026-10-02T12:00:00Z",
            )
        self.assertEqual(
            (self.root / "data/clean/gfw/current.json").read_bytes(), pointer
        )
        path = self.root / manifest["files"]["tanker_activity_daily"]["path"]
        seed_text(path, stored_text(path).replace("tanker_arrivals", "invented_metric"))
        with self.assertRaisesRegex(ValueError, "checksum"):
            gfw.validate_committed(self.root)

    def test_sync_all_missing_gfw_still_runs_other_collectors(self):
        from backend.collectors.monitoring import registry

        called = []

        def run(step, timeout):
            called.append(step)
            if step == "fast/collect_gfw.py":
                self.assertIsNone(
                    gfw.sync(self.root, self.config, [self.zone], token="")
                )
                return 20
            return 0

        results = {}
        with (
            patch.dict(
                "os.environ",
                {
                    "DATA_SOURCE_PORTWATCH_ENABLED": "true",
                },
            ),
            patch.object(registry, "SOURCE_CHECKS", ()),
        ):
            self.assertEqual(
                registry.run_fast_pipeline(run, results, root=self.root), []
            )
        self.assertNotIn("fast/validate_gfw.py", called)
        self.assertEqual(results["gfw"]["state"], "permission_required")
        self.assertNotIn("fast/collect_portwatch.py", called)
        self.assertEqual(results["portwatch"]["state"], "permission_required")
        self.assertIn("fast/collect_aramco.py", called)

    def test_zone_validation_and_raw_tamper(self):
        gfw.check_config(self.config, [self.zone])
        zone = copy.deepcopy(self.zone)
        zone["geometry"]["coordinates"][0].pop()
        with self.assertRaises(ValueError):
            gfw.check_config(self.config, [zone])
        ledger = gfw.merge([], [self.normalized()])
        (self.root / ledger[0]["raw_path"]).write_text("tampered")
        with self.assertRaisesRegex(ValueError, "checksum"):
            gfw.validate(self.root, ledger)

    def test_long_and_open_visits_are_in_withdrawal_scope(self):
        config = copy.deepcopy(self.config)
        config.update(initial_days=30, revision_days=2, chunk_days=40)
        config["products"] = {"port_visits": config["products"]["port_visits"]}
        for end in ("2026-09-26T00:00:00Z", None):
            with self.subTest(end=end), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                event = dict(self.raw, start="2026-09-01T00:00:00Z", end=end)
                receipt = self.archive(event)
                # Copy real evidence into the isolated transaction root.
                for r in (receipt, self.identity_receipt):
                    atomic_write_bytes(
                        root / r["raw_path"], (self.root / r["raw_path"]).read_bytes()
                    )
                client = Mock()
                client.receipts = []
                client.events.return_value = [
                    (event, receipt, "public-global-port-visits-events:v4")
                ]
                client.identity.return_value = (
                    fixture("identity"),
                    self.identity_receipt,
                )
                gfw.sync(
                    root,
                    config,
                    [self.zone],
                    token="fixture",
                    client=client,
                    now="2026-10-01T12:00:00Z",
                )
                pointer = (root / "data/clean/gfw/current.json").read_bytes()
                client.events.return_value = []
                with self.assertRaisesRegex(ValueError, "disappeared"):
                    gfw.sync(
                        root,
                        config,
                        [self.zone],
                        token="fixture",
                        client=client,
                        now="2026-10-02T12:00:00Z",
                    )
                self.assertEqual(
                    (root / "data/clean/gfw/current.json").read_bytes(), pointer
                )

    def test_historical_identity_and_registry_classification(self):
        identity = {
            "selfReportedInfo": [
                {
                    "id": "v",
                    "shiptype": "TANKER",
                    "transmissionDateFrom": "2025-06-01T00:00:00Z",
                    "transmissionDateTo": "2026-06-01T00:00:00Z",
                }
            ]
        }
        self.assertEqual(gfw.classify({}, identity, "v", "2020-09-01")[0], "unknown")
        self.assertEqual(gfw.classify({}, identity, "v", "2025-01-01")[0], "unknown")
        self.assertEqual(gfw.classify({}, identity, "v", "2025-09-01")[0], "tanker")
        identity["selfReportedInfo"][0].pop("transmissionDateFrom")
        self.assertEqual(gfw.classify({}, identity, "v", "2025-09-01")[0], "unknown")
        registry = {
            "combinedSourcesInfo": [
                {
                    "vesselId": "v",
                    "registryVesselClass": [
                        {
                            "source": "REGISTRY",
                            "value": "VLCC",
                            "yearFrom": 2025,
                            "yearTo": 2026,
                        }
                    ],
                }
            ]
        }
        self.assertEqual(
            gfw.classify({}, registry, "v", "2026-09-01")[:2], ("tanker", "VLCC")
        )
        self.assertEqual(
            gfw.classify({}, registry, "other", "2026-09-01")[0], "unknown"
        )
        self.assertEqual(gfw.classify({}, registry, "v", "2024-09-01")[0], "unknown")
        registry["combinedSourcesInfo"][0]["registryVesselClass"][0]["value"] = (
            "VLCC|CARGO"
        )
        self.assertEqual(gfw.classify({}, registry, "v", "2026-09-01")[0], "unknown")

    def test_normalized_fields_checked_against_raw_even_after_rehash(self):
        ledger = gfw.merge([], [self.normalized()])
        for field, value in [
            ("mmsi", "999999999"),
            ("vessel_subtype", "VLCC"),
            ("vessel_type", "unknown"),
            ("hours", "99"),
            ("content_sha256", "invalid"),
        ]:
            changed = copy.deepcopy(ledger)
            changed[0][field] = value
            changed[0]["revision_id"] = (
                changed[0]["record_id"]
                + ":"
                + gfw.digest(["", changed[0]["content_sha256"]])
            )
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "disagrees with evidence"),
            ):
                gfw.validate(self.root, changed)
        wrong = self.normalized()
        wrong["native_json"] = json.dumps(dict(self.raw, id="absent-from-raw"))
        with self.assertRaisesRegex(ValueError, "missing from archived"):
            gfw.validate(self.root, gfw.merge([], [wrong]))

    def test_age_calculation_timestamp_is_explicit(self):
        ledger = gfw.merge([], [self.normalized()])
        computed = "2026-10-03T12:00:00+00:00"
        for row in gfw.daily(ledger, computed):
            self.assertEqual(row["age_calculated_at"], computed)
            self.assertEqual(row["retrieved_at"], self.receipt["retrieved_at"])
            expected = (
                gfw.timestamp(computed) - gfw.timestamp(row["age_reference_at"])
            ).total_seconds() / 3600
            self.assertEqual(row["data_age_hours"], expected)
        self.assertEqual(ledger[0]["age_calculated_at"], ledger[0]["retrieved_at"])

    def test_sar_hourly_cells_retained_then_aggregated(self):
        rows = []
        for hour, lat, count in [
            ("00:00", 23.94, 1),
            ("01:00", 23.94, 2),
            ("01:00", 23.95, 1),
        ]:
            native = {
                "date": "2026-09-20 " + hour,
                "lat": lat,
                "lon": 38.23,
                "detections": count,
            }
            rows.append(
                gfw.normalize(
                    native,
                    self.archive(native),
                    "public-global-sar-presence:v4.0",
                    self.zone,
                    "sar_unmatched",
                    120,
                )
            )
        ledger = gfw.merge([], rows + rows)
        self.assertEqual(len(ledger), 3)
        gfw.validate(self.root, ledger)
        self.assertTrue(all(r["time_precision"] == "hour" for r in ledger))
        result = gfw.daily(ledger, self.receipt["retrieved_at"])
        self.assertEqual(
            next(r for r in result if r["metric"] == "sar_detection_count")["value"], 4
        )
        self.assertEqual(ledger[0]["observation_end_at"], "2026-09-20T01:00:00+00:00")

    def test_mixed_products_publish_reload_and_incremental_dedup(self):
        config = copy.deepcopy(self.config)
        config.update(initial_days=30, chunk_days=40)
        client = Mock()
        client.receipts = []
        client.events.return_value = [
            (self.raw, self.receipt, "public-global-port-visits-events:v4")
        ]
        client.identity.return_value = (fixture("identity"), self.identity_receipt)

        def report(zone, product, start, end, settings):
            if product == "ais_presence":
                native = fixture("presence")["entries"][0][
                    "public-global-presence:v4.0"
                ][0]
                dataset = "public-global-presence:v4.0"
            else:
                native = {
                    "date": "2026-09-20 01:00",
                    "lat": 23.94,
                    "lon": 38.23,
                    "detections": 2,
                }
                if product == "sar_matched":
                    native["vessel_id"] = "vessel-1"
                dataset = "public-global-sar-presence:v4.0"
            return [(native, self.archive(native), dataset)]

        client.report.side_effect = report
        for day in ("01", "02"):
            gfw.sync(
                self.root,
                config,
                [self.zone],
                token="fixture",
                client=client,
                now=f"2026-10-{day}T12:00:00Z",
            )
            manifest = gfw.validate_committed(self.root)
            _, ledger = gfw.read_generation(self.root)
            self.assertEqual(len(ledger), 4)
            self.assertIn("sar_observations", manifest["files"])
        pointer = self.root / "data/clean/gfw/current.json"
        manifest["schema_version"] = 2
        pointer.write_text(json.dumps(manifest))
        previous = pointer.read_bytes()
        with self.assertRaisesRegex(ValueError, "explicit migration"):
            gfw.sync(
                self.root,
                config,
                [self.zone],
                token="fixture",
                client=client,
                now="2026-10-03T12:00:00Z",
            )
        self.assertEqual(pointer.read_bytes(), previous)

    def test_report_timeout_polls_without_duplicate_post(self):
        params = {
            "datasets[0]": "public-global-presence:latest",
            "date-range": "2026-09-20,2026-09-21",
            "format": "JSON",
            "temporal-resolution": "DAILY",
            "spatial-aggregation": "true",
            "group-by": "VESSEL_ID",
        }
        running = {"status": "running", "uri": "/v3/4wings/report?" + urlencode(params)}
        complete = fixture("presence")
        complete["metadata"] = {
            "dateRange": {"from": "2026-09-20", "to": "2026-09-21"},
            "datasets": ["public-global-presence:v4.0"],
            "geometry": self.zone["geometry"],
            "groupBy": "VESSEL_ID",
            "temporalResolution": "DAILY",
            "spatialAggregation": True,
            "filters": [],
        }

        def response(body, status=200):
            return SimpleNamespace(
                status_code=status, headers={}, content=json.dumps(body).encode()
            )

        request = Mock(
            side_effect=[response({}, 524), response(running), response(complete)]
        )
        client = gfw.Client(self.root, "fixture", request=request, sleep=lambda _: None)
        rows = client.report(
            self.zone, "ais_presence", "2026-09-20", "2026-09-21", self.config
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            [c.args[0] for c in request.call_args_list], ["POST", "GET", "GET"]
        )
        self.assertTrue(
            request.call_args_list[1].args[1].endswith("/4wings/last-report")
        )
        self.assertEqual(rows[0][1]["request_body"], {"geojson": self.zone["geometry"]})
        for bad in (
            {},
            dict(complete["metadata"], geometry={"type": "Polygon", "coordinates": []}),
        ):
            complete["metadata"] = bad
            request = Mock(side_effect=[response({}, 524), response(complete)])
            client = gfw.Client(
                self.root, "fixture", request=request, sleep=lambda _: None
            )
            with self.assertRaisesRegex(ValueError, "identity unverified"):
                client.report(
                    self.zone, "ais_presence", "2026-09-20", "2026-09-21", self.config
                )

    def test_report_recovery_is_bounded_and_network_timeout_not_reposted(self):
        import requests

        request = Mock(side_effect=requests.Timeout("fixture"))
        client = gfw.Client(self.root, "fixture", request=request, sleep=lambda _: None)
        with self.assertRaises(gfw.ReportPending):
            client.call("POST", "/4wings/report")
        self.assertEqual(request.call_count, 1)
        params = {"datasets[0]": "d", "date-range": "a,b"}
        running = {"status": "running", "uri": "/v3/4wings/report?" + urlencode(params)}
        client.call = Mock(return_value=(running, self.receipt))
        with self.assertRaisesRegex(ValueError, "timed out"):
            client.recover_report(
                params, {}, {"report_poll_attempts": 2, "report_poll_seconds": 1}
            )
        self.assertEqual(client.call.call_count, 2)
        client.call = Mock(
            return_value=(
                {"status": "running", "uri": "/v3/4wings/report?datasets[0]=other"},
                self.receipt,
            )
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            client.recover_report(params, {}, self.config)


if __name__ == "__main__":
    unittest.main()
