"""Manual CL/MCL options portfolio: exposure normalization, data sources, API (offline, in-memory DB)."""

import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from backend.markets.options import portfolio, portfolio_api
from backend.markets.options import store as option_store
from backend.markets.options.api_common import ApiError
from backend.markets.options.duck import OneShot  # noqa: E402
from backend.markets.options.models import (
    FutureContract,
    GatewayError,
    MarketDataResult,
    OptionContract,
)
from backend.markets.options.store import OptionsStore
from scripts.maintenance import check_option_terms

NOW = datetime(2026, 10, 13, 16, 0, tzinfo=timezone.utc)  # 12:00 New York
SEEN = "2026-10-12T15:00:00.000Z"
CLX, CLZ, MCLX, CLV = 101, 102, 201, 100  # CLV26 already expired
CONFIG = {
    "ibkr": {"host": "127.0.0.1", "port": 7496, "client_id": 61},
    "collection": {"batch_size": 80},
    "portfolio": {
        "products": ["CL", "MCL"],
        "client_id": 62,
        "connect_attempts": 1,
        "request_attempts": 1,
        "generic_ticks": "",
        "live_max_age_minutes": 30,
        "cl_equivalent_barrels": 1000,
        "wait": {"min_wait_seconds": 0, "quiet_seconds": 0, "timeout_seconds": 0},
    },
}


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


OPTIONS = {  # con_id: contract
    1001: opt(1001, CLX, "CL", "LO", "20261015", 100.0, "C", 1000.0),
    1002: opt(1002, CLX, "CL", "LO", "20261015", 85.0, "P", 1000.0),
    1003: opt(1003, CLZ, "CL", "LO", "20261117", 85.0, "P", 1000.0),
    1004: opt(
        1004, CLX, "CL", "WL2", "20261014", 90.0, "P", 1000.0
    ),  # second expiry on CLX26
    1005: opt(1005, CLZ, "CL", "LO", "20261117", 110.0, "C", 1000.0),  # never observed
    2001: opt(2001, MCLX, "MCL", "MCO", "20261015", 100.0, "C", 100.0),
    9001: opt(9001, CLV, "CL", "LO", "20260916", 80.0, "P", 1000.0),  # expired
}
# Per-option IBKR model Greeks (long one option): delta, gamma, theta (USD/bbl/day), vega (USD/bbl/vol pt).
GREEKS = {
    1001: (0.25, 0.04, -0.05, 0.10),
    1002: (-0.30, 0.05, -0.06, 0.12),
    1003: (-0.20, 0.02, -0.03, 0.15),
    1004: (-0.40, 0.08, -0.10, 0.05),
    2001: (0.25, 0.04, -0.05, 0.10),
    9001: (-0.5, 0.1, -0.1, 0.1),
}


class PortfolioCase(unittest.TestCase):
    def setUp(self):
        self.store = OptionsStore(":memory:")
        self.db = OneShot(self.store)
        self.store.upsert_futures(
            [
                fut(CLV, "CL", "CLV6", "202610", "20260922", 1000.0),
                fut(CLX, "CL", "CLX6", "202611", "20261020", 1000.0),
                fut(CLZ, "CL", "CLZ6", "202612", "20261120", 1000.0),
                fut(MCLX, "MCL", "MCLX6", "202611", "20261020", 100.0),
            ],
            SEEN,
        )
        groups = {}
        for c in OPTIONS.values():
            groups.setdefault(c.expiry_key, []).append(c)
        self.ids, _ = self.store.upsert_option_contracts(groups, {}, SEEN)
        self.run = self.finished_run()
        self.snapshot(GREEKS, "2026-10-12T15:05:00.000Z")

    def finished_run(self, status="ok"):
        run = self.store.start_run("CL", "NYMEX", SEEN, "2026-10-12", {}, "live", 1)
        self.store.update_run(run, status=status)
        return run

    def tearDown(self):
        self.store.close()

    def snapshot(self, greeks, captured_at, run=None):
        rows = []
        for con_id, values in greeks.items():
            d, g, t, v = values
            rows.append(
                dict(
                    run_id=run or self.run,
                    option_contract_id=self.ids[con_id],
                    captured_at=captured_at,
                    trading_date="2026-10-12",
                    underlying_con_id=OPTIONS[con_id].underlying_con_id,
                    underlying_price=90.0,
                    status="complete",
                    attempts=1,
                    raw="{}",
                    bid=1.0,
                    ask=1.2,
                    model_iv=0.4,
                    model_delta=d,
                    model_gamma=g,
                    model_theta=t,
                    model_vega=v,
                )
            )
        self.store.save_observations(rows)

    def add(self, kind, con_id, qty, **kw):
        if kind == "FUTURE":
            return portfolio.add_position(
                self.db, "FUTURE", qty, future_con_id=con_id, **{"now": NOW, **kw}
            )
        return portfolio.add_position(
            self.db, "OPTION", qty, option_con_id=con_id, **kw
        )

    def evaluate(self, source="latest"):
        return portfolio.evaluate(self.db, source, now=NOW)

    def row(self, result, position_id):
        return next(r for r in result["positions"] if r["id"] == position_id)


