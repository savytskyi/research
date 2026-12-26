"""Direct IBKR collection on the dashboard host: read-only guard, scheduling selectors, client ids,
incremental futures history, catalog cadence and TWS reachability state. IBKR is never contacted."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from backend.common.paths import CHECKOUT
from backend.markets.options.models import FutureContract, GatewayError
from backend.markets.options.readonly import (
    ALLOWED_MESSAGES,
    BLOCKED_CLIENT_METHODS,
    BLOCKED_IB_METHODS,
    ReadOnlyConfigError,
    ReadOnlyViolation,
    harden,
    is_hardened,
    require_readonly,
)
from backend.markets.options.store import OptionsStore
from backend.markets.options.duck import OneShot  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def ib_async_available():
    try:
        import ib_async  # noqa: F401

        return True
    except ImportError:
        return False


class Wire:
    """Stands in for ib_async's socket: records what would be transmitted."""

    def __init__(self):
        self.sent = []

    def sendMsg(self, data):
        self.sent.append(data)


def connected_ib(test):
    """A real ib_async IB with the guard installed and a recording socket, marked connected (no network)."""
    import ib_async
    from ib_async.client import Client

    ib = harden(ib_async.IB())
    ib.client.conn = Wire()
    ib.client.connState = Client.CONNECTED
    test.addCleanup(setattr, ib.client, "connState", Client.DISCONNECTED)
    test.addCleanup(setattr, ib, "disconnect", lambda: None)
    return ib


@unittest.skipUnless(ib_async_available(), "ib_async not installed")
class ReadOnlyGuardTests(unittest.TestCase):
    def test_order_methods_raise_locally(self):
        import ib_async

        ib = connected_ib(self)
        contract, order = (
            ib_async.Future("CL", "202612", "NYMEX"),
            ib_async.MarketOrder("BUY", 1),
        )
        for call in (
            lambda: ib.placeOrder(contract, order),
            lambda: ib.cancelOrder(order),
            ib.reqGlobalCancel,
            lambda: ib.whatIfOrder(contract, order),
            lambda: ib.exerciseOptions(contract, 1, 1, "", 0),
            lambda: ib.replaceFA(1, ""),
            ib.reqAutoOpenOrders,
            lambda: ib.client.placeOrder(1, contract, order),
            lambda: ib.client.cancelOrder(1),
            ib.client.reqGlobalCancel,
        ):
            with self.assertRaises(ReadOnlyViolation):
                call()
        self.assertEqual(ib.client.conn.sent, [])  # nothing reached the socket

    def test_every_blocked_name_is_stubbed(self):
        ib = connected_ib(self)
        for name in BLOCKED_IB_METHODS:
            with self.assertRaises(ReadOnlyViolation, msg=name):
                getattr(ib, name)()
        for name in BLOCKED_CLIENT_METHODS:
            with self.assertRaises(ReadOnlyViolation, msg=name):
                getattr(ib.client, name)()

    def test_wire_allowlist_blocks_every_other_message_before_transmission(self):
        ib = connected_ib(self)
        for ident in range(0, 120):
            if ident in ALLOWED_MESSAGES:
                continue
            with self.assertRaises(ReadOnlyViolation, msg=str(ident)):
                ib.client.send(ident, 1)
        self.assertEqual(ib.client.conn.sent, [])
        # Unstubbed ib_async calls that are not data requests are stopped at the wire too.
        for call in (
            lambda: ib.client.reqAccountUpdates(True, "U1"),
            ib.client.reqPositions,
            lambda: ib.client.reqAccountSummary(1, "All", "NetLiquidation"),
            lambda: ib.client.reqPnL(1, "U1", ""),
        ):
            with self.assertRaises(ReadOnlyViolation):
                call()
        self.assertEqual(ib.client.conn.sent, [])

    def test_allowlist_is_exactly_the_reviewed_data_messages(self):
        # Pinned: widening the allowlist must be a deliberate, reviewed change to this test.
        self.assertEqual(
            ALLOWED_MESSAGES,
            {
                1: "reqMktData",
                2: "cancelMktData",
                9: "reqContractDetails",
                17: "reqManagedAccts",
                20: "reqHistoricalData",
                25: "cancelHistoricalData",
                49: "reqCurrentTime",
                59: "reqMarketDataType",
                71: "startApi",
                78: "reqSecDefOptParams",
                87: "reqHeadTimeStamp",
                90: "cancelHeadTimeStamp",
                91: "reqMarketRule",
            },
        )
        # Outgoing ids of the TWS API that place, modify, cancel, exercise or read orders, executions and accounts.
        order_and_account = {
            3: "placeOrder",
            4: "cancelOrder",
            5: "reqOpenOrders",
            6: "reqAccountUpdates",
            7: "reqExecutions",
            8: "reqIds",
            15: "reqAutoOpenOrders",
            16: "reqAllOpenOrders",
            18: "requestFA",
            19: "replaceFA",
            21: "exerciseOptions",
            58: "reqGlobalCancel",
            61: "reqPositions",
            62: "reqAccountSummary",
            92: "reqPnL",
            94: "reqPnLSingle",
            84: "reqCompletedOrders",
        }
        self.assertFalse(set(order_and_account) & set(ALLOWED_MESSAGES))

    def test_market_and_historical_data_requests_pass(self):
        ib = connected_ib(self)
        ib.client.reqCurrentTime()
        ib.client.reqMarketDataType(1)
        self.assertEqual(len(ib.client.conn.sent), 2)

    def test_startup_positions_request_is_answered_locally(self):
        import asyncio

        ib = connected_ib(self)
        self.assertEqual(asyncio.run(ib.reqPositionsAsync()), [])
        self.assertEqual(ib.client.conn.sent, [])
        self.assertTrue(is_hardened(ib))
        self.assertIs(harden(ib), ib)  # idempotent

    def test_configuration_fails_closed(self):
        for settings in (
            {},
            dict(readonly=None, client_id=61),
            dict(readonly=False, client_id=61),
            dict(readonly="true", client_id=61),
            dict(readonly=True, client_id=0),
        ):
            with self.assertRaises(ReadOnlyConfigError, msg=settings):
                require_readonly(settings)
        require_readonly(dict(readonly=True, client_id=61))

    def test_gateway_refuses_before_opening_a_socket_without_readonly(self):
        from backend.markets.options.ibkr import IbkrGateway

        with patch("ib_async.IB") as factory:
            for settings in (
                dict(host="h", port=7496, client_id=61),
                dict(host="h", port=7496, client_id=61, readonly=False),
            ):
                with self.assertRaises(ReadOnlyConfigError):
                    IbkrGateway(settings).connect()
        factory.assert_not_called()

    def test_gateway_connects_hardened_and_without_startup_fetches(self):
        from ib_async.ib import StartupFetchNONE
        from backend.markets.options.ibkr import IbkrGateway

        fake = MagicMock()
        fake.managedAccounts.return_value = ["U-SYNTHETIC"]
        with patch("ib_async.IB", return_value=fake):
            IbkrGateway(
                dict(
                    host="tws.example",
                    port=7496,
                    client_id=63,
                    readonly=True,
                    connect_attempts=1,
                )
            ).connect()
        kwargs = fake.connect.call_args.kwargs
        self.assertIs(kwargs["readonly"], True)
        self.assertEqual(kwargs["fetchFields"], StartupFetchNONE)
        self.assertTrue(is_hardened(fake))
        with self.assertRaises(ReadOnlyViolation):
            fake.placeOrder(None, None)

    def test_client_id_in_use_is_reported(self):
        from backend.markets.options.ibkr import IbkrGateway

        fake = MagicMock()
        fake.connect.side_effect = TimeoutError()
        gateway = IbkrGateway(
            dict(
                host="tws.example",
                port=7496,
                client_id=63,
                readonly=True,
                connect_attempts=1,
            )
        )
        gateway.session_errors.append(
            dict(code=326, message="client id is already in use")
        )
        with (
            patch("ib_async.IB", return_value=fake),
            self.assertRaisesRegex(GatewayError, "already in use"),
        ):
            gateway.connect()

    def test_env_can_only_disable_readonly_which_is_refused(self):
        from scripts.sync_options import load_config

        with patch.dict(os.environ, {"IBKR_READONLY": "0"}):
            config = load_config(ROOT)
        self.assertIs(config["ibkr"]["readonly"], False)
        with self.assertRaises(ReadOnlyConfigError):
            require_readonly(config["ibkr"])
        self.assertIs(
            json.loads((ROOT / "config/options.json").read_text())["ibkr"]["readonly"],
            True,
        )


