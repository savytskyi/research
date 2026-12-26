"""Managed-money momentum model (positioning_model): price bases, features, publication lag, walk-forward without
future information, estimators, evaluation and the API envelope."""

from datetime import date, timedelta
import json
import math
from pathlib import Path
import random
import tempfile
import unittest

import numpy as np
import pytest

from backend.analytics.positioning_model import (
    api,
    backtest as bt,
    estimators,
    features as feat,
    prices as px,
)

CFG = dict(
    horizons=[5, 10, 20],
    vol_window=20,
    vol_short=10,
    vol_long=40,
    price_max_lag_days=3,
    max_gap_days=8,
    state_window=30,
    state_min=10,
    train_weeks=60,
    min_train_weeks=40,
    inner_validation_weeks=10,
    lambdas=[0.001, 0.01, 0.1, 1.0],
    band_residuals=30,
    min_band_residuals=10,
    bands=[0.8, 0.95],
    dm_lag=2,
    nonlinear=dict(rounds=20, learning_rate=0.1, min_leaf=5, refit_every=4),
    scenario_weekly_sd=[-1, 0, 1],
)


def business_days(start, n):
    out, d = [], date.fromisoformat(start)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def synthetic(weeks=160, seed=7, beta=20000.0, noise=3000.0):
    """Daily returns and weekly reports whose changes follow the weekly vol-normalized return plus noise."""
    rng = random.Random(seed)
    days = business_days("2015-01-01", weeks * 5 + 80)
    rets = [None] + [rng.gauss(0, 0.02) for _ in days[1:]]
    prices = px.DailyReturns(days, rets, ["cl_eia"] * len(days))
    tuesdays = [
        d for d in days if date.fromisoformat(d).weekday() == 1 and d > days[60]
    ]
    reports, net = [], 0.0
    for d in tuesdays:
        i = prices.index[d]
        r5 = sum(rets[i - 4 : i + 1])
        net += beta * r5 / 0.045 + rng.gauss(0, noise) - 0.02 * net
        reports.append(
            dict(
                date=d,
                available=(date.fromisoformat(d) + timedelta(days=3)).isoformat(),
                delay_note=None,
                net=round(net),
                long=round(max(net, 0) + 100000),
                short=round(max(-net, 0) + 100000),
                open_interest=1_000_000.0,
            )
        )
    return prices, reports


