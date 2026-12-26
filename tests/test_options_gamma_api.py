"""Gamma / GEX dashboard routes (options/gamma_api.py) over explicit multi-future fixtures, no IBKR.

Fixture: tests/options_gamma_api_fixture.py. At F = 100 a row's gross exposure is |Γ|·OI·100,000 USD.
Current snapshot (10-21) per strike of CLZ6, all expiries:
  90   C 0.01x100 -> 100k    P 0.01x300 -> 300k
  100  C 0.04x500 -> 2.0M (LO) + 0.06x100 -> 600k (LO1)    P 0.04x400 -> 1.6M (LO) + OI 0 -> 0 (LO1)
  110  C 0.01x200 -> 200k    P gamma NULL (OI 50)
CLZ6 gross 4.8M, signed +1.0M. CLF7: 80C 0.05x200 at F = 80 -> 640k, 80P OI NULL.
"""

import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))

from backend.markets.options import api  # noqa: E402
from backend.markets.options.analytics import gamma_profile as gp  # noqa: E402
from options_gamma_api_fixture import build, track  # noqa: E402
from test_options_gamma import F7, X6, Z6, chain as build_chain  # noqa: E402
from test_options_gamma_history import IVFixture  # noqa: E402

SIGNED_ENDPOINTS = (
    ("gamma-strikes", dict(future="CLZ6")),
    ("gamma-compare", dict(future="CLZ6")),
    ("gamma-contracts", {}),
    ("gamma-contributions", {}),
    ("gamma-expiry-contributions", dict(rank="1")),
    ("gamma-term", {}),
    ("gamma-profile", dict(future="CLZ6")),
    ("gamma-flip-history", dict(rank="1")),
    ("gamma-series", dict(rank="1")),
    ("gamma-heatmap", dict(future="CLZ6", metric="signed_gex_proxy")),
)


class GammaApiCase(unittest.TestCase):
    def setUp(self):
        self.fx = build()
        self.a = self.fx.analytics()
        self.addCleanup(self.fx.db.close)

    def call(self, endpoint, **params):
        return api.handle(self.a, endpoint, params)

    def fails(self, status, endpoint, **params):
        with self.assertRaises(api.ApiError) as ctx:
            self.call(endpoint, **params)
        self.assertEqual(ctx.exception.status, status, str(ctx.exception))
        return str(ctx.exception)


# 1. Current gamma by strike ------------------------------------------------------------------------
class StrikeTests(GammaApiCase):
    def test_individual_future_all_expiries(self):
        out = self.call("gamma-strikes", future="CLZ6")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(
            (
                out["future"]["contract"],
                out["future"]["contract_rank"],
                out["future"]["label"],
            ),
            ("CLZ6", 1, "Front · CLZ6"),
        )
        self.assertEqual(out["option_expiry"]["selection"], "all")
        self.assertAlmostEqual(out["future_price"], 100.0)
        k = {s["strike"]: s for s in out["strikes"]}
        self.assertEqual(sorted(k), [90.0, 100.0, 110.0])
        s = k[100.0]  # LO + LO1 summed per strike (one future = one price axis)
        self.assertEqual(
            (s["call_open_interest"], s["put_open_interest"], s["open_interest"]),
            (600.0, 400.0, 1000.0),
        )
        self.assertAlmostEqual(s["call_gross_gamma_exposure"], 2_600_000.0)
        self.assertAlmostEqual(s["put_gross_gamma_exposure"], 1_600_000.0)
        self.assertAlmostEqual(s["gross_gamma_exposure"], 4_200_000.0)
        self.assertAlmostEqual(s["signed_gex_proxy"], 1_000_000.0)
        self.assertAlmostEqual(s["call_gamma_oi"], 0.04 * 500 + 0.06 * 100)
        self.assertAlmostEqual(
            s["delta_oi"], 0.5 * 600 - 0.5 * 400
        )  # delta exposure, futures contracts
        self.assertAlmostEqual(s["moneyness_pct"], 0.0)
        self.assertIsNone(
            s["call_gamma"]
        )  # raw per-option gamma is not summed across expiries
        self.assertAlmostEqual(out["totals"]["gross_gamma_exposure"], 4_800_000.0)
        self.assertAlmostEqual(out["totals"]["signed_gex_proxy"], 1_000_000.0)
        self.assertEqual(len(out["quality"]["expiries_included"]), 2)

    def test_one_expiry(self):
        out = self.call("gamma-strikes", future="CLZ6", expiry="2026-11-17")
        self.assertEqual(
            out["option_expiry"],
            dict(
                selection="one",
                expiry="20261117",
                trading_class="LO",
                expiry_kind="monthly",
            ),
        )
        s = {r["strike"]: r for r in out["strikes"]}[100.0]
        self.assertAlmostEqual(
            s["call_gross_gamma_exposure"], 2_000_000.0
        )  # weekly excluded
        self.assertEqual(
            (s["call_gamma"], s["put_gamma"], s["call_gamma_source"]),
            (0.04, 0.04, "model"),
        )
        self.assertEqual(
            out["quality"]["expiries_included"],
            [
                dict(
                    contract="CLZ6",
                    option_expiry="20261117",
                    trading_class="LO",
                    expiry_kind="monthly",
                )
            ],
        )
        self.assertEqual(out["multiplier"], 1000.0)

    def test_rank_selects_contract_at_snapshot_and_strike_range(self):
        out = self.call("gamma-strikes", rank="2", strike_min="75", strike_max="85")
        self.assertEqual(out["future"]["contract"], "CLF7")
        self.assertEqual([s["strike"] for s in out["strikes"]], [80.0])
        old = self.call(
            "gamma-strikes", rank="1", as_of="2026-10-12T23:00:00Z"
        )  # replay: CLX6 was front
        self.assertEqual(old["future"]["contract"], "CLX6")
        self.assertEqual(old["quality"]["snapshot"]["trading_date"], "2026-10-12")

    def test_missing_gamma_is_flagged_not_hidden(self):
        out = self.call("gamma-strikes", future="CLZ6", expiry="20261117")
        s110 = {r["strike"]: r for r in out["strikes"]}[110.0]
        self.assertIsNone(
            s110["put_gross_gamma_exposure"]
        )  # NULL gamma -> NULL, never 0
        self.assertIsNone(s110["put_gamma"])
        self.assertAlmostEqual(
            s110["gross_gamma_exposure"], 200_000.0
        )  # the call side is still shown ...
        self.assertEqual(
            (s110["contracts"], s110["with_exposure"], s110["complete"]), (2, 1, False)
        )  # ... as partial
        q = out["quality"]
        self.assertFalse(q["complete"])
        self.assertEqual(
            {
                k: q["coverage"][k]
                for k in ("contracts", "with_oi", "with_gamma", "with_exposure")
            },
            dict(contracts=6, with_oi=6, with_gamma=5, with_exposure=5),
        )
        self.assertAlmostEqual(q["coverage"]["gamma_coverage"], 5 / 6)
        self.assertRegex(
            q["warnings"][0], r"CLZ6 20261117 LO: gamma exposure from 5 of 6 .*partial"
        )
        self.assertEqual(q["snapshot_timestamp"], "2026-10-21T19:00:00.000Z")

    def test_missing_oi_is_flagged(self):
        out = self.call("gamma-strikes", future="CLF7")
        s = out["strikes"][0]
        self.assertIsNone(s["put_open_interest"])
        self.assertIsNone(s["put_gross_gamma_exposure"])
        self.assertEqual(s["put_gamma"], None)  # all expiries: no raw gamma
        cov = out["quality"]["coverage"]
        self.assertEqual(
            (cov["with_oi"], cov["with_gamma"], cov["with_exposure"], cov["complete"]),
            (1, 2, 1, False),
        )
        self.assertAlmostEqual(cov["oi_coverage"], 0.5)

    def test_complete_selection(self):
        out = self.call(
            "gamma-strikes", future="CLZ6", expiry="20261106"
        )  # weekly: both rows complete (OI 0 is real)
        self.assertTrue(out["quality"]["complete"])
        self.assertEqual(out["quality"]["warnings"], [])
        put = out["strikes"][0]
        self.assertEqual(
            (put["put_open_interest"], put["put_gross_gamma_exposure"]), (0.0, 0.0)
        )


