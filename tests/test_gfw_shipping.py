import copy
from datetime import date
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from backend.markets.energy.shipping import GFWShippingProvider
from backend.collectors.monitoring import gfw_shipping as shipping
from backend.collectors.monitoring.gfw import BASE
from backend.collectors.monitoring.official_store import digest
from backend.common.common import ROOT
from backend.storage.path_io import atomic_write_bytes


class FixtureClient:
    """Synthetic transport responses; never connects to a service."""

    def __init__(self, root, records=None):
        self.root, self.records = root, records or {}
        self.receipts = []
        self.calls = []
        self.identity_calls = 0
        self.error = None

    def archive(self, payload, endpoint, body=None, params=None):
        content = json.dumps(payload).encode()
        sha = digest(content)
        path = f"data/raw/gfw/payloads/{sha}.bin"
        atomic_write_bytes(self.root / path, content)
        receipt = dict(
            raw_path=path,
            raw_sha256=sha,
            source_url=BASE + endpoint,
            retrieved_at="2026-10-08T12:00:00+00:00",
            resolved_datasets="",
            request_body=body,
            params=params,
        )
        self.receipts.append(receipt)
        return receipt

    def events_for(self, region, product, start, end, config):
        self.calls.append((region["id"], product, start, end))
        if self.error:
            raise self.error
        rows = [
            r
            for r in self.records.get(product, [])
            if r["start"][:10] < end and (not r.get("end") or r["end"][:10] >= start)
        ]
        dataset = config["products"][product]["dataset"].replace(":latest", ":v4.0")
        payload = {
            "entries": rows,
            "total": len(rows),
            "offset": 0,
            "nextOffset": len(rows),
            "metadata": {"datasets": [dataset]},
        }
        body = {
            "datasets": [config["products"][product]["dataset"]],
            "startDate": start,
            "endDate": end,
            "geometry": region["geometry"],
            "timeFilterMode": "OVERLAP",
        }
        receipt = self.archive(payload, "/events", body, {"offset": 0, "limit": 1000})
        return [(r, receipt, dataset) for r in rows], [receipt], dataset

    def report(self, region, product, start, end, config):
        self.calls.append((region["id"], product, start, end))
        dataset = config["products"][product]["dataset"].replace(":latest", ":v4.0")
        rows = [r for r in self.records.get(product, []) if start <= r["date"] < end]
        receipt = self.archive(
            {"entries": [{dataset: rows}], "nextOffset": None},
            "/4wings/report",
            {"geojson": region["geometry"]},
            {
                "datasets[0]": config["products"][product]["dataset"],
                "date-range": f"{start},{end}",
            },
        )
        return [(r, receipt, dataset) for r in rows]

    def identity(self, vid):
        self.identity_calls += 1
        payload = {
            "selfReportedInfo": [
                {
                    "id": vid,
                    "shiptype": "TANKER",
                    "shiptypesByYear": [{"shiptype": "TANKER", "years": [2026]}],
                }
            ]
        }
        return payload, self.archive(payload, "/vessels/" + vid)


class ShippingTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = json.loads((ROOT / "config/gfw_shipping.json").read_text())
        self.config.update(history_start="2026-09-01", max_chunks=2)
        self.regions = json.loads((ROOT / self.config["regions_file"]).read_text())[
            "regions"
        ]
        self.region = self.regions[0]
        self.now = "2026-10-08T12:00:00Z"
        self.event = {
            "id": "visit-1",
            "type": "port_visit",
            "start": "2026-09-30T02:00:00Z",
            "end": "2026-10-01T03:00:00Z",
            "position": {"lat": 26, "lon": 52},
            "vessel": {"id": "v1", "name": "TEST", "ssvid": "012345678", "flag": "LBR"},
            "port_visit": {
                "confidence": 4,
                "intermediateAnchorage": {
                    "id": "port-1",
                    "name": "Test port",
                    "flag": "SAU",
                },
            },
        }

    def config_for(self, *products):
        cfg = copy.deepcopy(self.config)
        cfg["products"] = {p: cfg["products"][p] for p in products}
        return cfg

    def test_all_requested_regions_and_configuration(self):
        shipping.check_config(self.config, self.regions)
        self.assertEqual(len(self.regions), 18)
        self.assertEqual(
            set(r["id"] for r in self.regions),
            {
                "persian_gulf",
                "hormuz",
                "red_sea",
                "bab_el_mandeb",
                "suez",
                "mediterranean",
                "us_gulf",
                "north_sea",
                "singapore",
                "china",
                "india",
                "ru_primorsk",
                "ru_ust_luga",
                "ru_novorossiysk",
                "ru_kozmino",
                "ru_murmansk",
                "ru_vysotsk",
                "ru_tuapse",
            },
        )

    def test_missing_token_never_collects_or_publishes(self):
        client = Mock()
        self.assertIsNone(
            shipping.sync(self.root, self.config, self.regions, token="", client=client)
        )
        self.assertEqual(client.mock_calls, [])
        self.assertFalse((self.root / "data/clean/gfw_shipping/current.json").exists())

    def test_event_normalization_history_and_incremental_replay(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        manifest, tables = shipping.load(self.root)
        shipping.validate(self.root, manifest, tables)
        row = tables["revisions"][0]
        self.assertEqual(
            (row["port_name"], row["port_country"], row["vessels"][0]["flag_country"]),
            ("Test port", "SAU", "LBR"),
        )
        self.assertEqual(row["vessels"][0]["mmsi"], "012345678")
        self.assertEqual(row["vessel_type"], "tanker")
        self.assertEqual(
            next(r for r in tables["daily"] if r["date"] == "2026-09-30")["value"], 1
        )
        shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now="2026-10-09T12:00:00Z",
        )
        _, updated = shipping.load(self.root)
        self.assertEqual(len(updated["revisions"]), 1)
        self.assertEqual(client.identity_calls, 1)
        provider = GFWShippingProvider(self.root)
        self.assertEqual(provider.status().state, "available")
        history = provider.history(
            ("persian_gulf",), date(2026, 9, 30), date(2026, 9, 30)
        )
        self.assertEqual((history[0].metric, history[0].value), ("port_visits", 1))

    def test_cargo_is_unresolved_and_null_is_not_zero(self):
        cfg = self.config_for("ais_presence")
        client = FixtureClient(
            self.root,
            {
                "ais_presence": [
                    {
                        "date": "2026-09-30",
                        "vessel_id": "v",
                        "vessel_type": "cargo",
                        "hours": 8,
                    }
                ]
            },
        )
        client.identity = lambda vid: ({}, client.archive({}, "/vessels/" + vid))
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        _, tables = shipping.load(self.root)
        point = next(row for row in tables["daily"] if row["date"] == "2026-09-30")
        self.assertIsNone(point["value"])
        self.assertEqual(point["unknown_vessel_count"], 1)
        self.assertEqual(point["observed_classified_count"], 0)

    def test_dated_current_combined_type_and_coarse_labels(self):
        identity = {
            "combinedSourcesInfo": [
                {
                    "vesselId": "v",
                    "shiptypes": [
                        {
                            "name": "TANKER",
                            "source": "REGISTRY",
                            "yearFrom": 2025,
                            "yearTo": 2026,
                        }
                    ],
                }
            ]
        }
        self.assertEqual(
            shipping.vessel_info({"id": "v", "type": "cargo"}, "2026-09-30", identity)[
                "vessel_type"
            ],
            "tanker",
        )
        self.assertEqual(
            shipping.vessel_info({"id": "v", "type": "cargo"}, "2024-09-30", identity)[
                "vessel_type"
            ],
            "unknown",
        )

    def test_identity_batches_never_borrow_another_vessel(self):
        payload = {
            "entries": [{"selfReportedInfo": {"id": "v1", "shiptype": "TANKER"}}],
            "metadata": {"idsNotFound": ["missing"]},
        }
        self.assertEqual(shipping.select_identity(payload, "v1"), payload["entries"][0])
        self.assertEqual(shipping.select_identity(payload, "missing"), {})
        with self.assertRaisesRegex(ValueError, "identity batch"):
            shipping.select_identity(payload, "other")

    def test_coarse_historical_identity_does_not_veto_explicit_type(self):
        identity = {
            "selfReportedInfo": [
                {"id": "v", "shiptypesByYear": [{"shiptype": "CARGO", "years": [2026]}]}
            ],
            "combinedSourcesInfo": [
                {
                    "vesselId": "v",
                    "shiptypes": [{"name": "TANKER", "yearFrom": 2026, "yearTo": 2026}],
                }
            ],
        }
        result = shipping.vessel_info(
            {"id": "v", "type": "cargo"}, "2026-09-30", identity
        )
        self.assertEqual(result["vessel_type"], "tanker")
        self.assertIn("CARGO", result["raw_types"])
        identity["selfReportedInfo"][0]["shiptypesByYear"][0]["shiptype"] = "PASSENGER"
        self.assertEqual(
            shipping.vessel_info({"id": "v"}, "2026-09-30", identity)["vessel_type"],
            "unknown",
        )

    def test_bunker_is_not_proof_of_non_tanker(self):
        result = shipping.vessel_info({"id": "v", "type": "BUNKER"}, "2026-09-30", {})
        self.assertEqual(result["vessel_type"], "unknown")
        self.assertIn("BUNKER", result["raw_types"])

    def test_pinned_versions_and_repeated_event_pages_fail(self):
        with self.assertRaisesRegex(ValueError, "pinned"):
            shipping.check_dataset(
                "public-global-presence:v5", "public-global-presence:v4.0"
            )
        client = shipping.ShippingClient(self.root, "fixture")
        page = {
            "entries": [self.event],
            "total": 2,
            "nextOffset": 1,
            "metadata": {"datasets": ["public-global-port-visits-events:v4.0"]},
        }
        client.call = Mock(return_value=(page, {"resolved_datasets": ""}))
        with self.assertRaisesRegex(ValueError, "repeated"):
            client.events_for(
                self.region, "port_visits", "2026-09-01", "2026-10-01", self.config
            )
        second = dict(page, entries=[dict(self.event, id="different")], total=3)
        client.call = Mock(side_effect=[(page, {}), (second, {})])
        with self.assertRaisesRegex(ValueError, "total changed"):
            client.events_for(
                self.region, "port_visits", "2026-09-01", "2026-10-01", self.config
            )

    def test_empty_presence_retains_resolved_dataset_version(self):
        client = FixtureClient(self.root)
        shipping.sync(
            self.root,
            self.config_for("ais_presence"),
            [self.region],
            token="fixture",
            client=client,
            now=self.now,
        )
        _, tables = shipping.load(self.root)
        self.assertEqual(
            tables["coverage"][0]["dataset"], "public-global-presence:v4.0"
        )

    def test_dataset_revisions_do_not_erase_previous_cohort(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        manifest, tables = shipping.load(self.root)
        original = tables["revisions"][0]
        changed = shipping.normalize(
            original["native"],
            original["raw_receipt"],
            "public-global-port-visits-events:v5",
            self.region,
            "port_visits",
            tables["identities"],
        )
        revisions = shipping.merge(tables["revisions"], [changed])
        active = shipping.active_rows(manifest, revisions)
        self.assertEqual(len(active), 2)
        points = shipping.daily(active, tables["coverage"])
        self.assertEqual(
            next(row for row in points if row["date"] == "2026-09-30")["value"], 1
        )

    def test_legacy_history_validates_and_checkpoints_survive_method_upgrade(self):
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        cfg = self.config_for("port_visits")
        with patch.object(shipping, "METHOD", shipping.LEGACY_METHOD):
            shipping.sync(
                self.root,
                cfg,
                [self.region],
                token="fixture",
                client=client,
                now=self.now,
            )
        manifest, tables = shipping.load(self.root)
        shipping.validate(self.root, manifest, tables)
        upgraded = shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        self.assertEqual(client.calls[-1][2:], ("2026-09-20", "2026-09-27"))
        self.assertEqual(len(upgraded["scopes"]), 1)
        manifest, tables = shipping.load(self.root)
        shipping.validate(self.root, manifest, tables)
        self.assertEqual(
            {point["methodology_id"] for point in tables["daily"]},
            {shipping.METHOD, shipping.LEGACY_METHOD},
        )

    def test_incomplete_saved_pagination_is_rejected(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        manifest, tables = shipping.load(self.root)
        receipt = tables["coverage"][0]["receipts"][0]
        payload = shipping.raw_payload(self.root, receipt)
        payload["total"] += 1
        tables["coverage"][0]["receipts"] = [
            client.archive(
                payload, "/events", receipt["request_body"], receipt["params"]
            )
        ]
        with self.assertRaisesRegex(ValueError, "pagination incomplete"):
            shipping.validate(self.root, manifest, tables)

    def test_post_201_results_are_supported(self):
        from types import SimpleNamespace

        request = Mock(
            return_value=SimpleNamespace(
                status_code=201, headers={}, content=b'{"entries": [], "total": 0}'
            )
        )
        client = shipping.ShippingClient(self.root, "fixture", request=request)
        payload, _ = client.call("POST", "/events")
        self.assertEqual(payload["total"], 0)

    def test_reports_share_lock_between_legacy_and_shipping_clients(self):
        from threading import Event, Thread
        from backend.collectors.monitoring.gfw import Client

        entered, release, second_entered = Event(), Event(), Event()
        first, second = (
            Client(self.root, "fixture"),
            shipping.ShippingClient(self.root, "fixture"),
        )

        def first_report(*args):
            entered.set()
            release.wait()
            return []

        first._report = first_report
        second._report = lambda *args: second_entered.set() or []
        a = Thread(
            target=first.report,
            args=(self.region, "ais_presence", "2026-09-01", "2026-09-02", self.config),
        )
        b = Thread(
            target=second.report,
            args=(self.region, "ais_presence", "2026-09-01", "2026-09-02", self.config),
        )
        a.start()
        try:
            self.assertTrue(entered.wait(60))
            b.start()
            self.assertFalse(second_entered.wait(0.05))
        finally:
            release.set()
            a.join()
            if b.ident is not None:
                b.join()
        self.assertTrue(second_entered.is_set())

    def test_backfill_resumes_older_windows_and_preserves_other_regions(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root)
        shipping.sync(
            self.root,
            cfg,
            self.regions[:2],
            token="fixture",
            client=client,
            now=self.now,
        )
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        self.assertEqual(client.calls[-1][2:], ("2026-09-20", "2026-09-27"))
        manifest, tables = shipping.load(self.root)
        self.assertEqual(len(manifest["regions"]), 2)
        self.assertTrue(any(r["region_id"] == "hormuz" for r in tables["daily"]))

    def test_failure_does_not_replace_last_good_generation(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        path = self.root / "data/clean/gfw_shipping/current.json"
        before = path.read_bytes()
        client.error = ValueError("invalid source schema")
        with self.assertRaisesRegex(ValueError, "invalid source schema"):
            shipping.sync(
                self.root,
                cfg,
                [self.region],
                token="fixture",
                client=client,
                now="2026-10-09T12:00:00Z",
            )
        self.assertEqual(path.read_bytes(), before)

    def test_optional_product_failure_does_not_hide_other_products(self):
        cfg = self.config_for("ais_presence", "ais_gaps")
        client = FixtureClient(self.root)
        client.error = ValueError("GFW HTTP 403; provider failure")
        manifest = shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        self.assertEqual(
            {s["status"] for s in manifest["scopes"].values()},
            {"available", "unavailable"},
        )
        _, tables = shipping.load(self.root)
        self.assertTrue(tables["daily"])
        self.assertFalse(any(r["product"] == "ais_gaps" for r in tables["daily"]))
        # Unavailable scopes lacking date bounds can be retried safely next day.
        client.error = None
        shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now="2026-10-09T12:00:00Z",
        )

    def test_low_confidence_and_unknown_classification_not_counted(self):
        cfg = self.config_for("port_visits")
        event = copy.deepcopy(self.event)
        event["port_visit"]["confidence"] = 2
        client = FixtureClient(self.root, {"port_visits": [event]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        _, tables = shipping.load(self.root)
        self.assertEqual(
            next(row for row in tables["daily"] if row["date"] == "2026-09-30")[
                "value"
            ],
            0,
        )
        self.assertTrue(
            all(
                row["value"] is None
                for row in tables["daily"]
                if row["date"] != "2026-09-30"
            )
        )
        vessel = shipping.vessel_info(
            {"id": "v", "name": "VLCC OIL", "length": 330}, "2026-09-30", {}
        )
        self.assertEqual(vessel["vessel_type"], "unknown")

    def test_encounter_perspectives_deduplicate_and_keep_participants(self):
        cfg = self.config_for("encounters")
        first = {k: v for k, v in self.event.items() if k != "port_visit"}
        first.update(
            id="meeting.1",
            type="encounter",
            encounter={
                "vessel": {"id": "v2", "type": "fishing"},
                "type": "tanker-fishing",
            },
        )
        second = copy.deepcopy(first)
        second["id"] = "meeting.2"
        second["vessel"], second["encounter"]["vessel"] = (
            first["encounter"]["vessel"],
            first["vessel"],
        )
        client = FixtureClient(self.root, {"encounters": [first, second]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        _, tables = shipping.load(self.root)
        self.assertEqual(len(tables["revisions"]), 2)
        self.assertEqual(
            next(row for row in tables["daily"] if row["date"] == "2026-09-30")[
                "value"
            ],
            1,
        )

    def test_pagination_stall_and_wrong_dataset_fail_closed(self):
        client = shipping.ShippingClient(self.root, "fixture")
        payload = {
            "entries": [self.event],
            "total": 2,
            "nextOffset": 0,
            "metadata": {"datasets": ["public-global-port-visits-events:v4.0"]},
        }
        client.call = Mock(return_value=(payload, {"resolved_datasets": ""}))
        with self.assertRaisesRegex(ValueError, "pagination"):
            client.events_for(
                self.region, "port_visits", "2026-09-01", "2026-10-01", self.config
            )
        payload["metadata"]["datasets"] = ["public-global-fishing-events:v4.0"]
        with self.assertRaisesRegex(ValueError, "dataset"):
            client.events_for(
                self.region, "port_visits", "2026-09-01", "2026-10-01", self.config
            )

    def test_budget_does_not_publish_incomplete_query_as_zero(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root)
        client.error = shipping.RequestBudgetReached("request budget reached")
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        _, tables = shipping.load(self.root)
        self.assertEqual(tables["daily"], [])
        self.assertEqual(tables["coverage"], [])
        self.assertEqual(
            GFWShippingProvider(str(self.root)).status().state, "unavailable"
        )

    def test_raw_tampering_is_detected(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root, {"port_visits": [self.event]})
        shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        manifest, tables = shipping.load(self.root)
        row = tables["revisions"][0]
        (self.root / row["raw_receipt"]["raw_path"]).write_text("{}")
        with self.assertRaisesRegex(ValueError, "checksum"):
            shipping.validate(self.root, manifest, tables)

    def test_history_advances_even_when_calendar_keeps_advancing(self):
        cfg = self.config_for("port_visits")
        client = FixtureClient(self.root)
        first = shipping.sync(
            self.root, cfg, [self.region], token="fixture", client=client, now=self.now
        )
        second = shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now="2026-10-09T12:00:00Z",
        )
        third = shipping.sync(
            self.root,
            cfg,
            [self.region],
            token="fixture",
            client=client,
            now="2026-10-10T12:00:00Z",
        )
        self.assertLess(
            next(iter(second["scopes"].values()))["start"],
            next(iter(first["scopes"].values()))["start"],
        )
        self.assertGreater(
            next(iter(third["scopes"].values()))["end"],
            next(iter(second["scopes"].values()))["end"],
        )


if __name__ == "__main__":
    unittest.main()