class PriceBasisTests(unittest.TestCase):
    def test_spot_fills_only_the_uncovered_stretches(self):
        primary = {
            "2024-04-04": (0.01, "cl_eia"),
            "2024-04-05": (0.02, "cl_eia"),
            "2024-10-16": (0.03, "cl_ibkr"),
            "2024-10-17": (0.04, "cl_ibkr"),
        }
        spot = {
            "2024-04-03": 0.5,
            "2024-04-08": -0.01,
            "2024-10-15": 0.005,
            "2024-10-18": 0.002,
        }
        s = px.combine(
            primary, spot, [("2024-04-05", "2024-10-16"), ("2024-10-17", None)]
        )
        self.assertEqual(
            s.sessions,
            [
                "2024-04-04",
                "2024-04-05",
                "2024-04-08",
                "2024-10-15",
                "2024-10-16",
                "2024-10-17",
                "2024-10-18",
            ],
        )
        self.assertEqual(
            s.bases, ["cl_eia", "cl_eia", "spot", "spot", "cl_ibkr", "cl_ibkr", "spot"]
        )
        self.assertNotIn(
            "2024-04-03", s.sessions
        )  # inside the EIA span: the next CL return already spans that day

    def test_missing_cl_return_inside_a_span_stays_missing(self):
        primary = {
            "2020-01-02": (0.01, "cl_eia"),
            "2020-01-03": (None, "cl_eia"),
            "2020-01-06": (0.02, "cl_eia"),
        }
        s = px.combine(primary, {"2020-01-03": 0.5}, [("2020-01-06", None)])
        self.assertIsNone(s.log_returns[1])
        self.assertIsNone(s.cumulative(2, 2))
        self.assertFalse(s.window_complete(2, 2))

    def test_spot_log_returns_skip_non_positive_prices(self):
        out = px.spot_log_returns(
            {"2020-04-17": 18.27, "2020-04-20": -36.98, "2020-04-21": 8.91}
        )
        self.assertIsNone(out["2020-04-20"])
        self.assertIsNone(out["2020-04-21"])

    def test_cumulative_sd_and_spot_count(self):
        s = px.DailyReturns(
            ["a1", "a2", "a3", "a4"],
            [None, 0.01, -0.02, 0.03],
            ["cl_eia", "spot", "cl_eia", "spot"],
        )
        self.assertAlmostEqual(s.cumulative(3, 3), 0.02)
        self.assertAlmostEqual(s.sd(3, 3), float(np.std([0.01, -0.02, 0.03], ddof=1)))
        self.assertIsNone(s.cumulative(3, 4))  # the first session has no return
        self.assertEqual(s.spot_count(3, 3), 2)


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.prices, self.reports = synthetic(weeks=80)

    def test_volatility_normalized_momentum(self):
        d = self.reports[30]["date"]
        p = feat.price_features(self.prices, d, CFG)
        i = self.prices.index[d]
        r = self.prices.log_returns
        vol = float(np.std(r[i - 19 : i + 1], ddof=1))
        self.assertAlmostEqual(p["vol"], vol)
        for n in (5, 10, 20):
            self.assertAlmostEqual(p[f"r{n}"], sum(r[i - n + 1 : i + 1]))
            self.assertAlmostEqual(
                p[f"z{n}"], sum(r[i - n + 1 : i + 1]) / (vol * math.sqrt(n))
            )
        self.assertAlmostEqual(
            p["direction"], sum(feat.sign(p[f"r{n}"]) for n in (5, 10, 20)) / 3
        )
        self.assertAlmostEqual(
            p["strength"], sum(abs(p[f"z{n}"]) for n in (5, 10, 20)) / 3
        )

    def test_stale_price_gives_no_features(self):
        self.assertIsNone(feat.price_features(self.prices, "2030-01-01", CFG))

    def test_weekly_change_only_between_consecutive_reports(self):
        reports = [r for i, r in enumerate(self.reports) if i != 20]  # a missing week
        rows = feat.build_rows(reports, self.prices, CFG)
        gap = next(r for r in rows if r["date"] == self.reports[21]["date"])
        self.assertIsNone(gap["change"])
        self.assertIsNone(gap["prev_date"])
        ok = next(r for r in rows if r["date"] == self.reports[22]["date"])
        self.assertEqual(
            ok["change"], self.reports[22]["net"] - self.reports[21]["net"]
        )

    def test_unpublished_tuesdays_are_projected(self):
        rows = feat.build_rows(self.reports[:-3], self.prices, CFG)
        projected = [r["date"] for r in rows if not r["reported"]]
        self.assertEqual(projected[:3], [r["date"] for r in self.reports[-3:]])
        self.assertTrue(
            all(
                r["net"] is None and r["change"] is None
                for r in rows
                if not r["reported"]
            )
        )

    def test_position_state_uses_only_published_reports(self):
        reports = [dict(r) for r in self.reports]
        # Reports 40-43 published only after report 45's date (a shutdown catch-up).
        late = reports[45]["date"]
        for r in reports[40:44]:
            r["available"] = (date.fromisoformat(late) + timedelta(days=3)).isoformat()
        rows = feat.build_rows(reports, self.prices, CFG)
        f = feat.features(rows, 43, CFG)
        self.assertEqual(f["known"], 39)
        self.assertEqual(f["values"]["last_change"], rows[39]["change"])
        self.assertEqual(feat.known_index(rows, 47, rows[47]["date"]), 46)

    def test_contract_unit_must_be_1000_barrels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cot.csv"
            path.write_text(
                "observation_date,estimated_release_date,unit,open_interest,managed_money_long,managed_money_short\n"
                '2020-01-07,2020-01-10,"(CONTRACTS OF 1,000 BARRELS)",100,10,5\n'
                '2020-01-14,2020-01-17,"(CONTRACTS OF 100 BARRELS)",100,10,5\n'
            )
            with self.assertRaisesRegex(ValueError, "1,000 barrels"):
                feat.load_reports(tmp, "cot.csv")

    def test_shutdown_reports_become_available_after_catch_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cot.csv"
            path.write_text(
                "observation_date,estimated_release_date,unit,open_interest,managed_money_long,managed_money_short\n"
                '2013-09-24,2013-09-27,"(CONTRACTS OF 1,000 BARRELS)",100,10,5\n'
                '2013-10-08,2013-10-11,"(CONTRACTS OF 1,000 BARRELS)",100,12,5\n'
            )
            rows = feat.load_reports(tmp, "cot.csv")
            self.assertEqual(rows[0]["available"], "2013-09-27")
            self.assertEqual(rows[1]["available"], "2013-11-08")
            self.assertIn("shutdown", rows[1]["delay_note"])


