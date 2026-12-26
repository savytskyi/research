"""CL ATM IV term structure (options/analytics/iv_term.py): synthetic Black-76 chains with known volatilities
for weekly and monthly expiries, quote-quality filters, constant-maturity IV, snapshot selection by CME session,
comparisons and the API route. No IBKR, no network."""

from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import tempfile
import unittest

from backend.markets.options import api
from backend.markets.options.analytics import iv_term
from backend.markets.options.analytics.session import Session
from backend.markets.options.analytics.snapshots import refresh_catalog
from backend.markets.options.rates import FixedRate, growth_factor
from backend.markets.options.store import OptionsStore
from backend.markets.options.volatility.calculator import black76_price
from backend.markets.options.volatility.pipeline import (
    SECONDS_PER_YEAR,
    VolatilitySettings,
    expiry_datetime,
)

RATE = 0.04
CLZ6, CLF7 = 2001, 2002
STRIKES = [80.0 + 0.5 * i for i in range(41)]  # 80 .. 100


def years_to(expiry, captured):
    return (
        expiry_datetime(expiry, VolatilitySettings()) - captured
    ).total_seconds() / SECONDS_PER_YEAR


class Chain:
    """Options database with CLZ6/CLF7 futures, weekly and monthly expiries, and runs priced off known vols."""

    opened = []

    def __init__(self, path=":memory:"):
        self.store = OptionsStore(path)
        self.db = Session(self.store)
        Chain.opened.append(self.db)
        self.expiries, self.contracts, self.run_id = {}, {}, 0
        with self.db:
            for con_id, local, last in (
                (CLZ6, "CLZ6", "20261120"),
                (CLF7, "CLF7", "20261218"),
            ):
                self.db.execute(
                    "INSERT INTO futures_contracts(con_id,symbol,local_symbol,exchange,currency,last_trade_date,"
                    "multiplier,trading_class,first_seen_at,last_seen_at) VALUES (?,'CL',?,'NYMEX','USD',?,1000,"
                    "'CL','t','t')",
                    (con_id, local, last),
                )

    def expiry(self, trading_class, expiry, future=CLZ6):
        key = (trading_class, expiry)
        if key in self.expiries:
            return self.expiries[key]
        with self.db:
            expiry_id = self.db.execute(
                "INSERT INTO option_expiries(underlying_con_id,trading_class,expiry,exchange,multiplier,first_seen_at,"
                "last_seen_at) VALUES (?,?,?,'NYMEX',1000,'t','t') RETURNING id",
                (future, trading_class, expiry),
            ).fetchone()[0]
            for strike in STRIKES:
                for right in "CP":
                    self.contracts[(expiry_id, strike, right)] = self.db.execute(
                        "INSERT INTO option_contracts(con_id,underlying_con_id,expiry_id,symbol,local_symbol,trading_class,"
                        'exchange,currency,expiry,strike,"right",multiplier,first_seen_at,last_seen_at) '
                        "VALUES (?,?,?,'CL',?,?,'NYMEX','USD',?,?,?,1000,'t','t') RETURNING id",
                        (
                            100_000 * expiry_id + int(strike * 10) * 2 + (right == "P"),
                            future,
                            expiry_id,
                            f"{trading_class} {right}{strike}",
                            trading_class,
                            expiry,
                            strike,
                            right,
                        ),
                    ).fetchone()[0]
        self.expiries[key] = (expiry_id, future)
        return self.expiries[key]

    def run(
        self,
        trading_date,
        legs,
        *,
        time="15:00:00",
        forward=90.1,
        status="ok",
        spread=0.02,
        overrides=None,
        futures=None,
    ):
        """legs: [(trading_class, expiry, vol, future)]; overrides: {(class, strike, right): {column: value}}."""
        stamp = f"{trading_date}T{time}.000Z"
        captured = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        prices = dict(futures or {CLZ6: forward, CLF7: forward - 1.0})
        with self.db:
            self.run_id = self.db.execute(  # id from the table's sequence
                "INSERT INTO option_snapshot_runs(symbol,exchange,started_at,finished_at,trading_date,status,"
                "selected_futures) VALUES ('CL','NYMEX',?,?,?,?,?) RETURNING id",
                (
                    stamp,
                    stamp,
                    trading_date,
                    status,
                    json.dumps([{"con_id": CLZ6}, {"con_id": CLF7}]),
                ),
            ).fetchone()[0]
            for con_id, price in prices.items():
                self.db.execute(
                    "INSERT INTO option_underlying_quotes(run_id,future_con_id,captured_at,market_data_type,bid,"
                    "ask,last) VALUES (?,?,?,1,?,?,?)",
                    (self.run_id, con_id, stamp, price - 0.01, price + 0.01, price),
                )
            batches = {}
            for trading_class, expiry, vol, future in legs:
                expiry_id, _ = self.expiry(trading_class, expiry, future)
                f = prices[future]
                years = years_to(expiry, captured)
                discount = (
                    1 / growth_factor("premium_paid_upfront", RATE, years)
                    if years > 0
                    else 1.0
                )
                for strike in STRIKES:
                    for right in "CP":
                        values = dict(bid=None, ask=None, market_data_type=1)
                        if vol is not None and years > 0:
                            mid = black76_price(f, strike, years, discount, vol, right)
                            if mid > 0.03:
                                values.update(
                                    bid=mid - spread / 2,
                                    ask=mid + spread / 2,
                                    model_iv=vol,
                                )
                        values.update(
                            (overrides or {}).get((trading_class, strike, right), {})
                        )
                        columns = dict(
                            run_id=self.run_id,
                            option_contract_id=self.contracts[
                                (expiry_id, strike, right)
                            ],
                            captured_at=stamp,
                            trading_date=trading_date,
                            underlying_con_id=future,
                            underlying_price=f,
                            status="complete",
                            **values,
                        )
                        batches.setdefault(tuple(columns), []).append(
                            tuple(columns.values())
                        )
            for (
                names,
                values,
            ) in (
                batches.items()
            ):  # one multi-row INSERT per column set (DuckDB: per-row is slow)
                marks = ",".join([f"({','.join('?' * len(names))})"] * len(values))
                self.db.execute(
                    f"INSERT INTO option_observations({','.join(names)}) VALUES {marks}",
                    [v for row in values for v in row],
                )
        refresh_catalog(self.db)
        return self.run_id