class ReadOnlyAuditTests(unittest.TestCase):
    """Static audit of the repository's own code: no trading call anywhere, one IBKR connection path."""

    ORDER_CALL = re.compile(
        r"\.(placeOrder|cancelOrder|reqGlobalCancel|exerciseOptions|whatIfOrder\w*|replaceFA|"
        r"reqAutoOpenOrders|bracketOrder|oneCancelsAll)\s*\("
    )

    def sources(self):
        skip = {".venv", "node_modules", "tests", "__pycache__", "data", "frontend"}
        for path in ROOT.rglob("*.py"):
            relative = path.relative_to(ROOT)
            if relative.parts[0] != "build" and not skip & set(relative.parts):
                yield path

    def test_no_order_operations_in_application_code(self):
        found = [
            f"{p.relative_to(ROOT)}: {m.group(0)}"
            for p in self.sources()
            for m in self.ORDER_CALL.finditer(p.read_text(errors="ignore"))
        ]
        # Only the dedicated preview adapter may use the SDK What-If path.
        # The read-only guard serializes its packet away from the session socket.
        self.assertCountEqual(
            found,
            [
                "backend/markets/options/readonly.py: .placeOrder(",
                "backend/markets/options/ibkr_margin.py: .whatIfOrderAsync(",
            ],
        )

    def test_ib_sessions_are_created_only_by_the_guarded_gateway(self):
        creators = [
            str(p.relative_to(ROOT))
            for p in self.sources()
            if re.search(
                r"\bIB\(\)|ib_async\.IB\(|from ib_async import[^\n]*\bIB\b|\bibapi\b|ib_insync",
                p.read_text(errors="ignore"),
            )
        ]
        self.assertEqual(creators, ["backend/markets/options/ibkr.py"])

    def test_frontend_never_opens_a_tws_socket(self):
        for path in (ROOT / "frontend/server").rglob("*.ts"):
            text = path.read_text(errors="ignore")
            self.assertNotRegex(text, r"7496|7497|4001|4002|placeOrder", str(path))


class ClientIdTests(unittest.TestCase):
    def test_every_ibkr_job_has_its_own_client_id(self):
        import scripts.sync_options as sync_options

        options = json.loads((ROOT / "config/options.json").read_text())
        prices = next(
            s
            for s in json.loads((ROOT / "config/contract_prices.json").read_text())[
                "sources"
            ]
            if s["type"] == "ibkr"
        )
        reactions = json.loads((ROOT / "config/event_reactions.json").read_text())
        ids = dict(
            options=options["ibkr"]["client_id"],
            portfolio=options["portfolio"]["client_id"],
            futures=prices["client_id"],
            reactions=reactions["ibkr"]["client_id"],
            settlements=options["volatility"]["settlement_backfill"]["client_id"],
            catalog=options["catalog"]["client_id"],
            history=prices["history"]["client_id"],
            tws_check=sync_options.TWS_CHECK_CLIENT_ID,
        )
        self.assertEqual(len(set(ids.values())), len(ids), ids)
        self.assertNotIn(0, ids.values())

    def test_settlements_and_catalog_connect_with_their_own_ids(self):
        import scripts.sync_options as sync_options

        seen = []

        class Gateway:
            def __init__(self, settings):
                seen.append(settings["client_id"])

            def connect(self):
                raise GatewayError("offline")

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "o.sqlite3"
            OptionsStore(db).close()
            # root=tmp: the job's lock and any state it writes stay in the temporary directory, never in ROOT/state.
            sync_options.main(
                [
                    "--job",
                    "catalog",
                    "--symbol",
                    "MCL",
                    "--db",
                    str(db),
                    "--config",
                    str(ROOT / "config/options.json"),
                ],
                root=Path(tmp),
                gateway_factory=Gateway,
            )
        self.assertEqual(seen, [66])


class FocusTests(unittest.TestCase):
    def test_options_futures_selector_runs_the_futures_job_alone_on_its_cadence(self):
        from backend.orchestration.tiers import FAST, focus

        tier = focus(FAST, ["options:futures"], ["trading_signals/sync.py"])
        self.assertEqual(
            [s.key for s in tier.options], ["sync_options.py --job futures --if-due"]
        )
        self.assertEqual(tier.collection, ())

    def test_full_fast_tier_defers_publishing_to_pricing_sync(self):
        from backend.orchestration.tiers import FAST, focus

        tier = focus(FAST, ["options", "pricing/sync.py"])
        self.assertIn(
            "sync_options.py --job futures --no-prepare", [s.key for s in tier.options]
        )
        self.assertIn(
            "sync_options.py --job futures --no-prepare", [s.key for s in FAST.options]
        )

    def test_unknown_selector_is_refused(self):
        from backend.orchestration.tiers import FAST, focus

        with self.assertRaises(ValueError):
            focus(FAST, ["options:trade"])

    def test_ibkr_futures_source_is_scheduled_every_15_minutes(self):
        sources = {
            s["id"]: s
            for s in json.loads((ROOT / "config/data_sources.json").read_text())[
                "sources"
            ]
        }
        source = sources["ibkr_futures"]
        self.assertEqual(source["jobs"], ["options:futures"])
        self.assertEqual(
            source["schedule"], {"kind": "interval", "hours": 0.25, "align": True}
        )  # :00/:15/:30/:45, no drift


