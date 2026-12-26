"""IBKR collector host -> dashboard host sync: outbox, export checkpoint, batched idempotent
import, outages, authentication, crash safety, retention. Offline: fake IBKR gateway, temp databases, and a local
HTTP server standing in for the dashboard's /api/ibkr/import."""

import dataclasses
import fcntl
import json
import shutil
import socket
import tempfile
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import scripts.ibkr_sync as ibkr_sync
from backend.analytics.risk_intel import book, scenarios
from backend.markets.options import api, ingest, portfolio
from backend.markets.options.collector import SnapshotCollector
from backend.markets.options.duck import OneShot
from backend.markets.options.ibkr_spool import Spool, TransportError, pack, unpack
from backend.markets.options.ibkr_wire import FIELDS, REQUIRED, event_key
from backend.markets.options.store import OptionsStore
from tests.test_options import NOON, FakeGateway, config, full_raw, future, option

TOKEN = "test-token-0123456789"
OBS_PER_RUN = (
    24  # options the FakeGateway chain returns for months=3 (tests.test_options)
)


def direct(server):
    """post() that calls the importer in-process, like the dashboard server after authentication."""

    def post(body):
        try:
            return 200, dict(
                ok=True, data=ingest.import_batch(server, json.loads(json.dumps(body)))
            )
        except ingest.IngestError as exc:
            return exc.status, dict(
                ok=False, status=exc.status, error=str(exc), rejected=exc.rejected
            )

    return post


def offline(_body):
    raise TransportError("connection failed (ConnectionError)")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.collector = OptionsStore(self.dir / "collector.sqlite3")
        self.server = OptionsStore(self.dir / "server.sqlite3")
        self.spool = Spool(self.dir / "spool.sqlite3")

    def tearDown(self):
        for db in (self.collector, self.server, self.spool):
            db.close()
        self.tmp.cleanup()

    def collect(self, hours=0, **gateway):
        return SnapshotCollector(
            FakeGateway(**gateway),
            self.collector,
            config(),
            clock=lambda: NOON + timedelta(hours=hours),
        ).run("CL", months=3)

    def count(self, table, db=None):
        return (
            OneShot(db or self.server)
            .execute(f"SELECT COUNT(*) FROM {table}")
            .fetchone()[0]
        )

    def snapshot(self):
        """Every imported table's content (no ids), to prove a resend changes nothing."""
        db = OneShot(self.server)
        return {
            t: sorted(map(tuple, db.execute(f"SELECT * FROM {t}").fetchall()))
            for t in (
                "futures_contracts",
                "option_expiries",
                "option_contracts",
                "option_snapshot_runs",
                "option_underlying_quotes",
                "option_observations",
                "option_run_events",
            )
        }

    def upload(self, post=None, **kw):
        return self.spool.upload(post or direct(self.server), origin="test-host", **kw)


class DeltaExposure(Base):
    def test_model_and_fallback_delta_with_unverified_futures(self):
        raw = full_raw("C")
        self.collect(raws={102: raw})
        db = OneShot(self.collector)
        portfolio.add_position(db, "OPTION", 10, option_con_id=102)
        initial = portfolio.evaluate(db, now=NOON)
        self.assertEqual(initial["positions"][0]["values"]["greek_source"], "model")
        self.assertEqual(initial["totals"]["barrel_delta"], 5_000)

        raw["modelGreeks"]["delta"] = 50
        self.collect(hours=1, raws={102: raw})
        now = NOON + timedelta(hours=1)
        cfg = {"portfolio": {}, "pricing": {}}

        def evaluate():
            loaded = book.evaluate(db, config(), cfg, "latest", now)
            risk = book.reprice(loaded, config(), cfg, now, None)
            return risk, scenarios.run(risk, 2)

        clean, control = evaluate()
        self.assertEqual(clean["positions"][0]["ibkr"]["greek_source"], "bid_ask_mean")
        self.assertEqual(clean["totals"]["barrel_delta"], 5_000)
        self.assertTrue(control["coverage"]["complete"])
        self.assertGreater(control["pnl_usd"], 0)

        # Simulate previously admitted futures alongside a priceable call.
        for cid in (3, 4):
            portfolio.add_position(db, "FUTURE", -10, future_con_id=cid, now=now)
        with self.collector.write() as con:
            con.execute("UPDATE futures_contracts SET multiplier=100 WHERE con_id=3")
            con.execute(
                "UPDATE futures_contracts SET last_trade_date='', real_expiration_date='' WHERE con_id=4"
            )
        mixed, shock = evaluate()
        self.assertEqual(mixed["totals"]["barrel_delta"], 5_000)
        self.assertEqual(mixed["totals"]["missing"]["barrel_delta"], 2)
        self.assertEqual(shock["pnl_usd"], control["pnl_usd"])
        coverage = shock["coverage"]
        self.assertFalse(coverage["complete"])
        self.assertEqual((coverage["active"], coverage["priced"]), (3, 1))
        reasons = {p["id"]: p["reason"] for p in coverage["excluded"]}
        _, wrong, undated = mixed["positions"]
        self.assertIn("reviewed contract size", reasons[wrong["id"]])
        self.assertEqual(reasons[undated["id"]], portfolio.UNVERIFIED_FUTURE_EXPIRY)

    def test_malformed_model_delta_falls_back_to_two_sided_delta(self):
        call, put, invalid = full_raw("C"), full_raw("P"), full_raw("C")
        call["modelGreeks"]["delta"] = 50
        put["modelGreeks"].pop("delta")
        for source in ("modelGreeks", "bidGreeks", "askGreeks"):
            invalid[source]["delta"] = 50
        # A complete last computation does not supply portfolio exposure.
        invalid["lastGreeks"] = full_raw("C")["modelGreeks"]
        self.collect(raws={102: call, 103: put, 100: invalid})
        db = OneShot(self.collector)
        observations = {
            row["con_id"]: row
            for row in db.execute(
                "SELECT c.con_id, o.model_delta, o.status, o.raw "
                "FROM option_observations o JOIN option_contracts c ON c.id=o.option_contract_id"
            )
        }
        self.assertIsNone(observations[102]["model_delta"])
        self.assertEqual(
            json.loads(observations[102]["raw"])["modelGreeks"]["delta"], 50
        )
        self.assertEqual(observations[102]["status"], "complete")
        self.assertEqual(observations[100]["status"], "partial")

        risk_config = {"portfolio": {}, "pricing": {}}

        def evaluate():
            result = portfolio.evaluate(db, now=NOON)
            loaded = book.evaluate(db, config(), risk_config, "latest", NOON)
            risk = book.reprice(loaded, config(), risk_config, NOON, None)
            self.assertEqual(risk["totals"], result["totals"])
            return result, risk

        portfolio.add_position(db, "OPTION", 10, option_con_id=102)
        result, risk = evaluate()
        self.assertEqual(result["totals"]["barrel_delta"], 5_000)
        self.assertEqual(risk["positions"][0]["ibkr"]["greek_source"], "bid_ask_mean")

        expected = [5_000, -500, -1_000, 1_500, None]
        for con_id, quantity in ((102, -1), (103, 2), (103, -3), (100, 1)):
            portfolio.add_position(db, "OPTION", quantity, option_con_id=con_id)
        result, risk = evaluate()
        for positions in (result["positions"], risk["positions"]):
            self.assertEqual(
                [p["exposure"]["barrel_delta"] for p in positions], expected
            )
        self.assertEqual(result["totals"]["barrel_delta"], 5_000)
        self.assertEqual(result["totals"]["missing"]["barrel_delta"], 1)
        self.assertIn("delta", result["positions"][-1]["missing"])
        self.assertEqual(risk["positions"][-1]["status"], "partial")


