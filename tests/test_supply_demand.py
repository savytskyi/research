"""Global Supply & Demand Intelligence: identities, waterfalls, balance uncertainty, point in time, API (offline)."""

import hashlib
import json
import os
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.analytics.supply_demand import analysis, api
from backend.analytics.supply_demand.analysis import Release, add_months
from backend.analytics.supply_demand.data import (
    steo_index,
    steo_release,
    steo_world_history,
)
from backend.analytics.trading_signals import metrics, reconstruct
from backend.collectors.steo.build import balance as steo_balance
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.energy.units import convert
from tests.synthetic_documents import steo_publication

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/supply_demand.json").read_text())
STEO = CFG["steo"]


def months(start, end):
    out, p = [], start
    while p <= end:
        out.append(p)
        p = add_months(p, 1)
    return out


def build_curves(periods, shock=None, opec_extra=0.0, demand_bump=0.0):
    """mb/d curves for every configured code; aggregates are exact sums, so STEO's identities hold by construction.

    shock: {period: {liquids_code: delta}} applied to individual producers."""
    shock = shock or {}
    curves = {}
    for i, t in enumerate(periods):
        v = {}
        for j, p in enumerate(STEO["producers"]):
            base = 0.5 + 0.1 * j + 0.001 * i + 0.02 * ((i + j) % 3)
            v[p["liquids"]] = base + shock.get(t, {}).get(p["liquids"], 0.0)
            if p.get("crude"):
                v[p["crude"]] = v[p["liquids"]] * 0.9
        members = lambda region: [p for p in STEO["producers"] if p["region"] == region]
        v["papr_opec"] = sum(v[p["liquids"]] for p in members("opec")) + opec_extra
        for k, region in enumerate(
            r for r in STEO["supply_regions"] if r["id"] != "opec"
        ):
            v[region["code"]] = (
                sum(v[p["liquids"]] for p in members(region["id"])) + 0.3 + 0.01 * k
            )
        v["papr_nonopec"] = sum(
            v[r["code"]] for r in STEO["supply_regions"] if r["id"] != "opec"
        )
        v["papr_world"] = v["papr_opec"] + v["papr_nonopec"]
        subject = [p for p in STEO["producers"] if p.get("opecplus") == "subject"]
        other = [p for p in STEO["producers"] if p.get("opecplus") == "other"]
        v["papr_opecplus_opec"] = sum(v[p["liquids"]] for p in subject)
        v["papr_opecplus_other"] = sum(v[p["liquids"]] for p in other)
        v["papr_opecplus"] = v["papr_opecplus_opec"] + v["papr_opecplus_other"]
        v["papr_nonopecplus_xus"] = v["papr_world"] - v["papr_opecplus"] - v["papr_us"]
        v["copr_opec"] = sum(v[p["crude"]] for p in members("opec"))
        v["copc_opec"] = v["copr_opec"] + 2.0
        v["cops_opec"] = 2.0 - 0.01 * i
        parts = STEO["demand_components"]["parts"]
        for k, part in enumerate(parts):
            v[part["code"]] = (
                4.0 + k + 0.002 * i + (demand_bump if part["id"] == "cn" else 0.0)
            )
            if part.get("split"):
                v[part["split"]["code"]] = 1.0 + 0.001 * i
        v["patc_oecd"] = sum(v[p["code"]] for p in parts if p["bloc"] == "oecd")
        v["patc_non_oecd"] = sum(v[p["code"]] for p in parts if p["bloc"] == "non_oecd")
        v["patc_world"] = v["patc_oecd"] + v["patc_non_oecd"]
        for k, region in enumerate(STEO["demand_components"]["regions"]):
            v[region["code"]] = v["patc_world"] / 7
        sc = STEO["stock_change"]
        v[sc["world"]] = -(v["papr_world"] - v["patc_world"])
        v[sc["us"]], v[sc["other_oecd"]] = 0.1, -0.2
        v[sc["residual"]] = v[sc["world"]] - 0.1 + 0.2
        v[STEO["oecd_stocks"]] = 2800.0 - i
        for code, value in v.items():
            curves.setdefault(code, []).append((t, value))
    return curves