# Futures history ---------------------------------------------------------------------------------------------
SOURCE = dict(
    id="ibkr",
    products=dict(
        CL=dict(
            symbol="CL",
            exchange="NYMEX",
            currency="USD",
            trading_class="CL",
            multiplier=1000,
            months=2,
        )
    ),
    history=dict(
        client_id=67,
        initial_duration="1 Y",
        overlap_sessions=3,
        min_interval_hours=12,
        max_requests_per_run=40,
    ),
)
NOW = datetime(
    2026, 10, 29, 9, 40, tzinfo=timezone.utc
)  # session 2026-10-29 trading; 10-28 is the last complete one


def future(con_id, local, month, last):
    return FutureContract(
        con_id=con_id,
        symbol="CL",
        local_symbol=local,
        exchange="NYMEX",
        currency="USD",
        contract_month=month,
        last_trade_date=last,
        multiplier=1000.0,
        trading_class="CL",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    )


LISTED = [
    future(1, "CLX6", "202611", "20261020"),  # expired before NOW
    future(2, "CLZ6", "202612", "20261120"),
    future(3, "CLF7", "202701", "20261218"),
    future(4, "CLG7", "202702", "20270120"),
]


def bar(day, close):
    return dict(
        start=day,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=100.0,
        wap=None,
        trades=None,
    )


class FakeHistoryGateway:
    def __init__(self, bars=None, errors=None):
        self.bars, self.errors, self.requests, self.account_mode = (
            bars or {},
            errors or {},
            [],
            "live",
        )

    def connect(self):
        pass

    def close(self):
        pass

    def listed_futures(self, spec, include_expired=True):
        return LISTED

    def historical_bars(self, con_id, end, duration, bar_size, what, timeout=90):
        self.requests.append((con_id, duration))
        default = (
            []
            if con_id in self.bars
            else [dict(code=162, message="HMDS query returned no data")]
        )
        return self.bars.get(con_id, []), self.errors.get(con_id, default)


class Pacer:
    def __init__(self):
        self.waits = self.violations = 0

    def wait(self):
        self.waits += 1

    def violation(self):
        self.violations += 1


class FuturesHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def collect(self, gateway, now=NOW, **kw):
        from backend.markets.pricing.futures_history import collect

        pacer = kw.pop("pacer", Pacer())
        return collect(
            gateway,
            self.store,
            kw.pop("source", SOURCE),
            self.root,
            clock=lambda: now,
            pacer=pacer,
            **kw,
        ), pacer

    def rows(self):
        return [
            tuple(r)
            for r in OneShot(self.store, "ibkr").execute(
                "SELECT con_id, session_date, close, revisions, product, contract_id, expiration_date, source, quality "
                "FROM futures_daily_bars ORDER BY con_id, session_date"
            )
        ]

    def test_initial_then_incremental_and_idempotent(self):
        bars = {
            2: [
                bar("2026-10-27", 99.9),
                bar("2026-10-28", 102.78),
                bar("2026-10-29", 101.3),
            ],
            3: [bar("2026-10-28", 100.99)],
        }
        gateway = FakeHistoryGateway(bars)
        summary, pacer = self.collect(gateway)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(
            sorted(gateway.requests), [(2, "1 Y"), (3, "1 Y")]
        )  # the 2 listed months, not CLX6/CLG7
        self.assertEqual(pacer.waits, 2)
        rows = self.rows()
        self.assertEqual(
            [(r[0], r[1]) for r in rows],
            [(2, "2026-10-27"), (2, "2026-10-28"), (3, "2026-10-28")],
        )
        self.assertEqual(
            rows[1][4:],
            ("CL", "CLZ26", "2026-11-20", "ibkr_historical_bars", "historical_bar"),
        )
        again, _ = self.collect(FakeHistoryGateway(bars), now=NOW + timedelta(hours=1))
        self.assertEqual((again["inserted"], again["revised"]), (0, 0))
        self.assertEqual(self.rows(), rows)
        # After the 18:00 New York rollover the 10-29 session is complete and is added once.
        later, _ = self.collect(
            FakeHistoryGateway(bars),
            now=datetime(2026, 10, 29, 22, 30, tzinfo=timezone.utc),
        )
        self.assertEqual((later["inserted"], later["revised"]), (1, 0))

    def test_incremental_duration_and_revisions(self):
        self.collect(
            FakeHistoryGateway(
                {2: [bar("2026-10-27", 99.9)], 3: [bar("2026-10-27", 98.0)]}
            )
        )
        gateway = FakeHistoryGateway(
            {2: [bar("2026-10-27", 99.95), bar("2026-10-28", 102.78)]}
        )
        summary, _ = self.collect(gateway, now=NOW + timedelta(hours=13))
        self.assertEqual(
            dict(gateway.requests)[2], "9 D"
        )  # session 10-30 (after 18:00 ET): 3 days + 2 x 3 overlap
        self.assertEqual((summary["inserted"], summary["revised"]), (1, 1))
        self.assertEqual(self.rows()[0][2:4], (99.95, 1))

    def test_due_gate(self):
        self.collect(FakeHistoryGateway())
        summary, _ = self.collect(
            FakeHistoryGateway(), now=NOW + timedelta(hours=1), if_due=True
        )
        self.assertEqual(summary["status"], "not_due")
        summary, _ = self.collect(
            FakeHistoryGateway(), now=NOW + timedelta(hours=13), if_due=True
        )
        self.assertEqual(summary["status"], "ok")

    def test_not_entitled_stops_the_product(self):
        gateway = FakeHistoryGateway(
            errors={
                2: [dict(code=354, message="Requested market data is not subscribed")],
                3: [dict(code=354, message="not subscribed")],
            }
        )
        summary, _ = self.collect(gateway)
        self.assertEqual(summary["products"]["CL"]["status"], "not_entitled")
        self.assertEqual(len(gateway.requests), 1)
        self.assertEqual(summary["status"], "not_entitled")

    def test_pacing_violation_backs_off_and_ends_the_run(self):
        gateway = FakeHistoryGateway(
            errors={
                2: [
                    dict(
                        code=162,
                        message="Historical Market Data Service error message:"
                        "API historical data query cancelled: pacing violation",
                    )
                ]
            }
        )
        summary, pacer = self.collect(gateway)
        self.assertEqual(
            (summary["status"], pacer.violations, len(gateway.requests)),
            ("partial", 1, 1),
        )

    def test_request_cap_defers_the_rest_oldest_served_first(self):
        capped = dict(SOURCE, history=dict(SOURCE["history"], max_requests_per_run=1))
        first = FakeHistoryGateway()
        summary, _ = self.collect(first, source=capped)
        self.assertEqual(summary["deferred"], 1)
        second = FakeHistoryGateway()
        self.collect(second, source=capped, now=NOW + timedelta(minutes=1))
        self.assertNotEqual(first.requests[0][0], second.requests[0][0])

    def test_lost_session_is_partial_not_a_crash(self):
        gateway = FakeHistoryGateway()
        gateway.historical_bars = MagicMock(
            side_effect=GatewayError("IBKR connection lost")
        )
        summary, _ = self.collect(gateway)
        self.assertEqual(summary["status"], "partial")
        run = (
            OneShot(self.store, "ibkr")
            .execute("SELECT status, finished_at FROM futures_history_runs")
            .fetchone()
        )
        self.assertEqual(run["status"], "partial")
        self.assertIsNotNone(run["finished_at"])

    def test_failed_run_is_retried_after_30_minutes_not_12_hours(self):
        gateway = FakeHistoryGateway()
        gateway.connect = MagicMock(
            side_effect=GatewayError(
                "Cannot connect to TWS/Gateway at tws.example:7496: TimeoutError()"
            )
        )
        summary, _ = self.collect(gateway)
        self.assertEqual(
            (summary["status"], summary["error_kind"]), ("failed", "handshake")
        )
        self.assertEqual(
            self.collect(
                FakeHistoryGateway(), now=NOW + timedelta(minutes=10), if_due=True
            )[0]["status"],
            "not_due",
        )
        summary, _ = self.collect(
            FakeHistoryGateway(), now=NOW + timedelta(minutes=31), if_due=True
        )
        self.assertEqual(summary["status"], "ok")

    def test_a_completed_session_makes_the_run_due_and_fills_every_missing_session(
        self,
    ):
        self.collect(
            FakeHistoryGateway(
                {2: [bar("2026-10-27", 99.0)], 3: [bar("2026-10-27", 98.0)]}
            )
        )
        # Same session, 2 h later: nothing new can exist.
        self.assertEqual(
            self.collect(
                FakeHistoryGateway(), now=NOW + timedelta(hours=2), if_due=True
            )[0]["status"],
            "not_due",
        )
        # TWS was unreachable for three sessions; the first check after it is back asks from the last stored session.
        back = datetime(
            2026, 11, 2, 23, 15, tzinfo=timezone.utc
        )  # Mon 18:15 New York: sessions 10-28..11-02 done
        days = ["2026-10-27", "2026-10-28", "2026-10-29", "2026-10-30", "2026-11-02"]
        gateway = FakeHistoryGateway(
            {
                2: [bar(d, 100.0 + i) for i, d in enumerate(days)],
                3: [bar(d, 99.0 + i) for i, d in enumerate(days)],
            }
        )
        summary, _ = self.collect(gateway, now=back, if_due=True)
        self.assertEqual(
            (summary["status"], summary["inserted"], summary["revised"]), ("ok", 8, 2)
        )
        self.assertEqual(
            dict(gateway.requests)[2], "13 D"
        )  # 7 calendar days since 10-27 + 2 x 3 overlap
        self.assertEqual(summary["last_sessions"], {"CL": "2026-11-02"})
        self.assertEqual(summary["expected_session"], "2026-11-02")
        sessions = [r[1] for r in self.rows() if r[0] == 2]
        self.assertEqual(
            sessions, days
        )  # one bar per contract and session: no duplicates
        state = json.loads((self.root / "state/futures_history.json").read_text())
        self.assertEqual(state["last_sessions"], {"CL": "2026-11-02"})
        checked = self.collect(
            FakeHistoryGateway(), now=back + timedelta(hours=1), if_due=True
        )[0]
        self.assertEqual(checked["status"], "not_due")
        state = json.loads((self.root / "state/futures_history.json").read_text())
        self.assertEqual(
            (state["status"], state["checked_at"]), ("ok", "2026-11-03T00:15:00+00:00")
        )

    def test_partial_run_is_due_again_after_30_minutes(self):
        capped = dict(SOURCE, history=dict(SOURCE["history"], max_requests_per_run=1))
        summary, _ = self.collect(FakeHistoryGateway(), source=capped)
        self.assertEqual((summary["status"], summary["deferred"]), ("partial", 1))
        self.assertIn("deferred", summary["error"])
        summary, _ = self.collect(
            FakeHistoryGateway(),
            source=capped,
            now=NOW + timedelta(minutes=40),
            if_due=True,
        )
        self.assertNotEqual(summary["status"], "not_due")

    def test_broken_data_farm_ends_the_run_after_one_request(self):
        farm = [dict(code=2105, message="HMDS data farm connection is broken:ushmds")]
        gateway = FakeHistoryGateway(errors={2: farm, 3: farm})
        summary, _ = self.collect(gateway)
        self.assertEqual(
            (summary["status"], len(gateway.requests), summary["error_kind"]),
            ("partial", 1, "ibkr_connectivity"),
        )
        status = (
            OneShot(self.store, "ibkr")
            .execute("SELECT status FROM futures_history_requests")
            .fetchone()[0]
        )
        self.assertEqual(status, "connectivity")

    def test_consecutive_timeouts_end_the_run(self):
        source = dict(
            SOURCE,
            products=dict(CL=dict(SOURCE["products"]["CL"], months=3)),
            history=dict(SOURCE["history"], backfill_expired=["CL"]),
        )
        gateway = FakeHistoryGateway(
            errors={1: [], 2: [], 3: [], 4: []}
        )  # no bars, no answer
        summary, _ = self.collect(gateway, source=source)
        self.assertEqual(
            (summary["status"], len(gateway.requests), summary["error_kind"]),
            ("partial", 3, "timeout"),
        )

    def test_interrupted_run_is_marked_failed_by_the_next_run(self):
        with OneShot(self.store, "ibkr"):
            OneShot(self.store, "ibkr").execute(
                "INSERT INTO futures_history_runs(started_at, status) VALUES (?, 'running')",
                ("2026-10-28T09:40:00+00:00",),
            )
        self.collect(FakeHistoryGateway())
        rows = [
            tuple(r)
            for r in OneShot(self.store, "ibkr").execute(
                "SELECT status FROM futures_history_runs ORDER BY id"
            )
        ]
        self.assertEqual(rows, [("failed",), ("ok",)])

    def test_error_kinds(self):
        from backend.markets.pricing.futures_history import error_kind

        cases = [
            ("ok", None, None),
            (
                "failed",
                "Cannot connect to TWS/Gateway at h:7496: ConnectionRefusedError(61)",
                "network",
            ),
            (
                "failed",
                "Cannot connect to TWS/Gateway at h:7496: TimeoutError()",
                "handshake",
            ),
            (
                "failed",
                "IBKR client id 67 is already in use at h:7496 (error 326)",
                "client_id",
            ),
            ("failed", "Connected session is a paper/unknown account", "account"),
            ("not_entitled", "354: not subscribed", "entitlement"),
            ("partial", "IBKR pacing violation; the rest waits", "pacing"),
            (
                "partial",
                "IBKR connectivity: 2105: HMDS data farm connection is broken",
                "ibkr_connectivity",
            ),
            ("partial", "no bars and no IBKR answer (timeout)", "timeout"),
            ("failed", "No unexpired CL futures listed", "api"),
        ]
        self.assertEqual(
            [error_kind(s, e) for s, e, _ in cases], [k for _, _, k in cases]
        )

    def test_bar_after_the_last_trade_day_is_not_stored(self):
        source = dict(SOURCE, history=dict(SOURCE["history"], backfill_expired=["CL"]))
        # CLX6 last traded on 10-20; IBKR repeats its final close, with no volume, on 10-21.
        self.collect(
            FakeHistoryGateway(
                {
                    1: [
                        bar("2026-10-20", 101.79),
                        dict(bar("2026-10-21", 101.79), volume=0.0),
                    ]
                }
            ),
            source=source,
        )
        self.assertEqual([r[1] for r in self.rows() if r[0] == 1], ["2026-10-20"])

    def test_expired_contracts_are_backfilled_once_ending_at_their_last_trade_day(self):
        source = dict(SOURCE, history=dict(SOURCE["history"], backfill_expired=["CL"]))
        gateway = FakeHistoryGateway(
            {
                1: [bar("2026-10-19", 103.66), bar("2026-10-20", 101.79)],
                2: [bar("2026-10-28", 1.0)],
                3: [bar("2026-10-28", 1.0)],
            }
        )
        calls = []
        original = gateway.historical_bars
        gateway.historical_bars = lambda con_id, end, *a, **kw: (
            calls.append((con_id, end)) or original(con_id, end, *a, **kw)
        )
        summary, _ = self.collect(gateway, source=source)
        self.assertEqual(summary["products"]["CL"]["expired_backfill"], ["CLX6"])
        self.assertEqual(sorted(calls), [(1, "20261020-23:59:59"), (2, ""), (3, "")])
        self.assertEqual(
            [r[1] for r in self.rows() if r[0] == 1], ["2026-10-19", "2026-10-20"]
        )
        again = FakeHistoryGateway({2: [bar("2026-10-28", 1.0)]})
        summary, _ = self.collect(
            again, source=source, now=NOW + timedelta(days=9)
        )  # past final_days
        self.assertEqual(summary["products"]["CL"]["expired_backfill"], [])
        self.assertNotIn(1, [c for c, _ in again.requests])

    def test_budgeted_backfill_runs_after_core_and_never_makes_the_run_partial(self):
        # HO/BZ-style backfill: separately paced, newest expired month first, only from the budget the core leaves.
        older = [
            future(5, "CLV6", "202610", "20260922"),
            future(6, "CLU6", "202609", "20260820"),
        ]
        global LISTED
        saved, LISTED = LISTED, older + LISTED
        try:
            history = dict(
                SOURCE["history"],
                backfill_expired=["CL"],
                budgeted_backfill=["CL"],
                backfill_requests_per_run=2,
            )
            source = dict(SOURCE, history=history)
            gateway = FakeHistoryGateway()
            summary, _ = self.collect(gateway, source=source)
            self.assertEqual(
                [c for c, _ in gateway.requests], [2, 3, 1, 5]
            )  # core, then CLX6, CLV6; CLU6 waits
            self.assertEqual(
                (
                    summary["status"],
                    summary.get("deferred"),
                    summary["backfill_deferred"],
                ),
                ("ok", None, 1),
            )
            # The total cap still binds, and a capped backfill is deferred without making the run partial.
            capped = dict(SOURCE, history=dict(history, max_requests_per_run=3))
            gateway = FakeHistoryGateway()
            summary, _ = self.collect(
                gateway, source=capped, now=NOW + timedelta(hours=13)
            )
            self.assertEqual(len(gateway.requests), 3)
            self.assertEqual((summary["status"], summary.get("deferred")), ("ok", None))
            # Without budgeted_backfill the original behaviour is unchanged (backfills compete with core, may be partial).
            plain = dict(
                SOURCE,
                history=dict(
                    SOURCE["history"], backfill_expired=["CL"], max_requests_per_run=3
                ),
            )
            OneShot(self.store, "ibkr").execute("DELETE FROM futures_history_requests")
            OneShot(self.store, "ibkr").execute("DELETE FROM futures_history_runs")
            summary, _ = self.collect(FakeHistoryGateway(), source=plain)
            self.assertEqual(summary["status"], "partial")
        finally:
            LISTED = saved

    def test_optional_history_yields_to_a_snapshot_that_starts_mid_run(self):
        # A history run with HO/BZ-style budgeted backfill starts just before an options slot; the snapshot starts after
        # the first request. Core contracts are still requested; the optional backfill waits for the next run and the
        # run is not partial (so it is not retried every 30 min against the snapshot).
        older = [
            future(5, "CLV6", "202610", "20260922"),
            future(6, "CLU6", "202609", "20260820"),
        ]
        global LISTED
        saved, LISTED = LISTED, older + LISTED
        try:
            history = dict(
                SOURCE["history"],
                backfill_expired=["CL"],
                budgeted_backfill=["CL"],
                backfill_requests_per_run=3,
            )
            gateway = FakeHistoryGateway()
            checks = []
            snapshot = lambda: (
                checks.append(len(gateway.requests))
                or ("options lane running (snapshot)" if gateway.requests else None)
            )
            summary, _ = self.collect(
                gateway, source=dict(SOURCE, history=history), yield_to=snapshot
            )
            self.assertEqual([c for c, _ in gateway.requests], [2, 3])  # core only
            self.assertEqual(summary["status"], "ok")
            self.assertEqual(
                summary["backfill_deferred"], 3
            )  # 3 budgeted (CLX6, CLV6, CLU6), all yielded
            self.assertIn("snapshot", summary["yielded"])
            self.assertTrue(checks)  # consulted before optional requests only
        finally:
            LISTED = saved

    def test_options_lane_busy_reads_progress_without_touching_locks(self):
        from backend.markets.pricing.futures_history import (
            OPTIONS_LANE_PROGRESS,
            options_lane_busy,
        )

        path = self.root / OPTIONS_LANE_PROGRESS
        path.parent.mkdir(parents=True, exist_ok=True)
        self.assertIsNone(options_lane_busy(self.root))  # no file
        running = dict(
            pid=os.getpid(),
            started_at="2026-11-16T13:00:05+00:00",
            finished_at=None,
            steps=[
                dict(step="sync_options.py --job snapshot --if-due", status="running")
            ],
        )
        path.write_text(json.dumps(running))
        self.assertIn("snapshot", options_lane_busy(self.root))
        path.write_text(
            json.dumps(dict(running, finished_at="2026-11-16T13:20:00+00:00"))
        )
        self.assertIsNone(options_lane_busy(self.root))
        path.write_text(json.dumps(dict(running, pid=2**22 + 12345)))  # process gone
        self.assertIsNone(options_lane_busy(self.root))
        lock = self.root / "state/options_sync_CL.lock"
        self.assertFalse(lock.exists())  # never created or probed

    def test_expired_backfill_retries_a_timeout_but_not_a_no_data_answer(self):
        source = dict(SOURCE, history=dict(SOURCE["history"], backfill_expired=["CL"]))
        gateway = FakeHistoryGateway(errors={1: []})  # no bars and no answer: a timeout
        self.collect(gateway, source=source)
        retry = FakeHistoryGateway()  # IBKR answers 'no data' this time
        summary, _ = self.collect(retry, source=source, now=NOW + timedelta(hours=13))
        self.assertEqual(summary["products"]["CL"]["expired_backfill"], ["CLX6"])
        summary, _ = self.collect(
            FakeHistoryGateway(), source=source, now=NOW + timedelta(hours=26)
        )
        self.assertEqual(summary["products"]["CL"]["expired_backfill"], [])

    def collect_roll_history(self):
        older = [future(5, "CLV6", "202610", "20260922")]
        global LISTED
        saved, LISTED = LISTED, older + LISTED
        try:
            source = dict(
                SOURCE, history=dict(SOURCE["history"], backfill_expired=["CL"])
            )
            self.collect(
                FakeHistoryGateway(
                    {
                        5: [bar("2026-09-21", 70.0), bar("2026-09-22", 71.0)],
                        1: [
                            bar("2026-09-21", 69.0),
                            bar("2026-09-22", 70.5),
                            bar("2026-09-23", 70.0),
                            bar("2026-10-20", 80.0),
                        ],
                        2: [
                            bar("2026-09-22", 70.0),
                            bar("2026-09-23", 69.0),
                            bar("2026-10-20", 79.0),
                            bar("2026-10-21", 78.0),
                            bar("2026-10-28", 77.0),
                        ],
                        3: [bar("2026-10-21", 77.5), bar("2026-10-28", 76.0)],
                    }
                ),
                source=source,
            )
        finally:
            LISTED = saved
        return source

    def test_continuous_ranks_proven_sessions_only(self):
        from backend.markets.pricing.futures_history import continuous

        source = self.collect_roll_history()
        result = continuous(OneShot(self.store, "ibkr"), "CL", SOURCE["products"]["CL"])
        rows = {r["session_date"]: r for r in result["rows"]}
        # CLV6 is the earliest known contract: nothing proves it was the front month.
        self.assertIn("front month unproven", rows["2026-09-22"]["reason"])
        self.assertEqual(rows["2026-09-23"]["contracts"], ["CLX26", "CLZ26"])
        self.assertEqual(rows["2026-09-23"]["prices"], [70.0, 69.0])
        self.assertTrue(rows["2026-09-23"]["roll"])
        self.assertEqual(
            rows["2026-10-20"]["prices"], [80.0, 79.0]
        )  # CLX6 is M1 through its last trade day
        self.assertEqual(rows["2026-10-21"]["contracts"], ["CLZ26", "CLF27"])
        self.assertEqual(
            rows["2026-10-21"]["expiration_dates"], ["2026-11-20", "2026-12-18"]
        )
        self.assertEqual(
            rows["2026-09-24"]["reason"], "no bar for CLX6, CLZ6"
        )  # a session without bars is a gap
        self.assertEqual(
            (result["first_session"], result["last_session"]),
            ("2026-09-23", "2026-10-28"),
        )
        self.assertNotIn("2026-10-24", rows)  # Saturday
        self.assertTrue(all(g["reason"].startswith("no bar") for g in result["gaps"]))
        from backend.markets.pricing.futures_history import coverage

        span = coverage(OneShot(self.store, "ibkr"), source, NOW)["CL"]["continuous"]
        self.assertEqual(
            (span["first_session"], span["gap_count"]),
            ("2026-09-23", len(result["gaps"])),
        )

    def test_published_bar_spread_keeps_contracts_rolls_and_gaps(self):
        # contract_cl1_cl2_bars (pricing/build.py) as the Market Pulse charts read it (frontend/src/lib/wtiStructure.ts).
        from backend.markets.pricing.futures_history import published_spread

        self.collect_roll_history()
        points = {
            p["date"]: p
            for p in published_spread(
                OneShot(self.store, "ibkr"), "CL", SOURCE["products"]["CL"]
            )
        }
        self.assertEqual(
            (min(points), max(points)), ("2026-09-23", "2026-10-28")
        )  # proven span only
        first = points["2026-09-23"]
        self.assertEqual((first["value"], first["m1"], first["m2"]), (1.0, 70.0, 69.0))
        self.assertEqual(
            (first["legs"], first["localSymbols"], first["conIds"]),
            (["CLX26", "CLZ26"], ["CLX6", "CLZ6"], [1, 2]),
        )
        self.assertEqual(
            (first["roll"], first["rolledFrom"]), (True, "CLV26")
        )  # from the unproven session before it
        self.assertEqual(
            (first["source"], first["quality"]),
            ("ibkr_historical_bars", "historical_bar"),
        )
        missing = points[
            "2026-09-24"
        ]  # a session without bars stays a null point with its reason
        self.assertEqual(
            (missing["value"], missing["m1"], missing["m2"], missing["reason"]),
            (None, None, None, "no bar for CLX6, CLZ6"),
        )
        self.assertEqual(missing["legs"], ["CLX26", "CLZ26"])
        self.assertEqual(
            (points["2026-10-20"]["value"], points["2026-10-20"]["roll"]), (1.0, False)
        )  # CLX6 through its last trade day
        rolled = points["2026-10-21"]
        self.assertEqual(
            (rolled["value"], rolled["legs"], rolled["roll"], rolled["rolledFrom"]),
            (0.5, ["CLZ26", "CLF27"], True, "CLX26"),
        )
        self.assertEqual(rolled["expirations"], ["2026-11-20", "2026-12-18"])
        self.assertEqual(
            [d for d, p in points.items() if p["roll"]], ["2026-09-23", "2026-10-21"]
        )
        json.dumps(list(points.values()), allow_nan=False)  # serializable as published

    def test_published_spread_m1_minus_mn_uses_first_and_last_ranked_contract(self):
        # contract_<p>1_<p><n>_bars: M1 − Mn keeps every ranked contract; an incomplete session stays a gap with its reason.
        from unittest.mock import patch as mock_patch
        from backend.markets.pricing import futures_history

        row = lambda day, prices, reason=None, roll=False: dict(
            session_date=day,
            prices=prices,
            reason=reason,
            contracts=["CLZ26", "CLF27", "CLG27"],
            local_symbols=["CLZ6", "CLF7", "CLG7"],
            con_ids=[2, 3, 4],
            expiration_dates=["2026-11-20", "2026-12-18", "2027-01-20"],
            roll=roll,
            source="ibkr_historical_bars",
            quality="historical_bar",
        )
        span = dict(
            rows=[
                row("2026-10-21", [78.0, 77.5, 76.25], roll=True),
                row("2026-10-22", None, "no bar for CLG7"),
                row("2026-10-23", [79.0, 78.0, 77.0]),
            ],
            first_session="2026-10-21",
            last_session="2026-10-23",
        )
        with mock_patch.object(
            futures_history, "continuous", return_value=span
        ) as continuous:
            points = futures_history.published_spread(
                None, "CL", SOURCE["products"]["CL"], far=3
            )
        self.assertEqual(continuous.call_args.kwargs["ranks"], 3)
        self.assertEqual(
            [(p["date"], p["value"]) for p in points],
            [("2026-10-21", 1.75), ("2026-10-22", None), ("2026-10-23", 2.0)],
        )
        self.assertEqual(
            (points[0]["m1"], points[0]["m3"], points[0]["legs"]),
            (78.0, 76.25, ["CLZ26", "CLF27", "CLG27"]),
        )
        self.assertEqual(points[0]["expirations"][-1], "2027-01-20")
        self.assertEqual(
            (points[1]["m1"], points[1]["m3"], points[1]["reason"]),
            (None, None, "no bar for CLG7"),
        )
        self.assertNotIn("m2", points[0])

    def test_pricing_build_reads_bar_spread_read_only(self):
        from backend.markets.pricing.build import bar_spread

        self.collect_roll_history()
        path = self.root / "o.sqlite3"
        with (
            patch("backend.markets.options.store.default_path", return_value=path),
            patch(
                "backend.markets.pricing.ibkr_futures.ibkr_source",
                return_value=(SOURCE, True),
            ),
        ):
            points, reason = bar_spread(self.root)
            self.assertIsNone(reason)
            self.assertEqual(
                (points[0]["date"], points[-1]["date"], points[-1]["value"]),
                ("2026-09-23", "2026-10-28", 1.0),
            )
        with (
            patch(
                "backend.markets.options.store.default_path",
                return_value=self.root / "missing.sqlite3",
            ),
            patch(
                "backend.markets.pricing.ibkr_futures.ibkr_source",
                return_value=(SOURCE, True),
            ),
        ):
            self.assertEqual(bar_spread(self.root)[0], [])
        self.assertFalse(
            (self.root / "missing.sqlite3").exists()
        )  # never created or migrated

    def test_coverage(self):
        from backend.markets.pricing.futures_history import coverage

        self.collect(
            FakeHistoryGateway(
                {2: [bar("2026-10-28", 1.0)], 3: [bar("2026-10-27", 1.0)]}
            )
        )
        cov = coverage(OneShot(self.store, "ibkr"), SOURCE, NOW)["CL"]
        self.assertEqual(
            (cov["contracts_with_bars"], cov["expected_session"], cov["current"]),
            (2, "2026-10-28", False),
        )


