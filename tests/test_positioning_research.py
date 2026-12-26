"""COT positioning predictability study (positioning_research): release calendar, point-in-time features, outcome
timing, statistics calibration, walk-forward without future information, execution costs and classification."""

from datetime import date, timedelta
import math
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pytest

from backend.analytics.positioning_research import (
    api,
    data,
    features as feat,
    stats as st,
    study,
)


def sessions(start, n):
    out, d = [], date.fromisoformat(start)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def synthetic_prices(n=2600, seed=1, start="2006-01-02", gap=None):
    rng = np.random.default_rng(seed)
    days = sessions(start, n)
    r = rng.normal(0, 0.02, n)
    r[0] = np.nan
    if gap:
        r[gap[0] : gap[1]] = np.nan
    price = 60 * np.exp(np.nancumsum(np.nan_to_num(r)))
    roll = np.zeros(n, bool)
    roll[::21] = True
    term = rng.normal(0, 0.01, n)
    return data.Prices(days, r, r.copy(), price, roll, term, ["cl_eia"] * n)


def synthetic_cot(prices, market="wti", signal=None, seed=2):
    """Weekly reports on Tuesdays; mm net % OI follows ``signal(i)`` when given, else noise."""
    rng = np.random.default_rng(seed)
    rows = []
    tuesdays = [d for d in prices.sessions if date.fromisoformat(d).weekday() == 1]
    for k, d in enumerate(tuesdays):
        oi = 1_000_000.0
        row = dict(date=d, oi=oi)
        for c in data.CATEGORIES:
            net = (signal(k) if (signal and c == "mm") else rng.normal(0, 0.05)) * oi
            row[c] = (
                200_000 + max(net, 0) + rng.normal(0, 1000),
                200_000 + max(-net, 0) + rng.normal(0, 1000),
            )
        row["available"], row["note"] = data.availability(market, d)
        rows.append(row)
    for i, r in enumerate(rows):
        r["decision"] = not any(
            q["available"] <= r["available"] for q in rows[i + 1 : i + 30]
        )
    return rows


class CalendarTest(unittest.TestCase):
    def test_federal_closures_are_not_business_days(self):
        for closed in (
            "2025-01-01",
            "2025-01-20",
            "2025-05-26",
            "2025-06-19",
            "2025-07-04",
            "2025-09-01",
            "2025-10-13",
            "2025-11-11",
            "2025-11-27",
            "2025-12-25",
            "2021-12-31",  # New Year 2022 fell on a Saturday
            "2020-07-03",  # Independence Day on a Saturday
            "2025-01-09",  # Extra closure by executive order
        ):
            self.assertFalse(data.is_federal_business_day(date.fromisoformat(closed)))
        self.assertTrue(data.is_federal_business_day(date(2025, 1, 2)))

    def test_release_rule(self):
        self.assertEqual(data.cftc_release("2024-10-08"), ("2024-10-11", False))
        self.assertEqual(
            data.cftc_release("2025-07-01"), ("2025-07-07", True)
        )  # Friday 4 July
        self.assertEqual(
            data.cftc_release("2024-11-26"), ("2024-12-02", True)
        )  # Thanksgiving
        self.assertEqual(
            data.cftc_release("2024-09-03"), ("2024-09-09", True)
        )  # Labor Day Monday before
        self.assertEqual(
            data.cftc_release("2024-05-21"), ("2024-05-24", False)
        )  # Memorial Day is the next week

    def test_availability_never_before_release(self):
        for d in ("2013-10-08", "2019-01-15", "2025-10-14"):
            a, note = data.availability("wti", d)
            self.assertIn("shutdown", note)
            self.assertGreater(a, data.cftc_release(d)[0])
        a, note = data.availability("brent", "2025-10-21")
        self.assertEqual(
            a, "2025-10-27"
        )  # ICE is not delayed by a US shutdown; one business day after the CFTC rule
        self.assertNotIn("shutdown", note)