class ExposureFormulas(unittest.TestCase):
    def test_futures_delta(self):
        e = portfolio.exposure(1, 1000.0, 1.0, 0.0, 0.0, 0.0)  # +1 CL
        self.assertEqual(
            (e["cl_delta"], e["barrel_delta"], e["cl_gamma"], e["theta_usd"]),
            (1.0, 1000.0, 0.0, 0.0),
        )
        e = portfolio.exposure(1, 100.0, 1.0, 0.0, 0.0, 0.0)  # +1 MCL
        self.assertAlmostEqual(e["cl_delta"], 0.1)
        self.assertEqual(e["barrel_delta"], 100.0)
        e = portfolio.exposure(3, 100.0, 1.0, 0.0, 0.0, 0.0)  # +3 MCL
        self.assertAlmostEqual(e["cl_delta"], 0.3)
        self.assertEqual(e["barrel_delta"], 300.0)
        e = portfolio.exposure(-1, 1000.0, 1.0, 0.0, 0.0, 0.0)  # -1 CL
        self.assertEqual((e["cl_delta"], e["barrel_delta"]), (-1.0, -1000.0))

    def test_call_delta_sign_from_quantity(self):
        self.assertAlmostEqual(
            portfolio.exposure(1, 1000.0, 0.30, 0.05, -0.04, 0.1)["cl_delta"], 0.30
        )
        self.assertAlmostEqual(
            portfolio.exposure(-1, 1000.0, 0.30, 0.05, -0.04, 0.1)["cl_delta"], -0.30
        )

    def test_gamma_sign_for_puts(self):
        long_put = portfolio.exposure(1, 1000.0, -0.30, 0.05, -0.04, 0.1)
        short_put = portfolio.exposure(-1, 1000.0, -0.30, 0.05, -0.04, 0.1)
        self.assertAlmostEqual(
            long_put["cl_gamma"], 0.05
        )  # long put: positive gamma (not flipped for puts)
        self.assertAlmostEqual(long_put["barrel_gamma"], 50.0)
        self.assertAlmostEqual(short_put["cl_gamma"], -0.05)
        self.assertAlmostEqual(short_put["barrel_gamma"], -50.0)

    def test_short_option_theta_positive(self):
        self.assertAlmostEqual(
            portfolio.exposure(-3, 1000.0, -0.30, 0.05, -0.04, 0.1)["theta_usd"], 120.0
        )
        self.assertAlmostEqual(
            portfolio.exposure(2, 1000.0, 0.30, 0.05, -0.04, 0.1)["theta_usd"], -80.0
        )

    def test_cl_option_normalization(self):
        e = portfolio.exposure(1, 1000.0, 0.30, 0.02, -0.05, 0.12)
        self.assertAlmostEqual(e["cl_delta"], 0.30)
        self.assertAlmostEqual(e["barrel_delta"], 300.0)
        self.assertAlmostEqual(e["cl_gamma"], 0.02)
        self.assertAlmostEqual(e["theta_usd"], -50.0)
        self.assertAlmostEqual(e["vega_usd"], 120.0)

    def test_mcl_option_normalization(self):
        e = portfolio.exposure(1, 100.0, 0.30, 0.02, -0.05, 0.12)
        self.assertAlmostEqual(e["raw_delta"], 0.30)  # MCL futures-equivalent
        self.assertAlmostEqual(e["cl_delta"], 0.03)
        self.assertAlmostEqual(
            e["barrel_delta"], 30.0
        )  # multiplier applied once, not 100 * 1000
        self.assertAlmostEqual(e["cl_gamma"], 0.002)
        self.assertAlmostEqual(e["theta_usd"], -5.0)

    def test_null_greek_stays_null(self):
        e = portfolio.exposure(-2, 1000.0, 0.3, None, None, 0.1)
        self.assertAlmostEqual(e["cl_delta"], -0.6)
        self.assertIsNone(e["cl_gamma"])
        self.assertIsNone(e["theta_usd"])
        self.assertIsNone(portfolio.exposure(1, None, 0.3, 0.1, -0.1, 0.1)["cl_delta"])


