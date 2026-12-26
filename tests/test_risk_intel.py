"""Positioning, Volatility & Portfolio Risk: repricing, unit normalization, scenarios, positioning, rules, read-only API.

Offline: options/ibkr storage databases (DuckDB) in a temporary root with synthetic IBKR contracts and snapshots, and
synthetic CFTC files in temporary directories. Nothing here reads or writes dashboard data.
"""

from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import tempfile
import unittest
from zoneinfo import ZoneInfo

import duckdb

import backend.storage as storage
from backend.markets.options.expiration import futures_last_trade
from backend.markets.options import portfolio
from backend.markets.options.analytics import black76
from backend.markets.options.models import FutureContract, OptionContract
from backend.markets.options.rates import FixedRate
from backend.storage.locks import try_flock
from backend.markets.options.volatility.calculator import black76_price
from backend.analytics.risk_intel import (
    api,
    book as book_mod,
    intelligence,
    positioning,
    pricing,
    readonly,
    scenarios,
)

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/risk_intel.json").read_text())
OPTIONS_CFG = json.loads((ROOT / "config/options.json").read_text())
NOW = datetime(2026, 10, 26, 15, 0, tzinfo=timezone.utc)  # Monday 11:00 New York
SEEN = "2026-10-23T14:00:00.000Z"
CAPTURED = "2026-10-26T14:30:00.000Z"
CLZ, MCLZ, CLV = 101, 201, 100
F = 100.0
VOL = 0.40
RATE = 0.04


def fut(con_id, symbol, local, month, expiry, mult):
    return FutureContract(
        con_id=con_id,
        symbol=symbol,
        local_symbol=local,
        exchange="NYMEX",
        currency="USD",
        contract_month=month,
        last_trade_date=expiry,
        multiplier=mult,
        trading_class=symbol,
        real_expiration_date=expiry,
    )


def opt(con_id, under, symbol, cls, expiry, strike, right, mult):
    return OptionContract(
        con_id=con_id,
        underlying_con_id=under,
        symbol=symbol,
        local_symbol=f"{cls} {right}{strike:g}",
        trading_class=cls,
        exchange="NYMEX",
        currency="USD",
        expiry=expiry,
        strike=strike,
        right=right,
        multiplier=mult,
    )


OPTIONS = {
    1001: opt(1001, CLZ, "CL", "LO", "20261117", 110.0, "C", 1000.0),
    1002: opt(1002, CLZ, "CL", "LO", "20261117", 90.0, "P", 1000.0),
    1003: opt(1003, CLZ, "CL", "LO", "20261117", 100.0, "C", 1000.0),
    1004: opt(
        1004, CLZ, "CL", "LO", "20261117", 120.0, "C", 1000.0
    ),  # stored without any quote or IV
    1005: opt(
        1005, CLZ, "CL", "WL4", "20261028", 101.0, "C", 1000.0
    ),  # weekly, expires in 2 days, near the money
    2001: opt(2001, MCLZ, "MCL", "MCO", "20261117", 110.0, "C", 100.0),
    9001: opt(9001, CLV, "CL", "LO", "20260916", 80.0, "P", 1000.0),  # expired
}


def lo_expiry(yyyymmdd):
    return futures_last_trade("CL", "LO", yyyymmdd).astimezone(timezone.utc)


EXPIRY = lo_expiry("20261117")


def years_at(captured, yyyymmdd):
    at = datetime.fromisoformat(captured.replace("Z", "+00:00"))
    return pricing.years_between(at, lo_expiry(yyyymmdd))


def fair(c, captured=CAPTURED, vol=VOL, forward=F):
    t = years_at(captured, c.expiry)
    return black76_price(forward, c.strike, t, math.exp(-RATE * t), vol, c.right)


def create_schema(root):
    """The options database of a temporary root, with the storage layer's own schema (storage/schema/options)."""
    with storage.for_root(root).write("options"):
        pass


def insert(con, table, row):
    names = list(row)
    return con.execute(
        f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))}) RETURNING *",
        [row[n] for n in names],
    ).fetchall()[0][0]


