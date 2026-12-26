"""EU-27 crude oil inventories (inventory_intel/eu_crude.py): snapshot decoding, member aggregation without filling,
tonnes-to-barrels conversion, seasonal windows, current-year cutoff and the API envelope."""

import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from backend.analytics.inventory_intel import api, eu_crude
from backend.common.seasonal_dates import add_months

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/inventory_intel.json").read_text())
EU = CFG["eu_crude"]
MEMBERS = EU["members"]


def months(start, end):
    out, p = [], start
    while p <= end:
        out.append(p)
        p = add_months(p, 1)
    return out


def envelope(geo, flows, as_list=False, extra_flow=True):
    """A stored nrg_stk_oilm snapshot (eurostat/sync.py envelope) for one member: flows = {flow: {period: value | (value, flag)}}.

    Dimensions follow Eurostat's order; an unrelated product and flow are included so positions are really computed."""
    flow_axis = ["STK_OP", *flows] + (["STKCL_EUE"] if extra_flow else [])
    siec_axis = ["O4000", "O4100_TOT", "O4600"]
    times = sorted({p for series in flows.values() for p in series})
    dims = ["freq", "stk_flow", "siec", "unit", "geo", "time"]
    sizes = [1, len(flow_axis), len(siec_axis), 1, 1, len(times)]
    values, status = {}, {}
    total = 1
    for s in sizes:
        total *= s

    def index(flow, siec, t):
        return (
            (flow_axis.index(flow) * len(siec_axis) + siec_axis.index(siec))
            * len(times)
        ) + times.index(t)

    for flow, series in flows.items():
        for t, v in series.items():
            value, flag = v if isinstance(v, tuple) else (v, None)
            i = index(flow, "O4100_TOT", t)
            if value is not None:
                values[i] = value
                values[index(flow, "O4000", t)] = (
                    value * 10
                )  # a different product must never leak in
            if flag is not None:
                status[i] = flag
    if as_list:
        values = [values.get(i) for i in range(total)]
    payload = {
        "version": "2.0",
        "class": "dataset",
        "updated": "2026-11-10T23:00:00+0100",
        "id": dims,
        "size": sizes,
        "dimension": {
            "freq": {"category": {"index": {"M": 0}}},
            "stk_flow": {
                "category": {"index": {f: i for i, f in enumerate(flow_axis)}}
            },
            "siec": {"category": {"index": {s: i for i, s in enumerate(siec_axis)}}},
            "unit": {"category": {"index": {"THS_T": 0}}},
            "geo": {"category": {"index": {geo: 0}}},
            "time": {"category": {"index": {t: i for i, t in enumerate(times)}}},
        },
        "value": {str(k): v for k, v in values.items()}
        if isinstance(values, dict)
        else values,
        "status": {str(k): v for k, v in status.items()},
    }
    return {
        "dataset": "nrg_stk_oilm",
        "geo": geo,
        "payload": payload,
        "retrieved_at": "2026-11-11T04:15:00+00:00",
    }


