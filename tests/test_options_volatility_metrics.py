"""Volatility trading metrics: RV, annualization, constant-maturity IV, IV rank/percentile, vol-of-vol,
25-delta skew (delta interpolation, call/put selection, risk-reversal sign), sparse/missing chains and the
published metrics block. No IBKR or network access.
"""

from datetime import date, datetime, timedelta
import json
import math
from pathlib import Path
import statistics
import tempfile
import unittest

from backend.storage.path_io import atomic_write_bytes, read_data_bytes
from backend.markets.options.duck import OneShot
from backend.markets.options.store import OptionsStore
from backend.markets.options.volatility import metrics as m
from backend.markets.options.volatility.calculator import black76_price
from backend.markets.options.volatility.publish import build
from backend.markets.options.volatility.skew import SkewPolicy, skew, smile, wing_iv
from backend.markets.options.volatility.store import VolatilityStore
from backend.markets.options.volatility.trading import (
    daily_runs,
    focus_point,
    local_symbol,
)
from backend.markets.pricing.cme_calendar import is_session, previous_session

SQRT252 = math.sqrt(252)


def sessions(end, count):
    """``count`` consecutive CME settlement sessions ending at ``end`` (inclusive), oldest first."""
    day, out = date.fromisoformat(end), []
    while not is_session(day):
        day -= timedelta(days=1)
    while len(out) < count:
        out.insert(0, day)
        day = previous_session(day)
    return out


def series_from_returns(days, returns, start=80.0):
    prices = [start]
    for r in returns:
        prices.append(prices[-1] * math.exp(r))
    return [(d.isoformat(), p) for d, p in zip(days, prices)]


class RealizedVolatilityTests(unittest.TestCase):
    def test_annualization_uses_252_trading_days_in_percent(self):
        self.assertAlmostEqual(m.annualize(0.01), 100 * 0.01 * SQRT252)
        self.assertAlmostEqual(
            m.annualize(0.01, trading_days=365), 100 * 0.01 * math.sqrt(365)
        )

    def test_rv_matches_hand_calculation(self):
        returns = [0.01, -0.02, 0.015, 0.0, -0.005]
        days = sessions("2026-10-09", 6)
        rv = m.realized_volatility(series_from_returns(days, returns), 5)
        self.assertEqual(rv["status"], "ok")
        self.assertAlmostEqual(rv["value"], statistics.stdev(returns) * SQRT252 * 100)
        self.assertEqual(
            (rv["start"], rv["end"]), (days[0].isoformat(), days[-1].isoformat())
        )

    def test_sample_sd_removes_the_mean(self):
        # A steady 1%/day trend has no dispersion: RV is 0, not 15.9%.
        days = sessions("2026-10-09", 21)
        self.assertAlmostEqual(
            m.realized_volatility(series_from_returns(days, [0.01] * 20), 20)["value"],
            0.0,
        )

    def test_windows_use_the_latest_returns(self):
        returns = [0.05, -0.05] * 10 + [0.01, -0.01] * 3  # calm last 6 returns
        days = sessions("2026-10-09", len(returns) + 1)
        result = m.realized_set(series_from_returns(days, returns), (5, 20))
        self.assertAlmostEqual(
            result["rv5"]["value"], statistics.stdev(returns[-5:]) * SQRT252 * 100
        )
        self.assertAlmostEqual(
            result["rv20"]["value"], statistics.stdev(returns[-20:]) * SQRT252 * 100
        )
        self.assertLess(result["rv5"]["value"], result["rv20"]["value"])

    def test_insufficient_history_is_explicit_not_zero(self):
        days = sessions("2026-10-09", 10)
        rv = m.realized_volatility(series_from_returns(days, [0.01] * 9), 20)
        self.assertEqual(
            (rv["status"], rv["value"], rv["observations"], rv["required"]),
            ("insufficient_history", None, 10, 21),
        )
        self.assertEqual(m.realized_volatility([], 20)["status"], "no_settlements")

    def test_missing_session_breaks_the_window(self):
        days = sessions("2026-10-09", 22)
        series = series_from_returns(days, [0.01, -0.01] * 10 + [0.02])
        del series[-5]  # one missing settlement inside the window
        rv = m.realized_volatility(series, 20)
        self.assertEqual((rv["status"], rv["value"]), ("gap", None))
        self.assertEqual(rv["observations"], 4)

    def test_weekends_and_exchange_holidays_are_consecutive_sessions(self):
        # Thu 2026-04-02 -> Mon 2026-04-06 spans Good Friday and a weekend: still one return.
        days = sessions("2026-04-08", 6)
        self.assertIn(date(2026, 4, 2), days)
        self.assertNotIn(date(2026, 4, 3), days)
        self.assertEqual(
            m.realized_volatility(
                series_from_returns(days, [0.01, -0.01] * 2 + [0.0]), 5
            )["status"],
            "ok",
        )

    def test_as_of_uses_only_prior_settlements_and_flags_stale(self):
        days = sessions("2026-10-12", 22)
        series = series_from_returns(
            days, [0.01, -0.01] * 10 + [0.5]
        )  # huge move ON the as-of date
        known = m.realized_volatility(series, 20, as_of="2026-10-12")
        self.assertEqual(known["status"], "ok")
        self.assertEqual(known["end"], "2026-10-09")
        self.assertAlmostEqual(
            known["value"], statistics.stdev([0.01, -0.01] * 10) * SQRT252 * 100
        )
        stale = m.realized_volatility(
            series[:-2], 20, as_of="2026-10-12"
        )  # last settlement 2026-10-08
        self.assertEqual(
            (stale["status"], stale["value"], stale["expected"]),
            ("stale", None, "2026-10-09"),
        )

    def test_non_positive_settlement_is_not_a_return(self):
        days = sessions("2026-10-09", 6)
        series = series_from_returns(days, [0.01] * 5)
        series[2] = (series[2][0], -1.0)
        self.assertEqual(
            m.realized_volatility(series, 5)["status"], "non_positive_price"
        )

    def test_iv_minus_rv_and_ratio(self):
        self.assertEqual(m.iv_minus_rv(45.0, 30.0), (15.0, 1.5))
        self.assertEqual(m.iv_minus_rv(45.0, None), (None, None))
        self.assertEqual(m.iv_minus_rv(None, 30.0), (None, None))
        self.assertEqual(m.iv_minus_rv(45.0, 0.0), (45.0, None))