class PortfolioEvaluation(PortfolioCase):
    def test_mixed_book_qualification_across_risk_consumers(self):
        from backend.analytics.risk_intel import api, book, dashboard, scenarios

        self.add("FUTURE", MCLX, -3)
        self.add("OPTION", 1001, 4)
        self.add("FUTURE", CLX, 2)
        self.db.execute(
            "UPDATE option_observations SET model_gamma=-1, model_delta=30, model_vega=-8"
        )
        cfg = {"portfolio": {}, "pricing": {}, "intelligence": {"catalyst_days": 3}}
        for trade, mult, cls in (
            ("", 1000, "CL"),
            ("", 100, "CL"),
            ("20261020", 100, "CL"),
            ("20261020", 1000, "OTHER"),
        ):
            with self.subTest(trade=trade, mult=mult, cls=cls):
                self.db.execute(
                    "UPDATE futures_contracts SET last_trade_date=?, real_expiration_date=?, multiplier=?, trading_class=? WHERE con_id=?",
                    (trade, trade, mult, cls, CLX),
                )
                report = self.evaluate()
                risk = book.reprice(
                    book.evaluate(self.db, CONFIG, cfg, "latest", NOW),
                    CONFIG,
                    cfg,
                    NOW,
                    None,
                )
                self.assertEqual(report["totals"], risk["totals"])
                self.assertEqual(report["breakdown"], risk["breakdown"])
                self.assertFalse(report["quality"]["complete"])
                self.assertFalse(risk["quality"]["complete"])
                self.assertEqual(report["totals"]["missing"]["barrel_delta"], 2)
                self.assertEqual(report["totals"]["barrel_delta"], -300)
                self.assertEqual(
                    api._public_book(risk)["model_totals"]["barrel_delta"], -300
                )
                self.assertEqual(
                    [
                        r["cl_delta"]
                        for r in dashboard.build(risk, {}, cfg, NOW)["by_future"]
                    ],
                    [-0.3],
                )
                shock = scenarios.run(risk, 4)
                self.assertEqual(shock["pnl_usd"], -1200)
                self.assertEqual(shock["by_kind"], {"futures": -1200})
                self.assertFalse(shock["coverage"]["complete"])

    def test_expiry_boundary_and_unqualified_terms_in_a_mixed_book(self):
        self.add("FUTURE", MCLX, -3)
        call = self.add("OPTION", 1001, 4)
        cutoff = datetime(2026, 10, 15, 18, 30, tzinfo=timezone.utc)
        before = cutoff - timedelta(microseconds=1)
        expiry_id = self._expiry_terms()["id"]

        for stamp, terms, barrels in (
            ("2026-10-13T14:00:00Z", {"underConId": MCLX}, None),
            ("2026-10-13T15:00:00Z", {"underConId": "invalid"}, None),
            ("2026-10-13T16:00:00Z", {"underConId": 101.4}, None),
            ("2026-10-13T17:00:00Z", {"underConId": CLX}, 1000),
        ):
            with self.subTest(terms=terms):
                # The held call needs the put's verified size. A malformed or mismatched
                # underlying cannot supply it, even with usable snapshot Greeks.
                held = replace(OPTIONS[1001], multiplier=None)
                sibling = replace(OPTIONS[1002], details=terms)
                self.store.upsert_option_contracts(
                    {held.expiry_key: [held, sibling]},
                    {},
                    stamp,
                )
                for now, expected in (
                    (before, barrels),
                    (cutoff, None),
                    (before, barrels),
                ):
                    report = portfolio.evaluate(self.db, now=now)
                    row = self.row(report, call)
                    self.assertEqual(row["exposure"]["barrel_delta"], expected)
                    self.assertEqual(row["expired"], now == cutoff)
                    # -3 MCL × 100 bbl, plus 4 CL calls × 0.25 × 1,000 bbl.
                    self.assertEqual(
                        report["totals"]["barrel_delta"], -300 + (expected or 0)
                    )
                    self.assertEqual(
                        report["totals"]["missing"]["barrel_delta"],
                        int(now < cutoff and expected is None),
                    )
                    listed = portfolio.expiries_catalog(self.db, CLX, now=now)
                    self.assertEqual(
                        expiry_id in {row["id"] for row in listed}, now < cutoff
                    )

    def test_bad_candidates_and_future_capture_do_not_displace_valid_greeks(self):
        self.add("OPTION", 1001, 4)
        self.db.execute(
            "UPDATE option_observations SET model_gamma=-1,bid_gamma=0.02,ask_gamma=0.06, model_iv=2147483647,bid_iv=.3,ask_iv=.5,bid=-1,last=1.5"
        )
        for stamp, values in (
            ("2026-10-13T15:59:00Z", (9, -1, -2, -1)),
            ("2026-10-13T16:00:01Z", (1, 1, 1, 1)),
        ):
            self.snapshot({1001: values}, stamp, self.finished_run())
        result = self.evaluate()
        self.assertEqual(result["totals"]["barrel_gamma"], 160)
        self.assertEqual(result["totals"]["barrel_delta"], 1000)
        values = result["positions"][0]["values"]
        self.assertEqual((values["iv"], values["price"]), (0.4, 1.5))

    def _expiry_terms(self):
        return dict(
            self.db.execute(
                "SELECT * FROM option_expiries WHERE underlying_con_id = ? AND trading_class = 'LO'",
                (CLX,),
            ).fetchone()
        )

    def test_rejected_multiplier(self):
        # P0 reproduction: the call has no multiplier and relies on its accepted sibling.
        call = replace(OPTIONS[1001], multiplier=None)
        put = OPTIONS[1002]
        self.store.upsert_option_contracts(
            {call.expiry_key: [put, call]},
            {("LO", call.expiry): 2},
            "2026-10-12T16:00:00Z",
        )
        self.add("OPTION", call.con_id, 40)
        before = self.evaluate()
        expiry = self._expiry_terms()
        bad = replace(call, con_id=9911, multiplier=100.0, exchange="OTHER")
        moved = replace(call, expiry="20261016", multiplier=100.0)
        ids, rejected = self.store.upsert_option_contracts(
            {
                bad.expiry_key: [bad],
                moved.expiry_key: [moved],
                (CLX, "LO", "20261017"): [],
            },
            {("LO", call.expiry): 999},
            "2026-10-13T15:00:00Z",
        )
        self.assertEqual(ids, {})
        self.assertEqual([c for c, _ in rejected], [bad, moved])
        self.assertEqual(expiry, self._expiry_terms())
        self.assertEqual(
            self.db.scalar(
                "SELECT count(*) FROM option_expiries WHERE expiry IN ('20261016','20261017')"
            ),
            0,
        )
        after = self.evaluate()
        self.assertEqual(before["totals"], after["totals"])
        self.assertEqual(after["totals"]["barrel_delta"], 10_000)
        self.assertEqual(after["totals"]["barrel_gamma"], 1_600)
        self.assertEqual(after["totals"]["theta_usd"], -2_000)
        self.assertEqual(after["totals"]["vega_usd"], 4_000)
        self.assertEqual(after["positions"][0]["status"], "ok")

        from backend.analytics.risk_intel import book, scenarios

        risk_config = {"portfolio": {}, "pricing": {}}
        evaluated = book.evaluate(self.db, CONFIG, risk_config, "latest", NOW)
        risk = book.reprice(evaluated, CONFIG, risk_config, NOW, None)
        self.assertEqual(risk["positions"][0]["multiplier"], 1000)
        self.assertEqual(risk["totals"]["barrel_delta"], 40 * 1000 * 0.25)
        control = scenarios.run(risk, 0)
        self.assertEqual(control["pnl_usd"], 0)
        self.assertEqual(
            control["coverage"], dict(active=1, priced=1, excluded=[], complete=True)
        )

    def test_mixed_group_uses_accepted_sibling_and_preserves_declaration(self):
        call = replace(OPTIONS[1001], multiplier=None)
        bad = replace(call, con_id=9911, multiplier=100.0, exchange="OTHER")
        self.store.upsert_option_contracts(
            {call.expiry_key: [call]}, {("LO", call.expiry): 2}, SEEN
        )
        ids, rejected = self.store.upsert_option_contracts(
            {call.expiry_key: [bad, call]}, {("LO", call.expiry): 999}, SEEN
        )
        self.assertEqual(ids, {call.con_id: self.ids[call.con_id]})
        self.assertEqual([c for c, _ in rejected], [bad])
        terms = self._expiry_terms()
        self.assertEqual(
            (terms["multiplier"], terms["exchange"], terms["declared_strike_count"]),
            (1000, "NYMEX", 2),
        )

    def test_conflicting_accepted_terms_withhold_exposure_until_corrected(self):
        call = OPTIONS[1001]
        bad_put = replace(OPTIONS[1002], multiplier=100.0, exchange="OTHER")
        # Legacy catalogs could accept conflicting terms on one of the strikes.
        expiry_id = self._expiry_terms()["id"]
        with self.store.write() as con:
            con.execute(
                "UPDATE option_contracts SET multiplier = ?, exchange = ? WHERE con_id = ?",
                [bad_put.multiplier, bad_put.exchange, bad_put.con_id],
            )
            option_store.publish_expiry_terms(con, [expiry_id])
        self.assertIsNone(self._expiry_terms()["multiplier"])
        self.assertEqual(self._expiry_terms()["exchange"], "")
        pid = self.add("OPTION", call.con_id, 40)
        result = self.evaluate()
        row = self.row(result, pid)
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["values"]["delta"], 0.25)
        self.assertIn("conflicting", row["warnings"][0])
        for key in portfolio.TOTALS:
            self.assertIsNone(row["exposure"][key])
            self.assertIsNone(result["totals"][key])
            self.assertEqual(result["totals"]["missing"][key], 1)
        self.add("FUTURE", CLX, 2)
        self.assertEqual(self.evaluate()["totals"]["barrel_delta"], 2_000)

        # The same accepted identity can publish corrected terms once the evidence agrees.
        self.store.upsert_option_contracts(
            {call.expiry_key: [OPTIONS[1002]]}, {}, "2026-10-13T15:00:00Z"
        )
        self.assertEqual(self._expiry_terms()["multiplier"], 1000)
        self.assertEqual(self.evaluate()["totals"]["barrel_delta"], 12_000)

    def test_uniform_legacy_option_sizes_conflict_with_reviewed_terms(self):
        expiry_id = self._expiry_terms()["id"]
        self.add("OPTION", 1001, 40)
        with self.store.write() as con:
            con.execute(
                "UPDATE futures_contracts SET multiplier = NULL WHERE con_id = ?", [CLX]
            )
            con.execute(
                "UPDATE option_contracts SET multiplier = 100 WHERE expiry_id = ?",
                [expiry_id],
            )
            option_store.publish_expiry_terms(con, [expiry_id])
        result = self.evaluate()
        self.assertIn(
            "reviewed contract size", result["positions"][0]["multiplier_warning"]
        )
        self.assertIsNone(result["totals"]["barrel_delta"])
        self.assertEqual(result["totals"]["missing"]["barrel_delta"], 1)
        self.assertEqual(portfolio.strikes_catalog(self.db, expiry_id, "C"), [])
        self.assertNotIn(
            expiry_id,
            [row["id"] for row in portfolio.expiries_catalog(self.db, CLX, now=NOW)],
        )
        path = self.store.database_path()
        self.store.storage.release()
        report = check_option_terms.check(path, 10)
        self.assertEqual(
            report["option_multiplier_conflicts_with_reviewed_spec"]["sample_ids"],
            [1001, 1002],
        )
        self.assertEqual(
            report["expiry_multiplier_conflicts_with_reviewed_spec"]["sample_ids"],
            [expiry_id],
        )

    def test_future_and_legacy_expiry_without_accepted_multiplier_are_unverified(self):
        call, put = (replace(OPTIONS[i], multiplier=None) for i in (1001, 1002))
        self.store.upsert_option_contracts({call.expiry_key: [call, put]}, {}, SEEN)
        self.assertIsNone(self._expiry_terms()["multiplier"])
        self.db.execute(
            "UPDATE option_expiries SET multiplier = 1000 WHERE id = ?",
            (self._expiry_terms()["id"],),
        )
        self.add("OPTION", call.con_id, 40)
        result = self.evaluate()
        self.assertIn(
            "No verified IBKR multiplier", result["positions"][0]["warnings"][0]
        )
        self.assertIsNone(result["totals"]["barrel_delta"])

    def test_unqualified_sibling_cannot_supply_shared_terms(self):
        call = replace(OPTIONS[1001], multiplier=None)
        put = replace(OPTIONS[1002], details={"underConId": MCLX})
        self.store.upsert_option_contracts({call.expiry_key: [call, put]}, {}, SEEN)
        self.assertIsNone(self._expiry_terms()["multiplier"])
        self.add("OPTION", call.con_id, 40)
        self.assertIsNone(self.evaluate()["totals"]["barrel_delta"])

    def test_expiry_and_accepted_terms_roll_back_together(self):
        call = OPTIONS[1001]
        before = self._expiry_terms()
        publish = option_store.publish_expiry_terms

        def fail_after_publish(con, expiry_ids):
            publish(con, expiry_ids)
            raise RuntimeError("transaction interrupted")

        with patch.object(
            option_store, "publish_expiry_terms", side_effect=fail_after_publish
        ):
            with self.assertRaisesRegex(RuntimeError, "transaction interrupted"):
                self.store.upsert_option_contracts(
                    {call.expiry_key: [replace(call, multiplier=None)]},
                    {},
                    "2026-10-13T15:00:00Z",
                )
        self.assertEqual(self._expiry_terms(), before)
        self.assertEqual(
            self.db.scalar(
                "SELECT multiplier FROM option_contracts WHERE con_id = 1001"
            ),
            1000,
        )

    def test_read_only_production_consistency_check(self):
        path = self.store.database_path()
        self.store.storage.release()
        self.assertEqual(check_option_terms.check(path, 1), {})
        self.db.execute(
            "UPDATE option_expiries SET multiplier = 100 WHERE id = ?",
            (self._expiry_terms()["id"],),
        )
        self.db.execute(
            "UPDATE option_contracts SET details = ? WHERE con_id = 1001",
            ('{"underConId": 201}',),
        )
        self.store.storage.release()
        report = check_option_terms.check(path, 1)
        self.assertEqual(
            report["contract_underlying_or_expiry_mismatch"]["sample_ids"], [1001]
        )
        self.assertEqual(
            report["expiry_multiplier_differs_from_accepted_terms"]["count"], 1
        )
        self.assertEqual(self._expiry_terms()["multiplier"], 100)

    def test_signed_futures_marks_keep_linear_exposure(self):
        pid = self.add("FUTURE", CLX, 2)
        for price in (-37.63, 0.0):
            with self.subTest(price=price):
                self.store.insert_underlying_quote(
                    self.run, CLX, SEEN, {"last": price}, {}
                )
                row = self.row(self.evaluate(), pid)
                self.assertEqual(row["values"]["price"], price)
                self.assertEqual(row["values"]["underlying_price"], price)
                self.assertEqual(row["exposure"]["barrel_delta"], 2000.0)

    def test_mixed_cl_mcl_example(self):
        # +2 MCL futures, -1 CL future, -2 CL calls delta 0.25 -> 0.2 - 1.0 - 0.5 = -1.3 CL
        self.add("FUTURE", MCLX, 2)
        self.add("FUTURE", CLX, -1)
        self.add("OPTION", 1001, -2)
        t = self.evaluate()["totals"]
        self.assertAlmostEqual(t["cl_delta"], -1.30)
        self.assertAlmostEqual(t["barrel_delta"], -1300.0)
        self.assertAlmostEqual(t["cl_gamma"], -0.08)  # -2 * 0.04
        self.assertAlmostEqual(t["theta_usd"], 100.0)  # -2 * -0.05 * 1000
        self.assertNotIn("raw_delta", t)  # CL and MCL contract counts are never summed

    def test_mcl_option_in_portfolio(self):
        pid = self.add("OPTION", 2001, 1)
        r = self.row(self.evaluate(), pid)
        self.assertEqual(r["multiplier"], 100.0)
        self.assertAlmostEqual(r["exposure"]["cl_delta"], 0.025)
        self.assertAlmostEqual(r["exposure"]["barrel_delta"], 25.0)
        self.assertEqual(r["label"], "MCLX26 100C")

    def test_multiple_expiries_and_futures_months(self):
        a = self.add("OPTION", 1002, -3)  # CLX26 LO 85P
        b = self.add("OPTION", 1004, 1)  # CLX26 WL2 90P (other expiry, same future)
        c = self.add("OPTION", 1003, 2)  # CLZ26 85P
        d = self.add("FUTURE", CLZ, -1)
        result = self.evaluate()
        by_future = {f["future_code"]: f for f in result["breakdown"]["by_future"]}
        self.assertEqual(list(by_future), ["CLX26", "CLZ26"])
        self.assertAlmostEqual(
            by_future["CLX26"]["cl_delta"], 0.9 - 0.4
        )  # -3*-0.3 + 1*-0.4
        self.assertAlmostEqual(by_future["CLX26"]["cl_gamma"], -0.15 + 0.08)
        self.assertAlmostEqual(by_future["CLX26"]["theta_usd"], 180.0 - 100.0)
        self.assertAlmostEqual(by_future["CLZ26"]["cl_delta"], -0.4 - 1.0)
        self.assertAlmostEqual(result["totals"]["cl_delta"], 0.5 - 1.4)
        kinds = {k["key"]: k for k in result["breakdown"]["by_kind"]}
        self.assertAlmostEqual(kinds["futures"]["cl_delta"], -1.0)
        self.assertAlmostEqual(kinds["puts"]["cl_delta"], 0.1)
        self.assertEqual(kinds["calls"]["positions"], 0)
        self.assertAlmostEqual(kinds["total"]["cl_delta"], result["totals"]["cl_delta"])
        self.assertEqual({a, b, c, d}, {r["id"] for r in result["positions"]})

    def test_duplicate_contract_across_brokers(self):
        a = self.add("OPTION", 1001, -2, broker="Broker A")
        b = self.add("OPTION", 1001, -3, broker="Broker B")
        result = self.evaluate()
        self.assertEqual(len(result["positions"]), 2)  # both rows stay visible
        self.assertEqual(
            self.row(result, a)["same_contract"], dict(rows=2, net_quantity=-5)
        )
        self.assertEqual(self.row(result, b)["broker"], "Broker B")
        self.assertAlmostEqual(result["totals"]["cl_delta"], -5 * 0.25)

    def test_edit_and_delete_recalculate(self):
        a = self.add("OPTION", 1001, -2)
        b = self.add("FUTURE", CLX, 1)
        self.assertAlmostEqual(self.evaluate()["totals"]["cl_delta"], 0.5)
        portfolio.update_position(self.db, a, quantity=-4, broker="IB")
        result = self.evaluate()
        self.assertAlmostEqual(result["totals"]["cl_delta"], 0.0)
        self.assertAlmostEqual(result["totals"]["theta_usd"], 200.0)
        self.assertEqual(self.row(result, a)["broker"], "IB")
        portfolio.delete_position(self.db, b)
        self.assertAlmostEqual(self.evaluate()["totals"]["cl_delta"], -1.0)
        with self.assertRaises(LookupError):
            portfolio.delete_position(self.db, b)

    def test_missing_snapshot_never_substituted(self):
        pid = self.add(
            "OPTION", 1005, -1
        )  # same future/expiry as observed 85P, no observation itself
        r = self.row(self.evaluate(), pid)
        self.assertEqual((r["status"], r["data"]["source"]), ("no_data", "none"))
        self.assertIsNone(r["exposure"]["cl_delta"])
        self.assertEqual(self.evaluate()["quality"]["no_data"], 1)

    def test_null_gamma_and_theta(self):
        self.snapshot(
            {1003: (-0.2, None, None, 0.15)},
            "2026-10-12T16:00:00.000Z",
            run=self.finished_run(),
        )
        pid = self.add("OPTION", 1003, -1)
        result = self.evaluate()
        r = self.row(result, pid)
        self.assertEqual(r["status"], "partial")
        self.assertEqual(r["missing"], ["gamma", "theta"])
        self.assertAlmostEqual(r["exposure"]["cl_delta"], 0.2)
        self.assertEqual(result["totals"]["missing"]["cl_gamma"], 1)
        self.assertEqual(
            r["data"]["captured_at"], "2026-10-12T16:00:00.000Z"
        )  # latest snapshot of that conId

    def test_greeks_of_failed_runs_are_never_used(self):
        # A later run that failed validation (e.g. 9.7 % of the chain) must not replace the usable snapshot.
        self.snapshot(
            {1003: (-0.9, 0.5, -0.5, 0.5)},
            "2026-10-12T16:00:00.000Z",
            run=self.finished_run("failed"),
        )
        pid = self.add("OPTION", 1003, -1)
        r = self.row(self.evaluate(), pid)
        self.assertAlmostEqual(r["exposure"]["cl_delta"], 0.2)
        self.assertEqual(r["data"]["captured_at"], "2026-10-12T15:05:00.000Z")

    def test_expired_excluded(self):
        pid = self.add("OPTION", 9001, -1)
        fid = self.add("FUTURE", CLV, 1, now=NOW - timedelta(days=30))
        result = self.evaluate()
        self.assertTrue(self.row(result, pid)["expired"])
        self.assertEqual(self.row(result, fid)["status"], "expired")
        self.assertEqual(result["totals"]["cl_delta"], 0)
        self.assertEqual(result["quality"]["expired"], 2)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.add("FUTURE", CLX, 0)
        with self.assertRaises(LookupError):
            self.add("OPTION", 424242, 1)


