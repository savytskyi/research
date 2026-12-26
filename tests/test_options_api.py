"""Options HTTP API (options/api.py) over a synthetic multi-snapshot database: validation, response
shapes, resolved comparison dates, missing history and NULL handling. No IBKR."""

import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stdout

sys.path.insert(0, str(Path(__file__).parent))

from backend.markets.options import api  # noqa: E402
from backend.markets.options.analytics import formulas as f, queries, snapshots  # noqa: E402
from options_api_fixture import build  # noqa: E402
from test_options_analytics import FUT, obs  # noqa: E402

LO = {"future": "CLZ6", "expiry": "20261117"}


class ApiCase(unittest.TestCase):
    settings = {}

    def setUp(self):
        self.fx = build()
        self.a = self.fx.analytics(**self.settings)
        self.addCleanup(self.fx.db.close)

    def call(self, endpoint, **params):
        return api.handle(self.a, endpoint, params)

    def fails(self, status, endpoint, **params):
        with self.assertRaises(api.ApiError) as ctx:
            self.call(endpoint, **params)
        self.assertEqual(ctx.exception.status, status, str(ctx.exception))
        return str(ctx.exception)


class CatalogTests(ApiCase):
    def test_futures_positions_and_tracking(self):
        out = self.call("futures", on="2026-10-12")
        self.assertEqual(
            [
                (r["local_symbol"], r["position"], r["position_label"], r["tracked"])
                for r in out["futures"]
            ],
            [("CLZ6", 1, "front", True), ("CLF7", 2, "second", False)],
        )
        clz6 = out["futures"][0]
        self.assertEqual((clz6["expiries"], clz6["expiries_with_data"]), (2, 1))
        self.assertEqual(clz6["latest_captured_at"], "2026-10-12T20:00:00.000Z")
        expired = self.call("futures", on="2026-12-01")["futures"]
        self.assertEqual(
            {(r["position"], r["position_label"]) for r in expired}, {(None, "expired")}
        )
        self.fails(400, "futures", symbol="../x")
        self.assertEqual(self.call("futures", symbol="NG")["status"], "no_data")

    def test_expiries(self):
        out = self.call("expiries", future="CLZ6", on="2026-10-12")
        rows = {r["expiry"]: r for r in out["expiries"]}
        self.assertEqual(
            [r["expiry"] for r in out["expiries"]], ["20261106", "20261117"]
        )
        lo = rows["20261117"]
        self.assertEqual(
            (
                lo["trading_class"],
                lo["monthly"],
                lo["contracts"],
                lo["snapshots"],
                lo["dte"],
            ),
            ("LO", True, 6, 4, 36),
        )
        self.assertEqual(lo["latest_snapshot"]["run_id"], self.fx.runs["current"])
        self.assertEqual(lo["latest_snapshot"]["completeness"]["oi"], 5 / 6)
        self.assertIsNone(
            rows["20261106"]["latest_snapshot"]
        )  # no data ever: never substituted
        self.assertEqual(
            self.call("expiries", future=str(FUT))["future"]["local_symbol"], "CLZ6"
        )  # conId works too
        self.fails(404, "expiries", future="CLQ9")
        self.fails(400, "expiries")

    def test_expiry_overview_uses_one_usable_run_and_respects_replay(self):
        out = self.call("expiry-overview")
        self.assertEqual(out["run_id"], self.fx.runs["current"])
        row = next(r for r in out["expiries"] if r["future"] == "CLZ6")
        self.assertEqual(
            (row["expiry"], row["contracts"], row["call_open_interest_count"]),
            ("20261117", 6, 3),
        )
        self.assertGreater(row["put_call_oi_ratio"], 0)
        self.assertEqual(row["put_paired_count"], 2)
        self.assertAlmostEqual(row["put_volume_oi"], (50 + 30) / (300 + 100))
        self.assertTrue(row["iv_points"])
        self.assertEqual(
            self.call("expiry-overview", as_of="2026-10-09T23:59:59Z")["run_id"],
            self.fx.runs["previous"],
        )
        self.assertEqual(self.call("expiry-overview", symbol="HG")["expiries"], [])

    def test_trading_scan_uses_one_capture_and_exact_option_delta(self):
        rows = {
            ((expiry_id, 95.0), "P"): obs(
                20, 10, 0.4, model_delta=-0.26, bid=0.4, ask=0.5
            )
            for expiry_id in (self.fx.lo, self.fx.weekly)
        }
        rows[(90.0, "P")] = obs(1, 0, 0.5, model_delta=-0.06)
        self.fx.run("2026-10-13", rows=rows)
        snapshots.refresh_catalog(self.fx.db)
        replay = dict(
            as_of="2026-10-13T23:59:59Z",
            min_dte=10,
            max_dte=40,
            delta_target=25,
            delta_band=3,
        )
        out = self.call("option-scan", **replay)
        self.assertEqual(
            [(r["future"], r["dte"], r["delta"], r["ask"]) for r in out["contracts"]],
            [("CLZ6", 24, -0.26, 0.5), ("CLZ6", 35, -0.26, 0.5)],
        )
        self.assertEqual(
            self.call("option-scan", **dict(replay, max_dte=30))["contracts"][0][
                "expiry"
            ],
            "20261106",
        )
        self.assertEqual(
            self.call("option-scan", **dict(replay, as_of="2026-10-12T23:59:59Z"))[
                "contracts"
            ],
            [],
        )
        self.fails(400, "option-scan", min_dte=40, max_dte=20)

    def test_trading_iv_uses_real_brackets_and_reports_short_history(self):
        rows = {((self.fx.weekly, 95.0), right): obs(1, 1, 0.3) for right in "CP"}
        rows.update({(95.0, right): obs(1, 1, 0.5) for right in "CP"})
        self.fx.run("2026-10-13", rows=rows)
        snapshots.refresh_catalog(self.fx.db)
        out = self.call("trading-volatility", as_of="2026-10-13T23:59:59Z")
        self.assertEqual(out["rank"]["status"], "insufficient_history")
        self.assertEqual(out["rank"]["observations"], 1)
        self.assertTrue(30 < out["rank"]["current"] < 50)
        self.assertIsNone(
            self.call("trading-volatility", as_of="2026-10-12T23:59:59Z")["rank"][
                "current"
            ]
        )

    def test_trading_rv_uses_exact_futures_contract_and_lags_capture(self):
        bars = [
            dict(session_date=day, close=close)
            for day, close in (
                ("2026-10-02", 70),
                ("2026-10-05", 72),
                ("2026-10-06", 71),
                ("2026-10-07", 74),
                ("2026-10-08", 73),
                ("2026-10-09", 71),
                ("2026-10-12", 500),
            )
        ]
        with mock.patch(
            "backend.markets.options.analytics.trading.futures_bars", return_value=bars
        ) as fetch:
            data = self.call("trading-rv", **LO)
        self.assertEqual(fetch.call_args.args[1:], ("daily", "CL", FUT))
        self.assertEqual(data["realized"]["rv5"]["end"], "2026-10-09")
        self.assertEqual(data["realized"]["rv5"]["status"], "ok")
        self.assertIsNone(data["realized"]["rv20"]["value"])

    def test_snapshots_pagination_and_presets(self):
        out = self.call("snapshots", limit="2", **LO)
        r = self.fx.runs
        self.assertEqual(
            [s["run_id"] for s in out["snapshots"]], [r["current"], r["previous"]]
        )
        first = out["snapshots"][0]
        self.assertEqual(
            (first["trading_date"], first["captured_at"], first["usable"]),
            ("2026-10-12", "2026-10-12T20:00:00.000Z", True),
        )
        self.assertEqual(first["run"]["status"], "ok")
        self.assertIn("started_at", first["run"])
        self.assertAlmostEqual(first["completeness"]["gamma"], 5 / 6)
        page = self.call("snapshots", limit="2", cursor=out["next_cursor"], **LO)
        self.assertEqual(
            [s["run_id"] for s in page["snapshots"]], [r["week"], r["month"]]
        )
        self.assertIsNone(page["next_cursor"])
        self.assertEqual(
            {k: v["snapshot"]["run_id"] for k, v in out["presets"].items()},
            {
                "current": r["current"],
                "prior": r["previous"],
                "previous": r["previous"],
                "1w": r["week"],
                "1m": r["month"],
            },
        )
        ranged = self.call("snapshots", start="2026-10-01", end="2026-10-09", **LO)
        self.assertEqual(
            [s["trading_date"] for s in ranged["snapshots"]],
            ["2026-10-09", "2026-10-05"],
        )
        with_failed = self.call("snapshots", include_incomplete="1", **LO)["snapshots"]
        self.assertEqual(
            [(s["run_id"], s["usable"]) for s in with_failed][0], (r["failed"], False)
        )
        replay = self.call("snapshots", as_of="2026-10-12T19:59:59Z", **LO)
        self.assertEqual(
            [s["run_id"] for s in replay["snapshots"]],
            [r["previous"], r["week"], r["month"]],
        )
        self.assertEqual(
            replay["history"],
            dict(
                captures=3,
                sessions=3,
                first_session="2026-09-10",
                last_session="2026-10-09",
            ),
        )
        self.fails(400, "snapshots", limit="0", **LO)
        self.fails(400, "snapshots", start="12/10/2026", **LO)