class EstimatorTests(unittest.TestCase):
    def test_ridge_without_penalty_is_ols_and_contributions_add_up(self):
        rng = np.random.default_rng(1)
        X = rng.normal(size=(80, 3)) * [1, 5, 0.1] + [0, 2, 0]
        y = X @ [2.0, -1.0, 30.0] + rng.normal(size=80)
        m = estimators.Ridge(0).fit(X, y)
        ols = np.linalg.lstsq(np.c_[np.ones(80), X], y, rcond=None)[0]
        x = np.array([0.3, 1.0, -0.2])
        self.assertAlmostEqual(
            float(m.predict(x[None, :])[0]), float(ols[0] + x @ ols[1:]), places=8
        )
        self.assertAlmostEqual(
            m.intercept + float(m.contributions(x).sum()),
            float(m.predict(x[None, :])[0]),
            places=8,
        )

    def test_penalty_shrinks_coefficients(self):
        rng = np.random.default_rng(2)
        X = rng.normal(size=(60, 4))
        y = X @ [1.0, 1.0, 0.0, 0.0] + rng.normal(size=60)
        small, large = estimators.Ridge(0.001).fit(X, y), estimators.Ridge(10).fit(X, y)
        self.assertLess(np.abs(large.coef).sum(), np.abs(small.coef).sum())

    def test_choose_ridge_matches_explicit_fits(self):
        rng = np.random.default_rng(3)
        X = rng.normal(size=(70, 3))
        y = X @ [1.0, 0.5, 0.0] + rng.normal(size=70) * 2
        chosen = estimators.choose_ridge(X, y, [0.001, 0.1, 1.0, 10.0], 15)
        errs = {
            lam: float(
                np.mean(
                    (
                        estimators.Ridge(lam).fit(X[:-15], y[:-15]).predict(X[-15:])
                        - y[-15:]
                    )
                    ** 2
                )
            )
            for lam in [0.001, 0.1, 1.0, 10.0]
        }
        self.assertEqual(chosen.lam, min(errs, key=errs.get))

    def test_stumps_learn_a_step(self):
        x = np.linspace(-1, 1, 200)[:, None]
        y = np.where(x[:, 0] > 0.2, 5.0, -5.0)
        m = estimators.Stumps(rounds=60, learning_rate=0.3, min_leaf=10).fit(x, y)
        self.assertLess(float(np.abs(m.predict(x) - y).mean()), 0.5)