FULL = [
    ("ML2", "20261109", 0.60, CLZ6),
    ("WL2", "20261111", 0.58, CLZ6),
    ("LO2", "20261113", 0.55, CLZ6),
    ("LO", "20261117", 0.52, CLZ6),
    ("LO3", "20261120", 0.51, CLF7),
    ("LO", "20261216", 0.48, CLF7),
]
MONTHLY = [leg for leg in FULL if leg[0] == "LO"]


def tearDownModule():
    for db in Chain.opened:
        db.close()


def settings(**kw):
    return iv_term.TermSettings(**kw)


def curve_of(chain, run_id, **kw):
    run = next(r for r in iv_term.snapshot_runs(chain.db) if r["run_id"] == run_id)
    return iv_term.curve(chain.db, run, settings(**kw), FixedRate(RATE))


class AtmIvTests(unittest.TestCase):
    def setUp(self):
        self.c = Chain()

    def test_expected_move_formulas_and_filtered_same_strike_pair(self):
        expiry, fwd, vol = "20261117", 90.1, 0.52
        run = self.c.run(
            "2026-10-28",
            [("LO", expiry, vol, CLZ6)],
            forward=fwd,
            overrides={("LO", 90, "C"): {"bid": 8, "ask": 7}},
        )
        point = curve_of(self.c, run)["points"][0]
        self.assertAlmostEqual(
            point["implied_move"],
            fwd * (point["atm_iv"] / 100) * math.sqrt(point["years"]),
        )
        pair = point["straddle_move"]
        self.assertEqual(pair["strike"], 90.5)
        discount = math.exp(-RATE * point["years"])
        expected = sum(
            black76_price(fwd, 90.5, point["years"], discount, vol, right)
            for right in "CP"
        )
        self.assertAlmostEqual(pair["move"], expected)
        self.assertNotAlmostEqual(pair["move"], point["implied_move"])

    def test_straddle_move_unavailable_without_a_matched_pair(self):
        run = self.c.run(
            "2026-10-28",
            [("LO", "20261117", 0.52, CLZ6)],
            overrides={
                ("LO", strike, "C"): {"bid": None, "ask": None} for strike in STRIKES
            },
        )
        point = curve_of(self.c, run)["points"][0]
        self.assertIsNotNone(point["implied_move"])
        self.assertIsNone(point["straddle_move"])

    def test_recovers_known_vol_for_weekly_and_monthly_expiries(self):
        run = self.c.run("2026-11-06", FULL)
        points = {
            p["trading_class"] + p["expiry"]: p for p in curve_of(self.c, run)["points"]
        }
        for trading_class, expiry, vol, future in FULL:
            p = points[trading_class + f"{expiry[:4]}-{expiry[4:6]}-{expiry[6:]}"]
            self.assertEqual(p["status"], "ok", p)
            self.assertAlmostEqual(
                p["atm_iv"], 100 * vol, places=3
            )  # percent, not decimal
            self.assertEqual(p["future"], "CLZ6" if future == CLZ6 else "CLF7")
            self.assertAlmostEqual(
                p["ibkr_atm_iv"], 100 * vol, places=6
            )  # cross-check column
        self.assertEqual(
            (points["ML22026-11-09"]["kind"], points["ML22026-11-09"]["weekday"]),
            ("weekly", "Monday"),
        )
        self.assertEqual(
            (points["LO32026-11-20"]["kind"], points["LO32026-11-20"]["weekday"]),
            ("weekly", "Friday"),
        )
        self.assertEqual(
            (points["LO2026-11-17"]["kind"], points["LO2026-11-17"]["weekday"]),
            ("monthly", None),
        )
        dtes = [p["dte"] for p in curve_of(self.c, run)["points"]]
        self.assertEqual(dtes, sorted(dtes))

    def test_dte_is_exact_time_to_the_1430_new_york_cutoff(self):
        run = self.c.run("2026-11-06", [("LO", "20261117", 0.5, CLZ6)], time="15:00:00")
        p = curve_of(self.c, run)["points"][0]
        # 2026-11-17 14:30 EST = 19:30 UTC; captured 2026-11-06 15:00 UTC -> 11 days 4.5 hours
        self.assertAlmostEqual(p["dte"], 11 + 4.5 / 24, places=6)

    def test_missing_quotes_are_a_gap_not_an_observation(self):
        legs = FULL[:2] + [("LO2", "20261113", None, CLZ6)] + FULL[3:]
        c = curve_of(self.c, self.c.run("2026-11-06", legs))
        gap = next(p for p in c["points"] if p["trading_class"] == "LO2")
        self.assertEqual(
            (gap["status"], gap["quality"], gap["atm_iv"]),
            ("no_atm_quote", "invalid", None),
        )
        self.assertNotIn(
            "2026-11-13", [leg["expiry"] for leg in c["constant_maturity"]["7"]["legs"]]
        )

    def test_crossed_and_zero_bid_atm_quotes_fall_back_and_are_flagged(self):
        # F = 90.1: bracketing strikes 90 (put) and 90.5 (call). Both sides at 90.5 crossed -> single strike.
        over = {
            ("LO", 90.5, "C"): dict(bid=2.0, ask=1.0),
            ("LO", 90.5, "P"): dict(bid=0.0, ask=1.0),
        }
        p = curve_of(
            self.c,
            self.c.run("2026-11-06", [("LO", "20261117", 0.5, CLZ6)], overrides=over),
        )["points"][0]
        self.assertEqual((p["atm_method"], p["quality"]), ("single_strike", "degraded"))
        self.assertIn("single_strike", p["flags"])
        self.assertEqual(p["quote_exclusions"].get("crossed"), 1)
        self.assertEqual(p["quote_exclusions"].get("zero_bid"), 1)
        self.assertAlmostEqual(p["atm_iv"], 50.0, places=2)

    def test_wide_atm_spread_stale_quote_and_delayed_data_degrade(self):
        p = curve_of(
            self.c,
            self.c.run("2026-11-06", [("LO", "20261117", 0.5, CLZ6)], spread=0.9),
        )["points"][0]
        self.assertIn("wide_atm_spread", p["flags"])
        old = (
            (datetime(2026, 11, 6, 15, tzinfo=timezone.utc) - timedelta(minutes=8))
            .isoformat()
            .replace("+00:00", "Z")
        )
        over = {
            ("LO", 90.0, "P"): dict(last_tick_at=old),
            ("LO", 90.5, "C"): dict(market_data_type=3),
        }
        p = curve_of(
            self.c,
            self.c.run("2026-11-06", [("LO", "20261117", 0.5, CLZ6)], overrides=over),
            max_atm_quote_age_seconds=300,
        )["points"][0]
        self.assertEqual(p["quality"], "degraded")
        self.assertIn("stale_atm_quote", p["flags"])
        self.assertIn("delayed", p["flags"])

    def test_options_within_the_last_hour_are_expired(self):
        run = self.c.run(
            "2026-11-06",
            [("LO1", "20261106", 0.7, CLZ6), ("NL2", "20261110", 0.6, CLZ6)],
            time="18:45:00",
        )
        points = {p["trading_class"]: p for p in curve_of(self.c, run)["points"]}
        # 18:45 UTC = 13:45 New York: 45 minutes before the 14:30 cut-off, under the 1 h minimum.
        self.assertEqual(
            (points["LO1"]["status"], points["LO1"]["atm_iv"]),
            ("options_expired", None),
        )
        run = self.c.run(
            "2026-11-09", [("NL2", "20261110", 0.6, CLZ6)], time="15:00:00"
        )
        p = curve_of(self.c, run)["points"][0]
        self.assertLess(p["dte"], 2)
        self.assertIn("near_expiry", p["flags"])