class BookCase(unittest.TestCase):
    """Storage databases with CL + MCL futures, quotes and option snapshots whose mids are exact Black-76 prices at
    40% vol, in the storage databases of a temporary root. ``self.db`` is the risk screen's own read-only connection
    (api.open_readonly); fixture changes go through ``add``/``modify`` (a write needs that connection closed)."""

    @classmethod
    def setUpClass(cls):
        # Built once (schema migration dominates the cost); every test gets a fresh copy of the database files.
        cls.template = tempfile.TemporaryDirectory()
        root = Path(cls.template.name)
        create_schema(root)
        st = storage.for_root(
            root, overrides={"handover_checkpoint_bytes": 0}
        )  # release() folds the whole WAL
        futures = [
            fut(CLV, "CL", "CLV6", "202610", "20260922", 1000.0),
            fut(CLZ, "CL", "CLZ6", "202612", "20261120", 1000.0),
            fut(MCLZ, "MCL", "MCLZ6", "202612", "20261120", 100.0),
        ]
        cls.symbols = {f.con_id: f.symbol for f in futures}
        with st.write(
            "options"
        ) as con:  # the options copy of futures_contracts (options/storage_map.py)
            for f in futures:
                insert(
                    con,
                    "futures_contracts",
                    dict(
                        con_id=f.con_id,
                        symbol=f.symbol,
                        local_symbol=f.local_symbol,
                        exchange=f.exchange,
                        currency=f.currency,
                        contract_month=f.contract_month,
                        last_trade_date=f.last_trade_date,
                        real_expiration_date=f.real_expiration_date,
                        multiplier=f.multiplier,
                        trading_class=f.trading_class,
                        first_seen_at=SEEN,
                        last_seen_at=SEEN,
                    ),
                )
        with st.write("options") as con:
            expiries, cls.ids = {}, {}
            for c in OPTIONS.values():
                key = (c.underlying_con_id, c.trading_class, c.expiry)
                if key not in expiries:
                    expiries[key] = insert(
                        con,
                        "option_expiries",
                        dict(
                            underlying_con_id=c.underlying_con_id,
                            trading_class=c.trading_class,
                            expiry=c.expiry,
                            exchange=c.exchange,
                            multiplier=c.multiplier,
                            first_seen_at=SEEN,
                            last_seen_at=SEEN,
                        ),
                    )
                cls.ids[c.con_id] = insert(
                    con,
                    "option_contracts",
                    {
                        "con_id": c.con_id,
                        "underlying_con_id": c.underlying_con_id,
                        "expiry_id": expiries[key],
                        "symbol": c.symbol,
                        "local_symbol": c.local_symbol,
                        "trading_class": c.trading_class,
                        "exchange": c.exchange,
                        "currency": c.currency,
                        "expiry": c.expiry,
                        "strike": c.strike,
                        '"right"': c.right,
                        "multiplier": c.multiplier,
                        "first_seen_at": SEEN,
                        "last_seen_at": SEEN,
                    },
                )
            cls.run_id = insert(
                con,
                "option_snapshot_runs",
                dict(
                    symbol="CL",
                    exchange="NYMEX",
                    started_at=SEEN,
                    trading_date="2026-10-26",
                    status="ok",
                    account_mode="live",
                    market_data_type=1,
                ),
            )
            for con_id in (CLZ, MCLZ):
                insert(
                    con,
                    "option_underlying_quotes",
                    dict(
                        run_id=cls.run_id,
                        future_con_id=con_id,
                        captured_at=CAPTURED,
                        bid=F - 0.01,
                        ask=F + 0.01,
                    ),
                )
            for con_id, c in OPTIONS.items():
                if con_id == 1004:
                    continue
                price = fair(c) if con_id != 9001 else 0.5
                d = (
                    black76.delta(
                        F, c.strike, years_at(CAPTURED, c.expiry), VOL, c.right
                    )
                    if con_id != 9001
                    else -0.5
                )
                g = (
                    black76.gamma(F, c.strike, years_at(CAPTURED, c.expiry), VOL)
                    if con_id != 9001
                    else 0.1
                )
                insert(
                    con,
                    "option_observations",
                    dict(
                        run_id=cls.run_id,
                        option_contract_id=cls.ids[con_id],
                        captured_at=CAPTURED,
                        trading_date="2026-10-26",
                        underlying_con_id=c.underlying_con_id,
                        underlying_price=F,
                        status="complete",
                        attempts=1,
                        raw="{}",
                        bid=price - 0.005,
                        ask=price + 0.005,
                        model_iv=VOL,
                        model_delta=d,
                        model_gamma=g,
                        model_theta=-0.05,
                        model_vega=0.10,
                    ),
                )
        st.release()  # checkpoint: the file alone is then complete (copied per test)
        cls.template_db = st.database("options").path

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        import shutil

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        target = storage.for_root(self.root).database("options").path
        target.parent.mkdir(parents=True)
        shutil.copyfile(self.template_db, target)
        self.db = api.open_readonly(self.root)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def modify(self, sql, params=()):
        """Change the fixture: the read-only connection holds shared locks, so close it, write, reopen."""
        self.db.close()
        with storage.for_root(self.root).write("options") as con:
            con.execute(sql, list(params))
        self.db = api.open_readonly(self.root)

    def add(self, kind, con_id, qty):
        if kind == "FUTURE":
            future, option, symbol = con_id, None, self.symbols[con_id]
        else:
            future, option, symbol = (
                OPTIONS[con_id].underlying_con_id,
                con_id,
                OPTIONS[con_id].symbol,
            )
        self.db.close()
        with storage.for_root(self.root).write("options") as con:
            pid = insert(
                con,
                "portfolio_positions",
                dict(
                    instrument_type=kind,
                    underlying=symbol,
                    future_con_id=future,
                    option_con_id=option,
                    quantity=qty,
                    created_at=SEEN,
                    updated_at=SEEN,
                ),
            )
        self.db = api.open_readonly(self.root)
        return pid

    def book(self, now=NOW):
        evaluated = book_mod.evaluate(self.db, OPTIONS_CFG, CFG, "latest", now)
        return book_mod.reprice(evaluated, OPTIONS_CFG, CFG, now, FixedRate(RATE))

    def position(self, b, position_id):
        return next(p for p in b["positions"] if p["id"] == position_id)


# Pricing ---------------------------------------------------------------------------------------------
class Pricing(unittest.TestCase):
    def test_value_matches_existing_black76(self):
        t = 0.1
        self.assertAlmostEqual(
            pricing.option_value(100, 110, t, 0.4, "C", "premium_paid_upfront", RATE),
            black76_price(100, 110, t, math.exp(-RATE * t), 0.4, "C"),
            places=12,
        )
        self.assertAlmostEqual(
            pricing.option_value(100, 110, t, 0.4, "C", "futures_style_margin", RATE),
            black76_price(100, 110, t, 1.0, 0.4, "C"),
            places=12,
        )

    def test_intrinsic_at_or_after_expiry(self):
        self.assertEqual(pricing.option_value(105, 100, 0.0, 0.4, "C"), 5.0)
        self.assertEqual(pricing.option_value(95, 100, -0.01, 0.4, "C"), 0.0)
        self.assertEqual(pricing.option_value(95, 100, 0.0, None, "P"), 5.0)

    def test_unusable_inputs_are_none_not_zero(self):
        self.assertIsNone(pricing.option_value(100, 100, 0.1, None, "C"))
        self.assertIsNone(pricing.option_value(None, 100, 0.1, 0.4, "C"))
        self.assertIsNone(pricing.option_value(100, 100, 0.1, 0.4, "X"))

    def test_implied_vol_round_trip(self):
        price = pricing.option_value(100, 90, 0.08, 0.55, "P", rate=RATE)
        self.assertAlmostEqual(
            pricing.implied_vol(price, 100, 90, 0.08, "P", rate=RATE), 0.55, places=6
        )

    def test_finite_difference_greeks_match_analytic_and_ibkr_units(self):
        t, k = 22 / 365, 110.0
        g = pricing.model_greeks(100, k, t, 0.4, "C", rate=RATE)
        d = math.exp(-RATE * t)
        self.assertAlmostEqual(
            g["delta"], black76.delta(100, k, t, 0.4, "C", d), places=4
        )
        self.assertAlmostEqual(g["gamma"], black76.gamma(100, k, t, 0.4, d), places=4)
        # vega per ONE vol point and theta per ONE calendar day, USD/bbl (IBKR conventions)
        bumped = (
            pricing.option_value(100, k, t, 0.41, "C", rate=RATE)
            - pricing.option_value(100, k, t, 0.39, "C", rate=RATE)
        ) / 2
        self.assertAlmostEqual(g["vega"], bumped, delta=abs(bumped) * 0.01)
        later = pricing.option_value(
            100, k, t - 1 / 365, 0.4, "C", rate=RATE
        ) - pricing.option_value(100, k, t, 0.4, "C", rate=RATE)
        self.assertAlmostEqual(g["theta"], later, places=10)
        self.assertLess(g["theta"], 0)

    def test_expiry_cutoff_is_new_york_1430(self):
        self.assertEqual(
            lo_expiry("20261117").isoformat(), "2026-11-17T19:30:00+00:00"
        )  # EST
        self.assertEqual(
            lo_expiry("20260915").isoformat(), "2026-09-15T18:30:00+00:00"
        )  # EDT