class SmileTests(ApiCase):
    def test_series_identify_resolved_snapshots(self):
        out = self.call("smile", compare="previous,1w,1m,2026-10-06,2026-08-01", **LO)
        series = {s["key"]: s for s in out["series"]}
        self.assertEqual(
            list(series),
            ["current", "previous", "1w", "1m", "2026-10-06", "2026-08-01"],
        )
        self.assertEqual(
            {k: (s["snapshot"] or {}).get("trading_date") for k, s in series.items()},
            {
                "current": "2026-10-12",
                "previous": "2026-10-09",
                "1w": "2026-10-05",
                "1m": "2026-09-10",
                "2026-10-06": "2026-10-05",
                "2026-08-01": None,
            },
        )
        self.assertEqual(
            series["1m"]["requested_date"], "2026-09-12"
        )  # nearest at or before, reported
        self.assertEqual(series["2026-10-06"]["duplicate_of"], "1w")
        missing = series["2026-08-01"]
        self.assertEqual((missing["status"], missing["curves"]["otm"]), ("no_data", []))
        self.assertTrue(missing["reason"])
        self.assertEqual(len(out["warnings"]), 1)
        self.assertIn("2026-08-01", out["warnings"][0])

    def test_modes_and_x_axis(self):
        otm = self.call("smile", **LO)["series"][0]
        points = {p["strike"]: p for p in otm["curves"]["otm"]}
        self.assertEqual(
            (points[90.0]["source_right"], points[100.0]["source_right"]), ("P", "C")
        )
        self.assertEqual(points[90.0]["x"], 90.0)
        self.assertAlmostEqual(otm["atm_iv"], 0.455)
        detail = points[90.0]["contracts"]
        self.assertEqual([c["right"] for c in detail], ["P"])
        self.assertEqual(
            set(detail[0]),
            {
                "right",
                "iv",
                "iv_source",
                "model_iv",
                "bid_iv",
                "ask_iv",
                "open_interest",
                "volume",
            },
        )
        self.assertEqual(detail[0]["iv"], points[90.0]["iv"])
        both = self.call("smile", mode="both", x="moneyness", **LO)
        curves = both["series"][0]["curves"]
        self.assertEqual(set(curves), {"calls", "puts"})
        self.assertEqual([p["iv"] for p in curves["puts"]], [0.52, 0.46, 0.49])
        self.assertIn("open_interest", curves["puts"][0])
        self.assertAlmostEqual(curves["calls"][0]["x"], (90 / 95 - 1) * 100)
        self.assertEqual(both["x_label"], "Moneyness (K/F - 1, %)")
        self.assertEqual(
            set(self.call("smile", mode="puts", **LO)["series"][0]["curves"]), {"puts"}
        )
        self.fails(400, "smile", mode="straddle", **LO)
        self.fails(400, "smile", x="delta", **LO)
        self.fails(400, "smile", compare="current", **LO)
        self.fails(400, "smile", compare="last-tuesday", **LO)


