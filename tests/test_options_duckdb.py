"""options.duckdb / ibkr.duckdb persistence of the non-recoverable IBKR captures (options/store.py, options/ingest.py).

Offline: fake IBKR gateway (tests.test_options), temporary storage roots, no network.
"""

from contextlib import contextmanager
from datetime import timedelta
import json
import math
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import duckdb

from backend.markets.options import ingest
from backend.markets.options.collector import SnapshotCollector
from backend.markets.options.duck import OneShot
from backend.markets.options.ibkr_spool import Spool, unpack
from backend.markets.options.ibkr_wire import event_key
from backend.markets.options.models import FutureContract, OptionContract
from backend.markets.options.store import OptionsStore
from backend.markets.pricing import curve_sync, futures_history
from backend.storage import LockTimeout, ingest as storage_ingest
from tests.test_options import NOON, FakeGateway, config

SEEN = "2026-10-12T15:00:00.000Z"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = OptionsStore(root=self.dir / "root")

    def collect(self, store=None, hours=0):
        return SnapshotCollector(
            FakeGateway(),
            store or self.store,
            config(),
            clock=lambda: NOON + timedelta(hours=hours),
        ).run("CL", months=3)


class CaptureEditionTests(Base):
    def test_two_runs_of_the_same_contracts_on_one_trading_date_are_distinct_editions(
        self,
    ):
        first, second = self.collect(), self.collect(hours=4.5)
        db = OneShot(self.store)
        runs = db.rows(
            "SELECT id, trading_date, started_at, status FROM option_snapshot_runs ORDER BY id"
        )
        self.assertEqual(len(runs), 2)
        self.assertEqual({r["trading_date"] for r in runs}, {"2026-10-12"})
        self.assertNotEqual(runs[0]["started_at"], runs[1]["started_at"])
        self.assertEqual([r["id"] for r in runs], [first["run_id"], second["run_id"]])
        per_run = dict(
            db.execute(
                "SELECT run_id, COUNT(*) FROM option_observations GROUP BY run_id"
            ).fetchall()
        )
        self.assertEqual(per_run, {first["run_id"]: 24, second["run_id"]: 24})
        # the same 24 contracts, observed once per run (UNIQUE run_id, option_contract_id)
        self.assertEqual(
            db.scalar(
                "SELECT COUNT(DISTINCT option_contract_id) FROM option_observations"
            ),
            24,
        )
        self.assertEqual(db.scalar("SELECT COUNT(*) FROM option_contracts"), 24)
        self.assertEqual(
            db.scalar(
                "SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM option_observations "
                "GROUP BY run_id, option_contract_id)"
            ),
            1,
        )
        captured = db.execute(
            "SELECT DISTINCT run_id, captured_at FROM option_observations ORDER BY run_id"
        ).fetchall()
        self.assertEqual(len(captured), 2)