# Unit normalization -------------------------------------------------------------------------------------
class Normalization(BookCase):
    def test_cl_and_mcl_futures(self):
        cl, mcl = self.add("FUTURE", CLZ, 1), self.add("FUTURE", MCLZ, 3)
        b = self.book()
        self.assertEqual(self.position(b, cl)["model"]["exposure"]["cl_delta"], 1.0)
        self.assertAlmostEqual(
            self.position(b, mcl)["model"]["exposure"]["cl_delta"], 0.3
        )
        self.assertAlmostEqual(
            self.position(b, mcl)["model"]["exposure"]["barrel_delta"], 300.0
        )
        self.assertAlmostEqual(self.position(b, mcl)["cl_per_contract"], 0.1)

    def test_mcl_option_is_one_tenth_of_cl_option(self):
        cl, mcl = self.add("OPTION", 1001, -1), self.add("OPTION", 2001, -1)
        b = self.book()
        ce, me = (
            self.position(b, cl)["model"]["exposure"],
            self.position(b, mcl)["model"]["exposure"],
        )
        for key in ("cl_delta", "cl_gamma", "theta_usd", "vega_usd"):
            self.assertAlmostEqual(me[key], ce[key] / 10.0, places=9, msg=key)
        self.assertLess(ce["cl_delta"], 0)  # short call: negative delta
        self.assertLess(ce["cl_gamma"], 0)  # short option: negative gamma
        self.assertGreater(ce["theta_usd"], 0)
        self.assertLess(ce["vega_usd"], 0)

    def test_model_matches_mid_and_ibkr_delta(self):
        pid = self.add("OPTION", 1001, 2)
        p = self.position(self.book(), pid)
        self.assertEqual(p["model"]["iv_source"], "black76_mid")
        self.assertAlmostEqual(p["model"]["iv"], VOL, places=3)
        self.assertAlmostEqual(
            p["model"]["value"], p["market"]["price"], delta=0.02
        )  # 1 day of decay since capture
        self.assertLess(abs(p["model"]["delta_vs_ibkr"]), 0.01)

    def test_ibkr_totals_are_untouched(self):
        self.add("FUTURE", CLZ, 1)
        self.add("OPTION", 1002, -2)
        b = self.book()
        reference = portfolio.evaluate(self.db, "latest", now=NOW)
        self.assertEqual(b["totals"], reference["totals"])


# Scenarios -----------------------------------------------------------------------------------------------
class Scenarios(BookCase):
    def test_futures_pnl_uses_multiplier_once(self):
        self.add("FUTURE", CLZ, 1)
        self.add("FUTURE", MCLZ, 3)
        b = self.book()
        r = scenarios.run(b, 5, 0, 0)
        self.assertAlmostEqual(r["pnl_usd"], 1 * 5 * 1000 + 3 * 5 * 100)
        self.assertAlmostEqual(r["cl_delta_after"], 1.3)
        self.assertTrue(r["coverage"]["complete"])

    def test_zero_scenario_is_zero(self):
        self.add("OPTION", 1001, -2)
        self.add("OPTION", 1002, -2)
        self.assertAlmostEqual(
            scenarios.run(self.book(), 0, 0, 0)["pnl_usd"], 0.0, places=9
        )

    def test_full_revaluation_not_delta_only(self):
        pid = self.add("OPTION", 1001, -1)  # short 110 call
        b = self.book()
        p = self.position(b, pid)
        up = scenarios.run(b, 10, 0, 0)
        expected = (
            -1
            * (
                pricing.option_value(
                    110, 110, p["model"]["years"], p["model"]["iv"], "C", rate=RATE
                )
                - p["model"]["value"]
            )
            * 1000
        )
        self.assertAlmostEqual(up["pnl_usd"], expected, places=6)
        self.assertLess(
            up["pnl_usd"], up["approximations"]["delta_only"]
        )  # negative gamma: worse than delta-only
        self.assertLess(up["convexity_gap_usd"], 0)
        self.assertLess(
            up["cl_delta_after"], up["cl_delta_before"]
        )  # short call gets shorter as price rises

    def test_short_put_downside_accelerates(self):
        self.add("OPTION", 1002, -1)
        b = self.book()
        five, ten = (
            scenarios.run(b, -5, 0, 0)["pnl_usd"],
            scenarios.run(b, -10, 0, 0)["pnl_usd"],
        )
        self.assertLess(ten, 2 * five)

    def test_vol_and_time_signs_for_short_options(self):
        self.add("OPTION", 1003, -1)
        b = self.book()
        self.assertLess(scenarios.run(b, 0, 10, 0)["pnl_usd"], 0)
        self.assertGreater(scenarios.run(b, 0, -10, 0)["pnl_usd"], 0)
        self.assertGreater(scenarios.run(b, 0, 0, 7)["pnl_usd"], 0)

    def test_option_expiring_inside_horizon_is_intrinsic(self):
        pid = self.add("OPTION", 1005, -1)  # weekly 101C expiring 2026-10-28
        b = self.book()
        r = scenarios.run(b, 5, 0, 7)
        p = self.position(b, pid)
        self.assertAlmostEqual(
            r["pnl_usd"], -1 * (105 - 101 - p["model"]["value"]) * 1000, places=6
        )
        self.assertIn(pid, r["expiring"])

    def test_vol_floor(self):
        self.add("OPTION", 1003, -1)
        r = scenarios.run(self.book(), 0, -60, 0)
        self.assertTrue(r["positions"][0]["vol_floored"])

    def test_unpriced_and_expired_are_excluded_not_estimated(self):
        unpriced, expired = self.add("OPTION", 1004, -1), self.add("OPTION", 9001, -1)
        fut_id = self.add("FUTURE", CLZ, 1)
        b = self.book()
        self.assertFalse(self.position(b, unpriced)["priced"])
        self.assertIn(
            "no two-sided quote", self.position(b, unpriced)["unpriced_reason"]
        )
        self.assertTrue(self.position(b, expired)["expired"])
        r = scenarios.run(b, 10, 0, 0)
        self.assertAlmostEqual(r["pnl_usd"], 10000.0)  # only the future
        self.assertFalse(r["coverage"]["complete"])
        self.assertEqual([e["id"] for e in r["coverage"]["excluded"]], [unpriced])
        self.assertEqual([p["id"] for p in r["positions"]], [fut_id])
        self.assertFalse(b["quality"]["complete"])

    def test_ibkr_iv_fallback_is_labelled(self):
        pid = self.add("OPTION", 1003, -1)
        self.modify(
            "UPDATE option_observations SET bid = NULL, ask = NULL, last = 2.0 WHERE option_contract_id = ?",
            (self.ids[1003],),
        )
        p = self.position(self.book(), pid)
        self.assertEqual(p["model"]["iv_source"], "ibkr_model")
        self.assertAlmostEqual(p["model"]["iv"], VOL)
        self.assertTrue(any("not a two-sided quote" in w for w in p["warnings"]))

    def test_future_without_quote_still_valued_from_price_change(self):
        pid = self.add("FUTURE", MCLZ, 2)
        self.modify(
            "DELETE FROM option_underlying_quotes WHERE future_con_id = ?", (MCLZ,)
        )
        b = self.book()
        self.assertTrue(self.position(b, pid)["priced"])
        self.assertAlmostEqual(scenarios.run(b, -5, 0, 0)["pnl_usd"], -1000.0)

    def test_standard_families_and_grid(self):
        self.add("OPTION", 1001, -1)
        b = self.book()
        std = scenarios.standard(b, CFG)
        self.assertEqual([s["price"] for s in std["price"]], CFG["scenarios"]["price"])
        self.assertEqual(len(std["combined"]), len(CFG["scenarios"]["combined"]))
        m = scenarios.matrix(b, CFG)
        zero = m["cells"][m["vol"].index(0)][m["price"].index(0)]
        self.assertAlmostEqual(zero, 0.0, places=9)
        lad = scenarios.ladder(b, CFG)
        self.assertEqual(lad["points"][0]["shift"], CFG["scenarios"]["ladder"]["min"])