# 2. Historical strike comparison -----------------------------------------------------------------------
class CompareTests(GammaApiCase):
    def test_current_previous_1w_1m_custom(self):
        out = self.call(
            "gamma-compare", future="CLZ6", compare="previous,1w,1m,2026-10-12"
        )
        self.assertEqual(
            [s["key"] for s in out["series"]],
            ["current", "previous", "1w", "1m", "custom"],
        )
        by = {s["key"]: s for s in out["series"]}
        self.assertEqual(by["current"]["actual_date"], "2026-10-21")
        self.assertEqual(by["current"]["requested_at"], "latest")
        self.assertEqual(
            (by["previous"]["requested_date"], by["previous"]["actual_date"]),
            ("2026-10-21", "2026-10-19"),
        )
        self.assertEqual(
            (by["1w"]["requested_date"], by["1w"]["actual_date"]),
            ("2026-10-14", "2026-10-12"),
        )
        self.assertEqual(
            (by["1m"]["status"], by["1m"]["requested_date"], by["1m"]["actual_date"]),
            ("no_data", "2026-09-21", None),
        )
        self.assertEqual(by["1m"]["points"], [])
        self.assertEqual(
            (
                by["custom"]["label"],
                by["custom"]["requested_date"],
                by["custom"]["actual_date"],
            ),
            ("2026-10-12", "2026-10-12", "2026-10-12"),
        )
        for s in out["series"]:
            self.assertEqual(
                (s["contract"], s["option_expiry"]["selection"]), ("CLZ6", "all")
            )
        self.assertEqual(
            (by["current"]["contract_rank"], by["previous"]["contract_rank"]), (1, 2)
        )
        # ready to plot: per series, per strike
        p90 = {
            s["key"]: {p["strike"]: p for p in s["points"]}[90.0]
            for s in out["series"]
            if s["points"]
        }
        self.assertAlmostEqual(p90["current"]["put_gross_gamma_exposure"], 300_000.0)
        self.assertAlmostEqual(p90["previous"]["put_gross_gamma_exposure"], 1_700_000.0)
        change = {c["strike"]: c for c in by["previous"]["changes"]}[90.0]
        self.assertAlmostEqual(change["gross_gamma_exposure_change"], -1_400_000.0)
        self.assertAlmostEqual(
            by["previous"]["summary_changes"]["gross_gamma_exposure"]["change"],
            -1_400_000.0,
        )
        self.assertTrue(
            any("1m: no completed snapshot" in w for w in out["quality"]["warnings"])
        )

    def test_one_expiry_and_rank_keeps_actual_contract(self):
        out = self.call(
            "gamma-compare", rank="1", expiry="20261117", compare="previous"
        )
        prev = out["series"][1]
        self.assertEqual(
            (prev["contract"], prev["contract_rank"], prev["actual_date"]),
            ("CLZ6", 2, "2026-10-19"),
        )
        self.assertEqual(out["option_expiry"]["trading_class"], "LO")
        self.assertEqual(
            sorted(p["strike"] for p in out["series"][0]["points"]),
            [90.0, 100.0, 110.0],
        )

    def test_compare_validation(self):
        self.fails(400, "gamma-compare", future="CLZ6", compare="2026-10-01,2026-10-02")
        self.fails(400, "gamma-compare", future="CLZ6", compare="yesterday")