class StrikeEndpointTests(ApiCase):
    settings = dict(volume_min_periods=2)

    def strikes(self, endpoint, **params):
        out = self.call(endpoint, **LO, **params)
        return out, {r["strike"]: r for r in out["strikes"]}

    def test_oi_against_each_comparison(self):
        for compare, base in (
            ("previous", 90.0),
            ("1w", 80.0),
            ("1m", 50.0),
            ("2026-10-06", 80.0),
        ):
            out, rows = self.strikes("oi", compare=compare)
            row = rows[95.0]
            self.assertEqual(
                (row["call_oi"], row["put_oi"], row["total_oi"]), (200.0, 100.0, 300.0)
            )
            self.assertEqual(
                (row["call_oi_compare"], row["total_oi_compare"]), (base, 2 * base)
            )
            self.assertEqual(
                (row["call_oi_change"], row["total_oi_change"]),
                (200.0 - base, 300.0 - 2 * base),
            )
            self.assertAlmostEqual(
                row["call_oi_change_pct"], (200.0 - base) / base * 100
            )
        out, _ = self.strikes("oi", compare="2026-10-06")
        self.assertEqual(out["snapshots"]["comparison"]["key"], "custom")
        self.assertEqual(
            out["snapshots"]["comparison"]["snapshot"]["trading_date"], "2026-10-05"
        )
        self.assertEqual(
            out["snapshots"]["current"]["snapshot"]["captured_at"],
            "2026-10-12T20:00:00.000Z",
        )
        _, ranged = self.strikes("oi", strike_min="92", strike_max="100")
        self.assertEqual(sorted(ranged), [95.0, 100.0])

    def test_chain_contracts_with_every_comparison(self):
        out = self.call("chain", **LO)
        self.assertEqual(
            set(out["snapshots"]), {"current", "prior", "previous", "1w", "1m"}
        )
        rows = {(r["strike"], r["right"]): r for r in out["contracts"]}
        call = rows[(95.0, "C")]
        self.assertEqual(call["open_interest"], 200.0)
        self.assertEqual(
            (call["oi_change_previous"], call["oi_change_1w"], call["oi_change_1m"]),
            (110.0, 120.0, 150.0),
        )
        self.assertIn("iv_change_vol_points_1w", call)
        self.assertIn("volume_spike_flag", call)
        ranged = self.call("chain", strike_min="92", strike_max="100", **LO)[
            "contracts"
        ]
        self.assertEqual(sorted({r["strike"] for r in ranged}), [95.0, 100.0])

    def test_missing_history_is_reported_not_zero(self):
        out, rows = self.strikes("oi", compare="2026-08-01")
        comparison = out["snapshots"]["comparison"]
        self.assertEqual(
            (comparison["status"], comparison["snapshot"]), ("no_data", None)
        )
        self.assertEqual(comparison["requested_date"], "2026-08-01")
        self.assertEqual(len(out["warnings"]), 1)
        row = rows[95.0]
        self.assertEqual(
            (row["call_oi_compare"], row["call_oi_change"], row["call_oi_change_flag"]),
            (None, None, "no_base"),
        )

    def test_oi_requires_an_earlier_publication_and_matching_contracts(self):
        current, previous = (self.fx.runs[k] for k in ("current", "previous"))
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_observations SET market_data_type = 3 WHERE run_id = ? "
                "AND option_contract_id IN (SELECT id FROM option_contracts WHERE strike = 95 AND \"right\" = 'C')",
                (previous,),
            )
            self.fx.db.execute(
                "DELETE FROM option_observations WHERE run_id = ? "
                "AND option_contract_id IN (SELECT id FROM option_contracts WHERE strike = 90 AND \"right\" = 'P')",
                (previous,),
            )
        _, rows = self.strikes("oi")
        self.assertEqual(rows[95.0]["call_oi_change_flag"], "source_mismatch")
        self.assertIsNone(rows[95.0]["total_oi_change"])
        self.assertEqual(rows[90.0]["total_oi_change_flag"], "contract_set_mismatch")
        self.assertIsNotNone(rows[90.0]["call_oi_change"])

        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_snapshot_runs SET oi_trading_date = '2026-10-08' WHERE id IN (?, ?)",
                (current, previous),
            )
        out, rows = self.strikes("oi")
        self.assertEqual(out["comparison_issue"], "no_earlier_oi_session")
        self.assertIsNone(rows[90.0]["call_oi_change"])

    def test_comparison_not_earlier_than_current_is_flagged(self):
        same, _ = self.strikes("oi", compare="2026-10-12")
        self.assertEqual(
            same["snapshots"]["comparison"]["snapshot"]["run_id"],
            self.fx.runs["current"],
        )
        self.assertIn("resolves to the current snapshot", same["warnings"][0])
        replay, _ = self.strikes(
            "oi", as_of="2026-10-06T00:00:00Z", compare="2026-10-10"
        )
        self.assertEqual(
            replay["snapshots"]["current"]["snapshot"]["trading_date"], "2026-10-05"
        )
        self.assertIsNone(replay["snapshots"]["comparison"]["snapshot"])
        self.assertIn("after the current snapshot", replay["warnings"][0])
        smile = self.call(
            "smile", as_of="2026-10-06T00:00:00Z", compare="1w,2026-10-12", **LO
        )
        self.assertEqual(len(smile["warnings"]), 1)
        self.assertIsNone(smile["series"][-1]["snapshot"])
        self.assertIn("after the current snapshot", smile["warnings"][0])

    def test_null_values(self):
        _, rows = self.strikes("oi")
        row = rows[100.0]
        self.assertEqual(
            (row["call_oi"], row["put_oi"], row["total_oi"]), (400.0, None, None)
        )  # strict combined sum
        self.assertEqual(
            (row["put_oi_change"], row["put_oi_change_flag"]), (None, "no_current")
        )
        _, gex = self.strikes("gex")
        self.assertIsNone(gex[100.0]["put_gamma"])
        self.assertIsNone(gex[100.0]["total_gross_gamma_exposure"])
        self.assertIsNotNone(gex[100.0]["call_gross_gamma_exposure"])
        buffer = (
            io.StringIO()
        )  # through the process entry point: NULL is JSON null, never 0 or NaN
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "options.sqlite3"
            build(path).db.close()
            with (
                mock.patch.dict(os.environ, OPTIONS_DB=str(path)),
                redirect_stdout(buffer),
            ):
                api.main(["oi", json.dumps(LO)])
        self.assertNotIn("NaN", buffer.getvalue())
        row = {
            r["strike"]: r for r in json.loads(buffer.getvalue())["data"]["strikes"]
        }[100.0]
        self.assertEqual(
            (row["put_oi"], row["total_oi"], row["call_oi"]), (None, None, 400.0)
        )

    def test_volume_average_and_spike(self):
        out, rows = self.strikes("volume")
        self.assertEqual(
            out["baseline"]["trading_dates"], ["2026-09-10", "2026-10-05", "2026-10-09"]
        )
        row = rows[95.0]
        self.assertEqual(
            (row["call_volume"], row["put_volume"], row["total_volume"]),
            (20.0, 30.0, 50.0),
        )
        self.assertAlmostEqual(row["call_volume_avg"], (5 + 8 + 9) / 3)
        self.assertEqual(row["call_volume_avg_count"], 3)
        self.assertAlmostEqual(row["call_volume_spike"], 20 / ((5 + 8 + 9) / 3))
        self.assertAlmostEqual(row["total_volume_spike"], 50 / ((10 + 16 + 18) / 3))
        self.assertIn("snapshots", out)
        self.assertEqual(list(out["snapshots"]), ["current"])

    def test_volume_insufficient_history(self):
        a = self.fx.analytics()  # default 5 baseline days; only 3 exist
        row = {r["strike"]: r for r in api.handle(a, "volume", LO)["strikes"]}[95.0]
        self.assertEqual(
            (row["call_volume_spike"], row["call_volume_spike_flag"]),
            (None, "insufficient_history"),
        )

    def test_gex(self):
        out, rows = self.strikes("gex", compare="1w")
        row = rows[95.0]
        gross_c, gross_p = (
            f.gross_gamma_exposure(0.06, oi, 1000.0, 95.0) for oi in (200.0, 100.0)
        )
        self.assertEqual((row["call_gamma"], row["put_gamma"]), (0.06, 0.06))
        self.assertAlmostEqual(row["total_gamma_oi"], 0.06 * 300)
        self.assertAlmostEqual(row["total_gross_gamma_exposure"], gross_c + gross_p)
        self.assertAlmostEqual(row["total_signed_gex_proxy"], gross_c - gross_p)
        self.assertAlmostEqual(row["put_signed_gex_proxy"], -gross_p)
        base = f.gross_gamma_exposure(0.045, 80.0, 1000.0, 95.0)
        self.assertAlmostEqual(row["call_gross_gamma_exposure_compare"], base)
        self.assertAlmostEqual(row["call_gross_gamma_exposure_change"], gross_c - base)
        self.assertAlmostEqual(
            row["total_signed_gex_proxy_change"], (gross_c - gross_p) - 0.0
        )  # base call - put = 0
        self.assertIn("NOT dealer gamma", out["definitions"]["signed_gex_proxy"])
        self.assertFalse([k for k in row if "dealer" in k])


