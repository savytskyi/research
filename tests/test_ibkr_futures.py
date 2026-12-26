"""IBKR listed futures -> canonical contract pipeline: offline tests with a fake gateway.

Synthetic quotes are test fixtures only; nothing here is written to dashboard data.
"""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.markets.options.models import (
    FutureContract,
    GatewayError,
    MarketDataResult,
)
from backend.markets.options.store import OptionsStore
from backend.markets.pricing import cme_calendar, ibkr_futures
from backend.markets.pricing.contracts import (
    dashboard_freshness,
    front_history,
    prepare_dashboard,
    realized_volatility,
    retain,
    settlement_history,
    spread_values,
    validate_snapshot,
)
from backend.markets.pricing.ibkr_futures import (
    classify,
    collect,
    expiry_moment,
    select,
)

# Tuesday 2026-10-13 11:00 New York: trading date 2026-10-13, prior session 2026-10-12.
NOW = datetime(2026, 10, 13, 15, 0, tzinfo=timezone.utc)
CODES = "FGHJKMNQUVXZ"
SPECS = {
    "CL": dict(
        symbol="CL", exchange="NYMEX", currency="USD", trading_class="CL", months=12
    ),
    "MCL": dict(
        symbol="MCL", exchange="NYMEX", currency="USD", trading_class="MCL", months=6
    ),
    "HO": dict(
        symbol="HO", exchange="NYMEX", currency="USD", trading_class="HO", months=6
    ),
    "RB": dict(
        symbol="RB", exchange="NYMEX", currency="USD", trading_class="RB", months=6
    ),
    "BZ": dict(
        symbol="BZ", exchange="NYMEX", currency="USD", trading_class="BZ", months=6
    ),
}
BASE = dict(CL=80.0, MCL=80.0, HO=2.5, RB=2.2, BZ=84.0)
MULTIPLIERS = dict(CL=1000, MCL=100, HO=42000, RB=42000, BZ=1000)  # IBKR contract sizes
STEP = dict(CL=-0.5, MCL=-0.5, HO=-0.01, RB=-0.02, BZ=-0.4)  # backwardated curves


def listing(product, count=14, first=(2026, 11)):
    """Listed futures from November 2026. CL expires on the 20th of the prior month at
    20:30 Europe/Ljubljana (14:30 New York), as IBKR reports it; others on the 28th."""
    futures = []
    for i in range(count):
        n = first[0] * 12 + first[1] - 1 + i
        year, month = n // 12, n % 12 + 1
        lead = 2 if product == "BZ" else 1
        e = n - lead
        expiry = f"{e // 12:04d}{e % 12 + 1:02d}{20 if product == 'CL' else 19 if product == 'MCL' else 28}"
        local = f"{product}{CODES[month - 1]}{year % 10}"
        futures.append(
            FutureContract(
                con_id=hash((product, i)) % 10**8 + 1000,
                symbol=product,
                local_symbol=local,
                exchange="NYMEX",
                currency="USD",
                contract_month=f"{year:04d}{month:02d}",
                last_trade_date=expiry,
                multiplier=float(MULTIPLIERS[product]),
                trading_class=product,
                real_expiration_date=expiry,
                last_trade_time="20:30:00",
                time_zone="Europe/Ljubljana",
            )
        )
    return futures


def raw(price, half=0.01, close=None, **extra):
    data = dict(
        bid=price - half,
        ask=price + half,
        bidSize=5.0,
        askSize=4.0,
        last=price,
        close=close if close is not None else price - 1,
        volume=1000.0,
        futuresOpenInterest=50000.0,
        marketDataType=1,
    )
    data.update(extra)
    return data


class FakeGateway:
    def __init__(
        self, quotes=None, errors=None, listings=None, fail=None, captured=NOW
    ):
        self.listings = listings or {p: listing(p) for p in SPECS}
        self.quotes, self.errors, self.fail, self.captured = (
            quotes or {},
            errors or {},
            fail or set(),
            captured,
        )
        self.requested, self.closed, self.account_mode = [], False, "live"
        self.by_id = {
            f.con_id: (p, i)
            for p, fs in self.listings.items()
            for i, f in enumerate(sorted(fs, key=lambda f: f.contract_month))
        }

    def connect(self):
        pass

    def futures(self, spec):
        if spec["symbol"] in self.fail:
            raise GatewayError(f"{spec['symbol']} details failed")
        return list(self.listings[spec["symbol"]])

    def snapshot(self, con_ids, ticks, wait):
        self.requested += list(con_ids)
        result = {}
        for con_id in con_ids:
            product, i = self.by_id[con_id]
            data = self.quotes.get(con_id)
            if data is None and product not in self.errors:
                half = 0.0005 if product in ("HO", "RB") else 0.01
                data = raw(
                    BASE[product] + STEP[product] * i,
                    half,
                    close=BASE[product]
                    + STEP[product] * i
                    - (0.01 if product in ("HO", "RB") else 1),
                )
            result[con_id] = MarketDataResult(
                con_id, data or {}, list(self.errors.get(product, [])), self.captured
            )
        return result

    def drain_session_errors(self):
        return []

    def close(self):
        self.closed = True


def configure(root, **overrides):
    (root / "config").mkdir(exist_ok=True)
    source = dict(
        id="ibkr",
        type="ibkr",
        enabled=True,
        license_reference="test only",
        display_permitted=True,
        storage_permitted=True,
        derived_permitted=True,
        reuse_option_quotes_seconds=30,
        max_relative_spread=0.02,
        products=SPECS,
        **overrides,
    )
    (root / "config/contract_prices.json").write_text(
        json.dumps(
            dict(primary_source="ibkr", max_quote_skew_seconds=60, sources=[source])
        )
    )
    return source


