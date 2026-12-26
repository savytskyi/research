"""Inventory-hedger study: seasonal statistics, spread arithmetic, timing and inference."""

from datetime import date, datetime, time, timedelta
from pathlib import Path
import tempfile
import unittest
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from backend.analytics.inventory_hedger import api, data as D, panel as P, study as S
from backend.analytics.positioning_research.data import Prices

NY = ZoneInfo("America/New_York")


def fridays(start, n):
    d = date.fromisoformat(start)
    return [(d + timedelta(days=7 * k)).isoformat() for k in range(n)]


def weekdays(start, end):
    d, out = date.fromisoformat(start), []
    while d.isoformat() <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class SeasonalTest(unittest.TestCase):
    def setUp(self):
        weeks = fridays("2000-01-07", 52 * 8)
        rng = np.random.default_rng(1)
        self.values = {
            w: 300_000
            + 20_000
            * np.sin(2 * np.pi * date.fromisoformat(w).timetuple().tm_yday / 365)
            + rng.normal(0, 2000)
            for w in weeks
        }

    def test_norm_is_the_mean_of_the_same_week_in_the_prior_five_years(self):
        s = D.seasonal(self.values)
        p = "2007-03-02"
        expect = []
        for k in range(1, 6):
            target = date(2007 - k, 3, 2)
            match = [
                w
                for w in self.values
                if abs((date.fromisoformat(w) - target).days) <= 3
            ]
            self.assertEqual(len(match), 1)
            expect.append(self.values[match[0]])
        self.assertAlmostEqual(s[p]["norm"], np.mean(expect))
        self.assertAlmostEqual(
            s[p]["dev_pct"], 100 * (self.values[p] / np.mean(expect) - 1)
        )
        self.assertNotIn("norm", s["2004-01-02"])  # fewer than five prior years

    def test_later_values_never_change_earlier_statistics(self):
        before = D.seasonal(self.values)
        changed = {
            k: (v * 3 if k > "2006-06-01" else v) for k, v in self.values.items()
        }
        after = D.seasonal(changed)
        for p in self.values:
            if p <= "2006-06-01":
                self.assertEqual(before[p], after[p])

    def test_surprise_is_change_minus_seasonal_change(self):
        s = D.seasonal(self.values)
        p = "2007-03-02"
        prev = "2007-02-23"
        self.assertAlmostEqual(s[p]["dchg"], self.values[p] - self.values[prev])
        self.assertIsNotNone(s[p]["surprise"])


class FakeCurve:
    """Minimal ContinuousCL-like object: two expiries, ranks 1-4."""

    def __init__(self):
        self.days = ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06"]
        # contract A expires 2020-01-02; ranks shift on 2020-01-03
        A = {"2020-01-01": 50.0, "2020-01-02": 51.0}
        B = {
            "2020-01-01": 51.0,
            "2020-01-02": 52.5,
            "2020-01-03": 53.0,
            "2020-01-06": 54.0,
        }
        Cc = {
            "2020-01-01": 52.0,
            "2020-01-02": 53.0,
            "2020-01-03": 54.5,
            "2020-01-06": 55.0,
        }
        Dd = {
            "2020-01-01": 53.0,
            "2020-01-02": 54.0,
            "2020-01-03": 55.0,
            "2020-01-06": 56.5,
        }
        E = {"2020-01-03": 56.0, "2020-01-06": 57.0}
        self.ranks = {1: {}, 2: {}, 3: {}, 4: {}}
        for d in self.days:
            seq = [A, B, Cc, Dd, E] if d <= "2020-01-02" else [B, Cc, Dd, E]
            for n in range(1, 5):
                if d in seq[n - 1]:
                    self.ranks[n][d] = seq[n - 1][d]
        self.expiries = ["2020-01-02"]
        self.held = [2, 2, 1, 1]  # rolled into contract 2 (B) before A's expiry


