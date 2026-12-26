"""Failure/replay integration tests using archived synthetic API responses."""

import copy
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

from backend.collectors.monitoring import gfw_shipping as shipping
from backend.collectors.monitoring.gfw import Client, RateLimitReached
from backend.collectors.monitoring.gfw_identity import vessel_info_v3
from backend.collectors.monitoring.gfw_shipping_summary import coverage_summary
from tests import test_gfw_shipping as fixtures

FixtureClient = fixtures.FixtureClient


class HistoryTests(unittest.TestCase):
    setUp = fixtures.ShippingTests.setUp
    config_for = fixtures.ShippingTests.config_for

    def run_sync(self, cfg, client, **kwargs):
        return shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now=self.now,
            **kwargs,
        )

    def test_frontend_preparation_reuses_composite_history_and_keeps_latest_events(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        from backend.collectors.monitoring.gfw_shipping_summary import prepare

        cfg = self.config_for("port_visits")
        self.run_sync(cfg, FixtureClient(self.root, {"port_visits": [self.event]}))
        manifest, tables = shipping.load(self.root)
        second = dict(self.region, id="another_region", name="Another region")
        manifest["regions"].append(second)
        rows = []
        for region in (self.region, second):
            for i in range(500):
                at = (
                    datetime(2026, 9, 30, tzinfo=timezone.utc) + timedelta(minutes=i)
                ).isoformat()
                rows.append(
                    dict(
                        tables["revisions"][0],
                        region_id=region["id"],
                        region_sha256=shipping.digest(region),
                        timestamp=at,
                        revision_id=f"{region['id']}-{i:04}",
                        record_id=f"{region['id']}-{i:04}",
                    )
                )
        with patch(
            "backend.collectors.monitoring.gfw_shipping_summary.current_observations",
            return_value=rows,
        ) as resolve:
            entries = prepare(
                self.root,
                self.root / "data/clean/gfw_shipping/versions/test-shards",
                manifest,
                tables,
            )
        self.assertEqual(resolve.call_count, 1)
        for region in (self.region, second):
            data = json.loads((self.root / entries[region["id"]]["path"]).read_text())
            self.assertEqual(data["observation_count"], 500)
            self.assertEqual(len(data["observations"]), 250)
            self.assertEqual(
                data["observations"][0]["revision_id"], f"{region['id']}-0499"
            )
            self.assertEqual(
                data["observations"][-1]["revision_id"], f"{region['id']}-0250"
            )

    def test_completed_window_survives_later_failure_and_preserves_other_scope(self):
        cfg = self.config_for("port_visits", "loitering")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        original = client.events_for

        def fail_second(region, product, *args):
            if product == "loitering":
                raise ValueError("GFW HTTP 500")
            return original(region, product, *args)

        client.events_for = fail_second
        with self.assertRaisesRegex(ValueError, "500"):
            self.run_sync(cfg, client)
        manifest, tables = shipping.load(self.root)
        self.assertEqual(len(tables["coverage"]), 1)
        self.assertEqual(len(tables["revisions"]), 1)
        shipping.validate(self.root, manifest, tables)
        failures = json.loads(
            (self.root / "state/gfw_shipping_failures.json").read_text()
        )
        self.assertEqual(next(iter(failures.values()))["product"], "loitering")

    def test_pending_activity_not_downloaded_again_after_identity_budget_stop(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        original = client.identity
        client.identity = Mock(side_effect=shipping.RequestBudgetReached("budget"))
        self.run_sync(cfg, client)
        self.assertEqual(shipping.load(self.root)[1]["coverage"], [])
        client.identity = original
        self.run_sync(cfg, client)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(len(shipping.load(self.root)[1]["coverage"]), 1)

    def test_activity_saves_without_exhaustive_identity_and_later_enriches(self):
        cfg = self.config_for("port_visits")
        cfg["max_identity_batches"] = 0
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.run_sync(cfg, client)
        _, tables = shipping.load(self.root)
        point = next(r for r in tables["daily"] if r["date"] == "2026-09-30")
        self.assertIsNone(point["value"])
        self.assertEqual(point["unknown_vessel_count"], 1)
        cfg["max_identity_batches"] = 10
        self.run_sync(cfg, client)
        _, tables = shipping.load(self.root)
        point = next(r for r in tables["daily"] if r["date"] == "2026-09-30")
        self.assertEqual(point["value"], 1)
        self.assertEqual(point["unknown_vessel_count"], 0)

    def test_reconcile_dry_run_modified_added_deleted_idempotent_and_reappearance(self):
        cfg = self.config_for("port_visits")
        gone = copy.deepcopy(self.event)
        gone["id"] = "gone"
        client = FixtureClient(self.root, {"port_visits": [self.event, gone]})
        self.run_sync(cfg, client)
        changed = copy.deepcopy(self.event)
        changed["port_visit"]["confidence"] = 2
        added = copy.deepcopy(self.event)
        added["id"] = "new"
        client.records["port_visits"] = [changed, added]
        pointer = self.root / "data/clean/gfw_shipping/current.json"
        before = pointer.read_bytes()
        health = (self.root / "state/gfw_shipping_health.json").read_bytes()
        result = self.run_sync(
            cfg, client, reconcile=("2026-09-30", "2026-09-30"), dry_run=True
        )
        self.assertEqual(result["changes"], {"added": 1, "modified": 1, "removed": 1})
        self.assertEqual(pointer.read_bytes(), before)
        self.assertEqual(
            (self.root / "state/gfw_shipping_health.json").read_bytes(), health
        )
        result = self.run_sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        self.assertEqual(result["changes"], {"added": 1, "modified": 1, "removed": 1})
        manifest, tables = shipping.load(self.root)
        shipping.validate(self.root, manifest, tables)
        self.assertEqual(
            {
                r["source_record_id"]
                for r in shipping.active_rows(manifest, tables["revisions"])
            },
            {"visit-1", "new"},
        )
        self.assertEqual(
            next(r for r in tables["daily"] if r["date"] == "2026-09-30")["value"], 1
        )
        revision_count = len(tables["revisions"])
        result = self.run_sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        self.assertEqual(result["changes"], {"added": 0, "modified": 0, "removed": 0})
        self.assertEqual(len(shipping.load(self.root)[1]["revisions"]), revision_count)
        client.records["port_visits"].append(gone)
        self.run_sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        manifest, tables = shipping.load(self.root)
        shipping.validate(self.root, manifest, tables)
        self.assertIn(
            "gone",
            {
                r["source_record_id"]
                for r in shipping.active_rows(manifest, tables["revisions"])
            },
        )
        self.assertEqual(len(tables["revisions"]), revision_count + 1)

    def test_reconciliation_resumes_only_unfinished_windows(self):
        cfg = self.config_for("port_visits")
        cfg["max_chunks"] = 1
        client = FixtureClient(self.root)
        args = dict(reconcile=("2026-08-01", "2026-08-15"))
        self.run_sync(cfg, client, **args)
        self.run_sync(cfg, client, **args)
        result = self.run_sync(cfg, client, **args)
        self.assertTrue(result["reconciliation"]["finished"])
        self.assertEqual(
            [call[2:] for call in client.calls],
            [
                ("2026-08-01", "2026-08-08"),
                ("2026-08-08", "2026-08-15"),
                ("2026-08-15", "2026-08-16"),
            ],
        )

    def test_coverage_missing_is_not_zero_and_all_regions_reported(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root)
        shipping.sync(
            self.root, cfg, self.regions, token="fixture", client=client, now=self.now
        )
        manifest, tables = shipping.load(self.root)
        summary = coverage_summary(manifest, tables)
        self.assertEqual(len(summary), 18)
        self.assertIsNone(summary[0]["known_tanker_count"])
        self.assertIsNone(summary[0]["unknown_vessel_count"])
        product = summary[0]["products"][0]
        self.assertEqual(product["status"], "partial")
        self.assertEqual(product["covered_days"], 7)
        self.assertTrue(product["missing_periods"])
        self.assertTrue(all(p["value"] is None for p in tables["daily"]))
        shard = json.loads(
            (self.root / manifest["frontend"][self.region["id"]]["path"]).read_text()
        )
        self.assertEqual(shard["coverage"]["products"][0]["covered_days"], 7)

    def test_current_combined_subtypes_and_dimensions_keep_dates(self):
        identity = {
            "combinedSourcesInfo": [
                {
                    "vesselId": "v",
                    "shiptypes": [
                        {
                            "name": "VLCC",
                            "source": "REGISTRY",
                            "yearFrom": 2025,
                            "yearTo": 2026,
                        }
                    ],
                }
            ],
            "selfReportedInfo": [
                {
                    "id": "v",
                    "lengthM": 330,
                    "transmissionDateFrom": "2025-01-01T00:00:00Z",
                    "transmissionDateTo": "2027-01-01T00:00:00Z",
                }
            ],
        }
        result = vessel_info_v3({"id": "v"}, "2026-09-30", identity)
        self.assertEqual(
            (result["vessel_type"], result["vessel_subtype"]), ("tanker", "VLCC")
        )
        self.assertEqual(result["dimensions"][0]["values"]["lengthM"], 330)
        old = vessel_info_v3({"id": "v", "lengthM": 330}, "2024-09-30", identity)
        self.assertEqual(old["vessel_type"], "unknown")
        self.assertEqual(old["dimensions"], [])

    def test_rate_limit_persists_cooldown_without_retrying(self):
        response = SimpleNamespace(status_code=429, headers={"Retry-After": "60"})
        request = Mock(return_value=response)
        client = Client(self.root, "secret", request=request)
        with self.assertRaises(RateLimitReached):
            client.call("GET", "/vessels/v")
        with self.assertRaises(RateLimitReached):
            Client(self.root, "secret", request=request).call("GET", "/vessels/v")
        self.assertEqual(request.call_count, 1)
        self.assertNotIn(
            "secret", (self.root / "state/gfw_rate_limit.json").read_text()
        )

    def test_events_page_resume_uses_archived_pages_and_checks_pagination(self):
        first = {
            "entries": [self.event],
            "total": 2,
            "offset": 0,
            "nextOffset": 1,
            "metadata": {"datasets": ["public-global-port-visits-events:v4.0"]},
        }
        second_event = copy.deepcopy(self.event)
        second_event["id"] = "second"
        second = {
            "entries": [second_event],
            "total": 2,
            "offset": 1,
            "nextOffset": 2,
            "metadata": first["metadata"],
        }
        request = Mock(
            side_effect=[
                SimpleNamespace(
                    status_code=201, headers={}, content=json.dumps(p).encode()
                )
                for p in (first, second)
            ]
        )
        cfg = self.config_for("port_visits")
        client = shipping.ShippingClient(
            self.root, "fixture", max_requests=1, request=request
        )
        with self.assertRaises(shipping.RequestBudgetReached):
            client.events_for(
                self.region, "port_visits", "2026-09-01", "2026-10-01", cfg
            )
        client = shipping.ShippingClient(
            self.root, "fixture", max_requests=1, request=request
        )
        rows, receipts, _ = client.events_for(
            self.region, "port_visits", "2026-09-01", "2026-10-01", cfg
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(receipts), 2)
        self.assertEqual(request.call_count, 2)

    def test_withdrawal_provenance_cannot_target_an_observed_record(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.run_sync(cfg, client)
        manifest, tables = shipping.load(self.root)
        manifest["withdrawals"] = [
            {
                "revision_id": tables["revisions"][0]["revision_id"],
                "query_sha256": shipping.digest(tables["coverage"][0]),
            }
        ]
        with self.assertRaisesRegex(ValueError, "still present"):
            shipping.validate(self.root, manifest, tables)

    def test_failed_pagination_scope_does_not_block_other_regions(self):
        cfg = self.config_for("port_visits")
        cfg["max_chunks"] = 2
        client = FixtureClient(self.root)
        original = client.events_for

        def failed_region(region, *args):
            if region["id"] == self.region["id"]:
                raise ValueError("GFW pagination repeated/missing event ID")
            return original(region, *args)

        client.events_for = failed_region
        manifest = shipping.sync(
            self.root,
            cfg,
            self.regions[:2],
            token="fixture",
            client=client,
            now=self.now,
        )
        self.assertEqual(manifest["failed_scopes"][0]["region_id"], self.region["id"])
        self.assertEqual(
            {q["region_id"] for q in shipping.load(self.root)[1]["coverage"]},
            {"hormuz"},
        )

    def test_interrupted_report_submission_recovers_without_posting_again(self):
        from backend.collectors.monitoring.gfw import BASE
        from backend.common.common import atomic_write_json

        client = FixtureClient(self.root)
        dataset = "public-global-presence:v4.0"
        params = {
            "datasets[0]": "public-global-presence:latest",
            "date-range": "2026-09-30,2026-10-01",
            "format": "JSON",
            "temporal-resolution": "DAILY",
            "spatial-aggregation": "true",
            "group-by": "VESSEL_ID",
        }
        body = {"geojson": self.region["geometry"]}
        payload = {
            "entries": [{dataset: []}],
            "metadata": {
                "dateRange": {"from": "2026-09-30", "to": "2026-10-01"},
                "datasets": [dataset],
                "geometry": self.region["geometry"],
                "filters": [],
                "groupBy": "VESSEL_ID",
                "temporalResolution": "DAILY",
                "spatialAggregation": True,
            },
        }
        receipt = client.archive(payload, "/4wings/last-report")
        atomic_write_json(
            {"params": params, "body": body},
            self.root / "state/gfw_report_pending.json",
        )
        transport = Client(self.root, "fixture", sleep=lambda _: None)
        transport.call = Mock(return_value=(payload, receipt))
        self.assertEqual(
            transport.report(
                self.region, "ais_presence", "2026-09-30", "2026-10-01", self.config
            ),
            [],
        )
        self.assertEqual(transport.call.call_args.args, ("GET", "/4wings/last-report"))
        self.assertTrue(transport.receipts[-1]["source_url"].startswith(BASE))
        self.assertFalse((self.root / "state/gfw_report_pending.json").exists())

    def test_exhausted_request_budget_does_not_create_phantom_pending_report(self):
        request = Mock()
        client = shipping.ShippingClient(
            self.root, "fixture", max_requests=0, request=request
        )
        with self.assertRaises(shipping.RequestBudgetReached):
            client.report(
                self.region, "ais_presence", "2026-09-30", "2026-10-01", self.config
            )
        self.assertFalse((self.root / "state/gfw_report_pending.json").exists())
        request.assert_not_called()

    def test_v2_checkpoint_migrates_and_archived_normalization_is_preserved(self):
        from unittest.mock import patch

        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        with patch.object(shipping, "METHOD", shipping.V2_METHOD):
            self.run_sync(cfg, client)
        self.run_sync(cfg, client)
        manifest, tables = shipping.load(self.root)
        self.assertEqual(len(manifest["scopes"]), 1)
        self.assertEqual(client.calls[-1][2:], ("2026-09-20", "2026-09-27"))
        shipping.validate(self.root, manifest, tables)
        self.assertIn(
            shipping.V2_METHOD, {r["methodology_id"] for r in tables["revisions"]}
        )

    def test_prepared_shards_validate_against_normalized_evidence(self):
        from backend.collectors.monitoring.gfw_shipping_summary import validate_prepared

        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.run_sync(cfg, client)
        manifest, tables = shipping.load(self.root)
        validate_prepared(self.root, manifest, tables)
        path = self.root / manifest["frontend"][self.region["id"]]["path"]
        path.write_text("{}")
        with self.assertRaisesRegex(ValueError, "differs"):
            validate_prepared(self.root, manifest, tables)

    def test_recent_replay_records_withdrawals_without_extra_queries(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.run_sync(cfg, client)
        self.run_sync(cfg, client)  # extend older coverage; next mode refresh
        client.records["port_visits"] = []
        shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now="2026-10-09T12:00:00Z",
        )
        manifest, tables = shipping.load(self.root)
        shipping.validate(self.root, manifest, tables)
        self.assertEqual(shipping.active_rows(manifest, tables["revisions"]), [])
        self.assertEqual(len(manifest["withdrawals"]), 1)
        self.assertTrue(all(row["value"] is None for row in tables["daily"]))

    def test_backfill_skips_history_already_collected_by_reconciliation(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root)
        self.run_sync(cfg, client)
        self.run_sync(cfg, client, reconcile=("2026-09-20", "2026-09-26"))
        before = len(client.calls)
        manifest = self.run_sync(cfg, client)
        self.assertEqual(len(client.calls), before)
        self.assertEqual(next(iter(manifest["scopes"].values()))["start"], "2026-09-20")

    def test_interruption_is_explicit_and_completed_windows_survive(self):
        cfg = self.config_for("port_visits", "loitering")
        client = FixtureClient(self.root)
        original = client.events_for

        def interrupt(region, product, *args):
            if product == "loitering":
                raise KeyboardInterrupt()
            return original(region, product, *args)

        client.events_for = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_sync(cfg, client)
        self.assertEqual(len(shipping.load(self.root)[1]["coverage"]), 1)
        health = json.loads((self.root / "state/gfw_shipping_health.json").read_text())
        self.assertEqual(health["poll_status"], "partial")
        self.assertIn("Interrupted", health["detail"])

    def test_pending_window_resumes_after_calendar_rollover(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        original = client.identity
        client.identity = Mock(side_effect=shipping.RequestBudgetReached("budget"))
        self.run_sync(cfg, client)
        client.identity = original
        shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now="2026-10-09T12:00:00Z",
        )
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(
            shipping.load(self.root)[1]["coverage"][0]["end"], "2026-10-04"
        )

    def test_identity_entitlement_failure_keeps_activity_and_unknown_types(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        client.identity = Mock(side_effect=ValueError("GFW HTTP 403"))
        manifest = self.run_sync(cfg, client)
        _, tables = shipping.load(self.root)
        self.assertEqual(manifest["identity_enrichment"]["status"], "unavailable")
        self.assertEqual(len(tables["coverage"]), 1)
        self.assertEqual(tables["revisions"][0]["vessel_type"], "unknown")
        self.assertIsNone(
            next(p for p in tables["daily"] if p["date"] == "2026-09-30")["value"]
        )

    def test_scoped_sync_preserves_unloaded_partitions_and_frontend(self):
        from backend.collectors.monitoring.gfw_shipping_summary import validate_prepared

        cfg = self.config_for("port_visits")
        other = self.regions[1]
        shipping.sync(
            self.root,
            cfg,
            [self.region, other],
            token="fixture",
            client=FixtureClient(self.root, {"port_visits": [self.event]}),
            now=self.now,
        )
        before, _ = shipping.load(self.root)
        untouched = {
            name: {
                key: value
                for key, value in before["files"][name]["partitions"].items()
                if key.startswith(other["id"] + "/")
            }
            for name in ("revisions", "daily")
        }
        shard = before["frontend"][other["id"]]
        _, selected = shipping.load(self.root, {self.region["id"]})
        self.assertEqual({self.region["id"]}, selected.loaded_regions)
        self.assertTrue(
            all(r["region_id"] == self.region["id"] for r in selected["revisions"])
        )
        reads = []
        from backend.collectors.monitoring.gfw_shipping_partitions import (
            read as original_read,
        )

        def read(root, entry, region_ids=None):
            if entry.get("path"):
                reads.append(entry["path"])
            return original_read(root, entry, region_ids)

        with patch(
            "backend.collectors.monitoring.gfw_shipping_partitions.read",
            side_effect=read,
        ):
            self.run_sync(cfg, FixtureClient(self.root, {"port_visits": [self.event]}))
        for part in untouched["revisions"].values():
            self.assertNotIn(part["path"], reads)
        after, full = shipping.load(self.root)
        for name, parts in untouched.items():
            self.assertEqual(
                parts,
                {
                    key: value
                    for key, value in after["files"][name]["partitions"].items()
                    if key.startswith(other["id"] + "/")
                },
            )
        self.assertEqual(shard, after["frontend"][other["id"]])
        shipping.validate(self.root, after, full)
        validate_prepared(self.root, after, full)
        # Advancing the clock updates small untouched shards without changing
        # their retained ledgers; full derivation must still reproduce them.
        shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=FixtureClient(self.root, {"port_visits": [self.event]}),
            now="2026-10-10T12:00:00Z",
        )
        later, full = shipping.load(self.root)
        shipping.validate(self.root, later, full)
        validate_prepared(self.root, later, full)

    def test_compressed_snapshots_round_trip_and_reuse_unchanged_ledger(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.run_sync(cfg, client)
        manifest, tables = shipping.load(self.root)
        first = dict(manifest["files"]["revisions"])
        self.assertEqual(first["encoding"], "partitioned-json-v1")
        part = next(iter(first["partitions"].values()))
        self.assertEqual((self.root / part["path"]).read_bytes()[:2], b"\x1f\x8b")
        shipping.validate(self.root, manifest, tables)
        shipping.publish(self.root, manifest, tables)
        self.assertEqual(manifest["files"]["revisions"], first)
        # Older JSON generations remain readable without changing their raw evidence.
        from backend.common.common import atomic_write_json

        path = self.root / part["path"]
        plain = path.with_suffix(".json")
        atomic_write_json(tables["revisions"], plain)
        manifest["files"]["revisions"] = {
            "path": str(plain.relative_to(self.root)),
            "sha256": shipping.digest(plain.read_bytes()),
        }
        atomic_write_json(manifest, self.root / "data/clean/gfw_shipping/current.json")
        old_manifest, old_tables = shipping.load(self.root)
        self.assertEqual(old_tables, tables)
        shipping.validate(self.root, old_manifest, old_tables)

        from backend.collectors.monitoring.gfw_shipping_store import migrate

        self.assertTrue(migrate(self.root))
        migrated, retained = shipping.load(self.root)
        self.assertEqual(
            migrated["files"]["revisions"]["encoding"], "partitioned-json-v1"
        )
        self.assertEqual(retained, old_tables)
        self.assertTrue(plain.is_file())

    def test_yanbu_audit_reports_candidates_without_confirming_movements(self):
        from backend.analytics.tanker_activity.audit_gfw import audit

        event = copy.deepcopy(self.event)
        event["port_visit"]["intermediateAnchorage"]["name"] = "Yanbu"
        self.run_sync(
            self.config_for("port_visits"),
            FixtureClient(self.root, {"port_visits": [event]}),
        )
        with patch(
            "backend.analytics.tanker_activity.core.load_config",
            return_value={
                "zone_snapshots": {
                    zone: {
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [
                                [[37, 23], [39, 23], [39, 25], [37, 25], [37, 23]]
                            ],
                        }
                    }
                    for zone in ("yanbu_crude_terminal", "yanbu_anchorage")
                }
            },
        ):
            report = audit(self.root)
        self.assertEqual(report["nearby_port_visit_candidates"], 1)
        self.assertEqual(report["confirmed_reference_movements"], 0)
        self.assertFalse(
            report["candidates"][0]["usable_as_confirmed_movement_reference"]
        )
        self.assertTrue(
            (self.root / "reports/tanker_activity_gfw_audit.json").is_file()
        )