class IdentityTests(Base):
    def test_conid_expiry_strike_right_multiplier_round_trip(self):
        self.store.upsert_futures(
            [
                FutureContract(
                    con_id=2,
                    symbol="CL",
                    local_symbol="CLX6",
                    exchange="NYMEX",
                    currency="USD",
                    contract_month="202611",
                    last_trade_date="20261020",
                    multiplier=1000.0,
                    trading_class="CL",
                    real_expiration_date="20261020",
                )
            ],
            SEEN,
        )
        contracts = [
            OptionContract(
                con_id=987654321,
                underlying_con_id=2,
                symbol="CL",
                local_symbol="LOX6 P7250",
                trading_class="LO",
                exchange="NYMEX",
                currency="USD",
                expiry="20261015",
                strike=72.5,
                right="P",
                multiplier=1000.0,
                underlying_month="202611",
            ),
            OptionContract(
                con_id=987654322,
                underlying_con_id=2,
                symbol="CL",
                local_symbol="LOX6 C7275",
                trading_class="LO",
                exchange="NYMEX",
                currency="USD",
                expiry="20261015",
                strike=72.75,
                right="C",
                multiplier=1000.0,
                underlying_month="202611",
            ),
            OptionContract(
                con_id=55,
                underlying_con_id=2,
                symbol="MCL",
                local_symbol="MCOX6 C70",
                trading_class="MCO",
                exchange="NYMEX",
                currency="USD",
                expiry="20261014",
                strike=70.0,
                right="C",
                multiplier=100.0,
                underlying_month="202611",
            ),
        ]
        groups = {}
        for c in contracts:
            groups.setdefault(c.expiry_key, []).append(c)
        ids, rejected = self.store.upsert_option_contracts(
            groups, {("LO", "20261015"): 2}, SEEN
        )
        self.assertEqual(rejected, [])
        got = {
            r["con_id"]: r
            for r in OneShot(self.store).rows(
                "SELECT c.id, c.con_id, c.underlying_con_id, c.expiry, c.strike, c.right, c.multiplier, c.trading_class, "
                "c.local_symbol, e.expiry AS expiry_of_group, e.declared_strike_count "
                "FROM option_contracts c JOIN option_expiries e ON e.id = c.expiry_id"
            )
        }
        for c in contracts:
            row = got[c.con_id]
            self.assertEqual(row["id"], ids[c.con_id])
            self.assertEqual(
                (
                    row["underlying_con_id"],
                    row["expiry"],
                    row["strike"],
                    row["right"],
                    row["multiplier"],
                    row["trading_class"],
                    row["local_symbol"],
                    row["expiry_of_group"],
                ),
                (
                    c.underlying_con_id,
                    c.expiry,
                    c.strike,
                    c.right,
                    c.multiplier,
                    c.trading_class,
                    c.local_symbol,
                    c.expiry,
                ),
            )
            self.assertIsInstance(row["con_id"], int)
        self.assertEqual(got[987654321]["declared_strike_count"], 2)
        # a conId whose identity changed is refused, the stored identity stays
        changed = OptionContract(**{**contracts[0].__dict__, "strike": 73.0})
        _, rejected = self.store.upsert_option_contracts(
            {changed.expiry_key: [changed]}, {}, SEEN
        )
        self.assertEqual([c.con_id for c, _ in rejected], [987654321])
        self.assertEqual(
            OneShot(self.store).scalar(
                "SELECT strike FROM option_contracts WHERE con_id = 987654321"
            ),
            72.5,
        )
        # futures identities exist in both databases
        for database in ("options", "ibkr"):
            self.assertEqual(
                OneShot(self.store, database).row(
                    "SELECT con_id, last_trade_date, multiplier FROM futures_contracts"
                ),
                dict(con_id=2, last_trade_date="20261020", multiplier=1000.0),
            )