# Staleness --------------------------------------------------------------------------------------------------
class NegativePrices(BookCase):
    """Portfolio P/L and hedge exposures through zero."""

    def test_protective_put_hedge_holds_below_zero(self):
        fid = self.add("FUTURE", CLZ, 1)
        pid = self.add("OPTION", 1002, 1)  # long 90 put on the same CLZ
        b = self.book()
        at_zero = scenarios.run(b, -F)
        deep = scenarios.run(b, -140)  # CLZ at -$40
        rows = {r["id"]: r for r in deep["positions"]}
        self.assertTrue(rows[fid]["price_floored"] and rows[pid]["price_floored"])
        self.assertAlmostEqual(rows[fid]["pnl_usd"], -140 * 1000)
        # Futures variation margin has unit delta and the European put premium has delta -D.
        years = self.position(b, pid)["model"]["years"]
        leak = (1 - math.exp(-RATE * years)) * 40 * 1000
        self.assertAlmostEqual(deep["pnl_usd"], at_zero["pnl_usd"] - leak, places=7)
        self.assertAlmostEqual(
            deep["cl_delta_after"], 1 - math.exp(-RATE * years), places=12
        )
        self.assertEqual(deep["cl_gamma_after"], 0.0)

    def test_already_signed_start_prices_keep_futures_but_exclude_black76(self):
        fid = self.add("FUTURE", CLZ, 1)
        pid = self.add("OPTION", 1002, 1)
        for forward in (-37.63, 0.0):
            with self.subTest(forward=forward):
                self.modify(
                    "UPDATE option_underlying_quotes SET bid = ?, ask = ? WHERE future_con_id = ?",
                    (forward - 0.01, forward + 0.01, CLZ),
                )
                evaluated = portfolio.evaluate(self.db, "latest", now=NOW)
                self.assertAlmostEqual(
                    self.position(evaluated, fid)["values"]["price"], forward
                )
                b = self.book()
                self.assertAlmostEqual(self.position(b, fid)["forward"], forward)
                option = self.position(b, pid)
                self.assertAlmostEqual(option["forward"], forward)
                self.assertIsNone(option["model"])
                self.assertIn("strictly positive", option["unpriced_reason"])
                result = scenarios.run(b, 5)
                self.assertEqual(result["pnl_usd"], 5000)
                self.assertEqual(result["coverage"]["priced"], 1)
                self.assertEqual(result["coverage"]["excluded"][0]["id"], pid)

    def test_short_put_loss_keeps_growing_below_zero(self):
        self.add("OPTION", 1002, -1)
        b = self.book()
        to_zero, to_minus_forty = (scenarios.run(b, d)["pnl_usd"] for d in (-100, -140))
        self.assertLess(to_minus_forty, to_zero - 39_000)

    def test_long_call_loses_no_more_than_its_value(self):
        pid = self.add("OPTION", 1001, 1)
        b = self.book()
        value = self.position(b, pid)["model"]["value"]
        for shock in (-100, -140):
            self.assertAlmostEqual(
                scenarios.run(b, shock)["pnl_usd"], -value * 1000, places=6
            )

    def test_value_is_continuous_across_zero(self):
        self.add("OPTION", 1002, -1)
        b = self.book()
        edge = -F
        above, below = (scenarios.run(b, edge + e)["pnl_usd"] for e in (1e-6, -1e-6))
        self.assertAlmostEqual(above, below, delta=0.01)


class SignedPricePricing(unittest.TestCase):
    def test_bounds_parity_and_delta_through_zero(self):
        strike, years, vol = 1.0, 1.0, 5.0
        for convention, discount in (
            ("premium_paid_upfront", math.exp(-RATE * years)),
            ("futures_style_margin", 1.0),
        ):
            for forward in (-40.0, -0.01, 0.0, 1e-12, 0.005, 0.01, 0.02, 2.0):
                with self.subTest(convention=convention, forward=forward):
                    call, put = (
                        pricing.scenario_greeks(
                            forward, strike, years, vol, right, convention, RATE, 0.05
                        )
                        for right in ("C", "P")
                    )
                    spread = discount * (forward - strike)
                    self.assertGreaterEqual(call["value"], max(spread, 0.0))
                    self.assertGreaterEqual(put["value"], max(-spread, 0.0))
                    self.assertAlmostEqual(
                        call["value"] - put["value"], spread, places=12
                    )
                    if forward <= 0:
                        self.assertEqual(call["value"], 0.0)
                        self.assertEqual(call["delta"] - put["delta"], discount)
                    else:
                        self.assertEqual(
                            call["value"],
                            black76_price(forward, strike, years, discount, vol, "C"),
                        )

    def test_subcent_black_tail_keeps_positive_call_value(self):
        call = pricing.scenario_greeks(
            0.0081, 1.0, 1.0, 0.6, "C", "premium_paid_upfront", RATE, 0.05
        )
        self.assertGreater(call["value"], 0.0)

    def test_expiry_uses_actual_payoff_and_delta_near_strike(self):
        for years in (0.0, -0.1):
            for forward, expected_value, expected_delta in (
                (-40.0, 40.005, -1.0),
                (0.004, 0.001, -1.0),
                (0.005, 0.0, -0.5),
                (0.006, 0.0, 0.0),
            ):
                with self.subTest(years=years, forward=forward):
                    put = pricing.scenario_greeks(
                        forward,
                        0.005,
                        years,
                        None,
                        "P",
                        "premium_paid_upfront",
                        RATE,
                        0.05,
                    )
                    self.assertAlmostEqual(put["value"], expected_value, places=12)
                    self.assertEqual(put["delta"], expected_delta)