class WalkForwardTests(unittest.TestCase):
    def setUp(self):
        self.prices, self.reports = synthetic()
        self.rows = feat.build_rows(self.reports, self.prices, CFG)

    def test_recovers_a_momentum_driven_change_out_of_sample(self):
        F, preds, fits = bt.walk_forward(self.rows, CFG)
        weeks, table, dm, _ = bt.evaluate(
            self.rows, preds, list(bt.MODELS), "ridge", CFG
        )
        self.assertGreater(len(weeks), 50)
        self.assertGreater(table["ridge"]["r2_vs_unchanged"], 0.5)
        self.assertGreater(table["ridge"]["directional_accuracy"], 0.8)
        self.assertLess(
            dm["zero"]["stat"], 0
        )  # ridge has lower squared error than unchanged positions

    def test_no_future_information(self):
        """Changing every price and report after a cut-off leaves every earlier estimate unchanged."""
        F, preds, _ = bt.walk_forward(self.rows, CFG)
        cut = self.reports[110]["date"]
        rng = random.Random(99)
        rets = [
            r if d <= cut or r is None else rng.gauss(0, 0.05)
            for d, r in zip(self.prices.sessions, self.prices.log_returns)
        ]
        prices2 = px.DailyReturns(self.prices.sessions, rets, self.prices.bases)
        reports2 = [
            dict(r, net=r["net"] + (rng.gauss(0, 50000) if r["date"] > cut else 0))
            for r in self.reports
        ]
        rows2 = feat.build_rows(reports2, prices2, CFG)
        F2, preds2, _ = bt.walk_forward(rows2, CFG)
        checked = 0
        for m in bt.MODELS:
            for t, v in preds[m].items():
                if self.rows[t]["date"] <= cut:
                    self.assertAlmostEqual(
                        v, preds2[m][t], places=6, msg=f"{m} {self.rows[t]['date']}"
                    )
                    checked += 1
        self.assertGreater(checked, 100)

    def test_training_excludes_reports_published_after_the_estimate(self):
        reports = [dict(r) for r in self.reports]
        t = 100
        for r in reports[t - 3 : t]:  # three reports published only after week t
            r["available"] = (
                date.fromisoformat(reports[t]["date"]) + timedelta(days=10)
            ).isoformat()
        rows = feat.build_rows(reports, self.prices, CFG)
        _, preds, _ = bt.walk_forward(rows, CFG)
        reports_b = [
            dict(r, net=r["net"] + (1e6 if t - 3 <= i < t else 0))
            for i, r in enumerate(reports)
        ]
        rows_b = feat.build_rows(reports_b, self.prices, CFG)
        _, preds_b, _ = bt.walk_forward(rows_b, CFG)
        # Week t's estimate cannot see the unpublished reports (as targets or as position state).
        self.assertAlmostEqual(preds["ridge"][t], preds_b["ridge"][t], places=6)

    def test_bands_use_only_earlier_observed_errors(self):
        F, preds, _ = bt.walk_forward(self.rows, CFG)
        bands = bt.residual_bands(self.rows, preds["ridge"], CFG)
        t = sorted(bands)[20]
        errs = [
            self.rows[s]["change"] - preds["ridge"][s]
            for s in sorted(preds["ridge"])
            if s < t
            and self.rows[s]["change"] is not None
            and self.rows[s]["available"] <= self.rows[t]["date"]
        ][-30:]
        self.assertAlmostEqual(bands[t]["0.8"][0], float(np.quantile(errs, 0.1)))
        self.assertAlmostEqual(bands[t]["0.8"][1], float(np.quantile(errs, 0.9)))

    def test_level_estimate_chains_from_the_newest_published_report(self):
        F, preds, _ = bt.walk_forward(self.rows, CFG)
        bands = bt.residual_bands(self.rows, preds["ridge"], CFG)
        levels = bt.level_estimates(self.rows, F, preds["ridge"], bands)
        t = sorted(levels)[-1]
        k = F[t]["known"]
        self.assertAlmostEqual(
            levels[t][0],
            self.rows[k]["net"] + sum(preds["ridge"][j] for j in range(k + 1, t + 1)),
        )
        self.assertEqual(levels[t][1], t - k)


class EvaluationTests(unittest.TestCase):
    def test_scores(self):
        s = bt.scores([10, -10, 20, -20], [5, -5, -5, -10])
        self.assertAlmostEqual(s["rmse"], math.sqrt((25 + 25 + 625 + 100) / 4))
        self.assertAlmostEqual(s["r2_vs_unchanged"], 1 - 775 / 1000)
        self.assertAlmostEqual(s["directional_accuracy"], 0.75)

    def test_diebold_mariano_sign(self):
        rng = np.random.default_rng(4)
        good, bad = rng.normal(size=300), rng.normal(size=300) * 3
        d = bt.diebold_mariano(good, bad)
        self.assertLess(d["stat"], 0)
        self.assertLess(d["p"], 0.001)
        self.assertIsNone(bt.diebold_mariano(good[:5], bad[:5]))


