"""IBKR futures-options snapshot collection: offline tests with a mocked gateway."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.markets.options.collector import SnapshotCollector
from backend.markets.options.discovery import (
    eligible,
    group_contracts,
    limit_expiries,
    option_months,
    sample_strikes,
    select_futures,
    within_strike_range,
)
from backend.markets.options.ibkr import normalize_right, plain, ticker_dict
from backend.markets.options.models import (
    FutureContract,
    GatewayError,
    MarketDataResult,
    OptionContract,
    PaperAccountError,
)
from backend.markets.options.store import OptionsStore
from backend.markets.options import values
import scripts.sync_options as sync_options

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 10, 12)
NOON = datetime(2026, 10, 12, 16, 0, tzinfo=timezone.utc)  # 12:00 New York


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOON.astimezone(tz) if tz else NOON.replace(tzinfo=None)


def frozen_collector_clock():
    """Pin the snapshot collector's default clock to NOON. The CLI and volatility job build their own collector without a
    clock, so without this the fixtures (contracts expiring from 2026-10-15) depend on the date the suite runs."""
    return patch("backend.markets.options.collector.datetime", _FrozenDatetime)


def future(con_id, local, month, expiry, trading_class="CL"):
    return FutureContract(
        con_id=con_id,
        symbol="CL",
        local_symbol=local,
        exchange="NYMEX",
        currency="USD",
        contract_month=month,
        last_trade_date=expiry,
        multiplier=1000.0,
        trading_class=trading_class,
        real_expiration_date=expiry,
    )


FUTURES = [  # deliberately unsorted, with an expired contract and a non-CL trading class
    future(5, "CLH7", "202703", "20270222"),
    future(1, "CLV6", "202610", "20260922"),
    future(2, "CLX6", "202611", "20261020"),
    future(4, "CLF7", "202701", "20261221"),
    future(3, "CLZ6", "202612", "20261120"),
    future(9, "MCLZ6", "202612", "20261120", trading_class="MCL"),
    future(6, "CLJ7", "202704", "20270322"),
    future(7, "CLG7", "202702", "20270120"),
]


def option(con_id, underlying, trading_class, expiry, strike, right):
    month = {2: "202611", 3: "202612", 4: "202701"}.get(underlying, "202702")
    code = "C" if right == "C" else "P"
    return OptionContract(
        con_id=con_id,
        underlying_con_id=underlying,
        symbol="CL",
        local_symbol=f"{trading_class} {code}{int(strike * 100)}",
        trading_class=trading_class,
        exchange="NYMEX",
        currency="USD",
        expiry=expiry,
        strike=strike,
        right=right,
        multiplier=1000.0,
        underlying_month=month,
    )


def chain(start, underlying, trading_class, expiry, strikes=(80.0, 90.0, 100.0)):
    contracts, con_id = [], start
    for strike in strikes:
        for right in ("C", "P"):
            contracts.append(
                option(con_id, underlying, trading_class, expiry, strike, right)
            )
            con_id += 1
    return contracts


OPTIONS = (
    chain(100, 2, "LO", "20261015")
    + chain(200, 3, "LO3", "20261016")
    + chain(300, 3, "LO", "20261117")
    + chain(400, 4, "LO", "20261216")
    + chain(500, 8, "LO", "20261216")
)  # 8 = not a selected future


def full_raw(right="C", **overrides):
    greeks = dict(
        tickAttrib=0,
        impliedVol=0.45,
        delta=0.5 if right == "C" else -0.5,
        optPrice=3.0,
        pvDividend=0.0,
        gamma=0.03,
        vega=0.1,
        theta=-0.06,
        undPrice=93.0,
    )
    raw = dict(
        marketDataType=1,
        bid=2.9,
        ask=3.1,
        bidSize=4.0,
        askSize=6.0,
        last=3.0,
        lastSize=1.0,
        volume=12.0,
        close=2.5,
        markPrice=3.0,
        impliedVolatility=0.44,
        modelGreeks=greeks,
        bidGreeks=dict(greeks, impliedVol=0.44),
        askGreeks=dict(greeks, impliedVol=0.46),
        callOpenInterest=150.0 if right == "C" else 0.0,
        putOpenInterest=0.0 if right == "C" else 250.0,
    )
    raw.update(overrides)
    return raw


class FakeGateway:
    """Behaves like options.ibkr.IbkrGateway without a network."""

    def __init__(
        self,
        futures=FUTURES,
        options=OPTIONS,
        raws=None,
        fail_batches=(),
        account_mode="live",
        month_errors=(),
    ):
        self.futures_list, self.options_list = list(futures), list(options)
        self.raws = raws or {}
        self.fail_batches = set(fail_batches)
        self.account_mode_value = account_mode
        self.month_errors = set(month_errors)
        self.account_mode = None
        self.batches, self.months, self.cancelled = [], [], []
        self.connected = False

    def connect(self):
        if self.account_mode_value != "live":
            raise PaperAccountError("paper")
        self.connected, self.account_mode = True, "live"

    def close(self):
        self.connected = False

    def ensure_connected(self):
        pass

    def futures(self, spec):
        return self.futures_list

    def option_contracts(self, spec, month, *, trading_classes=None):
        self.months.append(month)
        if month in self.month_errors:
            raise GatewayError(f"details {month} timed out")
        # IBKR returns the same contract under several month keys; the collector must de-duplicate.
        return self.options_list

    def start_underlyings(self, con_ids, ticks, settle):
        self.underlyings = list(con_ids)

    def underlying_quotes(self):
        return {
            c: MarketDataResult(
                c,
                dict(bid=92.9, ask=93.1, last=93.0, close=91.0, marketDataType=1),
                [],
                NOON,
            )
            for c in self.underlyings
        }

    def stop_underlyings(self):
        self.cancelled.extend(getattr(self, "underlyings", []))

    def snapshot(self, con_ids, ticks, wait):
        number = len(self.batches) + 1
        self.batches.append(list(con_ids))
        if number in self.fail_batches:
            raise GatewayError("IBKR disconnected during market-data batch")
        rights = {c.con_id: c.right for c in self.options_list}
        result = {}
        for con_id in con_ids:
            spec = self.raws.get(con_id, "full")
            if spec == "full":
                result[con_id] = MarketDataResult(
                    con_id, full_raw(rights[con_id]), [], NOON, "2026-10-12T16:00:00"
                )
            elif isinstance(spec, MarketDataResult):
                result[con_id] = spec
            else:
                result[con_id] = MarketDataResult(con_id, spec, [], NOON)
        return result

    def drain_session_errors(self):
        return []


class ClosedGateway(FakeGateway):
    """TWS / IB Gateway not running."""

    def connect(self):
        raise GatewayError(
            "Cannot connect to TWS/Gateway at 127.0.0.1:7496: ConnectionRefusedError(61)"
        )


class SequencedGateway(FakeGateway):
    """``sequence``: conId -> per-request raws ('full', a raw dict, or None) for successive requests."""

    def __init__(self, sequence, **kw):
        super().__init__(**kw)
        self.sequence, self.seen, self.reconnects = sequence, Counter(), 0

    def reconnect(self):
        self.reconnects += 1

    def snapshot(self, con_ids, ticks, wait):
        for con_id in con_ids:
            if con_id in self.sequence:
                steps = self.sequence[con_id]
                self.raws[con_id] = steps[min(self.seen[con_id], len(steps) - 1)]
                self.seen[con_id] += 1
        return super().snapshot(con_ids, ticks, wait)


from backend.markets.options.pipeline import DEFAULT_WINDOWS  # noqa: E402
from backend.markets.options.duck import OneShot  # noqa: E402


def config(**spec):
    base = json.loads((ROOT / "config/options.json").read_text())
    base["underlyings"]["CL"].update(spec)
    base["collection"].update(batch_size=4, batch_min_wait_seconds=0)
    # Window logic is tested against the classic three exchange-time windows, independent of the production schedule
    # (config/options.json; tests/test_options_sync.py checks that one).
    base["pipeline"].update(
        timezone="America/New_York", windows=[dict(w) for w in DEFAULT_WINDOWS]
    )
    base["pipeline"].pop("cadence", None)  # the cadence would replace the windows
    return base


class FuturesSelectionTests(unittest.TestCase):
    def test_futures_sorted_by_actual_expiry(self):
        selected = select_futures(FUTURES, None, TODAY, "CL")
        self.assertEqual(
            [f.local_symbol for f in selected],
            ["CLX6", "CLZ6", "CLF7", "CLG7", "CLH7", "CLJ7"],
        )

    def test_selection_excludes_expired_other_classes_and_caps_months(self):
        selected = select_futures(FUTURES, 2, TODAY, "CL")
        self.assertEqual([f.con_id for f in selected], [2, 3])
        self.assertNotIn(
            1, [f.con_id for f in select_futures(FUTURES, 10, TODAY, "CL")]
        )  # expired CLV6
        self.assertNotIn(
            9, [f.con_id for f in select_futures(FUTURES, 10, TODAY, "CL")]
        )  # MCL
        # A future expiring today is still live.
        self.assertEqual(
            select_futures(FUTURES, 1, date(2026, 10, 20), "CL")[0].local_symbol, "CLX6"
        )

    def test_selection_rolls_on_last_trade_date_not_real_expiration(self):
        # BZ-style: last trade Friday 2026-10-30, realExpirationDate Monday 2026-11-02.
        front = FutureContract(
            **{
                **future(20, "BZZ6", "202612", "20261030", "BZ").__dict__,
                "real_expiration_date": "20261102",
            }
        )
        later = future(21, "BZF7", "202701", "20261130", "BZ")
        self.assertEqual(
            select_futures([front, later], 1, date(2026, 10, 30), "BZ"), [front]
        )
        self.assertEqual(
            select_futures([front, later], 1, date(2026, 10, 31), "BZ"), [later]
        )

    def test_sql_expiry_matches_the_python_rule(self):
        from backend.markets.options.discovery import FUTURE_EXPIRY_SQL
        import duckdb

        db = duckdb.connect()
        self.addCleanup(db.close)
        cases = [
            ("20261030", "20261102", "20261030"),
            ("202612", "20261102", "20261102"),
            ("202612", "", "202612"),
            ("20261030 14:30", None, "20261030"),
        ]
        for last, real, expected in cases:
            got = db.execute(
                f"SELECT {FUTURE_EXPIRY_SQL} FROM (SELECT ? AS last_trade_date, ? AS real_expiration_date) f",
                (last, real),
            ).fetchone()[0]
            self.assertEqual(got, expected, (last, real))

    def test_duplicate_future_con_ids_collapse(self):
        self.assertEqual(len(select_futures(FUTURES + FUTURES, 6, TODAY, "CL")), 6)

    def test_option_month_keys_cover_selected_curve(self):
        months = option_months(select_futures(FUTURES, 3, TODAY, "CL"), TODAY)
        self.assertEqual(months, ["202610", "202611", "202612", "202701"])


class ExpiryAndIdentityTests(unittest.TestCase):
    def setUp(self):
        self.selected = select_futures(FUTURES, 3, TODAY, "CL")
        self.groups, self.rejected = group_contracts(OPTIONS, self.selected)

    def test_option_expiries_separated_per_future_and_trading_class(self):
        self.assertEqual(
            list(self.groups),
            [
                (2, "LO", "20261015"),
                (3, "LO3", "20261016"),
                (3, "LO", "20261117"),
                (4, "LO", "20261216"),
            ],
        )
        # Future CLZ6 has two distinct expiries; neither is its own futures expiry.
        self.assertEqual(len([k for k in self.groups if k[0] == 3]), 2)
        for key, contracts in self.groups.items():
            self.assertEqual(
                {(c.underlying_con_id, c.trading_class, c.expiry) for c in contracts},
                {key},
            )

    def test_same_expiry_different_underlying_not_mixed(self):
        self.assertTrue(
            all(reason == "underlying not selected" for _, reason in self.rejected)
        )
        self.assertEqual({c.underlying_con_id for c, _ in self.rejected}, {8})

    def test_limit_expiries_keeps_nearest_per_future(self):
        limited = limit_expiries(self.groups, 1)
        self.assertEqual(
            list(limited),
            [(2, "LO", "20261015"), (3, "LO3", "20261016"), (4, "LO", "20261216")],
        )

    def test_contract_uniqueness(self):
        groups, _ = group_contracts(OPTIONS + OPTIONS, self.selected)
        con_ids = [c.con_id for v in groups.values() for c in v]
        self.assertEqual(len(con_ids), len(set(con_ids)))

    def test_call_put_identity(self):
        self.assertEqual(
            [normalize_right(v) for v in ("C", "CALL", "p", "PUT")],
            ["C", "C", "P", "P"],
        )
        contracts = self.groups[(2, "LO", "20261015")]
        pair = [c for c in contracts if c.strike == 80.0]
        self.assertEqual({c.right for c in pair}, {"C", "P"})
        self.assertEqual(len({c.con_id for c in pair}), 2)
        bad = option(999, 2, "LO", "20261015", 85.0, "X")
        _, rejected = group_contracts([bad], self.selected)
        self.assertIn("invalid right", rejected[0][1])
        # Calls read tick 27, puts tick 28 — IBKR also sends the other right's OI as 0.0.
        self.assertEqual(
            values.option_fields(full_raw("C"), "C")["open_interest"], 150.0
        )
        self.assertEqual(
            values.option_fields(full_raw("P"), "P")["open_interest"], 250.0
        )

    def test_sample_strikes_keeps_near_money_and_both_wings_at_the_same_cap(self):
        contracts = chain(
            600, 3, "LO", "20261117", tuple(float(strike) for strike in range(84, 117))
        )
        selected = sample_strikes(contracts, 100, 7, 0.16)
        self.assertEqual(
            Counter(c.strike for c in selected),
            {k: 2 for k in (84, 92, 99, 100, 101, 108, 116)},
        )

    def test_expiry_policy_and_strike_range(self):
        spec = dict(option_trading_classes=["LO"], max_days_to_expiry=40)
        self.assertTrue(eligible(OPTIONS[0], spec, TODAY))
        self.assertFalse(eligible(OPTIONS[6], spec, TODAY))  # LO3 class excluded
        self.assertFalse(eligible(OPTIONS[18], spec, TODAY))  # 65 days out
        self.assertFalse(eligible(OPTIONS[0], {}, date(2026, 10, 16)))  # expired option
        self.assertEqual(len(within_strike_range(OPTIONS[:6], 90.0, None)), 6)
        self.assertEqual(
            {c.strike for c in within_strike_range(OPTIONS[:6], 90.0, 0.05)}, {90.0}
        )


class ExpiryCutoffTests(unittest.TestCase):
    def test_option_expiring_today_is_eligible_until_1430_new_york(self):
        lo = OPTIONS[0]  # LO 20261015
        day = date(2026, 10, 15)
        self.assertTrue(eligible(lo, {}, day))  # without a clock: date rule only
        self.assertTrue(
            eligible(lo, {}, day, datetime(2026, 10, 15, 18, 29, tzinfo=timezone.utc))
        )  # 14:29 EDT
        self.assertFalse(
            eligible(lo, {}, day, datetime(2026, 10, 15, 18, 30, tzinfo=timezone.utc))
        )
        self.assertTrue(
            eligible(
                lo,
                {},
                date(2026, 10, 14),
                datetime(2026, 10, 14, 20, 0, tzinfo=timezone.utc),
            )
        )
        winter = OptionContract(
            **{**lo.__dict__, "expiry": "20261216"}
        )  # EST: cut-off 19:30 UTC
        self.assertTrue(
            eligible(
                winter,
                {},
                date(2026, 12, 16),
                datetime(2026, 12, 16, 19, 29, tzinfo=timezone.utc),
            )
        )
        self.assertFalse(
            eligible(
                winter,
                {},
                date(2026, 12, 16),
                datetime(2026, 12, 16, 19, 30, tzinfo=timezone.utc),
            )
        )


class NullHandlingTests(unittest.TestCase):
    def test_missing_is_null_and_zero_is_zero(self):
        self.assertIsNone(values.number(float("nan")))
        self.assertIsNone(values.number(None))
        self.assertIsNone(values.number(1.7976931348623157e308))
        self.assertIsNone(values.number(2**31 - 1))
        self.assertEqual(values.number(0), 0.0)
        self.assertIsNone(values.size(-1))
        self.assertEqual(values.size(0.0), 0.0)
        self.assertIsNone(values.option_price(-1.0))
        self.assertEqual(values.option_price(0.0), 0.0)

    def test_greek_sentinels(self):
        # ib_async leaves vega/theta = -2 untouched; IBKR documents -2 as "not computed".
        row = values.greeks(
            "last",
            dict(
                impliedVol=-1,
                delta=-2,
                gamma=-2,
                vega=-2.0,
                theta=-2.0,
                optPrice=-1,
                pvDividend=0.0,
                undPrice=93.0,
            ),
        )
        self.assertEqual(
            {k for k, v in row.items() if v is not None},
            {"last_pv_dividend", "last_und_price"},
        )
        self.assertEqual(row["last_pv_dividend"], 0.0)
        self.assertEqual(values.greek("delta", 0.0), 0.0)
        self.assertEqual(values.greek("gamma", 0.0), 0.0)
        self.assertEqual(values.greeks("model", None)["model_delta"], None)

    def test_observation_fields_preserve_zero_and_null(self):
        raw = dict(
            bid=float("nan"),
            ask=0.05,
            askSize=10.0,
            volume=0.0,
            callOpenInterest=0.0,
            marketDataType=1,
            modelGreeks=dict(impliedVol=0.9, delta=0.0, gamma=0.0, vega=0.0, theta=0.0),
        )
        row = values.option_fields(raw, "C")
        self.assertIsNone(row["bid"])
        self.assertIsNone(row["bid_size"])
        self.assertIsNone(row["midpoint"])
        self.assertEqual(row["volume"], 0.0)
        self.assertEqual(row["open_interest"], 0.0)
        self.assertEqual(row["model_gamma"], 0.0)
        self.assertIsNone(row["last"])
        self.assertIsNone(row["implied_volatility"])
        status, missing = values.completeness(row)
        self.assertEqual((status, missing), ("partial", ["bid_ask"]))

    def test_empty_quote_pair_is_null_not_zero_size(self):
        # Live LO1X6 C9300 payload shape: no bid (-1/0), a real one-lot ask.
        raw = dict(
            bid=-1,
            bidSize=0,
            ask=1444.35,
            askSize=1.0,
            volume=0.0,
            callOpenInterest=0.0,
            close=0.0,
        )
        row = values.option_fields(raw, "C")
        self.assertEqual((row["bid"], row["bid_size"]), (None, None))
        self.assertEqual((row["ask"], row["ask_size"]), (1444.35, 1.0))
        self.assertEqual(
            (row["volume"], row["open_interest"], row["close"]), (0.0, 0.0, 0.0)
        )
        quote = values.future_fields(
            dict(bid=-1, bidSize=0, ask=93.1, askSize=3.0, last=-1.0, lastSize=2.0)
        )
        self.assertEqual((quote["bid"], quote["bid_size"]), (None, None))
        self.assertEqual(quote["last"], -1.0)  # a traded negative price is kept
        self.assertEqual(values.reference_price(quote), (-1.0, "last"))

    def test_future_prices_may_be_negative(self):
        quote = values.future_fields(dict(last=-37.63, bid=float("nan"), close=-37.63))
        self.assertEqual(quote["last"], -37.63)
        self.assertEqual(values.reference_price(quote), (-37.63, "last"))
        self.assertEqual(
            values.reference_price(values.future_fields(dict(bid=93.0, ask=93.02)))[1],
            "midpoint",
        )
        self.assertEqual(values.reference_price({}), (None, None))

    def test_ticker_dict_drops_nan_and_keeps_zero(self):
        ticker = SimpleNamespace(
            bid=float("nan"),
            ask=1.25,
            volume=0.0,
            modelGreeks=None,
            time=None,
            callOpenInterest=0.0,
        )
        raw = ticker_dict(ticker)
        self.assertNotIn("bid", raw)
        self.assertEqual(raw["volume"], 0.0)
        self.assertEqual(raw["callOpenInterest"], 0.0)
        self.assertIsNone(plain(float("inf")))

    def test_rejected_broker_deltas_remain_in_raw_diagnostics(self):
        @dataclass
        class Computation:
            delta: float

        for submitted, diagnostic in (
            (-2, -2),
            (float("inf"), "inf"),
            (float("nan"), "nan"),
        ):
            with self.subTest(delta=submitted):
                raw = ticker_dict(SimpleNamespace(modelGreeks=Computation(submitted)))
                self.assertIsNone(values.option_fields(raw, "C")["model_delta"])
                self.assertEqual(
                    values.residual_raw(raw), {"modelGreeks": {"delta": diagnostic}}
                )


class TradingDateTests(unittest.TestCase):
    def test_new_york_trading_date_and_globex_rollover(self):
        self.assertEqual(
            values.trading_date(datetime(2026, 10, 13, 2, 0, tzinfo=timezone.utc)),
            "2026-10-12",
        )
        evening = datetime(2026, 10, 12, 23, 30, tzinfo=timezone.utc)  # 19:30 ET Monday
        self.assertEqual(values.trading_date(evening, 18), "2026-10-13")
        self.assertEqual(values.trading_date(evening, None), "2026-10-12")
        friday_evening = datetime(2026, 10, 16, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(values.trading_date(friday_evening, 18), "2026-10-19")


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.store = OptionsStore(":memory:")

    def tearDown(self):
        self.store.close()

    def collect(self, gateway, clock=NOON, **kwargs):
        cfg = config(**kwargs.pop("spec", {}))
        cfg["collection"].update(kwargs.pop("collection", {}))
        return SnapshotCollector(gateway, self.store, cfg, clock=lambda: clock).run(
            "CL", **kwargs
        )

    def count(self, sql, *args):
        return OneShot(self.store).execute(sql, args).fetchone()[0]

    def test_snapshot_insertion(self):
        gateway = FakeGateway()
        summary = self.collect(gateway, months=3)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["futures"], ["CLX6", "CLZ6", "CLF7"])
        self.assertEqual(summary["contracts_discovered"], 30)
        self.assertEqual(summary["contracts_qualified"], 24)
        self.assertEqual(summary["expiries"], 4)
        self.assertEqual(summary["complete_count"], 24)
        self.assertEqual(summary["bid_ask_coverage"], 100.0)
        self.assertEqual(gateway.months, ["202610", "202611", "202612", "202701"])
        self.assertTrue(all(len(batch) <= 4 for batch in gateway.batches))
        self.assertEqual(gateway.cancelled, [2, 3, 4])
        row = (
            OneShot(self.store)
            .execute(
                "SELECT o.*, c.right FROM option_observations o JOIN option_contracts c ON c.id=o.option_contract_id "
                "WHERE c.con_id=101"
            )
            .fetchone()
        )
        self.assertEqual(row["right"], "P")
        self.assertEqual(
            (row["bid"], row["ask"], row["open_interest"], row["model_delta"]),
            (2.9, 3.1, 250.0, -0.5),
        )
        self.assertEqual(row["underlying_price"], 93.0)
        self.assertEqual(row["underlying_price_source"], "midpoint")
        self.assertEqual(row["trading_date"], "2026-10-12")
        self.assertIsNotNone(row["underlying_quote_id"])
        # Parsed values are stored once (columns); raw keeps only the unparsed residue.
        self.assertEqual(
            json.loads(row["raw"]),
            {
                "modelGreeks": {"tickAttrib": 0},
                "bidGreeks": {"tickAttrib": 0},
                "askGreeks": {"tickAttrib": 0},
            },
        )
        run = (
            OneShot(self.store).execute("SELECT * FROM option_snapshot_runs").fetchone()
        )
        self.assertEqual(
            (run["status"], run["contracts_requested"], run["futures_count"]),
            ("ok", 24, 3),
        )
        self.assertEqual(len(json.loads(run["selected_futures"])), 3)
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_expiries"), 4)

    def test_commodity_caps_strikes_and_selects_only_futures_with_options(self):
        # The nearest future has no eligible options. A standard expiry on the next future
        # takes precedence over its weekly class, and both rights survive the strike cap.
        gateway = FakeGateway(options=[c for c in OPTIONS if c.underlying_con_id != 2])
        summary = self.collect(
            gateway,
            spec=dict(
                snapshot_windows=[],
                months=1,
                monthly_option_class="LO",
                max_expiries_per_future=1,
                max_days_to_expiry=120,
                max_strikes_per_expiry=1,
                strike_range_pct=0.15,
            ),
        )
        self.assertEqual(summary["futures"], ["CLZ6"])
        self.assertEqual(summary["contracts_requested"], 2)
        self.assertEqual(summary["complete_count"], 2)
        self.assertEqual(
            self.count(
                "SELECT COUNT(*) FROM option_contracts WHERE trading_class = 'LO' AND strike = 90"
            ),
            2,
        )
        self.assertEqual(
            self.count("SELECT declared_strike_count FROM option_expiries"), 3
        )

    def test_short_dated_expiries_extend_the_longer_dated_sample(self):
        def listed(contracts, clock):
            return [
                replace(c, last_trade_time=clock, time_zone="Europe/Ljubljana")
                for c in contracts
            ]

        # 2026-10-12 is a Monday; the unreviewed weekly classes carry IBKR's own cutoff.
        today = listed(chain(600, 4, "E2A", "20261012"), "22:00:00")
        tomorrow = listed(chain(700, 4, "E2B", "20261013"), "22:00:00")
        expired = listed(chain(800, 4, "E2X", "20261012"), "17:00:00")
        unknown = chain(900, 4, "E2Y", "20261013")
        gateway = FakeGateway(options=OPTIONS + today + tomorrow + expired + unknown)
        spec = dict(
            snapshot_windows=[],
            months=1,
            option_trading_classes=["LO"],
            monthly_option_class="LO",
            max_expiries_per_future=1,
            max_days_to_expiry=120,
            max_strikes_per_expiry=1,
        )
        before = self.collect(gateway, spec=spec)
        after = self.collect(gateway, spec=dict(spec, short_dated=True))
        self.assertEqual(gateway.months[-2:], ["20261012", "20261013"])
        classes = [e["trading_class"] for e in after["expiry_detail"]]
        self.assertEqual(classes[:2], ["E2A", "E2B"])
        self.assertEqual(after["expiry_detail"][2:], before["expiry_detail"])
        self.assertEqual(after["futures"], before["futures"] + ["CLF7"])
        self.assertEqual(after["contracts_requested"], 6)
        only_short = self.collect(
            gateway, spec=dict(spec, short_dated=True, max_days_to_expiry=0)
        )
        self.assertEqual(only_short["futures"], ["CLF7"])
        self.assertEqual(only_short["contracts_requested"], 4)

    def test_multiple_snapshots_same_trading_date(self):
        self.collect(FakeGateway(), months=3)
        self.collect(
            FakeGateway(),
            clock=datetime(2026, 10, 12, 20, 30, tzinfo=timezone.utc),
            months=3,
        )
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_snapshot_runs"), 2)
        self.assertEqual(
            self.count("SELECT COUNT(DISTINCT trading_date) FROM option_observations"),
            1,
        )
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_observations"), 48)
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_contracts"), 24)
        self.assertEqual(
            self.count(
                "SELECT MAX(n) FROM (SELECT COUNT(*) n FROM option_observations "
                "GROUP BY option_contract_id)"
            ),
            2,
        )

    def test_partial_observations_are_kept(self):
        raws = {
            100: dict(callOpenInterest=10.0, volume=0.0, marketDataType=1),
            101: dict(
                bid=1.0,
                ask=1.1,
                modelGreeks=dict(
                    impliedVol=0.4, delta=-0.4, gamma=0.02, vega=0.1, theta=-0.05
                ),
            ),
        }
        summary = self.collect(FakeGateway(raws=raws), months=3)
        rows = {
            r["con_id"]: r
            for r in OneShot(self.store).execute(
                "SELECT c.con_id, o.* FROM option_observations o JOIN option_contracts c ON c.id=o.option_contract_id "
                "WHERE c.con_id IN (100, 101)"
            )
        }
        self.assertEqual(rows[100]["status"], "partial")
        self.assertEqual(json.loads(rows[100]["missing"]), ["bid_ask", "iv", "greeks"])
        self.assertEqual((rows[100]["open_interest"], rows[100]["volume"]), (10.0, 0.0))
        self.assertEqual(rows[101]["status"], "partial")
        self.assertIsNone(rows[101]["open_interest"])
        self.assertEqual(rows[101]["model_iv"], 0.4)
        self.assertEqual(summary["partial_count"], 2)
        self.assertEqual(
            summary["status"], "ok"
        )  # partial data is not a failed contract

    def test_ticker_without_market_values_is_failed(self):
        # Live run 1: tickers carried only marketDataType/snapshotPermissions and were stored as 'partial'.
        raws = {100: dict(marketDataType=1, snapshotPermissions=0)}
        summary = self.collect(
            FakeGateway(raws=raws), months=3, collection=dict(retry_failed_passes=0)
        )
        row = (
            OneShot(self.store)
            .execute(
                "SELECT o.status FROM option_observations o JOIN option_contracts c "
                "ON c.id=o.option_contract_id WHERE c.con_id=100"
            )
            .fetchone()
        )
        self.assertEqual(row["status"], "failed")
        self.assertEqual(summary["status"], "partial")

    def test_failed_contracts_do_not_abort_run(self):
        raws = {
            102: None,
            103: MarketDataResult(
                103, None, [{"code": 200, "message": "No security definition"}], NOON
            ),
            104: dict(bid="garbage", modelGreeks="not-a-dict"),
        }
        gateway = FakeGateway(raws=raws, fail_batches={2})
        summary = self.collect(
            gateway, months=3, collection=dict(retry_failed_passes=1)
        )
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_observations"), 24)
        # Batch 2 (a session error) was retried in the second pass and succeeded.
        retried = (
            OneShot(self.store)
            .execute(
                "SELECT status, attempts FROM option_observations o JOIN option_contracts c "
                "ON c.id=o.option_contract_id WHERE c.con_id=200"
            )
            .fetchone()
        )
        self.assertEqual(tuple(retried), ("complete", 2))
        failed = (
            OneShot(self.store)
            .execute(
                "SELECT error_codes, error_message, attempts FROM option_observations o "
                "JOIN option_contracts c ON c.id=o.option_contract_id WHERE c.con_id=103"
            )
            .fetchone()
        )
        self.assertEqual(json.loads(failed["error_codes"]), [200])
        self.assertEqual(failed["attempts"], 2)
        self.assertEqual(summary["failed_count"], 3)
        self.assertTrue(any(103 in batch for batch in gateway.batches[4:]))
        self.assertEqual(
            self.count(
                "SELECT COUNT(*) FROM option_run_events WHERE stage='market_data' "
                "AND level='error'"
            ),
            1,
        )

    def test_failed_retry_never_overwrites_captured_data(self):
        self.collect(FakeGateway(), months=3)
        run_id = (
            OneShot(self.store)
            .execute("SELECT id FROM option_snapshot_runs")
            .fetchone()[0]
        )
        contract_id = (
            OneShot(self.store)
            .execute("SELECT id FROM option_contracts WHERE con_id=100")
            .fetchone()[0]
        )
        self.store.save_observations(
            [
                dict(
                    run_id=run_id,
                    option_contract_id=contract_id,
                    captured_at="x",
                    trading_date="2026-10-12",
                    underlying_con_id=2,
                    status="failed",
                    attempts=2,
                    raw={},
                    error_message="timeout",
                )
            ]
        )
        row = (
            OneShot(self.store)
            .execute(
                "SELECT status, bid, attempts, error_message FROM option_observations "
                "WHERE option_contract_id=?",
                (contract_id,),
            )
            .fetchone()
        )
        self.assertEqual(tuple(row), ("complete", 2.9, 2, None))

    def test_near_money_rows_without_quote_are_retried(self):
        # Live run 4 (2026-10-14): front-month near-money rows got greeks/OI but no bid/ask and were never retried.
        no_quote = lambda right: {
            k: v for k, v in full_raw(right).items() if k not in ("bid", "ask")
        }
        gateway = SequencedGateway(
            {
                102: [no_quote("C"), "full"],
                103: [no_quote("P"), "full"],
                100: [no_quote("C"), "full"],
            }
        )  # 100: strike 80 at F=93, not near money
        summary = self.collect(gateway, months=3)
        rows = self.rows(100, 102, 103)
        self.assertEqual(
            (rows[102]["status"], rows[102]["attempts"], rows[102]["bid"]),
            ("complete", 2, 2.9),
        )
        self.assertEqual((rows[103]["status"], rows[103]["attempts"]), ("complete", 2))
        self.assertEqual((rows[100]["status"], rows[100]["attempts"]), ("partial", 1))
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["validation"]["near_money_quote_share"], 1.0)

    def test_retry_without_quote_keeps_first_capture_and_flags_run(self):
        no_quote = lambda right: {
            k: v for k, v in full_raw(right).items() if k not in ("bid", "ask")
        }
        worse = dict(volume=3.0, marketDataType=1)  # the retry brings even less
        gateway = SequencedGateway(
            {102: [no_quote("C"), worse], 103: [no_quote("P"), worse]}
        )
        summary = self.collect(gateway, months=3)
        rows = self.rows(102, 103)
        self.assertEqual(
            (rows[102]["status"], rows[102]["attempts"], rows[102]["open_interest"]),
            ("partial", 2, 150.0),
        )
        self.assertEqual(rows[103]["model_gamma"], 0.03)
        # 6 of the 8 strike-90 rows (3.2 % from F=93) are quoted: below the 80 % minimum -> partial, not ok
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(
            (
                summary["validation"]["near_money_quotes"],
                summary["validation"]["near_money_contracts"],
            ),
            (6, 8),
        )
        self.assertIn("near-money", summary["validation"]["warning"])
        self.assertTrue(summary["validation"]["passed"])

    def test_rows_without_open_interest_are_retried_once(self):
        # Run 17 (2026-10-29): 283 contracts had no OI tick, 281 of them had OI in the run before.
        no_oi = lambda right: {
            k: v for k, v in full_raw(right).items() if not k.endswith("OpenInterest")
        }
        gateway = SequencedGateway(
            {102: [no_oi("C"), "full"], 103: [no_oi("P"), no_oi("P")]}
        )
        self.collect(gateway, months=3)
        rows = self.rows(102, 103)
        self.assertEqual(
            (rows[102]["status"], rows[102]["attempts"], rows[102]["open_interest"]),
            ("complete", 2, 150.0),
        )
        # still no OI after the retry: stays NULL (never zero), quotes and greeks of the first capture kept
        self.assertEqual(
            (rows[103]["attempts"], rows[103]["open_interest"], rows[103]["bid"]),
            (2, None, 2.9),
        )
        self.assertEqual(gateway.seen[103], 2)  # one retry pass only

    def test_retry_with_open_interest_replaces_an_equal_capture_without_it(self):
        self.collect(FakeGateway(), months=3)
        run_id = (
            OneShot(self.store)
            .execute("SELECT id FROM option_snapshot_runs")
            .fetchone()[0]
        )
        contract_id = (
            OneShot(self.store)
            .execute("SELECT id FROM option_contracts WHERE con_id=100")
            .fetchone()[0]
        )
        base = dict(
            run_id=run_id,
            option_contract_id=contract_id,
            captured_at="x",
            trading_date="2026-10-12",
            underlying_con_id=2,
            status="partial",
            raw={},
            bid=1.0,
            ask=1.2,
        )
        self.store.save_observations([dict(base, attempts=1, open_interest=None)])
        OneShot(self.store).execute(
            "UPDATE option_observations SET open_interest=NULL, status=? WHERE option_contract_id=?",
            ("partial", contract_id),
        )
        self.store.save_observations([dict(base, attempts=2, open_interest=40.0)])
        row = (
            OneShot(self.store)
            .execute(
                "SELECT open_interest, attempts FROM option_observations WHERE option_contract_id=?",
                (contract_id,),
            )
            .fetchone()
        )
        self.assertEqual(tuple(row), (40.0, 2))

    def test_runs_store_the_session_their_open_interest_belongs_to(self):
        self.collect(FakeGateway(), months=3)  # trading date 2026-10-12, a Monday
        row = (
            OneShot(self.store)
            .execute("SELECT trading_date, oi_trading_date FROM option_snapshot_runs")
            .fetchone()
        )
        self.assertEqual(tuple(row), ("2026-10-12", "2026-10-09"))

    def test_silent_stall_reconnects_and_repeats_the_batch(self):
        gateway = SequencedGateway(
            {c.con_id: [None, "full"] for c in OPTIONS[:4]}
        )  # batch 1 empty, no IBKR error
        summary = self.collect(
            gateway, months=3, collection=dict(retry_failed_passes=0)
        )
        self.assertEqual(gateway.reconnects, 1)
        self.assertEqual(gateway.batches[0], gateway.batches[1])
        self.assertEqual((summary["status"], summary["complete_count"]), ("ok", 24))

    def test_each_separate_stall_gets_a_reconnect_but_a_persistent_one_stops(self):
        ids = [c.con_id for c in OPTIONS]
        separate = SequencedGateway(
            {
                **{c: [None, "full"] for c in ids[:4]},
                **{c: [None, "full"] for c in ids[8:12]},
                **{c: [None, "full"] for c in ids[16:20]},
            }
        )
        summary = self.collect(
            separate,
            months=3,
            collection=dict(retry_failed_passes=0, stall_reconnects=1),
        )
        self.assertEqual((separate.reconnects, summary["status"]), (3, "ok"))
        stuck = SequencedGateway(
            {c: [None] for c in ids[4:]}
        )  # data stops for good after batch 1
        summary = self.collect(
            stuck, months=3, collection=dict(retry_failed_passes=0, stall_reconnects=2)
        )
        self.assertEqual(stuck.reconnects, 2)

    def test_options_past_their_cutoff_are_not_collected(self):
        before = self.collect(
            FakeGateway(),
            clock=datetime(2026, 10, 15, 18, 0, tzinfo=timezone.utc),
            months=3,
        )
        after = self.collect(
            FakeGateway(),
            clock=datetime(2026, 10, 15, 19, 0, tzinfo=timezone.utc),
            months=3,
        )
        self.assertIn(
            "20261015", [e["expiry"] for e in before["expiry_detail"]]
        )  # 14:00 ET: still trading
        self.assertNotIn(
            "20261015", [e["expiry"] for e in after["expiry_detail"]]
        )  # 15:00 ET: expired 14:30
        self.assertEqual(
            before["contracts_requested"] - after["contracts_requested"], 6
        )

    def rows(self, *con_ids):
        return {
            r["con_id"]: r
            for r in OneShot(self.store).execute(
                "SELECT c.con_id, o.* FROM option_observations o JOIN option_contracts c ON c.id=o.option_contract_id "
                f"WHERE c.con_id IN ({','.join('?' * len(con_ids))})",
                con_ids,
            )
        }

    def test_no_data_at_all_is_not_retried(self):
        gateway = FakeGateway(raws={c.con_id: None for c in OPTIONS})
        summary = self.collect(
            gateway, months=3, collection=dict(retry_failed_passes=2)
        )
        self.assertEqual(summary["failed_count"], 24)
        self.assertEqual(len(gateway.batches), 6)  # first pass only
        self.assertEqual(summary["status"], "failed")

    def test_interrupt_marks_run_aborted_and_cancels(self):
        gateway = FakeGateway()
        gateway.snapshot = MagicMock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            self.collect(gateway, months=3)
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT status FROM option_snapshot_runs")
            .fetchone()[0],
            "aborted",
        )
        self.assertEqual(gateway.cancelled, [2, 3, 4])
        self.assertFalse(gateway.connected)

    def test_rerun_discovery_does_not_duplicate_metadata(self):
        selected = select_futures(FUTURES, 3, TODAY, "CL")
        groups, _ = group_contracts(OPTIONS, selected)
        for seen in ("2026-10-12T10:00:00Z", "2026-10-13T10:00:00Z"):
            self.store.upsert_futures(selected, seen)
            ids, conflicts = self.store.upsert_option_contracts(groups, {}, seen)
        self.assertEqual(conflicts, [])
        self.assertEqual(self.count("SELECT COUNT(*) FROM futures_contracts"), 3)
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_expiries"), 4)
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_contracts"), 24)
        row = (
            OneShot(self.store)
            .execute(
                "SELECT first_seen_at, last_seen_at FROM option_contracts WHERE con_id=100"
            )
            .fetchone()
        )
        self.assertEqual(tuple(row), ("2026-10-12T10:00:00Z", "2026-10-13T10:00:00Z"))

    def test_conflicting_con_id_identity_is_skipped_not_fatal(self):
        selected = select_futures(FUTURES, 3, TODAY, "CL")
        groups, _ = group_contracts(OPTIONS, selected)
        self.store.upsert_futures(selected, "t0")
        self.store.upsert_option_contracts(groups, {}, "t0")
        moved = option(
            100, 2, "LO", "20261015", 85.0, "C"
        )  # same conId, different strike
        ids, conflicts = self.store.upsert_option_contracts(
            {(2, "LO", "20261015"): [moved]}, {}, "t1"
        )
        self.assertEqual(ids, {})
        self.assertIn("identity changed", conflicts[0][1])

    def test_discovery_error_makes_run_partial(self):
        summary = self.collect(FakeGateway(month_errors={"202610"}), months=3)
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["complete_count"], 24)

    def test_paper_account_refused(self):
        summary = self.collect(FakeGateway(account_mode="paper"), months=3)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(self.count("SELECT COUNT(*) FROM option_snapshot_runs"), 0)

    def test_no_futures_marks_run_failed(self):
        summary = self.collect(FakeGateway(futures=[]), months=3)
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT status FROM option_snapshot_runs")
            .fetchone()[0],
            "failed",
        )

    def test_debug_filters_and_limit(self):
        summary = self.collect(FakeGateway(), months=3, expiry="20261117", limit=5)
        self.assertEqual(
            (
                summary["expiries"],
                summary["contracts_qualified"],
                summary["contracts_requested"],
            ),
            (1, 6, 5),
        )
        summary = self.collect(FakeGateway(), months=3, future_con_id=4)
        self.assertEqual(summary["futures"], ["CLF7"])

    def test_stale_running_runs_are_aborted(self):
        run = self.store.start_run(
            "CL", "NYMEX", "2020-01-01T00:00:00Z", "2020-01-01", {}, "live", 1
        )
        self.collect(FakeGateway(), months=3)
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT status FROM option_snapshot_runs WHERE id=?", (run,))
            .fetchone()[0],
            "aborted",
        )


class MigrationTests(unittest.TestCase):
    """options.duckdb / ibkr.duckdb are versioned by storage.migrations (tests/test_schema_registry.py covers the
    refusals); reopening a store never touches its data."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = (
            Path(self.tmp.name) / "options.sqlite3"
        )  # a legacy path: names the root <tmp>/options/
        store = OptionsStore(self.path)
        store.upsert_futures(
            [
                FutureContract(
                    1, "CL", "CLZ6", "NYMEX", "USD", "202612", "20261120", 1000.0, "CL"
                )
            ],
            "2026-10-01T00:00:00Z",
        )
        store.close()

    def tearDown(self):
        self.tmp.cleanup()

    def reopen(self):
        store = OptionsStore(self.path)
        db = OneShot(store)
        steps = [
            r[0]
            for r in db.execute(
                "SELECT component || '/' || name FROM _schema_migrations ORDER BY 1"
            )
        ]
        tables = {
            r[0]
            for r in db.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
            )
        }
        futures = db.execute("SELECT COUNT(*) FROM futures_contracts").fetchone()[0]
        ibkr = (
            OneShot(store, "ibkr")
            .execute("SELECT COUNT(*) FROM futures_contracts")
            .fetchone()[0]
        )
        store.close()
        return steps, tables, futures, ibkr

    def test_reopen_is_idempotent_and_keeps_data(self):
        self.assertEqual(self.reopen(), self.reopen())
        steps, tables, futures, ibkr = self.reopen()
        self.assertEqual((futures, ibkr), (1, 1))
        self.assertTrue(
            {
                "option_observations",
                "portfolio_live_quotes",
                "gamma_summaries",
                "ibkr_ingest_runs",
            }
            <= tables
        )
        self.assertFalse(
            {"futures_daily_bars", "futures_curve_snapshots"} & tables
        )  # ibkr.duckdb
        self.assertTrue(
            (Path(self.tmp.name) / "options/data/db/options.duckdb").exists()
        )
        self.assertFalse(self.path.exists())  # no SQLite file