class ConstantMaturityTests(unittest.TestCase):
    def test_interpolates_linearly_in_total_variance(self):
        result = m.constant_maturity([(10, 50.0), (40, 40.0)], 30)
        w = 0.25 * 10 + (0.16 * 40 - 0.25 * 10) * (30 - 10) / 30
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["value"], 100 * math.sqrt(w / 30))
        self.assertEqual(result["legs"], [10, 40])

    def test_near_expiry_points_are_ignored_and_short_end_held_flat_only_nearby(self):
        result = m.constant_maturity(
            [(2.3, 80.0), (35.0, 45.0), (64.0, 44.0)], 30, min_dte=7, max_flat_days=10
        )
        self.assertEqual(
            (result["status"], result["value"], result["flags"]),
            ("ok", 45.0, ["flat_short_end"]),
        )
        far = m.constant_maturity(
            [(2.3, 80.0), (45.0, 45.0)], 30, min_dte=7, max_flat_days=10
        )
        self.assertEqual((far["status"], far["value"]), ("not_bracketed", None))

    def test_invalid_points_are_skipped(self):
        self.assertEqual(
            m.constant_maturity([(20, None), (40, None)], 30)["status"],
            "no_eligible_expiry",
        )


class RankPercentileTests(unittest.TestCase):
    def history(self, values, end="2026-10-09"):
        return [(d.isoformat(), v) for d, v in zip(sessions(end, len(values)), values)]

    def test_rank_and_percentile_hand_example(self):
        history = self.history([30, 40, 50, 20, 35])
        result = m.rank_and_percentile(history, as_of="2026-10-09", min_observations=5)
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["rank"], 100 * (35 - 20) / (50 - 20))
        self.assertAlmostEqual(
            result["percentile"], 100 * (2 + 0.5) / 5
        )  # 30, 20 below; itself half
        self.assertEqual(
            (result["min"], result["max"], result["observations"]), (20, 50, 5)
        )

    def test_ties_count_half(self):
        result = m.rank_and_percentile(
            self.history([40, 40, 30, 40]), as_of="2026-10-09"
        )
        self.assertAlmostEqual(result["percentile"], 100 * (1 + 0.5 * 3) / 4)

    def test_window_and_insufficient_history(self):
        history = self.history(
            list(range(10, 310)), end="2026-10-09"
        )  # 300 sessions, ~14 months
        one_year = m.rank_and_percentile(
            history, as_of="2026-10-09", days=365, min_observations=200
        )
        everything = m.rank_and_percentile(
            history, as_of="2026-10-09", min_observations=60
        )
        self.assertLess(one_year["observations"], everything["observations"])
        self.assertGreater(one_year["start"], everything["start"])
        self.assertAlmostEqual(one_year["rank"], 100.0)
        short = m.rank_and_percentile(
            history[-50:], as_of="2026-10-09", days=365, min_observations=200
        )
        self.assertEqual(
            (
                short["status"],
                short["rank"],
                short["percentile"],
                short["observations"],
            ),
            ("insufficient_history", None, None, 50),
        )

    def test_no_current_value_or_flat_history(self):
        history = self.history([30, 31, None])
        self.assertEqual(
            m.rank_and_percentile(history, as_of="2026-10-09")["status"],
            "no_current_value",
        )
        flat = m.rank_and_percentile(self.history([30, 30, 30]), as_of="2026-10-09")
        self.assertEqual(
            (flat["status"], flat["rank"], flat["percentile"]),
            ("flat_history", None, 50.0),
        )