class SpreadSeriesTest(unittest.TestCase):
    def test_spread_change_keeps_the_same_contracts_through_expiry(self):
        s = D.spread_series(FakeCurve(), 2)
        # Day 2: held B vs C (ranks 2,3): (52.5-53) - (51-52) = 0.5, per previous front 51
        self.assertAlmostEqual(s["2020-01-02"][2], 0.5 / 51.0)
        # Day 3: after A expires, B is rank 1; the pair is still B vs C: (53-54.5) - (52.5-53) = -1.0
        self.assertAlmostEqual(s["2020-01-03"][2], -1.0 / 52.5)
        self.assertAlmostEqual(s["2020-01-03"][1], 53.0 - 54.5)
        self.assertAlmostEqual(s["2020-01-03"][0], (53.0 - 54.5) / 53.0)

    def test_cl1_cl3_uses_rank_four_when_the_held_contract_is_rank_two(self):
        s = D.spread_series(FakeCurve(), 3)
        self.assertAlmostEqual(s["2020-01-01"][1], 51.0 - 53.0)  # B - D
        self.assertAlmostEqual(
            s["2020-01-03"][2], ((53.0 - 55.0) - (52.5 - 54.0)) / 52.5
        )


def synthetic_inputs(seed=0, n_weeks=520, start="2005-01-07", plant=None):
    """Prices, curve, inventories, release rule, COT rows and Brent-WTI on a synthetic calendar."""
    rng = np.random.default_rng(seed)
    end = (date.fromisoformat(start) + timedelta(days=7 * n_weeks + 30)).isoformat()
    days = weekdays((date.fromisoformat(start) - timedelta(days=10)).isoformat(), end)
    n = len(days)
    ret = rng.normal(0, 0.02, n)
    ret[0] = np.nan
    price = 60 * np.exp(np.nancumsum(np.nan_to_num(ret)))
    roll = np.zeros(n, bool)
    roll[::21] = True
    prices = Prices(days, ret, ret.copy(), price, roll, np.zeros(n), ["cl_eia"] * n)
    curve = {}
    for m in D.SPREADS:
        level = (
            np.full(n, np.nan)
            if m == 6
            else 0.01 * np.sin(np.arange(n) / 200) + rng.normal(0, 0.002, n)
        )
        r = np.full(n, np.nan) if m == 6 else rng.normal(0, 0.004, n)
        if m != 6:
            r[0] = np.nan
        curve[m] = dict(level=level, usd=level * price, ret=r)
    weeks = fridays(
        (date.fromisoformat(start) - timedelta(days=7 * 52 * 6)).isoformat(),
        n_weeks + 52 * 6,
    )
    stocks = 300_000 + np.cumsum(rng.normal(0, 3000, len(weeks)))
    inv = dict(
        crude={w: float(v) for w, v in zip(weeks, stocks)},
        cush={w: float(v / 10) for w, v in zip(weeks, stocks)},
    )

    def release(p):
        return datetime.combine(
            date.fromisoformat(p) + timedelta(days=5), time(10, 30), NY
        )

    cot = []
    for w in fridays(start, n_weeks):
        tue = (date.fromisoformat(w) - timedelta(days=3)).isoformat()
        cats = {
            c: (float(rng.uniform(1e5, 2e5)), float(rng.uniform(1e5, 2e5)))
            for c in ("pmpu", "sd", "mm", "oth")
        }
        cot.append(
            dict(date=tue, oi=1e6, available=w, note=None, decision=True, **cats)
        )
    bw = [(d, float(2 + rng.normal())) for d in days]
    return prices, curve, inv, release, cot, bw


