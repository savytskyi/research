"""Verified IBKR daily-bar gap filling of the realized-volatility settlement series."""

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from backend.markets.options.store import OptionsStore
from backend.markets.options.volatility import settlements as sb
from backend.markets.options.volatility.publish import build
from backend.markets.options.volatility.store import VolatilityStore
from backend.markets.options.duck import OneShot  # noqa: E402
from tests.storage_seed import seed_text

NOW = datetime(
    2026, 10, 14, 15, 0, tzinfo=timezone.utc
)  # 11:00 ET: session 2026-10-14 is not settled yet
CONFIG = {"volatility": {"settlement_backfill": {"contracts": 2}}}


class FakeGateway:
    """Basis ETH is off by 5 cents (last trade, not settlement); RTH matches the settlements."""

    def __init__(self, prices, offset=0.05):
        self.prices, self.offset, self.requests, self.closed = prices, offset, [], False

    def qualify(self, exchanges):
        return list(exchanges)

    def daily_bars(self, con_id, duration, what_to_show, use_rth):
        self.requests.append((con_id, use_rth))
        shift = 0 if use_rth else self.offset
        days = self.prices[con_id]
        return [dict(date=d, close=round(p + shift, 2)) for d, p in days] + [
            dict(date="2026-10-14", close=1.0)
        ]

    def close(self):
        self.closed = True


def price_path(days, start):
    return [
        (d, round(start * (1 + 0.01 * ((i % 3) - 1)), 2)) for i, d in enumerate(days)
    ]


class PureTests(unittest.TestCase):
    def test_sessions_back_skips_weekends_and_holidays(self):
        self.assertEqual(
            sb.sessions_back("2026-10-13", 3),
            ["2026-10-09", "2026-10-12", "2026-10-13"],
        )
        self.assertEqual(
            sb.sessions_back("2026-11-28", 1), ["2026-11-27"]
        )  # Saturday -> Friday
        self.assertNotIn(
            "2026-11-26", sb.sessions_back("2026-11-27", 3)
        )  # Thanksgiving

    def test_usable_bars_drop_unsettled_non_session_and_bad_closes(self):
        bars = [
            dict(date="2026-10-09", close=90.0),
            dict(date="2026-10-10", close=91.0),
            dict(date="2026-10-12", close=0.0),
            dict(date="2026-10-13", close=None),
            dict(date="2026-10-14", close=92.0),
        ]
        self.assertEqual(
            sb.usable_bars(bars, "2026-10-13"), {"2026-10-09": 90.0, "2026-10-12": 0.0}
        )

    def test_verify_needs_every_overlap_to_match(self):
        canonical = {
            "CLZ6": [("2026-10-09", 90.0), ("2026-10-12", 91.0)],
            "CLF7": [("2026-10-12", 89.0)],
        }
        exact = {
            "CLZ6": {"2026-10-09": 90.0, "2026-10-12": 91.004, "2026-10-08": 88.0},
            "CLF7": {"2026-10-12": 89.0},
        }
        self.assertEqual(sb.verify(exact, canonical, 0.005, 3)["status"], "verified")
        self.assertEqual(
            sb.verify(exact, canonical, 0.005, 4)["status"], "insufficient_overlap"
        )
        off = dict(exact, CLF7={"2026-10-12": 89.02})
        result = sb.verify(off, canonical, 0.005, 1)
        self.assertEqual(
            (result["status"], result["mismatches"][0]["contract"]),
            ("mismatch", "CLF7"),
        )
        self.assertAlmostEqual(result["maxDifference"], 0.02)

    def test_merge_keeps_canonical_and_fills_only_missing_sessions(self):
        series, used = sb.merge(
            {"CLZ6": [("2026-10-09", 90.0), ("2026-10-13", 92.0)]},
            {
                "CLZ6": {"2026-10-12": 91.0, "2026-10-13": 99.0},
                "CLF7": {"2026-10-12": 89.0},
            },
        )
        self.assertEqual(
            series["CLZ6"],
            [("2026-10-09", 90.0), ("2026-10-12", 91.0), ("2026-10-13", 92.0)],
        )
        self.assertEqual(used, {"CLZ6": {"2026-10-12"}, "CLF7": {"2026-10-12"}})


class JobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "options.sqlite3")
        with OneShot(self.store):
            for con_id, symbol, expiry in (
                (1, "CLZ6", "20261120"),
                (2, "CLF7", "20261221"),
            ):
                OneShot(self.store).execute(
                    "INSERT INTO futures_contracts(con_id, symbol, local_symbol, exchange, currency, last_trade_date, "
                    "first_seen_at, last_seen_at) VALUES (?, 'CL', ?, 'NYMEX', 'USD', ?, 'x', 'x')",
                    (con_id, symbol, expiry),
                )
        days = sb.sessions_back("2026-10-13", 80)
        self.prices = {1: price_path(days, 90.0), 2: price_path(days, 88.0)}
        # Canonical history: only the last 10 sessions were captured, and 2026-10-07 was missed.
        self.canonical = {
            sym: [(d, p) for d, p in self.prices[cid][-10:] if d != "2026-10-07"]
            for cid, sym in ((1, "CLZ6"), (2, "CLF7"))
        }
        path = self.root / "data/derived/pricing/contract_history.csv"
        lines = [
            "date,product,rank,contract_id,delivery_month,expiration_date,settlement"
        ]
        for sym, rows in self.canonical.items():
            pricing_id = sym[:-1] + "2" + sym[-1]
            lines += [f"{d},CL,1,{pricing_id},2026-12,2026-11-20,{p}" for d, p in rows]
        seed_text(path, "\n".join(lines) + "\n")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_job(self, gateway, now=NOW):
        return sb.run_settlement_backfill(
            lambda: gateway, self.store, CONFIG, self.root, now=now
        )

    def test_fills_gaps_from_the_first_verified_basis_and_never_overrides_canonical(
        self,
    ):
        gateway = FakeGateway(self.prices)
        summary = self.run_job(gateway)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(
            [c["status"] for c in summary["verification"]], ["mismatch", "verified"]
        )
        self.assertEqual(summary["basis"], "TRADES/RTH")
        self.assertTrue(gateway.closed)
        stored = sb.stored(OneShot(self.store), "CL")
        self.assertEqual(
            stored["CLZ6"]["2026-10-07"], dict(self.prices[1])["2026-10-07"]
        )
        self.assertNotIn("2026-10-14", stored["CLZ6"])  # unsettled session
        self.assertFalse(
            set(stored["CLZ6"]) & {d for d, _ in self.canonical["CLZ6"]}
        )  # canonical days not copied
        self.assertEqual(summary["written"], 2 * (80 - 9))
        # Covered now: the next run does not contact IBKR.
        again = FakeGateway(self.prices)
        self.assertEqual(self.run_job(again)["status"], "not_needed")
        self.assertEqual(again.requests, [])

    def test_unverified_bars_store_nothing_and_retry_is_rate_limited(self):
        gateway = FakeGateway(self.prices)
        gateway.daily_bars = lambda con_id, duration, what, rth: [
            dict(date=d, close=p + 0.05) for d, p in self.prices[con_id]
        ]
        summary = self.run_job(gateway)
        self.assertEqual(summary["status"], "unverified")
        self.assertEqual(sb.stored(OneShot(self.store), "CL"), {})
        self.assertEqual(self.run_job(FakeGateway(self.prices))["status"], "not_due")
        later = datetime(2026, 10, 15, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(
            self.run_job(FakeGateway(self.prices), now=later)["status"], "ok"
        )

    def test_gateway_failure_is_recorded(self):
        gateway = FakeGateway(self.prices)
        gateway.daily_bars = lambda *a: (_ for _ in ()).throw(
            RuntimeError("HMDS farm down")
        )
        with self.assertLogs("options.volatility", "ERROR"):
            summary = self.run_job(gateway)
        self.assertEqual(summary["status"], "failed")
        self.assertIn("HMDS farm down", summary["error"])
        self.assertEqual(
            sb.latest_status(OneShot(self.store), "CL")["status"], "failed"
        )

    def test_backfilled_settlements_make_rv_available_and_are_counted(self):
        vstore = VolatilityStore(self.store)
        run_id = vstore.start_run("CL", None, "vix-style-1", {})
        point = dict(
            tenor_rank=1,
            future_con_id=1,
            future_local_symbol="CLZ6",
            future_expiry="20261120",
            option_trading_class="LO",
            option_expiry="20261117",
            expires_at="x",
            as_of="2026-10-14T15:00:00.000Z",
            time_to_expiry_years=34 / 365,
            dte=34,
            future_price=90.0,
            future_price_source="midpoint",
            growth_factor=1.0,
            implied_volatility=40.0,
            atm_volatility=38.0,
            status="ok",
            quality="good",
            flags=[],
            diagnostics={},
        )
        vstore.save(run_id, [point], [])
        vstore.finish_run(
            run_id, "ok", as_of="2026-10-14T15:00:00.000Z", trading_date="2026-10-14"
        )
        settings = {"publish": {"history_days": 365, "intraday_days": 3}}
        rv20 = build(vstore, "CL", settings, root=self.root)["metrics"]["overview"][
            "realized"
        ]["rv20"]
        self.assertEqual(
            (rv20["status"], rv20["value"]), ("insufficient_history", None)
        )  # canonical only
        self.run_job(FakeGateway(self.prices))
        metrics = build(vstore, "CL", settings, root=self.root)["metrics"]
        rv20 = metrics["overview"]["realized"]["rv20"]
        self.assertEqual(rv20["status"], "ok")
        self.assertEqual(
            rv20["backfilled"], 21 - 9
        )  # 21 settlements, 9 canonical (10 minus the missed day)
        self.assertEqual(metrics["settlements"]["backfill"]["status"], "ok")
        self.assertEqual(
            metrics["settlements"]["backfill"]["verification"]["basis"], "TRADES/RTH"
        )


if __name__ == "__main__":
    unittest.main()