class CatalogCadenceTests(unittest.TestCase):
    def test_recent_catalog_is_not_due(self):
        import scripts.sync_options as sync_options

        def refuse(settings):
            raise AssertionError("IBKR must not be contacted")

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "o.sqlite3"
            store = OptionsStore(db)
            now = datetime.now(timezone.utc).isoformat()
            OneShot(store).execute(
                "INSERT INTO futures_contracts(con_id, symbol, local_symbol, exchange, currency, contract_month, "
                "last_trade_date, details, first_seen_at, last_seen_at) VALUES (1,'MCL','MCLZ6','NYMEX','USD',"
                "'202612','20261119','{}',?,?)",
                (now, now),
            )
            OneShot(store).execute(
                "INSERT INTO option_expiries(underlying_con_id, trading_class, expiry, exchange, "
                "first_seen_at, last_seen_at) VALUES (1, 'MCO', '20261117', 'NYMEX', ?, ?)",
                (now, now),
            )
            OneShot(store).execute(
                "INSERT INTO option_contracts(con_id, underlying_con_id, expiry_id, symbol, local_symbol, "
                'trading_class, exchange, currency, expiry, strike, "right", details, first_seen_at, last_seen_at) '
                "VALUES (10, 1, 1, 'MCL', 'x', 'MCO', 'NYMEX', 'USD', '20261117', 100, 'C', '{}', ?, ?)",
                (now, now),
            )
            OneShot(store).commit()
            store.close()
            code = sync_options.main(
                [
                    "--job",
                    "catalog",
                    "--symbol",
                    "MCL",
                    "--if-due",
                    "--db",
                    str(db),
                    "--config",
                    str(ROOT / "config/options.json"),
                ],
                root=Path(tmp),
                gateway_factory=refuse,
            )
        self.assertEqual(
            code, 0
        )  # not_due is a success for the scheduler; IBKR was not contacted