class FeatureTest(unittest.TestCase):
    def test_trailing_statistics_are_point_in_time(self):
        prices = synthetic_prices(1800)
        cot = synthetic_cot(prices, signal=lambda k: math.sin(k / 9) * 0.1)
        f1 = feat.market_features(cot)
        # Changing a later report must not change any statistic of an earlier one.
        cot2 = [dict(r) for r in cot]
        cot2[-1]["mm"] = (cot2[-1]["mm"][0] * 3, cot2[-1]["mm"][1])
        f2 = feat.market_features(cot2)
        for d in [r["date"] for r in cot[:-1]]:
            self.assertEqual(f1[d]["mm.z"], f2[d]["mm.z"])
            self.assertEqual(f1[d]["mm.pct"], f2[d]["mm.pct"])
            self.assertEqual(f1[d]["mm.d4z"], f2[d]["mm.d4z"])
        first = next(i for i, r in enumerate(cot) if f1[r["date"]]["mm.z"] is not None)
        self.assertEqual(first, feat.MIN_HISTORY - 1)

    def test_entry_is_after_release_and_outcome_uses_later_returns(self):
        prices = synthetic_prices(1500)
        cot = {"wti": synthetic_cot(prices)}
        panel = feat.build_panel(cot, prices)
        for r in panel["wti"]:
            if r["entry"] is None:
                continue
            self.assertGreater(prices.sessions[r["entry"]], r["available"])
            self.assertGreater(r["available"], r["date"])
            o = r["out"][5]
            if o:
                e = r["entry"]
                self.assertAlmostEqual(
                    o[0], float(np.nansum(prices.trade_ret[e + 1 : e + 6]))
                )

    def test_outcome_window_across_a_gap_is_dropped(self):
        prices = synthetic_prices(600, gap=(300, 330))
        self.assertIsNone(prices.forward(295, 10))
        self.assertIsNotNone(prices.forward(330, 10))
        self.assertIsNotNone(prices.forward(280, 10))


