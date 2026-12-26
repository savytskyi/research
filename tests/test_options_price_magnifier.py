"""IBKR priceMagnifier: CBOT grain options are quoted in US cents/bu but IBKR's Greeks are per USD/bu.

IBKR lists ZC, ZW and ZS with multiplier 5000 (bushels) and priceMagnifier 100. Strikes, bid/ask and the
underlying price are in cents; IBKR's option computation (gamma, vega, theta, model prices) is in USD/bu.
The figures below are the stored ZC observation of 2026-12-10 (Dec-24 452 put): F = 452.375 cents,
IBKR gamma 3.19 per +1 USD/bu, OI 1810. Every expected value is worked out in USD units, independently of
the quote-unit path the code takes:
    gross = |Γ_usd| · OI · 5000 bu · (F / 100)² · 0.01
Before the fix the USD measures multiplied the per-USD gamma by F² in cents: 10,000x too large.
"""

import json
import unittest

from backend.markets.options.analytics import AnalyticsSettings, OptionsAnalytics
from backend.markets.options.analytics import black76
from backend.markets.options.analytics import formulas as f
from backend.markets.options.analytics import gamma as g
from backend.markets.options.analytics import gamma_store, oi_changes, queries
from backend.markets.options.analytics.session import Session
from backend.markets.options.store import OptionsStore
from backend.markets.options.portfolio import latest_option_snapshots

GAMMA_USD, OI, F_CENTS, DELTA = 3.19, 1810.0, 452.375, -0.478
F_USD = F_CENTS / 100
GROSS_USD = GAMMA_USD * OI * 5000 * F_USD**2 * 0.01  # ≈ 5.9 million USD per 1% move
DELTA_NOTIONAL_USD = DELTA * OI * 5000 * F_USD  # ≈ -19.6 million USD


class MagnifierRuleTests(unittest.TestCase):
    def test_magnifier_comes_from_ibkr_details_then_known_spec(self):
        self.assertEqual(f.price_magnifier({"priceMagnifier": 100}, "ZC"), 100)
        self.assertEqual(f.price_magnifier({"priceMagnifier": 1}, "ZC"), 1)  # IBKR wins
        self.assertEqual(f.price_magnifier({}, "ZS"), 100)
        self.assertEqual(f.price_magnifier(None, "ZW"), 100)
        self.assertEqual(f.price_magnifier({}, "CL"), 1)

    def test_point_value_is_usd_per_quoted_unit(self):
        self.assertEqual(
            f.point_value(5000, 100), 50
        )  # CME: 1 cent/bu = $50 per contract
        self.assertEqual(f.point_value(1000, 1), 1000)  # CL: $1/bbl = $1000
        self.assertIsNone(f.point_value(None, 1))
        self.assertIsNone(f.point_value(5000, None))
        self.assertEqual(f.row_point_value(dict(multiplier=1000)), 1000)

    def test_quote_unit_greeks(self):
        self.assertAlmostEqual(f.quote_unit_greek(3.19, "gamma", 100), 0.0319)
        self.assertEqual(f.quote_unit_greek(-0.48, "delta", 100), -0.48)
        self.assertAlmostEqual(f.quote_unit_greek(0.0035, "vega", 100), 0.35)
        self.assertAlmostEqual(f.quote_unit_greek(-0.0018, "theta", 100), -0.18)
        self.assertIsNone(f.quote_unit_greek(None, "gamma", 100))

    def test_quote_unit_gamma_is_black76_gamma_in_cents(self):
        # Black-76 in USD/bu (IBKR's unit) and in cents/bu (strikes and F) differ exactly by the magnifier.
        args = (0.0383, 0.1367)
        usd = float(black76.gamma_array(F_USD, 4.52, *args))
        cents = float(black76.gamma_array(F_CENTS, 452.0, *args))
        self.assertAlmostEqual(f.quote_unit_greek(usd, "gamma", 100), cents, places=12)
        self.assertAlmostEqual(
            usd, 3.3, delta=0.15
        )  # IBKR reported 3.19 for this option

    def test_measure_of_a_grain_row_is_in_usd(self):
        row = g.measure(
            dict(
                gamma=f.quote_unit_greek(GAMMA_USD, "gamma", 100),
                delta=DELTA,
                open_interest=OI,
                multiplier=5000.0,
                price_magnifier=100.0,
                future_price=F_CENTS,
                strike=452.0,
                right="P",
            )
        )
        self.assertAlmostEqual(row["gross_gamma_exposure"], GROSS_USD, places=4)
        self.assertAlmostEqual(row["gamma_notional_1pct"], GROSS_USD, places=4)
        self.assertAlmostEqual(row["signed_gex_proxy"], -GROSS_USD, places=4)
        self.assertAlmostEqual(row["delta_notional"], DELTA_NOTIONAL_USD, places=4)
        self.assertAlmostEqual(
            row["delta_notional_change_1usd"], GAMMA_USD / 100 * OI * 50 * F_CENTS
        )  # USD of delta notional per +1 cent
        self.assertAlmostEqual(
            row["delta_change_1usd_bbl"], GAMMA_USD / 100 * OI * 5000
        )  # bushels of delta per +1 cent
        self.assertAlmostEqual(row["moneyness"], 452.0 / F_CENTS)

    def test_unmagnified_rows_are_unchanged(self):
        row = dict(
            gamma=0.05,
            delta=0.5,
            open_interest=200.0,
            multiplier=1000.0,
            future_price=80.0,
        )
        self.assertEqual(
            g.measure(row)["gross_gamma_exposure"],
            g.measure(dict(row, price_magnifier=1.0))["gross_gamma_exposure"],
        )
        self.assertAlmostEqual(g.measure(row)["gross_gamma_exposure"], 640_000.0)

    def test_oi_change_usd_scale(self):
        row = dict(multiplier=5000.0, price_magnifier=100.0, future_price=F_CENTS)
        self.assertAlmostEqual(
            oi_changes.scale(row, "usd_1pct"), 5000 * F_USD**2 * 0.01 * 100
        )  # per unit of the quote-unit |Γ|·OI (Γ per cent = Γ_usd / 100)
        self.assertEqual(
            oi_changes.scale(dict(row, future_multiplier=5000.0), "futures_1usd"), 1.0
        )