class PanelTimingTest(unittest.TestCase):
    def test_features_use_only_data_published_by_the_decision_cutoff(self):
        prices, curve, inv, release, cot, bw = synthetic_inputs()
        panel, _ = P.build(prices, curve, inv, release, cot, bw, first="2006-01-06")
        for t, d in enumerate(panel["date"]):
            cutoff = datetime.combine(date.fromisoformat(d), time(14, 30), NY)
            w = panel["crude_week"][t]
            if w:
                self.assertLessEqual(release(w), cutoff)
                nxt = (date.fromisoformat(w) + timedelta(days=7)).isoformat()
                if (
                    nxt in inv["crude"]
                ):  # the newest released week is used, never a later one
                    self.assertGreater(release(nxt), cutoff)
            if panel["cot_date"][t]:
                self.assertLessEqual(
                    next(
                        r["available"] for r in cot if r["date"] == panel["cot_date"][t]
                    ),
                    d,
                )
            if panel["entry"][t] >= 0:
                self.assertGreater(prices.sessions[panel["entry"][t]], d)

    def test_rewriting_unpublished_inventory_leaves_the_decision_unchanged(self):
        prices, curve, inv, release, cot, bw = synthetic_inputs()
        base, _ = P.build(prices, curve, inv, release, cot, bw, first="2006-01-06")
        t = 200
        d = base["date"][t]
        # weeks whose release falls after D: change them
        cutoff = datetime.combine(date.fromisoformat(d), time(14, 30), NY)
        inv2 = {
            k: {p: (v * 2 if release(p) > cutoff else v) for p, v in s.items()}
            for k, s in inv.items()
        }
        alt, _ = P.build(prices, curve, inv2, release, cot, bw, first="2006-01-06")
        for f in ("crude_sa", "cush_sa", "crude_d4", "scarcity_long"):
            a, b = base["X"][f][t], alt["X"][f][t]
            self.assertTrue((np.isnan(a) and np.isnan(b)) or a == b, f)

    def test_outcomes_start_after_entry(self):
        prices, curve, inv, release, cot, bw = synthetic_inputs()
        panel, _ = P.build(prices, curve, inv, release, cot, bw, first="2006-01-06")
        t = 100
        e = panel["entry"][t]
        self.assertAlmostEqual(
            panel["Y"]["cl"][5][t], float(np.sum(prices.trade_ret[e + 1 : e + 6]))
        )
        self.assertAlmostEqual(
            panel["Y"]["sp13"][20][t], float(np.sum(curve[3]["ret"][e + 1 : e + 21]))
        )