class VolOfVolTests(unittest.TestCase):
    def test_constant_and_known_iv_changes(self):
        days = sessions("2026-10-09", 21)
        self.assertAlmostEqual(
            m.vol_of_vol([(d, 40.0) for d in days], 20)["value"], 0.0
        )
        values = [40.0 * math.exp(0.03 * (-1) ** i) for i in range(21)]
        result = m.vol_of_vol(list(zip(days, values)), 20)
        logs = [math.log(b / a) for a, b in zip(values, values[1:])]
        self.assertAlmostEqual(result["value"], statistics.stdev(logs) * SQRT252 * 100)
        self.assertAlmostEqual(
            result["points"],
            statistics.stdev([b - a for a, b in zip(values, values[1:])]),
        )

    def test_insufficient_and_gaps(self):
        days = sessions("2026-10-09", 21)
        self.assertEqual(
            m.vol_of_vol([(d, 40.0) for d in days[:10]], 20)["status"],
            "insufficient_history",
        )
        gapped = [(d, 40.0) for d in days]
        gapped[10] = (gapped[10][0], None)
        self.assertEqual(m.vol_of_vol(gapped, 20)["status"], "gap")
        self.assertEqual(
            m.vol_of_vol([(d, 40.0) for d in days], 20, as_of="2026-10-12")["status"],
            "no_current_value",
        )


# Skew ------------------------------------------------------------------------------------------------
F, T, RATE = 90.0, 0.1, 0.04
GROWTH = math.exp(RATE * T)
STRIKES = [round(50 + 0.5 * i, 2) for i in range(161)]  # 50 .. 130 by 0.5


def chain(vol_of_strike, strikes=STRIKES, forward=F):
    """Stored diagnostics.chain rows [strike, call mid, put mid, call reason, put reason]."""
    discount = 1 / GROWTH
    return [
        [
            k,
            black76_price(forward, k, T, discount, vol_of_strike(k), "C"),
            black76_price(forward, k, T, discount, vol_of_strike(k), "P"),
            None,
            None,
        ]
        for k in strikes
    ]


def point(rows, atm=None, quality="good"):
    return dict(
        future_price=F,
        time_to_expiry_years=T,
        growth_factor=GROWTH,
        atm_volatility=atm,
        quality=quality,
        diagnostics=dict(chain=rows),
        future_con_id=1,
        future_local_symbol="CLZ6",
    )