class Archive:
    """Temporary repository: STEO archive, optional OPEC report and energy catalog."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        shutil.copy(
            ROOT / "config/supply_demand.json", self.root / "config/supply_demand.json"
        )
        self.index = []
        self.store = None

    def close(self):
        if self.store:
            self.store.close()
        shutil.rmtree(self.root)

    def release(
        self,
        vintage,
        released,
        history_end,
        curves,
        *,
        previous=None,
        previous_history_end=None,
        statuses=None,
    ):
        statuses = statuses or {}
        base = self.root / "data/derived/steo"
        base.mkdir(parents=True, exist_ok=True)
        series = {
            code: dict(
                label=code,
                unit="million bbl" if code == STEO["oecd_stocks"] else "mb/d",
                context="test",
                table="3atab",
            )
            for code in curves
        }
        out = {}
        for code, pts in curves.items():
            prev = dict(previous.get(code, [])) if previous else {}
            out[code] = [
                dict(
                    period=t,
                    value=value,
                    status=statuses.get(
                        (code, t),
                        "historical" if t <= history_end else "estimate_forecast",
                    ),
                    previous=prev.get(t),
                    previous_status=(
                        (
                            "historical"
                            if t <= previous_history_end
                            else "estimate_forecast"
                        )
                        if t in prev and previous_history_end
                        else None
                    ),
                )
                for t, value in pts
            ]
        content = json.dumps(
            dict(
                source=f"https://x/{vintage}",
                previous_vintage=add_months(vintage, -1)
                if previous
                and self.index
                and self.index[-1]["vintage"] == add_months(vintage, -1)
                else None,
                series=series,
                curves=out,
                table_notes={"3ctab": ["a", "b", "c", "d"]},
            )
        ).encode()
        sha = hashlib.sha256(content).hexdigest()
        name = f"{vintage}-{sha[:20]}.json"
        (base / name).write_bytes(content)
        self.index.append(
            dict(
                vintage=vintage,
                released=released,
                file=name,
                sha256=sha,
                publication=steo_publication(released),
            )
        )
        (base / "index.json").write_text(json.dumps(dict(vintages=self.index)))

    def opec(self, vintage, released, production, targets=None):
        base = self.root / "data/derived/opec"
        base.mkdir(parents=True, exist_ok=True)
        report = dict(
            vintage=vintage,
            released=released,
            production=[dict(unit="tb/d", **r) for r in production],
            notes=[],
            targets=targets or [],
            forecasts=[
                dict(
                    definition="world_oil_demand",
                    region="Total World",
                    period="2026-Q2",
                    value=105.0,
                    unit="mb/d",
                )
            ],
        )
        content = json.dumps(report).encode()
        sha = hashlib.sha256(content).hexdigest()
        name = f"{vintage}-{sha}.json"
        (base / name).write_bytes(content)
        (base / "index.json").write_text(
            json.dumps(
                dict(
                    vintages=[
                        dict(vintage=vintage, released=released, file=name, sha256=sha)
                    ],
                    limitations=[],
                    failures=[],
                )
            )
        )

    def catalog(self, rows, units=None):
        """rows: [(source_series_id, country or None, product, {YYYY-MM: kb/d})] as EIA International monthly production."""
        self.store = self.store or Store(self.root)
        for n, (sid, iso2, product, values) in enumerate(rows):
            series = Series(
                source="EIA International",
                source_series_id=sid,
                country=iso2,
                region=None if iso2 else "World",
                commodity="oil",
                product=product,
                metric="production",
                frequency="monthly",
                unit=(units or {}).get(sid, "kb/d"),
                title=sid,
                scope="eia_international:test",
                stale_after_days=180,
            )
            path = self.root / f"data/clean/eia_intl_{n}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(values, sort_keys=True))

            def loader(content, series=series):
                yield (
                    series,
                    [
                        Observation(
                            period=f"{p}-01",
                            value=convert(v, series.unit, series.unit).value,
                            original_value=v,
                            original_unit=series.unit,
                            conversion={},
                        )
                        for p, v in sorted(json.loads(content).items())
                    ],
                )

            assert self.store.ingest("EIA International", f"test_{n}", loader, path)


def as_dict(curves):
    return {code: dict(pts) for code, pts in curves.items()}


class IdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = Archive()
        periods = months("2022-01", "2027-12")
        shock = {"2026-09": {"papr_sa": 1.5, "papr_ir": -0.3}}
        cls.archive.release(
            "2026-10", "2026-10-06", "2026-09", build_curves(periods, shock)
        )
        items, _ = steo_index(cls.archive.root)
        cls.release = Release(steo_release(cls.archive.root, items[-1]))

    @classmethod
    def tearDownClass(cls):
        cls.archive.close()

    def test_values_are_kbd_and_history_end_is_the_last_reported_month(self):
        self.assertEqual(self.release.history_end, "2026-09")
        self.assertEqual(self.release.lag("2026-09"), 1)
        self.assertGreater(
            self.release.value("papr_world", "2026-09"), 1000
        )  # mb/d were multiplied by 1,000
        self.assertEqual(
            self.release.value(STEO["oecd_stocks"], "2026-09"), 2800.0 - 56
        )  # levels keep their unit

    def test_supply_waterfall_closes_and_names_the_movers(self):
        wf = analysis.waterfall("supply", self.release, CFG, "mom")
        self.assertTrue(wf["available"])
        steps = [s for s in wf["steps"] if s["type"] != "total"]
        self.assertAlmostEqual(
            wf["start_value"] + sum(s["value"] for s in steps),
            wf["end_value"],
            delta=0.5,
        )
        self.assertEqual(steps[0]["label"], "Saudi Arabia")
        sa = dict(
            build_curves(months("2022-01", "2027-12"), {"2026-09": {"papr_sa": 1.5}})[
                "papr_sa"
            ]
        )
        self.assertAlmostEqual(
            steps[0]["value"], (sa["2026-09"] - sa["2026-08"]) * 1000, delta=0.1
        )
        self.assertEqual(
            next(s for s in steps if s["type"] == "decrease")["label"], "Iran"
        )
        self.assertEqual(wf["warnings"], [])
        self.assertFalse(any(s["id"] == "unallocated" for s in steps))

    def test_yoy_waterfall_and_demand_split_close(self):
        for kind in ("supply", "demand"):
            wf = analysis.waterfall(kind, self.release, CFG, "yoy")
            self.assertEqual(wf["start"], "2025-09")
            steps = [s for s in wf["steps"] if s["type"] != "total"]
            self.assertAlmostEqual(
                wf["start_value"] + sum(s["value"] for s in steps),
                wf["end_value"],
                delta=0.5,
            )
        comps, warnings = analysis.demand_components(self.release, CFG, ["2026-09"])
        ids = {c["id"] for c in comps}
        self.assertTrue({"in", "other_asia", "ru", "br", "mx"} <= ids)
        self.assertEqual(
            next(c for c in comps if c["id"] == "other_asia")["label"],
            "Other Asia excl. India",
        )
        self.assertEqual(warnings, [])

    def test_membership_mismatch_falls_back_to_one_block(self):
        archive = Archive()
        try:
            archive.release(
                "2026-10",
                "2026-10-06",
                "2026-09",
                build_curves(months("2024-01", "2026-12"), opec_extra=0.4),
            )
            items, _ = steo_index(archive.root)
            release = Release(steo_release(archive.root, items[-1]))
            comps, warnings = analysis.supply_components(
                release, CFG, ["2026-08", "2026-09"]
            )
            self.assertIn("opec", {c["id"] for c in comps})
            self.assertNotIn("SA", {c["id"] for c in comps})
            self.assertTrue(any("membership" in w for w in warnings))
            wf = analysis.waterfall("supply", release, CFG, "mom")
            steps = [s for s in wf["steps"] if s["type"] != "total"]
            self.assertAlmostEqual(
                wf["start_value"] + sum(s["value"] for s in steps),
                wf["end_value"],
                delta=0.5,
            )
        finally:
            archive.close()

    def test_groups_check_opecplus_membership(self):
        g = analysis.groups(self.release, CFG)
        self.assertEqual(
            g["classification_supported"], dict(opecplus_opec=True, opecplus_other=True)
        )
        opec = next(r for r in g["rows"] if r["id"] == "opec")
        self.assertAlmostEqual(opec["mom"], 1500 - 300 + 11 * 1 + 0, delta=40)

    def test_country_significance_uses_only_earlier_moves(self):
        rows = {r["iso2"]: r for r in analysis.steo_countries(self.release, CFG)}
        self.assertGreaterEqual(rows["SA"]["percentile"], 99)
        self.assertEqual(
            rows["SA"]["sample"], 55
        )  # 2022-01..2026-08 changes, the latest move excluded
        self.assertAlmostEqual(
            rows["SA"]["mom_share"],
            rows["SA"]["mom"]
            / analysis.waterfall("supply", self.release, CFG, "mom")["change"]
            * 100,
            delta=0.2,
        )


class HistoryTests(unittest.TestCase):
    def test_stitched_changes_never_span_two_releases(self):
        old = dict(
            vintage="2025-01",
            released="2025-01-07",
            papr_world_unit="mb/d",
            patc_world_unit="mb/d",
            papr_world={"2024-10": 100.0, "2024-11": 101.0},
            patc_world={},
        )
        new = dict(
            vintage="2025-02",
            released="2025-02-11",
            papr_world_unit="mb/d",
            patc_world_unit="mb/d",
            papr_world={"2024-11": 103.0, "2024-12": 104.0},
            patc_world={},
        )
        s = analysis.stitched_world([old, new], "papr_world")
        self.assertEqual(s["2024-11"]["value"], 103000.0)  # newest release wins
        self.assertIsNone(
            s["2024-11"]["mom"]
        )  # 2024-10 is not in the 2025-02 release, so no cross-release change
        self.assertEqual(s["2024-12"]["mom"], 1000.0)
        self.assertEqual(s["2024-10"]["vintage"], "2025-01")

    def test_revision_statistics_by_lag(self):
        cfg = dict(
            CFG,
            thresholds=dict(
                CFG["thresholds"], revision_settled_months=1, revision_window_years=5
            ),
        )
        first = dict(
            vintage="2025-01",
            released="2025-01-07",
            papr_world_unit="mb/d",
            patc_world_unit="mb/month",
            papr_world={"2024-12": 100.0},
            patc_world={"2024-12": 100.5 * 31},
        )
        final = dict(
            vintage="2026-10",
            released="2026-10-06",
            papr_world_unit="mb/d",
            patc_world_unit="mb/d",
            papr_world={"2024-12": 100.2},
            patc_world={"2024-12": 100.0},
        )
        release = Release(
            dict(
                vintage="2026-10",
                released="2026-10-06",
                curves={},
                series={},
                table_notes={},
            )
        )
        stats = analysis.revision_stats([first, final], release, cfg)
        self.assertEqual(
            stats, [dict(lag=1, n=1, median_abs=700.0, p90_abs=700.0)]
        )  # -500 first print -> +200 latest
        first["patc_world_unit"] = "million bbl"
        self.assertEqual(analysis.revision_stats([first, final], release, cfg), [])
        first["patc_world_frequency"] = "monthly"
        self.assertEqual(analysis.revision_stats([first, final], release, cfg), stats)

    def test_percentiles(self):
        self.assertIsNone(analysis.magnitude_percentile([1] * 5, 3))
        self.assertEqual(
            analysis.magnitude_percentile(list(range(-10, 10)), 100), 100.0
        )
        self.assertEqual(analysis.level_percentile(list(range(20)), -1), 0.0)


class BalanceTests(unittest.TestCase):
    def rows(self, balances, uncertainty=500.0):
        periods = months("2026-01", "2026-12")
        curves = build_curves(periods)
        # Shift demand only, so supply minus demand follows `balances` (kb/d) month by month.
        base = {
            t: s - d
            for (t, s), (_, d) in zip(curves["papr_world"], curves["patc_world"])
        }
        curves["patc_world"] = [
            (t, d + (base[t] - balances.get(t, 0) / 1000))
            for t, d in curves["patc_world"]
        ]
        sc, demand = STEO["stock_change"], dict(curves["patc_world"])
        curves[sc["world"]] = [(t, -(s - demand[t])) for t, s in curves["papr_world"]]
        curves[sc["residual"]] = [(t, w - 0.1 + 0.2) for t, w in curves[sc["world"]]]
        raw = dict(
            vintage="2026-10",
            released="2026-10-06",
            series={c: dict(unit="mb/d") for c in curves},
            table_notes={},
            curves={
                c: [
                    dict(
                        period=t,
                        value=v,
                        status="historical" if t <= "2026-09" else "estimate_forecast",
                    )
                    for t, v in pts
                ]
                for c, pts in curves.items()
            },
        )
        raw["series"][STEO["oecd_stocks"]] = dict(unit="million bbl")
        return analysis.balance(
            Release(raw),
            CFG,
            [
                dict(lag=k, n=40, median_abs=uncertainty, p90_abs=2 * uncertainty)
                for k in range(1, 7)
            ],
        )

    def test_direction_requires_a_change_larger_than_revisions(self):
        b = self.rows(
            {
                "2026-04": -100,
                "2026-05": -100,
                "2026-06": -100,
                "2026-07": -1500,
                "2026-08": -1500,
                "2026-09": -1500,
            }
        )
        self.assertEqual((b["direction"], b["state"]), ("tightening", "deficit"))
        self.assertAlmostEqual(b["change"], -1400, delta=1)
        small = self.rows(
            {
                "2026-04": -100,
                "2026-05": -100,
                "2026-06": -100,
                "2026-07": -400,
                "2026-08": -400,
                "2026-09": -400,
            }
        )
        self.assertEqual(
            small["direction"], "no_clear_direction"
        )  # 300 kb/d < 500 kb/d typical revision
        self.assertEqual(small["state"], "within_uncertainty")

    def test_forecasts_are_labelled_and_excluded(self):
        b = self.rows({"2026-10": 5000, "2026-11": 5000})
        forecast = [r for r in b["rows"] if r["status"] == "forecast"]
        self.assertEqual(
            [r["period"] for r in forecast], ["2026-10", "2026-11", "2026-12"]
        )
        self.assertTrue(all(r["uncertainty"] is None for r in forecast))
        self.assertEqual(b["last3"], ["2026-07", "2026-08", "2026-09"])

    def test_reported_stocks_and_residual(self):
        b = self.rows({})
        r = b["rows"][-4]
        self.assertEqual(r["period"], "2026-09")
        self.assertAlmostEqual(
            r["reported_oecd_build"], 100.0, delta=0.1
        )  # -(0.1 - 0.2) mb/d net withdrawals
        self.assertAlmostEqual(
            r["oecd_stock_change"], -1000 / 30, delta=0.1
        )  # -1 million bbl over 30 days
        self.assertAlmostEqual(
            r["reported_oecd_build"] + r["residual_build"], r["balance"], delta=0.5
        )


class SignalTests(unittest.TestCase):
    def test_score_and_tiers(self):
        self.assertEqual(analysis.score(1000, 90, CFG), 90.0)
        self.assertEqual(analysis.score(250, 80, CFG), 40.0)
        self.assertEqual(analysis.score(250, None, CFG), 25.0)
        self.assertEqual(analysis.tier(61, CFG), "high")
        self.assertEqual(analysis.tier(36, CFG), "medium")
        self.assertEqual(analysis.tier(None, CFG), "low")

    def test_quotas_only_from_applicable_targets(self):
        prod = [
            dict(
                basis="secondary",
                country="Iraq",
                period="2026-08",
                value=4000.0,
                change=50.0,
                quantity="crude_production",
                opec_member=True,
                target=None,
                deviation=None,
                target_status="unavailable",
            ),
            dict(
                basis="secondary",
                country="Total DoC",
                period="2026-08",
                value=38000.0,
                change=100.0,
                quantity="crude_production",
            ),
        ]
        m = analysis.opec_momr(
            dict(
                report=dict(
                    vintage="2026-09", released="2026-09-10", production=prod, notes=[]
                )
            ),
            CFG,
        )
        self.assertFalse(m["quotas"]["available"])
        self.assertIn("not computed", m["quotas"]["reason"])
        prod[0].update(target=3900.0, deviation=100.0, target_status="net_required")
        m = analysis.opec_momr(
            dict(
                report=dict(
                    vintage="2026-09", released="2026-09-10", production=prod, notes=[]
                )
            ),
            CFG,
        )
        self.assertTrue(m["quotas"]["available"])
        self.assertEqual(m["countries"][0]["share_of_doc_change"], 50.0)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.archive = a = Archive()
        cls.early = early = build_curves(months("2021-01", "2026-12"))
        a.release("2025-10", "2025-10-07", "2025-09", early)
        cls.late = late = build_curves(
            months("2022-01", "2027-12"), {"2026-09": {"papr_sa": 1.5}}, demand_bump=0.2
        )
        a.release("2026-10", "2026-10-06", "2026-09", late, previous=early)
        a.opec(
            "2026-09",
            "2026-09-10",
            [
                dict(
                    basis="secondary",
                    country="Saudi Arabia",
                    period=p,
                    value=v,
                    change=c,
                    quantity="crude_production",
                    opec_member=True,
                    target=None,
                    deviation=None,
                    target_status="unavailable",
                )
                for p, v, c in (("2026-07", 7000.0, None), ("2026-08", 7276.0, 276.0))
            ]
            + [
                dict(
                    basis="direct",
                    country="Saudi Arabia",
                    period="2026-08",
                    value=None,
                    quantity="footnoted_unclassified",
                    opec_member=True,
                )
            ]
            + [
                dict(
                    basis="secondary",
                    country="Total DoC",
                    period="2026-08",
                    value=38000.0,
                    change=300.0,
                    quantity="crude_production",
                    opec_member=False,
                )
            ],
        )
        world = {p: 99000.0 + i for i, p in enumerate(months("2016-01", "2026-06"))}
        saudi = {p: 9000.0 for p in months("2016-01", "2026-06")}
        saudi["2026-06"] = 9800.0
        a.catalog(
            [
                ("INTL/53/1/WORL/TBPD", None, "total_liquids", world),
                ("INTL/53/1/SAU/TBPD", "SA", "total_liquids", saudi),
                ("INTL/57/1/WORL/TBPD", None, "crude_and_condensate", world),
                ("INTL/57/1/SAU/TBPD", "SA", "crude_and_condensate", saudi),
            ]
        )

    @classmethod
    def tearDownClass(cls):
        cls.archive.close()

    def call(self, endpoint, **params):
        return api.handle(endpoint, params, root=self.archive.root)

    def test_overview_sections(self):
        d = self.call("overview")
        self.assertEqual(d["release"]["vintage"], "2026-10")
        self.assertTrue(d["supply"]["world"]["available"])
        self.assertEqual(d["supply"]["world"]["period"], "2026-09")
        self.assertTrue(d["balance"]["available"])
        self.assertIn(
            d["reading"]["direction"], ("tightening", "loosening", "no_clear_direction")
        )
        self.assertEqual(
            d["waterfalls"]["supply_mom"]["steps"][1]["label"], "Saudi Arabia"
        )
        eia = d["contributions"]["eia_international"]["total_liquids"]
        self.assertEqual(eia["period"], "2026-06")
        self.assertEqual(eia["rows"][0]["iso2"], "SA")
        self.assertEqual(eia["rows"][0]["mom"], 800.0)
        self.assertEqual(eia["rows"][0]["country"], "Saudi Arabia")
        self.assertAlmostEqual(
            eia["unallocated"], 99000.0 + 125 - 9800.0, delta=0.1
        )  # shown, never distributed
        self.assertFalse(d["opec"]["momr"]["quotas"]["available"])
        saudi = next(
            c for c in d["opec"]["momr"]["countries"] if c["country"] == "Saudi Arabia"
        )
        self.assertEqual(saudi["direct_status"], "footnoted (excluded)")
        self.assertIsNone(saudi["direct_minus_secondary"])
        self.assertEqual(
            d["agreement"]["world_demand"]["comparability"], "different_definitions"
        )
        self.assertTrue(any(s["id"] == "country:SA" for s in d["signals"]))
        self.assertEqual(
            d["signals"], sorted(d["signals"], key=lambda s: -(s["score"] or 0))
        )
        crude = next(r for r in d["agreement"]["crude"] if r["iso2"] == "SA")
        self.assertEqual(
            set(crude["values"]), {"steo", "opec_secondary"}
        )  # EIA International ends in June

    def test_revision_vs_previous_release(self):
        rows = {r["period"]: r for r in self.call("overview")["balance"]["rows"]}
        e, l = as_dict(self.early), as_dict(self.late)
        b = lambda c, t: (c["papr_world"][t] - c["patc_world"][t]) * 1000
        self.assertAlmostEqual(
            rows["2026-08"]["revision_vs_previous"],
            b(l, "2026-08") - b(e, "2026-08"),
            delta=0.2,
        )
        self.assertLess(
            rows["2026-08"]["revision_vs_previous"], -150
        )  # the 0.2 mb/d demand bump dominates

    def test_as_of_selects_the_release_and_hides_later_catalog_values(self):
        d = self.call("overview", as_of="2025-12-01")
        self.assertEqual(d["release"]["vintage"], "2025-10")
        self.assertTrue(d["point_in_time"])
        self.assertFalse(d["opec"]["momr"]["available"])
        self.assertFalse(
            d["contributions"]["eia_international"]["total_liquids"]["available"]
        )  # recorded after the date
        with self.assertRaises(api.ApiError) as ctx:
            self.call("overview", as_of="2020-01-01")
        self.assertEqual(ctx.exception.status, 404)
        with self.assertRaises(api.ApiError):
            self.call("overview", as_of="not-a-date")

    def test_country_endpoint(self):
        c = self.call("country", country="sa")
        self.assertEqual(c["name"], "Saudi Arabia")
        ids = {s["id"] for s in c["series"]}
        self.assertTrue(
            {"steo_liquids", "steo_crude", "eia_total_liquids", "opec_secondary"} <= ids
        )
        self.assertNotIn("opec_direct", ids)  # only a footnoted cell
        with self.assertRaises(api.ApiError):
            self.call("country", country="XX1")
        with self.assertRaises(api.ApiError) as ctx:
            self.call("country", country="ZZ")
        self.assertEqual(ctx.exception.status, 404)

    def test_signals_and_formulas(self):
        s = self.call("signals")
        self.assertEqual(s["link"], "/supply-demand")
        self.assertTrue(all(x["tier"] != "low" for x in s["signals"]))
        self.assertIn("balance", s)
        f = self.call("formulas")
        self.assertIn("score", f)
        with self.assertRaises(api.ApiError):
            self.call("nope")

    def test_missing_archive_is_503(self):
        empty = Archive()
        try:
            with self.assertRaises(api.ApiError) as ctx:
                api.handle("overview", {}, root=empty.root)
            self.assertEqual(ctx.exception.status, 503)
        finally:
            empty.close()

    def test_tampered_release_is_rejected(self):
        items, _ = steo_index(self.archive.root)
        path = self.archive.root / "data/derived/steo" / items[-1]["file"]
        original = path.read_bytes()
        try:
            path.write_bytes(original.replace(b'"historical"', b'"historicaL"', 1))
            with self.assertRaises(api.ApiError):
                self.call("overview")
        finally:
            path.write_bytes(original)

    def test_world_history_cache_tracks_the_index(self):
        items, digest = steo_index(self.archive.root)
        first, coverage = steo_world_history(self.archive.root, items, digest)
        self.assertEqual([r["vintage"] for r in first], ["2025-10", "2026-10"])
        self.assertEqual(coverage["included_editions"], 2)
        cut, _ = steo_index(
            self.archive.root, datetime(2026, 1, 1, tzinfo=timezone.utc)
        )
        self.assertEqual(
            [
                r["vintage"]
                for r in steo_world_history(self.archive.root, cut, digest)[0]
            ],
            ["2025-10"],
        )

    def test_missing_older_edition_recovers_from_legacy_incomplete_cache(self):
        root = self.archive.root
        items, digest = steo_index(root)
        older = root / "data/derived/steo" / items[0]["file"]
        original = older.read_bytes()
        older.unlink()
        cache = root / "data/derived/supply_demand/steo_world.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        # This is the cache shape previously written when the older file was absent.
        legacy = json.dumps(
            dict(
                index_sha256=digest,
                vintages=[item["file"] for item in items],
                releases=steo_world_history(root, items[1:], digest)[0],
            )
        )
        cache.write_text(legacy)
        overview = self.call("overview")
        coverage = dict(
            eligible_editions=2,
            included_editions=1,
            excluded_editions=[
                dict(
                    vintage=items[0]["vintage"], file=older.name, reason="file missing"
                ),
            ],
        )
        self.assertEqual(overview["steo_history_coverage"], coverage)
        self.assertTrue(
            any(
                "uses 1 of 2 eligible editions" in warning
                for warning in overview["warnings"]
            )
        )
        self.assertEqual(self.call("signals")["steo_history_coverage"], coverage)
        self.assertEqual(cache.read_text(), legacy)

        older.write_bytes(original)
        self.assertEqual(steo_index(root)[1], digest)
        releases, coverage = steo_world_history(root, items, digest)
        self.assertEqual([row["vintage"] for row in releases], ["2025-10", "2026-10"])
        self.assertEqual(
            coverage,
            dict(eligible_editions=2, included_editions=2, excluded_editions=[]),
        )
        with patch(
            "backend.analytics.supply_demand.data._world_release",
            side_effect=AssertionError,
        ):
            self.assertEqual(
                steo_world_history(root, items, digest), (releases, coverage)
            )

    def test_checksum_failure_and_repair_invalidate_warm_world_history(self):
        root = self.archive.root
        items, digest = steo_index(root)
        complete = steo_world_history(root, items, digest)
        older = root / "data/derived/steo" / items[0]["file"]
        original = older.read_bytes()
        stamp = older.stat()
        older.write_bytes(original.replace(b'"historical"', b'"historicaL"', 1))
        os.utime(older, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        cache = root / "data/derived/supply_demand/steo_world.json"
        complete_bytes = cache.read_bytes()
        partial, coverage = steo_world_history(root, items, digest)
        self.assertEqual(partial, complete[0][1:])
        self.assertEqual(
            coverage["excluded_editions"],
            [
                dict(
                    vintage=items[0]["vintage"],
                    file=older.name,
                    reason="checksum validation failed",
                )
            ],
        )
        self.assertEqual(cache.read_bytes(), complete_bytes)

        older.write_bytes(original)
        self.assertEqual(steo_index(root)[1], digest)
        self.assertEqual(steo_world_history(root, items, digest), complete)


if __name__ == "__main__":
    unittest.main()


@pytest.mark.integration
@pytest.mark.parametrize(
    (
        "case",
        "balance_period",
        "avg3",
        "change",
        "direction",
        "demand_period",
        "demand_mom",
    ),
    [
        (
            "control",
            "2026-09",
            round((1000 + 1000 - 6000) / 3, 1),
            round((1000 + 1000 - 6000 - 1000) / 3, 1),
            "tightening",
            "2026-09",
            7000,
        ),
        ("forecast_demand", "2026-08", 1000, 1000, "loosening", "2026-08", 0),
        ("missing_demand", "2026-08", 1000, 1000, "loosening", "2026-08", 0),
        ("forecast_supply", "2026-08", 1000, 1000, "loosening", "2026-09", 7000),
        ("interior_gap", None, None, None, "unknown", "2026-09", 7000),
        ("forecast_growth_base", None, None, None, "unknown", "2026-09", None),
    ],
)
def test_paired_steo_balance_regressions(
    case, balance_period, avg3, change, direction, demand_period, demand_mom
):
    """P0 reproduction: a 106 mb/d September demand forecast reverses the balance if included."""
    archive = Archive()
    try:
        supply, demand = "papr_world", "patc_world"
        periods = months("2024-01", "2026-12")
        curves = build_curves(periods)
        curves[supply] = [(m, 100) for m in periods]
        missing = {"missing_demand": "2026-09", "interior_gap": "2026-07"}.get(case)
        curves[demand] = [
            (m, 106 if m == "2026-09" else 99 if m >= "2026-06" else 100)
            for m in periods
            if m != missing
        ]
        statuses = {
            ("forecast_demand", demand, "2026-09"),
            ("forecast_supply", supply, "2026-09"),
            ("forecast_growth_base", demand, "2026-08"),
            ("forecast_demand", "papr_us", "2026-09"),
            ("forecast_demand", "patc_oecd", "2025-08"),
        }
        prior = {supply: curves[supply], demand: [(m, 100) for m in periods]}
        archive.release("2026-09", "2026-09-08", "2026-07", prior)
        archive.release(
            "2026-10",
            "2026-10-06",
            "2026-09",
            curves,
            previous=prior,
            previous_history_end="2026-07",
            statuses={
                (code, m): "estimate_forecast" for c, code, m in statuses if c == case
            },
        )
        cfg = {"as_of": "2026-10-07"}
        root = archive.root
        cold = api.handle("overview", cfg, root=root)
        with patch(
            "backend.analytics.supply_demand.data._world_release",
            side_effect=AssertionError(
                "warm reads must reuse the historical extraction cache"
            ),
        ):
            warm = api.handle("overview", cfg, root=root)
            pulse = api.handle("signals", cfg, root=root)
            extracted = metrics.extract_supply_demand(warm)
            replay = reconstruct._supply_demand_one((root, "2026-10", cfg["as_of"]))
        for overview in (cold, warm):
            b = overview["balance"]
            assert b.get("period") == balance_period
            assert b.get("avg3") == avg3
            assert b.get("change") == change
            assert overview["reading"]["direction"] == direction
            assert b["available"] == bool(balance_period)
            world = overview["demand"]["world"]
            assert (world["period"], world["mom"]) == (demand_period, demand_mom)
            wf = overview["waterfalls"]["demand_mom"]
            assert wf["available"] == (demand_mom is not None)
            assert wf.get("end") == (demand_period if wf["available"] else None)
            if balance_period:
                assert b["last3"] == months(
                    add_months(balance_period, -2), balance_period
                )
                assert b["prior3"] == months(
                    add_months(balance_period, -5), add_months(balance_period, -3)
                )
            if case in {"forecast_demand", "forecast_supply"}:
                september = next(r for r in b["rows"] if r["period"] == "2026-09")
                assert september["status"] == "forecast"
                assert september["uncertainty"] is None
                assert september["reported_oecd_build"] is None
                assert september["steo_status"] == (
                    "estimate_forecast" if case == "forecast_supply" else "historical"
                )
                assert september["demand_status"] == (
                    "estimate_forecast" if case == "forecast_demand" else "historical"
                )
            if case == "forecast_demand":
                blocs = {b["id"]: b for b in overview["demand"]["blocs"]}
                assert blocs["oecd"]["yoy"] is None
                countries = overview["contributions"]["steo"]["rows"]
                assert all(row["iso2"] != "US" for row in countries)
                assert all(
                    step["id"] != "US"
                    for step in overview["waterfalls"]["supply_mom"]["steps"]
                )

        assert pulse["direction"] == direction
        assert (pulse["demand"]["period"], pulse["demand"]["mom"]) == (
            demand_period,
            demand_mom,
        )
        if balance_period:
            assert pulse["balance"]["period"] == balance_period
            assert pulse["balance"]["avg3"] == avg3
            signal = next(s for s in pulse["signals"] if s["id"] == "balance:direction")
            assert (signal["period"], signal["effect"], signal["change"]) == (
                balance_period,
                direction,
                change,
            )
        else:
            assert pulse["balance"] is None
            assert all(s["id"] != "balance:direction" for s in pulse["signals"])

        assert replay["metrics"] == extracted
        assert replay["vintage"]["point_in_time_view"]
        extracted = {r["id"]: r for r in extracted}
        for id_, value, period in [
            ("sd.balance.avg3", avg3, balance_period),
            ("sd.balance.change", change, balance_period),
            ("sd.balance.uncertainty", None, balance_period),
            (
                "sd.balance.revision_avg3",
                None,  # Prior report has only partial historical coverage.
                None,
            ),
            ("sd.demand.mom", demand_mom, demand_period),
            (
                "sd.demand.yoy",
                -1000 if demand_period == "2026-08" else 6000,
                demand_period,
            ),
            ("sd.demand.oecd_yoy", None, demand_period),
            ("sd.supply.mom", 0, "2026-08" if case == "forecast_supply" else "2026-09"),
        ]:
            row = extracted[id_]
            if id_ == "sd.demand.oecd_yoy":
                assert (row["value"] is None) == (case == "forecast_demand")
            else:
                assert row["value"] == value
            assert row["period"] == (f"{period}-01" if period else None)

        if case in {"forecast_demand", "forecast_supply"}:
            raw = json.loads(
                (root / "data/derived/steo" / archive.index[-1]["file"]).read_bytes()
            )
            assert (
                next(
                    r
                    for r in steo_balance(
                        {"values": raw["curves"], "series": raw["series"]}
                    )
                    if r["period"] == "2026-09"
                )["status"]
                == "estimate_forecast"
            )
    finally:
        archive.close()


@pytest.mark.integration
def test_flow_unit(monkeypatch, tmp_path):
    """The P0 workbook's monthly barrels must become a -2,000 kb/d deficit."""
    from calendar import monthrange
    from io import BytesIO
    from types import SimpleNamespace

    from openpyxl import load_workbook

    from backend.collectors.steo import sync as collector
    from tests.synthetic_documents import steo_release as workbook, workbook_bytes

    (tmp_path / "config").mkdir()
    shutil.copy(
        ROOT / "config/supply_demand.json", tmp_path / "config/supply_demand.json"
    )
    Store(tmp_path)  # Initialize the fixture catalog used by Supply & Demand.
    index = (
        "<table><tr><td>September 2026</td><td>9/9/2026</td>"
        '<td><a href="archives/sep26_base.xlsx">data</a></td></tr></table>'
    )
    cutoffs = ["2026-09-10T18:00:00+00:00", "2026-09-11T18:00:00+00:00"]
    for cutoff, volume in zip(cutoffs, (True, False)):
        book = load_workbook(BytesIO(workbook()))
        sheet = book["3atab"]
        if volume:
            sheet["B6"] = "World demand (million barrels)"
        for month in range(1, 13):
            cell = sheet.cell(6, month + 2)
            cell.value = (cell.value + 4) * (
                monthrange(2026, month)[1] if volume else 1
            )
        body = workbook_bytes(book)
        monkeypatch.setattr(collector, "now", lambda: cutoff)
        monkeypatch.setattr(
            collector,
            "get",
            lambda url, **_: (
                SimpleNamespace(text=index)
                if url == collector.ARCHIVE
                else SimpleNamespace(content=body)
            ),
        )
        assert collector.sync(tmp_path, refresh=True, include_market=False) == 0

    # Rebuild from both retained source editions without refetching either one.
    assert collector.sync(tmp_path, rebuild=True, include_market=False) == 0
    history, digest = steo_index(tmp_path, all_editions=True)
    assert len(history) == 2
    editions, _ = steo_world_history(tmp_path, history, digest)
    assert analysis.stitched_world(editions[:1], "patc_world")["2026-08"][
        "value"
    ] == pytest.approx(104700)
    for cutoff, edition in zip(cutoffs, history):
        page = steo_release(tmp_path, edition)
        assert page["series"]["patc_world"]["unit"] == "mb/d"
        for point in page["curves"]["balance"]:
            assert point["value"] == pytest.approx(-2)
        assert {p["status"] for p in page["curves"]["balance"]} == {
            "historical",
            "estimate_forecast",
        }
        overview = api.handle("overview", {"as_of": cutoff}, root=tmp_path)
        assert overview["balance"]["available"]
        assert overview["balance"]["avg3"] == -2000
        replay = reconstruct._supply_demand_one((tmp_path, "2026-09", cutoff))
        metric = next(m for m in replay["metrics"] if m["id"] == "sd.balance.avg3")
        assert (metric["value"], metric["source_status"]) == (-2000, "current")