class LiveFreshnessTests(unittest.TestCase):
    def test_live_curve_stays_current_between_collector_runs(self):
        from backend.markets.pricing.contracts import (
            LIVE_STALE_SECONDS,
            freshness,
            live_stale_after,
        )

        self.assertEqual(
            live_stale_after(dict(schedule=dict(open_interval_minutes=15))), 1200
        )
        self.assertEqual(live_stale_after(dict(type="export")), LIVE_STALE_SECONDS)
        now = datetime(2026, 10, 29, 10, 0, tzinfo=timezone.utc)
        live = dict(
            price_type="live",
            delay_seconds=0,
            observed_at="2026-10-29T09:45:00Z",
            trading_date="2026-10-29",
        )
        self.assertEqual(
            freshness(live, now, 1200), "current"
        )  # 15 min old, next run due
        self.assertEqual(freshness(live, now), "stale")  # the polled-feed rule
        self.assertEqual(
            freshness(dict(live, observed_at="2026-10-29T09:39:00Z"), now, 1200),
            "stale",
        )  # a run missed


class ReachabilityStateTests(unittest.TestCase):
    def test_unreachable_since_is_kept_until_tws_is_back(self):
        from backend.orchestration.ibkr_preflight import record_tws_reachability

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record_tws_reachability(root, "tws.example", 7496, False, "down")
            first = json.loads((Path(tmp) / "state/ibkr_tws.json").read_text())
            record_tws_reachability(root, "tws.example", 7496, False, "down")
            second = json.loads((Path(tmp) / "state/ibkr_tws.json").read_text())
            self.assertEqual(first["unreachable_since"], second["unreachable_since"])
            record_tws_reachability(root, "tws.example", 7496, True, "")
            back = json.loads((Path(tmp) / "state/ibkr_tws.json").read_text())
        self.assertTrue(back["reachable"])
        self.assertIsNone(back["unreachable_since"])
        self.assertEqual(back["last_reachable_at"], back["checked_at"])