class StatsTest(unittest.TestCase):
    def test_bh_and_holm(self):
        q = st.bh([0.01, 0.04, 0.03, None, 0.5])
        self.assertAlmostEqual(q[0], 0.04)
        self.assertAlmostEqual(q[2], 0.16 / 3)
        self.assertAlmostEqual(q[1], 0.16 / 3)
        self.assertIsNone(q[3])
        self.assertAlmostEqual(q[4], 0.5)
        h = st.holm([0.01, 0.04, 0.03])
        self.assertAlmostEqual(h[0], 0.03)
        self.assertAlmostEqual(h[2], 0.06)
        self.assertAlmostEqual(h[1], 0.06)

    def test_hac_rejects_at_nominal_rate_with_overlapping_returns(self):
        """Overlapping 4-week sums of noise against a persistent unrelated regressor: about 5% rejections, not more."""
        rng = np.random.default_rng(5)
        rej = 0
        trials = 300
        for _ in range(trials):
            e = rng.normal(size=820)
            y = np.convolve(e, np.ones(4), "valid")[:800]
            x = np.zeros(800)
            for i in range(1, 800):
                x[i] = 0.9 * x[i - 1] + rng.normal()
            r = st.ols_hac(y, x, 5)
            po = [st.ols_hac(y[o::4], x[o::4], 1)["p"][1] for o in range(4)]
            p = max(r["p"][1], float(np.median(po)))
            rej += p <= 0.05
        self.assertLess(rej / trials, 0.09)

    def test_wilson_and_binomial(self):
        lo, hi = st.wilson(5, 10)
        self.assertLess(lo, 0.5)
        self.assertGreater(hi, 0.5)
        self.assertAlmostEqual(st.binom_p(5, 10), 1.0)
        self.assertLess(st.binom_p(10, 10), 0.01)
        # Large n (>= 1030) must not overflow int->float in math.comb.
        p_large = st.binom_p(600, 1200)
        self.assertIsNotNone(p_large)
        self.assertAlmostEqual(p_large, 1.0, places=3)
        self.assertLess(st.binom_p(700, 1200), 1e-6)

    def test_spearman_handles_ties_and_constant_series(self):
        self.assertIsNone(st.spearman([5.0] * 12, list(range(12))))
        self.assertIsNone(st.spearman(list(range(12)), [0.0] * 12))
        # Symmetric tied series with identical orderings must still yield +1.0,
        # and reversed identical ties must yield -1.0.
        x = [1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
        self.assertAlmostEqual(st.spearman(x, x), 1.0)
        self.assertAlmostEqual(st.spearman(x, list(reversed(x))), -1.0)
        # Reordering tied entries must not manufacture correlation with a trend.
        flat_with_one_outlier = [0, 0, 0, 0, 0, 0, 0, 0, 0, 1]
        y = [1, 2, 3, 4, 5, 6, 7, 8, 9, 0]
        self.assertLess(st.spearman(flat_with_one_outlier, y), 0.0)

    def test_independent_count(self):
        self.assertEqual(st.independent_count([0, 5, 10, 15, 19], 20), 1)
        self.assertEqual(st.independent_count([0, 20, 40], 20), 3)

    def test_max_drawdown(self):
        self.assertAlmostEqual(st.max_drawdown([0.1, 0.05, 0.2, -0.1]), 0.3)


class StudyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.prices = synthetic_prices(3200, seed=3)
        cls.cot = {"wti": synthetic_cot(cls.prices, seed=4)}
        cls.panel = feat.build_panel(cls.cot, cls.prices)

    def test_noise_produces_no_supported_relationship(self):
        hyps = [h for h in study.hypotheses(["wti"]) if h["group"] in ("mm", "sd")]
        tests = []
        for hyp in hyps:
            for h in feat.HORIZONS:
                s = study.sample(self.panel, hyp, h)
                res = (
                    study.test_continuous(s, h)
                    if hyp["kind"] == "continuous"
                    else study.test_extreme(s, h, hyp["kind"])
                )
                if res is None or res.get("insufficient"):
                    continue
                res["ex_crisis"] = study.ex_crisis(s, h, hyp["kind"])
                pos, pred, bench = study.walk_forward(s, h, hyp["kind"])
                oos = study.oos_stats(s, pos, pred, bench, h, hyp["kind"])
                sims = (
                    {
                        k: study.simulate(self.prices, s, pos, h, c)
                        for k, c in study.COSTS.items()
                    }
                    if oos
                    else {}
                )
                tests.append(
                    dict(
                        id=f"{hyp['id']}@{h}",
                        hyp=hyp["id"],
                        h=h,
                        insample=res,
                        oos=oos,
                        sim=sims,
                        eras_agree=0,
                        eras_n=0,
                    )
                )
        study.classify(tests)
        self.assertTrue(tests)
        self.assertFalse([t for t in tests if t["status"] == "supported"])

    def test_walk_forward_trains_only_on_matured_outcomes(self):
        hyp = next(h for h in study.hypotheses(["wti"]) if h["id"] == "wti.mm.z")
        h = 20
        s = study.sample(self.panel, hyp, h)
        pos, _, _ = study.walk_forward(s, h, "continuous")
        # Corrupting outcomes that mature after decision j must not change its position.
        j = int(np.where(~np.isnan(pos))[0][10])
        s2 = dict(s)
        y = s["y"].copy()
        late = s["entry"] + h > s["entry"][j] - 1
        y[late] = 10.0
        s2["y"] = y
        pos2, _, _ = study.walk_forward(s2, h, "continuous")
        self.assertEqual(pos[j], pos2[j])

    def test_planted_signal_is_found(self):
        """A feature that genuinely leads returns must be detected (power check)."""
        prices = synthetic_prices(3200, seed=9)
        k_signal = {}

        def signal(k):
            k_signal[k] = math.sin(k / 7.0) * 0.1
            return k_signal[k]

        cot = synthetic_cot(prices, signal=signal, seed=10)
        panel = feat.build_panel({"wti": cot}, prices)
        # Plant: returns over the 5 sessions after entry follow the published mm z-score.
        r = prices.trade_ret.copy()
        for row in panel["wti"]:
            z = row["features"].get("mm.z")
            if z is not None and row["entry"] is not None and row["entry"] + 5 < len(r):
                r[row["entry"] + 1 : row["entry"] + 6] += 0.004 * z
        planted = data.Prices(
            prices.sessions,
            r,
            r.copy(),
            prices.price,
            prices.roll,
            prices.term,
            prices.basis,
        )
        panel = feat.build_panel({"wti": cot}, planted)
        hyp = next(h for h in study.hypotheses(["wti"]) if h["id"] == "wti.mm.z")
        s = study.sample(panel, hyp, 5)
        res = study.test_continuous(s, 5)
        self.assertLess(res["p"], 0.001)
        self.assertGreater(res["effect"], 0)
        pos, pred, bench = study.walk_forward(s, 5, "continuous")
        sim = study.simulate(planted, s, pos, 5, study.COSTS["base"])
        self.assertGreater(sim["sharpe_net"], 1.0)

    def test_costs_reduce_returns_and_rolls_are_charged(self):
        hyp = next(h for h in study.hypotheses(["wti"]) if h["id"] == "wti.mm.z")
        s = study.sample(self.panel, hyp, 5)
        pos = np.where(np.arange(len(s["y"])) % 2 == 0, 1.0, -1.0)
        free = study.simulate(self.prices, s, pos, 5, dict(trade=0.0, roll=0.0))
        base = study.simulate(self.prices, s, pos, 5, study.COSTS["base"])
        stress = study.simulate(self.prices, s, pos, 5, study.COSTS["stress"])
        self.assertAlmostEqual(free["total_cost"], 0.0)
        self.assertGreater(base["total_cost"], 0)
        self.assertGreater(stress["total_cost"], base["total_cost"])
        self.assertLess(base["ann_return_net"], free["ann_return_net"])
        roll_only = study.simulate(self.prices, s, pos, 5, dict(trade=0.0, roll=0.01))
        self.assertGreater(roll_only["total_cost"], 0)


class ApiTest(unittest.TestCase):
    def test_study_without_cache_is_503(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(api.ApiError) as ctx:
                api.handle("study", {"provenance": "reconstructed"}, root=tmp)
            self.assertEqual(ctx.exception.status, 503)

    def test_curve_and_stale_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data/clean/cftc").mkdir(parents=True)
            (root / data.COT["wti"]).write_text(
                "source,series,observation_date\nCFTC,cl_nymex,2026-10-27\n"
            )
            payload = dict(cot_signature=dict(wti="2026-10-20", brent=None), tests=[])
            api.write_json(
                root / api.CACHE,
                dict(
                    payload=payload,
                    curves={
                        "wti.mm.z@5": dict(
                            days=["2020-01-02"], net=[0.0], gross=[0.0], long_only=[0.0]
                        )
                    },
                ),
            )
            out = api.handle("study", {"provenance": "reconstructed"}, root=root)
            self.assertTrue(out["stale"])
            self.assertEqual(
                api.handle(
                    "curve",
                    {"test": "wti.mm.z@5", "provenance": "reconstructed"},
                    root=root,
                )["test"],
                "wti.mm.z@5",
            )
            with self.assertRaises(api.ApiError):
                api.handle(
                    "curve",
                    {"test": "nope@5", "provenance": "reconstructed"},
                    root=root,
                )
            with self.assertRaises(api.ApiError):
                api.handle("study", {"x": 1}, root=root)


if __name__ == "__main__":
    unittest.main()


def test_first_listed_return_cannot_bridge_missing_entry_settlement(
    monkeypatch, tmp_path
):
    from types import SimpleNamespace
    from backend.markets.pricing import clprices, clprices_ibkr

    def contract(days):
        return SimpleNamespace(
            days=days,
            log_returns=[None, 0.1, 0.2],
            prices=[60, 66, 73],
            contract=["CL"] * 3,
            held=[None] * 3,
            ranks={},
            last=days[-1],
        )

    eia = contract(["2024-04-03", "2024-04-04", "2024-04-05"])
    ibkr = contract(["2024-10-15", "2024-10-16", "2024-10-17"])
    monkeypatch.setattr(clprices, "ContinuousCL", lambda _: eia)
    monkeypatch.setattr(clprices_ibkr, "bars_available", lambda _: True)
    monkeypatch.setattr(
        clprices_ibkr,
        "load_bars",
        lambda _: ({"CL": dict.fromkeys(ibkr.days)}, None, None),
    )
    monkeypatch.setattr(clprices_ibkr, "IbkrContinuousCL", lambda *_: ibkr)
    monkeypatch.setattr(data, "load_spot", lambda _: {})
    prices, _ = data.load_prices(tmp_path)
    entry = prices.index["2024-10-16"]
    assert prices.forward(entry - 1, 1) is None
    assert np.isclose(prices.forward(entry, 1)[0], 0.2)
    assert prices.forward(-1, 1) is None


def test_long_reference_starts_at_entry_and_keeps_final_settlement_once():
    prices = synthetic_prices(7)
    prices.trade_ret[1:] = np.log1p([-0.2, 0.1, 0, 0, 0, -0.05])
    prices.price[:] = 50
    prices.roll[[1, 3]] = True
    curve = dict(days=prices.sessions[1:], gross=np.arange(6), net=np.arange(6) - 0.1)
    weekly = api.weekly_curve(curve, prices)
    assert weekly["days"] == [prices.sessions[1], prices.sessions[-1]]
    assert weekly["gross"] == [0, 5]
    assert weekly["net"] == [-0.1, 4.9]
    assert weekly["long_only"][0] == 0
    assert np.isclose(weekly["long_only"][1], 0.05 - study.COSTS["base"]["roll"] / 50)


def test_cached_reference_correction_leaves_study_and_strategy_unchanged(tmp_path):
    curve = dict(
        days=["2020-01-02", "2020-01-09", "2020-01-09"],
        net=[-0.001, 0.049, 0.049],
        gross=[0, 0.05, 0.05],
        long_only=[-0.020042, 0.029958, 0.029958],
    )
    api.write_json(tmp_path / api.CACHE, dict(curves={"wti.mm.z@5": curve}))
    result = api.handle(
        "curve", {"test": "wti.mm.z@5", "provenance": "reconstructed"}, tmp_path
    )
    assert result["long_only"] == [0, 0.05]
    for key in ("days", "gross", "net"):
        assert result[key] == curve[key][:2]
    assert api.load_cache(tmp_path)["curves"]["wti.mm.z@5"] == curve


def test_short_history_build_preserves_undefined_statistics(monkeypatch, tmp_path):
    prices = synthetic_prices(28)
    monkeypatch.setattr(data, "load_prices", lambda root: (prices, {}))
    monkeypatch.setattr(
        data, "load_cot", lambda root, market: synthetic_cot(prices, market)
    )
    payload = api.build(tmp_path)
    assert payload["verdict"]["tests"] == 0
    assert payload["null"]["reject_05"] is None
    assert payload["baseline"]["40"]["hit"] is None
    assert "Too few observations" in (tmp_path / api.REPORT_MD).read_text()
    assert (
        api.handle("study", {"provenance": "reconstructed"}, tmp_path)["verdict"]
        == payload["verdict"]
    )


def test_fragile_result_can_survive_adjustment_without_out_of_sample_history():
    test = dict(
        id="wti.mm.z@5",
        status="fragile",
        passed=2,
        q=0.03,
        q_oos=None,
        insample={"p": 0.01},
    )
    verdict = api.verdict(dict(tests=[test]))
    assert verdict["min_q_oos"] is None
    assert "in sample 0.03" in verdict["text"]
    assert "none survives" not in verdict["text"]


def test_constant_inputs_are_not_evidence_of_a_relationship():
    x, y = np.ones(100), np.arange(100)
    assert study.test_continuous(dict(x=x, y=y), 5) is None
    assert study.test_continuous(dict(x=y, y=x), 5) is None
    rows = [
        dict(features={"mm.d1_raw": 1}, week_ret=i, next_week_ret=i + 1, out={5: (i,)})
        for i in range(35)
    ]
    result = study.lead_lag({"wti": rows}, "wti", "mm")
    assert all(value is None for value in result["d1_raw"].values())


def test_roll_turnover_charges_only_the_tranches_carried_through_close():
    # Open at the first roll, replace half of the position at the second, and
    # liquidate everything at the third. The replacement needs two outrights.
    outright, spread = study.futures_turnover(
        np.array([0.0, 1.0, 1.0, 0.0]),
        np.array([0.0, 1.0, 0.5, 0.0]),
        np.array([False, True, True, True]),
    )
    np.testing.assert_array_equal(outright, [0.0, 1.0, 1.0, 1.0])
    np.testing.assert_array_equal(spread, [0.0, 0.0, 0.5, 0.0])


def test_strict_study_refuses_unverified_inputs(tmp_path):
    with pytest.raises(api.ApiError, match="Strict study unavailable") as error:
        api.handle("study", {}, tmp_path)
    assert error.value.status == 422