class ApiTests(unittest.TestCase):
    def test_checked_in_model_config_loads(self):
        config = api.load_config(Path(__file__).resolve().parents[1])
        self.assertTrue(config["horizons"])

    def test_errors(self):
        with self.assertRaises(api.ApiError) as e:
            api.handle("nope", {})
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(api.ApiError):
            api.handle("model", {"as_of": "2020-01-01"})

    def test_compact_and_columns(self):
        self.assertEqual(
            api.compact({"a": 12345.678, "b": [0.123456, -150.4]}),
            {"a": 12346, "b": [0.1235, -150]},
        )
        self.assertEqual(
            api.columns([dict(a=1, b=2), dict(a=3, b=4)]),
            dict(fields=["a", "b"], rows=[[1, 2], [3, 4]]),
        )

    def test_build_on_synthetic_inputs(self):
        prices, reports = synthetic()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cot.csv").write_text(
                "observation_date,estimated_release_date,unit,open_interest,managed_money_long,managed_money_short\n"
                + "".join(
                    f'{r["date"]},{r["available"]},"(CONTRACTS OF 1,000 BARRELS)",{r["open_interest"]},{r["long"]},{r["short"]}\n'
                    for r in reports[:-2]
                )
            )
            cfg = dict(
                CFG,
                dataset="cot.csv",
                market="test",
            )
            cov = dict(
                cl_eia=dict(
                    first=prices.sessions[0],
                    last=prices.sessions[-1],
                    sessions=len(prices),
                ),
                cl_ibkr=dict(first=None, last=None, sessions=0),
                spot=dict(sessions=0, tail_sessions=0),
            )
            data = api.build(root, cfg, prices, cov)
        self.assertEqual(data["primary"], "ridge")
        self.assertEqual(
            [n["date"] for n in data["nowcast"]], [r["date"] for r in reports[-2:]]
        )
        self.assertEqual(
            data["nowcast"][1]["est_steps"], 2
        )  # chained from the newest published report
        fields = data["series"]["fields"]
        self.assertIn("est_net", fields)
        groups = data["drivers"][-1]
        self.assertAlmostEqual(
            groups["intercept"] + sum(g["contribution"] for g in groups["groups"]),
            groups["estimate"],
            places=6,
        )
        ids = [m["id"] for m in data["evaluation"]["models"]]
        self.assertEqual(ids, list(bt.MODELS))
        self.assertTrue(any("imperfect proxy" in c for c in data["caveats"]))
        json.dumps(data, allow_nan=False, default=api._clean)
        zero = next(s for s in data["latest"]["scenarios"] if s["weekly_sd"] == 0)
        self.assertNotIn(
            5, zero["flipped"]
        )  # an unchanged price leaves 5-session momentum at zero, not reversed


def test_later_outcomes_cannot_rewrite_primary_history(tmp_path, monkeypatch):
    prices, reports = synthetic()
    cutoff = 80
    original_reports = reports
    cfg = dict(CFG, dataset="cot.csv", market="test")

    def boosted_prediction(t):
        return 100_000.0 if t % 2 == 0 else -100_000.0

    fit_walk_forward = bt.walk_forward

    def walk_forward(rows, cfg):
        features, preds, fits = fit_walk_forward(rows, cfg)
        # Control the exploratory comparison so later outcomes can make it win
        # decisively. The ridge predictions and fits still come from walk-forward.
        preds["boosted"] = {
            t: ridge + 1000 if t <= cutoff else boosted_prediction(t)
            for t, ridge in preds["ridge"].items()
        }
        return features, preds, fits

    monkeypatch.setattr(bt, "walk_forward", walk_forward)
    monkeypatch.setattr(feat, "load_reports", lambda *_: reports)
    original = api.build(tmp_path, cfg, prices, {})

    reports = original_reports[: cutoff + 1]
    net = reports[-1]["net"]
    for t, report in enumerate(original_reports[cutoff + 1 :], cutoff + 1):
        net += boosted_prediction(t)
        reports.append(
            dict(
                report,
                net=net,
                long=max(net, 0) + 100_000,
                short=max(-net, 0) + 100_000,
            )
        )
    changed = api.build(tmp_path, cfg, prices, {})

    scores = changed["evaluation"]["models"]
    assert min(scores, key=lambda score: score["rmse"])["id"] == "boosted"
    dm = changed["evaluation"]["diebold_mariano"]["boosted"]
    assert dm["stat"] > 0 and dm["p"] < 0.05
    assert original["primary"] == changed["primary"] == "ridge"
    assert "exploratory comparison" in changed["labels"]["boosted"]
    assert "current stored COT vintage" in changed["history_note"]

    fields = original["series"]["fields"]
    assert changed["series"]["fields"] == fields
    cutoff_date = reports[cutoff]["date"]
    before = [row for row in original["series"]["rows"] if row[0] <= cutoff_date]
    after = [row for row in changed["series"]["rows"] if row[0] <= cutoff_date]
    for original_row, changed_row in zip(before, after, strict=True):
        for field, expected, actual in zip(
            fields, original_row, changed_row, strict=True
        ):
            assert type(actual) is type(expected), (original_row[0], field)
            if isinstance(expected, float):
                # Allow numerical roundoff while detecting even sub-contract revisions.
                assert actual == pytest.approx(expected, rel=0, abs=1e-8), (
                    original_row[0],
                    field,
                )
            else:
                assert actual == expected, (original_row[0], field)
    assert any(row[fields.index("lo80")] is not None for row in before)
    assert any(
        row[fields.index("estimate")] != row[fields.index("boosted")] for row in before
    )