def test_invalid_regional_flow_and_demand_are_withheld_from_analytics():
    periods = ["2026-07", "2026-08"]
    curves = build_curves(periods)
    raw = dict(
        vintage="2026-09",
        released="2026-09-10",
        series={code: {"unit": "mb/d"} for code in curves},
        curves={
            code: [dict(period=p, value=v, status="historical") for p, v in points]
            for code, points in curves.items()
        },
        table_notes={},
    )
    raw["series"]["t3b_papr_r01"]["unit"] = "million bbl"
    raw["series"]["patc_oecd"]["unit"] = "bcf/d"
    release = Release(raw)
    assert release.history("t3b_papr_r01") == {}
    assert release.history("patc_oecd") == {}
    waterfall = analysis.waterfall("supply", release, CFG, "mom")
    assert all(step["id"] != "north_america" for step in waterfall["steps"])
    raw["series"]["patc_world"]["unit"] = "unknown"
    release = Release(raw)
    assert not analysis.world_summary("demand", release, {}, CFG)["available"]
    assert not analysis.waterfall("demand", release, CFG, "mom")["available"]
    assert analysis.balance(release, CFG, [])["rows"] == []


@pytest.fixture
def steo_editions(tmp_path, monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace

    from openpyxl import load_workbook

    from backend.collectors.steo import sync as collector
    from tests.synthetic_documents import steo_release as workbook, workbook_bytes

    config = tmp_path / api.CONFIG
    config.parent.mkdir()
    shutil.copyfile(ROOT / api.CONFIG, config)
    original = workbook()

    def revised_workbook(*, demand_delta=0, description=None, oecd_level=None):
        book = load_workbook(BytesIO(original))
        for column in range(3, 15):
            cell = book["3atab"].cell(6, column)
            cell.value += demand_delta
        if oecd_level is not None:
            book["3btab"]["B2"] = "Table 3b Inventories (million barrels)"
            for column in range(3, 11):
                book["3btab"].cell(5, column).value = oecd_level
        book.properties.description = description
        return workbook_bytes(book)

    html = (
        "<table><tr><td>September 2026</td><td>9/9/2026</td>"
        '<td><a href="archives/sep26_base.xlsx">data</a></td></tr></table>'
    )

    def collect(content, stamp, *, refresh=False, status=0):
        monkeypatch.setattr(collector, "now", lambda: stamp)
        monkeypatch.setattr(
            collector,
            "get",
            lambda url, **_: (
                SimpleNamespace(text=html)
                if url == collector.ARCHIVE
                else SimpleNamespace(content=content)
            ),
        )
        assert collector.sync(tmp_path, refresh=refresh, include_market=False) == status

    def balance_at(stamp):
        params = {"as_of": stamp} if stamp else {}
        balance = api.handle("overview", params, root=tmp_path)["balance"]
        assert balance["available"]
        if stamp:
            replay = reconstruct._supply_demand_one((tmp_path, "2026-09", stamp))
            metric = next(m for m in replay["metrics"] if m["id"] == "sd.balance.avg3")
            assert metric["source_status"] == "current"
            assert metric["value"] == balance["avg3"]
        return balance["avg3"]

    return original, revised_workbook, collect, balance_at


@pytest.mark.integration
def test_same_day(tmp_path, steo_editions):
    from backend.collectors.steo.publication import select_editions

    original, revised_workbook, collect, balance_at = steo_editions
    first_receipt = "2026-09-09T15:00:00+00:00"
    correction_receipt = "2026-09-09T18:00:00+00:00"
    boundary = datetime.fromisoformat("2026-09-10T04:00:00+00:00")
    before = boundary - timedelta(microseconds=1)
    index_path = tmp_path / "data/derived/steo/index.json"
    collect(original, first_receipt)
    assert balance_at(boundary.isoformat()) == 2000
    corrected = revised_workbook(demand_delta=4)
    collect(corrected, correction_receipt, refresh=True)
    collect(corrected, boundary.isoformat())

    index = json.loads(index_path.read_bytes())
    original_entry, corrected_entry = index["editions"]
    assert index["latest"] == "2026-09"
    assert index["vintages"] == [corrected_entry]
    assert {row["publication"]["available_at"] for row in index["editions"]} == {
        boundary.isoformat()
    }
    assert [row["publication"]["retrieved_at_utc"] for row in index["editions"]] == [
        first_receipt,
        correction_receipt,
    ]

    cache = tmp_path / "data/derived/supply_demand/steo_world.json"
    with patch.object(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor):
        for editions in (
            [original_entry, corrected_entry],
            [corrected_entry, original_entry],
            [corrected_entry, original_entry, corrected_entry, original_entry],
        ):
            index_path.write_text(json.dumps({**index, "editions": editions}))
            assert steo_index(tmp_path, before)[0] == []
            assert steo_index(tmp_path, boundary)[0] == [corrected_entry]
            assert select_editions(editions, boundary, first=True) == [original_entry]
            assert steo_index(tmp_path, boundary, all_editions=True)[0] == [
                original_entry,
                corrected_entry,
            ]
            cache.unlink(missing_ok=True)
            assert balance_at(boundary.isoformat()) == -2000
            assert cache.is_file()
            assert balance_at("2026-09-10T05:00:00+00:00") == -2000

            cold = reconstruct.supply_demand_history(
                tmp_path, "2026-09-09", "2026-09-10", 1
            )
            assert cold == reconstruct.supply_demand_history(
                tmp_path, "2026-09-09", "2026-09-10", 1
            )
            [(instant, payload)] = cold
            assert instant == boundary.isoformat()
            metric = next(m for m in payload["metrics"] if m["id"] == "sd.balance.avg3")
            assert (metric["value"], metric["source_status"]) == (-2000, "current")

        unordered = {
            **corrected_entry,
            "publication": {
                **corrected_entry["publication"],
                "retrieved_at_utc": first_receipt,
            },
        }
        for editions in ([original_entry, unordered], [unordered, original_entry]):
            index_path.write_text(json.dumps({**index, "editions": editions}))
            with pytest.raises(api.UnverifiedSteoEdition, match="ambiguous"):
                balance_at(boundary.isoformat())
            for _ in range(2):
                [(instant, payload)] = reconstruct.supply_demand_history(
                    tmp_path,
                    "2026-09-09",
                    "2026-09-10",
                    1,
                )
                assert instant == boundary.isoformat()
                assert "ambiguous" in payload["vintage"]["error"]
                assert all(m["value"] is None for m in payload["metrics"])


@pytest.mark.integration
def test_return_to_original(tmp_path, monkeypatch, steo_editions):
    from backend.collectors.steo import sync as collector

    original, revised_workbook, collect, balance_at = steo_editions
    corrected = revised_workbook(demand_delta=4)
    relabeled = revised_workbook(description="Same figures")
    raw = tmp_path / "data/raw/steo"
    clean = tmp_path / "data/clean/steo"
    derived = tmp_path / "data/derived/steo"
    stamps = [f"2026-09-{day}T18:00:00+00:00" for day in (10, 11, 12, 13)]

    expected = [2000, -2000, 2000, 2000]
    for content, stamp, balance in zip(
        (original, corrected, original, relabeled), stamps, expected, strict=True
    ):
        collect(content, stamp, refresh=stamp != stamps[2])
        [current], _ = steo_index(tmp_path)
        assert current["publication"]["retrieved_at_utc"] == stamp
        assert balance_at(None) == balance
        assert balance_at(stamp) == balance

        manifest = json.loads((clean / "manifest.json").read_bytes())
        revisions = manifest["releases"]["2026-09"]["revisions"]
        index = (derived / "index.json").read_bytes()
        retry = stamp.replace("18:00:00", "19:00:00")
        collect(content, retry, refresh=False)
        after = json.loads((clean / "manifest.json").read_bytes())
        assert after["releases"]["2026-09"]["revisions"] == revisions
        assert (derived / "index.json").read_bytes() == index
        if stamp == stamps[1]:
            # Simulate the digest-keyed manifest produced before the fix.
            row = after["releases"]["2026-09"]
            row["editions"] = {pin["sha256"]: pin for pin in row["editions"].values()}
            (clean / "manifest.json").write_text(json.dumps(after))
            (tmp_path / "state/steo_poll_inputs.json").unlink()

            # An earlier raw workbook can be newer on disk after a local restore.
            # Rebuilding must still keep the last verified publisher edition.
            (raw / f"2026-09-{hashlib.sha256(original).hexdigest()}.xlsx").touch()
            with monkeypatch.context() as local:
                local.setattr(
                    collector,
                    "get",
                    lambda *_a, **_kw: pytest.fail("rebuild fetched upstream"),
                )
                assert collector.sync(tmp_path, rebuild=True, include_market=False) == 0
            assert balance_at(None) == -2000

    assert len(revisions) == 4
    [a, b, reinstated, a_prime] = json.loads(index)["editions"]
    assert a["file"] != reinstated["file"]
    assert [
        row["publication"]["retrieved_at_utc"] for row in (a, b, reinstated, a_prime)
    ] == stamps
    assert {path.read_bytes() for path in raw.glob("*.xlsx")} == {
        original,
        corrected,
        relabeled,
    }
    assert len(list(raw.glob("*.xlsx"))) == 3

    archive = {
        path: path.read_bytes()
        for path in (*raw.glob("*.xlsx"), *clean.glob("2026-09-*.json"))
    }
    monkeypatch.setattr(
        collector,
        "get",
        lambda *_a, **_kw: pytest.fail("local rebuild fetched the publisher"),
    )
    assert collector.sync(tmp_path, rebuild=True, include_market=False) == 0
    assert {path: path.read_bytes() for path in archive} == archive

    cache = tmp_path / "data/derived/supply_demand/steo_world.json"
    for stamp, balance in zip(stamps, expected, strict=True):
        cache.unlink(missing_ok=True)
        assert balance_at(stamp) == balance  # cold
        assert cache.is_file()
        assert balance_at(stamp) == balance  # warm

    # A clock tie cannot verify that A was restored after the latest check.
    conflict_at = stamps[-1].replace("18:00:00", "19:00:00")
    collect(original, conflict_at, status=1)
    assert balance_at(stamps[-1]) == 2000
    with pytest.raises(api.UnverifiedSteoEdition, match="ambiguous"):
        balance_at(None)
    failed = reconstruct._supply_demand_one((tmp_path, "2026-09", conflict_at))
    assert "ambiguous" in failed["vintage"]["error"]
    monkeypatch.setattr(
        collector, "get", lambda *_a, **_kw: pytest.fail("rebuild fetched upstream")
    )
    assert collector.sync(tmp_path, rebuild=True, include_market=False) == 1
    with pytest.raises(api.UnverifiedSteoEdition, match="ambiguous"):
        balance_at(None)

    verified_at = conflict_at.replace("19:00:00", "20:00:00")
    collect(original, verified_at)
    [current], _ = steo_index(tmp_path)
    assert current["publication"]["retrieved_at_utc"] == verified_at
    assert balance_at(None) == 2000
    with pytest.raises(api.UnverifiedSteoEdition, match="ambiguous"):
        balance_at(conflict_at)
    entries, _, conflicts = reconstruct.steo_replay_index(tmp_path)
    assert [
        at
        for _, at in reconstruct.steo_releases(
            entries, "2026-09-10", "2026-09-13", conflicts
        )
    ] == [a["publication"]["available_at"], *stamps[1:], conflict_at, verified_at]


@pytest.mark.integration
def test_active_steo_conflict_withholds_strict_inventory_until_verified_receipt(
    tmp_path, monkeypatch, steo_editions
):
    from backend.analytics.inventory_intel import api as inventory
    from backend.analytics.inventory_intel.data import steo_vintages

    _, workbook, collect, balance_at = steo_editions
    shutil.copyfile(ROOT / inventory.CONFIG, tmp_path / inventory.CONFIG)
    Store(tmp_path).close()
    first, conflict, resolved = (
        datetime(2026, 9, 11, hour, tzinfo=timezone.utc) for hour in (17, 18, 19)
    )
    tick = timedelta(microseconds=1)
    original, corrected = workbook(oecd_level=2800), workbook(oecd_level=3100)
    cache = tmp_path / "data/derived/inventory_intel/steo_pasc_oecd_t3.json"

    def check(at, expected):
        stamp = at.isoformat()
        result = inventory.handle(
            "overview", {"as_of": stamp, "provenance": "strict"}, root=tmp_path
        )
        assert result["provenance"] == "strict"
        oecd = next(row for row in result["metrics"] if row["id"] == "oecd")
        if expected is None:
            assert not oecd["available"]
            assert "ambiguous" in oecd["reason"]
            with pytest.raises(inventory.ApiError, match="ambiguous") as error:
                inventory.handle("global_stocks", {"as_of": stamp}, root=tmp_path)
            assert error.value.status == 503
            with pytest.raises(api.UnverifiedSteoEdition, match="ambiguous"):
                api.handle("overview", {"as_of": stamp}, root=tmp_path)
        else:
            assert oecd["available"]
            assert oecd["latest"]["value"] == expected
            release = api.handle("overview", {"as_of": stamp}, root=tmp_path)["release"]
            entries, _ = steo_index(tmp_path, at)
            assert release["vintage"] == entries[-1]["vintage"]
            points = steo_release(tmp_path, entries[-1])["curves"]["pasc_oecd_t3"]
            assert [p for p in points if p["status"] == "historical"][-1][
                "value"
            ] == expected

    collect(original, first.isoformat())
    check(conflict, 2800)  # No conflict has occurred yet.
    collect(original, conflict.isoformat(), refresh=True)
    collect(corrected, conflict.isoformat(), refresh=True, status=1)
    cache.unlink(missing_ok=True)
    check(conflict, None)  # Cold while the conflict is unresolved.
    assert not cache.exists()
    check(conflict - tick, 2800)
    old_cache = cache.read_bytes()
    check(conflict, None)  # The eligible file list matches the warm cache.
    assert cache.read_bytes() == old_cache

    collect(corrected, resolved.isoformat(), refresh=True)
    assert balance_at(first.isoformat()) == balance_at(resolved.isoformat()) == 2000
    for at, expected in (
        (first, 2800),
        (conflict - tick, 2800),
        (conflict, None),
        (resolved - tick, None),
        (resolved, 3100),
        (resolved + tick, 3100),
    ):
        cache.unlink(missing_ok=True)
        check(at, expected)
        if expected is None:
            check(conflict - tick, 2800)  # Warm on the same index and file list.
        check(at, expected)

    entries, _, conflicts = reconstruct.steo_replay_index(tmp_path)
    assert [(row["edition_conflict_at"], row["resolved_at"]) for row in conflicts] == [
        (conflict.isoformat(), resolved.isoformat())
    ]
    cutoffs = reconstruct.steo_releases(entries, "2026-09-10", "2026-09-12", conflicts)
    assert [at for _, at in cutoffs][-2:] == [
        conflict.isoformat(),
        resolved.isoformat(),
    ]
    failed = reconstruct._supply_demand_one((tmp_path, "2026-09", conflict.isoformat()))
    assert "ambiguous" in failed["vintage"]["error"]
    assert steo_vintages(tmp_path, "pasc_oecd_t3", conflict)[0] == []

    monkeypatch.setattr(reconstruct, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(
        reconstruct,
        "wpsr_releases",
        lambda *_a, **_kw: [("2026-09-04", first.isoformat())],
    )

    def replay():
        return reconstruct.inventory_history(
            tmp_path, "2026-09-11", "2026-09-12", 1, provenance="strict"
        )

    cold = replay()
    assert [at for at, _ in cold] == [
        first.isoformat(),
        conflict.isoformat(),
        resolved.isoformat(),
    ]
    assert [
        payload["vintage"]["series_coverage"].get("oecd", {}).get("newest_release")
        for _, payload in cold
    ] == ["2026-09", None, "2026-09"]
    with patch.object(reconstruct, "_inventory_one", side_effect=AssertionError):
        assert replay() == cold


@pytest.mark.integration
@pytest.mark.parametrize(
    "unit,amount,expected",
    [("mb/d", 9.25, 9250), ("kb/d", 9250, 9250), ("bcf/d", 9.25, None)],
)
def test_country_rate_and_independent_world_total(unit, amount, expected):
    archive = Archive()
    try:
        archive.release(
            "2026-10",
            "2026-10-06",
            "2026-09",
            build_curves(months("2024-01", "2026-09")),
        )
        archive.catalog(
            [
                (
                    "INTL/53/1/WORL/TBPD",
                    None,
                    "total_liquids",
                    {"2026-08": 101000, "2026-09": 102000},
                ),
                ("SA", "SA", "total_liquids", {"2026-09": amount}),
            ],
            units={"SA": unit},
        )
        for _ in range(2):
            data = api.handle("overview", {}, root=archive.root)
            world = data["contributions"]["eia_international"]["total_liquids"]
            assert (world["world"], world["world_mom"]) == (102000, 1000)
            assert [r["value"] for r in world["rows"]] == (
                [] if expected is None else [expected]
            )
            assert world["unallocated"] == 102000 - (expected or 0)
    finally:
        archive.close()


@pytest.mark.parametrize("prior_end,expected", [("2026-09", 2000), ("2026-08", None)])
def test_reported_revision_signal_requires_three_prior_observations(
    prior_end, expected
):
    archive = Archive()
    try:
        periods = months("2024-01", "2026-09")
        curves = build_curves(periods)
        curves["papr_world"] = [(m, 100) for m in periods]
        curves["patc_world"] = [(m, 100) for m in periods]
        archive.release("2026-09", "2026-09-10", prior_end, curves)
        revised = dict(
            curves,
            papr_world=[
                (m, 100 + {"2026-07": 1, "2026-08": 2, "2026-09": 3}.get(m, 0))
                for m in periods
            ],
        )
        archive.release(
            "2026-10",
            "2026-10-06",
            "2026-09",
            revised,
            previous=curves,
            previous_history_end=prior_end,
        )
        for entries in (archive.index, archive.index[::-1]):
            (archive.root / "data/derived/steo/index.json").write_text(
                json.dumps(dict(editions=entries))
            )
            at = "2026-10-08T00:00:00Z"
            overview = api.handle("overview", {"as_of": at}, root=archive.root)
            assert overview["balance"]["avg3"] == 2000
            replay = reconstruct._supply_demand_one((archive.root, "2026-10", at))
            by_id = {r["id"]: r["value"] for r in replay["metrics"]}
            assert by_id["sd.balance.avg3"] == 2000
            assert by_id["sd.balance.revision_avg3"] == expected
            conflict = dict(
                vintage="2026-09", edition_conflict_at=at, error="ambiguous prior issue"
            )
            (archive.root / "data/derived/steo/index.json").write_text(
                json.dumps(dict(editions=entries, edition_conflicts=[conflict]))
            )
            blocked = reconstruct._supply_demand_one((archive.root, "2026-10", at))
            values = {r["id"]: r["value"] for r in blocked["metrics"]}
            assert values["sd.balance.avg3"] == 2000
            assert values["sd.balance.revision_avg3"] is None
    finally:
        archive.close()


@pytest.mark.parametrize(
    "steo_unit, opec_unit, expected",
    [
        ("mb/d", "mb/d", True),
        ("kb/month", "mb/d", True),
        ("kb", "mb/d", False),  # a stock level does not establish a monthly flow
        ("bcf/d", "mb/d", False),
        ("mb/d", "bcf/d", False),
        ("mb/d", None, False),
    ],
)
def test_quarter_comparison_uses_verified_units_and_leap_days(
    steo_unit, opec_unit, expected
):
    from backend.analytics.assessment.forecasts import disagreements

    values = (
        (100, 104, 101)
        if steo_unit != "kb/month"
        else (3_100_000, 3_016_000, 3_131_000)
    )
    points = [
        dict(period=f"2024-0{i}", value=v, status="estimate_forecast")
        for i, v in enumerate(values, 1)
    ]
    raw = dict(
        vintage="2024-01",
        released="2024-01-10",
        series={"patc_world": dict(unit=steo_unit)},
        curves={"patc_world": points[::-1]},
    )
    report = dict(
        vintage="2024-01",
        forecasts=[
            dict(
                period="2024-Q1",
                definition="world_oil_demand",
                region="Total World",
                unit=opec_unit,
                value=102,
            )
        ],
    )

    def rows():
        return analysis.world_demand_agreement(Release(raw), CFG, dict(report=report))[
            "rows"
        ]

    if not expected:
        assert rows() == disagreements(raw, report) == []
        return

    # Jan 3,100 + leap-Feb 3,016 + Mar 3,131 million barrels over 91 days.
    assert rows()[0]["steo"] == 101_615.4
    assert rows()[0]["difference"] == -384.6
    comparison = disagreements(raw, report)[0]
    assert comparison["steo"] == pytest.approx(9247 / 91)
    assert comparison["difference"] == pytest.approx(102 - 9247 / 91)
    for incomplete in (
        [points[2], points[0]],
        [*points[::2], dict(points[1], value="invalid")],
    ):
        raw["curves"]["patc_world"] = incomplete
        assert rows() == []
        comparison = disagreements(raw, report)[0]
        assert comparison["steo"] is None
        assert comparison["difference"] is None
