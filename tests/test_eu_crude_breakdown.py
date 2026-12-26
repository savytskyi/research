"""EU-27 crude: commercial vs EU emergency stocks (inventory_intel/eu_crude_breakdown.py). Overlapping categories,
reconciliation with the reported total, missing members, unit conversion, aligned change periods, stale data and the
interpretation rules."""

from datetime import date
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from backend.analytics.inventory_intel import api, eu_crude, eu_crude_breakdown as bd
from backend.analytics.inventory_intel.eu_crude import kt_to_mb
from backend.common.seasonal_dates import add_months

try:
    from test_eu_crude_inventories import envelope
except ImportError:  # run as a package module
    from tests.test_eu_crude_inventories import envelope

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/inventory_intel.json").read_text())
EU = CFG["eu_crude"]
MEMBERS = EU["members"]
FACTOR = EU["barrels_per_tonne"]
TODAY = date(2026, 11, 17)


def months(start, end):
    out, p = [], start
    while p <= end:
        out.append(p)
        p = add_months(p, 1)
    return out


def member_flows(geo, period, own_emergency=None, commercial_extra=0.0):
    """Consistent Table 5 / 5b / 5c cells for one member and month (kt).

    total = own emergency (gov + CSE + EO) + EU-b + EU-c + commercial + non-EU (b - EU-b, c - EU-c), i.e. the Table 5c
    formula holds, unless commercial_extra adds a reporting inconsistency to the commercial figure."""
    k = MEMBERS.index(geo)
    t = months("2014-01", period).__len__()
    gov, cse = (5.0 if k % 3 == 0 else 0.0), 300.0 + 10 * k
    eo = own_emergency if own_emergency is not None else 200.0 + 5 * k + (t % 4)
    b_eu, b = 20.0, 30.0  # held for other countries: 20 for EU members, 10 for non-EU
    c_eu, c = 2.0, 7.0  # known foreign destination: 2 EU, 5 non-EU
    commercial = 150.0 + 3 * k + (20 if int(period[5:7]) in (4, 5, 6) else 0)
    total = gov + cse + eo + b + c + commercial
    return {
        "STKCL_NAT": total,
        "STKCL_EUE_NAT": gov + cse + eo + b_eu + c_eu,
        "STKCL_EUE_NAT_CEO_DIR": commercial + commercial_extra,
        "STKCL_C_OTH_OA": b,
        "STKCL_KFD": c,
        "STKCL_EUE_EU_OTH_OA": b_eu,
        "STKCL_EUE_KFDEU": c_eu,
        "STKCL_EUE_NAT_GOV": gov,
        "STKCL_EUE_NAT_CSE": cse,
        "STKCL_EUE_NAT_EO": eo,
        # Ownership-basis emergency stocks: must never be used or added (held-for-others would be counted twice).
        "STKCL_EUE": gov + cse + eo + 999.0,
    }


class Repo:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        shutil.copy(
            ROOT / "config/inventory_intel.json",
            self.root / "config/inventory_intel.json",
        )
        (self.root / "data/clean/eurostat").mkdir(parents=True)

    def build(self, start="2019-01", end="2026-07", tweak=None):
        """tweak(geo, period, flows) may edit or delete cells (set a flow's value to None to drop it)."""
        for geo in MEMBERS:
            series = {}
            for p in months(start, end):
                f = member_flows(geo, p)
                if tweak:
                    tweak(geo, p, f)
                for flow, v in f.items():
                    series.setdefault(flow, {})
                    if v is not None:
                        series[flow][p] = v
            (self.root / f"data/clean/eurostat/nrg_stk_oilm_{geo}.json").write_text(
                json.dumps(envelope(geo, series, extra_flow=False))
            )
        return bd.build_breakdown(self.root, CFG, today=TODAY)

    def cleanup(self):
        shutil.rmtree(self.root)


class BreakdownTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.cleanup()

    def comp(self, r, role):
        return next(c for c in r["components"] if c["role"] == role)

    def test_components_are_reported_series_and_reconcile_exactly(self):
        r = self.repo.build()
        p = "2026-07"
        flows = {g: member_flows(g, p) for g in MEMBERS}
        for role, flow in (
            ("commercial", "STKCL_EUE_NAT_CEO_DIR"),
            ("emergency", "STKCL_EUE_NAT"),
            ("total", "STKCL_NAT"),
        ):
            c = self.comp(r, role)
            self.assertEqual(c["stk_flow"], flow)
            self.assertEqual(c["latest"]["period"], p)
            self.assertAlmostEqual(
                c["latest"]["value_kt"], sum(f[flow] for f in flows.values()), places=6
            )
            self.assertAlmostEqual(
                c["latest"]["value"],
                kt_to_mb(c["latest"]["value_kt"], FACTOR),
                places=9,
            )
        rec = r["reconciliation"]["latest"]
        # Total is the reported STKCL_NAT, never emergency + commercial; non-EU = (b - EU-b) + (c - EU-c) per member.
        self.assertAlmostEqual(
            rec["total_kt"], sum(f["STKCL_NAT"] for f in flows.values())
        )
        self.assertAlmostEqual(rec["non_eu"], kt_to_mb(27 * (10 + 5), FACTOR))
        self.assertAlmostEqual(rec["unreconciled_kt"], 0, places=6)
        self.assertEqual(rec["members"], [])
        self.assertEqual(
            r["reconciliation"]["months_exact"], r["reconciliation"]["months_checked"]
        )

    def test_overlapping_categories_are_not_double_counted(self):
        r = self.repo.build()
        eme = self.comp(r, "emergency")["latest"]["value_kt"]
        flows = {g: member_flows(g, "2026-07") for g in MEMBERS}
        # Held for other EU members counts once, in the host's emergency figure; the ownership basis STKCL_EUE is unused.
        self.assertAlmostEqual(eme, sum(f["STKCL_EUE_NAT"] for f in flows.values()))
        self.assertNotAlmostEqual(eme, sum(f["STKCL_EUE"] for f in flows.values()))
        self.assertNotIn("STKCL_EUE", [c["stk_flow"] for c in r["components"]])
        # Emergency includes company-held obligated stocks (EO): ownership does not decide the category.
        self.assertAlmostEqual(
            eme,
            sum(
                f["STKCL_EUE_NAT_GOV"]
                + f["STKCL_EUE_NAT_CSE"]
                + f["STKCL_EUE_NAT_EO"]
                + 22
                for f in flows.values()
            ),
        )

    def test_member_inconsistency_shows_as_unreconciled_not_forced_to_zero(self):
        def tweak(geo, p, f):
            if geo == "NL":
                f["STKCL_EUE_NAT_CEO_DIR"] += (
                    20.0  # e.g. stocks held for others also in commercial
                )

        r = self.repo.build(tweak=tweak)
        rec = r["reconciliation"]["latest"]
        self.assertAlmostEqual(rec["unreconciled_kt"], -20.0)
        self.assertEqual([m["geo"] for m in rec["members"]], ["NL"])
        self.assertEqual(r["reconciliation"]["months_exact"], 0)
        self.assertAlmostEqual(
            r["reconciliation"]["largest_unreconciled_mb"], kt_to_mb(20, FACTOR)
        )

    def test_missing_member_month_is_never_zero_and_breaks_ytd_with_the_reason(self):
        def tweak(geo, p, f):
            if geo == "SE" and p == "2025-12":
                f["STKCL_EUE_NAT_CEO_DIR"] = None

        r = self.repo.build(tweak=tweak)
        com, eme = self.comp(r, "commercial"), self.comp(r, "emergency")
        self.assertIsNone(com["latest"]["ytd_change"])
        self.assertIn("2025-12", com["latest"]["ytd_reason"])
        self.assertIn("2025-12", [g["period"] for g in com["gaps"]])
        self.assertEqual(eme["latest"]["ytd_period"], "2025-12")
        self.assertIsNotNone(eme["latest"]["ytd_change"])
        ytd = next(i for i in r["interpretations"] if i["kind"] == "ytd")
        self.assertFalse(ytd["available"])
        self.assertIn("Sweden", ytd["reason"])
        # Neither Dec 2025 nor Jan 2026 (whose previous month is incomplete) is a change period.
        periods = [c["period"] for c in r["changes"]]
        self.assertNotIn("2025-12", periods)
        self.assertNotIn("2026-01", periods)
        self.assertIn("2026-02", periods)

    def test_ytd_and_monthly_changes(self):
        r = self.repo.build()
        com = self.comp(r, "commercial")
        flows = lambda p: sum(
            member_flows(g, p)["STKCL_EUE_NAT_CEO_DIR"] for g in MEMBERS
        )
        self.assertAlmostEqual(
            com["latest"]["ytd_change"],
            kt_to_mb(flows("2026-07") - flows("2025-12"), FACTOR),
        )
        self.assertAlmostEqual(
            com["latest"]["change"],
            kt_to_mb(flows("2026-07") - flows("2026-06"), FACTOR),
        )
        last = r["changes"][-1]
        self.assertEqual((last["previous"], last["period"]), ("2026-06", "2026-07"))
        self.assertAlmostEqual(last["commercial"], com["latest"]["change"])
        self.assertLessEqual(len(r["changes"]), EU["breakdown"]["change_months"])

    def test_reading_commercial_draw_while_emergency_builds(self):
        def tweak(geo, p, f):
            if p == "2026-07":
                f["STKCL_EUE_NAT_CEO_DIR"] -= (
                    40.0  # 27 x 40 kt = 7.9 mb commercial draw
                )
                f["STKCL_NAT"] -= 40.0
                f["STKCL_EUE_NAT"] += 30.0  # 5.9 mb emergency build
                f["STKCL_NAT"] += 30.0

        r = self.repo.build(tweak=tweak)
        m = next(i for i in r["interpretations"] if i["kind"] == "monthly")
        self.assertTrue(m["available"])
        self.assertEqual(
            (m["commercial_direction"], m["emergency_direction"]), ("draw", "build")
        )
        self.assertEqual(m["headline"], "Commercial draw while emergency stocks build")
        self.assertEqual(m["caveats"], [])

    def test_reading_classification_matrix(self):
        s = 1.0
        cases = {
            (-5, 5): "Commercial draw while emergency stocks build",
            (0.5, -4): "Emergency draw while commercial stocks stay stable",
            (-3, -3): "Both commercial and emergency stocks falling",
            (0, 0): "Commercial and emergency stocks broadly unchanged",
        }
        for (c, e), headline in cases.items():
            self.assertEqual(
                bd.reading("monthly", c, e, 0.0, s, "2026-06", "2026-07")["headline"],
                headline,
            )
        self.assertEqual(len(bd.HEADLINES), 9)
        # Reporting inconsistency at least as large as both component moves: withheld; smaller but material: caveat.
        self.assertFalse(
            bd.reading("monthly", 2.0, -1.5, -2.5, s, "2026-06", "2026-07")["available"]
        )
        caveated = bd.reading(
            "monthly", 8.8, 0.7, -3.0, s, "2026-06", "2026-07", [("Romania", -1.9)]
        )
        self.assertTrue(caveated["available"])
        self.assertIn("Romania", caveated["caveats"][0])
        self.assertIn("rose 3.0 mb more", caveated["caveats"][0])

    def test_no_reading_when_components_are_not_aligned(self):
        def tweak(geo, p, f):
            if geo == "DE" and p == "2026-07":
                f["STKCL_EUE_NAT_CEO_DIR"] = None

        r = self.repo.build(tweak=tweak)
        self.assertEqual(self.comp(r, "commercial")["latest"]["period"], "2026-06")
        self.assertEqual(self.comp(r, "emergency")["latest"]["period"], "2026-07")
        self.assertEqual(len(r["interpretations"]), 1)
        self.assertFalse(r["interpretations"][0]["available"])
        self.assertIn("not aligned", r["interpretations"][0]["reason"])
        self.assertEqual(r["changes"][-1]["period"], "2026-06")
        self.assertEqual(self.comp(r, "commercial")["pending"][0]["missing"], ["DE"])

    def test_no_reading_on_stale_data(self):
        r = self.repo.build(end="2026-03")
        self.assertTrue(self.comp(r, "commercial")["stale"])
        self.assertEqual(self.comp(r, "commercial")["age_months"], 8)
        self.assertEqual([i["available"] for i in r["interpretations"]], [False])
        self.assertIn("stale", r["interpretations"][0]["reason"])

    def test_missing_component_flow_makes_it_unavailable_and_withholds_readings(self):
        def tweak(geo, p, f):
            if geo == "FR":
                f["STKCL_EUE_NAT_CEO_DIR"] = None

        r = self.repo.build(tweak=tweak)
        self.assertFalse(self.comp(r, "commercial")["available"])
        self.assertTrue(self.comp(r, "emergency")["available"])
        self.assertEqual(r["changes"], [])
        self.assertIsNone(r["reconciliation"]["latest"])
        self.assertFalse(r["interpretations"][0]["available"])
        self.assertIn("Commercial not available", r["interpretations"][0]["reason"])

    def test_config_components_are_distinct_crude_closing_stock_flows(self):
        b = EU["breakdown"]
        bd.validate_breakdown(b)
        bad = json.loads(json.dumps(b))
        bad["components"][0]["stk_flow"] = "STKCL_NAT"
        with self.assertRaises(ValueError):
            bd.validate_breakdown(bad)
        self.assertEqual(EU["product"], "O4100_TOT")  # crude only, never products

    def test_api_endpoint_and_no_point_in_time_view(self):
        self.repo.build()
        out = api.handle("eu_crude_breakdown", {}, root=self.repo.root)
        self.assertFalse(out["point_in_time"])
        with self.assertRaises(api.ApiError):
            api.handle(
                "eu_crude_breakdown", {"as_of": "2026-10-01"}, root=self.repo.root
            )

    def test_p1_endpoint_keeps_its_scopes_and_gains_ytd(self):
        self.repo.build()
        out = eu_crude.build(self.repo.root, CFG)
        self.assertEqual(
            [s["id"] for s in out["scopes"]], ["national_territory", "company_held"]
        )
        self.assertEqual(out["scopes"][0]["latest"]["ytd_period"], "2025-12")


if __name__ == "__main__":
    unittest.main()