STORES = []


def memory_store():
    """In-memory options store, closed when the module's tests finish."""
    STORES.append(OptionsStore(":memory:"))
    return STORES[-1]


def tearDownModule():
    while STORES:
        STORES.pop().close()


def run(root, gateway, store=None, source=None, at=NOW):
    store = store or memory_store()
    source = source or configure(root)
    return collect(
        gateway,
        store,
        {"collection": {"future_generic_ticks": "588"}},
        source,
        root,
        clock=lambda: at,
    ), store


class RankingAndRollTests(unittest.TestCase):
    def test_expiry_moment_uses_ibkr_time_zone(self):
        clx6 = listing("CL")[0]
        self.assertEqual(
            expiry_moment(clx6), datetime(2026, 10, 20, 18, 30, tzinfo=timezone.utc)
        )  # 14:30 New York
        no_time = FutureContract(
            **{**clx6.__dict__, "last_trade_time": "", "details": {}}
        )
        self.assertEqual(
            expiry_moment(no_time), datetime(2026, 10, 21, 4, 0, tzinfo=timezone.utc)
        )

    def test_ranking_by_delivery_month_with_limit_and_trading_class(self):
        futures = list(reversed(listing("CL"))) + [
            FutureContract(
                **{**listing("MCL")[0].__dict__, "symbol": "CL", "details": {}}
            )
        ]
        chosen = select(futures, SPECS["CL"], NOW)
        self.assertEqual([f.local_symbol for f in chosen][:3], ["CLX6", "CLZ6", "CLF7"])
        self.assertEqual(len(chosen), 12)
        self.assertTrue(all(f.trading_class == "CL" for f in chosen))

    def test_roll_happens_at_the_last_trade_moment_not_the_date(self):
        futures = listing("CL")
        before = datetime(2026, 10, 20, 18, 29, tzinfo=timezone.utc)
        after = datetime(2026, 10, 20, 18, 31, tzinfo=timezone.utc)
        self.assertEqual(select(futures, SPECS["CL"], before)[0].local_symbol, "CLX6")
        self.assertEqual(select(futures, SPECS["CL"], after)[0].local_symbol, "CLZ6")
        self.assertEqual(len(select(futures, SPECS["CL"], after)), 12)

    def test_roll_uses_last_trade_date_not_real_expiration(self):
        from dataclasses import replace

        # IBKR BZZ6: lastTradeDateOrContractMonth 20261030, realExpirationDate 20261102.
        futures = [
            replace(
                f,
                real_expiration_date=f"{f.last_trade_date[:6]}{int(f.last_trade_date[6:]) + 3:02d}",
            )
            if i == 0
            else f
            for i, f in enumerate(sorted(listing("BZ"), key=lambda f: f.contract_month))
        ]
        front = futures[0]
        self.assertEqual(
            ibkr_futures.identity(front, "BZ")["expiration_date"],
            f"{front.last_trade_date[:4]}-{front.last_trade_date[4:6]}-{front.last_trade_date[6:]}",
        )
        after = expiry_moment(front) + timedelta(hours=1)
        self.assertLess(
            after.date().isoformat().replace("-", ""), front.real_expiration_date
        )
        self.assertNotIn(front, select(futures, SPECS["BZ"], after))
        self.assertEqual(
            select(futures, SPECS["BZ"], after - timedelta(hours=2))[0], front
        )

    def test_expired_front_keeps_its_unpriced_slot_in_the_prior_session_curve(self):
        # Wednesday 10:00 New York after CLX6 expired Tuesday 14:30: Tuesday's settlement curve
        # must declare CLX6 (unpriced) as front, not promote CLZ6 to CL1.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = memory_store()
            listings = {p: listing(p) for p in SPECS}
            listings["CL"] = [f for f in listings["CL"]]
            day_before = datetime(2026, 10, 20, 14, 0, tzinfo=timezone.utc)
            run(
                root,
                FakeGateway(listings=listings, captured=day_before),
                store,
                at=day_before,
            )
            listings["CL"] = listings["CL"][
                1:
            ]  # IBKR no longer lists the expired contract
            after = datetime(2026, 10, 21, 14, 0, tzinfo=timezone.utc)
            summary, _ = run(
                root, FakeGateway(listings=listings, captured=after), store, at=after
            )
            self.assertEqual(summary["settlement_date"], "2026-10-20")
            settled = next(
                json.loads(p.read_text())["snapshot"]
                for p in (root / "data/clean/pricing/contracts/ibkr").glob("*.json")
                if json.loads(p.read_text())["snapshot"]["trading_date"] == "2026-10-20"
            )
            cl = sorted(
                (r for r in settled["contracts"] if r["product"] == "CL"),
                key=lambda r: r["delivery_month"],
            )
            self.assertEqual((cl[0]["contract_id"], cl[0]["price"]), ("CLX26", None))
            self.assertEqual(settled["front_months"]["CL"], "2026-11")
            self.assertIsNone(spread_values(settled)[0]["value"])
            dashboard = prepare_dashboard(root, after + timedelta(minutes=1))
            history = dashboard["frontHistory"]["CL"]
            self.assertEqual([h["contractId"] for h in history], ["CLX26", "CLX26"])
            live_front = dashboard["latest"]["contracts"][0]
            self.assertEqual(
                (live_front["contract_id"], live_front["rank"]), ("CLZ26", 1)
            )