class MoversTests(ApiCase):
    def test_rankings_by_side(self):
        out = self.call("movers", side="calls", **LO)
        rankings = out["rankings"]
        self.assertEqual(list(rankings), list(api.MOVER_METRICS))
        self.assertEqual(
            [
                (r["strike"], r["right"], r["rank_value"])
                for r in rankings["oi_increase"]["rows"]
            ],
            [(100.0, "C", 310.0), (95.0, "C", 110.0)],
        )
        self.assertEqual(
            [(r["strike"], r["oi_change"]) for r in rankings["oi_decrease"]["rows"]],
            [(90.0, -80.0)],
        )
        self.assertEqual(rankings["volume"]["rows"][0]["strike"], 100.0)
        self.assertEqual(
            rankings["iv_increase"]["rows"][0]["iv_change_vol_points"],
            (0.50 - 0.39) * 100,
        )
        self.assertEqual(rankings["volume_spike"]["status"], "insufficient_history")
        self.assertEqual(
            out["snapshots"]["comparison"]["snapshot"]["trading_date"], "2026-10-09"
        )
        puts = self.call("movers", side="puts", metrics="oi_increase", **LO)["rankings"]
        self.assertEqual(
            [r["strike"] for r in puts["oi_increase"]["rows"]], [90.0, 95.0]
        )  # 100P has NULL OI
        combined = self.call(
            "movers",
            side="combined",
            metrics="gross_gamma,oi",
            limit="1",
            against="1m",
            **LO,
        )
        self.assertEqual(combined["against"], "1m")
        self.assertEqual(combined["rankings"]["gross_gamma"]["rows"][0]["strike"], 95.0)
        self.assertIsNone(combined["rankings"]["oi"]["rows"][0]["right"])
        self.assertEqual(
            combined["rankings"]["oi"]["rows"][0]["oi_compare"], 100.0
        )  # 1M base: 50 + 50

    def test_no_comparison_status(self):
        fx = build()
        with fx.db:
            fx.db.execute(
                "UPDATE option_snapshot_runs SET status = ? WHERE id != ?",
                ("failed", fx.runs["current"]),
            )
            fx.db.execute("DELETE FROM option_catalog_runs")
        self.addCleanup(fx.db.close)
        out = api.handle(
            fx.analytics(), "movers", dict(LO, metrics="oi_increase,volume")
        )
        self.assertEqual(out["rankings"]["oi_increase"]["status"], "no_comparison")
        self.assertEqual(out["rankings"]["volume"]["status"], "ok")
        self.assertEqual(out["snapshots"]["comparison"]["status"], "no_data")

    def test_no_current_snapshot(self):
        out = self.call("movers", as_of="2020-01-01T00:00:00Z", **LO)
        self.assertEqual(out["status"], "no_data")
        self.assertEqual({r["status"] for r in out["rankings"].values()}, {"no_data"})

    def test_validation(self):
        self.fails(400, "movers", side="both", **LO)
        self.fails(400, "movers", against="2026-10-01", **LO)
        self.fails(400, "movers", metrics="oi,popularity", **LO)
        self.fails(400, "movers", limit="500", **LO)