class NegativePriceExpiry(unittest.TestCase):
    def test_expired_payoff_and_delta_accept_signed_prices_and_strikes(self):
        for forward in (-37.63, 0.0):
            with self.subTest(forward=forward):
                self.assertIsNone(pricing.model_greeks(forward, 20, 0.1, 0.4, "P"))
                with self.assertRaisesRegex(ValueError, "strictly positive"):
                    black76_price(forward, 20, 0.1, 1.0, 0.4, "P")
                greeks = pricing.model_greeks(forward, -10, 0, None, "P")
                self.assertAlmostEqual(greeks["value"], max(-10 - forward, 0))
                self.assertEqual(greeks["delta"], -1 if forward < -10 else 0)

    def test_put_expiring_in_horizon_is_intrinsic_at_negative_price(self):
        put = dict(
            instrument_type="OPTION",
            quantity=1,
            multiplier=1000.0,
            forward=20.0,
            strike=20.0,
            right="P",
            model=dict(years=1 / 365, iv=0.5, value=0.5),
        )
        r = scenarios.revalue_position(
            put,
            -30,
            0,
            7,
            discounting="premium_paid_upfront",
            rate=RATE,
            floor=0.03,
            bump=0.05,
        )
        self.assertTrue(r["expires_in_horizon"] and r["floored"])
        self.assertAlmostEqual(r["pnl"], (20 - (-10) - 0.5) * 1000, places=6)
        self.assertAlmostEqual(r["delta"], -1000.0, places=6)


class Staleness(BookCase):
    def test_friday_snapshot_on_monday_is_one_session(self):
        self.assertEqual(book_mod.sessions_behind("2026-10-23T14:30:00Z", NOW), 1)
        self.assertEqual(book_mod.sessions_behind("2026-10-21T14:30:00Z", NOW), 3)
        self.assertEqual(
            book_mod.sessions_behind("2026-10-25T22:30:00Z", NOW), 0
        )  # Sunday evening = Monday session

    def test_stale_positions_are_flagged(self):
        pid = self.add("OPTION", 1003, -1)
        b = self.book(now=NOW + timedelta(days=3))
        self.assertTrue(self.position(b, pid)["stale"])
        self.assertEqual(b["quality"]["stale"][0]["id"], pid)


# Positioning --------------------------------------------------------------------------------------------------
COT_HEADER = (
    "source,series,observation_date,release_date,estimated_release_date,market_name,unit,open_interest,"
    "producer_merchant_long,producer_merchant_short,swap_dealer_long,swap_dealer_short,managed_money_long,"
    "managed_money_short,producer_merchant_net,swap_dealer_net,managed_money_net\n"
)


def write_cot(directory, nets, start=date(2023, 1, 3), gap_at=None):
    lines = [COT_HEADER]
    day = start
    for i, net in enumerate(nets):
        if gap_at is not None and i == gap_at:
            day += timedelta(days=7)
        long_ = 200000 + max(net, 0)
        short = long_ - net
        lines.append(
            f"CFTC,cl_nymex,{day.isoformat()},,,WTI,contracts,1500000,1,1,1,1,{long_},{short},0,0,{net}\n"
        )
        day += timedelta(days=7)
    path = Path(directory) / "cot.csv"
    path.write_text("".join(lines))
    return path, day - timedelta(days=7)


class Positioning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "spot.csv").write_text("period,value\n")

    def tearDown(self):
        self.tmp.cleanup()

    def cfg(self, path):
        cfg = json.loads(json.dumps(CFG))
        cfg["positioning"]["dataset"] = str(path)
        cfg["volatility"]["spot_csv"] = str(self.root / "spot.csv")
        return cfg

    def test_percentile_ties_count_half(self):
        self.assertEqual(positioning.percentile([1, 2, 3, 4], 4), 87.5)
        self.assertEqual(positioning.percentile([5, 5, 5, 5], 5), 50.0)
        self.assertEqual(positioning.percentile([1, 2, 2, 2], 2), 62.5)

    def test_extreme_low_net_even_when_net_long(self):
        nets = list(range(100000, 100000 + 160 * 500, 500))[:160] + [
            20000
        ]  # last report far below its range
        path, _ = write_cot(self.root, nets)
        out = positioning.summary(self.root, self.cfg(path))
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["crowding"]["state"], "extended_short")
        self.assertIn("net long", out["crowding"]["text"])
        self.assertEqual(out["changes"]["net"]["w1"], 20000 - nets[-2])

    def test_crowding_words_follow_the_net_sign(self):
        cfg = CFG["positioning"]
        low_long = positioning.crowding(6, None, None, cfg, 21728)
        self.assertEqual(low_long["state"], "extended_short")  # state id unchanged
        self.assertTrue(
            low_long["text"].startswith(
                "Historically low net length: managed-money net (net long +21,728"
            )
        )
        self.assertNotIn("short", low_long["text"].split(":")[0].lower())
        low_short = positioning.crowding(4, None, None, cfg, -5000)
        self.assertEqual(low_short["state"], "extended_short")
        self.assertTrue(
            low_short["text"].startswith(
                "Historically large net short: managed-money net (net short -5,000"
            )
        )
        high_long = positioning.crowding(97, None, None, cfg, 250000)
        self.assertEqual(high_long["state"], "extended_long")
        self.assertTrue(high_long["text"].startswith("Historically high net length:"))
        self.assertEqual(
            positioning.crowding(50, None, None, cfg, 1000)["state"], "neutral"
        )

    def test_weekly_change_null_across_a_missing_report(self):
        path, _ = write_cot(self.root, [1000] * 60 + [2000], gap_at=60)
        out = positioning.summary(self.root, self.cfg(path))
        self.assertIsNone(out["changes"]["net"]["w1"])

    def test_short_history_gives_no_percentile(self):
        path, _ = write_cot(self.root, [1000, 2000, 3000])
        out = positioning.summary(self.root, self.cfg(path))
        self.assertIsNone(out["percentiles"]["net"][0]["value"])
        self.assertEqual(out["crowding"]["state"], "unknown")

    def test_divergence_with_spot(self):
        path, last = write_cot(self.root, [50000] * 60 + [40000])
        prev = last - timedelta(days=7)
        (self.root / "spot.csv").write_text(
            f"period,value\n{prev.isoformat()},80\n{(last - timedelta(days=1)).isoformat()},90\n"
        )
        out = positioning.summary(self.root, self.cfg(path))
        week = out["divergence"]["rows"][0]
        self.assertEqual(week["status"], "price_up_positioning_down")
        self.assertEqual((week["net_change"], week["price_change"]), (-10000, 10))

    def test_missing_file_is_unavailable(self):
        out = positioning.summary(self.root, self.cfg(self.root / "nope.csv"))
        self.assertEqual(out["status"], "unavailable")