class GrainChain:
    """One ZC future with a Dec-24 452 call/put, stored as IBKR delivers them (in a temporary DuckDB)."""

    FUTURE = 7001

    def __init__(self, contract_details):
        self.db = Session(OptionsStore(":memory:"))
        with self.db:
            self.db.execute(
                "INSERT INTO futures_contracts(con_id,symbol,local_symbol,exchange,currency,last_trade_date,"
                "multiplier,trading_class,details,first_seen_at,last_seen_at) "
                "VALUES (?,'ZC','ZCH7','CBOT','USD','20270312',5000,'ZC',?,'t','t')",
                (self.FUTURE, json.dumps({"priceMagnifier": 100})),
            )
            self.expiry_id = self.db.execute(
                "INSERT INTO option_expiries(underlying_con_id,trading_class,expiry,exchange,multiplier,"
                "first_seen_at,last_seen_at) VALUES (?,'OZC','20261224','CBOT',5000,'t','t') RETURNING id",
                (self.FUTURE,),
            ).fetchone()[0]
            self.contracts = {
                right: self.db.execute(
                    "INSERT INTO option_contracts(con_id,underlying_con_id,expiry_id,symbol,local_symbol,"
                    'trading_class,exchange,currency,expiry,strike,"right",multiplier,details,first_seen_at,'
                    "last_seen_at) VALUES (?,?,?,'ZC',?,'OZC','CBOT','USD','20261224',452.0,?,5000,?,'t','t') "
                    "RETURNING id",
                    (
                        8000 + i,
                        self.FUTURE,
                        self.expiry_id,
                        f"OZCF7 {right}452",
                        right,
                        json.dumps(contract_details),
                    ),
                ).fetchone()[0]
                for i, right in enumerate("CP")
            }
            at = "2026-12-10T17:03:12.000Z"
            self.run_id = self.db.execute(
                "INSERT INTO option_snapshot_runs(symbol,exchange,started_at,finished_at,trading_date,status,"
                "config) VALUES ('ZC','CBOT',?,?,'2026-12-10','ok','{\"spec\": {}}') RETURNING id",
                (at, at),
            ).fetchone()[0]
            for right, contract in self.contracts.items():
                self.db.execute(
                    "INSERT INTO option_observations(run_id,option_contract_id,captured_at,trading_date,"
                    "underlying_con_id,underlying_price,status,open_interest,model_gamma,model_delta,model_iv,"
                    "model_vega,model_theta,model_und_price,bid,ask) "
                    "VALUES (?,?,?,'2026-12-10',?,?,'partial',?,?,?,0.1367,0.0035,-0.0018,4.5225,4.625,5.0)",
                    (
                        self.run_id,
                        contract,
                        at,
                        self.FUTURE,
                        F_CENTS,
                        OI,
                        GAMMA_USD,
                        DELTA if right == "P" else 1 + DELTA,
                    ),
                )

    def close(self):
        self.db.close()


