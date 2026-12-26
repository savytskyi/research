"""Calendarized gamma surface (options/analytics/gamma_calendar.py, route gamma-calendar).

Hand-checked numbers: Black-76 gamma from black76.py, multiplier 1000 applied once, USD per 1 % = Γ·OI·1000·F²·0.01.
Snapshot instant 2026-11-11 13:00Z (08:00 ET); option cut-off 14:30 ET; columns k >= 1 at 09:00 ET.
"""

import math
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))

from backend.markets.options import api  # noqa: E402
from backend.markets.options.analytics import black76  # noqa: E402
from backend.markets.options.analytics import gamma as g  # noqa: E402
from backend.markets.options.analytics import gamma_calendar as gc  # noqa: E402
from backend.markets.options.analytics import gamma_profile as gp  # noqa: E402
from backend.markets.options.analytics.service import OptionsAnalytics  # noqa: E402
from backend.markets.options.volatility.pipeline import SECONDS_PER_YEAR  # noqa: E402
from options_gamma_api_fixture import build  # noqa: E402

CAPTURED = "2026-11-11T13:00:00Z"
AT = datetime(2026, 11, 11, 13, 0, tzinfo=timezone.utc)
PROFILE = gp.ProfileSettings()
YEAR = SECONDS_PER_YEAR


def row(
    strike,
    right,
    oi,
    *,
    iv=0.4,
    price=100.0,
    expiry="20261117",
    cls="LO",
    future=1,
    con=None,
    gamma=0.01,
    captured=CAPTURED,
    mult=1000.0,
):
    r = dict(
        strike=strike,
        right=right,
        gamma=gamma,
        delta=None,
        open_interest=oi,
        multiplier=mult,
        future_price=price,
        iv=iv,
        captured_at=captured,
        option_expiry=expiry,
        trading_class=cls,
        future_con_id=future,
        option_con_id=con
        if con is not None
        else hash((strike, right, expiry, cls, future)) % 10**9,
    )
    return g.measure(r)


def book(rows, meta=None):
    meta = meta or {
        1: dict(contract="CLZ6", future_expiry="20261120"),
        2: dict(contract="CLF7", future_expiry="20261221"),
    }
    return gc.build_book(rows, PROFILE, {1: 1000.0, 2: 1000.0}, meta)


def model(unit="usd_1pct", iv_shift=0.0, rate=0.0):
    return gc.Model(
        discounting="premium_paid_upfront",
        rate=rate,
        move=0.01,
        unit=unit,
        iv_shift=iv_shift,
    )


def years_to(expiry_iso_utc, at):
    return (datetime.fromisoformat(expiry_iso_utc).timestamp() - at.timestamp()) / YEAR


CUT_1117 = "2026-11-17T19:30:00+00:00"  # 14:30 ET (EST, UTC-5)


class GridTests(unittest.TestCase):
    def test_columns_snapshot_then_calendar_days_at_eval_time(self):
        cols = gc.columns(AT, gc.CalendarSettings(horizon_days=30))
        self.assertEqual(len(cols), 31)
        self.assertEqual(
            (cols[0]["date"], cols[0]["anchor"], cols[0]["at_iso"]),
            ("2026-11-11", "snapshot", "2026-11-11T13:00:00Z"),
        )
        self.assertEqual(cols[1]["at_iso"], "2026-11-12T14:00:00Z")  # 09:00 ET
        sat = next(c for c in cols if c["date"] == "2026-11-14")
        self.assertEqual((sat["weekend"], sat["session"]), (True, False))
        thanksgiving = next(c for c in cols if c["date"] == "2026-11-26")
        self.assertEqual(
            (thanksgiving["holiday"], thanksgiving["session"]), ("thanksgiving", False)
        )

    def test_price_rows_are_strike_aligned_and_bounded(self):
        rows, step, lo, hi = gc.price_rows(87.37, gc.CalendarSettings(range_pct=20))
        self.assertEqual(step, 0.5)  # 34.9 USD wide -> 0.5 gives <= 120 rows
        self.assertTrue(all(abs(r / 0.5 - round(r / 0.5)) < 1e-9 for r in rows))
        self.assertGreaterEqual(rows[0], lo)
        self.assertLessEqual(rows[-1], hi)
        rows, step, _, _ = gc.price_rows(
            87.0, gc.CalendarSettings(price_min=80, price_max=90, step=0.25)
        )
        self.assertEqual((rows[0], rows[-1], len(rows), step), (80.0, 90.0, 41, 0.25))
        with self.assertRaises(ValueError):
            gc.price_rows(
                87.0, gc.CalendarSettings(price_min=10, price_max=200, step=0.1)
            )
        with self.assertRaises(ValueError):
            gc.CalendarSettings(price_min=90)  # both or neither