def seasonal_kt(geo, period, flow="STKCL_NAT"):
    """Deterministic member stocks: a per-member level, a seasonal swing and a small trend."""
    k = MEMBERS.index(geo)
    month = int(period[5:7])
    level = (
        1000 + 37 * k + (40 if month in (4, 5, 6) else 0) + (int(period[:4]) - 2014) * 3
    )
    return float(level if flow == "STKCL_NAT" else level // 2)


class Repo:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        shutil.copy(
            ROOT / "config/inventory_intel.json",
            self.root / "config/inventory_intel.json",
        )
        (self.root / "data/clean/eurostat").mkdir(parents=True)

    def write(self, geo, flows, **kw):
        path = self.root / f"data/clean/eurostat/nrg_stk_oilm_{geo}.json"
        path.write_text(json.dumps(envelope(geo, flows, **kw)))
        return path

    def standard(self, start="2014-01", end="2026-07", drop=None, extra=None):
        """Every member reports both flows start..end; drop = {geo: [periods]} removes cells; extra adds later months."""
        drop, extra = drop or {}, extra or {}
        for geo in MEMBERS:
            periods = [
                p for p in months(start, end) if p not in drop.get(geo, [])
            ] + extra.get(geo, [])
            self.write(
                geo,
                {
                    f: {p: seasonal_kt(geo, p, f) for p in periods}
                    for f in ("STKCL_NAT", "STKCL_NAT_OTH")
                },
            )

    def close(self):
        shutil.rmtree(self.root)


class ExtractTests(unittest.TestCase):
    def test_positional_decode_reads_only_crude_cells_with_flags(self):
        env = envelope(
            "DE",
            {
                "STKCL_NAT": {"2026-06": 100.0, "2026-07": (110.0, "p")},
                "STKCL_NAT_OTH": {"2026-06": 40.0, "2026-07": (None, "c")},
            },
        )
        out = eu_crude.extract(
            env,
            "DE",
            ["STKCL_NAT", "STKCL_NAT_OTH", "STKCL_NAT_SHO"],
            "O4100_TOT",
            "THS_T",
        )
        self.assertEqual(
            out["STKCL_NAT"], {"2026-06": [100.0, None], "2026-07": [110.0, "p"]}
        )
        # A flagged cell without a value stays None: it is reported as missing, never as zero.
        self.assertEqual(
            out["STKCL_NAT_OTH"], {"2026-06": [40.0, None], "2026-07": [None, "c"]}
        )
        self.assertEqual(out["STKCL_NAT_SHO"], {})  # flow not in the snapshot

    def test_list_encoded_values_decode_the_same(self):
        flows = {"STKCL_NAT": {"2026-06": 100.0, "2026-07": 120.0}}
        a = eu_crude.extract(
            envelope("FR", flows), "FR", ["STKCL_NAT"], "O4100_TOT", "THS_T"
        )
        b = eu_crude.extract(
            envelope("FR", flows, as_list=True),
            "FR",
            ["STKCL_NAT"],
            "O4100_TOT",
            "THS_T",
        )
        self.assertEqual(a, b)

    def test_wrong_member_or_aggregate_snapshot_is_refused(self):
        env = envelope("DE", {"STKCL_NAT": {"2026-06": 1.0}})
        with self.assertRaisesRegex(eu_crude.InputError, "not nrg_stk_oilm for FR"):
            eu_crude.extract(env, "FR", ["STKCL_NAT"], "O4100_TOT", "THS_T")


class AggregateTests(unittest.TestCase):
    def test_missing_member_is_never_zero(self):
        members = ["AT", "BE", "CY"]
        by = {
            "AT": {"2026-01": 10.0, "2026-02": 11.0},
            "BE": {"2026-01": 20.0, "2026-02": 21.0},
            "CY": {"2026-01": 0.0, "2026-02": None},
        }
        complete, incomplete = eu_crude.aggregate(by, members)
        # A reported zero counts; a missing value makes the whole month incomplete instead of being added as 0.
        self.assertEqual(complete, [("2026-01", 30.0)])
        self.assertEqual(
            incomplete, [dict(period="2026-02", reported=2, missing=["CY"])]
        )

    def test_conversion_tonnes_to_barrels(self):
        # 1,000 kt = 1 Mt = 7.32 million barrels at 7.32 bbl/t.
        self.assertAlmostEqual(eu_crude.kt_to_mb(1000, 7.32), 7.32)
        self.assertAlmostEqual(eu_crude.kt_to_mb(57041.745, 7.32), 417.5455734)

    def test_required_years(self):
        self.assertEqual(
            [eu_crude.required_years(w, 0.8) for w in (5, 10, 15)], [4, 8, 12]
        )

    def test_config_is_the_27_member_states(self):
        eu_crude.validate(EU)
        self.assertNotIn("UK", MEMBERS)
        self.assertIn("EL", MEMBERS)  # Eurostat's code for Greece
        bad = copy.deepcopy(EU)
        bad["members"] = MEMBERS[:-1] + ["EU27_2020"]
        with self.assertRaisesRegex(ValueError, "never aggregates"):
            eu_crude.validate(bad)
        bad = copy.deepcopy(EU)
        bad["factor_source"] = ""
        with self.assertRaisesRegex(ValueError, "barrels_per_tonne"):
            eu_crude.validate(bad)


class SeasonalTests(unittest.TestCase):
    def test_window_needs_80_percent_of_years(self):
        values = {y: {1: float(y)} for y in (2021, 2022, 2023, 2024, 2025)}
        ref, need, rows = eu_crude.window_stats(values, 2026, 5, 0.8)
        self.assertEqual(ref, [2021, 2022, 2023, 2024, 2025])
        self.assertEqual(rows[0]["average"], 2023.0)
        self.assertEqual(
            (rows[0]["min"], rows[0]["max"], rows[0]["n"]), (2021.0, 2025.0, 5)
        )
        del values[2022][1]
        rows = eu_crude.window_stats(values, 2026, 5, 0.8)[2]
        self.assertEqual((rows[0]["n"], rows[0]["missing_years"]), (4, [2022]))
        self.assertAlmostEqual(rows[0]["average"], (2021 + 2023 + 2024 + 2025) / 4)
        del values[2023][1]
        rows = eu_crude.window_stats(values, 2026, 5, 0.8)[2]
        self.assertIsNone(rows[0]["average"])  # 3 of 5 is not enough
        self.assertIsNone(rows[1]["average"])  # no February at all


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()

    def tearDown(self):
        self.repo.close()

    def build(self):
        return api.handle("eu_crude", {}, root=self.repo.root)

    def scope(self, data, sid="national_territory"):
        return next(s for s in data["scopes"] if s["id"] == sid)

    def test_values_match_member_sums_and_current_year_cutoff(self):
        # 2026-08: RO not yet reported; 2026-09: only AT. Neither is drawn: the current year ends at 2026-07.
        extra = {g: ["2026-08"] for g in MEMBERS if g != "RO"}
        extra["AT"] = ["2026-08", "2026-09"]
        self.repo.standard(extra=extra)
        s = self.scope(self.build())
        self.assertTrue(s["available"])
        kt = sum(seasonal_kt(g, "2026-07") for g in MEMBERS)
        self.assertEqual(s["latest"]["period"], "2026-07")
        self.assertAlmostEqual(s["latest"]["value_kt"], kt)
        self.assertAlmostEqual(s["latest"]["value"], kt * 7.32 / 1000)
        july = s["rows"][6]["values"]
        self.assertAlmostEqual(july["2026"], kt * 7.32 / 1000)
        self.assertNotIn(
            "2026", s["rows"][7]["values"]
        )  # August 2026 is pending, not drawn
        self.assertEqual(
            [(p["period"], p["reported"], p["missing"]) for p in s["pending"]],
            [
                ("2026-08", 26, ["RO"]),
                ("2026-09", 1, [m for m in MEMBERS if m != "AT"]),
            ],
        )
        self.assertEqual(s["pending"][0]["missing_names"], ["Romania"])
        self.assertEqual(s["next_period"], "2026-08")
        self.assertEqual(sum(m["kt"] for m in s["members"]), kt)
        # Previous month and same month a year earlier.
        jun = sum(seasonal_kt(g, "2026-06") for g in MEMBERS) * 7.32 / 1000
        self.assertAlmostEqual(s["latest"]["change"], s["latest"]["value"] - jun)
        self.assertEqual(s["latest"]["year_ago_period"], "2025-07")

    def test_seasonal_average_range_percentile_and_windows(self):
        self.repo.standard()
        s = self.scope(self.build())
        w5 = s["windows"]["5"]
        self.assertTrue(w5["available"])
        self.assertEqual(w5["reference_years"], [2021, 2022, 2023, 2024, 2025])
        julys = [
            sum(seasonal_kt(g, f"{y}-07") for g in MEMBERS) * 7.32 / 1000
            for y in range(2021, 2026)
        ]
        self.assertAlmostEqual(w5["latest"]["average"], sum(julys) / 5)
        self.assertAlmostEqual(w5["latest"]["minimum"], min(julys))
        self.assertAlmostEqual(w5["latest"]["maximum"], max(julys))
        self.assertAlmostEqual(
            w5["latest"]["deviation"], s["latest"]["value"] - sum(julys) / 5
        )
        self.assertAlmostEqual(
            w5["latest"]["deviation_pct"],
            w5["latest"]["deviation"] / (sum(julys) / 5) * 100,
        )
        # Rising trend: July 2026 is above every July of 2021-2025.
        self.assertEqual(w5["latest"]["range_position"], "above")
        # Percentile sample: June, July and August of 2021-2025 (Inventory Intelligence's monthly rule). The ten Julys and
        # Augusts are below July 2026; the five seasonal-peak Junes are above it: 10 of 15.
        self.assertEqual(w5["latest"]["percentile_n"], 15)
        self.assertAlmostEqual(w5["latest"]["percentile"], 100 * 10 / 15)
        self.assertIn("2021–2025", w5["latest"]["percentile_basis"])
        self.assertTrue(s["windows"]["10"]["available"])
        self.assertEqual(s["windows"]["10"]["reference_years"], list(range(2016, 2026)))
        # History starts 2014: 2011-2025 holds 12 years, enough for 12 of 15.
        self.assertTrue(s["windows"]["15"]["available"])
        self.assertEqual(
            s["windows"]["15"]["latest"]["missing_years"], [2011, 2012, 2013]
        )

    def test_a_year_with_a_missing_member_leaves_the_window_unless_enough_years_remain(
        self,
    ):
        drop = {"CY": months("2020-01", "2020-12"), "HU": ["2025-02"]}
        self.repo.standard(start="2015-01", drop=drop)
        s = self.scope(self.build())
        self.assertEqual(s["missing_years"], [2020])
        self.assertEqual([g["period"] for g in s["gaps"]][:1], ["2020-01"])
        self.assertIn("2025-02", [g["period"] for g in s["gaps"]])
        w5 = s["windows"]["5"]
        feb = w5["rows"][1]
        self.assertEqual(
            (feb["n"], feb["missing_years"]), (4, [2025])
        )  # Feb 2025 lacks Hungary: 4 of 5 years
        self.assertIsNotNone(feb["average"])
        w10 = s["windows"]["10"]
        self.assertEqual(w10["latest"]["missing_years"], [2020])
        self.assertEqual(w10["latest"]["n_years"], 9)
        w15 = s["windows"]["15"]
        self.assertFalse(w15["available"])  # 2015-2025 minus 2020 = 10 of 15
        self.assertIn("10 of the 15 years 2011–2025", w15["reason"])
        self.assertIn("12 required", w15["reason"])

    def test_change_needs_the_exact_previous_month(self):
        self.repo.standard(drop={"MT": ["2026-06"]})
        s = self.scope(self.build())
        self.assertEqual(s["latest"]["period"], "2026-07")
        self.assertIsNone(s["latest"]["change"])
        self.assertIn(
            "2026-06 is not a complete EU-27 month", s["latest"]["change_reason"]
        )

    def test_company_held_scope_is_separate(self):
        self.repo.standard()
        data = self.build()
        total, company = self.scope(data), self.scope(data, "company_held")
        self.assertTrue(company["available"])
        self.assertAlmostEqual(
            company["latest"]["value_kt"],
            sum(seasonal_kt(g, "2026-07", "STKCL_NAT_OTH") for g in MEMBERS),
        )
        self.assertLess(company["latest"]["value"], total["latest"]["value"])
        self.assertIn("not a purely commercial", company["definition"])

    def test_missing_snapshot_or_flow_makes_the_scope_unavailable(self):
        self.repo.standard()
        os.remove(self.repo.root / "data/clean/eurostat/nrg_stk_oilm_MT.json")
        data = self.build()
        self.assertFalse(self.scope(data)["available"])
        self.assertIn("MT", self.scope(data)["reason"])

    def test_extract_cache_is_reused_and_invalidated(self):
        self.repo.standard()
        first = self.scope(self.build())["latest"]["value"]
        cache = self.repo.root / "data/derived/inventory_intel/eu_crude_members.json"
        self.assertTrue(cache.exists())
        flows = {
            f: {
                p: seasonal_kt("DE", p, f) + (100 if p == "2026-07" else 0)
                for p in months("2014-01", "2026-07")
            }
            for f in ("STKCL_NAT", "STKCL_NAT_OTH")
        }
        path = self.repo.write("DE", flows)
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        self.assertAlmostEqual(
            self.scope(self.build())["latest"]["value"] - first, 100 * 7.32 / 1000
        )

    def test_no_point_in_time_view(self):
        self.repo.standard(start="2025-01")
        with self.assertRaisesRegex(api.ApiError, "no as_of view"):
            api.handle("eu_crude", {"as_of": "2026-10-01"}, root=self.repo.root)

    def test_no_snapshots_is_a_503(self):
        with self.assertRaises(api.ApiError) as ctx:
            self.build()
        self.assertEqual(ctx.exception.status, 503)


if __name__ == "__main__":
    unittest.main()