class GrainStorageTests(unittest.TestCase):
    """Every SQL seam reads IBKR's per-USD Greeks into the quote unit and values USD with the point value."""

    details = {"priceMagnifier": 100}

    def setUp(self):
        self.chain = GrainChain(self.details)
        self.addCleanup(self.chain.close)
        self.analytics = OptionsAnalytics(self.chain.db, AnalyticsSettings())

    def test_portfolio_snapshot_model_mark_is_in_quoted_cents(self):
        contract = self.chain.contracts["P"]
        with self.chain.db:
            self.chain.db.execute(
                "UPDATE option_observations SET bid = NULL, ask = NULL, model_opt_price = 0.0525 "
                "WHERE option_contract_id = ?",
                (contract,),
            )
        mark = latest_option_snapshots(self.chain.db, [contract])[contract]
        self.assertEqual(mark["price_source"], "model")
        self.assertAlmostEqual(mark["price"], 5.25)
        self.assertAlmostEqual(mark["underlying_price"], F_CENTS)

    def test_gamma_snapshot_totals_are_usd(self):
        snapshot = self.analytics.gamma_profile("ZC", scope="any")
        self.assertEqual(snapshot["status"], "ok")
        total = snapshot["total"]
        self.assertAlmostEqual(total["gross_gamma_exposure"], 2 * GROSS_USD, places=3)
        self.assertAlmostEqual(
            total["put_delta_notional"], DELTA_NOTIONAL_USD, places=3
        )
        self.assertAlmostEqual(total["gamma_oi"], 2 * GAMMA_USD / 100 * OI)

    def test_snapshot_rows_carry_quote_unit_gamma(self):
        self.analytics.gamma_profile(
            "ZC", scope="any"
        )  # refreshes the snapshot catalog
        rows = gamma_store.snapshot_rows(self.chain.db, self.chain.run_id, "ZC")
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(row["price_magnifier"], 100)
            self.assertAlmostEqual(row["gamma"], GAMMA_USD / 100)
            self.assertEqual(row["multiplier"], 5000)

    def test_chain_and_strike_queries(self):
        self.analytics.gamma_profile("ZC", scope="any")
        pair = [(self.chain.expiry_id, self.chain.run_id)]
        strike = queries.strike_rows(self.chain.db, pair)[0]
        self.assertAlmostEqual(strike["gross_gamma_exposure"], 2 * GROSS_USD, places=3)
        self.assertAlmostEqual(strike["put_signed_gex_proxy"], -GROSS_USD, places=3)
        self.assertAlmostEqual(strike["put_gamma"], GAMMA_USD / 100)
        totals = queries.expiry_totals(self.chain.db, pair)[0]
        self.assertAlmostEqual(totals["gross_gamma_exposure"], 2 * GROSS_USD, places=3)
        rows = queries.chain_rows(
            self.chain.db, self.chain.expiry_id, self.chain.run_id, {}, []
        )
        put = next(r for r in rows if r["right"] == "P")
        self.assertAlmostEqual(put["gross_gamma_exposure"], GROSS_USD, places=3)
        self.assertAlmostEqual(put["vega"], 0.35)  # cents per vol point, like bid/ask
        self.assertAlmostEqual(put["theta"], -0.18)
        self.assertEqual(put["bid"], 4.625)

    def test_futures_point_values(self):
        self.assertEqual(
            gamma_store.point_values(self.chain.db, "ZC"), {GrainChain.FUTURE: 50}
        )


class GrainStorageWithoutDetailsTests(GrainStorageTests):
    """Rows stored without IBKR details fall back to the known CBOT magnifier, never to 1."""

    details = {}


if __name__ == "__main__":
    unittest.main()