class ValueFidelityTests(Base):
    FIELDS = (
        "bid",
        "ask",
        "last",
        "mark_price",
        "volume",
        "open_interest",
        "model_iv",
        "model_delta",
        "model_gamma",
        "model_vega",
        "model_theta",
        "bid_iv",
        "ask_iv",
    )

    def test_null_zero_and_nan_are_kept_apart(self):
        run = self.store.start_run("CL", "NYMEX", SEEN, "2026-10-12", {}, "live", 1)
        nan = float("nan")
        values = {
            1: dict(
                bid=None,
                ask=0.0,
                last=nan,
                mark_price=1.25,
                volume=0.0,
                open_interest=None,
                model_iv=nan,
                model_delta=0.0,
                model_gamma=None,
                model_vega=-0.0,
                model_theta=nan,
                bid_iv=0.31,
                ask_iv=None,
            ),
            2: dict(
                bid=0.0,
                ask=None,
                last=None,
                mark_price=nan,
                volume=None,
                open_interest=0.0,
                model_iv=0.0,
                model_delta=nan,
                model_gamma=0.0,
                model_vega=None,
                model_theta=-0.05,
                bid_iv=nan,
                ask_iv=0.0,
            ),
        }
        rows = [
            dict(
                run_id=run,
                option_contract_id=cid,
                captured_at=SEEN,
                trading_date="2026-10-12",
                underlying_con_id=2,
                status="partial",
                attempts=1,
                raw=json.dumps(dict(cid=cid)),
                **v,
            )
            for cid, v in values.items()
        ]
        self.store.save_observations(rows)
        stored = {
            r["option_contract_id"]: r
            for r in OneShot(self.store).rows(
                f"SELECT option_contract_id, raw, {', '.join(self.FIELDS)} FROM option_observations"
            )
        }
        for cid, expected in values.items():
            for field, value in expected.items():
                got = stored[cid][field]
                if value is None:
                    self.assertIsNone(got, (cid, field))
                elif math.isnan(value):
                    self.assertTrue(
                        got is not None and math.isnan(got), (cid, field, got)
                    )
                else:
                    self.assertEqual(got, value, (cid, field))
                    self.assertIsInstance(got, float)
            self.assertEqual(json.loads(stored[cid]["raw"]), dict(cid=cid))
        with self.store.read() as db:  # NULL and NaN are different in SQL too
            self.assertEqual(
                db.scalar(
                    "SELECT COUNT(*) FROM option_observations WHERE last IS NULL"
                ),
                1,
            )
            self.assertEqual(
                db.scalar("SELECT COUNT(*) FROM option_observations WHERE isnan(last)"),
                1,
            )
            self.assertEqual(
                db.scalar("SELECT COUNT(*) FROM option_observations WHERE ask = 0"), 1
            )