class SkewTests(unittest.TestCase):
    def test_flat_smile_has_zero_risk_reversal_and_butterfly(self):
        result = skew(point(chain(lambda k: 0.40), atm=40.0))
        self.assertEqual(result["status"], "ok")
        self.assertAlmostEqual(result["put_iv"], 40.0, places=3)
        self.assertAlmostEqual(result["call_iv"], 40.0, places=3)
        self.assertAlmostEqual(result["risk_reversal"], 0.0, places=3)
        self.assertAlmostEqual(result["butterfly"], 0.0, places=3)

    def test_risk_reversal_sign_convention(self):
        put_skew = skew(
            point(chain(lambda k: 0.40 + 0.5 * (F - k) / F), atm=40.0)
        )  # low strikes richer
        call_skew = skew(
            point(chain(lambda k: 0.40 + 0.5 * (k - F) / F), atm=40.0)
        )  # high strikes richer
        self.assertLess(put_skew["risk_reversal"], -1.0)
        self.assertGreater(put_skew["put_iv"], put_skew["call_iv"])
        self.assertGreater(call_skew["risk_reversal"], 1.0)
        self.assertAlmostEqual(
            put_skew["risk_reversal"], put_skew["call_iv"] - put_skew["put_iv"]
        )

    def test_butterfly_positive_for_a_convex_smile(self):
        result = skew(point(chain(lambda k: 0.40 + 2.0 * ((k - F) / F) ** 2), atm=40.0))
        self.assertGreater(result["butterfly"], 0.5)
        self.assertAlmostEqual(
            result["butterfly"], (result["call_iv"] + result["put_iv"]) / 2 - 40.0
        )

    def test_delta_interpolation_between_bracketing_strikes(self):
        points = [
            dict(strike=100.0, right="C", iv=0.40, delta=0.30),
            dict(strike=105.0, right="C", iv=0.50, delta=0.20),
        ]
        iv, status, bracket = wing_iv(points, "C", 0.25)
        self.assertEqual(status, "ok")
        self.assertAlmostEqual(iv, 0.45)
        self.assertEqual([b[0] for b in bracket], [100.0, 105.0])
        puts = [
            dict(strike=80.0, right="P", iv=0.50, delta=-0.20),
            dict(strike=85.0, right="P", iv=0.44, delta=-0.32),
        ]
        iv, status, _ = wing_iv(puts, "P", 0.25)  # put |delta| falls as strike falls
        self.assertAlmostEqual(iv, 0.44 + (0.32 - 0.25) / (0.32 - 0.20) * (0.50 - 0.44))

    def test_no_extrapolation_and_sparse_or_inconsistent_wings(self):
        near = [
            dict(strike=95.0, right="C", iv=0.4, delta=0.45),
            dict(strike=97.0, right="C", iv=0.4, delta=0.35),
        ]
        self.assertEqual(
            wing_iv(near, "C", 0.25)[1], "not_bracketed"
        )  # wing never reaches 25 delta
        sparse = [
            dict(strike=92.0, right="C", iv=0.4, delta=0.40),
            dict(strike=110.0, right="C", iv=0.4, delta=0.10),
        ]
        self.assertEqual(
            wing_iv(sparse, "C", 0.25, max_delta_gap=0.2)[1], "sparse_strikes"
        )
        bumpy = [
            dict(strike=92.0, right="C", iv=0.4, delta=0.40),
            dict(strike=94.0, right="C", iv=0.4, delta=0.42),
            dict(strike=100.0, right="C", iv=0.4, delta=0.20),
        ]
        self.assertEqual(wing_iv(bumpy, "C", 0.25)[1], "non_monotonic_delta")
        self.assertEqual(wing_iv(near[:1], "C", 0.25)[1], "not_bracketed")

    def test_only_otm_options_are_used(self):
        rows = chain(lambda k: 0.40)
        for row in rows:  # garbage ITM prices must never enter the smile
            if row[0] < F:
                row[1] = row[1] * 3
            elif row[0] > F:
                row[2] = row[2] * 3
        points = smile(rows, F, T, GROWTH)
        self.assertTrue(all(p["strike"] <= F for p in points if p["right"] == "P"))
        self.assertTrue(all(p["strike"] >= F for p in points if p["right"] == "C"))
        self.assertTrue(all(p["delta"] < 0 for p in points if p["right"] == "P"))
        self.assertTrue(all(p["delta"] > 0 for p in points if p["right"] == "C"))
        self.assertAlmostEqual(
            skew(point(rows, atm=40.0))["risk_reversal"], 0.0, places=3
        )

    def test_sparse_and_missing_chains(self):
        self.assertEqual(skew(point([], atm=40.0))["status"], "no_smile")
        self.assertEqual(
            skew(dict(point([], atm=40.0), diagnostics={}))["status"], "no_smile"
        )
        invalid = skew(point(chain(lambda k: 0.4), atm=None, quality="invalid"))
        self.assertEqual(
            (invalid["status"], invalid["risk_reversal"]), ("invalid_curve", None)
        )
        puts_only = [
            [k, None, p, "missing_quote", None] for k, _, p, *_ in chain(lambda k: 0.4)
        ]
        result = skew(point(puts_only, atm=40.0))
        self.assertEqual(
            (result["status"], result["put_status"], result["call_status"]),
            ("partial", "ok", "not_bracketed"),
        )
        self.assertIsNone(result["risk_reversal"])
        # Quotes missing around 25 delta on the call side: the bracket is too wide to interpolate.
        holes = [
            [k, None if 93 < k < 112 else c, p, None, None]
            for k, c, p, *_ in chain(lambda k: 0.4)
        ]
        self.assertEqual(
            skew(point(holes, atm=40.0), SkewPolicy(max_delta_gap=0.1))["call_status"],
            "sparse_strikes",
        )
        no_atm = skew(point(chain(lambda k: 0.4), atm=None))
        self.assertEqual((no_atm["status"], no_atm["butterfly"]), ("no_atm", None))
        self.assertIsNotNone(no_atm["risk_reversal"])