class CliTests(unittest.TestCase):
    def setUp(self):
        clock = frozen_collector_clock()
        clock.start()
        self.addCleanup(clock.stop)

    def test_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync_options.main(
                    [
                        "--job",
                        "chain",
                        "--dry-run",
                        "--months",
                        "3",
                        "--config",
                        str(ROOT / "config/options.json"),
                    ],
                    root=tmp,
                    gateway_factory=lambda settings: FakeGateway(),
                )
            self.assertEqual(code, 0)
            self.assertIn("Contracts qualified: 24", out.getvalue())
            self.assertFalse((Path(tmp) / "data/db/options.duckdb").exists())

    def test_full_run_summary_and_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with redirect_stdout(out):
                code = sync_options.main(
                    [
                        "--job",
                        "chain",
                        "--months",
                        "3",
                        "--config",
                        str(ROOT / "config/options.json"),
                    ],
                    root=tmp,
                    gateway_factory=lambda settings: FakeGateway(),
                )
            self.assertEqual(code, 0)
            text = out.getvalue()
            for label in (
                "Options snapshot completed",
                "Futures: 3",
                "Complete: 24",
                "Bid/ask coverage: 100.0%",
                "Duration:",
            ):
                self.assertIn(label, text)
            self.assertTrue((Path(tmp) / "data/db/options.duckdb").exists())

    def test_env_overrides_connection_settings(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"IBKR_PORT": "4001", "IBKR_CLIENT_ID": "9"}),
        ):
            cfg = sync_options.load_config(Path(tmp), ROOT / "config/options.json")
        self.assertEqual((cfg["ibkr"]["port"], cfg["ibkr"]["client_id"]), (4001, 9))