def test_model_cache_ignores_saved_v2_result(tmp_path, monkeypatch):
    cfg = dict(CFG, dataset="cot.csv", market="test")
    prices, _ = synthetic(weeks=1)
    (tmp_path / "cot.csv").write_text("fixture COT input\n")

    monkeypatch.setattr(api, "load_config", lambda _: cfg)
    monkeypatch.setattr(px, "load", lambda _: (prices, {}))
    monkeypatch.setattr(api, "apply_price_feed", lambda data, _: data)

    legacy = tmp_path / "data/derived/positioning_model/model_v2.json"
    with monkeypatch.context() as legacy_version:
        legacy_version.setattr(api, "MODEL_VERSION", 2)
        api._write_json(
            legacy,
            dict(
                fingerprint=api.fingerprint(tmp_path, cfg, prices),
                data={"primary": "boosted"},
            ),
        )
    rebuilt = {"model_version": api.MODEL_VERSION, "primary": "ridge"}
    monkeypatch.setattr(api, "build", lambda *_: rebuilt)
    assert api.model_payload(tmp_path) == rebuilt
    assert json.loads((tmp_path / api.CACHE).read_text())["data"] == rebuilt

    def unexpected_build(*_):
        raise AssertionError("current version should use the rebuilt cache")

    monkeypatch.setattr(api, "build", unexpected_build)
    assert api.model_payload(tmp_path) == rebuilt


class PriceFeedTests(unittest.TestCase):
    """Stale CL futures bars degrade the payload, and spot-based unpublished weeks are withheld, never shown as fresh."""

    def payload(self, cl_last, price_session):
        fields = ["date", "reported", "estimate", "lo80", "est_net", "change"]
        return dict(
            inputs=dict(
                prices=dict(cl_eia=dict(last="2024-04-05"), cl_ibkr=dict(last=cl_last))
            ),
            nowcast=[
                dict(
                    date="2026-11-03",
                    estimate=-7000,
                    band80=[-1, 1],
                    band95=None,
                    est_net=20000,
                    est_net80=None,
                    est_steps=1,
                    price_session=price_session,
                )
            ],
            series=dict(
                fields=fields,
                rows=[
                    ["2026-10-27", True, 5.0, 1.0, 9.0, 4.0],
                    ["2026-11-03", False, -7000, -9000, 20000, None],
                ],
            ),
            drivers=[dict(date="2026-10-27"), dict(date="2026-11-03")],
            latest=dict(date="2026-11-03", scenarios=[dict(weekly_sd=0)]),
        )

    def test_fresh_feed_is_ok_and_untouched(self):
        data = api.apply_price_feed(
            self.payload("2026-11-04", "2026-11-03"), date(2026, 11, 5)
        )
        self.assertEqual(data["price_feed"]["status"], "ok")
        self.assertEqual(data["nowcast"][0]["estimate"], -7000)
        self.assertEqual(len(data["drivers"]), 2)

    def test_spot_based_nowcast_is_withheld_everywhere(self):
        data = api.apply_price_feed(
            self.payload("2026-10-28", "2026-11-03"), date(2026, 11, 5)
        )
        feed = data["price_feed"]
        self.assertEqual(
            (feed["status"], feed["withheld"], feed["age_days"]),
            ("degraded", ["2026-11-03"], 8),
        )
        self.assertTrue(data["nowcast"][0]["withheld"])
        self.assertIsNone(data["nowcast"][0]["estimate"])
        self.assertIsNone(data["nowcast"][0]["est_net"])
        self.assertEqual(
            data["series"]["rows"][1], ["2026-11-03", False, None, None, None, None]
        )
        self.assertEqual(
            data["series"]["rows"][0], ["2026-10-27", True, 5.0, 1.0, 9.0, 4.0]
        )  # published history kept
        self.assertEqual([d["date"] for d in data["drivers"]], ["2026-10-27"])
        self.assertEqual(data["latest"]["scenarios"], [])
        self.assertTrue(data["latest"]["withheld"])

    def test_stale_feed_without_spot_tail_degrades_but_keeps_futures_based_weeks(self):
        data = api.apply_price_feed(
            self.payload("2026-11-04", "2026-11-03"), date(2026, 11, 12)
        )
        self.assertEqual(data["price_feed"]["status"], "degraded")
        self.assertEqual(data["price_feed"]["withheld"], [])
        self.assertEqual(data["nowcast"][0]["estimate"], -7000)

    def test_cache_hit_still_gets_a_current_feed_status(self):
        prices, reports = synthetic()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(
                CFG,
                dataset="cot.csv",
                market="t",
            )
            (root / "config").mkdir()
            (root / api.CONFIG).write_text(json.dumps(cfg))
            (root / "cot.csv").write_text("x")
            cov = dict(
                cl_eia=dict(
                    first=prices.sessions[0],
                    last=prices.sessions[-1],
                    sessions=len(prices),
                ),
                cl_ibkr=dict(first=None, last=None, sessions=0),
                spot=dict(sessions=0, tail_sessions=0),
            )
            cached = self.payload(None, "2026-11-03")
            cached["inputs"]["prices"] = cov
            cached["nowcast"][0]["price_session"] = prices.sessions[-1]
            last = date.fromisoformat(prices.sessions[-1])

            def seed_cache(day):
                key = api.fingerprint(root, cfg, prices, today=day, coverage=cov)
                api._write_json(root / api.CACHE, dict(fingerprint=key, data=cached))

            seed_cache(last + timedelta(days=1))
            old = px.load
            px.load = lambda r: (prices, cov)
            try:
                last = date.fromisoformat(prices.sessions[-1])
                fresh = api.model_payload(root, today=last + timedelta(days=1))
                seed_cache(last + timedelta(days=30))
                stale = api.model_payload(root, today=last + timedelta(days=30))
                stored = json.loads((root / api.CACHE).read_text())
            finally:
                px.load = old
        self.assertEqual(fresh["price_feed"]["status"], "ok")
        self.assertEqual(stale["price_feed"]["status"], "degraded")
        self.assertNotIn(
            "price_feed", stored["data"]
        )  # the date-dependent status never enters the cache

    def test_model_version_is_part_of_the_cache_key(self):
        prices, _ = synthetic(weeks=10)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cot.csv").write_text("x")
            cfg = dict(dataset="cot.csv")
            a = api.fingerprint(root, cfg, prices)
            old = api.MODEL_VERSION
            api.MODEL_VERSION = old + 1
            try:
                b = api.fingerprint(root, cfg, prices)
            finally:
                api.MODEL_VERSION = old
            (root / "cot.csv").write_text("x,new_column")
            c = api.fingerprint(root, cfg, prices)
        self.assertNotEqual(a, b)
        self.assertNotEqual(
            a, c
        )  # re-extracting the COT file (new columns) also invalidates the cache


