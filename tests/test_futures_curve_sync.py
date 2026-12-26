"""Listed futures curves from the IBKR collector host to the dashboard host (wire schema 2).

Collector: the futures job (fake gateway) retains curves; the outbox exports them as futures_curve / futures_run rows
and uploads them in their own schema-2 lane. Dashboard: idempotent import, publication into the pricing store,
quality-ranked settlement selection, coverage states. Synthetic quotes are test fixtures only.
"""

from contextlib import ExitStack
import dataclasses
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import scripts.ibkr_sync as ibkr_sync
from backend.markets.options import ingest
from backend.markets.options.ibkr_spool import Spool, unpack
from backend.markets.options.ibkr_wire import (
    CURVE_KINDS,
    FIELDS,
    SCHEMA_FIELDS,
    event_key,
)
from backend.markets.options.store import OptionsStore
from backend.storage import ingest as storage_ingest
from backend.storage.engine import Storage
from backend.markets.pricing import curve_sync, ibkr_futures
from backend.markets.pricing.contracts import (
    current_snapshot,
    digest_of,
    prepare_dashboard,
    select_settlements,
)
from tests.test_ibkr_futures import NOW, SPECS, FakeGateway, configure, listing, run
from tests.test_ibkr_sync import direct
from backend.markets.options.duck import OneShot  # noqa: E402


def curve_rows(spool):
    return [
        dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
        for r in spool.pending(10_000, CURVE_KINDS)
    ]