# 3. Contract summary --------------------------------------------------------------------------------------
class ContractTests(GammaApiCase):
    def test_all_futures_summary(self):
        out = self.call("gamma-contracts")
        rows = out["contracts"]
        self.assertEqual(
            [(r["label"], r["status"]) for r in rows],
            [("Front · CLZ6", "ok"), ("2nd · CLF7", "ok")],
        )
        z = rows[0]
        self.assertAlmostEqual(z["future_price"], 100.0)
        self.assertEqual(z["open_interest"], 100 + 300 + 500 + 400 + 200 + 50 + 100 + 0)
        self.assertAlmostEqual(z["gross_gamma_exposure"], 4_800_000.0)
        self.assertAlmostEqual(z["call_gross_gamma_exposure"], 2_900_000.0)
        self.assertAlmostEqual(z["put_gross_gamma_exposure"], 1_900_000.0)
        self.assertAlmostEqual(z["signed_gex_proxy"], 1_000_000.0)
        self.assertEqual(
            (
                z["largest_gross_gamma_strike"],
                z["call_wall"]["strike"],
                z["put_wall"]["strike"],
            ),
            (100.0, 100.0, 100.0),
        )
        self.assertAlmostEqual(z["put_wall"]["value"], 1_600_000.0)
        profile = self.a.gamma_price_profile("CL", futures=["CLZ6"])["futures"][0][
            "primary_signed_gex_zero_level"
        ]
        self.assertAlmostEqual(z["gamma_flip_proxy"], profile["price"], places=3)
        self.assertAlmostEqual(
            z["distance_to_gamma_flip_pct"], profile["distance_pct"], places=3
        )
        self.assertAlmostEqual(out["total"]["gross_gamma_exposure"], 5_440_000.0)
        self.assertEqual(out["quality"]["contracts_included"], ["CLZ6", "CLF7"])
        self.assertEqual(out["quality"]["missing_contracts"], [])

    def test_tracked_contract_without_options_is_listed_not_dropped(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        fx.run("2026-10-21", {(fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0)})
        track(fx, (X6, Z6, F7))
        out = api.handle(fx.analytics(), "gamma-contracts", {})
        self.assertEqual(
            [(r["contract"], r["status"]) for r in out["contracts"]],
            [("CLZ6", "ok"), ("CLF7", "no_data")],
        )
        self.assertIsNone(out["contracts"][1]["gross_gamma_exposure"])
        self.assertFalse(
            out["quality"]["complete"]
        )  # the 'CL total' would otherwise look like the whole curve
        self.assertEqual(
            [m["label"] for m in out["quality"]["missing_contracts"]], ["2nd · CLF7"]
        )
        self.assertIn("curve totals exclude them", out["quality"]["warnings"][0])
        contrib = api.handle(fx.analytics(), "gamma-contributions", {})
        self.assertEqual(
            [m["contract"] for m in contrib["quality"]["missing_contracts"]], ["CLF7"]
        )
        term = api.handle(fx.analytics(), "gamma-term", {})
        self.assertEqual(
            [(r["label"], r["status"]) for r in term["rows"]],
            [("Front · CLZ6", "ok"), ("2nd · CLF7", "no_data")],
        )
        self.assertFalse(term["quality"]["complete"])
        track(
            fx, (Z6,)
        )  # CLF7 outside the collector's months: no slot, and not reported missing
        term = api.handle(fx.analytics(), "gamma-term", {})
        self.assertEqual([r["contract"] for r in term["rows"]], ["CLZ6"])
        self.assertEqual(term["quality"]["missing_contracts"], [])

    def test_a_recovered_negative_run_id_selects_that_run(self):
        # Runs recovered from archived generations carry negative ids (maintenance/history_recovery).
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        z = {(fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0)}
        old = fx.run("2026-10-12", z)
        fx.run("2026-10-21", z)
        with fx.db:
            for table in (
                "option_observations",
                "option_underlying_quotes",
                "option_run_events",
            ):
                fx.db.execute(
                    f"UPDATE {table} SET run_id = -5 WHERE run_id = ?", (old,)
                )
            fx.db.execute(
                "UPDATE option_snapshot_runs SET id = -5 WHERE id = ?", (old,)
            )
        out = api.handle(fx.analytics(), "gamma-contracts", dict(run="-5"))
        self.assertEqual(out["quality"]["snapshot"]["run_id"], -5)

    def test_tracked_means_the_snapshots_own_run_selection(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        z = {(fx.z_lo, 100.0, "C"): (0.04, 500.0, 0.5, 100.0)}
        old = fx.run(
            "2026-10-12", z
        )  # meant to cover CLX6, CLZ6 and CLF7; only CLZ6 came back
        new = fx.run("2026-10-21", z)  # a later run that covers CLZ6 only
        with fx.db:
            fx.db.execute(
                "UPDATE option_snapshot_runs SET selected_futures = ? WHERE id = ?",
                (f'[{{"con_id": {X6}}}, {{"con_id": {Z6}}}, {{"con_id": {F7}}}]', old),
            )
            fx.db.execute(
                "UPDATE option_snapshot_runs SET selected_futures = ? WHERE id = ?",
                (f'[{{"con_id": {Z6}}}]', new),
            )
        a = fx.analytics()
        replay = api.handle(a, "gamma-contracts", dict(run=str(old)))
        self.assertEqual(
            [m["contract"] for m in replay["quality"]["missing_contracts"]],
            ["CLX6", "CLF7"],
        )
        self.assertEqual(
            [
                m["contract"]
                for m in api.handle(a, "gamma-term", dict(run=str(old)))["quality"][
                    "missing_contracts"
                ]
            ],
            ["CLX6", "CLF7"],
        )
        current = api.handle(a, "gamma-contracts", {})
        self.assertEqual(
            current["quality"]["missing_contracts"], []
        )  # CLF7 was not meant to be in this run
        self.assertTrue(current["quality"]["complete"])
        # a run that recorded no selection falls back to the latest run's, and says so
        with fx.db:
            fx.db.execute(
                "UPDATE option_snapshot_runs SET selected_futures = '[]' WHERE id = ?",
                (old,),
            )
        out = api.handle(fx.analytics(), "gamma-contributions", dict(run=str(old)))
        self.assertTrue(
            any(
                "recorded no futures selection" in w for w in out["quality"]["warnings"]
            )
        )
        self.assertEqual(
            out["quality"]["missing_contracts"], []
        )  # latest selection = CLZ6 only


# 4-5. Contributions ----------------------------------------------------------------------------------------
class ContributionTests(GammaApiCase):
    def test_contract_contribution(self):
        out = self.call("gamma-contributions")
        self.assertEqual(
            out["measures"],
            [
                "gross_gamma_exposure",
                "signed_gex_proxy",
                "call_gross_gamma_exposure",
                "put_gross_gamma_exposure",
                "delta_oi",
                "delta_notional",
            ],
        )
        rows = {r["contract"]: r for r in out["contracts"]}
        self.assertEqual(list(rows), ["CLZ6", "CLF7"])
        self.assertEqual(rows["CLZ6"]["label"], "Front · CLZ6")
        gross = rows["CLZ6"]["measures"]["gross_gamma_exposure"]
        self.assertAlmostEqual(gross["value"], 4_800_000.0)
        self.assertAlmostEqual(gross["share_of_total"], 4.8 / 5.44)
        self.assertAlmostEqual(out["totals"]["gross_gamma_exposure"], 5_440_000.0)
        self.assertAlmostEqual(
            sum(
                r["measures"]["gross_gamma_exposure"]["share_of_total"]
                for r in rows.values()
            ),
            1.0,
        )
        self.assertAlmostEqual(
            rows["CLF7"]["measures"]["signed_gex_proxy"]["share_of_total"], 0.64 / 1.64
        )
        self.assertAlmostEqual(
            rows["CLZ6"]["measures"]["put_gross_gamma_exposure"]["share_of_total"], 1.0
        )
        self.assertIsNone(out["others"])
        self.assertEqual(rows["CLF7"]["coverage"]["with_oi"], 1)
        top = self.call("gamma-contributions", top="1")
        self.assertEqual(top["others"]["gross_gamma_exposure"]["count"], 1)

    def test_expiry_contribution(self):
        out = self.call("gamma-expiry-contributions", future="CLZ6")
        self.assertEqual(out["future"]["label"], "Front · CLZ6")
        rows = {r["option_expiry"]: r for r in out["expiries"]}
        self.assertEqual(list(rows), ["20261106", "20261117"])  # by expiry date
        self.assertAlmostEqual(
            rows["20261106"]["measures"]["gross_gamma_exposure"]["share_of_total"],
            0.6 / 4.8,
        )
        self.assertAlmostEqual(
            rows["20261117"]["measures"]["gross_gamma_exposure"]["value"], 4_200_000.0
        )
        self.assertEqual(
            (rows["20261106"]["expiry_kind"], rows["20261117"]["expiry_kind"]),
            ("weekly_friday", "monthly"),
        )
        self.assertFalse(rows["20261117"]["coverage"]["complete"])
        self.assertTrue(rows["20261106"]["coverage"]["complete"])
        self.assertEqual(
            self.call("gamma-expiry-contributions", rank="2")["future"]["contract"],
            "CLF7",
        )
        self.assertEqual(
            self.call("gamma-expiry-contributions", rank="5")["status"], "no_data"
        )


# 6. Term structure --------------------------------------------------------------------------------------
class TermTests(GammaApiCase):
    def test_ranks_and_actual_symbols(self):
        out = self.call("gamma-term", as_of="2026-10-12T23:00:00Z")
        self.assertEqual(
            [(r["rank_label"], r["contract"]) for r in out["rows"]],
            [("Front", "CLX6"), ("2nd", "CLZ6"), ("3rd", "CLF7")],
        )
        z = out["rows"][1]
        self.assertAlmostEqual(z["gross_gamma_exposure"], 4_800_000.0)
        self.assertAlmostEqual(z["signed_gex_proxy"], 1_000_000.0)
        for key in (
            "call_gross_gamma_exposure",
            "put_gross_gamma_exposure",
            "delta_oi",
            "gamma_flip_proxy",
        ):
            self.assertIn(key, z)
        self.assertEqual(
            self.call("gamma-term", depth="1")["rows"][0]["contract"], "CLZ6"
        )


# 7. Price profile -----------------------------------------------------------------------------------------
class ProfileTests(GammaApiCase):
    def test_profile_fields_and_scenario_default(self):
        out = self.call("gamma-profile", future="CLZ6")
        self.assertEqual(out["scenario"]["id"], "calls_positive_puts_negative")
        self.assertEqual(len(out["points"]), 161)
        engine = self.a.gamma_price_profile("CL", futures=["CLZ6"])["futures"][0]
        for ours, theirs in zip(out["points"], engine["points"]):
            self.assertEqual(ours["price"], theirs["price"])
            self.assertEqual(
                ours["signed_gex"], theirs["signed_gex_proxy"]
            )  # scenario A = the proxy
            self.assertEqual(
                ours["call_contribution"], theirs["call_gross_gamma_exposure"]
            )
            self.assertEqual(
                ours["put_contribution"], -theirs["put_gross_gamma_exposure"]
            )
        self.assertAlmostEqual(out["future_price"], 100.0)
        self.assertEqual(out["zero_crossings"], engine["signed_gex_zero_levels"])
        self.assertEqual(
            out["nearest_zero_crossing"], engine["primary_signed_gex_zero_level"]
        )
        self.assertEqual(
            out["gross_gamma_max"], engine["gross_gamma_peaks"]["global_max"]
        )
        self.assertTrue(
            out["rate"]["fallback"]
        )  # no rate provider in the test: flagged

    def test_zero_crossing_closed_form_and_nearest(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        # 110 call and 90 put, equal OI / IV: signed = 0 at P = sqrt(110·90)·exp(-σ²T/2)
        fx.run(
            "2026-10-12",
            {
                (fx.z_lo, 110.0, "C"): (0.01, 1000.0, 0.2, 100.0, 0.35),
                (fx.z_lo, 90.0, "P"): (0.01, 1000.0, -0.2, 100.0, 0.35),
            },
        )
        a = fx.analytics()
        out = api.handle(a, "gamma-profile", dict(future="CLZ6", expiry="20261117"))
        years = gp.time_to_expiry(
            dict(
                trading_class="LO",
                option_expiry="20261117",
                captured_at="2026-10-12T19:00:00.000Z",
            ),
            a.profile_settings(),
        )
        expected = math.sqrt(110.0 * 90.0) * math.exp(-(0.35**2) * years / 2.0)
        self.assertEqual(len(out["zero_crossings"]), 1)
        self.assertAlmostEqual(
            out["nearest_zero_crossing"]["price"], expected, places=8
        )
        self.assertEqual(
            out["nearest_zero_crossing"]["direction"], "negative_to_positive"
        )
        self.assertAlmostEqual(
            out["nearest_zero_crossing"]["distance"], expected - 100.0, places=8
        )
        # dealers short everything: the curve is -gross, so there is no crossing
        short = api.handle(
            a, "gamma-profile", dict(future="CLZ6", scenario="dealers_short_all")
        )
        self.assertEqual(short["scenario"]["id"], "dealers_short_all")
        self.assertEqual(short["zero_crossings"], [])
        self.assertIsNone(short["nearest_zero_crossing"])
        for point in short["points"]:
            self.assertAlmostEqual(point["signed_gex"], -point["gross_gamma_exposure"])
        self.assertAlmostEqual(
            short["at_current"]["call_contribution"],
            -short["at_current"]["call_gross_gamma_exposure"],
        )

    def test_grid_and_expiry_selection(self):
        out = self.call(
            "gamma-profile", future="CLZ6", grid="abs", range="5", step="2.5"
        )
        self.assertEqual(
            [p["price"] for p in out["points"]], [95.0, 97.5, 100.0, 102.5, 105.0]
        )
        weekly = self.call(
            "gamma-profile",
            future="CLZ6",
            expiry="20261106",
            grid="abs",
            range="5",
            step="2.5",
        )
        self.assertLess(
            weekly["at_current"]["gross_gamma_exposure"],
            out["at_current"]["gross_gamma_exposure"],
        )
        self.assertEqual(
            weekly["quality"]["expiries_included"][0]["option_expiry"], "20261106"
        )
        self.fails(
            400, "gamma-profile", future="CLZ6", grid="abs", range="100", step="0.01"
        )
        self.fails(400, "gamma-profile", future="CLZ6", step="-1")
        self.fails(400, "gamma-profile", future="CLZ6", scenario="dealers_flat")

    def test_profile_reports_excluded_rows(self):
        out = self.call("gamma-profile", future="CLF7")  # 80P has no OI
        self.assertEqual(
            out["profile_coverage"]["excluded"]["no_open_interest"]["rows"], 1
        )
        self.assertTrue(
            any(
                "excluded from the price profile: no_open_interest" in w
                for w in out["quality"]["warnings"]
            )
        )
        self.assertFalse(out["quality"]["complete"])


# 8-9. History and rolls ---------------------------------------------------------------------------------
class HistoryTests(GammaApiCase):
    def test_flip_history(self):
        out = self.call("gamma-flip-history", future="CLZ6")
        self.assertEqual(out["view"], "contract")
        self.assertEqual(
            [p["trading_date"] for p in out["points"]],
            ["2026-10-12", "2026-10-19", "2026-10-21"],
        )
        engine = self.a.gamma_flip_history("CL", future="CLZ6")["points"]
        for ours, theirs in zip(out["points"], engine):
            self.assertEqual(ours["gamma_flip_proxy"], theirs["signed_gex_zero_level"])
            self.assertEqual(
                ours["distance_to_gamma_flip_pct"], theirs["distance_to_zero_level_pct"]
            )
            self.assertEqual(ours["signed_gex_at_current"], theirs["signed_gex_proxy"])
        self.assertAlmostEqual(out["points"][0]["signed_gex_at_current"], 1_000_000.0)
        self.assertEqual(out["points"][1]["gamma_regime"], "negative_proxy")
        self.assertEqual(
            out["quality"]["incomplete_points"], 3
        )  # 110P has no gamma in every snapshot

    def test_contract_series(self):
        out = self.call("gamma-series", future="CLZ6")
        self.assertEqual([p["contract_rank"] for p in out["points"]], [2, 2, 1])
        self.assertEqual(out["points"][2]["rank_change"], dict(from_rank=2, to_rank=1))
        self.assertEqual(out["roll_markers"], [])
        self.assertEqual(
            [p["put_wall"]["strike"] for p in out["points"]], [100.0, 90.0, 100.0]
        )
        self.assertEqual(
            [p["call_wall"]["strike"] for p in out["points"]], [100.0, 100.0, 100.0]
        )
        for key in (
            "gross_gamma_exposure",
            "signed_gex_proxy",
            "call_gross_gamma_exposure",
            "put_gross_gamma_exposure",
            "delta_oi",
            "gamma_flip_proxy",
            "coverage",
        ):
            self.assertIn(key, out["points"][0])

    def test_rank_series_roll_boundary(self):
        out = self.call("gamma-series", rank="1")
        self.assertEqual((out["view"], out["rank_label"]), ("rank", "Front"))
        self.assertEqual(
            [p["contract"] for p in out["points"]], ["CLX6", "CLX6", "CLZ6"]
        )
        self.assertEqual([p["roll_event"] for p in out["points"]], [False, False, True])
        self.assertEqual(
            out["roll_markers"],
            [
                dict(
                    snapshot_run_id=self.fx.runs["current"],
                    trading_date="2026-10-21",
                    old_contract="CLX6",
                    new_contract="CLZ6",
                    old_future_con_id=X6,
                    new_future_con_id=Z6,
                )
            ],
        )
        roll = out["points"][2]
        self.assertEqual((roll["old_contract"], roll["new_contract"]), ("CLX6", "CLZ6"))
        for change in roll[
            "change_from_previous"
        ].values():  # CLZ6 is never differenced against CLX6
            self.assertIsNone(change["change"])
            self.assertEqual(change["flag"], "roll")
        self.assertEqual(out["quality"]["contracts_included"], ["CLX6", "CLZ6"])
        flip = self.call("gamma-flip-history", rank="1")
        self.assertEqual(flip["roll_markers"], out["roll_markers"])
        self.assertEqual(flip["points"][2]["gamma_flip_change"]["flag"], "roll")

    def test_range_and_granularity(self):
        out = self.call(
            "gamma-series", future="CLZ6", start="2026-10-15", end="2026-10-20"
        )
        self.assertEqual([p["trading_date"] for p in out["points"]], ["2026-10-19"])
        self.fails(
            400, "gamma-series", future="CLZ6", start="2026-10-20", end="2026-10-15"
        )
        self.fails(400, "gamma-series", future="CLZ6", granularity="hourly")
        empty = self.call("gamma-series", future="CLZ6", end="2026-01-01")
        self.assertEqual(
            (empty["status"], empty["points"], empty["quality"]["complete"]),
            ("no_data", [], False),
        )


# 10. Heatmap ----------------------------------------------------------------------------------------------
class HeatmapTests(GammaApiCase):
    def test_pivot_all_expiries(self):
        out = self.call("gamma-heatmap", future="CLZ6")
        self.assertEqual(out["metric"], "gross_gamma_exposure")
        self.assertEqual(out["dates"], ["2026-10-12", "2026-10-19", "2026-10-21"])
        self.assertEqual(out["strikes"], [90.0, 100.0, 110.0])
        self.assertEqual(len(out["values"]), 3)
        for got, want in zip(out["values"][0], [400_000.0, 1_800_000.0, 400_000.0]):
            self.assertAlmostEqual(got, want)
        self.assertAlmostEqual(out["values"][1][0], 4_200_000.0)  # LO + LO1 summed
        self.assertEqual(out["columns"][0]["contract"], "CLZ6")
        self.assertFalse(out["columns"][0]["coverage"]["complete"])
        self.assertIsNone(out["scenario"])  # gross is unsigned

    def test_change_and_signed_metrics(self):
        change = self.call(
            "gamma-heatmap", future="CLZ6", metric="gross_gamma_exposure_change"
        )
        self.assertIsNone(change["values"][0][0])  # nothing before the first column
        self.assertAlmostEqual(change["values"][0][1], 1_400_000.0)
        self.assertAlmostEqual(change["values"][0][2], -1_400_000.0)
        self.assertTrue(change["change"])
        signed = self.call(
            "gamma-heatmap", future="CLZ6", expiry="20261117", metric="signed_gex_proxy"
        )
        self.assertAlmostEqual(signed["values"][0][2], 100_000.0 - 300_000.0)
        self.assertEqual(signed["scenario"]["id"], "calls_positive_puts_negative")
        call = self.call(
            "gamma-heatmap",
            future="CLZ6",
            metric="call_gross_gamma_exposure",
            start="2026-10-20",
        )
        self.assertEqual(call["dates"], ["2026-10-21"])
        self.assertIn("USD", call["unit"])

    def test_heatmap_validation(self):
        self.fails(400, "gamma-heatmap", rank="1")  # a rolling rank mixes price axes
        self.fails(400, "gamma-heatmap", future="CLZ6", metric="popularity")
        self.fails(
            400,
            "gamma-heatmap",
            future="CLZ6",
            granularity="snapshot",
            start="2026-01-01",
        )


# 11. Walls ------------------------------------------------------------------------------------------------
class WallTests(GammaApiCase):
    def test_walls_with_history(self):
        out = self.call("gamma-walls", future="CLZ6", compare="previous,1w", top="2")
        cur = out["current"]
        self.assertEqual(
            (
                cur["call_wall"]["strike"],
                cur["put_wall"]["strike"],
                cur["largest_gross_gamma_strike"],
            ),
            (100.0, 100.0, 100.0),
        )
        self.assertEqual([t["strike"] for t in cur["top_strikes"]], [100.0, 90.0])
        self.assertAlmostEqual(cur["top_strikes"][0]["value"], 4_200_000.0)
        prev = out["comparisons"][0]
        self.assertEqual(
            (prev["key"], prev["actual_date"], prev["put_wall"]["strike"]),
            ("previous", "2026-10-19", 90.0),
        )
        self.assertAlmostEqual(prev["put_wall"]["value"], 1_700_000.0)
        self.assertAlmostEqual(prev["moves"]["put_wall"]["change"], 10.0)  # 90 -> 100
        self.assertAlmostEqual(prev["moves"]["call_wall"]["change"], 0.0)
        self.assertEqual(out["comparisons"][1]["actual_date"], "2026-10-12")

    def test_missing_comparison(self):
        out = self.call("gamma-walls", future="CLZ6", compare="1m")
        m = out["comparisons"][0]
        self.assertEqual(
            (m["status"], m["call_wall"], m["moves"]), ("no_data", None, None)
        )
        self.assertTrue(any(w.startswith("1m:") for w in out["quality"]["warnings"]))


# 12. Missing expiries and the snapshot every part of a response reads --------------------------------------
class SnapshotScopeTests(GammaApiCase):
    def add_failed_expiry(self):
        """A CLZ6 weekly catalogued before every run (first_seen_at) that no run captured (e.g. it failed)."""
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_expiries SET first_seen_at = '2026-10-01T00:00:00.000Z'"
            )
        self.fx.expiry(Z6, "LO2", "20261113", [100.0])
        with self.fx.db:
            self.fx.db.execute(
                "UPDATE option_expiries SET first_seen_at = '2026-10-01T00:00:00.000Z'"
            )

    def test_missing_expiry_is_named_and_marks_totals_incomplete(self):
        self.add_failed_expiry()
        out = self.call(
            "gamma-strikes", future="CLZ6", expiry="20261106"
        )  # complete expiry, asked for alone
        self.assertTrue(out["quality"]["complete"])
        self.assertEqual(out["quality"]["missing_expiries"], [])
        out = self.call(
            "gamma-strikes", future="CLZ6"
        )  # all expiries: LO2 is not in the sum
        self.assertEqual(
            out["quality"]["missing_expiries"],
            [
                dict(
                    contract="CLZ6",
                    option_expiry="20261113",
                    trading_class="LO2",
                    expiry_kind="weekly_friday",
                    option_contracts=2,
                )
            ],
        )
        self.assertIn(
            "CLZ6: no data in the snapshot for option expiries 20261113 LO2; all-expiry totals exclude them",
            out["quality"]["warnings"],
        )
        self.assertFalse(out["quality"]["complete"])
        for endpoint, params in (
            ("gamma-contracts", {}),
            ("gamma-contributions", {}),
            ("gamma-term", {}),
            ("gamma-expiry-contributions", dict(future="CLZ6")),
            ("gamma-walls", dict(future="CLZ6")),
            ("gamma-compare", dict(future="CLZ6")),
            ("gamma-profile", dict(future="CLZ6")),
        ):
            q = self.call(endpoint, **params)["quality"]
            self.assertEqual(
                [e["option_expiry"] for e in q["missing_expiries"]],
                ["20261113"],
                endpoint,
            )
        series = self.call("gamma-series", future="CLZ6")
        self.assertTrue(all(p["missing_expiries"] for p in series["points"]))
        self.assertTrue(any("20261113 LO2" in w for w in series["quality"]["warnings"]))
        heat = self.call("gamma-heatmap", future="CLZ6")
        self.assertEqual(
            heat["columns"][-1]["missing_expiries"][0]["trading_class"], "LO2"
        )
        self.assertEqual(
            self.call("gamma-heatmap", future="CLZ6", expiry="20261117")["columns"][-1][
                "missing_expiries"
            ],
            [],
        )

    def test_expired_or_later_listed_expiries_are_not_missing(self):
        # CLX6 LO 20261020 has expired by 10-21; an expiry first seen after a run is not expected in it
        out = self.call("gamma-strikes", future="CLZ6", run=str(self.fx.runs["first"]))
        self.assertEqual(out["quality"]["missing_expiries"], [])
        self.fx.expiry(
            Z6, "LO3", "20261120", [100.0]
        )  # first_seen_at 't' sorts after every capture time
        self.assertEqual(
            self.call("gamma-strikes", future="CLZ6")["quality"]["missing_expiries"], []
        )

    def test_run_parameter(self):
        out = self.call("gamma-strikes", future="CLZ6", run=str(self.fx.runs["first"]))
        self.assertEqual(
            (
                out["quality"]["snapshot"]["trading_date"],
                out["future"]["contract_rank"],
            ),
            ("2026-10-12", 2),
        )
        walls = self.call(
            "gamma-walls",
            future="CLZ6",
            run=str(self.fx.runs["second"]),
            compare="previous",
        )
        self.assertEqual(
            (walls["current"]["actual_date"], walls["current"]["requested_at"]),
            ("2026-10-19", f"run {self.fx.runs['second']}"),
        )
        self.assertEqual(walls["comparisons"][0]["actual_date"], "2026-10-12")
        contracts = self.call("gamma-contracts", run=str(self.fx.runs["first"]))
        self.assertEqual(
            [r["contract"] for r in contracts["contracts"]], ["CLX6", "CLZ6", "CLF7"]
        )
        self.assertEqual(self.call("gamma-term", run="999")["status"], "no_data")
        self.fails(
            400, "gamma-strikes", future="CLZ6", run="1", as_of="2026-10-12T23:00:00Z"
        )

    def test_current_is_one_snapshot_for_every_route(self):
        # The latest run lost CLF7 (its expiries failed): every route reports no_data for CLF7 instead of one route
        # silently falling back to an older run that still had it.
        rows = {k: v for k, v in build_chain(self.fx).items() if k[0] != self.fx.f_lo}
        self.fx.run("2026-10-22", rows)
        self.a = (
            self.fx.analytics()
        )  # a request opens the database afresh (catalog refresh)
        for endpoint in (
            "gamma-strikes",
            "gamma-compare",
            "gamma-walls",
            "gamma-profile",
            "gamma-expiry-contributions",
        ):
            out = self.call(endpoint, future="CLF7")
            self.assertEqual(out["status"], "no_data", endpoint)
            self.assertEqual(
                out["quality"]["snapshot"]["trading_date"], "2026-10-22", endpoint
            )
        self.assertEqual(
            self.call("gamma-strikes", future="CLF7", run=str(self.fx.runs["current"]))[
                "status"
            ],
            "ok",
        )


# 12-13. Quality, scenario metadata, errors ------------------------------------------------------------------
class EnvelopeTests(GammaApiCase):
    def test_scenario_metadata_on_every_signed_response(self):
        for endpoint, params in SIGNED_ENDPOINTS:
            out = self.call(endpoint, **params)
            self.assertEqual(out["status"], "ok", endpoint)
            self.assertEqual(
                out["scenario"]["id"], "calls_positive_puts_negative", endpoint
            )
            self.assertEqual(
                out["scenario"]["positioning"], "inferred_not_observed", endpoint
            )
            self.assertIs(out["scenario"]["positioning_observed"], False, endpoint)
            self.assertTrue(out["scenario"]["hypothetical"], endpoint)

    def test_quality_on_every_response(self):
        for endpoint, params in SIGNED_ENDPOINTS + (
            ("gamma-walls", dict(future="CLZ6")),
        ):
            q = self.call(endpoint, **params)["quality"]
            self.assertIn("complete", q, endpoint)
            self.assertIn("warnings", q, endpoint)
            self.assertTrue(q["contracts_included"], endpoint)
            if "points" not in q:  # one-snapshot responses
                self.assertTrue(q["snapshot_timestamp"], endpoint)
                self.assertTrue(q["expiries_included"], endpoint)

    def test_no_snapshot(self):
        fx = IVFixture()
        self.addCleanup(fx.db.close)
        a = fx.analytics()
        for endpoint, params in SIGNED_ENDPOINTS + (
            ("gamma-walls", dict(future="CLZ6")),
        ):
            out = api.handle(a, endpoint, params)
            self.assertEqual(out["status"], "no_data", endpoint)
            self.assertFalse(out["quality"]["complete"], endpoint)

    def test_errors(self):
        self.fails(400, "gamma-strikes")  # neither future nor rank
        self.fails(400, "gamma-strikes", future="CLZ6", rank="1")
        self.fails(404, "gamma-strikes", future="CLQ9")
        self.fails(404, "gamma-strikes", future="CLZ6", expiry="20991231")
        self.fails(400, "gamma-strikes", rank="99")
        self.fails(
            400, "gamma-strikes", future="CLZ6", **{"class": "LO"}
        )  # class needs one expiry
        self.fails(400, "gamma-term", depth="0")
        self.fails(400, "gamma-contracts", scope="partial")
        self.fails(404, "gamma-compare", future="CLZ6", expiry="20991231")

    def test_unknown_endpoint_and_registration(self):
        for name in (
            "gamma-strikes",
            "gamma-compare",
            "gamma-contracts",
            "gamma-contributions",
            "gamma-expiry-contributions",
            "gamma-term",
            "gamma-profile",
            "gamma-flip-history",
            "gamma-series",
            "gamma-heatmap",
            "gamma-walls",
        ):
            self.assertIn(name, api.ENDPOINTS)
        self.fails(404, "gamma-secrets")


# 14. Freshness of the latest snapshot ----------------------------------------------------------------------
class FreshnessTests(GammaApiCase):
    def at(self, moment):
        from datetime import datetime

        from backend.markets.options import gamma_route_common

        original = gamma_route_common._now
        gamma_route_common._now = lambda: datetime.fromisoformat(moment)
        self.addCleanup(setattr, gamma_route_common, "_now", original)

    def test_next_session_is_fresh(self):
        self.at("2026-10-22T13:00:00+00:00")  # morning after the 10-21 snapshot
        q = self.call("gamma-contracts")["quality"]
        self.assertEqual(
            (q["freshness"]["sessions_behind"], q["freshness"]["stale"]), (1, False)
        )
        self.assertEqual(q["freshness"]["expired_expiries"], [])
        self.assertFalse(any("Stale" in w for w in q["alerts"]))

    def test_old_snapshot_is_stale_and_counts_sessions_not_weekend_days(self):
        self.at("2026-10-26T13:00:00+00:00")  # Monday: 10-22, 10-23, 10-26 missed
        q = self.call("gamma-strikes", future="CLZ6")["quality"]
        self.assertEqual(
            (q["freshness"]["sessions_behind"], q["freshness"]["stale"]), (3, True)
        )
        self.assertIn("Stale snapshot", q["alerts"][0])

    def test_expired_expiries_are_alerted(self):
        self.at("2026-11-10T13:00:00+00:00")  # CLZ6 LO1 20261106 has expired
        q = self.call("gamma-contracts")["quality"]
        self.assertEqual(
            [
                (e["contract"], e["option_expiry"], e["trading_class"])
                for e in q["freshness"]["expired_expiries"]
            ],
            [("CLZ6", "20261106", "LO1")],
        )
        self.assertTrue(
            any(
                "already expired" in w and "CLZ6 20261106 LO1" in w for w in q["alerts"]
            )
        )

    def test_expiry_alert_switches_at_same_day_last_trade(self):
        for moment, expected in (
            ("2026-11-06T19:29:59+00:00", []),
            ("2026-11-06T19:30:00+00:00", ["20261106"]),
        ):
            self.at(moment)
            q = self.call("gamma-contracts")["quality"]
            self.assertEqual(
                [e["option_expiry"] for e in q["freshness"]["expired_expiries"]],
                expected,
            )

    def test_explicit_run_or_as_of_is_not_judged_against_now(self):
        self.at("2026-12-01T13:00:00+00:00")
        run_id = self.call("gamma-contracts")["quality"]["snapshot"]["run_id"]
        for params in (dict(run=str(run_id)), dict(as_of="2026-10-21T20:00:00Z")):
            q = self.call("gamma-contracts", **params)["quality"]
            self.assertNotIn("freshness", q)
            self.assertFalse(
                any("Stale" in w or "already expired" in w for w in q.get("alerts", []))
            )


if __name__ == "__main__":
    unittest.main()