class SnapshotWaitTests(unittest.TestCase):
    """IbkrGateway.snapshot timing on a fake clock: TWS may start delivering a batch only after seconds."""

    def gateway(self, first_tick_at):
        from backend.markets.options.ibkr import IbkrGateway

        clock = dict(now=0.0)
        empty = dict(
            bid=None,
            ask=None,
            last=None,
            close=None,
            volume=None,
            callOpenInterest=None,
            putOpenInterest=None,
            impliedVolatility=None,
            modelGreeks=None,
            bidGreeks=None,
            askGreeks=None,
            lastGreeks=None,
            contract=SimpleNamespace(right="C"),
        )
        ticker = SimpleNamespace(**empty)

        def sleep(seconds):
            clock["now"] += seconds
            if clock["now"] >= first_tick_at and ticker.volume is None:
                ticker.volume, ticker.callOpenInterest = (
                    5.0,
                    100.0,
                )  # partial data, never 'satisfied'

        gw = IbkrGateway(dict(port=7496))
        gw.ib = SimpleNamespace(
            isConnected=lambda: True,
            sleep=sleep,
            reqMktData=lambda *a: ticker,
            cancelMktData=lambda c: None,
        )
        gw.contracts = {1: object()}
        return gw, clock

    def run_snapshot(self, first_tick_at):
        gw, clock = self.gateway(first_tick_at)
        with patch(
            "backend.markets.options.ibkr.time.monotonic",
            side_effect=lambda: clock["now"],
        ):
            result = gw.snapshot([1], "", dict(min_wait=3, quiet=2, timeout=15))
        return result[1].raw, clock["now"]

    def test_slow_first_tick_is_waited_for(self):
        raw, elapsed = self.run_snapshot(first_tick_at=5.0)
        self.assertEqual(
            raw.get("volume"), 5.0
        )  # was cut at 3 s with nothing (2026-10-15 'stall')
        self.assertAlmostEqual(elapsed, 7.0)  # quiet 2 s after the first data

    def test_empty_batch_waits_for_the_timeout(self):
        raw, elapsed = self.run_snapshot(first_tick_at=99.0)
        self.assertIsNone(raw.get("volume"))
        self.assertAlmostEqual(elapsed, 15.0)