class Hosts(unittest.TestCase):
    """A collector checkout (TWS) and a dashboard checkout, each with its own root and options database."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.collector_root, self.dashboard_root = (
            base / "collector",
            base / "dashboard",
        )
        for root in (self.collector_root, self.dashboard_root):
            root.mkdir()
            configure(root)
        self.collector = OptionsStore(base / "collector.sqlite3")
        self.server = OptionsStore(base / "server.sqlite3")
        self.spool = Spool(base / "spool.sqlite3")

    def tearDown(self):
        for db in (self.collector, self.server, self.spool):
            db.close()
        self.tmp.cleanup()

    def collect(self, gateway=None, at=NOW, **source):
        summary, _ = run(
            self.collector_root,
            gateway or FakeGateway(),
            self.collector,
            configure(self.collector_root, **source),
            at,
        )
        return summary

    def transfer(self):
        self.spool.export_futures(self.collector_root)
        result = self.spool.upload(direct(self.server), origin="ibkr-mac")
        published = curve_sync.publish_imported(
            self.server, self.dashboard_root, prepare=False
        )
        return result, published


class EndToEnd(Hosts):
    def test_full_curves_reach_the_dashboard_and_restore_the_spreads(self):
        summary = self.collect()
        self.assertEqual(summary["status"], "ok")
        result, published = self.transfer()
        self.assertEqual((result["status"], result["rejected"]), ("ok", 0))
        self.assertEqual(
            published["published"], 2
        )  # live curve + prior-session settlement curve
        db = OneShot(self.server, "ibkr")
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM futures_curve_snapshots").fetchone()[0], 2
        )
        counts = dict(
            db.execute(
                "SELECT p.product, COUNT(*) FROM futures_curve_points p JOIN futures_curve_snapshots s "
                "ON s.id = p.snapshot_id WHERE s.price_type = 'live' GROUP BY p.product"
            ).fetchall()
        )
        self.assertEqual(counts, dict(CL=12, MCL=6, HO=6, RB=6, BZ=6))
        point = db.execute(
            "SELECT * FROM futures_curve_points p JOIN futures_curve_snapshots s ON s.id = p.snapshot_id "
            "WHERE s.price_type = 'live' AND p.product = 'HO' AND p.rank = 1"
        ).fetchone()
        self.assertEqual(
            (
                point["contract_id"],
                point["unit"],
                point["multiplier"],
                point["quote_status"],
                point["quality"],
            ),
            ("HOX26", "USD/gallon", 42000.0, "two_sided", "live"),
        )
        self.assertIsNotNone(point["con_id"])
        self.assertEqual(point["origin"], "ibkr_futures")
        self.assertEqual(
            db.execute(
                "SELECT DISTINCT origin FROM futures_curve_snapshots"
            ).fetchall()[0][0],
            "ibkr-mac",
        )

        dashboard = prepare_dashboard(self.dashboard_root, NOW + timedelta(minutes=1))
        self.assertEqual(dashboard["status"], "current")
        self.assertEqual(dashboard["latest"]["price_type"], "live")
        spreads = {s["id"]: s for s in dashboard["spreads"]}
        for sid in (
            "cl1_cl2",
            "cl1_cl12",
            "ho1_ho2",
            "rb1_rb2",
            "bz1_bz2",
            "bz_wti",
            "ho1_crack",
            "rb1_crack",
        ):
            self.assertIsNotNone(spreads[sid]["value"], sid)
            self.assertEqual(spreads[sid]["quality"], "live", sid)
        self.assertAlmostEqual(spreads["ho1_crack"]["value"], 42 * 2.5 - 80.0)
        coverage = {c["product"]: c["coverage"] for c in dashboard["curves"]}
        self.assertEqual(
            {p: coverage[p]["state"] for p in SPECS}, {p: "live" for p in SPECS}
        )
        self.assertEqual(coverage["CL"]["latestSettlement"], "2026-10-12")
        self.assertEqual(coverage["HO"]["settlementQuality"], "settlement")
        envelope = json.loads(
            next(
                (self.dashboard_root / "data/clean/pricing/contracts/ibkr").glob(
                    "*.json"
                )
            ).read_text()
        )
        self.assertEqual(envelope["transfer"]["collector"], "ibkr-mac")
        original = json.loads(
            next(
                (self.collector_root / "data/clean/pricing/contracts/ibkr").glob(
                    "*.json"
                )
            ).read_text()
        )
        self.assertEqual(
            (envelope["sha256"], envelope["capturedAt"]),
            (original["sha256"], original["capturedAt"]),
        )

    def test_resend_is_unchanged_and_publishes_nothing_new(self):
        self.collect()
        self.transfer()
        rows = [
            dict(kind=k, key=event_key(k, d), data=d)
            for k, d, _ in curve_sync.export_rows(self.collector_root)[0]
        ]
        response = ingest.import_batch(
            self.server, dict(schema=2, origin="ibkr-mac", rows=rows)
        )
        self.assertEqual(
            (response["inserted"], response["updated"], response["unchanged"]),
            (0, 0, len(rows)),
        )
        self.assertEqual(
            curve_sync.publish_imported(
                self.server, self.dashboard_root, prepare=False
            )["status"],
            "not_needed",
        )

    def test_curve_import_can_run_with_only_the_reserved_urgent_slot(self):
        self.collect()
        self.spool.export_futures(self.collector_root)
        rows = curve_rows(self.spool)
        settings = dataclasses.replace(
            self.server.storage.settings, light_slots=2, lock_timeout=0.25
        )
        self.server.close()
        self.server = OptionsStore(storage_obj=Storage(settings))
        storage = self.server.storage

        with ExitStack() as held:
            # Simulate two ordinary connections. The import needs the single
            # urgent slot until it reaches normal-priority bookkeeping.
            for _ in range(settings.light_slots):
                held.enter_context(storage.light_slots.acquire(settings.lock_timeout))
            record = ingest._record

            def record_after_contention(*args, **kwargs):
                held.close()
                return record(*args, **kwargs)

            with patch.object(ingest, "_record", side_effect=record_after_contention):
                payload = dict(schema=2, origin="ibkr-mac", rows=rows)
                first = ingest.import_batch(self.server, payload)

        self.assertEqual(first["inserted"], len(rows))
        self.assertEqual(first["curves_pending_publish"], 2)
        with self.server.read("ibkr") as db:
            checkpoint = storage_ingest.get_checkpoint(
                db.raw, ingest.CURVE_CHECKPOINT, "ibkr-mac"
            )
        self.assertEqual(checkpoint.rows_committed, len(rows))
        retry = ingest.import_batch(self.server, payload)
        self.assertEqual(retry["unchanged"], len(rows))
        with self.server.read("ibkr") as db:
            self.assertEqual(
                storage_ingest.get_checkpoint(
                    db.raw, ingest.CURVE_CHECKPOINT, "ibkr-mac"
                ),
                checkpoint,
            )

    def test_collector_run_health_is_shown_on_the_dashboard_host(self):
        self.collect(
            FakeGateway(errors={"BZ": [{"code": 354, "message": "not subscribed"}]})
        )
        self.transfer()
        health = json.loads(
            (self.dashboard_root / "state/contract_prices_ibkr_health.json").read_text()
        )
        self.assertEqual(
            (health["status"], health["products"]["BZ"]["status"]),
            ("partial", "not_entitled"),
        )
        self.assertEqual(health["transfer"]["collector"], "ibkr-mac")
        dashboard = prepare_dashboard(self.dashboard_root, NOW + timedelta(minutes=1))
        bz = next(c for c in dashboard["curves"] if c["product"] == "BZ")["coverage"]
        self.assertEqual(bz["state"], "not_entitled")
        self.assertEqual(bz["transfer"]["collector"], "ibkr-mac")
        self.assertIsNone(
            next(s for s in dashboard["spreads"] if s["id"] == "bz_wti")["value"]
        )
        status = curve_sync.status(
            OneShot(self.server, "ibkr"), NOW + timedelta(minutes=1)
        )
        self.assertEqual(status["last_collector_run"]["products"]["BZ"], "not_entitled")
        self.assertEqual(status["pending_publish"], 0)
        self.assertIn("live", status["products"]["HO"])

    def test_market_closed_run_still_reports_without_a_live_curve(self):
        saturday = datetime(2026, 10, 17, 15, 0, tzinfo=timezone.utc)
        summary = self.collect(FakeGateway(captured=saturday), at=saturday)
        self.assertEqual(summary["status"], "market_closed")
        self.transfer()
        kinds = dict(
            OneShot(self.server, "ibkr").execute(
                "SELECT price_type, COUNT(*) FROM futures_curve_snapshots GROUP BY price_type"
            )
        )
        self.assertEqual(
            kinds, {"settlement": 1}
        )  # Friday's settlements, no live curve
        self.assertEqual(
            json.loads(
                (
                    self.dashboard_root / "state/contract_prices_ibkr_health.json"
                ).read_text()
            )["status"],
            "market_closed",
        )


class Compatibility(Hosts):
    def test_options_rows_stay_schema_1_and_curves_use_schema_2(self):
        self.collect()
        self.spool.export_futures(self.collector_root)
        self.spool.enqueue(
            [
                (
                    "future",
                    dict(
                        con_id=1,
                        symbol="CL",
                        local_symbol="CLX6",
                        exchange="NYMEX",
                        currency="USD",
                        last_trade_date="20261020",
                        first_seen_at="2026-10-13T00:00:00Z",
                        last_seen_at="2026-10-13T00:00:00Z",
                    ),
                )
            ]
        )
        bodies = []

        def post(body):
            bodies.append(body)
            return direct(self.server)(body)

        self.assertEqual(self.spool.upload(post, origin="ibkr-mac")["status"], "ok")
        self.assertEqual(
            [(b["schema"], sorted({r["kind"] for r in b["rows"]})) for b in bodies],
            [(1, ["future"]), (2, ["futures_curve", "futures_run"])],
        )

    def test_dashboard_without_schema_2_still_takes_options_and_curves_wait(self):
        self.collect()
        self.spool.export_futures(self.collector_root)
        self.spool.enqueue(
            [
                (
                    "future",
                    dict(
                        con_id=1,
                        symbol="CL",
                        local_symbol="CLX6",
                        exchange="NYMEX",
                        currency="USD",
                        last_trade_date="20261020",
                        first_seen_at="2026-10-13T00:00:00Z",
                        last_seen_at="2026-10-13T00:00:00Z",
                    ),
                )
            ]
        )
        waiting = len(curve_rows(self.spool))

        def older_dashboard(body):  # the previous commit: schema 1 only
            if body["schema"] != 1:
                return 400, dict(
                    ok=False,
                    status=400,
                    error=f"unsupported wire schema {body['schema']}; this dashboard "
                    "accepts 1",
                    supported_schemas=[1],
                )
            return direct(self.server)(body)

        result = self.spool.upload(older_dashboard, origin="ibkr-mac")
        self.assertEqual(result["status"], "incompatible")
        self.assertIn("futures curves", result["error"])
        self.assertEqual(ibkr_sync.exit_code(result), ibkr_sync.EXIT_CONFIG)
        self.assertEqual(
            OneShot(self.server, "ibkr")
            .execute("SELECT COUNT(*) FROM futures_contracts WHERE con_id = 1")
            .fetchone()[0],
            1,
        )
        self.assertEqual(
            len(curve_rows(self.spool)), waiting
        )  # nothing parked: sent once the dashboard is upgraded
        self.assertEqual(self.spool.counts()["rejected"], 0)
        self.assertEqual(
            self.spool.upload(direct(self.server), origin="ibkr-mac")["status"], "ok"
        )
        self.assertEqual(curve_rows(self.spool), [])

    def test_curve_kinds_are_not_part_of_schema_1(self):
        self.collect()
        self.spool.export_futures(self.collector_root)
        rows = curve_rows(self.spool)
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(
                self.server, dict(schema=1, origin="confused-client", rows=rows)
            )
        self.assertEqual(ctx.exception.status, 422)
        self.assertIn("needs wire schema 2", ctx.exception.rejected[0]["error"])
        self.assertEqual(
            OneShot(self.server, "ibkr")
            .execute("SELECT COUNT(*) FROM futures_curve_snapshots")
            .fetchone()[0],
            0,
        )

    def test_schema_2_keeps_the_frozen_schema_1_fields(self):
        for kind, fields in FIELDS.items():
            self.assertEqual(SCHEMA_FIELDS[2][kind], fields, kind)
        self.assertEqual(set(SCHEMA_FIELDS[1]), set(FIELDS))

    def test_old_options_batch_is_accepted_by_the_new_dashboard(self):
        old = dict(
            schema=1,
            origin="old-client",
            rows=[
                dict(
                    kind="future",
                    key="future:7",
                    data=dict(
                        con_id=7,
                        symbol="CL",
                        local_symbol="CLZ6",
                        exchange="NYMEX",
                        currency="USD",
                        last_trade_date="20261119",
                        first_seen_at="2026-10-13T00:00:00Z",
                        last_seen_at="2026-10-13T00:00:00Z",
                    ),
                )
            ],
        )
        response = ingest.import_batch(self.server, old)
        self.assertEqual(
            (response["inserted"], response["curves_pending_publish"]), (1, 0)
        )


class ServerValidation(Hosts):
    def rows(self):
        self.collect()
        self.spool.export_futures(self.collector_root)
        return [r for r in curve_rows(self.spool) if r["kind"] == "futures_curve"]

    def reject(self, row):
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(self.server, dict(schema=2, origin="t", rows=[row]))
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(
            OneShot(self.server, "ibkr")
            .execute("SELECT COUNT(*) FROM futures_curve_snapshots")
            .fetchone()[0],
            0,
        )
        return ctx.exception.rejected[0]["error"]

    def resign(self, row, snapshot):
        data = dict(
            row["data"],
            snapshot=curve_sync.canonical(snapshot),
            sha256=digest_of(snapshot),
        )
        return dict(row, data=data, key=event_key("futures_curve", data))

    def test_tampered_or_inconsistent_rows_are_rejected(self):
        row = self.rows()[0]
        snapshot = json.loads(row["data"]["snapshot"])
        changed = json.loads(row["data"]["snapshot"])
        changed["contracts"][0]["close"] = 1.0  # content changed, sha256 kept
        self.assertIn(
            "does not match",
            self.reject(
                dict(
                    row, data=dict(row["data"], snapshot=curve_sync.canonical(changed))
                )
            ),
        )
        self.assertIn(
            "header",
            self.reject(dict(row, data=dict(row["data"], trading_date="2026-01-02"))),
        )
        self.assertIn(
            "curve_version",
            self.reject(dict(row, data=dict(row["data"], curve_version=9))),
        )
        snapshot["contracts"][0]["unit"] = "USD/gallon"
        self.assertIn("unit", self.reject(self.resign(row, snapshot)))

    def test_units_and_multipliers_are_checked(self):
        row = next(r for r in self.rows() if r["data"]["price_type"] == "live")
        snapshot = json.loads(row["data"]["snapshot"])
        ho = next(r for r in snapshot["contracts"] if r["product"] == "HO")
        cents = json.loads(json.dumps(snapshot))
        target = next(
            r for r in cents["contracts"] if r["contract_id"] == ho["contract_id"]
        )
        target.update(price=250.0, bid=249.95, ask=250.05, mid=250.0)
        self.assertIn(
            "plausible USD/gallon range", self.reject(self.resign(row, cents))
        )
        wrong = json.loads(json.dumps(snapshot))
        next(r for r in wrong["contracts"] if r["product"] == "MCL")["multiplier"] = (
            1000.0
        )
        self.assertIn("contract size 100", self.reject(self.resign(row, wrong)))

    def test_multiplier_of_another_contract_size_is_never_selected(self):
        wrong = [dataclasses.replace(f, multiplier=10.0) for f in listing("MCL")]
        spec = dict(SPECS["MCL"], multiplier=100)
        self.assertEqual(ibkr_futures.select(wrong, spec, NOW), [])
        self.assertEqual(len(ibkr_futures.select(listing("MCL"), spec, NOW)), 6)
        path = self.collector_root / "config/contract_prices.json"
        config = json.loads(path.read_text())
        config["sources"][0]["products"]["HO"]["multiplier"] = 1000
        path.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "multiplier differs"):
            ibkr_futures.require_source(self.collector_root)


class QualityPrecedence(unittest.TestCase):
    """A derived options-close settlement fills gaps but never replaces a direct futures settlement."""

    def envelope(
        self, quality, captured, products=("CL",), price=80.0, date="2026-10-12"
    ):
        method = dict(
            settlement="futures_close", derived_settlement="options_underlying_close"
        )[quality]
        contracts = [
            dict(
                product=p,
                exchange="NYMEX",
                contract_id=f"{p}X26",
                delivery_month="2026-11",
                price=price,
                price_at="2026-10-12T18:30:00+00:00",
                unit="USD/barrel",
            )
            for p in products
        ]
        snapshot = dict(
            source="ibkr",
            observed_at="2026-10-12T18:30:00+00:00",
            trading_date=date,
            price_type="settlement",
            price_field="settlement",
            front_months={p: "2026-11" for p in products},
            contracts=contracts,
            provenance=dict(method=method, quality=quality),
        )
        return dict(capturedAt=captured, sha256=digest_of(snapshot), snapshot=snapshot)

    def test_direct_settlement_wins_whatever_arrives_last(self):
        direct_ = self.envelope("settlement", "2026-10-13T01:00:00+00:00", price=80.0)
        derived = self.envelope(
            "derived_settlement", "2026-10-14T01:00:00+00:00", price=79.0
        )
        for order in ([direct_, derived], [derived, direct_]):
            (session,) = select_settlements(order)
            self.assertEqual(session["contracts"][0]["price"], 80.0)
            self.assertEqual(
                (session["quality"], session["contracts"][0]["quality"]),
                ("settlement", "settlement"),
            )

    def test_derived_fills_a_missing_session_or_product_and_is_labelled(self):
        direct_ = self.envelope(
            "settlement", "2026-10-13T01:00:00+00:00", products=("HO",), price=2.5
        )
        derived = self.envelope(
            "derived_settlement", "2026-10-13T02:00:00+00:00", products=("CL",)
        )
        (session,) = select_settlements([direct_, derived])
        self.assertEqual(
            {r["product"]: r["quality"] for r in session["contracts"]},
            dict(CL="derived_settlement", HO="settlement"),
        )
        self.assertEqual(session["quality"], "mixed")
        self.assertEqual(
            session["provenance"]["products"]["CL"]["method"],
            "options_underlying_close",
        )

    def test_unpriced_direct_capture_does_not_hide_a_priced_fallback(self):
        direct_ = self.envelope("settlement", "2026-10-13T01:00:00+00:00", price=None)
        derived = self.envelope(
            "derived_settlement", "2026-10-13T02:00:00+00:00", price=79.5
        )
        (session,) = select_settlements([direct_, derived])
        self.assertEqual(
            (session["contracts"][0]["price"], session["quality"]),
            (79.5, "derived_settlement"),
        )

    def test_legacy_backfill_without_provenance_is_recognised_as_derived(self):
        envelope = self.envelope("derived_settlement", "2026-10-13T01:00:00+00:00")
        snapshot = {k: v for k, v in envelope["snapshot"].items() if k != "provenance"}
        snapshot["settlement_basis"] = (
            "IBKR close field reported with options-collector underlying quotes (backfill)"
        )
        newer = self.envelope("settlement", "2026-10-12T23:00:00+00:00", price=81.0)
        (session,) = select_settlements([dict(envelope, snapshot=snapshot), newer])
        self.assertEqual(session["contracts"][0]["price"], 81.0)

    def test_backfill_on_the_dashboard_never_overrides_imported_direct_curves(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = configure(root)
            store = OptionsStore(":memory:")
            try:
                run(root, FakeGateway(), store, source)  # direct curves, as if imported
                captured = NOW.isoformat().replace("+00:00", "Z")
                for i, future in enumerate(
                    sorted(listing("CL"), key=lambda f: f.contract_month)[:6]
                ):
                    OneShot(store).execute(
                        "INSERT INTO option_snapshot_runs(id, symbol, exchange, started_at, status, trading_date, "
                        "config, selected_futures) VALUES (1, 'CL', 'NYMEX', ?, 'ok', '2026-10-13', '{}', '[]') "
                        "ON CONFLICT DO NOTHING",
                        (captured,),
                    )
                    OneShot(store).execute(
                        "INSERT INTO option_underlying_quotes(run_id, future_con_id, captured_at, bid, ask, close) "
                        "VALUES (1, ?, ?, ?, ?, ?)",
                        (future.con_id, captured, 70.0, 70.1, 70.0 - i),
                    )
                summary = ibkr_futures.backfill_option_closes(
                    store, source, root, clock=lambda: NOW + timedelta(hours=1)
                )
                self.assertEqual(summary["written"], 1)
                dashboard = prepare_dashboard(root, NOW + timedelta(minutes=1))
                session = next(
                    s for s in dashboard["snapshots"] if s["price_type"] == "settlement"
                )
                cl = [r for r in session["contracts"] if r["product"] == "CL"]
                self.assertEqual({r["quality"] for r in cl}, {"settlement"})
                self.assertAlmostEqual(
                    cl[0]["price"], 79.0
                )  # the direct close, not the derived 70.0
                derived = [
                    json.loads(p.read_text())["snapshot"]
                    for p in (root / "data/clean/pricing/contracts/ibkr").glob("*.json")
                ]
                derived = [
                    s
                    for s in derived
                    if (s.get("provenance") or {}).get("method")
                    == "options_underlying_close"
                ]
                self.assertEqual(
                    {r["product"] for r in derived[0]["contracts"]}, {"CL"}
                )  # nothing copied from direct
            finally:
                store.close()


class CurrentCurve(unittest.TestCase):
    def test_stale_live_quote_falls_back_to_the_latest_settlement(self):
        settled = dict(price_type="settlement", observed_at="2026-10-12T18:30:00+00:00")
        live = dict(price_type="live", observed_at="2026-10-13T15:00:00+00:00")
        self.assertIs(
            current_snapshot([settled, live], NOW + timedelta(minutes=20), 1800), live
        )
        self.assertIs(
            current_snapshot([settled, live], NOW + timedelta(minutes=31), 1800),
            settled,
        )
        self.assertIs(
            current_snapshot([live], NOW + timedelta(days=2), 1800), live
        )  # nothing better: shown, stale
        self.assertIsNone(current_snapshot([], NOW, 1800))

    def test_dashboard_reports_stale_live_then_the_settlement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = OptionsStore(":memory:")
            try:
                run(root, FakeGateway(), store)
            finally:
                store.close()
            self.assertEqual(
                prepare_dashboard(root, NOW + timedelta(minutes=10))["latest"][
                    "price_type"
                ],
                "live",
            )
            later = prepare_dashboard(root, NOW + timedelta(hours=1))
            self.assertEqual(
                (later["latest"]["price_type"], later["latest"]["trading_date"]),
                ("settlement", "2026-10-12"),
            )
            self.assertEqual(later["curves"][0]["coverage"]["state"], "settlement")


class CollectorScheduling(unittest.TestCase):
    def test_cadence_depends_on_globex(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = configure(root)
            self.assertEqual(
                ibkr_futures.due(root, source, NOW), (True, "no previous run")
            )
            (root / "state").mkdir()
            (root / "state/contract_prices_ibkr_health.json").write_text(
                json.dumps(dict(started_at=NOW.isoformat()))
            )
            self.assertFalse(
                ibkr_futures.due(root, source, NOW + timedelta(minutes=10))[0]
            )
            self.assertTrue(
                ibkr_futures.due(root, source, NOW + timedelta(minutes=15))[0]
            )
            saturday = datetime(2026, 10, 17, 15, 0, tzinfo=timezone.utc)
            (root / "state/contract_prices_ibkr_health.json").write_text(
                json.dumps(dict(started_at=saturday.isoformat()))
            )
            self.assertFalse(
                ibkr_futures.due(root, source, saturday + timedelta(minutes=90))[0]
            )
            self.assertTrue(
                ibkr_futures.due(root, source, saturday + timedelta(hours=3))[0]
            )

    def test_one_capture_per_clock_slot_so_a_late_run_does_not_shift_later_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = configure(root)
            (root / "state").mkdir()
            late = datetime(
                2026, 10, 13, 14, 3, 30, tzinfo=timezone.utc
            )  # the 14:00 slot's capture started late
            (root / "state/contract_prices_ibkr_health.json").write_text(
                json.dumps(dict(started_at=late.isoformat()))
            )
            self.assertFalse(
                ibkr_futures.due(root, source, late + timedelta(minutes=5))[0]
            )  # same slot
            self.assertTrue(
                ibkr_futures.due(
                    root, source, datetime(2026, 10, 13, 14, 15, 5, tzinfo=timezone.utc)
                )[0]
            )
            early = datetime(
                2026, 10, 13, 14, 12, 0, tzinfo=timezone.utc
            )  # too close to the next slot: half apart
            (root / "state/contract_prices_ibkr_health.json").write_text(
                json.dumps(dict(started_at=early.isoformat()))
            )
            self.assertFalse(
                ibkr_futures.due(
                    root, source, datetime(2026, 10, 13, 14, 15, 5, tzinfo=timezone.utc)
                )[0]
            )
            self.assertTrue(
                ibkr_futures.due(
                    root,
                    source,
                    datetime(2026, 10, 13, 14, 19, 30, tzinfo=timezone.utc),
                )[0]
            )

    def test_aligned_interval_rule_runs_on_the_clock(self):
        from backend.orchestration.schedule import interval_next

        rule = {"kind": "interval", "hours": 0.25, "align": True}
        self.assertEqual(
            interval_next(rule, datetime(2026, 12, 8, 14, 18, 18, tzinfo=timezone.utc)),
            datetime(2026, 12, 8, 14, 30, tzinfo=timezone.utc),
        )
        self.assertEqual(
            interval_next(rule, datetime(2026, 12, 8, 14, 30, tzinfo=timezone.utc)),
            datetime(2026, 12, 8, 14, 45, tzinfo=timezone.utc),
        )
        self.assertEqual(
            interval_next(
                {"kind": "interval", "hours": 0.25},
                datetime(2026, 12, 8, 14, 18, 18, tzinfo=timezone.utc),
            ),
            datetime(2026, 12, 8, 14, 33, 18, tzinfo=timezone.utc),
        )

    def test_market_data_requests_respect_the_line_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gateway = FakeGateway()
            batches = []
            original = gateway.snapshot

            def snapshot(con_ids, ticks, wait):
                batches.append(len(con_ids))
                return original(con_ids, ticks, wait)

            gateway.snapshot = snapshot
            summary, store = run(
                root, gateway, source=configure(root, max_market_data_lines=10)
            )
            self.assertEqual(summary["status"], "ok")
            self.assertEqual(batches, [10, 10, 10, 6])
            self.assertEqual(summary["request_batches"], 4)

    def test_ibkr_sync_runs_snapshot_then_futures_against_the_collector_database(self):
        config = ibkr_sync.settings(
            Path("/repo"), dict(IBKR_SYNC_COLLECTOR_DB="/data/c.sqlite3")
        )
        self.assertEqual(ibkr_sync.collect_jobs(config), ["snapshot", "futures"])
        calls = []

        class Done:
            returncode = 0

        with patch(
            "scripts.ibkr_sync.subprocess.run",
            side_effect=lambda command, **kw: calls.append(command) or Done(),
        ):
            self.assertEqual(ibkr_sync.collect(config)["status"], "ok")
        self.assertEqual(
            [c[3:6] for c in calls],
            [["--job", "snapshot", "--if-due"], ["--job", "futures", "--if-due"]],
        )
        self.assertTrue(all(c[-2:] == ["--db", "/data/c.sqlite3"] for c in calls))
        self.assertIn("--no-prepare", calls[1])
        self.assertEqual(ibkr_sync.collect_jobs(dict(config, collect="none")), [])
        self.assertEqual(
            ibkr_sync.collect_jobs(dict(config, collect="snapshot")), ["snapshot"]
        )
        with self.assertRaises(SystemExit):
            ibkr_sync.collect_jobs(dict(config, collect="snapshot,bogus"))

    def test_futures_job_if_due_skips_without_contacting_ibkr(self):
        import scripts.sync_options as sync_options

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            (root / "config/options.json").write_text(
                (
                    Path(__file__).resolve().parent.parent / "config/options.json"
                ).read_text()
            )
            (root / "state").mkdir()
            (root / "state/contract_prices_ibkr_health.json").write_text(
                json.dumps(dict(started_at=datetime.now(timezone.utc).isoformat()))
            )

            def no_gateway(_settings):
                raise AssertionError(
                    "IBKR must not be contacted when the futures job is not due"
                )

            code = sync_options.main(
                ["--job", "futures", "--if-due", "--db", str(root / "c.sqlite3")],
                root=root,
                gateway_factory=no_gateway,
            )
            self.assertEqual(code, 0)


class CollectorRetention(Hosts):
    def test_intraday_curves_are_pruned_only_after_upload(self):
        self.collect()  # 2026-10-13: older than the 7-day retention by now
        intraday = self.collector_root / "data/clean/pricing/contracts/ibkr/intraday"
        (intraday / "2026-10-01").mkdir(parents=True)
        self.spool.export_futures(self.collector_root)
        self.assertEqual(
            self.spool.busy_curve_dates(), {"2026-10-12", "2026-10-13", "run"}
        )
        self.assertEqual(
            curve_sync.prune_intraday(
                self.collector_root, 7, self.spool.busy_curve_dates()
            ),
            1,
        )
        self.assertEqual(
            [d.name for d in intraday.iterdir()], ["2026-10-13"]
        )  # still waiting for the dashboard
        self.spool.upload(direct(self.server), origin="ibkr-mac")
        self.assertEqual(
            curve_sync.prune_intraday(
                self.collector_root, 7, self.spool.busy_curve_dates()
            ),
            1,
        )
        self.assertEqual(list(intraday.iterdir()), [])
        self.assertEqual(
            len(list((intraday.parent).glob("*.json"))), 1
        )  # settlement curves are kept

    def test_busy_dates_are_kept(self):
        intraday = self.collector_root / "data/clean/pricing/contracts/ibkr/intraday"
        for name in ("2026-10-01", "2026-10-02"):
            (intraday / name).mkdir(parents=True)
        self.assertEqual(
            curve_sync.prune_intraday(self.collector_root, 7, {"2026-10-02"}), 1
        )
        self.assertTrue((intraday / "2026-10-02").exists())

    def test_imported_curves_are_never_exported_back(self):
        self.collect()
        self.transfer()
        rows, _ = curve_sync.export_rows(self.dashboard_root)
        self.assertEqual([k for k, _, _ in rows], [])


if __name__ == "__main__":
    unittest.main()