def toy_panel(n=700, beta=0.0, seed=3):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=n)
    dates = fridays("2000-01-07", n)
    X = {f: rng.normal(size=n) for f in P.FEATURES}
    X["crude_sa"] = x
    Y = {o: {h: np.full(n, np.nan) for h in P.HORIZONS} for o in P.OUTCOMES}
    for h in P.HORIZONS:
        noise = np.convolve(rng.normal(0, 0.02, n + h), np.ones(h // 5), "valid")[
            :n
        ]  # overlapping windows
        Y["sp13"][h] = beta * x + noise
        Y["cl"][h] = noise
        Y["sp12"][h] = noise
    return dict(
        date=dates,
        X=X,
        Y=Y,
        entry=np.arange(n) * 5 + 1,
        i0=np.arange(n) * 5,
        mom12=rng.normal(size=n),
        vol20=np.abs(rng.normal(size=n)) + 0.2,
    )


class InferenceTest(unittest.TestCase):
    def test_planted_signal_is_detected_and_noise_is_not(self):
        reg = [None] * 700
        sig = S.insample(toy_panel(beta=0.02), ("crude_sa",), "sp13", 20, reg)
        self.assertLess(sig["p"], 0.001)
        self.assertGreater(sig["coefs"][0], 0)
        noise = S.insample(toy_panel(beta=0.0), ("crude_sa",), "sp13", 20, reg)
        self.assertGreater(noise["p"], 0.01)

    def test_walk_forward_trains_only_on_matured_outcomes(self):
        panel = toy_panel(beta=0.01)
        _, idx, pos = S.walk_forward(panel, ("crude_sa",), "sp13", 20)
        j = 400
        altered = dict(
            panel,
            Y={
                **panel["Y"],
                "sp13": {**panel["Y"]["sp13"], 20: panel["Y"]["sp13"][20].copy()},
            },
        )
        # outcomes of decisions j-3.. (not matured by decision j: windows of 20 sessions = 4 weeks) are rewritten
        altered["Y"]["sp13"][20][j - 3 :] *= -50
        _, _, pos2 = S.walk_forward(altered, ("crude_sa",), "sp13", 20)
        np.testing.assert_array_equal(pos[: j + 1], pos2[: j + 1])
        self.assertFalse(np.array_equal(pos[j + 10 :], pos2[j + 10 :]))

    def test_wald_two_df_matches_closed_form(self):
        r = dict(beta=np.array([0.0, 1.0, 1.0]), cov=np.diag([1.0, 1.0, 1.0]))
        self.assertAlmostEqual(S.wald_p(r, [1, 2]), float(np.exp(-1.0)))
        self.assertAlmostEqual(S.wald_p(r, [1]), 0.3173105, places=6)

    def test_regime_rules(self):
        n = 400
        x = np.concatenate([np.zeros(300), np.full(100, -50.0)])
        x[:300] = np.random.default_rng(0).normal(size=300)
        s13 = np.full(n, 0.02)
        panel = dict(X={"crude_sa": x, "s13": s13})
        reg, pct = S.classify_regimes(panel)
        self.assertIsNone(reg[100])  # fewer than 260 weeks of history
        self.assertEqual(reg[310], "tight")  # very low stocks, backwardation
        panel["X"]["s13"] = -s13
        reg, _ = S.classify_regimes(panel)
        self.assertEqual(reg[310], "divergent")  # low stocks but contango


class ApiTest(unittest.TestCase):
    def test_handle_errors_without_cache_and_bad_parameters(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(api.ApiError) as e:
                api.handle("study", {"provenance": "reconstructed"}, root=Path(tmp))
            self.assertEqual(e.exception.status, 503)
            with self.assertRaises(api.ApiError):
                api.handle("study", {"x": 1}, root=Path(tmp))
            with self.assertRaises(api.ApiError):
                api.handle("nope", {}, root=Path(tmp))
            api.write_json(
                Path(tmp) / api.CACHE,
                dict(
                    payload=dict(signature={}),
                    curves={"s13.cl@5": dict(days=["d"], net=[0.1])},
                ),
            )
            self.assertEqual(
                api.handle(
                    "curve",
                    {"test": "s13.cl@5", "provenance": "reconstructed"},
                    root=Path(tmp),
                )["net"],
                [0.1],
            )
            with self.assertRaises(api.ApiError) as e:
                api.handle(
                    "curve",
                    {"test": "x.cl@5", "provenance": "reconstructed"},
                    root=Path(tmp),
                )
            self.assertEqual(e.exception.status, 404)
            self.assertTrue(
                api.handle("study", {"provenance": "reconstructed"}, root=Path(tmp))[
                    "stale"
                ]
            )


if __name__ == "__main__":
    unittest.main()


def test_inventory_uses_latest_released_period_and_excludes_unreleased_comparison():
    prices, curve, inv, regular_release, cot, bw = synthetic_inputs(n_weeks=20)
    late_period = "2005-01-07"

    def release(period):
        if period == late_period:
            return regular_release(period) + timedelta(days=40)
        return regular_release(period)

    panel, _ = P.build(prices, curve, inv, release, cot, bw, first=late_period)
    decision = panel["date"].index("2005-02-11")
    assert panel["crude_week"][decision] == "2005-02-04"
    assert np.isnan(panel["X"]["crude_d4"][decision])
    after = panel["date"].index("2005-02-25")
    assert panel["crude_week"][after] == "2005-02-18"


def test_curve_includes_exit_settlement_and_cost_on_a_partial_week():
    prices, curve, *_ = synthetic_inputs(n_weeks=4)
    prices.trade_ret[:] = 0
    prices.price[:] = 50
    prices.roll[:] = False
    for end in (10, 11):
        panel = dict(entry=[5, end])
        sim = S.simulate(prices, curve, panel, [0, 1], [1, 1], "cl", 5, S.COSTS["base"])
        days = sim["curve"]["days"]
        assert days == sorted(set(days))
        assert days[-1] == sim["last"] == prices.sessions[end + 5]
        trades = 2 if end == 10 else 4
        expected = -trades * S.COSTS["base"]["cl"]["trade"] / 50
        assert np.isclose(sim["curve"]["net"][-1], expected)
        assert np.isclose(sim["ann_net"] * (end + 1) / 252, expected)


def test_short_history_has_no_null_calibration():
    panel = dict(X={f: np.arange(104) for f in P.FEATURES})
    assert S.null_calibration(panel) == dict(tests=0, share_05=None, share_01=None)


def test_strict_study_refuses_unverified_inputs(tmp_path):
    with pytest.raises(api.ApiError, match="Strict study unavailable") as error:
        api.handle("study", {}, tmp_path)
    assert error.value.status == 422