if __name__ == "__main__":
    unittest.main()


def test_delayed_middle_report_cannot_affect_position_state_or_residuals():
    prices, reports = synthetic()
    t = 100
    reports[t - 4]["available"] = reports[t + 1]["date"]

    def calculate():
        rows = feat.build_rows(reports, prices, CFG)
        f = feat.features(rows, t, CFG)
        forecasts = dict.fromkeys(range(t - 40, t + 1), 0)
        return f, bt.residual_bands(rows, forecasts, CFG)[t]

    baseline = calculate()
    reports[t - 4]["net"] += 1_000_000
    assert calculate() == baseline
    reports[t - 2]["available"] = reports[t + 1]["date"]
    assert feat.features(feat.build_rows(reports, prices, CFG), t, CFG) is None


def test_cache_date_and_coverage_are_model_inputs(tmp_path, monkeypatch):
    cfg = dict(CFG, dataset="cot.csv")
    (tmp_path / "cot.csv").write_text("fixture")
    prices, _ = synthetic(weeks=1)
    coverage = {"source": "initial"}
    calls = []

    def build(root, cfg, prices, coverage, now):
        calls.append(now.date())
        return dict(day=str(now.date()), source=coverage["source"])

    monkeypatch.setattr(api, "load_config", lambda _: cfg)
    monkeypatch.setattr(px, "load", lambda _: (prices, coverage))
    monkeypatch.setattr(api, "build", build)
    monkeypatch.setattr(api, "apply_price_feed", lambda data, _: data)
    for day in [5, 5, 4, 5]:
        today = date(2025, 1, day)
        assert api.model_payload(tmp_path, today=today) == dict(
            day=str(today), source="initial"
        )
    coverage["source"] = "restored"
    assert api.model_payload(tmp_path, today=today)["source"] == "restored"
    assert [d.day for d in calls] == [5, 4, 5, 5]