class ExposureTests(unittest.TestCase):
    def test_hand_value_and_multiplier_once(self):
        b = book([row(100.0, "C", 500.0, iv=0.4)])
        t = years_to(CUT_1117, AT)
        gam = black76.gamma(105.0, 100.0, t, 0.4)
        x = gc.exposure(b, model(), np.ones(1), [105.0], AT.timestamp())[0, 0]
        self.assertAlmostEqual(x, gam * 500 * 1000 * 105.0**2 * 0.01, places=4)
        y = gc.exposure(b, model("futures_1usd"), np.ones(1), [105.0], AT.timestamp())[
            0, 0
        ]
        self.assertAlmostEqual(y, gam * 500, places=9)  # Γ·OI: one option -> one future

    def test_column_zero_equals_the_static_iv_profile(self):
        rows = [
            row(95.0, "P", 300.0, iv=0.45),
            row(100.0, "C", 500.0, iv=0.4),
            row(105.0, "C", 200.0, iv=0.38, expiry="20261113", cls="LO2"),
        ]
        b = book(rows)
        rate = SimpleNamespace(rate=0.04)
        inputs = gp.prepare(rows, PROFILE, rate)
        for price in (92.0, 100.0, 103.3):
            want = gp.curves_at(inputs, [price], PROFILE)["gross_gamma_exposure"][0]
            got = gc.line(b, model(rate=0.04), np.ones(b.size), price, [None])[0].sum()
            self.assertAlmostEqual(got / want, 1.0, places=10)

    def test_expired_options_drop_out_and_expiry_day_is_live(self):
        b = book([row(100.0, "C", 100.0, expiry="20261117")])
        cols = gc.columns(AT, gc.CalendarSettings(horizon_days=10))
        instants = [None] + [c["at"].timestamp() for c in cols[1:]]
        ref = gc.line(b, model(), np.ones(1), 100.0, instants).sum(axis=1)
        day = {c["date"]: i for i, c in enumerate(cols)}
        self.assertGreater(
            ref[day["2026-11-17"]], ref[day["2026-11-16"]]
        )  # gamma rises into expiry (ATM)
        self.assertEqual(ref[day["2026-11-18"]], 0.0)  # after the 14:30 ET cut-off
        t = years_to(CUT_1117, cols[day["2026-11-17"]]["at"])
        self.assertAlmostEqual(t * 365 * 24, 5.5, places=6)  # 09:00 -> 14:30 ET

    def test_last_minutes_stay_finite(self):
        b = book(
            [row(100.0, "C", 100.0, captured="2026-11-17T19:29:00Z")]
        )  # 1 minute before the cut-off
        x = gc.exposure(b, model(), np.ones(1), np.linspace(90, 110, 401), None)
        self.assertTrue(np.isfinite(x).all())
        self.assertGreater(x.max(), 0.0)

    def test_each_option_on_its_own_future(self):
        rows = [
            row(100.0, "C", 100.0, price=100.0, future=1),
            row(90.0, "C", 100.0, price=90.0, future=2, expiry="20261216"),
        ]
        b = book(rows)
        ratio = gc.ratios(b, 1)
        np.testing.assert_allclose(ratio, [1.0, 0.9])
        x = gc.exposure(b, model(), ratio, [110.0], AT.timestamp())[0]
        t2 = (
            datetime(2026, 12, 16, 19, 30, tzinfo=timezone.utc).timestamp()
            - AT.timestamp()
        ) / YEAR
        self.assertAlmostEqual(
            x[1],
            black76.gamma(99.0, 90.0, t2, 0.4) * 100 * 1000 * 99.0**2 * 0.01,
            places=4,
        )

    def test_iv_shift_and_floor(self):
        b = book([row(100.0, "C", 100.0, iv=0.02)])
        t = years_to(CUT_1117, AT)
        up = gc.exposure(b, model(iv_shift=5), np.ones(1), [100.0], AT.timestamp())[
            0, 0
        ]
        self.assertAlmostEqual(
            up, black76.gamma(100.0, 100.0, t, 0.07) * 100 * 1000 * 1e4 * 0.01, places=4
        )
        down = gc.exposure(b, model(iv_shift=-5), np.ones(1), [100.0], AT.timestamp())[
            0, 0
        ]
        self.assertAlmostEqual(
            down,
            black76.gamma(100.0, 100.0, t, gc.MIN_IV) * 100 * 1000 * 1e4 * 0.01,
            places=2,
        )

    def test_cells_average_subsamples_inside_the_row(self):
        b = book([row(100.0, "C", 100.0)])
        cube = gc.grid(b, model(), np.ones(1), [100.0, 100.5], 0.5, [AT.timestamp()], 3)
        subs = gc.exposure(
            b,
            model(),
            np.ones(1),
            [100.0 - 0.5 / 3, 100.0, 100.0 + 0.5 / 3],
            AT.timestamp(),
        )[:, 0]
        self.assertAlmostEqual(cube[0, 0].sum(), subs.mean(), places=6)

    def test_zero_oi_is_retained_and_missing_iv_is_excluded(self):
        b = book(
            [
                row(100.0, "C", 0.0),
                row(100.0, "P", 50.0, iv=None),
                row(105.0, "C", 10.0),
            ]
        )
        self.assertEqual((b.size, b.zero_oi_rows), (2, 1))
        self.assertEqual(b.excluded["no_iv"]["rows"], 1)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.b = book(
            [
                row(100.0, "C", 100.0, expiry="20261117", cls="LO"),
                row(100.0, "C", 50.0, expiry="20261113", cls="LO2"),
                row(100.0, "P", 70.0, expiry="20261118", cls="WL3", future=2),
            ]
        )

    def test_weekly_monthly_and_one_expiry(self):
        self.assertEqual(
            [e["trading_class"] for e in gc.select_kind(self.b, "monthly").expiries],
            ["LO"],
        )
        weekly = gc.select_kind(self.b, "weekly")
        self.assertEqual(
            sorted(e["trading_class"] for e in weekly.expiries), ["LO2", "WL3"]
        )
        self.assertEqual(sorted(weekly.expiry.tolist()), [0, 1])  # renumbered
        one = gc.select_kind(self.b, expiry="20261118", trading_class="WL3")
        self.assertEqual((one.size, one.expiries[0]["contract"]), (1, "CLF7"))