class CollectionFreshnessTests(unittest.TestCase):
    """Cadence and observation freshness are judged separately; calendars, not elapsed hours, decide staleness."""

    def setUp(self):
        from backend.markets.options.pipeline import schedule_settings

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")
        self.settings = schedule_settings({})

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def at(self, text):
        return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)

    def test_options_snapshot_is_stale_only_after_a_missed_window(self):
        from backend.markets.options.collection_status import options_freshness

        job = dict(
            last_success="2026-10-30T19:00:00+00:00",
            last_run=dict(started_at="2026-10-30T19:00:00+00:00"),
        )
        weekend = options_freshness(
            self.root,
            job,
            OneShot(self.store),
            self.at("2026-11-01T12:00:00"),
            self.settings,
        )
        self.assertEqual(
            weekend["state"], "current"
        )  # Friday post-settlement snapshot, Sunday noon
        self.assertEqual(
            weekend["next_expected_at"], "2026-11-02T12:15:00+00:00"
        )  # Monday 07:15 EST
        midday = options_freshness(
            self.root,
            dict(job, last_success="2026-11-02T12:20:00+00:00"),
            OneShot(self.store),
            self.at("2026-11-02T16:00:00"),
            self.settings,
        )
        self.assertEqual(
            midday["state"], "current"
        )  # hours old, intraday window still open
        missed = options_freshness(
            self.root,
            dict(job, last_success="2026-11-02T12:20:00+00:00"),
            OneShot(self.store),
            self.at("2026-11-02T18:01:00"),
            self.settings,
        )
        self.assertEqual(
            missed["state"], "stale"
        )  # the intraday window closed without a snapshot

    def test_failure_newer_than_the_last_success_is_failing(self):
        from backend.markets.options.collection_status import options_freshness

        OneShot(self.store).execute(
            "INSERT INTO option_snapshot_runs (symbol, exchange, started_at, trading_date, status, error) "
            "VALUES ('CL', 'NYMEX', '2026-11-02T16:40:00+00:00', '2026-11-02', 'failed', "
            "'GatewayError: timeout')"
        )
        job = dict(
            last_success="2026-11-02T12:20:00+00:00",
            last_run=dict(started_at="2026-11-02T16:40:00+00:00"),
        )
        result = options_freshness(
            self.root,
            job,
            OneShot(self.store),
            self.at("2026-11-02T16:45:00"),
            self.settings,
        )
        self.assertEqual(result["state"], "failing")
        self.assertEqual(result["last_failure"]["error"], "GatewayError: timeout")
        recovered = options_freshness(
            self.root,
            dict(job, last_success="2026-11-02T16:50:00+00:00"),
            OneShot(self.store),
            self.at("2026-11-02T16:55:00"),
            self.settings,
        )
        self.assertEqual(
            recovered["state"], "current"
        )  # the failure stays visible, but is not current
        self.assertIsNotNone(recovered["last_failure"])

    def test_settlement_expected_two_hours_after_the_session_roll(self):
        from backend.markets.options.collection_status import settlement_freshness

        products = dict(CL=dict(latest_settlement="2026-10-29"))

        def check(now):
            return settlement_freshness({}, products, self.at(now), OneShot(self.store))

        self.assertEqual(
            check("2026-10-30T23:00:00")["state"], "current"
        )  # Fri 19:00 ET: Friday not due until 20:00
        late = check("2026-10-31T01:00:00")  # Fri 21:00 ET
        self.assertEqual(
            (late["state"], late["expected_observation"]), ("stale", "2026-10-30")
        )
        products["CL"]["latest_settlement"] = "2026-10-30"
        weekend = check("2026-11-01T20:00:00")  # Sunday 15:00 ET
        self.assertEqual(weekend["state"], "current")
        self.assertEqual(
            weekend["next_expected_at"], "2026-11-03T01:00:00+00:00"
        )  # Monday 18:00 EST + 2 h

    def test_futures_stale_after_three_missed_runs_at_the_current_cadence(self):
        from backend.markets.options.collection_status import futures_freshness

        job = dict(
            status="ok",
            started_at="2026-10-31T19:00:00+00:00",
            finished_at="2026-10-31T19:00:05+00:00",
            last_ok_at="2026-10-31T19:00:05+00:00",
        )
        closed = futures_freshness(
            self.root, job, {}, self.at("2026-11-01T01:00:00")
        )  # Saturday: 3 h cadence
        self.assertEqual(closed["state"], "current")
        self.assertEqual(closed["next_expected_at"], "2026-10-31T22:00:00+00:00")
        self.assertEqual(
            futures_freshness(self.root, job, {}, self.at("2026-11-01T05:00:00"))[
                "state"
            ],
            "stale",
        )
        failed = futures_freshness(
            self.root,
            dict(
                job,
                status="failed",
                error="GatewayError: TWS closed",
                finished_at="2026-11-01T01:00:00+00:00",
            ),
            {},
            self.at("2026-11-01T01:01:00"),
        )
        self.assertEqual(failed["state"], "failing")

    def test_ibkr_futures_source_reads_the_focused_step(self):
        from backend.orchestration.source_status import job_steps

        self.assertEqual(
            job_steps("options:futures"), ["sync_options.py --job futures --if-due"]
        )