class HistoryTests(ApiCase):
    def test_strike_history(self):
        out = self.call("strike-history", strike="95", right="C", **LO)
        points = out["points"]
        self.assertEqual(
            [p["trading_date"] for p in points],
            ["2026-09-10", "2026-10-05", "2026-10-09", "2026-10-12"],
        )
        self.assertEqual(
            [p["open_interest"] for p in points], [50.0, 80.0, 90.0, 200.0]
        )
        last = points[-1]
        for key in (
            "future_price",
            "volume",
            "iv",
            "delta",
            "gamma",
            "gamma_oi",
            "signed_gex_proxy",
            "captured_at",
        ):
            self.assertIn(key, last)
        self.assertAlmostEqual(last["gamma_oi"], 0.06 * 200)
        self.assertEqual(out["contract"]["right"], "C")
        self.assertEqual(
            out["coverage"], dict(expiry_snapshots=4, observed=4, missing=0)
        )
        ranged = self.call(
            "strike-history",
            strike="95",
            right="C",
            start="2026-10-01",
            end="2026-10-09",
            **LO,
        )
        self.assertEqual(len(ranged["points"]), 2)

    def test_null_gamma_and_errors(self):
        last = self.call("strike-history", strike="100", right="P", **LO)["points"][-1]
        self.assertEqual(
            (last["open_interest"], last["gamma"], last["gross_gamma_exposure"]),
            (None, None, None),
        )
        self.assertIn(
            "No C contract at strike 97.5",
            self.fails(404, "strike-history", strike="97.5", right="C", **LO),
        )
        self.fails(400, "strike-history", strike="95", right="X", **LO)
        self.fails(400, "strike-history", strike="abc", right="C", **LO)
        self.fails(400, "strike-history", right="C", **LO)