class SpoolIngestTests(Base):
    """Collector host -> spool -> dashboard importer (options/ingest.py), in-process."""

    def setUp(self):
        super().setUp()
        self.collector = OptionsStore(root=self.dir / "collector")
        self.spool = Spool(self.dir / "spool.sqlite3")
        self.addCleanup(self.spool.close)

    def batch(self):
        rows = [
            dict(kind=r["kind"], key=r["event_key"], data=unpack(r["payload"]))
            for r in self.spool.pending(10_000)
        ]
        return dict(schema=1, origin="collector-host", rows=rows)

    def content(self):
        db = OneShot(self.store)
        return {
            t: sorted(map(repr, db.execute(f"SELECT * FROM {t}").fetchall()))
            for t in (
                "futures_contracts",
                "option_expiries",
                "option_contracts",
                "option_snapshot_runs",
                "option_underlying_quotes",
                "option_observations",
                "option_run_events",
                "ibkr_ingest_runs",
            )
        }

    def checkpoint(self):
        with self.store.read() as db:
            return storage_ingest.get_checkpoint(
                db.raw, ingest.CHECKPOINT, "collector-host"
            )

    def test_reimporting_an_identical_spool_batch_is_a_no_op(self):
        self.collect(self.collector)
        self.spool.export_runs(self.collector)
        payload = self.batch()
        first = ingest.import_batch(self.store, payload)
        self.assertEqual(first["inserted"], len(payload["rows"]))
        before, mark = self.content(), self.checkpoint()
        self.assertIsNotNone(mark)
        again = ingest.import_batch(self.store, json.loads(json.dumps(payload)))
        self.assertEqual(
            (again["inserted"], again["updated"], again["unchanged"]),
            (0, 0, len(payload["rows"])),
        )
        self.assertEqual(self.content(), before)
        after = self.checkpoint()
        self.assertEqual(
            (
                after.cursor["last_run_key"],
                after.rows_committed,
                after.batches_committed,
            ),
            (mark.cursor["last_run_key"], mark.rows_committed, mark.batches_committed),
        )

    def mixed_batch(self):
        self.collect(self.collector)
        self.spool.export_runs(self.collector)
        payload = self.batch()
        payload["schema"] = 2
        data = curve_sync.run_row(dict(source="ibkr", started_at=SEEN, status="ok"))
        # Interleave a curve-lane row with the observations of a real run.
        rows = payload["rows"]
        index = next(i for i, row in enumerate(rows) if row["kind"] == "observation")
        rows.insert(
            index + 1,
            dict(kind="futures_run", key=event_key("futures_run", data), data=data),
        )
        return payload

    def test_mixed_batch_rejects_bad_rows_before_committing_either_database(self):
        payload = self.mixed_batch()
        rows = payload["rows"]
        curve = next(row for row in rows if row["kind"] == "futures_run")
        marker = next(row for row in rows if row["kind"] == "run_complete")
        before = self.content()
        for bad_row, change in (
            (marker, dict(observations=0)),
            (curve, dict(summary="[]")),
        ):
            with self.subTest(kind=bad_row["kind"]):
                index = rows.index(bad_row)
                bad = dict(bad_row, data=dict(bad_row["data"], **change))
                bad["key"] = event_key(bad["kind"], bad["data"])
                with self.assertRaises(ingest.IngestError) as ctx:
                    ingest.import_batch(
                        self.store,
                        dict(payload, rows=rows[:index] + [bad] + rows[index + 1 :]),
                    )
                self.assertEqual(ctx.exception.status, 422)
                self.assertIn(index, [row["index"] for row in ctx.exception.rejected])
                self.assertEqual(self.content(), before)
                self.assertIsNone(self.checkpoint())
                self.assertEqual(
                    OneShot(self.store, "ibkr").scalar(
                        "SELECT count(*) FROM futures_collector_runs"
                    ),
                    0,
                )

    def test_mixed_batch_resumes_after_curves_commit_and_options_write_fails(self):
        payload = self.mixed_batch()
        before = self.content()
        write = self.store.write

        @contextmanager
        def fail_final_options_write(database="options", **kwargs):
            with write(database, **kwargs) as db:
                yield db
                if (
                    database == "options"
                    and kwargs.get("priority") == "urgent"
                    and kwargs.get("mark")
                ):
                    raise LockTimeout("simulated failure before the options commit")

        with patch.object(self.store, "write", side_effect=fail_final_options_write):
            with self.assertRaises(ingest.IngestError) as ctx:
                ingest.import_batch(self.store, payload)
        self.assertEqual(ctx.exception.status, 503)
        self.assertEqual(self.content(), before)
        self.assertIsNone(self.checkpoint())
        self.assertEqual(
            OneShot(self.store, "ibkr").scalar(
                "SELECT count(*) FROM futures_collector_runs"
            ),
            1,
        )

        retry = ingest.import_batch(self.store, payload)
        self.assertEqual(retry["kinds"]["futures_run"]["unchanged"], 1)
        self.assertEqual(retry["runs_ready"], 1)
        self.assertEqual(retry["inserted"], len(payload["rows"]) - 1)
        self.assertIsNotNone(self.checkpoint())
        self.assertEqual(
            ingest.import_batch(self.store, payload)["unchanged"], len(payload["rows"])
        )

    def test_exception_mid_run_rolls_back_that_run_and_its_checkpoint_only(self):
        self.collect(self.collector)
        self.spool.export_runs(self.collector)
        first = self.batch()
        ingest.import_batch(self.store, first)
        for row in self.spool.pending(10_000):
            self.spool.db.execute(
                "UPDATE outbox SET uploaded_at = ? WHERE id = ?",
                ("2026-10-12T00:00:00Z", row["id"]),
            )
        self.spool.db.commit()
        committed, mark = self.content(), self.checkpoint()
        self.collect(self.collector, hours=4.5)
        self.spool.export_runs(self.collector)
        second = self.batch()
        second_keys = {
            r["data"].get("run_key")
            for r in second["rows"]
            if r["kind"] == "observation"
        }
        self.assertEqual(len(second_keys), 1)
        self.assertNotIn(mark.cursor["last_run_key"], second_keys)

        original, calls = ingest.Importer.apply, dict(n=0)

        def dying(importer, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] > len(second["rows"]) // 2:
                raise RuntimeError("collector process killed mid-run")
            return original(importer, *args, **kwargs)

        ingest.Importer.apply = dying
        try:
            with self.assertRaises(RuntimeError):
                ingest.import_batch(self.store, second)
        finally:
            ingest.Importer.apply = original
        self.assertEqual(
            self.content(), committed
        )  # the first run and its rows are intact, nothing of the second
        self.assertEqual(self.checkpoint().cursor, mark.cursor)
        result = ingest.import_batch(
            self.store, second
        )  # the resend completes the second run
        self.assertEqual(result["inserted"], len(second["rows"]))
        self.assertEqual(
            OneShot(self.store).scalar("SELECT COUNT(*) FROM option_snapshot_runs"), 2
        )
        self.assertEqual(self.checkpoint().cursor["last_run_key"], second_keys.pop())