class FakeGateway:
    """IbkrGateway stand-in: qualify/snapshot/cancel contract, optional connection failure."""

    def __init__(self, settings, results=None, fail=False):
        self.settings, self.results, self.fail, self.closed = (
            settings,
            results or {},
            fail,
            False,
        )
        self.account_mode = "live"

    def connect(self):
        if self.fail:
            raise GatewayError("Cannot connect to TWS/Gateway")

    def qualify(self, exchanges):
        self.requested = dict(exchanges)
        return [c for c in exchanges if c in self.results]

    def snapshot(self, con_ids, ticks, wait):
        return {c: self.results[c] for c in con_ids}

    def close(self):
        self.closed = True


def ticker(delta=None, gamma=None, theta=None, vega=None, und=None, bid=None, ask=None):
    raw = {"marketDataType": 1, "bid": bid, "ask": ask}
    if delta is not None:
        raw["modelGreeks"] = dict(
            impliedVol=0.45,
            delta=delta,
            gamma=gamma,
            theta=theta,
            vega=vega,
            undPrice=und,
            optPrice=1.1,
        )
    return {k: v for k, v in raw.items() if v is not None}


class LiveMode(PortfolioCase):
    def refresh(self, results, fail=False, *, now=NOW):
        made = []

        def factory(settings):
            made.append(FakeGateway(settings, results, fail))
            return made[0]

        summary = portfolio.refresh_live(self.store, CONFIG, factory, now=now)
        return summary, made[0]

    def test_live_requests_only_held_contracts_and_fallback(self):
        live_id = self.add("OPTION", 1001, -2)
        fb_id = self.add("OPTION", 1003, 1)
        self.add("OPTION", 9001, 1)  # expired: not requested
        now = NOW
        results = {
            1001: MarketDataResult(
                1001, ticker(0.35, 0.05, -0.07, 0.11, 91.0, 1.0, 1.1), [], now
            ),
            1003: MarketDataResult(
                1003,
                {"marketDataType": 1},
                [{"code": 10091, "message": "no data"}],
                now,
            ),
            CLX: MarketDataResult(
                CLX, {"bid": 91.0, "ask": 91.02, "marketDataType": 1}, [], now
            ),
            CLZ: MarketDataResult(CLZ, {"last": 90.5}, [], now),
        }
        summary, gw = self.refresh(results)
        self.assertEqual(set(gw.requested), {1001, 1003, CLX, CLZ})
        self.assertEqual(gw.settings["client_id"], 62)
        self.assertTrue(gw.closed)
        self.assertEqual(
            (summary["status"], summary["received_greeks"]), ("partial", 1)
        )
        result = portfolio.evaluate(self.db, "live", now=NOW)
        live = self.row(result, live_id)
        self.assertEqual(live["data"]["source"], "live")
        self.assertAlmostEqual(live["exposure"]["cl_delta"], -0.70)
        self.assertAlmostEqual(
            live["values"]["underlying_price"], 91.01
        )  # live future midpoint
        fb = self.row(result, fb_id)
        self.assertEqual(
            (fb["data"]["source"], fb["data"]["fallback"]), ("snapshot", True)
        )
        self.assertIn("no data", fb["data"]["fallback_reason"])
        self.assertAlmostEqual(fb["exposure"]["cl_delta"], -0.2)
        self.assertEqual(
            (result["quality"]["live"], result["quality"]["fallback"]), (1, 1)
        )
        # Quantity edit recalculates from the cached live values: no new IBKR request.
        portfolio.update_position(self.db, live_id, quantity=-1)
        self.assertAlmostEqual(
            self.row(portfolio.evaluate(self.db, "live", now=NOW), live_id)["exposure"][
                "cl_delta"
            ],
            -0.35,
        )

    def test_live_cache_revalidates_legacy_delta_candidates(self):
        pid = self.add("OPTION", 1001, 10)
        raw = ticker(50, 0.05, -0.07, 0.11)
        raw.update(bidGreeks={"delta": 0.4}, askGreeks={"delta": 0.6})
        self.refresh({1001: MarketDataResult(1001, raw, [], NOW)})
        # Reproduce the cached result written before candidate validation.
        self.db.execute(
            "UPDATE portfolio_live_quotes SET delta=50, greek_source='model' WHERE con_id=1001"
        )
        result = self.evaluate("live")
        row = self.row(result, pid)
        self.assertEqual(row["values"]["greek_source"], "bid_ask_mean")
        self.assertEqual(result["totals"]["barrel_delta"], 5_000)
        # An in-range cached average is also invalid if its inputs went out of range.
        raw["modelGreeks"].pop("delta")
        raw.update(bidGreeks={"delta": 50}, askGreeks={"delta": -50})
        self.db.execute(
            "UPDATE portfolio_live_quotes SET delta=0, greek_source='bid_ask_mean', raw=? WHERE con_id=1001",
            (option_store.dump(raw),),
        )
        result = self.evaluate("live")
        self.assertIsNone(self.row(result, pid)["values"]["greek_source"])
        self.assertIsNone(result["totals"]["barrel_delta"])
        self.assertEqual(result["totals"]["missing"]["barrel_delta"], 1)

    def test_refresh_excludes_future_at_intraday_cutoff(self):
        front = self.add("FUTURE", CLX, 10)
        self.add("FUTURE", CLZ, -10)
        self.db.execute(
            "UPDATE futures_contracts SET last_trade_time = '14:30:00', time_zone = 'EST' WHERE con_id = ?",
            (CLX,),
        )
        cutoff = datetime(2026, 10, 20, 18, 30, tzinfo=timezone.utc)
        results = {
            con_id: MarketDataResult(con_id, {"last": 90.5}, [], cutoff)
            for con_id in (CLX, CLZ)
        }
        _, before = self.refresh(results, now=cutoff - timedelta(seconds=1))
        self.assertEqual(set(before.requested), {CLX, CLZ})
        _, at = self.refresh(results, now=cutoff)
        self.assertEqual(set(at.requested), {CLZ})
        self.assertEqual(portfolio.position(self.db, front)["quantity"], 10)

    def test_disconnected_ibkr_falls_back_to_snapshot(self):
        pid = self.add("OPTION", 1001, -2)
        summary, gw = self.refresh({}, fail=True)
        self.assertEqual(summary["status"], "failed")
        self.assertIn("Cannot connect", summary["error"])
        r = self.row(portfolio.evaluate(self.db, "live"), pid)
        self.assertEqual(
            (r["data"]["source"], r["data"]["fallback"]), ("snapshot", True)
        )

    def test_failed_refresh_never_leaves_older_live_rows(self):
        pid = self.add("OPTION", 1001, -2)
        now = datetime.now(timezone.utc)
        self.refresh(
            {
                1001: MarketDataResult(1001, ticker(0.35, 0.05, -0.07, 0.11), [], now),
                CLX: MarketDataResult(CLX, {"last": 91.0}, [], now),
            }
        )
        self.assertEqual(
            self.row(portfolio.evaluate(self.db, "live"), pid)["data"]["source"], "live"
        )
        summary, _ = self.refresh({}, fail=True)  # minutes later: TWS gone
        self.assertEqual(summary["status"], "failed")
        r = self.row(portfolio.evaluate(self.db, "live"), pid)
        self.assertEqual(
            (r["data"]["source"], r["data"]["fallback"]), ("snapshot", True)
        )
        # A contract IBKR no longer resolves is not served from the previous refresh either.
        self.refresh(
            {1001: MarketDataResult(1001, ticker(0.35, 0.05, -0.07, 0.11), [], now)}
        )
        summary, _ = self.refresh({CLX: MarketDataResult(CLX, {"last": 91.0}, [], now)})
        self.assertTrue(any(e["con_id"] == 1001 for e in summary["errors"]))
        self.assertEqual(
            self.row(portfolio.evaluate(self.db, "live"), pid)["data"]["source"],
            "snapshot",
        )

    def test_gateway_settings_fail_fast(self):
        settings = portfolio.gateway_settings(
            dict(
                CONFIG, portfolio=dict(CONFIG["portfolio"], request_timeout_seconds=15)
            )
        )
        self.assertEqual(
            (
                settings["client_id"],
                settings["request_attempts"],
                settings["request_timeout_seconds"],
            ),
            (62, 1, 15),
        )
        self.assertEqual(
            CONFIG["ibkr"]["client_id"], 61
        )  # the collector's session settings are untouched

    def test_stale_live_cache_is_not_live(self):
        pid = self.add("OPTION", 1001, -2)
        self.refresh(
            {
                1001: MarketDataResult(1001, ticker(0.35, 0.05, -0.07, 0.11), [], NOW),
                CLX: MarketDataResult(CLX, {"last": 91.0}, [], NOW),
            }
        )
        later = datetime(
            2026, 10, 13, 17, 0, tzinfo=timezone.utc
        )  # 60 min after the refresh
        self.db.execute(
            "UPDATE portfolio_live_quotes SET captured_at='2026-10-13T16:00:00.000Z'"
        )
        r = self.row(
            portfolio.evaluate(self.db, "live", now=later, live_max_age_minutes=30), pid
        )
        self.assertEqual(r["data"]["source"], "snapshot")
        self.assertTrue(r["data"]["fallback"])