class CollectionTests(unittest.TestCase):
    def test_canonical_rows_and_all_requested_spreads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary, _ = run(root, FakeGateway())
            self.assertEqual(summary["status"], "ok")
            self.assertEqual(
                summary["written"], 2
            )  # live curve + prior-session settlement
            self.assertEqual(summary["settlement_date"], "2026-10-12")
            dashboard = prepare_dashboard(root, NOW + timedelta(seconds=30))
            self.assertEqual(dashboard["status"], "current")
            self.assertIsNone(dashboard["limitation"])
            front = dashboard["latest"]["contracts"][0]
            for key in (
                "product",
                "contract_id",
                "local_symbol",
                "expiration_date",
                "rank",
                "price_at",
                "bid",
                "ask",
                "mid",
                "last",
                "close",
                "volume",
                "open_interest",
                "origin",
            ):
                self.assertIn(key, front)
            self.assertEqual(
                (
                    front["product"],
                    front["contract_id"],
                    front["local_symbol"],
                    front["rank"],
                ),
                ("CL", "CLX26", "CLX6", 1),
            )
            self.assertAlmostEqual(front["price"], 80.0)
            self.assertEqual(front["price_source"], "mid")
            spreads = {s["id"]: s for s in dashboard["spreads"]}
            for key, value in {
                "cl1_cl2": 0.5,
                "cl1_cl3": 1,
                "cl1_cl4": 1.5,
                "cl1_cl6": 2.5,
                "cl1_cl12": 5.5,
                "ho1_ho2": 0.01,
                "rb1_rb2": 0.02,
                "bz1_bz2": 0.4,
                "ho1_crack": 2.5 * 42 - 80,
                "rb1_crack": 2.2 * 42 - 80,
            }.items():
                self.assertAlmostEqual(spreads[key]["value"], value, msg=key)
            self.assertEqual(spreads["cl1_cl2"]["regime"], "backwardation")
            # November BZ expired in September: BZ1 is December, and Brent-WTI uses CL December.
            self.assertEqual(
                [leg["contractId"] for leg in spreads["bz_wti"]["legs"]],
                ["BZZ26", "CLZ26"],
            )
            self.assertAlmostEqual(spreads["bz_wti"]["value"], 83.6 - 79.5)
            # Day-over-day change against the prior settlement curve (prices 1.00 higher today).
            self.assertAlmostEqual(
                dashboard["curves"][0]["changes"]["1D"]["values"][0]["value"], 1
            )
            self.assertEqual(
                dashboard["curves"][0]["changes"]["1D"]["baselineDate"], "2026-10-12"
            )
            five_day = dashboard["curves"][0]["changes"]["5D"]
            self.assertEqual(five_day["baselineDate"], "2026-10-06")
            self.assertIsNone(five_day["values"][0]["value"])
            self.assertAlmostEqual(spreads["cl1_cl2"]["changes"]["1D"]["value"], 0)

    def test_curve_analytics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, FakeGateway())
            curve = prepare_dashboard(root, NOW)["curves"][0]
            self.assertEqual(curve["shape"], "backwardation")
            self.assertTrue(curve["complete12"])
            self.assertEqual(len(curve["adjacent"]), 11)
            self.assertAlmostEqual(curve["adjacent"][0]["value"], 0.5)
            self.assertAlmostEqual(curve["slope"], -0.5)
            self.assertAlmostEqual(curve["curvature"], 0, places=6)
            self.assertAlmostEqual(curve["butterfly"], 0)
            days = (datetime(2026, 11, 20) - datetime(2026, 10, 20)).days
            self.assertAlmostEqual(curve["rollYield"], (80 / 79.5 - 1) * 365 / days)

    def test_missing_bz_entitlement_does_not_break_other_products(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gateway = FakeGateway(
                errors={
                    "BZ": [
                        {
                            "code": 354,
                            "message": "Requested market data is not subscribed",
                        }
                    ]
                }
            )
            summary, _ = run(root, gateway)
            self.assertEqual(summary["status"], "partial")
            self.assertEqual(summary["products"]["BZ"]["status"], "not_entitled")
            self.assertEqual(summary["products"]["CL"]["status"], "ok")
            dashboard = prepare_dashboard(root, NOW)
            spreads = {s["id"]: s for s in dashboard["spreads"]}
            self.assertIsNone(spreads["bz1_bz2"]["value"])
            self.assertAlmostEqual(spreads["cl1_cl2"]["value"], 0.5)
            bz = next(c for c in dashboard["curves"] if c["product"] == "BZ")
            self.assertEqual(bz["availability"]["status"], "not_entitled")
            self.assertTrue(
                all(
                    r["quote_status"] == "not_entitled" and r["price"] is None
                    for r in bz["contracts"]
                )
            )
            settled = [
                s for s in dashboard["snapshots"] if s["price_type"] == "settlement"
            ][0]
            self.assertNotIn("BZ", settled["front_months"])  # absent, never zero
            health = json.loads(
                (root / "state/contract_prices_ibkr_health.json").read_text()
            )
            self.assertEqual(health["products"]["BZ"]["status"], "not_entitled")

    def test_later_degraded_capture_keeps_the_retained_session_settlements(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, FakeGateway())
            later = NOW + timedelta(
                hours=1
            )  # same trading date, same prior session; BZ not entitled this time
            denied = [
                {"code": 354, "message": "Requested market data is not subscribed"}
            ]
            run(root, FakeGateway(errors={"BZ": denied}, captured=later), at=later)
            settled = [
                s
                for s in prepare_dashboard(root, later)["snapshots"]
                if s["price_type"] == "settlement"
            ]
            self.assertEqual(len(settled), 1)
            bz = [r for r in settled[0]["contracts"] if r["product"] == "BZ"]
            self.assertEqual(len(bz), 6)
            self.assertTrue(all(r["price"] is not None for r in bz))
            self.assertIn("BZ", settled[0]["front_months"])

    def test_product_discovery_failure_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary, _ = run(Path(tmp), FakeGateway(fail={"RB"}))
            self.assertEqual(summary["products"]["RB"]["status"], "failed")
            self.assertEqual(summary["products"]["HO"]["status"], "ok")
            self.assertEqual(summary["status"], "partial")

    def test_missing_quote_fields(self):
        gateway = FakeGateway()
        cl = sorted(gateway.listings["CL"], key=lambda f: f.contract_month)
        gateway.quotes[cl[1].con_id] = dict(
            bid=79.4, bidSize=2.0, marketDataType=1
        )  # one-sided: no ask/last/close
        gateway.quotes[cl[2].con_id] = dict(
            bid=79.0, ask=79.02, marketDataType=1
        )  # no sizes/volume/OI/close
        gateway.quotes[cl[3].con_id] = dict(
            bid=-1.0, bidSize=0.0, ask=-1.0, askSize=0.0, close=78.0, marketDataType=1
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, gateway)
            rows = prepare_dashboard(root, NOW)["curves"][0]["contracts"]
            self.assertEqual(
                (rows[1]["price"], rows[1]["quote_status"], rows[1]["ask"]),
                (None, "no_quote", None),
            )
            self.assertAlmostEqual(rows[2]["price"], 79.01)
            self.assertIsNone(rows[2]["volume"])
            self.assertIsNone(rows[2]["open_interest"])
            self.assertEqual(
                (rows[3]["price"], rows[3]["bid"], rows[3]["close"]), (None, None, 78.0)
            )  # IBKR -1 empty quote
            spreads = {
                s["id"]: s
                for s in spread_values(prepare_dashboard(root, NOW)["latest"])
            }
            self.assertEqual(spreads["cl1_cl2"]["reason"], "Missing contract price")
            self.assertAlmostEqual(spreads["cl1_cl3"]["value"], 80 - 79.01)

    def test_quote_quality_classification(self):
        settings = dict(max_relative_spread=0.02)
        self.assertEqual(classify(dict(bid=80, ask=79.9), [], settings)[2], "crossed")
        self.assertEqual(classify(dict(bid=70, ask=90), [], settings)[2], "wide")
        self.assertEqual(
            classify(dict(bid=80, ask=80.02, market_data_type=3), [], settings)[2],
            "delayed",
        )
        self.assertEqual(
            classify(dict(bid=80, ask=80.02, market_data_type=2), [], settings)[2],
            "frozen",
        )
        self.assertEqual(
            classify(dict(last=80), [], settings), (None, None, "no_quote")
        )
        self.assertEqual(
            classify(dict(last=80), [], dict(settings, allow_last_fallback=True)),
            (80, "last", "last_only"),
        )
        price, source, _ = classify(
            dict(bid=-37.65, ask=-37.61), [], settings
        )  # CLK20 settled negative
        self.assertEqual(source, "mid")
        self.assertAlmostEqual(price, -37.63)
        self.assertEqual(
            classify({}, [{"code": 10197}], settings)[2], "competing_session"
        )

    def test_no_prices_writes_nothing_and_reports(self):
        gateway = FakeGateway(
            errors={p: [{"code": 354, "message": "not subscribed"}] for p in SPECS}
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary, _ = run(root, gateway)
            self.assertEqual(summary["status"], "no_quotes")
            self.assertEqual(summary["written"], 0)
            d = prepare_dashboard(root, NOW)
            self.assertIsNone(d["latest"])
            self.assertIn("scripts.sync_options --job futures", d["limitation"])

    def test_gateway_failure_is_reported_not_raised(self):
        class Down(FakeGateway):
            def connect(self):
                raise GatewayError("Cannot connect to TWS/Gateway")

        with tempfile.TemporaryDirectory() as tmp:
            summary, _ = run(Path(tmp), Down())
            self.assertEqual(summary["status"], "failed")
            self.assertIn("Cannot connect", summary["error"])


class FreshnessAndReuseTests(unittest.TestCase):
    def store_with_option_quote(self, con_id, captured_at, **quote):
        store = memory_store()
        store.upsert_futures(
            [f for f in listing("CL") if f.con_id == con_id], "2026-10-13T00:00:00.000Z"
        )
        run_id = store.start_run(
            "CL", "NYMEX", "2026-10-13T14:50:00.000Z", "2026-10-13", {}, "live", 1
        )
        store.insert_underlying_quote(
            run_id,
            con_id,
            captured_at,
            dict(
                dict(bid=80.0, ask=80.02, last=80.01, close=79.0, market_data_type=1),
                **quote,
            ),
            {},
        )
        return store

    def test_fresh_options_underlying_quote_is_reused_not_requested(self):
        front = sorted(listing("CL"), key=lambda f: f.contract_month)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = self.store_with_option_quote(
                front.con_id, "2026-10-13T14:59:50.000Z"
            )
            gateway = FakeGateway()
            summary, _ = run(root, gateway, store)
            self.assertEqual(summary["reused"], 1)
            self.assertNotIn(front.con_id, gateway.requested)
            row = prepare_dashboard(root, NOW)["latest"]["contracts"][0]
            self.assertEqual(
                (row["origin"], row["price_at"]),
                ("ibkr_options_underlying", "2026-10-13T14:59:50.000Z"),
            )
            self.assertAlmostEqual(row["price"], 80.01)

    def test_stale_options_quote_is_requested_again(self):
        front = sorted(listing("CL"), key=lambda f: f.contract_month)[0]
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store_with_option_quote(
                front.con_id, "2026-10-13T14:55:00.000Z"
            )
            gateway = FakeGateway()
            summary, _ = run(Path(tmp), gateway, store)
            self.assertEqual(summary["reused"], 0)
            self.assertIn(front.con_id, gateway.requested)

    def test_reuse_window_is_capped_by_the_spread_tolerance(self):
        wait = dict(timeout_seconds=15)
        self.assertEqual(
            ibkr_futures.reuse_window(dict(reuse_option_quotes_seconds=120), wait, 60),
            45,
        )
        self.assertEqual(
            ibkr_futures.reuse_window(dict(reuse_option_quotes_seconds=20), wait, 60),
            20,
        )
        self.assertEqual(ibkr_futures.reuse_window({}, wait, 60), 45)
        self.assertEqual(ibkr_futures.reuse_window({}, dict(timeout_seconds=90), 60), 0)

    def test_skipped_reuse_reports_the_quote_age(self):
        front = sorted(listing("CL"), key=lambda f: f.contract_month)[0]
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store_with_option_quote(
                front.con_id, "2026-10-13T14:58:00.000Z"
            )
            summary, _ = run(Path(tmp), FakeGateway(), store)
            self.assertEqual(
                summary["reuse_skipped"],
                "Newest options-collector quote was 120 s old (limit 30 s)",
            )
            summary, _ = run(Path(tmp), FakeGateway())
            self.assertEqual(
                summary["reuse_skipped"],
                "No two-sided options-collector quote for these futures",
            )

    def test_one_sided_options_quote_is_not_reused(self):
        front = sorted(listing("CL"), key=lambda f: f.contract_month)[0]
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store_with_option_quote(
                front.con_id, "2026-10-13T14:59:55.000Z", ask=None
            )
            summary, _ = run(Path(tmp), FakeGateway(), store)
            self.assertEqual(summary["reused"], 0)

    def test_live_snapshot_ages_to_stale_and_unsynchronized_legs_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, FakeGateway())
            self.assertEqual(
                prepare_dashboard(root, NOW + timedelta(minutes=4))["status"], "current"
            )
            stale = prepare_dashboard(root, NOW + timedelta(minutes=6))
            self.assertEqual(stale["status"], "stale")
            self.assertIsNotNone(
                stale["spreads"][0]["value"]
            )  # still shown with its timestamp
            latest = stale["latest"]
            latest["contracts"][1]["price_at"] = (
                NOW - timedelta(seconds=61)
            ).isoformat()
            self.assertEqual(
                spread_values(latest)[0]["reason"],
                "Leg timestamps exceed synchronization tolerance",
            )

    def test_ambiguous_close_window_and_unchanged_holiday_closes_are_not_attributed(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            afternoon = datetime(
                2026, 10, 13, 19, 30, tzinfo=timezone.utc
            )  # 15:30 New York
            summary, _ = run(root, FakeGateway(captured=afternoon), at=afternoon)
            self.assertIn("not attributed", summary["settlement_skipped"])
            run(root, FakeGateway())  # retains 2026-10-12
            wednesday = NOW + timedelta(days=1)
            summary, _ = run(
                root, FakeGateway(captured=wednesday), at=wednesday
            )  # same closes again
            self.assertIn("unchanged", summary["settlement_skipped"])

    def test_last_quote_before_the_weekend_close_is_closed_then_stale(self):
        friday = datetime(
            2026, 10, 16, 20, 50, tzinfo=timezone.utc
        )  # 16:50 New York, ten minutes before the close
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = configure(
                root,
                schedule=dict(open_interval_minutes=15, closed_interval_minutes=180),
            )
            run(root, FakeGateway(captured=friday), source=source, at=friday)
            dashboard = prepare_dashboard(root, friday + timedelta(minutes=1))
            self.assertEqual(
                (dashboard["status"], dashboard["latest"]["price_type"]),
                ("current", "live"),
            )
            self.assertEqual(
                dashboard["marketClosed"],
                dict(
                    closedAt="2026-10-16T21:00:00Z",
                    reopensAt="2026-10-18T22:00:00Z",
                    until="2026-10-17T01:05:00Z",
                ),
            )
            self.assertEqual(
                dashboard_freshness(dashboard, friday + timedelta(minutes=40)), "closed"
            )  # 17:30
            self.assertEqual(
                dashboard_freshness(
                    dashboard, datetime(2026, 10, 18, 15, tzinfo=timezone.utc)
                ),
                "stale",
            )  # Sunday
            later = prepare_dashboard(
                root, friday + timedelta(minutes=25)
            )  # prepared after the close, inside the window
            self.assertEqual(later["status"], "closed")
            self.assertEqual(
                {c["coverage"]["state"] for c in later["curves"] if c["contracts"]},
                {"closed"},
            )

    def test_closed_market_keeps_settlement_but_no_live_curve(self):
        friday_evening = datetime(
            2026, 10, 16, 23, 0, tzinfo=timezone.utc
        )  # 19:00 New York, Globex closed
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary, _ = run(
                root, FakeGateway(captured=friday_evening), at=friday_evening
            )
            self.assertEqual(summary["status"], "market_closed")
            self.assertNotIn("live_trading_date", summary)
            self.assertEqual(summary["settlement_date"], "2026-10-16")
            self.assertFalse(
                (root / "data/clean/pricing/contracts/ibkr/intraday").exists()
            )
        self.assertFalse(
            ibkr_futures.globex_open(
                datetime(2026, 10, 13, 21, 30, tzinfo=timezone.utc)
            )
        )  # 17:30 daily break
        self.assertTrue(
            ibkr_futures.globex_open(
                datetime(2026, 10, 18, 22, 30, tzinfo=timezone.utc)
            )
        )  # Sunday 18:30

    def test_sunday_evening_capture_belongs_to_monday(self):
        sunday_evening = datetime(
            2026, 10, 18, 23, 0, tzinfo=timezone.utc
        )  # 19:00 New York
        with tempfile.TemporaryDirectory() as tmp:
            summary, _ = run(
                Path(tmp), FakeGateway(captured=sunday_evening), at=sunday_evening
            )
            self.assertEqual(summary["live_trading_date"], "2026-10-19")
            self.assertEqual(summary["settlement_date"], "2026-10-16")

    def test_reuse_age_is_measured_when_quotes_are_requested(self):
        # Discovery of five roots takes 40 s: a quote 20 s old at start is 60 s old at request.
        front = sorted(listing("CL"), key=lambda f: f.contract_month)[0]
        store = FreshnessAndReuseTests.store_with_option_quote(
            self, front.con_id, "2026-10-13T14:59:40.000Z"
        )
        ticks = iter([NOW] + [NOW + timedelta(seconds=40)] * 10)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            gateway = FakeGateway(captured=NOW + timedelta(seconds=40))
            summary = collect(
                gateway,
                store,
                {"collection": {}},
                configure(root),
                root,
                clock=lambda: next(ticks),
            )
            self.assertEqual(summary["reused"], 0)
            self.assertIn(front.con_id, gateway.requested)


class CalendarTests(unittest.TestCase):
    def test_holidays_match_the_published_cme_schedule(self):
        self.assertEqual(
            sorted(d.isoformat() for d in cme_calendar.holidays(2026)),
            [
                "2026-01-01",
                "2026-01-19",
                "2026-02-16",
                "2026-04-03",
                "2026-05-25",
                "2026-06-19",
                "2026-07-03",
                "2026-09-07",
                "2026-11-26",
                "2026-12-25",
            ],
        )
        self.assertEqual(
            cme_calendar.holiday(date(2027, 12, 24)), "christmas"
        )  # Saturday Christmas -> Friday
        self.assertEqual(cme_calendar.holiday(date(2027, 3, 26)), "good_friday")
        self.assertNotIn(
            date(2027, 12, 31), cme_calendar.holidays(2027)
        )  # Saturday New Year is not observed
        self.assertIsNone(
            cme_calendar.holiday(date(2026, 10, 12))
        )  # Columbus Day trades normally

    def test_previous_session_skips_holidays(self):
        self.assertEqual(
            ibkr_futures.previous_session(date(2026, 1, 20)), date(2026, 1, 16)
        )  # MLK Monday
        self.assertEqual(
            ibkr_futures.previous_session(date(2026, 4, 6)), date(2026, 4, 2)
        )  # Good Friday
        self.assertEqual(
            ibkr_futures.previous_session(date(2026, 11, 27)), date(2026, 11, 25)
        )  # Thanksgiving

    def test_globex_hours_on_holidays(self):
        def ny(*args):
            return datetime(*args, tzinfo=ibkr_futures.NEW_YORK)

        self.assertFalse(
            ibkr_futures.globex_open(ny(2026, 4, 2, 19))
        )  # evening before Good Friday
        self.assertFalse(ibkr_futures.globex_open(ny(2026, 4, 3, 10)))  # Good Friday
        self.assertTrue(
            ibkr_futures.globex_open(ny(2026, 1, 19, 10))
        )  # MLK: abbreviated session
        self.assertFalse(
            ibkr_futures.globex_open(ny(2026, 1, 19, 14))
        )  # halted from 13:30
        self.assertTrue(
            ibkr_futures.globex_open(ny(2026, 1, 19, 18, 30))
        )  # Tuesday's session opens
        self.assertTrue(
            ibkr_futures.globex_open(ny(2026, 1, 18, 18, 30))
        )  # Sunday before MLK

    def test_holiday_quotes_belong_to_the_next_session_and_settlements_skip_the_holiday(
        self,
    ):
        mlk_morning = datetime(
            2026, 1, 19, 15, 0, tzinfo=timezone.utc
        )  # 10:00 New York
        tuesday = datetime(2026, 1, 20, 15, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            summary, _ = run(
                Path(tmp), FakeGateway(captured=mlk_morning), at=mlk_morning
            )
            self.assertEqual(summary["live_trading_date"], "2026-01-20")
            self.assertEqual(summary["settlement_date"], "2026-01-16")
        with tempfile.TemporaryDirectory() as tmp:
            summary, _ = run(Path(tmp), FakeGateway(captured=tuesday), at=tuesday)
            self.assertEqual(
                summary["settlement_date"], "2026-01-16"
            )  # no settlement on MLK Day


class HistoryTests(unittest.TestCase):
    def test_front_history_rv_and_downstream_accessor_use_the_canonical_store(self):
        from backend.markets.pricing.build import prepare

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            futures = sorted(
                listing("CL", first=(2026, 10)), key=lambda f: f.contract_month
            )  # CLV6 expires Sep 20
            sessions = []
            day = datetime(2026, 9, 1)
            while len(sessions) < 25:
                if cme_calendar.is_session(day.date()):
                    sessions.append(day.date())
                day += timedelta(days=1)
            for i, session in enumerate(sessions):
                active = [
                    f
                    for f in futures
                    if f.real_expiration_date >= session.strftime("%Y%m%d")
                ][:3]
                rows = []
                for rank, f in enumerate(active, 1):
                    ident = ibkr_futures.identity(f, "CL")
                    price = 70 + i * 0.3 + rank * 0.1 + (0.2 if i % 2 else 0)
                    rows.append(
                        dict(
                            ident,
                            price=price,
                            price_at=f"{session}T18:30:00.000Z",
                            close=price,
                            quote_status="settlement",
                            origin="ibkr_close",
                        )
                    )
                snapshot = dict(
                    source="ibkr",
                    observed_at=f"{session}T18:30:00.000Z",
                    trading_date=session.isoformat(),
                    price_type="settlement",
                    price_field="settlement",
                    settlement_status="final",
                    delay_seconds=0,
                    front_months={"CL": rows[0]["delivery_month"]},
                    contracts=rows,
                    indicators=[],
                )
                validate_snapshot(snapshot, "ibkr", NOW)
                retain(root, "ibkr", snapshot)
            dashboard = prepare_dashboard(root, NOW)
            history = dashboard["frontHistory"]["CL"]
            self.assertEqual(len(history), 25)
            rolls = [h for h in history if h["roll"]]
            self.assertEqual(
                [(h["date"], h["contractId"]) for h in rolls], [("2026-09-21", "CLX26")]
            )
            self.assertEqual(front_history([], "CL"), [])
            # RV follows the current front contract CLX26 only, including dates it was CL2.
            rv = next(v for v in dashboard["volatility"] if v["id"] == "CL_RV20")
            daily_rows = [
                s for s in dashboard["snapshots"] if s["price_type"] == "settlement"
            ]
            self.assertAlmostEqual(
                rv["value"],
                realized_volatility(
                    daily_rows, "CL", "CLX26", sessions[-1].isoformat()
                ),
            )
            self.assertIsNotNone(rv["value"])
            # Changes target the twentieth scheduled settlement.
            self.assertEqual(
                dashboard["spreads"][0]["changes"]["20D"]["baselineDate"],
                sessions[-21].isoformat(),
            )
            self.assertIsNone(dashboard["spreads"][0]["changes"]["60D"]["value"])
            catalog = prepare(root, {}, as_of=NOW.date())
            entry = next(e for e in catalog["series"] if e["id"] == "contract_cl1")
            self.assertEqual(
                (entry["basis"], entry["archival"], entry["status"]),
                ("listed_contract", False, "current"),
            )
            self.assertEqual(catalog["liveCurves"]["status"], "stale")
            front = settlement_history(root, "CL", rank=1)
            self.assertEqual([r["contract_id"] for r in front][-1], "CLX26")
            self.assertEqual(
                len(settlement_history(root, "CL", contract_id="CLX26")), 25
            )


class HealthTests(unittest.TestCase):
    def test_dashboard_health_reports_the_ibkr_run_not_the_older_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            # The last full pricing sync ran before the IBKR source existed.
            (root / "state/contract_prices_health.json").write_text(
                json.dumps(
                    dict(
                        finishedAt="2026-10-13T09:30:42+00:00",
                        status="unavailable",
                        sources=[],
                    )
                )
            )
            summary, _ = run(root, FakeGateway())
            health = prepare_dashboard(root, NOW)["health"]
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["finishedAt"], summary["finished_at"])
            self.assertEqual(
                [(s["source"], s["status"]) for s in health["sources"]],
                [("ibkr", "ok")],
            )
            self.assertEqual(health["sources"][0]["products"]["BZ"], "ok")


class CliTests(unittest.TestCase):
    def test_sync_options_futures_job_uses_its_own_client_id_and_store(self):
        import io
        from contextlib import redirect_stdout
        from functools import partial
        import scripts.sync_options as sync_options

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root, client_id=63)
            options = json.loads(
                (Path(sync_options.ROOT) / "config/options.json").read_text()
            )
            (root / "config/options.json").write_text(json.dumps(options))
            seen = []

            def factory(settings):
                seen.append(settings["client_id"])
                return FakeGateway()

            output = io.StringIO()
            with (
                redirect_stdout(output),
                patch.object(
                    ibkr_futures, "collect", partial(collect, clock=lambda: NOW)
                ),
            ):
                code = sync_options.main(
                    ["--job", "futures", "--no-prepare"],
                    root=root,
                    gateway_factory=factory,
                )
            self.assertEqual(code, 0, output.getvalue())
            self.assertEqual(seen, [63])
            self.assertIn("IBKR futures curves (ok)", output.getvalue())
            self.assertTrue((root / "data/db/options.duckdb").exists())
            self.assertTrue((root / "data/db/ibkr.duckdb").exists())
            self.assertTrue(
                list(
                    (root / "data/clean/pricing/contracts/ibkr/intraday").glob(
                        "*/*.json"
                    )
                )
            )


class OptionCloseBackfillTests(unittest.TestCase):
    """Prior-session settlements from closes the options collector retained (synthetic fixtures only)."""

    def store_with_closes(self, captures):
        """captures: [(captured_at, {listing index: close})] for CL."""
        store = memory_store()
        futures = sorted(listing("CL"), key=lambda f: f.contract_month)
        store.upsert_futures(futures, "2026-10-12T00:00:00.000Z")
        for captured_at, closes in captures:
            run_id = store.start_run(
                "CL", "NYMEX", captured_at, captured_at[:10], {}, "live", 1
            )
            for index, close in closes.items():
                store.insert_underlying_quote(
                    run_id,
                    futures[index].con_id,
                    captured_at,
                    dict(
                        bid=close + 0.5,
                        ask=close + 0.52,
                        last=close + 0.51,
                        close=close,
                        market_data_type=1,
                    ),
                    {},
                )
        return store, futures

    def backfill(self, root, store, at):
        source = configure(root)
        return ibkr_futures.backfill_option_closes(
            store, source, root, clock=lambda: at
        )

    def test_closes_become_prior_session_settlement_curves(self):
        # Tue 10-13 and Wed 10-14 11:00 New York: closes are the 10-12 and 10-13 settlements.
        store, _ = self.store_with_closes(
            [
                ("2026-10-13T15:00:00.000Z", {0: 80.0, 1: 79.5, 2: 79.1}),
                ("2026-10-14T15:00:00.000Z", {0: 81.0, 1: 80.3, 2: 79.8}),
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            summary = self.backfill(
                root, store, datetime(2026, 10, 14, 16, tzinfo=timezone.utc)
            )
            self.assertEqual(
                (summary["status"], summary["sessions"]),
                ("ok", ["2026-10-12", "2026-10-13"]),
            )
            dashboard = prepare_dashboard(
                root, datetime(2026, 10, 14, 16, tzinfo=timezone.utc)
            )
            self.assertEqual(dashboard["settlementSessions"], 2)
            self.assertFalse(
                list(
                    (root / "data/clean/pricing/contracts/ibkr").glob(
                        "intraday/*/*.json"
                    )
                )
            )
            latest = dashboard["latest"]
            self.assertEqual(
                (latest["price_type"], latest["trading_date"]),
                ("settlement", "2026-10-13"),
            )
            self.assertEqual(
                [r["price"] for r in latest["contracts"]], [81.0, 80.3, 79.8]
            )
            spread = next(s for s in dashboard["spreads"] if s["id"] == "cl1_cl2")
            self.assertAlmostEqual(spread["value"], 0.7)
            self.assertAlmostEqual(spread["changes"]["1D"]["value"], 0.2)
            # Rerun is idempotent.
            self.assertEqual(
                self.backfill(
                    root, store, datetime(2026, 10, 14, 16, tzinfo=timezone.utc)
                )["written"],
                0,
            )

    def test_unquoted_front_stays_an_unpriced_slot(self):
        # The options collector skipped CLX26 (index 0) while it was still trading: CLZ26 must stay M2.
        store, _ = self.store_with_closes(
            [("2026-10-14T15:00:00.000Z", {1: 79.5, 2: 79.1})]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.backfill(root, store, datetime(2026, 10, 14, 16, tzinfo=timezone.utc))
            latest = prepare_dashboard(
                root, datetime(2026, 10, 14, 16, tzinfo=timezone.utc)
            )["latest"]
            self.assertEqual(
                [(r["contract_id"], r["price"]) for r in latest["contracts"]],
                [("CLX26", None), ("CLZ26", 79.5), ("CLF27", 79.1)],
            )
            spread = next(s for s in spread_values(latest) if s["id"] == "cl1_cl2")
            self.assertIsNone(spread["value"])

    def test_watermark_reads_recent_captures_and_full_rereads_everything(self):
        store, futures = self.store_with_closes(
            [("2026-10-14T15:00:00.000Z", {0: 81.0, 1: 80.3})]
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            at = datetime(2026, 10, 23, 16, tzinfo=timezone.utc)
            self.assertEqual(self.backfill(root, store, at)["sessions"], ["2026-10-13"])
            state = json.loads((root / ibkr_futures.BACKFILL_STATE).read_text())
            self.assertEqual(state["newest_capture"], "2026-10-14T15:00:00.000Z")
            # A later capture plus one imported late but older than the lookback window.
            for captured_at, close in (
                ("2026-10-21T15:00:00.000Z", 90.0),
                ("2026-10-06T15:00:00.000Z", 70.0),
            ):
                run_id = store.start_run(
                    "CL", "NYMEX", captured_at, captured_at[:10], {}, "live", 1
                )
                for i in (1, 2):
                    store.insert_underlying_quote(
                        run_id,
                        futures[i].con_id,
                        captured_at,
                        dict(close=close - i, market_data_type=1),
                        {},
                    )
            summary = self.backfill(root, store, at)
            self.assertEqual(summary["since"], "2026-10-11T15:00:00.000Z")
            self.assertEqual(
                (summary["captures"], summary["sessions"]), (2, ["2026-10-20"])
            )  # 10-14 reread idempotently
            source = configure(root)
            full = ibkr_futures.backfill_option_closes(
                store, source, root, clock=lambda: at, full=True
            )
            self.assertEqual(full["sessions"], ["2026-10-05"])
            self.assertEqual(self.backfill(root, store, at)["status"], "not_needed")

    def test_close_captured_after_settlement_is_not_attributed(self):
        store, _ = self.store_with_closes(
            [("2026-10-13T19:30:00.000Z", {0: 80.0, 1: 79.5})]
        )  # 15:30 New York
        with tempfile.TemporaryDirectory() as tmp:
            summary = self.backfill(
                Path(tmp), store, datetime(2026, 10, 14, 16, tzinfo=timezone.utc)
            )
            self.assertEqual(summary["written"], 0)
            self.assertIn(
                "Close captured between settlement and the evening session is not attributed",
                summary["skipped"],
            )


if __name__ == "__main__":
    unittest.main()