class GatewayAccountTests(unittest.TestCase):
    def test_paper_account_detected_and_rejected(self):
        try:
            import ib_async  # noqa: F401
        except ImportError:
            self.skipTest("ib_async not installed")
        from backend.markets.options.ibkr import IbkrGateway

        fake_ib = MagicMock()
        fake_ib.managedAccounts.return_value = ["DU-SYNTHETIC"]
        with patch("ib_async.IB", return_value=fake_ib):
            gateway = IbkrGateway(
                dict(
                    host="127.0.0.1",
                    port=7496,
                    client_id=1,
                    connect_attempts=1,
                    readonly=True,
                )
            )
            with self.assertRaises(PaperAccountError):
                gateway.connect()
        fake_ib.connect.assert_called_once()
        self.assertTrue(fake_ib.connect.call_args.kwargs["readonly"])
        fake_ib.managedAccounts.return_value = ["U-SYNTHETIC"]
        with patch("ib_async.IB", return_value=fake_ib):
            gateway = IbkrGateway(
                dict(
                    host="127.0.0.1",
                    port=7496,
                    client_id=1,
                    connect_attempts=1,
                    market_data_type=1,
                    readonly=True,
                )
            )
            gateway.connect()
        self.assertEqual(gateway.account_mode, "live")
        fake_ib.reqMarketDataType.assert_called_with(1)

    def test_connect_failure_is_bounded(self):
        try:
            import ib_async  # noqa: F401
        except ImportError:
            self.skipTest("ib_async not installed")
        from backend.markets.options.ibkr import IbkrGateway

        fake_ib = MagicMock()
        fake_ib.connect.side_effect = ConnectionRefusedError("refused")
        with (
            patch("ib_async.IB", return_value=fake_ib),
            patch("backend.markets.options.ibkr.time") as clock,
        ):
            with self.assertRaises(GatewayError):
                IbkrGateway(
                    dict(
                        host="127.0.0.1",
                        port=7496,
                        client_id=1,
                        connect_attempts=3,
                        readonly=True,
                    )
                ).connect()
        self.assertEqual(fake_ib.connect.call_count, 3)
        self.assertEqual(clock.sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