class ConstantMaturityTests(unittest.TestCase):
    def setUp(self):
        self.c = Chain()
        self.run = self.c.run("2026-11-06", FULL)
        self.curve = curve_of(self.c, self.run)

    def test_total_variance_interpolation_between_bracketing_expiries(self):
        block = self.curve["constant_maturity"]["7"]
        self.assertEqual(block["status"], "ok")
        legs = [leg["expiry"] for leg in block["legs"]]
        below = max(
            (p for p in self.curve["points"] if p["dte"] <= 7 and p["dte"] >= 2),
            key=lambda p: p["dte"],
        )
        above = min(
            (p for p in self.curve["points"] if p["dte"] >= 7), key=lambda p: p["dte"]
        )
        self.assertEqual(legs, [below["expiry"], above["expiry"]])
        w1, w2 = (
            (below["atm_iv"] / 100) ** 2 * below["dte"],
            (above["atm_iv"] / 100) ** 2 * above["dte"],
        )
        expected = 100 * math.sqrt(
            (w1 + (w2 - w1) * (7 - below["dte"]) / (above["dte"] - below["dte"])) / 7
        )
        self.assertAlmostEqual(block["value"], expected, places=9)

    def test_no_extrapolation_beyond_the_curve(self):
        block = self.curve["constant_maturity"][
            "90"
        ]  # last expiry ~40 DTE: 90D not bracketed, too far to hold flat
        self.assertEqual((block["status"], block["value"]), ("not_bracketed", None))

    def test_shared_expiry_date_prefers_the_monthly(self):
        c = Chain()
        run = c.run(
            "2026-11-06",
            [
                ("LO", "20261117", 0.50, CLZ6),
                ("NL3", "20261117", 0.70, CLF7),
                ("LO", "20261216", 0.50, CLF7),
            ],
        )
        block = curve_of(c, run)["constant_maturity"]["30"]
        self.assertEqual([leg["trading_class"] for leg in block["legs"]], ["LO", "LO"])
        self.assertAlmostEqual(block["value"], 50.0, places=3)

    def test_monthly_only_snapshot_flags_wide_bracket(self):
        c = Chain()
        run = c.run("2026-11-06", [("LO1", "20261109", 0.6, CLZ6)] + MONTHLY)
        block = curve_of(c, run)["constant_maturity"]["30"]
        self.assertEqual(block["status"], "ok")
        self.assertIn(
            "wide_bracket",
            curve_of(c, run, wide_bracket_min_days=7)["constant_maturity"]["7"][
                "flags"
            ],
        )

    def test_shape(self):
        s = iv_term.shape([(7, 60.0), (30, 52.0), (90, 45.0)], 1.0)
        self.assertEqual((s["shape"], s["short"], s["long"]), ("inverted", 7, 90))
        self.assertEqual(
            iv_term.shape([(7, 40.0), (30, None), (90, 44.0)], 1.0)["shape"], "upward"
        )
        self.assertEqual(
            iv_term.shape([(7, 40.0), (30, 42.0), (90, 44.0)], 1.0)["shape"], "upward"
        )
        self.assertEqual(
            iv_term.shape([(7, None), (30, 45.0), (90, 45.5)], 1.0)["shape"], "flat"
        )
        self.assertEqual(
            iv_term.shape([(7, 45.0), (30, 45.6), (90, 45.2)], 1.0)["shape"], "flat"
        )

    def test_shape_humped(self):
        # Production audit curve 2026-11-12: 7D 40.6, 30D 47.9, 90D 44.7 was labelled "upward".
        s = iv_term.shape(
            [(7, 40.6), (14, 44.0), (30, 47.9), (60, 46.1), (90, 44.7)], 1.0
        )
        self.assertEqual(
            (s["shape"], s["peak"], s["short"], s["long"]), ("humped", 30, 7, 90)
        )
        self.assertAlmostEqual(s["excess"], 3.2)
        self.assertAlmostEqual(s["slope"], 4.1)
        self.assertEqual(
            iv_term.shape([(7, 40.6), (30, 47.9), (90, 44.7)], 1.0)["peak"], 30
        )
        # middle under threshold above the higher endpoint: still a slope, not a hump
        self.assertEqual(
            iv_term.shape([(7, 40.0), (30, 44.5), (90, 44.0)], 1.0)["shape"], "upward"
        )
        self.assertEqual(
            iv_term.shape([(7, 50.0), (30, 46.0), (90, 49.0)], 1.0)["shape"], "dipped"
        )
        self.assertEqual(
            iv_term.shape([(7, 50.0), (30, 46.0), (90, 49.0)], 1.0)["trough"], 30
        )
        self.assertEqual(
            iv_term.shape([(7, 40.0), (90, 44.0)], 1.0)["shape"], "upward"
        )  # no middle tenor
        self.assertEqual(
            iv_term.shape([(7, None), (30, 45.0), (90, None)], 1.0)["status"],
            "insufficient",
        )