class SyncScenarios(Base):
    def test_1_batch_is_imported(self):
        run = self.collect()
        exported = self.spool.export_runs(self.collector)
        self.assertEqual(exported["runs_queued"], 1)
        result = self.upload(batch_size=500)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            self.spool.counts(),
            dict(pending=0, rejected=0, uploaded=exported["rows_queued"]),
        )
        self.assertEqual(
            self.count("option_observations"),
            self.count("option_observations", self.collector),
        )
        self.assertEqual(self.count("option_snapshot_runs"), 1)
        local = (
            OneShot(self.collector)
            .execute(
                "SELECT status, started_at FROM option_snapshot_runs WHERE id = ?",
                (run["run_id"],),
            )
            .fetchone()
        )
        remote = (
            OneShot(self.server)
            .execute(
                "SELECT r.status, r.started_at, s.source_key FROM option_snapshot_runs r "
                "JOIN ibkr_run_sources s ON s.run_id = r.id"
            )
            .fetchone()
        )
        self.assertEqual(tuple(remote)[:2], tuple(local))
        self.assertEqual(remote["source_key"], f"CL|{local['started_at']}")
        # Observations point at the server's own contract / quote rows, not the collector's ids.
        orphans = (
            OneShot(self.server)
            .execute(
                "SELECT COUNT(*) FROM option_observations o LEFT JOIN option_contracts c ON c.id = o.option_contract_id "
                "LEFT JOIN option_underlying_quotes q ON q.id = o.underlying_quote_id WHERE c.id IS NULL OR "
                "(o.underlying_quote_id IS NOT NULL AND q.id IS NULL)"
            )
            .fetchone()[0]
        )
        self.assertEqual(orphans, 0)
        self.assertEqual(ingest.status(self.server)["runs_pending_analysis"], 1)

    def test_2_same_batch_twice_creates_no_duplicates(self):
        self.collect()
        self.spool.export_runs(self.collector)
        body = dict(
            schema=1,
            origin="t",
            rows=[
                dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
                for r in self.spool.pending(10_000)
            ],
        )
        first = ingest.import_batch(self.server, body)
        before = self.snapshot()
        second = ingest.import_batch(self.server, body)
        self.assertEqual(first["inserted"], len(body["rows"]))
        self.assertEqual(
            (second["inserted"], second["updated"], second["unchanged"]),
            (0, 0, len(body["rows"])),
        )
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(
            second["runs_ready"], 0
        )  # a resent completion marker never re-queues analytics

    def test_3_dashboard_unavailable_keeps_rows(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        result = self.upload(offline)
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(self.spool.counts()["pending"], queued)
        status = self.spool.status()
        self.assertIn("dashboard unavailable", status["last_error"]["error"])
        self.assertEqual(status["oldest_pending_attempts"], 1)
        self.assertEqual(self.count("option_observations"), 0)

    def test_4_dashboard_back_uploads_pending_rows(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        self.upload(offline)
        result = self.upload(batch_size=7)
        self.assertEqual((result["status"], result["uploaded"]), ("ok", queued))
        self.assertEqual(self.spool.counts()["pending"], 0)
        self.assertEqual(
            self.count("option_observations"),
            self.count("option_observations", self.collector),
        )

    def test_5_killed_between_batches_resumes(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        self.upload(
            batch_size=10, max_batches=2
        )  # the process stops after two batches (bounded pass / kill)
        self.assertEqual(self.spool.counts()["pending"], queued - 20)
        # Killed after the server committed but before the client marked the batch: it is simply sent again.
        rows = self.spool.pending(10)
        ingest.import_batch(
            self.server,
            dict(
                schema=1,
                origin="t",
                rows=[
                    dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
                    for r in rows
                ],
            ),
        )
        result = self.upload(batch_size=10)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["unchanged"], 10)
        self.assertEqual(self.spool.counts()["pending"], 0)
        self.assertEqual(
            self.count("option_observations"),
            self.count("option_observations", self.collector),
        )

    def test_6_overlapping_batches_and_new_runs_upsert(self):
        self.collect()
        self.spool.export_runs(self.collector)
        self.upload()
        self.collect(hours=3, raws=None)
        exported = self.spool.export_runs(self.collector)
        # Contracts and futures were already sent: only the new run's rows are queued.
        kinds = {r["kind"] for r in self.spool.pending(10_000)}
        self.assertNotIn("option_contract", kinds)
        self.assertEqual(exported["runs_queued"], 1)
        # Force an overlap: re-send everything the outbox ever held, as a client with a lost checkpoint would.
        with self.spool.db:
            self.spool.db.execute("UPDATE outbox SET uploaded_at = NULL")
        self.spool.set_checkpoint(0)
        self.spool.export_runs(self.collector)
        result = self.upload()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.count("option_snapshot_runs"), 2)
        self.assertEqual(
            self.count("option_observations"), 2 * self.count("option_contracts")
        )
        self.assertGreater(result["unchanged"], 0)

    def test_7_wrong_token_is_rejected_and_rows_stay_pending(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        with DashboardStub(self.server) as stub:
            cfg = dict(url=stub.url, token="wrong", connect_timeout=2, read_timeout=5)
            result = self.upload(ibkr_sync.http_post(cfg))
            self.assertEqual(result["status"], "auth_failed")
            self.assertEqual(self.spool.counts()["pending"], queued)
            self.assertEqual(stub.requests, 1)
            self.assertNotIn(
                "wrong", json.dumps(self.spool.status())
            )  # the token is never stored or logged
            self.assertEqual(ibkr_sync.exit_code(result), ibkr_sync.EXIT_CONFIG)
            result = self.upload(ibkr_sync.http_post(dict(cfg, token=TOKEN)))
            self.assertEqual(result["status"], "ok")
        self.assertEqual(self.spool.counts()["pending"], 0)
        self.assertEqual(
            self.count("option_observations"),
            self.count("option_observations", self.collector),
        )

    def test_8_uploaded_rows_older_than_retention_are_removed(self):
        self.collect()
        self.spool.export_runs(self.collector)
        self.upload()
        uploaded = self.spool.counts()["uploaded"]
        self.assertEqual(
            self.spool.cleanup(retention_days=7)["deleted"], 0
        )  # still inside the retention window
        with self.spool.db:
            self.spool.db.execute(
                "UPDATE outbox SET uploaded_at = '2026-01-01T00:00:00.000Z' WHERE id IN "
                "(SELECT id FROM outbox ORDER BY id LIMIT 5)"
            )
        self.assertEqual(self.spool.cleanup(retention_days=7)["deleted"], 5)
        self.assertEqual(self.spool.counts()["uploaded"], uploaded - 5)
        # A later export may re-queue rows whose outbox entries were deleted (overlap); the server holds them already.
        self.spool.export_runs(self.collector)
        self.assertEqual(self.upload()["inserted"], 0)

    def test_9_cleanup_never_removes_unsent_rows(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        with self.spool.db:
            self.spool.db.execute(
                "UPDATE outbox SET created_at = '2020-01-01T00:00:00.000Z'"
            )
            self.spool.db.execute(
                "UPDATE outbox SET rejected_at = '2020-01-01T00:00:00.000Z' WHERE id IN "
                "(SELECT id FROM outbox ORDER BY id DESC LIMIT 2)"
            )
        self.assertEqual(self.spool.cleanup(retention_days=0)["deleted"], 0)
        self.assertEqual(
            self.spool.counts(), dict(pending=queued - 2, rejected=2, uploaded=0)
        )


class ServerSafety(Base):
    def rows(self):
        self.collect()
        self.spool.export_runs(self.collector)
        return [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]

    def _staggered_run(self):
        rows = self.rows()
        prefix, observations, tail = [], [], []
        for row in rows:
            kind = row["kind"]
            if kind in {"run", "run_complete"}:
                row["data"]["finished_at"] = "2026-10-12T16:00:02.000Z"
            if kind == "observation":
                observations.append(row)
            elif kind in {"run_event", "run_complete"}:
                tail.append(row)
            else:
                prefix.append(row)
        observations.sort(key=lambda row: row["data"]["option_con_id"])
        self.assertEqual(
            [row["data"]["option_con_id"] for row in observations[:3]], [100, 101, 102]
        )
        for row in observations[3:]:
            row["data"]["captured_at"] = "2026-10-12T16:00:01.000Z"
        return prefix, observations, tail

    def _request(self, store, endpoint="expiry-overview", **params):
        return api.run(endpoint, params, db_path=store.root)

    def test_partial_run_hidden_from_portfolio_risk_and_volatility(self):
        from backend.markets.options.volatility.store import VolatilityStore

        prefix, observations, tail = self._staggered_run()

        def send(rows):
            ingest.import_batch(self.server, dict(schema=1, rows=rows))

        send(prefix + observations[:3])
        db = OneShot(self.server)
        portfolio.add_position(db, "OPTION", 10, option_con_id=102)
        settings = {"portfolio": {}, "pricing": {}}
        vol = VolatilityStore(self.server)
        self.addCleanup(vol.close)
        for stage in ("partial", "all_rows", "published"):
            with self.subTest(stage=stage):
                if stage == "all_rows":
                    send(observations[3:])
                if stage == "published":
                    send(tail)
                now = NOON + timedelta(seconds=3)
                report = portfolio.evaluate(db, now=now)
                risk = book.reprice(
                    book.evaluate(db, config(), settings, "latest", now),
                    config(),
                    settings,
                    now,
                    None,
                )
                self.assertEqual(report["totals"], risk["totals"])
                if stage == "published":
                    self.assertIsNotNone(vol.latest_snapshot_run("CL"))
                    self.assertIsNotNone(report["totals"]["barrel_delta"])
                else:
                    self.assertIsNone(vol.latest_snapshot_run("CL"))
                    self.assertIsNone(report["totals"]["barrel_delta"])
                    self.assertIsNone(risk["positions"][0]["forward"])
                    self.assertFalse(risk["quality"]["complete"])

    def test_split_import_publication_is_independent_of_ingestion_reads(self):
        prefix, observations, tail = self._staggered_run()
        early = "2026-10-12T16:00:00.000Z"
        late = "2026-10-12T16:00:02.000Z"
        expected = None
        empty = dict(status="no_data", expiries=[])
        for mode in ("full", "cold", "warm", "rejected", "marker_last"):
            with self.subTest(mode=mode):
                store = OptionsStore(self.dir / mode / "options.sqlite3")
                self.addCleanup(store.close)

                def send(rows):
                    return ingest.import_batch(store, dict(schema=1, rows=rows))

                if mode == "full":
                    send(prefix + observations + tail)
                else:
                    send(prefix + observations[:3])
                    if mode == "marker_last":
                        self.assertEqual(self._request(store), empty)
                    if mode in ("rejected", "marker_last"):
                        with self.assertRaises(ingest.IngestError) as caught:
                            send([tail[-1]])
                        self.assertEqual(caught.exception.status, 422)
                        self.assertIn(
                            "3 observations stored, 24 sent",
                            caught.exception.rejected[0]["error"],
                        )
                        self.assertEqual(self.count("ibkr_ingest_runs", store), 0)
                    if mode != "cold":
                        self.assertEqual(self._request(store), empty)
                        self.assertEqual(
                            self._request(store, "option-scan", as_of=early)["status"],
                            "no_data",
                        )
                        self.assertEqual(
                            self._request(store, "gamma-series", rank="1")["status"],
                            "no_data",
                        )
                    if mode == "marker_last":
                        send(observations[3:])
                        self.assertEqual(self._request(store), empty)
                        self.assertEqual(send(tail)["runs_ready"], 1)
                    else:
                        self.assertEqual(send(observations[3:] + tail)["runs_ready"], 1)

                overview = self._request(store)
                self.assertEqual(overview["status"], "ok")
                self.assertEqual(
                    [r["expiry"] for r in overview["expiries"]],
                    ["20261015", "20261016", "20261117", "20261216"],
                )
                for row in overview["expiries"]:
                    self.assertEqual(row["contracts"], 6)
                    self.assertEqual(row["put_open_interest"], 750)
                    self.assertEqual(row["call_open_interest"], 450)
                    self.assertAlmostEqual(row["put_call_oi_ratio"], 750 / 450)
                self.assertEqual(self._request(store, as_of=early), empty)
                self.assertEqual(self._request(store, as_of=late), overview)
                self.assertEqual(self._request(store), overview)
                if expected is None:
                    expected = overview
                self.assertEqual(overview, expected)

    def test_revised_run_requires_a_new_completion_before_exposure(self):
        prefix, observations, tail = self._staggered_run()

        def send(rows):
            return ingest.import_batch(self.server, dict(schema=1, rows=rows))

        send(prefix + observations + tail)
        db = OneShot(self.server)
        portfolio.add_position(db, "OPTION", 2, option_con_id=102)

        def barrels(now):
            return portfolio.evaluate(db, now=now)["totals"]["barrel_delta"]

        before = NOON + timedelta(seconds=2)
        revised = NOON + timedelta(seconds=4)
        self.assertEqual(barrels(before), 1000)  # 2 calls × 0.5 × 1,000 bbl
        self.assertEqual(self._request(self.server)["status"], "ok")

        # A reordered correction is committed, then the import stops after the
        # run metadata is revised. The old completion is still in the database.
        observation = observations[2]
        observation["data"]["model_delta"] = 0.75
        send([observation])
        run = next(row for row in prefix if row["kind"] == "run")
        stamp = "2026-10-12T16:00:04.000Z"
        send([dict(run, data=dict(run["data"], finished_at=stamp))])
        self.assertEqual(self.count("ibkr_ingest_runs"), 1)
        self.assertIsNone(barrels(revised))
        self.assertEqual(self._request(self.server)["status"], "no_data")
        with self.assertRaises(ingest.IngestError) as caught:
            send([tail[-1]])
        self.assertIn("differs from the marker", caught.exception.rejected[0]["error"])
        self.assertIsNone(barrels(revised))

        marker = tail[-1]
        corrected = dict(marker, data=dict(marker["data"], finished_at=stamp))
        self.assertEqual(send([corrected])["runs_ready"], 1)
        self.assertEqual(send([corrected])["runs_ready"], 0)
        self.assertEqual(self._request(self.server)["status"], "ok")
        self.assertIsNone(barrels(revised - timedelta(microseconds=1)))
        self.assertEqual(barrels(revised), 1500)  # 2 × 0.75 × 1,000 bbl

    def test_overview_replay_bounds_quotes_even_with_an_earlier_catalog_timestamp(self):
        prefix, observations, tail = self._staggered_run()
        ingest.import_batch(
            self.server, dict(schema=1, rows=prefix + observations + tail)
        )
        current = self._request(self.server)
        early = "2026-10-12T16:00:00.000Z"
        # Deliberately give the expiry a summary timestamp earlier than some of its quotes.
        expiry = current["expiries"][0]["expiry_id"]
        with self.server.write() as db:
            db.execute(
                "UPDATE option_expiry_snapshots SET captured_at = ? WHERE expiry_id = ?",
                (early, expiry),
            )
        replay = self._request(self.server, as_of=early)
        self.assertEqual(len(replay["expiries"]), 1)
        self.assertEqual(replay["expiries"][0]["expiry_id"], expiry)
        self.assertEqual(replay["expiries"][0]["contracts"], 3)
        quotes = [row["data"] for row in observations[:3]]
        for side, right in (("call", "C"), ("put", "P")):
            contracts = {
                row["data"]["con_id"]
                for row in prefix
                if row["kind"] == "option_contract" and row["data"]["right"] == right
            }
            self.assertEqual(
                replay["expiries"][0][f"{side}_open_interest"],
                sum(
                    row["open_interest"]
                    for row in quotes
                    if row["option_con_id"] in contracts
                ),
            )

    def test_observation_update_invalidates_a_published_summary(self):
        prefix, observations, tail = self._staggered_run()
        ingest.import_batch(
            self.server, dict(schema=1, rows=prefix + observations + tail)
        )
        before = self._request(self.server)
        revised_at = "2026-10-12T16:00:02.000Z"
        observation = observations[0]
        observation["data"]["captured_at"] = revised_at
        result = ingest.import_batch(self.server, dict(schema=1, rows=[observation]))
        self.assertEqual(result["kinds"]["observation"]["updated"], 1)
        after = self._request(self.server)
        self.assertEqual(after["expiries"][0]["captured_at"], revised_at)
        self.assertEqual(self._request(self.server), after)
        self.assertEqual(
            self._request(self.server, as_of=before["expiries"][0]["captured_at"])[
                "expiries"
            ],
            before["expiries"][1:],
        )

    def test_malformed_payloads_are_rejected_without_writes(self):
        rows = self.rows()
        for body, status in (
            (None, 400),
            ({"rows": rows}, 400),
            (dict(schema=1, rows=[]), 400),
            (dict(schema=1, rows=[{}] * (ingest.MAX_ROWS + 1)), 413),
        ):
            with self.assertRaises(ingest.IngestError) as ctx:
                ingest.import_batch(self.server, body)
            self.assertEqual(ctx.exception.status, status)
        bad = [
            dict(
                rows[0], data=dict(rows[0]["data"], con_id="DROP TABLE")
            ),  # key no longer matches
            dict(rows[1], data=dict(rows[1]["data"], evil_column=1)),  # unknown column
            dict(rows[2], kind="nonsense"),
            dict(rows[3], data=dict(rows[3]["data"], multiplier=[1, 2])),
        ]  # non-scalar
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(self.server, dict(schema=1, rows=bad + rows[4:]))
        self.assertEqual(ctx.exception.status, 422)
        self.assertEqual([r["index"] for r in ctx.exception.rejected][:4], [0, 1, 2, 3])
        self.assertEqual(
            self.count("option_observations") + self.count("futures_contracts"), 0
        )  # all or nothing
        failure = ingest.status(self.server)["last_failure"]
        self.assertEqual(failure["status"], "rejected")

    def test_rejected_rows_are_parked_and_the_rest_continues(self):
        self.collect()
        self.spool.export_runs(self.collector)
        row = self.spool.db.execute(
            "SELECT id, payload FROM outbox WHERE kind = 'run_event' ORDER BY id LIMIT 1"
        ).fetchone()
        with self.spool.db:  # corrupt one stored event (e.g. a client bug): the server refuses just that row
            self.spool.db.execute(
                "UPDATE outbox SET payload = ? WHERE id = ?",
                (pack(dict(unpack(row["payload"]), message=[1])), row["id"]),
            )
        result = self.upload()
        # The bad event, and the run_complete marker whose count check then fails (one event missing).
        self.assertEqual(result["rejected"], 2)
        rejected = [
            r["kind"]
            for r in self.spool.db.execute(
                "SELECT kind FROM outbox WHERE rejected_at IS NOT NULL"
            )
        ]
        self.assertEqual(sorted(rejected), ["run_complete", "run_event"])
        self.assertEqual(self.spool.counts()["pending"], 0)
        self.assertEqual(
            self.count("option_observations"),
            self.count("option_observations", self.collector),
        )
        self.assertEqual(ibkr_sync.exit_code(result), ibkr_sync.EXIT_FAILED)

    def test_dependency_missing_is_a_row_error(self):
        rows = [r for r in self.rows() if r["kind"] == "observation"][:3]
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(self.server, dict(schema=1, rows=rows))
        self.assertEqual(ctx.exception.status, 422)
        self.assertIn("unknown run", ctx.exception.rejected[0]["error"])

    def test_incomplete_run_is_never_marked_ready(self):
        rows = [
            r
            for r in self.rows()
            if r["kind"] != "observation" or r["data"]["option_con_id"] % 2
        ]
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(self.server, dict(schema=1, rows=rows))
        self.assertIn("run incomplete", ctx.exception.rejected[0]["error"])
        self.assertEqual(self.count("ibkr_ingest_runs"), 0)

    def test_busy_database_is_retryable_and_writes_nothing(self):
        rows = self.rows()
        holding, release = threading.Event(), threading.Event()

        def blocker():  # another writer holds backend.markets.options.duckdb (storage lock) for longer than the importer waits
            with self.server.write():
                holding.set()
                release.wait(30)

        thread = threading.Thread(target=blocker)
        thread.start()
        holding.wait(30)
        try:
            with mock.patch.object(
                self.server.storage,
                "settings",
                dataclasses.replace(self.server.storage.settings, lock_timeout=0.2),
            ):
                with self.assertRaises(ingest.IngestError) as ctx:
                    ingest.import_batch(self.server, dict(schema=1, rows=rows))
            self.assertEqual(ctx.exception.status, 503)
        finally:
            release.set()
            thread.join()
        self.assertEqual(self.count("option_observations"), 0)
        result = self.upload()  # retried later: everything arrives once
        self.assertEqual(result["status"], "ok")

    def test_server_killed_mid_batch_leaves_nothing(self):
        """A batch interrupted before COMMIT (process killed) is rolled back by DuckDB: simulate by failing the
        connection after half the rows, then reopen and resend."""
        rows = self.rows()
        original = ingest.Importer.apply
        calls = dict(n=0)

        def dying(importer, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] > len(rows) // 2:
                raise KeyboardInterrupt("killed")
            return original(importer, *args, **kwargs)

        ingest.Importer.apply = dying
        try:
            with self.assertRaises(KeyboardInterrupt):
                ingest.import_batch(self.server, dict(schema=1, rows=rows))
        finally:
            ingest.Importer.apply = original
        self.server.close()
        self.server = OptionsStore(self.dir / "server.sqlite3")
        self.assertEqual(
            self.count("futures_contracts") + self.count("option_observations"), 0
        )
        self.assertEqual(
            ingest.import_batch(self.server, dict(schema=1, rows=rows))["inserted"],
            len(rows),
        )

    def test_existing_runs_from_a_copied_database_deduplicate(self):
        """The dashboard already holds the collector's runs (an earlier database copy): nothing is duplicated."""
        self.collect()
        self.collector.close()
        self.server.close()
        for name in (
            "options",
            "ibkr",
        ):  # copy the collector's database files (each with its WAL) over the dashboard's
            source, target = (
                Path(self.collector.database_path(name)),
                Path(self.server.database_path(name)),
            )
            shutil.copyfile(source, target)
            wal, target_wal = Path(f"{source}.wal"), Path(f"{target}.wal")
            if wal.exists():
                shutil.copyfile(wal, target_wal)
            else:
                target_wal.unlink(missing_ok=True)
        self.collector = OptionsStore(self.dir / "collector.sqlite3")
        self.server = OptionsStore(self.dir / "server.sqlite3")
        before = self.snapshot()
        self.spool.export_runs(self.collector)
        result = self.upload()
        self.assertEqual(result["inserted"], 1)  # only the run_complete marker is new
        self.assertEqual(self.snapshot(), before)

    def test_run_imported_before_migration_is_adopted(self):
        rows = self.rows()
        ingest.import_batch(self.server, dict(schema=1, rows=rows))
        with OneShot(
            self.server
        ):  # as if collected natively on the dashboard host before source keys existed
            for table in ("ibkr_run_sources", "ibkr_row_sources", "ibkr_ingest_runs"):
                OneShot(self.server).execute(f"DELETE FROM {table}")
        again = ingest.import_batch(self.server, dict(schema=1, rows=rows))
        self.assertEqual(self.count("option_snapshot_runs"), 1)
        self.assertEqual(
            self.count("option_underlying_quotes") + self.count("option_run_events"),
            self.count("option_underlying_quotes", self.collector)
            + self.count("option_run_events", self.collector),
        )
        self.assertEqual(again["inserted"], 1)  # the marker only


class ExportCheckpoint(Base):
    def test_unfinished_run_waits_and_holds_the_checkpoint(self):
        first = self.collect()
        second = self.collect(hours=3)
        with OneShot(self.collector):
            OneShot(self.collector).execute(
                "UPDATE option_snapshot_runs SET status = 'running', finished_at = NULL "
                "WHERE id = ?",
                (first["run_id"],),
            )
        summary = self.spool.export_runs(self.collector)
        self.assertEqual(summary["unfinished"], [first["run_id"]])
        self.assertEqual(summary["checkpoint"], 0)  # never moves past an unfinished run
        self.assertEqual(summary["runs_queued"], 1)
        with OneShot(self.collector):
            OneShot(self.collector).execute(
                "UPDATE option_snapshot_runs SET status = 'aborted', finished_at = ? "
                "WHERE id = ?",
                ("2026-10-12T20:00:00Z", first["run_id"]),
            )
        summary = self.spool.export_runs(self.collector)
        self.assertEqual(summary["checkpoint"], second["run_id"])
        self.assertEqual(summary["runs_queued"], 1)
        self.assertEqual(self.upload()["status"], "ok")
        self.assertEqual(self.count("option_snapshot_runs"), 2)

    def test_overlap_requeues_a_run_changed_after_export(self):
        run = self.collect()
        self.spool.export_runs(self.collector)
        self.upload()
        with OneShot(self.collector):  # revalidation after upload
            OneShot(self.collector).execute(
                "UPDATE option_snapshot_runs SET status = 'failed', error = 'revalidated' "
                "WHERE id = ?",
                (run["run_id"],),
            )
        summary = self.spool.export_runs(self.collector, overlap_runs=3)
        self.assertEqual(
            summary["rows_queued"], 2
        )  # the run row and its completion marker
        result = self.upload()
        self.assertEqual(result["updated"], 2)
        self.assertEqual(
            OneShot(self.server)
            .execute("SELECT status FROM option_snapshot_runs")
            .fetchone()[0],
            "failed",
        )

    def test_export_is_atomic_per_run(self):
        self.collect()
        original = self.spool._enqueue

        def crash(rows, group):
            original(rows[:5], group)
            raise RuntimeError("killed during export")

        self.spool._enqueue = crash
        with self.assertRaises(RuntimeError):
            self.spool.export_runs(self.collector)
        self.spool._enqueue = original
        self.assertEqual(self.spool.counts()["pending"], 0)
        self.assertIsNone(self.spool.checkpoint())
        self.assertEqual(self.spool.export_runs(self.collector)["runs_queued"], 1)


class Regressions(Base):
    def test_changed_pending_row_keeps_its_place_ahead_of_dependents(self):
        """Run exported while the dashboard is down, then revalidated: the run row must still precede its rows."""
        run = self.collect()
        self.spool.export_runs(self.collector)
        self.upload(offline)
        with OneShot(self.collector):
            OneShot(self.collector).execute(
                "UPDATE option_snapshot_runs SET status = 'partial', error = 'revalidated' "
                "WHERE id = ?",
                (run["run_id"],),
            )
        self.assertEqual(
            self.spool.export_runs(self.collector)["rows_queued"], 2
        )  # run row + marker, in place
        order = [r["kind"] for r in self.spool.pending(10_000)]
        self.assertLess(order.index("run"), order.index("observation"))
        result = self.upload()
        self.assertEqual((result["status"], result["rejected"]), ("ok", 0))
        self.assertEqual(
            OneShot(self.server)
            .execute("SELECT status FROM option_snapshot_runs")
            .fetchone()[0],
            "partial",
        )

    def test_revalidated_run_older_than_the_overlap_is_reexported(self):
        first = self.collect()
        for hours in (1, 2, 3, 4):
            self.collect(hours=hours)
        self.spool.export_runs(self.collector, overlap_runs=1)
        self.upload()
        with OneShot(self.collector):
            OneShot(self.collector).execute(
                "UPDATE option_snapshot_runs SET status = 'failed' WHERE id = ?",
                (first["run_id"],),
            )
        summary = self.spool.export_runs(self.collector, overlap_runs=1)
        self.assertEqual((summary["runs_queued"], summary["rows_queued"]), (1, 2))
        self.upload()
        self.assertEqual(
            OneShot(self.server)
            .execute("SELECT status FROM option_snapshot_runs ORDER BY started_at")
            .fetchone()[0],
            "failed",
        )

    def test_huge_integer_is_a_row_error_not_a_crash(self):
        self.collect()
        self.spool.export_runs(self.collector)
        rows = [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]
        rows[0]["data"]["multiplier"] = 2**70
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(self.server, dict(schema=1, rows=rows))
        self.assertEqual(
            (ctx.exception.status, ctx.exception.rejected[0]["index"]), (422, 0)
        )

    def test_every_rejected_row_is_listed(self):
        self.collect()
        self.spool.export_runs(self.collector)
        rows = [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]
        with self.assertRaises(
            ingest.IngestError
        ) as ctx:  # no run row: every observation fails
            ingest.import_batch(
                self.server,
                dict(schema=1, rows=[r for r in rows if r["kind"] != "run"]),
            )
        self.assertGreater(len(ctx.exception.rejected), OBS_PER_RUN)

    def test_slow_or_crashing_server_gets_smaller_batches(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        inner = direct(self.server)
        sizes = []

        def flaky(body):
            sizes.append(len(body["rows"]))
            if len(body["rows"]) > 8:
                raise TransportError("timeout (ReadTimeout)", timeout=True)
            return inner(body)

        result = self.upload(flaky, batch_size=64)
        self.assertEqual((result["status"], result["uploaded"]), ("ok", queued))
        self.assertEqual(sizes[:4], [64, 32, 16, 8])
        down = self.upload(
            offline
        )  # an unreachable host is not retried with smaller batches
        self.assertEqual(down["status"], "ok")  # nothing left to send

    def test_import_reports_runs_pending_analysis(self):
        self.collect()
        self.spool.export_runs(self.collector)
        rows = [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]
        self.assertEqual(
            ingest.import_batch(self.server, dict(schema=1, rows=rows))[
                "runs_pending_analysis"
            ],
            1,
        )
        self.assertEqual(
            ingest.import_batch(self.server, dict(schema=1, rows=rows[:1]))[
                "runs_pending_analysis"
            ],
            1,
        )


class WireCompatibility(Base):
    """Different commits may sync as long as the dashboard accepts the client's wire schema. Options rows
    always travel as schema 1."""

    def rows(self):
        return [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]

    def test_schema_1_fields_exist_in_the_tables(self):
        tables = dict(
            future="futures_contracts",
            option_expiry="option_expiries",
            option_contract="option_contracts",
            run="option_snapshot_runs",
            underlying_quote="option_underlying_quotes",
            observation="option_observations",
            run_event="option_run_events",
        )
        references = {
            "run_key",
            "source_id",
            "option_con_id",
            "underlying_quote_source_id",
        }
        for kind, table in tables.items():
            with self.server.read() as db:
                columns = set(db.columns(table))
            self.assertLessEqual(set(FIELDS[kind]) - references, columns, kind)
            self.assertLessEqual(set(REQUIRED[kind]), set(FIELDS[kind]), kind)

    def test_newer_collector_with_extra_columns_syncs_to_an_older_dashboard(self):
        for table in (
            "option_observations",
            "option_snapshot_runs",
            "futures_contracts",
            "option_contracts",
        ):
            OneShot(self.collector).execute(
                f"ALTER TABLE {table} ADD COLUMN future_metric DOUBLE DEFAULT 1.5"
            )
        self.collect()
        self.spool.export_runs(self.collector)
        self.assertFalse(
            any("future_metric" in r["data"] for r in self.rows())
        )  # never sent under schema 1
        result = self.upload()
        self.assertEqual((result["status"], result["rejected"]), ("ok", 0))
        self.assertEqual(self.count("option_observations"), OBS_PER_RUN)

    def test_newer_dashboard_with_extra_columns_accepts_an_older_client(self):
        for table in (
            "option_observations",
            "option_snapshot_runs",
            "option_contracts",
            "option_underlying_quotes",
        ):
            OneShot(self.server).execute(
                f"ALTER TABLE {table} ADD COLUMN added_later VARCHAR"
            )
        self.collect()
        self.spool.export_runs(self.collector)
        rows = self.rows()
        for row in (
            rows
        ):  # an older client may also omit optional fields: left at the column default
            if row["kind"] == "observation":
                row["data"].pop("raw")
                row["data"].pop("hist_volatility", None)
        result = ingest.import_batch(
            self.server, dict(schema=1, origin="old-client", rows=rows)
        )
        self.assertEqual(result["inserted"], len(rows))
        self.assertEqual(
            OneShot(self.server)
            .execute(
                "SELECT COUNT(*) FROM option_observations WHERE raw = '{}' AND "
                "added_later IS NULL"
            )
            .fetchone()[0],
            OBS_PER_RUN,
        )

    def test_unsupported_schema_is_refused_clearly_and_nothing_is_parked(self):
        self.collect()
        queued = self.spool.export_runs(self.collector)["rows_queued"]
        with self.assertRaises(ingest.IngestError) as ctx:
            ingest.import_batch(self.server, dict(schema=3, rows=self.rows()))
        self.assertEqual(
            (ctx.exception.status, ctx.exception.extra),
            (400, dict(supported_schemas=[1, 2])),
        )
        self.assertIn("unsupported wire schema 3", str(ctx.exception))
        envelope = json.loads(
            ingest._envelope(
                False, 400, error=str(ctx.exception), **ctx.exception.extra
            )
        )
        self.assertEqual(envelope["supported_schemas"], [1, 2])

        def newer_server(_body):  # a dashboard that dropped schema 1
            return 400, dict(
                ok=False,
                status=400,
                error="unsupported wire schema 1",
                supported_schemas=[2],
            )

        result = self.upload(newer_server)
        self.assertEqual(result["status"], "incompatible")
        self.assertEqual(ibkr_sync.exit_code(result), ibkr_sync.EXIT_CONFIG)
        self.assertEqual(
            self.spool.counts(), dict(pending=queued, rejected=0, uploaded=0)
        )


class Bounded(Base):
    def test_concurrent_invocation_exits_75_without_touching_the_spool(self):
        env = dict(
            SR_INGEST_URL="http://127.0.0.1:9/x",
            SR_INGEST_TOKEN=TOKEN,
            IBKR_SYNC_COLLECT="none",
            IBKR_SYNC_SPOOL_PATH=str(self.dir / "spool.sqlite3"),
            IBKR_SYNC_COLLECTOR_DB=str(self.dir / "collector.sqlite3"),
        )
        self.collect()
        with (self.dir / "ibkr_sync.lock").open("a") as held:
            fcntl.flock(
                held, fcntl.LOCK_EX | fcntl.LOCK_NB
            )  # another `ibkr_sync.py run` in progress
            for command in ("run", "export", "upload", "cleanup"):
                self.assertEqual(
                    ibkr_sync.main([command], root=self.dir, environ=env),
                    ibkr_sync.EXIT_TEMPFAIL,
                )
            self.assertEqual(
                self.spool.counts()["pending"], 0
            )  # the blocked run did not export
        # Lock released (process ended): the next invocation works.
        self.assertEqual(
            ibkr_sync.main(["export"], root=self.dir, environ=env), ibkr_sync.EXIT_OK
        )
        self.assertGreater(self.spool.counts()["pending"], 0)

    def test_upload_stops_starting_batches_after_its_time_budget(self):
        self.collect()
        self.spool.export_runs(self.collector)
        result = self.upload(batch_size=5, max_seconds=0)
        self.assertEqual(result["batches"], 0)
        self.assertGreater(self.spool.counts()["pending"], 0)


class CatalogExport(Base):
    def test_split_catalog_cannot_publish_terms_for_a_rejected_option(self):
        self.collect()
        self.spool.export_catalog(self.collector)
        rows = [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]
        expiry = next(r for r in rows if r["kind"] == "option_expiry")["data"]
        expiry_key = ("underlying_con_id", "trading_class", "expiry")
        contract = next(
            row["data"]
            for row in rows
            if row["kind"] == "option_contract"
            and all(row["data"][k] == expiry[k] for k in expiry_key)
        )
        future = next(
            r
            for r in rows
            if r["kind"] == "future"
            and r["data"]["con_id"] == expiry["underlying_con_id"]
        )
        expiry_row = dict(
            kind="option_expiry", key=event_key("option_expiry", expiry), data=expiry
        )
        contract_row = dict(
            kind="option_contract",
            key=event_key("option_contract", contract),
            data=contract,
        )

        ingest.import_batch(self.server, dict(schema=1, rows=[future, expiry_row]))
        db = OneShot(self.server)
        self.assertIsNone(db.scalar("SELECT multiplier FROM option_expiries"))
        ingest.import_batch(self.server, dict(schema=1, rows=[contract_row]))
        before = dict(db.execute("SELECT * FROM option_expiries").fetchone())
        self.assertEqual(before["multiplier"], 1000)

        bad_claim = dict(
            expiry, multiplier=100.0, exchange="OTHER", declared_strike_count=999
        )
        ingest.import_batch(
            self.server, dict(schema=1, rows=[dict(expiry_row, data=bad_claim)])
        )
        bad_option = dict(contract, con_id=9991, multiplier=100.0)
        with self.assertRaises(ingest.IngestError):
            ingest.import_batch(
                self.server,
                dict(
                    schema=1,
                    rows=[
                        dict(
                            kind="option_contract",
                            key=event_key("option_contract", bad_option),
                            data=bad_option,
                        ),
                    ],
                ),
            )
        self.assertEqual(
            dict(db.execute("SELECT * FROM option_expiries").fetchone()), before
        )
        self.assertEqual(self.count("option_contracts"), 1)

    def test_identities_without_observations_are_synced_once(self):
        mcl = future(900, "MCLZ6", "202612", "20261119", trading_class="MCL")
        contracts = [
            option(901 + i, 900, "MCO", "20261116", 60.0 + i, right)
            for i, right in enumerate("CP")
        ]
        self.collector.upsert_futures([mcl], "2026-10-12T10:00:00.000Z")
        self.collector.upsert_option_contracts(
            {(900, "MCO", "20261116"): contracts}, {}, "2026-10-12T10:00:00.000Z"
        )
        first = self.spool.export_catalog(self.collector)
        self.assertEqual(first["rows_queued"], 4)  # future, expiry, two options
        self.assertEqual(self.upload()["inserted"], 4)
        self.assertEqual(self.count("option_contracts"), 2)
        # Seen again by a later discovery: only last_seen_at moves, nothing is re-sent.
        self.collector.upsert_option_contracts(
            {(900, "MCO", "20261116"): contracts}, {}, "2026-10-13T10:00:00.000Z"
        )
        self.assertEqual(self.spool.export_catalog(self.collector)["rows_queued"], 0)
        self.assertEqual(
            self.spool.checkpoint(("contract_catalog", "*", "last_seen_at")),
            "2026-10-13T10:00:00.000Z",
        )


class CollectorPruning(Base):
    def test_prunes_only_confirmed_old_runs_and_never_reexports_them(self):
        run = self.collect()
        self.spool.export_runs(self.collector)
        cfg = dict(
            collector_retention_days=7, collector_db=self.dir / "collector.sqlite3"
        )
        self.collector.close()
        self.assertEqual(
            ibkr_sync.prune_collector(cfg, self.spool)["pruned"], 0
        )  # nothing uploaded yet
        self.upload()
        with self.spool.db:
            self.spool.db.execute(
                "UPDATE exported_runs SET started_at = '2026-01-01T00:00:00.000Z'"
            )
        self.assertEqual(ibkr_sync.prune_collector(cfg, self.spool)["pruned"], 1)
        self.collector = OptionsStore(self.dir / "collector.sqlite3")
        self.assertEqual(self.count("option_observations", self.collector), 0)
        self.assertEqual(
            self.count("option_snapshot_runs", self.collector), 1
        )  # run rows stay for --if-due
        self.assertEqual(self.spool.export_runs(self.collector)["rows_queued"], 0)
        self.assertEqual(
            self.count("option_observations"), OBS_PER_RUN
        )  # the dashboard keeps everything
        self.assertTrue(run["run_id"])


class CliRun(Base):
    def env(self, url):
        return dict(
            SR_INGEST_URL=url,
            SR_INGEST_TOKEN=TOKEN,
            IBKR_SYNC_COLLECT="none",
            IBKR_SYNC_SPOOL_PATH=str(self.dir / "spool.sqlite3"),
            IBKR_SYNC_COLLECTOR_DB=str(self.dir / "collector.sqlite3"),
            IBKR_SYNC_BATCH_SIZE="9",
            IBKR_SYNC_CONNECT_TIMEOUT="1",
            IBKR_SYNC_READ_TIMEOUT="5",
        )

    def test_run_offline_then_online(self):
        self.collect()
        self.spool.close()
        with (
            socket.socket() as probe
        ):  # a port nobody listens on: the dashboard host is down
            probe.bind(("127.0.0.1", 0))
            closed = f"http://127.0.0.1:{probe.getsockname()[1]}/api/ibkr/import"
        self.assertEqual(
            ibkr_sync.main(["run"], root=self.dir, environ=self.env(closed)),
            ibkr_sync.EXIT_TEMPFAIL,
        )
        self.spool = Spool(self.dir / "spool.sqlite3")
        self.assertGreater(
            self.spool.counts()["pending"], 0
        )  # saved locally first, nothing lost
        self.spool.close()
        with DashboardStub(self.server) as stub:
            self.assertEqual(
                ibkr_sync.main(["run"], root=self.dir, environ=self.env(stub.url)),
                ibkr_sync.EXIT_OK,
            )
        self.spool = Spool(self.dir / "spool.sqlite3")
        self.assertEqual(self.spool.counts()["pending"], 0)
        self.assertEqual(self.count("option_observations"), OBS_PER_RUN)

    def test_read_timeout_is_deferred(self):
        self.collect()
        self.spool.export_runs(self.collector)
        with DashboardStub(self.server, delay=2) as stub:
            result = self.upload(
                ibkr_sync.http_post(
                    dict(url=stub.url, token=TOKEN, connect_timeout=1, read_timeout=0.3)
                )
            )
        self.assertEqual(result["status"], "deferred")
        self.assertIn("timeout", result["error"])
        self.assertGreater(self.spool.counts()["pending"], 0)

    def test_wrong_token_still_saves_new_snapshots_locally(self):
        self.collect()
        self.spool.close()
        with DashboardStub(self.server) as stub:
            env = dict(self.env(stub.url), SR_INGEST_TOKEN="wrong")
            self.assertEqual(
                ibkr_sync.main(["run"], root=self.dir, environ=env),
                ibkr_sync.EXIT_CONFIG,
            )
        self.spool = Spool(self.dir / "spool.sqlite3")
        self.assertGreater(
            self.spool.counts()["pending"], 0
        )  # exported despite the rejected credentials

    def test_missing_configuration(self):
        self.spool.close()
        env = dict(self.env(""), SR_INGEST_TOKEN="")
        self.assertEqual(
            ibkr_sync.main(["upload"], root=self.dir, environ=env),
            ibkr_sync.EXIT_CONFIG,
        )
        self.spool = Spool(self.dir / "spool.sqlite3")


class DashboardStub:
    """Minimal stand-in for the dashboard's POST /api/ibkr/import (bearer check -> options.ingest)."""

    def __init__(self, server, delay=0):
        self.path = server.path  # the legacy path naming the dashboard's storage root
        self.delay, self.requests = delay, 0
        self.lock = threading.Lock()

    def __enter__(self):
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                stub.requests += 1
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if stub.delay:
                    threading.Event().wait(stub.delay)
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    return self.reply(
                        401, dict(ok=False, error="missing or invalid bearer token")
                    )
                with stub.lock:  # one connection per request thread, like one importer process per request
                    store = OptionsStore(stub.path)
                    try:
                        status, response = direct(store)(json.loads(body))
                    finally:
                        store.close()
                self.reply(status, response)

            def reply(self, status, body):
                data = json.dumps(body).encode()
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # server_close must wait for delayed requests before the temporary store is removed.
        self.httpd.daemon_threads = False
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/api/ibkr/import"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class WireKeys(unittest.TestCase):
    def test_keys_are_deterministic_natural_keys(self):
        self.assertEqual(
            event_key(
                "observation",
                dict(run_key="CL|2026-10-12T16:00:00.000Z", option_con_id=7),
            ),
            "observation:CL|2026-10-12T16:00:00.000Z:7",
        )
        self.assertEqual(
            event_key("run", dict(symbol="CL", started_at="2026-10-12T16:00:00.000Z")),
            "run:CL|2026-10-12T16:00:00.000Z",
        )
        with self.assertRaises(ValueError):
            event_key("bogus", {})


if __name__ == "__main__":
    unittest.main()