class HeatmapTests(ApiCase):
    def test_matrix(self):
        out = self.call("heatmap", metric="oi", side="calls", **LO)
        self.assertEqual(
            out["dates"], ["2026-09-10", "2026-10-05", "2026-10-09", "2026-10-12"]
        )
        self.assertEqual(out["strikes"], [90.0, 95.0, 100.0])
        self.assertEqual(
            out["values"][1], [50.0, 80.0, 90.0, 200.0]
        )  # values[strike][date]
        self.assertEqual(out["value_range"], dict(min=10.0, max=400.0))
        self.assertEqual(
            out["range"]["start"], "2026-04-15"
        )  # default: 180 days before the latest snapshot
        self.assertEqual(out["columns"][-1]["completeness"]["oi"], 5 / 6)
        change = self.call("heatmap", metric="oi_change", start="2026-10-05", **LO)
        self.assertEqual(
            change["values"][1], [60.0, 20.0, 120.0]
        )  # first column compares with 09-10
        self.assertEqual(change["values"][2][-1], None)  # 100P OI NULL -> combined NULL
        gex = self.call("heatmap", metric="signed_gex_proxy", **LO)
        self.assertEqual(gex["unit"], "usd_per_1pct")
        self.assertIn("NOT dealer gamma", gex["definitions"]["signed_gex_proxy"])
        snap = self.call(
            "heatmap", metric="iv", granularity="snapshot", start="2026-10-01", **LO
        )
        self.assertEqual(snap["dates"][-1], "2026-10-12T20:00:00.000Z")
        for metric in api.HEATMAP_METRICS:
            self.assertEqual(
                self.call("heatmap", metric=metric, **LO)["status"], "ok", metric
            )

    def test_validation(self):
        self.fails(400, "heatmap", **LO)
        self.fails(400, "heatmap", metric="delta", **LO)
        self.fails(
            400, "heatmap", metric="oi", start="2020-01-01", end="2026-10-12", **LO
        )
        self.fails(
            400,
            "heatmap",
            metric="oi",
            granularity="snapshot",
            start="2026-01-01",
            **LO,
        )
        self.fails(
            400, "heatmap", metric="oi", start="2026-10-12", end="2026-10-01", **LO
        )