class DatabaseSplitTests(Base):
    def test_bars_go_to_ibkr_observations_to_options_and_urgent_writes_pass_a_bulk_backfill(
        self,
    ):
        ident = dict(
            con_id=12,
            product="CL",
            local_symbol="CLZ6",
            contract_id="CLZ26",
            delivery_month="2026-12",
            expiration_date="2026-11-20",
        )
        bars = [
            dict(
                start=f"2026-10-{d:02d}",
                open=60.0,
                high=61.0,
                low=59.0,
                close=60.5 + d,
                volume=0.0,
                wap=None,
                trades=10,
            )
            for d in (20, 21, 22)
        ]
        settings = futures_history.HistorySettings()
        holding, release, done = threading.Event(), threading.Event(), {}

        def backfill():  # a long recoverable backfill transaction on ibkr.duckdb
            with self.store.write("ibkr", priority="bulk") as db:
                done["bars"] = futures_history.store_bars(
                    db,
                    ident,
                    bars,
                    settings,
                    "2026-10-30",
                    None,
                    "2026-10-30T12:00:00Z",
                )
                holding.set()
                release.wait(30)

        thread = threading.Thread(target=backfill)
        thread.start()
        try:
            self.assertTrue(holding.wait(30))
            started = time.monotonic()
            run = self.store.start_run(
                "CL", "NYMEX", SEEN, "2026-10-12", {}, "live", 1
            )  # urgent, backend.markets.options.duckdb
            self.store.save_observations(
                [
                    dict(
                        run_id=run,
                        option_contract_id=1,
                        captured_at=SEEN,
                        trading_date="2026-10-12",
                        underlying_con_id=12,
                        status="complete",
                        attempts=1,
                        raw="{}",
                        bid=1.0,
                        ask=1.1,
                    )
                ]
            )
            elapsed = time.monotonic() - started
            self.assertTrue(thread.is_alive())  # the bulk transaction is still open
            self.assertLess(elapsed, 20)
        finally:
            release.set()
            thread.join()
        self.assertEqual(done["bars"], (3, 0))
        options_file = self.store.database_path("options")
        ibkr_file = self.store.database_path("ibkr")
        self.assertEqual(
            (options_file.name, ibkr_file.name), ("options.duckdb", "ibkr.duckdb")
        )
        self.store.close()  # release this process's write leases before opening the files directly
        with duckdb.connect(str(options_file), read_only=True) as con:
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables"
                ).fetchall()
            }
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM option_observations").fetchone()[0], 1
            )
            self.assertNotIn("futures_daily_bars", tables)
        with duckdb.connect(str(ibkr_file), read_only=True) as con:
            tables = {
                r[0]
                for r in con.execute(
                    "SELECT table_name FROM information_schema.tables"
                ).fetchall()
            }
            self.assertEqual(
                con.execute(
                    'SELECT session_date, "close" FROM futures_daily_bars ORDER BY 1'
                ).fetchall(),
                [("2026-10-20", 80.5), ("2026-10-21", 81.5), ("2026-10-22", 82.5)],
            )
            self.assertNotIn("option_observations", tables)


if __name__ == "__main__":
    unittest.main()
