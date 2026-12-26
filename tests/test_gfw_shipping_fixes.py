"""Regressions for post-publication recovery and current-cohort semantics."""

import copy
import json
import unittest
from unittest.mock import patch
from tests import test_gfw_shipping as fixtures

FixtureClient = fixtures.FixtureClient
from backend.collectors.monitoring import gfw_shipping as shipping
from backend.collectors.monitoring.gfw_shipping_summary import (
    coverage_summary,
    regional_payload,
)


class ShippingFixTests(unittest.TestCase):
    setUp = fixtures.ShippingTests.setUp
    config_for = fixtures.ShippingTests.config_for

    def sync(self, cfg, client, **kw):
        return shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now=self.now,
            **kw,
        )

    def test_post_publication_interruption_cannot_poison_fresh_reconciliation(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.sync(cfg, client)
        original = shipping.health

        def interrupt(*args, **kw):
            original(*args, **kw)
            if kw.get("successful"):
                raise KeyboardInterrupt()

        selection = dict(reconcile=("2026-09-30", "2026-09-30"))
        with (
            patch.object(shipping, "health", side_effect=interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.sync(cfg, client, **selection)
        execution = shipping.load(self.root)[0]["reconciliation"]["execution_id"]
        before_resume = len(client.calls)
        resumed = self.sync(cfg, client, **selection)
        self.assertEqual(resumed["reconciliation"]["execution_id"], execution)
        self.assertEqual(len(client.calls), before_resume)
        self.assertFalse(
            list((self.root / "state/gfw_shipping/pending").glob("*.json"))
        )
        client.records["port_visits"] = [copy.deepcopy(self.event)]
        client.records["port_visits"][0]["port_visit"]["confidence"] = 2
        before = len(client.calls)
        result = self.sync(cfg, client, **selection)
        self.assertNotEqual(result["reconciliation"]["execution_id"], execution)
        self.assertEqual(len(client.calls) - before, 1)
        self.assertEqual(result["changes"]["modified"], 1)
        self.assertEqual(result["changes"]["removed"], 0)

    def test_current_summary_matches_replacement_cohort_and_table(self):
        cfg = self.config_for("port_visits")
        self.sync(cfg, FixtureClient(self.root, {"port_visits": [self.event]}))
        cfg["products"]["port_visits"]["dataset"] = (
            "public-global-port-visits-events:v5.0"
        )
        event = copy.deepcopy(self.event)
        event["id"] = "replacement"
        event["vessel"]["id"] = "v2"
        self.sync(cfg, FixtureClient(self.root, {"port_visits": [event]}))
        m, t = shipping.load(self.root)
        summary = coverage_summary(m, t)[0]
        self.assertEqual(summary["observed_vessel_count"], 1)
        self.assertEqual(
            regional_payload(m, t, self.region["id"], summary)["observation_count"], 1
        )
        self.assertEqual(
            len(shipping.active_rows(m, t["revisions"])), 2
        )  # Archives retained.

    def test_transport_url_is_not_a_semantic_revision_and_v3_is_reproducible(self):
        cfg = self.config_for("ais_presence")
        native = {"date": "2026-09-30", "vessel_id": "v", "hours": 8}
        client = FixtureClient(self.root, {"ais_presence": [native]})
        row = client.report(
            self.region, "ais_presence", "2026-09-30", "2026-10-01", cfg
        )[0]
        receipt = dict(
            row[1],
            source_url="https://gateway.api.globalfishingwatch.org/v3/4wings/last-report",
        )
        a = shipping.normalize(native, row[1], row[2], self.region, "ais_presence", {})
        b = shipping.normalize(native, receipt, row[2], self.region, "ais_presence", {})
        self.assertEqual(a["content_sha256"], b["content_sha256"])
        self.assertEqual(len(shipping.merge(shipping.merge([], [a]), [b])), 1)
        old_a = shipping.normalize(
            native, row[1], row[2], self.region, "ais_presence", {}, "gfw_shipping_v3"
        )
        old_b = shipping.normalize(
            native, receipt, row[2], self.region, "ais_presence", {}, "gfw_shipping_v3"
        )
        self.assertNotEqual(old_a["content_sha256"], old_b["content_sha256"])

    def test_month_partitions_and_unaffected_frontend_are_reused(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.sync(cfg, client)
        self.sync(cfg, client, reconcile=("2026-08-01", "2026-08-01"))
        m, t = shipping.load(self.root)
        before = copy.deepcopy(m["files"]["revisions"])
        daily_before = copy.deepcopy(m["files"]["daily"])
        client.records["port_visits"][0] = copy.deepcopy(self.event)
        client.records["port_visits"][0]["port_visit"]["confidence"] = 2
        self.sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        m, t = shipping.load(self.root)
        self.assertEqual(m["files"]["revisions"]["encoding"], "partitioned-json-v1")
        self.assertNotEqual(m["files"]["revisions"], before)
        for key, entry in daily_before["partitions"].items():
            if "2026-08" in key:
                self.assertEqual(m["files"]["daily"]["partitions"][key], entry)
        shipping.validate(self.root, m, t)

    def test_failed_pointer_publication_preserves_previous_generation(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        self.sync(cfg, client)
        pointer = self.root / "data/clean/gfw_shipping/current.json"
        before = pointer.read_bytes()
        original = shipping.atomic_write_json

        def fail(value, path):
            if path == pointer:
                raise OSError("interrupted publication")
            return original(value, path)

        client.records["port_visits"][0] = dict(self.event, id="added")
        with (
            patch.object(shipping, "atomic_write_json", side_effect=fail),
            self.assertRaises(OSError),
        ):
            self.sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        self.assertEqual(pointer.read_bytes(), before)
        m, t = shipping.load(self.root)
        shipping.validate(self.root, m, t)

    def test_updating_one_month_does_not_read_unrelated_raw_history(self):
        cfg = self.config_for("port_visits")
        cfg["max_identity_batches"] = 0
        cfg["history_start"] = "2026-08-01"
        august = copy.deepcopy(self.event)
        august.update(
            id="august", start="2026-08-01T00:00:00Z", end="2026-08-01T12:00:00Z"
        )
        client = FixtureClient(self.root, {"port_visits": [august, self.event]})
        self.sync(cfg, client, reconcile=("2026-08-01", "2026-08-01"))
        self.sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        m, t = shipping.load(self.root)
        old_raw = next(
            q["receipts"][0]["raw_sha256"]
            for q in t["coverage"]
            if q["start"] == "2026-08-01"
        )
        august_partition = {
            k: v
            for k, v in m["files"]["revisions"]["partitions"].items()
            if k.endswith("2026-08")
        }
        original = shipping.raw_payload

        def guard(root, receipt):
            if receipt["raw_sha256"] == old_raw:
                raise AssertionError("routine update read unrelated historical receipt")
            return original(root, receipt)

        client.records["port_visits"][1] = copy.deepcopy(self.event)
        client.records["port_visits"][1]["port_visit"]["confidence"] = 2
        with patch.object(shipping, "raw_payload", side_effect=guard):
            self.sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        m, t = shipping.load(self.root)
        self.assertTrue(august_partition)
        self.assertEqual(
            {
                k: v
                for k, v in m["files"]["revisions"]["partitions"].items()
                if k.endswith("2026-08")
            },
            august_partition,
        )
        shipping.validate(self.root, m, t)

    def test_only_affected_region_frontend_is_replaced(self):
        cfg = self.config_for("port_visits")
        cfg["max_chunks"] = 2
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        shipping.sync(
            self.root,
            cfg,
            self.regions[:2],
            token="fixture",
            client=client,
            now=self.now,
        )
        m, t = shipping.load(self.root)
        untouched = m["frontend"][self.regions[1]["id"]]
        client.records["port_visits"][0] = dict(self.event, id="added")
        self.sync(cfg, client, reconcile=("2026-09-30", "2026-09-30"))
        self.assertEqual(
            shipping.load(self.root)[0]["frontend"][self.regions[1]["id"]], untouched
        )

    def test_complete_query_with_no_rows_replaces_old_cohort_counts_with_null(self):
        cfg = self.config_for("port_visits")
        self.sync(cfg, FixtureClient(self.root, {"port_visits": [self.event]}))
        cfg["products"]["port_visits"]["dataset"] = (
            "public-global-port-visits-events:v5.0"
        )
        self.sync(cfg, FixtureClient(self.root))
        m, t = shipping.load(self.root)
        summary = coverage_summary(m, t)[0]
        self.assertIsNone(summary["known_tanker_count"])
        self.assertIsNone(summary["observed_vessel_count"])
        self.assertEqual(
            regional_payload(m, t, self.region["id"], summary)["observation_count"], 0
        )
        self.assertEqual(len(t["revisions"]), 1)

    def test_partition_corruption_is_detected_and_legacy_gzip_remains_readable(self):
        import gzip
        from backend.common.common import atomic_write_json

        cfg = self.config_for("port_visits")
        self.sync(cfg, FixtureClient(self.root, {"port_visits": [self.event]}))
        m, t = shipping.load(self.root)
        part = next(iter(m["files"]["revisions"]["partitions"].values()))
        path = self.root / part["path"]
        original = path.read_bytes()
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            shipping.load(self.root)
        path.write_bytes(original)
        legacy = path.with_name("legacy.json.gz")
        legacy.write_bytes(gzip.compress(json.dumps(t["revisions"]).encode(), mtime=0))
        m["files"]["revisions"] = {
            "path": str(legacy.relative_to(self.root)),
            "encoding": "gzip-json",
            "sha256": shipping.digest(legacy.read_bytes()),
        }
        atomic_write_json(m, self.root / "data/clean/gfw_shipping/current.json")
        old_m, old_t = shipping.load(self.root)
        self.assertEqual(old_t, t)
        shipping.validate(self.root, old_m, old_t)