class SurfaceTests(unittest.TestCase):
    def surface(self, rows, **kw):
        b = book(rows)
        return gc.surface(
            b,
            axis_con_id=1,
            model=model(),
            settings=gc.CalendarSettings(horizon_days=14, **kw),
            atm_term=[(years_to(CUT_1117, AT), 0.4)],
            captured_at=AT,
        )

    def test_signs_steps_and_peaks(self):
        rows = [
            row(95.0, "P", 400.0, iv=0.4),
            row(105.0, "C", 300.0, iv=0.4),
            row(100.0, "C", 500.0, expiry="20261113", cls="LO2"),
        ]
        s = self.surface(rows)
        calls, puts = np.array(s["calls"]), np.array(s["puts"])
        self.assertTrue((calls >= 0).all() and (puts >= 0).all())
        # Scenario A (calls +, puts -): negative below, positive above, one crossing between 95 and 105 at the snapshot.
        cr = s["flips"][0]["crossings"]
        self.assertEqual(len(cr), 1)
        self.assertTrue(95 < cr[0]["price"] < 105)
        self.assertEqual(cr[0]["direction"], "negative_to_positive")
        steps = {
            e["trading_class"]: st
            for st in s["expiry_steps"]
            for e in [s["expiries"][st["expiry"]]]
        }
        self.assertTrue(steps["LO"]["significant"])
        self.assertLess(steps["LO"]["after"], steps["LO"]["before"])
        self.assertEqual(steps["LO"]["after"], 0.0)  # nothing live after the monthly
        self.assertEqual(
            s["peaks"]["gross"]["date"], "2026-11-13"
        )  # expiry-day gamma of the 500-lot ATM weekly
        last = s["columns"][-1]
        self.assertEqual((last["live_contracts"], last["live_oi_share"]), (0, 0.0))
        # Dominant expiry at the 13th's column near 100 is the LO2 weekly expiring that day.
        c13 = next(c["index"] for c in s["columns"] if c["date"] == "2026-11-13")
        r100 = s["rows"].index(100.0)
        self.assertEqual(
            s["expiries"][s["dominant"][c13][r100][0]]["trading_class"], "LO2"
        )

    def test_current_gamma_by_expiry_sums_to_the_model_total_at_observed_iv(self):
        rows = [
            row(95.0, "P", 400.0),
            row(105.0, "C", 300.0),
            row(
                100.0,
                "C",
                500.0,
                expiry="20261113",
                cls="LO2",
                captured="2026-11-11T13:05:00Z",
            ),
            row(90.0, "C", 200.0, price=90.0, future=2, expiry="20261216"),
        ]
        b = book(rows)
        base = dict(
            axis_con_id=1,
            settings=gc.CalendarSettings(horizon_days=14),
            atm_term=[],
            captured_at=AT,
        )
        s = gc.surface(b, model=model(), **base)
        total = s["reference_line"][0]["calls"] + s["reference_line"][0]["puts"]
        self.assertAlmostEqual(
            sum(e["current"]["gross"] for e in s["expiries"]) / total, 1.0, places=4
        )
        self.assertAlmostEqual(s["current"]["gross"] / total, 1.0, places=4)
        self.assertAlmostEqual(
            sum(e["current"]["share"] for e in s["expiries"]), 1.0, places=3
        )
        for e in s["expiries"]:
            self.assertAlmostEqual(
                e["current"]["gross"], e["gross_at_reference"], delta=1e-3 * total
            )
            self.assertAlmostEqual(
                e["current"]["calls"] + e["current"]["puts"],
                e["current"]["gross"],
                delta=1e-3 * total,
            )
        by = {e["trading_class"]: e for e in s["expiries"]}
        self.assertEqual(by["LO2"]["current"]["captured_at"], "2026-11-11T13:05:00Z")
        self.assertEqual((by["LO2"]["monthly"], by["LO"]["monthly"]), (False, True))
        # Each expiry is on its own future (CLF7 at 90, not the axis CLZ6 at 100): no contract mixing.
        self.assertEqual(
            {e["contract"] for e in s["expiries"] if e["option_expiry"] == "20261216"},
            {"CLF7"},
        )
        # An IV scenario changes the surface, never the current exposure.
        shifted = gc.surface(b, model=model(iv_shift=10), **base)
        for e0, e1 in zip(s["expiries"], shifted["expiries"]):
            self.assertEqual(e0["current"], e1["current"])
        self.assertNotEqual(
            shifted["expiries"][0]["gross_at_reference"],
            s["expiries"][0]["gross_at_reference"],
        )

    def test_cone_interpolates_total_variance(self):
        t1, t2 = 10 / 365, 30 / 365
        cone = gc.implied_cone(
            [(t1, 0.3), (t2, 0.5)], 0.0, [None, 5 * 86400, 20 * 86400, 40 * 86400], 0.0
        )
        self.assertEqual(cone[0], 0.0)
        self.assertAlmostEqual(
            cone[1], 0.3 * math.sqrt(5 / 365)
        )  # flat before the first
        w = 0.09 * t1 + (0.25 * t2 - 0.09 * t1) * (20 / 365 - t1) / (t2 - t1)
        self.assertAlmostEqual(cone[2], math.sqrt(w))
        self.assertAlmostEqual(
            cone[3], 0.5 * math.sqrt(40 / 365)
        )  # flat after the last