# Intelligence ---------------------------------------------------------------------------------------------------
UP_CONTEXT = dict(
    market_structure=dict(
        reading=dict(
            reading="bullish", state="backwardation", front="tight", date="2026-10-22"
        )
    ),
    inventory=dict(
        outcome="tightening", explanation="x", latest_weekly_period="2026-10-16"
    ),
    supply_demand=None,
    gulf=dict(active_storms=[], fetched_at="2026-10-26"),
    catalysts=dict(
        items=[
            dict(
                id="eia_wpsr:1",
                short="EIA WPSR",
                title="EIA WPSR",
                at="2026-10-28T14:30:00Z",
                importance=dict(level="notable"),
                confirmation="rule",
            )
        ]
    ),
)
RECOMMENDATION = re.compile(
    r"\b(buy|sell(?!-off)|close out|roll|hedge|should|recommend|reduce|exit)\b", re.I
)


class Intelligence(BookCase):
    def test_short_calls_with_upside_drivers(self):
        self.add("OPTION", 1003, -2)  # ATM short call
        b = self.book()
        out = intelligence.build(
            b, scenarios.standard(b, CFG), None, None, UP_CONTEXT, CFG, NOW
        )
        item = next(i for i in out["items"] if i["id"] == "short_call_upside")
        self.assertEqual(item["severity"], "high")
        self.assertEqual(
            {d["key"] for d in item["market"]}, {"market_structure", "inventory"}
        )
        self.assertEqual([c["title"] for c in item["catalysts"]], ["EIA WPSR"])
        self.assertLess(item["scenario"]["pnl_usd"], 0)

    def test_short_puts_without_drivers_are_low(self):
        self.add("OPTION", 1002, -1)
        b = self.book()
        out = intelligence.build(
            b,
            scenarios.standard(b, CFG),
            None,
            None,
            dict(UP_CONTEXT, catalysts=None),
            CFG,
            NOW,
        )
        item = next(i for i in out["items"] if i["id"] == "short_put_downside")
        self.assertEqual(item["severity"], "low")

    def test_near_expiry_short_option(self):
        self.add("OPTION", 1005, -1)
        b = self.book()
        out = intelligence.build(
            b, scenarios.standard(b, CFG), None, None, {}, CFG, NOW
        )
        self.assertEqual(
            next(i for i in out["items"] if i["id"] == "expiry_pin")["severity"], "high"
        )

    def test_no_positions_infers_nothing(self):
        out = intelligence.build(self.book(), None, None, None, UP_CONTEXT, CFG, NOW)
        self.assertEqual((out["status"], out["items"]), ("no_positions", []))

    def test_notes_never_recommend_transactions(self):
        for con_id, qty in ((1001, -2), (1002, -2), (1005, -1), (1004, -1)):
            self.add("OPTION", con_id, qty)
        self.add("FUTURE", CLZ, 2)
        b = self.book()
        out = intelligence.build(
            b, scenarios.standard(b, CFG), None, None, UP_CONTEXT, CFG, NOW
        )
        self.assertTrue(out["items"])
        for item in out["items"]:
            for text in (item["title"], item["exposure"], item["why"]):
                self.assertIsNone(RECOMMENDATION.search(text), f"{item['id']}: {text}")


class RiskReadScope(BookCase):
    def test_scenario_reads_rates_only_for_options_after_releasing_the_portfolio(self):
        from unittest.mock import patch

        class Rates(FixedRate):
            def rate(provider, on_date, tenor_years):
                lock = storage.for_root(self.root).database("options").lock
                exclusive = try_flock(lock.rw, True)
                self.assertIsNotNone(exclusive)
                exclusive.release()
                return super().rate(on_date, tenor_years)

        self.db.close()
        with patch.object(api, "options_config", return_value=OPTIONS_CFG):
            with patch.object(api, "rate_provider") as rates:
                empty = api.scenario(self.root, CFG, {}, NOW)
                rates.return_value.snapshot.assert_not_called()
                rates.return_value.rate.assert_not_called()
            self.assertEqual(empty["scenario"]["pnl_usd"], 0)
            self.assertEqual(empty["scenario"]["rate"]["source"], "not_required")

            self.add("FUTURE", CLZ, 1)
            self.db.close()
            with patch.object(api, "rate_provider") as rates:
                future = api.scenario(self.root, CFG, {"price": 1}, NOW)
                rates.return_value.snapshot.assert_not_called()
                rates.return_value.rate.assert_not_called()
            self.assertEqual(future["scenario"]["pnl_usd"], 1000)

            self.add("OPTION", 1001, 1)
            self.db.close()
            with patch.object(api, "rate_provider", return_value=Rates(RATE)):
                option = api.scenario(self.root, CFG, {}, NOW)
                stress = api.scenario(self.root, CFG, {"price": -140}, NOW)
            self.assertEqual(option["scenario"]["pnl_usd"], 0)
            self.assertEqual(option["quality"]["priced"], 2)
            self.assertEqual(stress["scenario"]["by_kind"]["futures"], -140_000)
            self.assertTrue(
                all(row["price_floored"] for row in stress["scenario"]["positions"])
            )
            self.assertTrue(
                any("no rebound time value" in note for note in stress["assumptions"])
            )

    def test_scenario_returns_rate_available_at_valuation_time(self):
        from unittest.mock import patch

        import pandas as pd

        from backend.storage import datasets

        self.add("OPTION", 1001, 1)
        self.db.close()
        st = storage.for_root(self.root)
        datasets.write(
            st,
            "clean.us_macro.treasury_bill_3m_daily",
            pd.DataFrame(
                [
                    dict(observation_date="2026-10-23", first_seen_at=SEEN, DTB3=3.0),
                    dict(
                        observation_date="2026-10-26",
                        first_seen_at="2026-10-26T16:00:00Z",
                        DTB3=4.0,
                    ),
                ]
            ),
        )
        st.release()
        with patch.object(api, "options_config", return_value=OPTIONS_CFG):
            result = api.scenario(self.root, CFG, {}, NOW)
        rate = result["scenario"]["rate"]
        self.assertEqual(rate["source"], "fed:h15:treasury_bill_3m_daily")
        self.assertEqual(rate["as_of"], "2026-10-23")
        self.assertFalse(rate["fallback"])