# Publishing --------------------------------------------------------------------------------------------
class TradingHelpersTests(unittest.TestCase):
    def test_local_symbol_and_focus_selection(self):
        self.assertEqual(local_symbol("CLZ26"), "CLZ6")
        points = [dict(dte=2.3, n=1), dict(dte=35.0, n=2), dict(dte=64.0, n=3)]
        self.assertEqual(focus_point(points, 7)["n"], 2)
        self.assertIsNone(focus_point(points[:1], 7))

    def test_daily_runs_keep_last_per_date_and_superseding_recalculation(self):
        runs = [
            dict(
                id=1,
                snapshot_run_id=10,
                as_of="2026-10-08T15:00Z",
                trading_date="2026-10-08",
            ),
            dict(
                id=2,
                snapshot_run_id=11,
                as_of="2026-10-08T18:00Z",
                trading_date="2026-10-08",
            ),
            dict(
                id=3,
                snapshot_run_id=12,
                as_of="2026-10-09T15:00Z",
                trading_date="2026-10-09",
            ),
            dict(
                id=4,
                snapshot_run_id=11,
                as_of="2026-10-08T18:00Z",
                trading_date="2026-10-08",
            ),
        ]
        self.assertEqual(
            [
                r["id"]
                for r in daily_runs(sorted(runs, key=lambda r: (r["as_of"], r["id"])))
            ],
            [4, 3],
        )