class ComparisonTests(unittest.TestCase):
    def books(self, prev_rows, now_rows):
        return book(prev_rows), book(now_rows)

    def run_compare(self, prev_rows, now_rows):
        prev, now = self.books(prev_rows, now_rows)
        settings = gc.CalendarSettings(horizon_days=7)
        rows, step, _, _ = gc.price_rows(now.references[1], settings)
        cols = gc.columns(AT, settings)
        instants = [None] + [c["at"].timestamp() for c in cols[1:]]
        return gc.compare(
            now,
            prev,
            axis_con_id=1,
            model=model(),
            settings=settings,
            rows=rows,
            step=step,
            instants=instants,
            reference=now.references[1],
        )

    def check_identity(self, c):
        for side in ("calls", "puts"):
            total = np.array(c["total"][side], float)
            parts = sum(np.array(c[k][side], float) for k in ("oi_change", "iv_change"))
            np.testing.assert_allclose(
                total,
                parts,
                rtol=1e-4,
                atol=1e-3 * (np.max(np.nan_to_num(np.abs(total))) or 1),
            )
        for side in ("calls", "puts"):
            self.assertLess(abs(c["headline"]["identity_error"][side] or 0.0), 1e-3)

    def test_oi_only_change(self):
        prev = [
            row(100.0, "C", 100.0, con=1, captured="2026-11-10T19:00:00Z", price=99.0)
        ]
        now = [row(100.0, "C", 150.0, con=1)]
        c = self.run_compare(prev, now)
        self.check_identity(c)
        self.assertEqual(np.abs(np.array(c["iv_change"]["calls"], float)).max(), 0.0)
        self.assertGreater(c["headline"]["oi_change"]["calls"], 0)
        self.assertLess(c["headline"]["time_decay"]["calls"] or 0.0, 1e9)
        self.assertNotEqual(c["headline"]["price_move"]["calls"], 0.0)  # F 99 -> 100

    def test_iv_change_and_listing(self):
        prev = [
            row(100.0, "C", 100.0, con=1, iv=0.4, captured="2026-11-10T19:00:00Z"),
            row(90.0, "P", 80.0, con=2, captured="2026-11-10T19:00:00Z"),
        ]
        now = [row(100.0, "C", 100.0, con=1, iv=0.5), row(110.0, "C", 60.0, con=3)]
        c = self.run_compare(prev, now)
        self.check_identity(c)
        self.assertEqual(np.abs(np.array(c["oi_change"]["calls"], float)).max(), 0.0)
        self.assertLess(
            c["headline"]["iv_change"]["calls"], 0
        )  # higher IV, lower ATM gamma
        self.assertEqual(
            (c["matched_contracts"], c["current_only"], c["previous_only"]), (1, 1, 1)
        )
        self.assertGreater(c["headline"]["listed_or_new"]["calls"], 0)
        self.assertLess(c["headline"]["not_in_current"]["puts"], 0)
        self.assertEqual(
            c["headline"]["dealer_model_change"], dict(calls=0.0, puts=None)
        )

    def test_zero_oi_and_changed_multiplier(self):
        prev = [row(100, "C", 0, con=1), row(100, "P", 50, con=2)]
        now = [row(100, "C", 50, con=1), row(100, "P", 50, con=2, mult=500)]
        c = self.run_compare(prev, now)
        self.assertEqual(c["matched_contracts"], 1)
        self.assertEqual(c["coverage"]["excluded"], {"spec_mismatch": 1})
        self.assertEqual(
            c["headline"]["comparable_previous"], {"calls": 0.0, "puts": None}
        )
        self.assertGreater(c["headline"]["oi_change"]["calls"], 0)
        self.assertIsNone(c["headline"]["oi_change"]["puts"])

    def test_identical_books_do_not_change(self):
        rows = [row(100.0, "C", 100.0, con=1), row(95.0, "P", 40.0, con=2)]
        c = self.run_compare(rows, rows)
        self.assertEqual(np.abs(np.array(c["total"]["calls"], float)).max(), 0.0)
        self.assertEqual(c["headline"]["time_decay"], dict(calls=0.0, puts=0.0))


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fx = build()
        cls.a = OptionsAnalytics(cls.fx.db)

    def call(self, **params):
        return api.handle(
            self.a, "gamma-calendar", {k: str(v) for k, v in params.items()}
        )

    def test_default_all_futures(self):
        r = self.call()
        self.assertEqual(r["status"], "ok")
        self.assertEqual(len(r["columns"]), 31)
        self.assertEqual(r["axis"]["contract"], "CLZ6")
        self.assertEqual({f["contract"] for f in r["futures"]}, {"CLZ6", "CLF7"})
        self.assertAlmostEqual(
            next(f for f in r["futures"] if f["contract"] == "CLF7")["ratio_to_axis"],
            0.8,
        )
        self.assertEqual(len(r["calls"]), 31)
        self.assertEqual(len(r["calls"][0]), len(r["rows"]))
        self.assertFalse(r["positioning_observed"])
        self.assertEqual([s["id"] for s in r["scenarios"]], ["A", "B"])
        self.assertIn("Several futures", " ".join(r["quality"]["warnings"]))
        # The fixture's gammas are not Black-76: the model/observed check must flag it, not hide it.
        self.assertIsNotNone(r["at_reference"]["model_to_observed"])

    def test_expiry_bars_match_the_reference_total_and_the_futures_filter(self):
        for params in (
            dict(),
            dict(future="CLZ6"),
            dict(unit="futures_1usd"),
            dict(kind="monthly"),
        ):
            with self.subTest(params=params):
                r = self.call(**params)
                bars = sum(e["current"]["gross"] for e in r["expiries"])
                self.assertAlmostEqual(bars / r["at_reference"]["gross"], 1.0, places=3)
                self.assertAlmostEqual(
                    r["current"]["gross"] / r["at_reference"]["gross"], 1.0, places=4
                )
        r = self.call(future="CLZ6")
        self.assertEqual({e["contract"] for e in r["expiries"]}, {"CLZ6"})
        r = self.call(iv_shift=5)
        self.assertAlmostEqual(
            r["current"]["gross"] / self.call()["at_reference"]["gross"], 1.0, places=4
        )

    def test_one_future_one_expiry_and_kinds(self):
        r = self.call(future="CLZ6", expiry="20261117", **{"class": "LO"})
        self.assertEqual([e["trading_class"] for e in r["expiries"]], ["LO"])
        r = self.call(future="CLZ6", kind="weekly")
        self.assertEqual([e["trading_class"] for e in r["expiries"]], ["LO1"])
        self.assertEqual(self.call(future="CLF7", kind="weekly")["status"], "no_data")

    def test_compare_previous_session(self):
        r = self.call(future="CLZ6", compare="previous")
        self.assertEqual(r["previous_snapshot"]["trading_date"], "2026-10-19")
        self.assertIsNotNone(r["comparison"])
        h = r["comparison"]["headline"]
        self.assertLess(
            abs(h["identity_error"]["calls"] or 0.0)
            + abs(h["identity_error"]["puts"] or 0.0),
            1e-3,
        )

    def test_validation(self):
        for params in (
            dict(days=8),
            dict(iv_shift=3),
            dict(kind="weekly", expiry="20261117"),
            dict(unit="x"),
            dict(price_min=90),
            dict(price_min=90, price_max=80),
            dict(range_pct=150),
        ):
            with self.subTest(params=params), self.assertRaises(api.ApiError):
                self.call(**params)
        with self.assertRaises(api.ApiError) as ctx:
            self.call(future="XXX9")
        self.assertEqual(ctx.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