# Read-only API -------------------------------------------------------------------------------------------------
class ReadOnly(unittest.TestCase):
    def test_database_is_opened_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(
                api.open_readonly(tmp)
            )  # no options database yet: no data
            self.assertEqual(
                list(Path(tmp).iterdir()), []
            )  # and nothing was created to find out
            create_schema(tmp)
            self.assertIsNone(
                readonly.open_readonly(tmp, require_table="no_such_table")
            )
            # A legacy backend.markets.options.sqlite3 path selects its application root; the SQLite file is never opened.
            db = api.open_readonly(Path(tmp) / "data/options/options.sqlite3")
            self.assertEqual(
                db.execute("SELECT count(*) FROM portfolio_positions").fetchone()[0], 0
            )
            with self.assertRaises(duckdb.Error):
                db.execute("DELETE FROM portfolio_positions")
            with self.assertRaises(duckdb.Error):
                db.execute("DELETE FROM futures_contracts")
            db.close()
            # Closed: the shared locks are released, so a writer gets in at once.
            with storage.for_root(tmp).write("options") as con:
                con.execute("CHECKPOINT")

    def test_rows_support_names_and_positions(self):
        with tempfile.TemporaryDirectory() as tmp:
            create_schema(tmp)
            with api.open_readonly(tmp) as db:
                row = db.execute("SELECT 1 AS a, NULL AS b, 'x' AS c").fetchone()
                self.assertEqual(
                    (row["a"], row["b"], row[2], tuple(row)),
                    (1, None, "x", (1, None, "x")),
                )
                self.assertEqual(dict(row), dict(a=1, b=None, c="x"))
                self.assertTrue(
                    math.isnan(db.execute("SELECT 'NaN'::DOUBLE AS v").fetchone()["v"])
                )
                self.assertTrue(db.table_exists("portfolio_positions"))
                self.assertFalse(db.table_exists("sentinel"))

    def test_package_has_no_trading_or_live_request_path(self):
        source = "\n".join(
            p.read_text() for p in (ROOT / "backend/analytics/risk_intel").glob("*.py")
        )
        self.assertIn("def handle(", source)
        for forbidden in (
            "refresh_live",
            "IbkrGateway",
            "placeOrder",
            "add_position",
            "update_position",
            "delete_position",
            "INSERT ",
            "UPDATE ",
            "DELETE ",
        ):
            self.assertNotIn(forbidden, source)

    def test_scenario_parameter_validation(self):
        for params in (
            {"price": "x"},
            {"price": "1e9"},
            {"vol": "-41"},
            {"days": "-1"},
            {"source": "broker"},
        ):
            with self.assertRaises(api.ApiError):
                api.handle("scenario", params, db_path="/nonexistent.sqlite3")
        with self.assertRaises(api.ApiError) as raised:
            api.handle("unknown", {})
        self.assertEqual(raised.exception.status, 404)

    def test_empty_database_scenario_is_503(self):
        with self.assertRaises(api.ApiError) as raised:
            api.handle("scenario", {"price": "5"}, db_path="/nonexistent.sqlite3")
        self.assertEqual(raised.exception.status, 503)

    def test_clean_removes_non_finite(self):
        self.assertEqual(
            api._clean({"a": [math.nan, 1.0, math.inf]}), {"a": [None, 1.0, None]}
        )


if __name__ == "__main__":
    unittest.main()