class OverviewTests(ApiCase):
    def test_summary(self):
        out = self.call("overview", **LO)
        s = out["summary"]
        self.assertEqual((s["call_oi"], s["put_oi"]), (610.0, 400.0))
        self.assertAlmostEqual(s["put_call_oi_ratio"], 400 / 610)
        self.assertEqual((s["call_volume"], s["put_volume"]), (101.0, 85.0))
        self.assertAlmostEqual(s["put_call_volume_ratio"], 85 / 101)
        self.assertAlmostEqual(s["atm_iv"], 0.455)
        self.assertEqual((s["future_price"], out["dte"]), (95.0, 36))
        self.assertAlmostEqual(
            s["call_gross_gamma_exposure"] + s["put_gross_gamma_exposure"],
            s["gross_gamma_exposure"],
        )
        self.assertEqual(
            (out["coverage"]["put_oi"], out["coverage"]["call_oi"]), (2, 3)
        )
        self.assertEqual(out["comparison"]["call_oi"], 270.0)
        self.assertEqual(out["changes"]["call_oi"], 340.0)
        self.assertAlmostEqual(out["changes"]["atm_iv"], 0.455 - 0.39)
        self.assertEqual(
            [r["strike"] for r in out["top"]["oi"]], [90.0, 95.0]
        )  # 100 unranked: put OI NULL
        self.assertEqual(out["top"]["volume"][0]["strike"], 100.0)
        self.assertEqual(out["top"]["gross_gamma"][0]["strike"], 95.0)
        self.assertEqual(
            out["snapshots"]["comparison"]["snapshot"]["trading_date"], "2026-10-09"
        )

    def test_missing_comparison_and_replay(self):
        out = self.call("overview", compare="2026-08-01", **LO)
        self.assertEqual((out["comparison"], out["changes"]), (None, None))
        self.assertEqual(out["snapshots"]["comparison"]["status"], "no_data")
        self.assertTrue(out["warnings"])
        replay = self.call("overview", as_of="2026-10-06T00:00:00Z", **LO)
        self.assertEqual(
            replay["snapshots"]["current"]["snapshot"]["trading_date"], "2026-10-05"
        )
        self.assertEqual(
            replay["snapshots"]["comparison"]["snapshot"]["trading_date"], "2026-09-10"
        )
        self.fails(400, "overview", as_of="yesterday", **LO)