class PublishedMetricsTests(unittest.TestCase):
    """Stored runs and settlement history -> the ``metrics`` block of volatility_cl.json."""

    TRADING_DATE = "2026-10-13"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "options.sqlite3")
        self.vstore = VolatilityStore(self.store)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def add_run(self, trading_date, atm_by_contract, con_ids=None, quality=None):
        run_id = self.vstore.start_run("CL", None, "vix-style-1", {})
        points = []
        for rank, (symbol, dte, atm) in enumerate(atm_by_contract, 1):
            con_id = (con_ids or {}).get(symbol, rank)
            with OneShot(self.store):
                OneShot(self.store).execute(
                    "INSERT OR IGNORE INTO futures_contracts(con_id, symbol, local_symbol, exchange, currency, "
                    "last_trade_date, first_seen_at, last_seen_at) VALUES (?, 'CL', ?, 'NYMEX', 'USD', '20261120', 'x', 'x')",
                    (con_id, symbol),
                )
            points.append(
                dict(
                    tenor_rank=rank,
                    future_con_id=con_id,
                    future_local_symbol=symbol,
                    future_expiry="20261120",
                    option_trading_class="LO",
                    option_expiry="20261117",
                    expires_at="x",
                    as_of=f"{trading_date}T15:00:00.000Z",
                    time_to_expiry_years=dte / 365,
                    dte=dte,
                    future_price=F,
                    future_price_source="midpoint",
                    growth_factor=GROWTH,
                    implied_volatility=atm + 3 if atm else None,
                    atm_volatility=atm,
                    status="ok",
                    quality=quality or ("good" if atm else "invalid"),
                    flags=[],
                    diagnostics=dict(
                        chain=chain(lambda k: (atm or 40) / 100 + 0.3 * (F - k) / F)
                    ),
                )
            )
        self.vstore.save(run_id, points, [])
        self.vstore.finish_run(
            run_id,
            "ok",
            as_of=f"{trading_date}T15:00:00.000Z",
            trading_date=trading_date,
        )
        return run_id

    def write_settlements(self, contract_id, returns, end="2026-10-12"):
        days = sessions(end, len(returns) + 1)
        path = self.root / "data/derived/pricing/contract_history.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "date,product,rank,contract_id,delivery_month,expiration_date,settlement"
        ]
        lines += [
            f"{d},CL,2,{contract_id},2026-12,2026-11-20,{p}"
            for d, p in series_from_returns(days, returns)
        ]
        atomic_write_bytes(path, ("\n".join(lines) + "\n").encode())

    def publish(self, settings=None):
        # Explicit as-of (the evening after TRADING_DATE): the history_days window is measured from ``now``, so the
        # real clock would drop these fixed-date runs once that many days had passed.
        as_of = datetime.fromisoformat(f"{self.TRADING_DATE}T22:00:00+00:00")
        return build(
            self.vstore,
            "CL",
            settings or {"publish": {"history_days": 365, "intraday_days": 3}},
            now=as_of,
            root=self.root,
        )

    def test_overview_rv_iv_spread_and_insufficient_rank_history(self):
        returns = [0.02, -0.01] * 35
        self.write_settlements("CLZ26", returns)
        self.add_run(
            self.TRADING_DATE,
            [("CLX6", 2.3, 60.0), ("CLZ6", 35.0, 45.0), ("CLF7", 64.0, 44.0)],
        )
        payload = self.publish()
        self.assertEqual(payload["schemaVersion"], 2)
        metrics = payload["metrics"]
        overview = metrics["overview"]
        self.assertEqual(
            overview["contract"], "CLZ6"
        )  # CLX6 options expire in 2.3 days
        rv20 = statistics.stdev(returns[-20:]) * SQRT252 * 100
        self.assertAlmostEqual(overview["realized"]["rv20"]["value"], rv20)
        self.assertEqual(overview["realized"]["rv60"]["status"], "ok")
        self.assertAlmostEqual(overview["ivRvSpread"], 45.0 - rv20)
        self.assertAlmostEqual(overview["ivRvRatio"], 45.0 / rv20)
        self.assertLess(overview["skew"]["riskReversal"], 0)  # synthetic put skew
        self.assertEqual(
            [w["status"] for w in metrics["ivRank"]["windows"]],
            ["insufficient_history"] * 2,
        )
        self.assertEqual(
            [w["rank"] for w in metrics["ivRank"]["windows"]], [None, None]
        )
        self.assertEqual(metrics["volOfVol"]["status"], "insufficient_history")
        self.assertEqual(
            metrics["constantMaturity"]["atmIv"]["flags"], ["flat_short_end"]
        )
        self.assertEqual(metrics["ovx"]["status"], "unavailable")
        clx6 = payload["latest"]["contracts"][0]
        self.assertEqual(
            clx6["realized"]["rv20"]["status"], "no_settlements"
        )  # no CLX26 history written
        self.assertIsNone(clx6["ivRvSpread"])
        stored = (
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM volatility_skew")
            .fetchone()[0]
        )
        self.assertEqual(stored, 3)  # backfilled once, then reused
        self.publish()
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM volatility_skew")
            .fetchone()[0],
            3,
        )

    def test_rank_percentile_and_vol_of_vol_with_enough_history(self):
        days = sessions(self.TRADING_DATE, 70)
        values = [40 + (i % 7) for i in range(69)] + [44.0]
        for day, value in zip(days, values):
            self.add_run(day.isoformat(), [("CLZ6", 30.0, value)], con_ids={"CLZ6": 7})
        metrics = self.publish(
            {
                "publish": {"history_days": 30, "intraday_days": 3},
                "metrics": {
                    "rank_windows": [
                        {"id": "all", "days": None, "min_observations": 60},
                        {"id": "1y", "days": 365, "min_observations": 200},
                    ]
                },
            }
        )["metrics"]
        window = metrics["ivRank"]["windows"][0]
        self.assertEqual(
            (window["id"], window["status"], window["observations"]), ("all", "ok", 70)
        )
        self.assertAlmostEqual(window["rank"], 100 * (44 - 40) / 6)
        expected = (
            100
            * (sum(v < 44 for v in values) + 0.5 * sum(v == 44 for v in values))
            / 70
        )
        self.assertAlmostEqual(window["percentile"], expected)
        self.assertEqual(
            metrics["ivRank"]["windows"][1]["status"], "insufficient_history"
        )
        self.assertEqual(metrics["volOfVol"]["status"], "ok")
        self.assertGreater(metrics["volOfVol"]["value"], 0)
        custom = metrics["volOfVol"][
            "vixStyle"
        ]  # same changes on the model-free IV: ATM + 3
        logs = [math.log((b + 3) / (a + 3)) for a, b in zip(values[-21:], values[-20:])]
        self.assertEqual(custom["status"], "ok")
        self.assertAlmostEqual(custom["value"], statistics.stdev(logs) * SQRT252 * 100)
        self.assertEqual(len(metrics["daily"]), 70)
        self.assertEqual(metrics["daily"][-1]["atmIv30d"], 44.0)

    def test_retained_ovx_is_not_used_for_current_analytics(self):
        path = self.root / "data/clean/fred/ovx_daily.csv"
        path.parent.mkdir(parents=True)
        receipt = f"observation_date,OVXCLS\n{self.TRADING_DATE},38.5\n"
        atomic_write_bytes(path, receipt.encode())
        self.add_run(self.TRADING_DATE, [("CLZ6", 30.0, 45.0)])
        metrics = self.publish()["metrics"]
        self.assertEqual(metrics["ovx"]["status"], "unavailable")
        self.assertIsNone(metrics["daily"][-1]["ovx"])
        self.assertEqual(read_data_bytes(path), receipt.encode())
        self.assertTrue(
            all(
                w["status"] == "insufficient_history"
                for w in metrics["ivRank"]["windows"]
            )
        )

    def test_skew_carries_point_quality_and_is_withheld_for_invalid_points(self):
        self.add_run("2026-10-12", [("CLZ6", 40, 40.0)], quality="degraded")
        overview = self.publish()["metrics"]["overview"]
        self.assertEqual(overview["skew"]["quality"], "degraded")  # shown, but flagged
        self.assertIsNotNone(overview["skew"]["riskReversal"])
        self.add_run(self.TRADING_DATE, [("CLZ6", 40, 40.0)], quality="invalid")
        payload = self.publish()
        skew_block = payload["metrics"]["overview"]["skew"]
        self.assertEqual(
            (skew_block["status"], skew_block["riskReversal"], skew_block["butterfly"]),
            ("invalid_point", None, None),
        )
        self.assertEqual(
            payload["latest"]["contracts"][0]["skew"]["status"], "invalid_point"
        )
        daily = {row["tradingDate"]: row for row in payload["metrics"]["daily"]}
        self.assertIsNotNone(daily["2026-10-12"]["riskReversal"])
        self.assertIsNone(daily[self.TRADING_DATE]["riskReversal"])

    def test_no_runs_publishes_an_empty_metrics_block(self):
        metrics = self.publish()["metrics"]
        self.assertEqual((metrics["status"], metrics["daily"]), ("no_data", []))
        json.dumps(metrics)  # serialisable


if __name__ == "__main__":
    unittest.main()


def test_verified_backfill_preserves_signed_prices_and_rv_reports_inapplicability():
    from backend.markets.options.volatility import metrics, settlements

    raw = [
        {"date": "2020-04-17", "close": 18.27},
        {"date": "2020-04-20", "close": -37.63},
        {"date": "2020-04-21", "close": 0.0},
    ]
    bars = settlements.usable_bars(raw, "2020-04-21")
    assert bars == {r["date"]: r["close"] for r in raw}
    canonical = {"CLK20": [("2020-04-17", 18.27)]}
    series, used = settlements.merge(canonical, {"CLK20": bars})
    assert used["CLK20"] == {"2020-04-20", "2020-04-21"}
    rv = metrics.realized_volatility(series["CLK20"], 2)
    assert rv["status"] == "non_positive_price"
    assert rv["value"] is None