class ReviewRegressions(BookCase):
    def test_expiry(self):
        front = self.add("FUTURE", CLV, 10)
        self.add("FUTURE", CLZ, -10)
        cases = (
            ("20260922", "13:30:00", "CST", "2026-09-22T18:30:00+00:00"),
            ("20261119", "13:30:00", "CST", "2026-11-19T19:30:00+00:00"),
            ("20261119", None, "CST", "2026-11-20T05:00:00+00:00"),
        )
        for day, clock, zone, stamp in cases:
            self.modify(
                "UPDATE futures_contracts SET last_trade_date = ?, last_trade_time = ?, time_zone = ? "
                "WHERE con_id = ?",
                (day, clock, zone, CLV),
            )
            cutoff = datetime.fromisoformat(stamp)
            for seconds, barrels, active in (
                (-1, 0, 2),
                (0, -10_000, 1),
                (1, -10_000, 1),
            ):
                now = (cutoff + timedelta(seconds=seconds)).astimezone(
                    ZoneInfo("Europe/Rome")
                )
                with self.subTest(clock=clock, cutoff=cutoff, seconds=seconds):
                    evaluated = portfolio.evaluate(self.db, now=now)
                    risk = self.book(now)
                    public = api._public_book(risk)
                    scenario = scenarios.run(risk, 1)
                    self.assertEqual(self.position(public, front)["expires_at"], stamp)
                    self.assertEqual(public["model_totals"]["barrel_delta"], barrels)
                    self.assertEqual(scenario["cl_delta_before"], barrels / 1000)
                    self.assertEqual(scenario["cl_delta_after"], barrels / 1000)
                    self.assertEqual(scenario["pnl_usd"], barrels)
                    self.assertEqual(
                        scenario["coverage"],
                        dict(active=active, priced=active, excluded=[], complete=True),
                    )
                    self.assertEqual(public["quality"]["priced"], active)
                    self.assertEqual(public["quality"]["unpriced"], [])
                    for report in (evaluated, public):
                        row = self.position(report, front)
                        self.assertEqual(row["expired"], seconds >= 0)
                        self.assertEqual(
                            row["status"], "expired" if seconds >= 0 else "ok"
                        )
                        self.assertEqual(
                            row["exposure"]["barrel_delta"],
                            None if seconds >= 0 else 10_000,
                        )
                        self.assertEqual(row["quantity"], 10)
                        self.assertEqual(report["totals"]["barrel_delta"], barrels)
                        self.assertEqual(report["totals"]["positions"], active)
                        self.assertEqual(report["totals"]["missing"]["barrel_delta"], 0)
                        for key, expected in (
                            ("positions", 2),
                            ("active", active),
                            ("expired", 2 - active),
                            ("futures", active),
                        ):
                            self.assertEqual(report["quality"][key], expected)
                        futures = report["breakdown"]["by_kind"][0]
                        self.assertEqual(
                            (futures["barrel_delta"], futures["positions"]),
                            (barrels, active),
                        )
                        front_group = next(
                            g
                            for g in report["breakdown"]["by_future"]
                            if g["future_con_id"] == CLV
                        )
                        self.assertEqual(
                            (front_group["expired"], front_group["positions"]),
                            (seconds >= 0, active - 1),
                        )
                    catalog = portfolio.futures_catalog(self.db, "CL", now=now)
                    self.assertEqual(
                        [r["con_id"] for r in catalog],
                        [CLV, CLZ] if seconds < 0 else [CLZ],
                    )

    def test_short_mcl_expires_at_its_own_last_trade(self):
        self.add("FUTURE", CLZ, 1)
        short = self.add("FUTURE", MCLZ, -3)
        self.modify(
            "UPDATE futures_contracts SET last_trade_time = '14:30:00', time_zone = 'EST' WHERE con_id = ?",
            (MCLZ,),
        )
        cutoff = datetime(2026, 11, 20, 19, 30, tzinfo=timezone.utc)
        before = self.book(cutoff - timedelta(seconds=1))
        self.assertEqual(self.position(before, short)["exposure"]["barrel_delta"], -300)
        self.assertEqual(before["totals"]["barrel_delta"], 700)
        self.assertEqual(scenarios.run(before, 1)["pnl_usd"], 700)
        at = self.book(cutoff)
        self.assertTrue(self.position(at, short)["expired"])
        self.assertEqual(at["totals"]["barrel_delta"], 1000)
        self.assertEqual(scenarios.run(at, 1)["pnl_usd"], 1000)

    def test_conflicting_multiplier_withholds_broker_model_and_scenario_exposure(self):
        pid = self.add("OPTION", 1001, 40)
        good = self.book()
        self.assertIsNotNone(self.position(good, pid)["multiplier"])
        self.assertIsNotNone(scenarios.run(good, 5)["pnl_usd"])
        self.modify(
            "UPDATE option_expiries SET multiplier = 100 WHERE id = "
            "(SELECT expiry_id FROM option_contracts WHERE con_id = 1001)"
        )
        bad = self.book()
        row = self.position(bad, pid)
        self.assertIn("conflicts with the expiry multiplier", row["unpriced_reason"])
        self.assertIsNone(bad["totals"]["cl_delta"])
        self.assertEqual(bad["totals"]["missing"]["cl_delta"], 1)
        self.assertIsNone(api._public_book(bad)["model_totals"]["cl_delta"])
        self.assertFalse(bad["quality"]["complete"])
        scenario = scenarios.run(bad, 5)
        self.assertIsNone(scenario["pnl_usd"])
        self.assertIsNone(scenario["cl_delta_after"])
        self.assertEqual(scenario["coverage"]["excluded"][0]["id"], pid)
        self.assertEqual(scenario["coverage"]["priced"], 0)

        self.add("FUTURE", CLZ, 1)
        partial = self.book()
        self.assertEqual(partial["totals"]["cl_delta"], 1)
        self.assertEqual(api._public_book(partial)["model_totals"]["cl_delta"], 1)
        scenario = scenarios.run(partial, 5)
        self.assertEqual(scenario["pnl_usd"], 5000)
        self.assertFalse(scenario["coverage"]["complete"])

    def test_expiry_day_after_cutoff_is_excluded(self):
        pid = self.add("OPTION", 1005, -1)
        after = datetime(2026, 10, 28, 19, 0, tzinfo=timezone.utc)
        b = self.book(now=after)
        self.assertTrue(self.position(b, pid)["expired"])
        self.assertNotIn(pid, [p["id"] for p in book_mod.priced(b)])
        self.assertEqual(scenarios.run(b, 5)["pnl_usd"], 0)

    def test_low_price_option_scenario_retains_coverage(self):
        self.add("OPTION", 1003, -1)
        b = self.book()
        b["positions"][0]["forward"] = 1.0
        r = scenarios.run(b, -5)
        self.assertTrue(r["coverage"]["complete"])
        self.assertTrue(r["positions"][0]["price_floored"])
        self.assertTrue(math.isfinite(r["pnl_usd"]))

    def test_overview_integration_does_not_change_positions(self):
        from unittest.mock import patch

        self.add("OPTION", 1001, -1)
        b = self.book()
        with (
            patch.object(api, "Inputs") as inputs,
            patch.object(
                api.positioning, "summary", return_value={"status": "unavailable"}
            ),
            patch.object(
                api.volatility, "summary", return_value={"status": "unavailable"}
            ),
            patch.object(api.context, "load", return_value={"errors": {}}),
        ):
            inputs.return_value.book = b
            inputs.return_value.book_error = None
            response = api.overview(ROOT, CFG, {}, NOW)
        self.assertTrue(response["read_only"])
        self.assertTrue(response["has_positions"])
        self.assertEqual(len(response["portfolio"]["positions"]), 1)
        self.assertEqual(len(response["scenarios"]["price"]), 4)
        self.assertEqual(
            portfolio.evaluate(self.db, "latest", now=NOW)["positions"][0]["quantity"],
            -1,
        )
        json.dumps(api._clean(response), allow_nan=False, default=str)

    def test_signals_skip_engine_context_without_active_positions(self):
        # The context only feeds intelligence items, which are empty without an active position; loading it reran
        # Inventory, Supply & Demand and Market Structure (10-20 s) on every Market Pulse load.
        from unittest.mock import patch

        b = self.book()
        with (
            patch.object(api, "Inputs") as inputs,
            patch.object(
                api.positioning, "summary", return_value={"status": "unavailable"}
            ),
            patch.object(
                api.volatility, "summary", return_value={"status": "unavailable"}
            ),
            patch.object(
                api.context, "load", side_effect=AssertionError("context loaded")
            ),
        ):
            inputs.return_value.book = b
            inputs.return_value.book_error = None
            response = api.signals(ROOT, CFG, {}, NOW)
        self.assertFalse(response["has_positions"])
        self.assertEqual(response["notes"], [])
        self.add("OPTION", 1001, -1)
        b = self.book()
        with (
            patch.object(api, "Inputs") as inputs,
            patch.object(
                api.positioning, "summary", return_value={"status": "unavailable"}
            ),
            patch.object(
                api.volatility, "summary", return_value={"status": "unavailable"}
            ),
            patch.object(api.context, "load", return_value={"errors": {}}) as load,
        ):
            inputs.return_value.book = b
            inputs.return_value.book_error = None
            response = api.signals(ROOT, CFG, {}, NOW)
        self.assertTrue(response["has_positions"])
        load.assert_called_once()


class ReadOnlyGamma(unittest.TestCase):
    def test_gamma_reader_never_migrates_or_refreshes_catalog(self):
        from unittest.mock import patch
        from backend.analytics.risk_intel import volatility
        from backend.markets.options.analytics import OptionsAnalytics
        from backend.markets.options import api as options_api
        import os

        with tempfile.TemporaryDirectory() as temp:
            with storage.for_root(temp).write("options") as con:
                con.execute("CREATE TABLE sentinel (id INTEGER)")

            def read(analytics, endpoint, params):
                with self.assertRaises(duckdb.Error):
                    analytics.db.execute("INSERT INTO sentinel VALUES (1)")
                return {"status": "ok", "quality": {}, "contracts": []}

            # OPTIONS_DB may still be the legacy backend.markets.options.sqlite3 path: it selects the temporary root.
            with (
                patch.dict(
                    os.environ,
                    OPTIONS_DB=str(Path(temp) / "data/options/options.sqlite3"),
                ),
                patch(
                    "backend.markets.options.analytics.snapshots.refresh_catalog",
                    side_effect=AssertionError("catalog writes forbidden"),
                ),
                patch.object(
                    OptionsAnalytics,
                    "open",
                    side_effect=AssertionError("migration forbidden"),
                ),
                patch.object(options_api, "handle", side_effect=read),
            ):
                self.assertEqual(volatility.gamma_summary(CFG)["status"], "ok")
            with storage.for_root(temp).read("options") as con:
                self.assertEqual(
                    con.execute("SELECT count(*) FROM sentinel").fetchone()[0], 0
                )

    def test_gamma_without_options_database_is_unavailable(self):
        from unittest.mock import patch
        from backend.analytics.risk_intel import volatility
        import os

        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, OPTIONS_DB=temp):
                self.assertEqual(volatility.gamma_summary(CFG)["status"], "unavailable")
            self.assertEqual(list(Path(temp).iterdir()), [])