class ErrorTests(ApiCase):
    def test_invalid_future_or_expiry(self):
        self.assertIn(
            "No option expiry", self.fails(404, "oi", future="CLZ6", expiry="20991231")
        )
        self.fails(404, "smile", future="CLQ9", expiry="20261117")
        self.fails(400, "oi", future="CLZ6", expiry="Nov26")
        self.fails(400, "oi", future="CLZ6")
        self.fails(400, "gex", future="CL Z6!", expiry="20261117")
        self.assertEqual(
            self.call("oi", future="CLZ6", expiry="2026-11-17")["status"], "ok"
        )  # dashed date accepted
        self.fails(404, "nonsense")

    def test_ambiguous_expiry_needs_class(self):
        self.fx.expiry(FUT, "LOX", "20261117", [95.0])
        self.assertIn("ambiguous", self.fails(400, "oi", **LO))
        self.assertEqual(
            self.call("oi", **LO, **{"class": "LO"})["expiry"]["trading_class"], "LO"
        )

    def test_expiry_without_data(self):
        out = self.call("oi", future="CLZ6", expiry="20261106")
        self.assertEqual((out["status"], out["strikes"]), ("no_data", []))
        self.assertEqual(out["snapshots"]["current"]["status"], "no_data")
        self.assertEqual(
            self.call("heatmap", future="CLZ6", expiry="20261106", metric="oi")[
                "status"
            ],
            "no_data",
        )
        self.assertEqual(
            self.call("overview", future="CLZ6", expiry="20261106")["summary"], None
        )

    def test_process_envelope(self):
        def envelope(*argv):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                api.main(list(argv))
            return json.loads(buffer.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "options.sqlite3"
            missing = api.run("futures", {}, db_path=path)
            self.assertEqual(missing["status"], "unavailable")
            self.assertFalse(path.exists())  # a read never creates the database
            build(path).db.close()
            self.assertEqual(
                api.run("oi", LO, db_path=path)["strikes"][1]["call_oi"], 200.0
            )
        self.assertEqual(
            envelope("nonsense"),
            dict(ok=False, status=404, error="Unknown options endpoint: nonsense"),
        )
        self.assertEqual(envelope("futures", "{not json")["status"], 400)
        self.assertEqual(envelope("futures", "[]")["status"], 400)


class CatalogQueryTests(unittest.TestCase):
    def test_catalog_queries_run(self):
        # (The SQLite EXPLAIN QUERY PLAN index checks do not apply to DuckDB.)
        fx = build()
        self.addCleanup(fx.db.close)
        snapshots.refresh_catalog(fx.db)
        self.assertEqual(
            [r["local_symbol"] for r in queries.futures_catalog(fx.db, "CL")],
            ["CLZ6", "CLF7"],
        )
        self.assertTrue(queries.expiries_catalog(fx.db, FUT))
        listed = snapshots.list_snapshots(
            fx.db, fx.lo, start="2026-10-01", before=("2026-10-12T20:00:00.000Z", 9)
        )
        self.assertTrue(listed)
        self.assertEqual(queries.contract(fx.db, fx.lo, 95.0, "C")["right"], "C")


class CommitChannelTests(unittest.TestCase):
    """A request reads on a read connection; the caches it materializes are 'derived' commits (the web server's
    response cache follows options.data.commit only); nothing stays open after the request."""

    def test_request_cache_writes_never_touch_the_data_marker(self):
        from backend.markets.options.store import OptionsStore
        from options_gamma_api_fixture import build as build_gamma

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "options.sqlite3"
            build_gamma(path).db.close()
            database = OptionsStore(path).storage.database("options")
            data, derived = (
                database.commit_marker("data"),
                database.commit_marker("derived"),
            )
            before = data.stat().st_mtime_ns
            self.assertEqual(
                api.run("gamma-series", {"rank": "1"}, db_path=path)["status"], "ok"
            )
            self.assertEqual(
                data.stat().st_mtime_ns, before
            )  # catalog, summaries, profiles: derived only
            self.assertTrue(derived.exists())
            touched = derived.stat().st_mtime_ns
            self.assertEqual(
                api.run("gamma-series", {"rank": "1"}, db_path=path)["status"], "ok"
            )
            self.assertEqual(
                derived.stat().st_mtime_ns, touched
            )  # cached: a read-only request writes nothing
            # No connection is left open: a writer of collected data in this process proceeds at once.
            with OptionsStore(path).write(priority="urgent") as con:
                con.execute("UPDATE option_snapshot_runs SET error = 'x' WHERE id = 1")
            self.assertGreater(data.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