class Api(PortfolioCase):
    def setUp(self):
        super().setUp()
        # Pin the API's clock to the fixture's as-of instant.
        clock = self.enterContext(patch.object(portfolio, "datetime", wraps=datetime))
        clock.now.return_value = NOW

    def call(self, action, params):
        return {
            "portfolio": portfolio_api.show,
            "add": portfolio_api.add,
            "update": portfolio_api.update,
            "delete": portfolio_api.delete,
            "futures": portfolio_api.futures,
            "expiries": portfolio_api.expiries,
            "strikes": portfolio_api.strikes,
        }[action](self.db, CONFIG, params)

    def test_crud_returns_recalculated_portfolio(self):
        data = self.call(
            "add",
            dict(
                instrument_type="OPTION",
                option_con_id="1001",
                quantity="-2",
                broker="A",
            ),
        )
        pid = data["changed_id"]
        self.assertEqual(data["positions"][0]["underlying"], "CL")
        self.assertAlmostEqual(data["totals"]["cl_delta"], -0.5)
        data = self.call("update", dict(id=pid, quantity="+4", broker=""))
        self.assertAlmostEqual(data["totals"]["cl_delta"], 1.0)
        self.assertIsNone(data["positions"][0]["broker"])
        self.assertEqual(self.call("delete", dict(id=pid))["positions"], [])
        with self.assertRaises(ApiError) as error:
            self.call(
                "add",
                dict(instrument_type="FUTURE", future_con_id=str(CLX), quantity="1.5"),
            )
        self.assertEqual(error.exception.status, 400)
        with self.assertRaises(ApiError) as error:
            self.call("delete", dict(id=pid))
        self.assertEqual(error.exception.status, 404)

    def test_selectors_resolve_real_contracts(self):
        futures = self.call("futures", dict(product="CL"))["futures"]
        self.assertEqual(
            [f["code"] for f in futures], ["CLX26", "CLZ26"]
        )  # CLV26 expired
        self.assertEqual(
            [f["code"] for f in self.call("futures", dict(product="MCL"))["futures"]],
            ["MCLX26"],
        )
        expiries = self.call("expiries", dict(future=str(CLX)))["expiries"]
        self.assertEqual(
            [(e["trading_class"], e["expiry"]) for e in expiries],
            [("WL2", "20261014"), ("LO", "20261015")],
        )
        lo = next(e for e in expiries if e["trading_class"] == "LO")
        puts = self.call("strikes", dict(expiry_id=str(lo["id"]), right="P"))[
            "contracts"
        ]
        self.assertEqual(
            [(c["con_id"], c["strike"], c["delta"]) for c in puts],
            [(1002, 85.0, -0.30)],
        )

    def test_envelope_runner(self):
        import io
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path
        from unittest.mock import patch

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict("os.environ", {"OPTIONS_DB": str(Path(tmp) / "o.db")}),
        ):
            out = io.StringIO()
            with redirect_stdout(out):
                portfolio_api.main(["portfolio", '{"source":"live"}'])
            envelope = json.loads(out.getvalue())
            self.assertTrue(envelope["ok"])
            self.assertEqual(envelope["data"]["positions"], [])
            out = io.StringIO()
            with redirect_stdout(out):
                portfolio_api.main(["nope"])
            self.assertEqual(json.loads(out.getvalue())["status"], 404)


if __name__ == "__main__":
    unittest.main()