if __name__ == "__main__":
    unittest.main()


class TwsPreflightTests(unittest.TestCase):
    """orchestration.ibkr_preflight: names the failing layer and retries once."""

    def test_reasons(self):
        import errno
        import socket
        from backend.orchestration.ibkr_preflight import unreachable_reason

        self.assertIn(
            "Local Network permission",
            unreachable_reason(OSError(errno.EHOSTUNREACH, "No route to host")),
        )
        self.assertIn(
            "EHOSTUNREACH",
            unreachable_reason(OSError(errno.EHOSTUNREACH, "No route to host")),
        )
        self.assertIn(
            "nothing listens",
            unreachable_reason(ConnectionRefusedError(errno.ECONNREFUSED, "refused")),
        )
        self.assertIn(
            "does not resolve",
            unreachable_reason(socket.gaierror(8, "nodename nor servname")),
        )
        self.assertIn("no answer", unreachable_reason(TimeoutError("timed out")))

    def test_unconfigured_ibkr_is_skipped_before_opening_a_connection(self):
        from backend.orchestration import ibkr_preflight

        with (
            patch.dict(os.environ, {"IBKR_HOST": "", "IBKR_COLLECTION_MODE": ""}),
            patch.object(ibkr_preflight.socket, "create_connection") as connect,
        ):
            reachable, detail = ibkr_preflight.ibkr_reachable(CHECKOUT)
        self.assertFalse(reachable)
        self.assertIn("IBKR_HOST", detail)
        connect.assert_not_called()

    def test_one_retry_then_reachable(self):
        from backend.orchestration import ibkr_preflight

        calls = []

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def connect(address, timeout):
            calls.append(address)
            if len(calls) == 1:
                raise OSError(65, "No route to host")
            return Conn()

        with (
            patch.dict(
                os.environ,
                {
                    "IBKR_HOST": "tws.example",
                    "IBKR_PORT": "7496",
                    "IBKR_COLLECTION_MODE": "direct",
                },
            ),
            patch.object(
                ibkr_preflight.socket, "create_connection", side_effect=connect
            ),
            patch.object(ibkr_preflight, "time") as clock,
            patch.object(ibkr_preflight, "record_tws_reachability") as record,
        ):
            self.assertEqual(ibkr_preflight.ibkr_reachable(CHECKOUT), (True, ""))
        self.assertEqual(len(calls), 2)
        clock.sleep.assert_called_once_with(ibkr_preflight.PREFLIGHT_RETRY_SECONDS)
        record.assert_called_once_with(CHECKOUT, "tws.example", 7496, True, "")