class SnapshotSelectionTests(unittest.TestCase):
    def setUp(self):
        self.c = Chain()
        self.week = self.c.run("2026-10-30", MONTHLY, forward=88.0)
        self.full_early = self.c.run("2026-11-05", FULL, time="14:50:00")
        self.narrow_late = self.c.run("2026-11-05", MONTHLY, time="19:30:00")
        self.failed = self.c.run("2026-11-06", FULL, time="14:00:00", status="failed")
        self.latest = self.c.run(
            "2026-11-06", [(k, e, v + 0.02, f) for k, e, v, f in FULL], time="18:45:00"
        )

    def result(self, **kw):
        return iv_term.term_structure(self.c.db, FixedRate(RATE), settings(), **kw)

    def test_daily_snapshot_prefers_the_full_chain_and_failed_runs_never_count(self):
        out = self.result()
        self.assertEqual(out["latest"]["run_id"], self.latest)
        cmp = {c["key"]: c for c in out["comparisons"]}
        self.assertEqual(
            cmp["-1"]["run_id"], self.full_early
        )  # full chain beats the later monthly-only run
        self.assertEqual(
            cmp["-5"]["run_id"], self.week
        )  # 5 CME sessions before 11-06 = 10-30
        self.assertEqual(cmp["-5"]["requested"]["trading_date"], "2026-10-30")
        self.assertNotIn(self.failed, [r["run_id"] for r in out["runs"]])

    def test_missing_date_is_reported_never_substituted(self):
        out = self.result(compare=["-2", "-3"])  # 11-04 and 11-03: no snapshots
        for c in out["comparisons"]:
            self.assertEqual(c["status"], "missing")
            self.assertNotIn("points", c)
            self.assertEqual(
                c["nearest_earlier"], dict(trading_date="2026-10-30", run_id=self.week)
            )

    def test_session_count_skips_cme_holidays(self):
        self.assertEqual(
            iv_term.sessions_back("2026-11-27", 1), "2026-11-25"
        )  # Thanksgiving 11-26
        self.assertEqual(
            iv_term.sessions_back("2026-11-09", 1), "2026-11-06"
        )  # weekend

    def test_changes_same_expiry_and_same_maturity(self):
        out = self.result()
        point = next(
            p
            for p in out["latest"]["points"]
            if p["trading_class"] == "LO" and p["expiry"] == "2026-11-17"
        )
        self.assertAlmostEqual(point["changes"]["-1"]["same_expiry"], 2.0, places=3)
        self.assertAlmostEqual(point["changes"]["-5"]["same_expiry"], 2.0, places=3)
        weekly = next(p for p in out["latest"]["points"] if p["trading_class"] == "WL2")
        self.assertIsNone(
            weekly["changes"]["-5"]["same_expiry"]
        )  # monthly-only comparison: no such weekly
        self.assertIsNotNone(weekly["changes"]["-1"]["same_expiry"])

    def test_summary_spreads_changes_and_units(self):
        out = self.result()
        tenors = {t["days"]: t for t in out["summary"]["tenors"]}
        self.assertTrue(
            all(40 < (t["value"] or 50) < 80 for t in tenors.values())
        )  # percent
        spread = next(s for s in out["summary"]["spreads"] if s["id"] == "7-30")
        if tenors[7]["value"] is not None and tenors[30]["value"] is not None:
            self.assertAlmostEqual(
                spread["value"], tenors[7]["value"] - tenors[30]["value"], places=12
            )
        self.assertAlmostEqual(
            out["summary"]["thirty_day_change_week"]["value"],
            tenors[30]["value"] - tenors[30]["previous_week"],
            places=12,
        )
        self.assertEqual(
            out["summary_basis"]["previous_week"]["trading_date"], "2026-10-30"
        )

    def test_selected_run_and_unknown_run(self):
        out = self.result(run_id=self.full_early, compare=["-1"])
        self.assertEqual(out["latest"]["trading_date"], "2026-11-05")
        self.assertEqual(out["comparisons"][0]["status"], "missing")  # 11-04
        with self.assertRaises(LookupError):
            self.result(run_id=self.failed)

    def test_replay_rejects_later_day_and_explicit_run(self):
        out = self.result(run_id=self.full_early, compare=["2026-11-06"])
        later = next(run for run in out["runs"] if run["trading_date"] == "2026-11-06")
        out = self.result(
            run_id=self.full_early, compare=["2026-11-06", f"run:{later['run_id']}"]
        )
        self.assertEqual(
            [c["reason"] for c in out["comparisons"]],
            ["after_current_capture", "after_current_capture"],
        )

    def test_comparison_equal_to_latest_is_not_drawn_twice(self):
        out = self.result(compare=["2026-11-06"])
        self.assertEqual(
            (out["comparisons"][0]["status"], out["comparisons"][0]["reason"]),
            ("missing", "same_as_latest"),
        )

    def test_percentiles_need_enough_history(self):
        out = self.result()
        self.assertEqual(out["percentiles"]["30"]["status"], "insufficient_history")
        out = iv_term.term_structure(
            self.c.db, FixedRate(RATE), settings(percentile_min_observations=3)
        )
        block = out["percentiles"]["30"]
        self.assertEqual((block["status"], block["observations"]), ("ok", 3))
        self.assertEqual(
            block["percentile"], 100 * 2.5 / 3
        )  # highest of three daily values

    def test_ovx_is_reported_separately_with_its_own_date(self):
        out = iv_term.term_structure(
            self.c.db,
            FixedRate(RATE),
            settings(),
            ovx={"2026-11-05": 60.0, "2026-10-30": 55.0},
        )
        self.assertEqual(
            out["ovx"]["latest"], dict(date="2026-11-05", value=60.0, same_date=False)
        )
        self.assertEqual(
            out["ovx"]["comparisons"]["-5"],
            dict(date="2026-10-30", value=55.0, same_date=True),
        )
        self.assertNotIn("ovx", json.dumps(out["latest"]["points"]))


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "options.sqlite3"
        c = Chain(self.path)
        c.run("2026-11-05", FULL)
        c.run("2026-11-06", FULL)
        c.db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_route_and_validation(self):
        data = api.run(
            "iv-term-structure", {"compare": "-1,2026-11-05"}, db_path=self.path
        )
        self.assertEqual(data["status"], "ok")
        self.assertIn("Not OVX", data["note"])
        self.assertEqual([c["status"] for c in data["comparisons"]], ["ok", "ok"])
        for bad in ("-0", "-61", "yesterday", "2026-13-01", "-1,-2,-3,-4,-5"):
            with self.assertRaises(api.ApiError) as ctx:
                api.run("iv-term-structure", {"compare": bad}, db_path=self.path)
            self.assertEqual(ctx.exception.status, 400)
        with self.assertRaises(api.ApiError) as ctx:
            api.run("iv-term-structure", {"run": "999"}, db_path=self.path)
        self.assertEqual(ctx.exception.status, 404)

    def test_explicit_non_cl_product_uses_its_own_term_metadata(self):
        data = api.run("iv-term-structure", {"symbol": "NG"}, db_path=self.path)
        self.assertEqual(data["status"], "no_data")
        self.assertIn("NG futures options", data["note"])
        self.assertEqual(data["ovx_status"]["status"], "disabled")

    def test_recovered_negative_run_ids_are_accepted(self):
        # Runs recovered from archived generations carry negative ids (maintenance/history_recovery).
        with self.assertRaises(api.ApiError) as ctx:
            api.run("iv-term-structure", {"run": "-7"}, db_path=self.path)
        self.assertEqual(ctx.exception.status, 404)  # validated, then simply unknown
        data = api.run("iv-term-structure", {"compare": "run:-7"}, db_path=self.path)
        self.assertEqual(data["status"], "ok")
        self.assertNotEqual(data["comparisons"][0]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
