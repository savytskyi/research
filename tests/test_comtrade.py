import contextlib
import io
import json
import pytest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.collectors.comtrade.adapter import load, SOURCE
from backend.collectors.comtrade.client import Client, BudgetReached, RunBudgetReached
from backend.collectors.comtrade.mapping import deduplicate, VERSION_CODES
from backend.collectors.comtrade.sync import sync, schedule
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from tests import energy_published as published

FIXTURE = Path(__file__).parent / "synthetic_comtrade.json"


@pytest.fixture(autouse=True)
def synthetic_partner_reference(monkeypatch):
    monkeypatch.setenv("DATA_SOURCE_COMTRADE_ENABLED", "true")
    codes = {
        "124": {"native_iso": "CAN", "iso2": "CA"},
        "156": {"native_iso": "CHN", "iso2": "CN"},
        "643": {"native_iso": "RUS", "iso2": "RU"},
        "682": {"native_iso": "SAU", "iso2": "SA"},
        "837": {"native_iso": "X1", "iso2": None},
    }
    with patch(
        "backend.collectors.comtrade.mapping.partner_reference", return_value=codes
    ):
        yield


def row(**kwargs):
    return {**json.loads(FIXTURE.read_text())["data"][0], **kwargs}


def snapshot(rows, period="202401"):
    return json.dumps(
        {
            "reporter_iso": "US",
            "periods": {period: {"rows": rows, "availability": {}, "raw": ["fixture"]}},
        }
    ).encode()


def response(rows=(), status=200, headers=None):
    body = {"data": list(rows), "count": len(rows), "error": ""}
    return Mock(
        status_code=status,
        headers=headers or {},
        json=lambda: body,
        content=json.dumps(body).encode(),
    )


class MappingTests(TestCase):
    def test_india_primary_import_partner_is_consignment_not_origin(self):
        content = json.dumps(
            {
                "reporter_iso": "IN",
                "periods": {
                    "202401": {
                        "rows": [
                            row(
                                reporterISO="IND",
                                reporterCode=699,
                                partnerCode=643,
                                partnerISO="RUS",
                            )
                        ],
                        "availability": {},
                        "raw": ["fixture"],
                    }
                },
            }
        ).encode()
        definition = next(
            s
            for s, _ in load(content)
            if s.scope == "bilateral" and s.metric == "imports"
        )
        self.assertIsNone(definition.origin_country)
        self.assertTrue(definition.metadata["shipment_country"])
        self.assertIn("consignment", definition.metadata["definition"])

    def test_missing_zero_raw_quantity_and_original_weight(self):
        points = list(load(snapshot([row(netWgt=None, primaryValue=0)])))
        weight = next(p for s, p in points if s.unit == "tonnes")[0]
        value = next(p for s, p in points if s.unit == "USD")[0]
        self.assertIsNone(weight.value)
        self.assertEqual(value.value, 0)
        self.assertEqual(weight.metadata["native"]["qtyUnitCode"], 8)
        self.assertEqual(weight.metadata["native"]["altQtyUnitAbbr"], "BBL")
        self.assertEqual(weight.metadata["value_status"], "missing")
        points = list(load(snapshot([row(netWgt=1000)])))
        weight = next(p for s, p in points if s.unit == "tonnes")[0]
        self.assertEqual(
            (weight.value, weight.original_value, weight.original_unit), (1, 1000, "kg")
        )

    def test_duplicates_conflicts_and_wrong_dimensions(self):
        self.assertEqual(len(deduplicate([row(), row()])), 1)
        with self.assertRaises(ValueError):
            deduplicate([row(), row(netWgt=1)])
        for change in (
            {"partner2Code": 1},
            {"reporterISO": "CHN"},
            {"motCode": 1},
            {"flowCode": "RX"},
        ):
            with self.assertRaises(ValueError):
                list(load(snapshot([row(**change)])))

    def test_net_imports_and_lpg_require_both_components(self):
        batches = list(
            load(snapshot([row(netWgt=2000), row(flowCode="X", netWgt=1000)]))
        )
        net = next(
            p for s, p in batches if s.metric == "net_imports" and s.unit == "tonnes"
        )
        self.assertEqual(net[0].value, 1)
        batches = list(
            load(snapshot([row(netWgt=2000), row(flowCode="X", netWgt=None)]))
        )
        self.assertIsNone(
            next(
                p
                for s, p in batches
                if s.metric == "net_imports" and s.unit == "tonnes"
            )[0].value
        )
        batches = list(
            load(
                snapshot(
                    [
                        row(cmdCode="271112", netWgt=2000),
                        row(cmdCode="271113", netWgt=1000),
                    ]
                )
            )
        )
        self.assertEqual(
            next(p for s, p in batches if s.product == "lpg" and s.unit == "tonnes")[
                0
            ].value,
            3,
        )


class ClientTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def client(self, transport, **kwargs):
        return Client(
            self.root,
            "SECRET",
            transport=transport,
            sleep=lambda _: None,
            clock=lambda: 1000,
            **kwargs,
        )

    def test_pagination_partitions_capped_queries_without_offset(self):
        calls = []

        def transport(url, **kw):
            params = kw["params"]
            calls.append(params)
            if "," in params["cmdCode"]:
                return response([row(), row(cmdCode="271012")])
            return response([row(cmdCode=params["cmdCode"])])

        rows = self.client(transport).trade(842, "202401", ["270900", "271012"], cap=2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all("offset" not in c for c in calls))

    def test_atomic_truncation_is_not_success(self):
        with self.assertRaisesRegex(ValueError, "Truncated"):
            self.client(lambda *a, **k: response([row()])).trade(
                842, "202401", ["270900"], ("M",), cap=1
            )

    def test_rate_limits_retry_after_daily_budget_and_secrets(self):
        transport = Mock(
            return_value=response(status=429, headers={"Retry-After": "3600"})
        )
        with self.assertRaises(BudgetReached):
            self.client(transport).request("data/v1/get/C/M/HS", {})
        again = self.client(transport)
        with self.assertRaises(BudgetReached):
            again.request("data/v1/get/C/M/HS", {})
        self.assertEqual(transport.call_count, 1)
        self.assertNotIn("SECRET", (self.root / "state/sync_state.json").read_text())
        (self.root / "state/sync_state.json").unlink()
        (
            self.root / "state/sync_state.json.bak"
        ).unlink()  # else the backup is recovered
        client = self.client(Mock(return_value=response()), daily_limit=1)
        client.request("x", {})
        with self.assertRaises(BudgetReached):
            self.client(Mock(return_value=response()), daily_limit=1).request("x", {})

    def test_transient_retry_and_raw_archive(self):
        transport = Mock(side_effect=[response(status=503), response([row()])])
        client = self.client(transport)
        self.assertEqual(client.request("x", {})["count"], 1)
        self.assertEqual(client.calls, 2)
        self.assertEqual(len(list((self.root / "data/raw/comtrade").glob("*.json"))), 1)


class IncrementalTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/comtrade.json").write_text(
            json.dumps(
                {
                    "reporters": [{"code": 842, "iso2": "US"}],
                    "priority_reporters": ["US"],
                }
            )
        )

    def test_store_idempotence_revisions_and_publication(self):
        path = self.root / "snapshot.json"
        path.write_bytes(snapshot([row(), row()]))
        store = Store(self.root)
        self.addCleanup(store.close)
        self.assertTrue(store.ingest(SOURCE, "US", load, path))
        before = store.db.execute(
            "select count(*) from observation_revisions"
        ).fetchone()[0]
        self.assertTrue(store.ingest(SOURCE, "US", load, path))
        self.assertEqual(
            store.db.execute("select count(*) from observation_revisions").fetchone()[
                0
            ],
            before,
        )
        path.write_bytes(snapshot([row(netWgt=0)]))
        self.assertTrue(store.ingest(SOURCE, "US", load, path))
        catalog = publish(store)
        self.assertEqual(
            next(
                s
                for s in catalog["series"]
                if s["unit"] == "tonnes"
                and s["product"] == "crude"
                and s["metric"] == "imports"
            )["summary"]["latest_value"],
            0,
        )
        self.assertGreater(
            store.db.execute("select count(*) from observation_revisions").fetchone()[
                0
            ],
            before,
        )

    @pytest.mark.integration
    def test_interrupted_batches_keep_old_generation_and_resume_from_archive(self):
        from backend.markets.energy import comtrade_ingest
        from backend.markets.energy.catalog import Catalog

        path = self.root / "snapshot.json"
        bilateral = row(partnerCode=124, partnerISO="CAN", netWgt=2000)
        path.write_bytes(snapshot([bilateral]))
        store = Store(self.root)
        self.assertTrue(store.ingest(SOURCE, "US", load, path))
        old = publish(store)["generation"]

        path.write_bytes(snapshot([{**bilateral, "netWgt": 4000}]))
        apply_batch = comtrade_ingest._apply_batch

        def interrupt_after_commit(*args, **kwargs):
            apply_batch(*args, **kwargs)
            raise RuntimeError("interrupted after a committed batch")

        with (
            patch.object(comtrade_ingest, "BATCH_ROWS", 2),
            patch.object(
                comtrade_ingest, "_apply_batch", side_effect=interrupt_after_commit
            ),
        ):
            self.assertFalse(store.ingest(SOURCE, "US", load, path))
        run, status, revised = store.db.execute(
            "SELECT id,status,revised FROM sync_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(status, comtrade_ingest.APPLYING)
        self.assertGreater(revised, 0)
        self.assertEqual(
            store.db.execute(
                "SELECT COUNT(available_at) FROM observation_revision_availability WHERE run_id=?",
                [run],
            ).fetchone()[0],
            0,
        )
        with self.assertRaisesRegex(ValueError, "Comtrade normalization incomplete"):
            publish(store, sources={SOURCE})
        catalog = Catalog(self.root)
        with catalog.at() as view:
            self.assertEqual(view.generation, old)
            before = view.trade_points("US", "2024-01-01")

        # The collector can replace the source file before the next scheduled attempt.
        # Complete the interrupted input first, then apply this withdrawal.
        path.write_bytes(snapshot([row()]))
        self.assertTrue(store.ingest(SOURCE, "US", load, path))
        self.assertEqual(
            tuple(
                store.db.execute(
                    "SELECT status,revised FROM sync_runs WHERE id=?", [run]
                ).fetchone()
            ),
            ("ok", 4),
        )
        self.assertEqual(
            [
                tuple(r)
                for r in store.db.execute(
                    """SELECT is_deleted,value FROM observation_revisions r JOIN series s ON s.id=r.series_id
                   WHERE s.scope='bilateral' AND s.unit='tonnes' ORDER BY r.id"""
                )
            ],
            [(0, 2.0), (0, 4.0), (1, None)],
        )
        self.assertEqual(
            [
                tuple(r)
                for r in store.db.execute(
                    """SELECT r.is_deleted, r.available_at = u.finished_at,
                              CAST(r.available_at AS TIMESTAMPTZ) >= CAST(u.input_validated_at AS TIMESTAMPTZ)
                       FROM observation_revision_availability r
                       JOIN sync_runs u ON u.id=r.run_id JOIN series s ON s.id=r.series_id
                       WHERE s.scope='bilateral' AND s.unit='tonnes' ORDER BY r.id"""
                )
            ],
            [(0, True, True), (0, True, True), (1, True, True)],
        )
        publish(store, sources={SOURCE})
        with catalog.at() as view:
            self.assertEqual(view.trade_points("US", "2024-01-01"), {})
        with catalog.at(old) as view:
            self.assertEqual(view.trade_points("US", "2024-01-01"), before)

    @patch("backend.collectors.comtrade.sync.append_run_log")
    def test_incremental_updates_missing_new_revised_and_restart(self, log):
        availability = {
            "period": 202401,
            "reporterCode": 842,
            "freqCode": "M",
            "classificationCode": "H6",
            "datasetChecksum": 1,
        }
        client = Mock(calls=1, archives=["raw"])
        client.request.return_value = {"data": [availability], "count": 1}
        client.trade.return_value = [row()]
        now = datetime(2025, 1, 1, tzinfo=timezone.utc)
        with patch.dict("os.environ", {}, clear=True):
            sync(self.root, client=client, now=now)
            self.assertEqual(client.trade.call_count, 1)
            sync(self.root, client=client, now=now)
            self.assertEqual(client.trade.call_count, 1)
            client.request.return_value = {
                "data": [{**availability, "datasetChecksum": 2}],
                "count": 1,
            }
            client.trade.return_value = [row(netWgt=0)]
            sync(
                self.root, client=client, now=datetime(2025, 1, 3, tzinfo=timezone.utc)
            )
            self.assertEqual(client.trade.call_count, 2)
            file = self.root / "data/clean/comtrade/US.json"
            self.assertEqual(
                json.loads(file.read_text())["periods"]["202401"]["rows"][0]["netWgt"],
                0,
            )
            client.request.return_value = {
                "data": [{**availability, "datasetChecksum": 3}],
                "count": 1,
            }
            client.trade.side_effect = BudgetReached("budget")
            sync(
                self.root, client=client, now=datetime(2025, 1, 5, tzinfo=timezone.utc)
            )
            self.assertEqual(
                json.loads(file.read_text())["periods"]["202401"]["availability"][
                    "datasetChecksum"
                ],
                2,
            )
            client.trade.side_effect = None
            sync(
                self.root, client=client, now=datetime(2025, 1, 5, tzinfo=timezone.utc)
            )
            self.assertEqual(
                json.loads(file.read_text())["periods"]["202401"]["availability"][
                    "datasetChecksum"
                ],
                3,
            )


class CoverageTests(TestCase):
    def test_not_reported_is_not_missing_and_litres_are_not_cubic_metres(self):
        batches = list(load(snapshot([row(qtyUnitCode=7, qty=1000, netWgt=None)])))
        quantity = next(
            p for s, p in batches if s.unit == "litres" and s.metric == "imports"
        )[0]
        self.assertEqual(quantity.value, 1000)
        paired = list(
            load(
                snapshot(
                    [
                        row(qtyUnitCode=7, qty=1000),
                        row(flowCode="X", qtyUnitCode=7, qty=500),
                    ]
                )
            )
        )
        self.assertEqual(
            next(
                p for s, p in paired if s.unit == "litres" and s.metric == "net_imports"
            )[0].value,
            500,
        )
        missing = next(
            p
            for s, p in batches
            if s.product == "crude" and s.metric == "imports" and s.unit == "tonnes"
        )[0]
        unreported = next(
            p
            for s, p in batches
            if s.product == "crude" and s.metric == "exports" and s.unit == "tonnes"
        )[0]
        self.assertEqual(missing.metadata["value_status"], "missing")
        self.assertEqual(unreported.metadata["value_status"], "not_reported")
        self.assertIsNone(unreported.metadata["native"])
        self.assertIsNone(unreported.value)

    @patch("backend.collectors.comtrade.sync.append_run_log")
    def test_availability_batches_cover_every_reporter_and_priority_every_run(
        self, log
    ):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            # Exercise several 30-item batches using invented reporter codes.
            from backend.markets.energy.countries import by_iso2

            codes = ["US", *sorted(set(by_iso2()) - {"US"})[:77]]
            config = {
                "reporters": [
                    dict(code=1000 + i, iso2=iso2) for i, iso2 in enumerate(codes)
                ],
                "priority_reporters": codes[:32],
            }
            (root / "config/comtrade.json").write_text(json.dumps(config))
            client = Mock(calls=0, budget=100, public=False)
            client.request.return_value = {"data": [], "count": 0}
            with patch.dict("os.environ", {}, clear=True):
                sync(root, client=client, now=datetime(2025, 1, 1, tzinfo=timezone.utc))
                batches = [
                    c.args[1]["reporterCode"].split(",")
                    for c in client.request.call_args_list
                ]
                priority_count = len(config["priority_reporters"])
                other_count = len(config["reporters"]) - priority_count
                self.assertEqual(
                    len(batches), -(-priority_count // 30) + -(-other_count // 30)
                )
                self.assertTrue(all(len(b) <= 30 for b in batches))
                self.assertEqual(
                    sorted(sum(batches, [])),
                    sorted(str(r["code"]) for r in config["reporters"]),
                )
                priority = {
                    str(r["code"])
                    for r in config["reporters"]
                    if r["iso2"] in config["priority_reporters"]
                }
                first = -(
                    -len(priority) // 30
                )  # priority reporters fill the first batches
                self.assertEqual(set(sum(batches[:first], [])), priority)
                # A week later only the priority reporters are due again; the rest re-check about monthly.
                sync(root, client=client, now=datetime(2025, 1, 8, tzinfo=timezone.utc))
                again = client.request.call_args_list[len(batches) :]
                self.assertEqual(
                    set(sum((c.args[1]["reporterCode"].split(",") for c in again), [])),
                    priority,
                )
                self.assertEqual(client.request.call_count, len(batches) + first)
                sync(root, client=client, now=datetime(2025, 2, 1, tzinfo=timezone.utc))
                self.assertEqual(client.request.call_count, 2 * len(batches) + first)
            state = json.loads((root / "state/comtrade_sync.json").read_text())
            self.assertEqual(len(state["availability"]), len(config["reporters"]))
            # No published availability is a coverage gap, never zero trade.
            self.assertEqual(state["coverage"]["US"]["published"], 0)
            self.assertFalse(list((root / "data/clean/comtrade").glob("*.json")))

    @patch("backend.collectors.comtrade.sync.append_run_log")
    def test_a_run_out_of_time_stops_between_partitions_without_failing(self, log):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/comtrade.json").write_text(
                json.dumps(
                    {
                        "reporters": [dict(code=842, iso2="US")],
                        "priority_reporters": ["US"],
                    }
                )
            )
            client = Mock(calls=0, budget=100, public=False)
            available = dict(
                reporterCode=842,
                period="202401",
                classificationCode="H6",
                freqCode="M",
                datasetCode=1,
                lastReleased="2024-03-01",
            )
            client.request.return_value = {"data": [available], "count": 1}
            with patch.dict("os.environ", {}, clear=True):
                sync(
                    root,
                    client=client,
                    now=datetime(2025, 1, 1, tzinfo=timezone.utc),
                    stop_after=1e-9,
                )
            client.trade.assert_not_called()
            state = json.loads((root / "state/comtrade_sync.json").read_text())
            self.assertEqual(state["status"], "partial")
            self.assertIn("continue in the next run", state["detail"])

    def test_collection_health_recovers_after_missing_configuration(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            try:
                store.record_failure(SOURCE, "collection", "missing key")
                store.record_source_success(SOURCE)
                catalog = publish(store)
                self.assertEqual(catalog["sync_runs"][0]["status"], "ok")
            finally:
                store.close()

    @patch("backend.collectors.comtrade.sync.append_run_log")
    def test_new_month_is_added_without_redownloading_stable_history(self, log):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/comtrade.json").write_text(
                json.dumps(
                    {
                        "reporters": [{"code": 842, "iso2": "US"}],
                        "priority_reporters": ["US"],
                    }
                )
            )
            jan = {
                "period": 202401,
                "reporterCode": 842,
                "freqCode": "M",
                "classificationCode": "H6",
                "datasetChecksum": 1,
            }
            feb = {**jan, "period": 202402, "datasetChecksum": 2}
            client = Mock(calls=0, archives=[])
            client.request.return_value = {"data": [jan], "count": 1}
            client.trade.side_effect = lambda reporter, period, codes: [
                row(period=period)
            ]
            with patch.dict("os.environ", {}, clear=True):
                sync(root, client=client, now=datetime(2025, 1, 1, tzinfo=timezone.utc))
                client.request.return_value = {"data": [jan, feb], "count": 2}
                sync(root, client=client, now=datetime(2025, 1, 3, tzinfo=timezone.utc))
            self.assertEqual(
                [c.args[1] for c in client.trade.call_args_list], ["202401", "202402"]
            )
            self.assertEqual(
                set(
                    json.loads((root / "data/clean/comtrade/US.json").read_text())[
                        "periods"
                    ]
                ),
                {"202401", "202402"},
            )


class AuditRegressionTests(TestCase):
    def test_alternate_barrels_are_preserved_and_not_added_to_primary(self):
        batches = list(load(snapshot([row(), row(flowCode="X", altQty=4)])))
        barrels = [
            (s, p) for s, p in batches if s.unit == "bbl" and s.metric == "imports"
        ]
        self.assertEqual(barrels[0][0].metadata["measure"], "altQty")
        self.assertEqual(barrels[0][1][0].value, 10)
        net = next(
            p for s, p in batches if s.unit == "bbl" and s.metric == "net_imports"
        )
        self.assertEqual(net[0].value, 6)

    def test_mixed_nomenclature_rejected_before_checkpoint(self):
        with self.assertRaisesRegex(ValueError, "nomenclature"):
            list(load(snapshot([row(), row(classificationCode="H5", netWgt=1)])))
        with self.assertRaises(ValueError):
            list(load(snapshot([row(period=202413)], period="202413")))

    def test_persistent_server_failure_is_not_a_budget_stop(self):
        with TemporaryDirectory() as directory:
            client = Client(
                Path(directory),
                "secret",
                transport=Mock(return_value=response(status=503)),
                clock=lambda: 1000,
                sleep=lambda _: None,
            )
            with self.assertRaisesRegex(RuntimeError, "503"):
                client.request("x", {})
            self.assertEqual(client.calls, 4)

    @patch("backend.collectors.comtrade.sync.append_run_log")
    def test_invalid_checkpoint_repaired_and_disappeared_period_flagged(self, log):
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {}, clear=True),
        ):
            root = Path(directory)
            (root / "config").mkdir()
            (root / "config/comtrade.json").write_text(
                json.dumps(
                    {
                        "reporters": [{"code": 842, "iso2": "US"}],
                        "priority_reporters": ["US"],
                    }
                )
            )
            availability = {
                "period": 202401,
                "reporterCode": 842,
                "freqCode": "M",
                "classificationCode": "H6",
            }
            client = Mock(calls=1, archives=[])
            client.request.return_value = {"data": [availability], "count": 1}
            client.trade.return_value = [row()]
            sync(root, client=client, now=datetime(2025, 1, 1, tzinfo=timezone.utc))
            path = root / "data/clean/comtrade/US.json"
            damaged = json.loads(path.read_text())
            damaged["periods"]["202401"]["rows"].append(row(classificationCode="H5"))
            path.write_text(json.dumps(damaged))
            sync(root, client=client, now=datetime(2025, 1, 1, tzinfo=timezone.utc))
            self.assertEqual(client.trade.call_count, 2)
            client.request.return_value = {"data": [], "count": 0}
            sync(root, client=client, now=datetime(2025, 1, 3, tzinfo=timezone.utc))
            state = json.loads((root / "state/comtrade_sync.json").read_text())
            self.assertEqual(state["status"], "review_required")
            self.assertEqual(state["review_periods"], ["US/202401"])
            self.assertIn("202401", json.loads(path.read_text())["periods"])

    def test_published_catalog_shards_bilateral_rows_and_exposes_health(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "snapshot.json"
            path.write_bytes(snapshot([row(), row(partnerCode=682, partnerISO="SAU")]))
            (root / "state").mkdir()
            (root / "state/comtrade_sync.json").write_text(
                json.dumps(
                    {
                        "status": "partial",
                        "availability": {"large": "private collector cache"},
                    }
                )
            )
            store = Store(root)
            try:
                self.assertTrue(store.ingest(SOURCE, "US", load, path))
                publish(store)
                public = published.catalog(root, public=True)
                self.assertTrue(all(s["scope"] == "national" for s in public["series"]))
                from backend.markets.energy.catalog import Catalog

                with Catalog(root).at() as view:
                    shard = view.items(
                        "d.source = 'UN Comtrade' AND d.country = 'US'", public=False
                    )
                    self.assertEqual(view.trade_countries(), ["US"])
                self.assertTrue(any(s["scope"] == "bilateral" for s in shard))
                self.assertEqual(public["source_health"][SOURCE], {"status": "partial"})
                self.assertTrue(all("trade_points" in s for s in shard))
            finally:
                store.close()


class PublicPreviewTests(TestCase):
    def test_public_queries_partition_each_code_and_direction_and_omit_key(self):
        with TemporaryDirectory() as tmp:
            calls = []

            def get(url, **kw):
                calls.append((url, kw))
                p = kw["params"]
                return response([row(cmdCode=p["cmdCode"], flowCode=p["flowCode"])])

            client = Client(
                Path(tmp), "", transport=get, sleep=lambda _: None, clock=lambda: 1000
            )
            rows = client.trade(842, "202401", ["270900", "271012"])
            self.assertEqual(len(rows), 4)
            self.assertTrue(
                all(
                    "public/v1/preview" in u and kw["params"]["maxRecords"] == 500
                    for u, kw in calls
                )
            )
            self.assertTrue(
                all("Ocp-Apim-Subscription-Key" not in kw["headers"] for _, kw in calls)
            )
            self.assertEqual(len(client.archives), 4)

    def test_public_atomic_cap_refuses_to_publish_truncated_data(self):
        with TemporaryDirectory() as tmp:
            client = Client(
                Path(tmp),
                "",
                transport=lambda *a, **kw: response(
                    [row(partnerCode=i) for i in range(500)]
                ),
                sleep=lambda _: None,
                clock=lambda: 1000,
            )
            with self.assertRaisesRegex(ValueError, "Truncated"):
                client.trade(842, "202401", ["270900"], ("M",))


class PublicCheckpointTests(TestCase):
    def test_partial_queries_resume_and_release_changes_invalidate_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            get = Mock(return_value=response([row()]))
            first = Client(
                root,
                "",
                budget=1,
                transport=get,
                sleep=lambda _: None,
                clock=lambda: 1000,
            )
            first.release_identity = {"datasetChecksum": 1}
            first.trade(842, "202401", ["270900"], ("M",))
            again = Client(
                root, "", transport=get, sleep=lambda _: None, clock=lambda: 1000
            )
            again.release_identity = {"datasetChecksum": 1}
            again.trade(842, "202401", ["270900"], ("M",))
            self.assertEqual(get.call_count, 1)
            self.assertEqual(again.calls, 0)
            self.assertEqual(again.archives, first.archives)
            again.release_identity = {"datasetChecksum": 2}
            again.trade(842, "202401", ["270900"], ("M",))
            self.assertEqual(get.call_count, 2)


REPORTERS = [
    dict(code=842, iso2="US", iso3="USA"),
    dict(code=156, iso2="CN", iso3="CHN"),
    dict(code=699, iso2="IN", iso3="IND"),
    dict(code=392, iso2="JP", iso3="JPN"),
    dict(code=276, iso2="DE", iso3="DEU"),
]


def availability(reporter, period, version="H6", checksum=1):
    return dict(
        period=int(period),
        reporterCode=reporter["code"],
        freqCode="M",
        classificationCode=version,
        datasetChecksum=checksum,
    )


class BackfillTests(TestCase):
    """Fair, resumable and incremental history collection (offline; the API is mocked)."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        self.config(["US", "CN"])
        self.published = {}
        self.client = Mock(calls=0, budget=100, public=False, archives=[])
        self.client.request.side_effect = lambda path, params: self.availability(
            params["reporterCode"]
        )
        self.client.trade.side_effect = self.trade
        self.trades = []
        self.limit = None
        patcher = patch("backend.collectors.comtrade.sync.append_run_log")
        patcher.start()
        self.addCleanup(patcher.stop)
        env = patch.dict("os.environ", {}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def config(self, priority):
        (self.root / "config/comtrade.json").write_text(
            json.dumps({"reporters": REPORTERS, "priority_reporters": priority})
        )

    def availability(self, codes):
        rows = [r for code in codes.split(",") for r in self.published.get(code, [])]
        return {"data": rows, "count": len(rows)}

    def trade(self, code, period, products):
        if self.limit is not None and len(self.trades) >= self.limit:
            raise RunBudgetReached("run budget")
        reporter = next(r for r in REPORTERS if r["code"] == code)
        self.trades.append((reporter["iso2"], period, tuple(products)))
        version = next(
            r["classificationCode"]
            for r in self.published[str(code)]
            if str(r["period"]) == period
        )
        return [
            row(
                period=period,
                reporterCode=code,
                reporterISO=reporter["iso3"],
                cmdCode=c,
                classificationCode=version,
            )
            for c in products[:2]
        ]

    def publish(self, iso2, periods, **kwargs):
        reporter = next(r for r in REPORTERS if r["iso2"] == iso2)
        self.published[str(reporter["code"])] = [
            availability(reporter, p, **kwargs) for p in periods
        ]

    def collect(self, day=1, month=1):
        sync(
            self.root,
            client=self.client,
            now=datetime(2026, month, day, tzinfo=timezone.utc),
        )
        return json.loads((self.root / "state/comtrade_sync.json").read_text())

    def stored(self, iso2):
        path = self.root / f"data/clean/comtrade/{iso2}.json"
        return json.loads(path.read_text())["periods"] if path.exists() else {}

    def test_schedule_round_robin_least_recently_served_and_priority_share(self):
        tasks = [
            dict(period=f"2025{m:02d}", reporter=dict(iso2=c), refetch=False)
            for c in "ABCD"
            for m in range(1, 9)
        ]
        order = {c: i for i, c in enumerate("ABCD")}
        ordered = [
            (t["reporter"]["iso2"], t["period"])
            for t in schedule(
                tasks, {"A", "B"}, {"A": "2026-01-02", "B": "2026-01-01"}, order
            )
        ]
        # B was served longest ago; priority A/B take three of every four slots; the others alternate.
        self.assertEqual(
            [c for c, _ in ordered[:8]], ["B", "A", "B", "C", "A", "B", "A", "D"]
        )
        self.assertEqual(
            [p for c, p in ordered if c == "A"],
            [f"2025{m:02d}" for m in range(8, 0, -1)],
        )
        self.assertEqual(len(ordered), len(tasks))
        revised = [dict(period="201001", reporter=dict(iso2="A"), refetch=True)] + tasks
        self.assertEqual(schedule(revised, {"A"}, {}, order)[0]["period"], "201001")

    def test_priority_reporters_share_a_small_budget_fairly_across_runs(self):
        self.config(["US", "CN", "IN"])
        months = [f"{y}{m:02d}" for y in (2024, 2025) for m in range(1, 13)]
        for iso2 in ("US", "CN", "IN", "JP", "DE"):
            self.publish(iso2, months)
        counts = []
        for day in range(1, 5):
            self.limit = len(self.trades) + 8
            self.collect(day)
            counts.append(
                {
                    c: sum(t[0] == c for t in self.trades)
                    for c in ("US", "CN", "IN", "JP", "DE")
                }
            )
        final = counts[-1]
        priority = [final[c] for c in ("US", "CN", "IN")]
        self.assertLessEqual(max(priority) - min(priority), 1)
        self.assertGreater(
            min(final["JP"], final["DE"]), 0
        )  # the others are never starved
        self.assertGreaterEqual(min(priority), 2 * max(final["JP"], final["DE"]))
        # Each reporter's newest month comes first, then history walks backwards.
        self.assertEqual(
            [p for c, p, _ in self.trades if c == "US"][:3],
            ["202512", "202511", "202510"],
        )

    def test_interrupted_backfill_resumes_without_redownloading(self):
        months = [f"2010{m:02d}" for m in range(1, 13)]
        self.publish("US", months)
        self.publish("CN", months)
        self.limit = 5
        state = self.collect()
        self.assertEqual(state["status"], "partial")
        self.assertEqual(len(self.stored("US")) + len(self.stored("CN")), 5)
        self.assertEqual(
            state["coverage"]["US"]["pending"] + state["coverage"]["CN"]["pending"], 19
        )
        self.limit = None
        state = self.collect(2)
        self.assertEqual(len(self.trades), 24)
        self.assertEqual(len(set(self.trades)), 24)
        self.assertEqual(set(self.stored("US")), set(months))
        self.assertEqual(
            state["coverage"]["US"],
            {**state["coverage"]["US"], "published": 12, "stored": 12, "pending": 0},
        )
        self.collect(3)
        self.assertEqual(len(self.trades), 24)

    def test_revision_replaces_partition_without_duplicate_rows(self):
        self.publish("US", ["202401"])
        self.collect()
        self.publish("US", ["202401"], checksum=2)
        self.collect(3)
        partition = self.stored("US")["202401"]
        self.assertEqual(len(self.trades), 2)
        self.assertEqual(partition["availability"]["datasetChecksum"], 2)
        self.assertEqual(len(partition["rows"]), len(deduplicate(partition["rows"])))
        self.assertEqual(len(partition["rows"]), 2)
        # A damaged committed partition fails its checksum and is fetched again.
        path = self.root / "data/clean/comtrade/US.json"
        data = json.loads(path.read_text())
        data["periods"]["202401"]["rows"][0]["primaryValue"] = 1
        path.write_text(json.dumps(data))
        self.collect(5)
        self.assertEqual(len(self.trades), 3)

    def test_incremental_sync_adds_only_new_months_and_keeps_old_ones(self):
        self.publish("US", ["202401", "202402"])
        self.collect()
        self.publish("US", ["202401", "202402", "202403"])
        self.collect(3)
        self.assertEqual([t[1] for t in self.trades], ["202402", "202401", "202403"])
        self.assertEqual(set(self.stored("US")), {"202401", "202402", "202403"})

    def test_hs2007_history_queries_only_unchanged_codes_from_2010(self):
        self.publish("US", ["200912", "201001", "201201"], version="H3")
        self.published["842"].append(availability(REPORTERS[0], "201101", version="H2"))
        state = self.collect()
        self.assertEqual(sorted(t[1] for t in self.trades), ["201001", "201201"])
        self.assertTrue(
            all(
                t[2] == VERSION_CODES["H3"] and t[2][0] == "270900" for t in self.trades
            )
        )
        self.assertEqual(state["coverage"]["US"]["unsupported_nomenclature"], 1)
        self.assertEqual(state["coverage"]["US"]["hs2007_partial_products"], 2)
        series = list(load((self.root / "data/clean/comtrade/US.json").read_bytes()))
        self.assertTrue(any(s.product == "crude" for s, _ in series))
        self.assertFalse(
            any(s.product in ("light_oils", "other_petroleum_oils") for s, _ in series)
        )

    def test_empty_response_is_not_reported_never_zero(self):
        self.publish("US", ["202401"])
        self.client.trade.side_effect = lambda *a: []
        self.collect()
        crude = next(
            p
            for s, p in load((self.root / "data/clean/comtrade/US.json").read_bytes())
            if s.product == "crude" and s.metric == "imports" and s.unit == "tonnes"
        )[0]
        self.assertIsNone(crude.value)
        self.assertEqual(crude.metadata["value_status"], "not_reported")

    def test_unservable_partition_is_cached_and_does_not_block_the_backfill(self):
        self.publish("US", ["202401", "202402"])

        def trade(code, period, products):
            if period == "202402":
                raise ValueError(
                    "Truncated atomic query: bulk access needed; checkpoint not advanced"
                )
            return self.trade(code, period, products)

        self.client.trade.side_effect = trade
        state = self.collect()
        self.assertEqual(set(self.stored("US")), {"202401"})
        self.assertIn("US/202402", state["deferred"])
        self.client.trade.reset_mock()
        self.collect(2)
        self.client.trade.assert_not_called()
        self.client.trade.side_effect = self.trade
        self.collect(day=5, month=2)
        self.assertEqual(set(self.stored("US")), {"202401", "202402"})
        self.assertNotIn(
            "US/202402",
            json.loads((self.root / "state/comtrade_sync.json").read_text())[
                "deferred"
            ],
        )


class DailyBackfillTests(TestCase):
    def test_disabled_without_budget_and_refuses_to_run_without_a_key(self):
        from backend.collectors.comtrade import backfill_daily

        with (
            TemporaryDirectory() as tmp,
            patch.object(backfill_daily, "sync") as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with patch.dict("os.environ", {"COMTRADE_DAILY_BUDGET": ""}):
                self.assertEqual(backfill_daily.main(Path(tmp)), 0)
            run.assert_not_called()
            with (
                patch.dict(
                    "os.environ",
                    {"COMTRADE_DAILY_BUDGET": "300", "COMTRADE_API_KEY": ""},
                ),
                self.assertRaises(SystemExit),
            ):
                backfill_daily.main(Path(tmp))
            run.assert_not_called()
            client = object()
            with patch.dict("os.environ", {"COMTRADE_DAILY_BUDGET": "300"}):
                backfill_daily.main(Path(tmp), client=client)
            run.assert_called_once_with(
                Path(tmp), client=client, stop_after=backfill_daily.STOP_AFTER_SECONDS
            )

    def test_daily_budget_is_shared_by_every_run_of_the_day(self):
        from backend.collectors.comtrade import backfill_daily
        from backend.common.quota import Limit, Quota

        with (
            TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()),
            patch("time.sleep"),
        ):
            root = Path(tmp)
            budgets = []

            def run(
                root, client, stop_after
            ):  # each run spends its whole client budget on the shared 'comtrade' counter
                budgets.append(client.budget)
                for _ in range(client.budget):
                    client.quota.acquire()

            with (
                patch.dict(
                    "os.environ",
                    {"COMTRADE_DAILY_BUDGET": "5", "COMTRADE_API_KEY": "k"},
                ),
                patch.object(backfill_daily, "sync", side_effect=run),
            ):
                Quota(
                    root, "comtrade", (Limit("requests", "day", 500, 450),)
                ).acquire()  # the weekly run's request
                for _ in range(3):
                    backfill_daily.main(root)
            self.assertEqual(budgets, [5])
            self.assertEqual(Quota(root, "comtrade").used_today()[1], 6)
