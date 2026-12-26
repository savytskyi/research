import csv
import io
import json
import tempfile
import unittest

from backend.storage.path_io import atomic_write_bytes
from unittest.mock import patch
from pathlib import Path

from backend.storage.path_io import read_data_bytes
from storage_seed import seed_text

from backend.collectors.jodi.inventories import load, extract, PRODUCTS, PRIMARY
from backend.markets.energy.inventories import inventory_view, ownership, ACCESS
from backend.markets.energy.analytics import summary
from backend.markets.energy.store import Store


def content(rows):
    output = io.StringIO()
    fields = [
        "REF_AREA",
        "TIME_PERIOD",
        "ENERGY_PRODUCT",
        "FLOW_BREAKDOWN",
        "UNIT_MEASURE",
        "OBS_VALUE",
        "ASSESSMENT_CODE",
    ]
    writer = csv.DictWriter(output, fields)
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                **dict(
                    REF_AREA="KR",
                    TIME_PERIOD="2025-01",
                    ENERGY_PRODUCT="GASOLINE",
                    FLOW_BREAKDOWN="CLOSTLV",
                    UNIT_MEASURE="KBBL",
                    OBS_VALUE=10,
                    ASSESSMENT_CODE="3",
                ),
                **row,
            }
        )
    return output.getvalue().encode()


class InventoryTests(unittest.TestCase):
    def test_overlapping_categories_units_missing_values_and_native_assessment(self):
        data = io.StringIO()
        writer = csv.writer(data)
        writer.writerow(
            [
                "REF_AREA",
                "TIME_PERIOD",
                "ENERGY_PRODUCT",
                "FLOW_BREAKDOWN",
                "UNIT_MEASURE",
                "OBS_VALUE",
                "ASSESSMENT_CODE",
            ]
        )
        for code in PRODUCTS:
            writer.writerow(
                [
                    "KR",
                    "2025-01",
                    code,
                    "CLOSTLV",
                    "KBBL",
                    "" if code == "LPG" else "10",
                    "3",
                ]
            )
        batches = list(load(data.getvalue().encode()))
        self.assertEqual(len({s.id for s, _ in batches}), len(PRODUCTS))
        by_code = {s.metadata["native_product"]: (s, points) for s, points in batches}
        self.assertEqual(by_code["KEROSENE"][0].product, "total_kerosene")
        self.assertEqual(by_code["JETKERO"][0].product, "jet_kerosene")
        self.assertEqual(by_code["TOTCRUDE"][0].product, "crude_ngl_other")
        self.assertEqual(by_code["OTHERCRUDE"][0].product, "other_primary_oil")
        self.assertIn("refinery feedstocks", by_code["OTHERCRUDE"][0].title)
        self.assertIsNone(by_code["LPG"][1][0].value)
        self.assertEqual(
            by_code["GASOLINE"][1][0].metadata["native"]["ASSESSMENT_CODE"], "3"
        )
        self.assertEqual(by_code["GASOLINE"][0].unit, "kb")
        for replacement in [
            ("KBBL", "KBD"),
            ("CLOSTLV", "TOTDEMO"),
            ("GASOLINE", "UNKNOWN"),
        ]:
            with self.assertRaises(ValueError):
                list(load(data.getvalue().replace(*replacement).encode()))

    def test_extraction_preserves_missing_tokens_and_rejects_incomplete_replacement(
        self,
    ):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.storage.system.append_run_log"),
            patch("builtins.print"),
        ):
            root = Path(tmp)
            folder = root / "data/clean/jodi"
            folder.mkdir(parents=True)
            for kind, codes in [
                ("primary", PRIMARY),
                ("secondary", set(PRODUCTS) - PRIMARY),
            ]:
                seed_text(
                    folder / f"{kind}_all.csv",
                    content(
                        [
                            {
                                "ENERGY_PRODUCT": code,
                                "OBS_VALUE": "NA"
                                if code == "LPG"
                                else "x"
                                if code == "NGL"
                                else 10,
                            }
                            for code in sorted(codes)
                        ]
                    )
                    .decode()
                    .replace("\r\n", "\n"),
                )
            extract(root)
            target = folder / "inventory_products.csv"
            original = read_data_bytes(target)
            native = list(csv.DictReader(io.StringIO(original.decode())))
            self.assertEqual(
                next(r for r in native if r["ENERGY_PRODUCT"] == "LPG")[
                    "SOURCE_OBS_VALUE"
                ],
                "NA",
            )
            self.assertEqual(
                next(r for r in native if r["ENERGY_PRODUCT"] == "NGL")[
                    "SOURCE_OBS_VALUE"
                ],
                "x",
            )
            seed_text(
                folder / "primary_all.csv",
                content([{"ENERGY_PRODUCT": "NGL"}]).decode().replace("\r\n", "\n"),
            )
            with self.assertRaisesRegex(ValueError, "missing product categories"):
                extract(root)
            self.assertEqual(read_data_bytes(target), original)

    def test_bad_period_and_conflicting_duplicates_fail_before_commit(self):
        with self.assertRaises(ValueError):
            list(load(content([{"TIME_PERIOD": "2025-01-15"}])))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            list(load(content([{"OBS_VALUE": 10}, {"OBS_VALUE": 20}])))

    def test_revisions_keep_raw_lineage_and_bad_snapshot_preserves_previous(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "stocks.csv"
            path.write_bytes(content([{}]))
            store = Store(root)
            try:
                self.assertTrue(store.ingest("JODI", "inventory_products", load, path))
                path.write_bytes(content([{}]).replace(b",10,", b",12,"))
                self.assertTrue(store.ingest("JODI", "inventory_products", load, path))
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    2,
                )
                path.write_bytes(content([{}]).replace(b"KBBL", b"KBD"))
                self.assertFalse(store.ingest("JODI", "inventory_products", load, path))
                self.assertEqual(
                    store.db.execute(
                        "SELECT r.value FROM observations o JOIN observation_revisions r ON r.id=o.revision_id"
                    ).fetchone()[0],
                    12,
                )
                self.assertEqual(
                    store.db.execute("SELECT COUNT(*) FROM raw_inputs").fetchone()[0], 2
                )
            finally:
                store.close()

    def test_regions_do_not_sum_mixed_dates_frequencies_or_definitions(self):
        def row(
            id,
            country,
            frequency,
            unit="kb",
            scope="national",
            source="JODI",
            metric="stocks",
        ):
            return dict(
                id=id,
                country=country,
                source=source,
                commodity="oil",
                product="crude",
                metric=metric,
                title="Reported crude stocks",
                frequency=frequency,
                unit=unit,
                scope=scope,
                metadata={},
                summary={"latest_value": 10, "latest_date": "2025-01-01"},
            )

        rows = [
            row("w", "US", "weekly"),
            row("m", "US", "monthly"),
            row("days", "DE", "monthly", "days"),
            row("jp", "JP", "monthly"),
            row("ae", "AE", "monthly"),
            row("sg", "SG", "monthly"),
            {**row("missing", "CN", "monthly"), "summary": None},
            {**row("gas", "DE", "monthly"), "commodity": "gas"},
        ]
        view = inventory_view({"series": rows, "published_at": "2026-10-12"})
        regions = {r["name"]: r for r in view["regions"]}
        self.assertEqual(regions["North America"]["series_ids"], ["w", "m"])
        self.assertEqual(regions["Northeast Asia"]["countries"], ["JP"])
        self.assertEqual(regions["Fujairah / Middle East"]["countries"], ["AE"])
        self.assertEqual(regions["Singapore"]["countries"], ["SG"])
        self.assertNotIn("total", view)
        self.assertEqual(
            [s["id"] for s in view["series"]], ["w", "m", "days", "jp", "ae", "sg"]
        )
        self.assertTrue(all(not a["collecting"] for a in ACCESS))
        self.assertEqual(
            ownership(row("spr", "US", "weekly", scope="strategic")),
            "government / strategic",
        )
        emergency = row("eo", "DE", "monthly")
        emergency["metadata"] = {"native": {"stk_flow": "STKCL_EUE_NAT_EO"}}
        self.assertIn("obligated industry", ownership(emergency))

    def test_changes_seasonality_and_percentile_require_history(self):
        points = [
            {"date": "2025-01-01", "value": 10},
            {"date": "2025-03-01", "value": 20},
        ]
        stats = summary(points, "monthly")
        self.assertIsNone(stats["previous_change"])
        self.assertIsNone(stats["seasonal_average"])
        self.assertIsNone(stats["percentile_5y"])

    def test_routine_normalization_uses_both_fetch_markers_and_retains_failed_inputs(
        self,
    ):
        from backend.markets.energy.adapters import Dataset
        from backend.markets.energy.sync import sync

        dataset = Dataset(
            "JODI",
            "inventory_products",
            "data/clean/jodi/inventory_products.csv",
            load,
            (
                "jodi/01_sync_primary.py",
                "jodi/02_sync_secondary.py",
                "jodi/inventories.py",
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / dataset.path
            atomic_write_bytes(
                path, content([{}])
            )  # a stored dataset (DuckDB), as the JODI sync writes it
            (root / "state").mkdir(exist_ok=True)
            for kind, stamp in [
                ("primary", "2026-10-12T01:00:00+00:00"),
                ("secondary", "2026-10-12T02:00:00+00:00"),
            ]:
                (root / f"state/jodi_{kind}_manifest.json").write_text(
                    json.dumps({"files": {"2026": {"checked_at_utc": stamp}}})
                )
            with (
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
                patch("builtins.print"),
            ):
                self.assertEqual(
                    sync(root, normalize_only=True, only_sources=["JODI"]), []
                )
                atomic_write_bytes(path, content([{"OBS_VALUE": 12}]))
                self.assertTrue(
                    sync(
                        root,
                        normalize_only=True,
                        only_sources=["JODI"],
                        failed_steps=["jodi/inventories.py"],
                    )
                )
            store = Store(root)
            try:
                run = store.db.execute(
                    "SELECT upstream_success_at FROM sync_runs WHERE dataset='inventory_products' AND status='ok'"
                ).fetchone()
                self.assertEqual(run[0], "2026-10-12T01:00:00+00:00")
                self.assertEqual(
                    store.db.execute(
                        "SELECT r.value FROM observations o JOIN observation_revisions r ON r.id=o.revision_id"
                    ).fetchone()[0],
                    10,
                )
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    1,
                )
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()


# Fixed-country JODI basket (energy/inventories.py jodi_basket, backend.analytics.inventory_intel.api.jodi_basket) ------------------------
from backend.markets.energy.inventories import (
    BASKET_MIN_COUNTRIES,
    jodi_basket,
)
from backend.analytics.inventory_intel import api as intel_api
from backend.common.seasonal_dates import month_range

CFG = json.loads(
    (Path(__file__).resolve().parents[1] / "config/inventory_intel.json").read_text()
)
COUNTRY_CODES = [
    "AT",
    "AU",
    "BE",
    "CA",
    "DE",
    "ES",
    "FR",
    "GB",
    "IT",
    "JP",
    "KR",
    "MX",
    "NL",
    "NO",
    "PL",
    "SE",
    "TR",
    "US",
    "SA",
    "TH",
]


def stock_row(country, values, code="CRUDEOIL", unit="kb", native_unit="KBBL"):
    return dict(
        code=code,
        country=country,
        unit=unit,
        observations=[
            (
                p,
                v,
                dict(
                    ENERGY_PRODUCT=code,
                    FLOW_BREAKDOWN="CLOSTLV",
                    UNIT_MEASURE=native_unit,
                    TIME_PERIOD=p,
                ),
            )
            for p, v in sorted(values.items())
        ],
    )


def full(start="2019-12", end="2026-08", base=1000.0):
    return {p: base + i for i, p in enumerate(month_range(start, end))}


def basket_rows(n=12, end="2026-08", code="CRUDEOIL"):
    return [
        stock_row(c, full(end=end, base=1000.0 * (i + 1)), code)
        for i, c in enumerate(COUNTRY_CODES[:n])
    ]


class JodiBasketTests(unittest.TestCase):
    def test_membership_is_fixed_and_totals_sum_members_in_million_barrels(self):
        rows = basket_rows()
        gap = full()
        del gap[
            "2022-03"
        ]  # one missing month anywhere in the period removes the country from every year
        late = {
            p: v for p, v in full().items() if p >= "2023-01"
        }  # joined later: never mixed into earlier years
        rows += [stock_row("BR", gap), stock_row("AR", late)]
        b = jodi_basket(rows, "crude", 5)
        self.assertTrue(b["available"])
        self.assertEqual((b["start"], b["end"]), ("2020-12", "2026-08"))
        members = [c["country"] for c in b["countries"]]
        self.assertEqual(members, sorted(COUNTRY_CODES[:12]))
        self.assertNotIn("BR", members)
        self.assertNotIn("AR", members)
        excluded = {e["country"]: e for e in b["excluded"]}
        self.assertEqual(excluded["BR"]["missing_months"], 1)
        self.assertEqual(excluded["BR"]["first_missing"], "2022-03")
        self.assertEqual(excluded["AR"]["first_missing"], "2020-12")
        by_period = {t["period"]: t["value"] for t in b["totals"]}
        self.assertEqual(list(by_period), month_range("2020-12", "2026-08"))
        for period in ("2020-12", "2023-06", "2026-08"):
            expected = (
                sum(full(base=1000.0 * (i + 1))[period] for i in range(12)) / 1000
            )
            self.assertAlmostEqual(by_period[period], expected)
        self.assertEqual(b["unit"], "million bbl")

    def test_missing_values_are_never_zero_or_forward_filled(self):
        rows = basket_rows()
        hole = full()
        hole["2025-05"] = None  # a stored null, as JODI '-' / 'x' becomes
        rows.append(stock_row("BR", {**hole, "2025-05": None}))
        b = jodi_basket(rows, "crude", 5)
        self.assertNotIn("BR", [c["country"] for c in b["countries"]])
        may = next(t["value"] for t in b["totals"] if t["period"] == "2025-05")
        self.assertAlmostEqual(
            may, sum(full(base=1000.0 * (i + 1))["2025-05"] for i in range(12)) / 1000
        )
        # Too few complete countries: an explicit coverage warning and no totals, never a partial sum.
        thin = basket_rows(BASKET_MIN_COUNTRIES - 1)
        out = jodi_basket(thin, "crude", 5)
        self.assertFalse(out["available"])
        self.assertEqual(out["totals"], [])
        self.assertIn("nothing is filled in", out["warnings"][0])

    def test_units_and_definitions_are_validated_before_aggregation(self):
        rows = basket_rows()
        rows.append(stock_row("BR", full(), unit="kt"))
        rows.append(stock_row("AR", full(), native_unit="CONVBBL"))
        rows.append(
            stock_row("AT", full())
        )  # a second AT crude series: one definition per country is required
        rows.append(
            stock_row("CL", full(), code="TOTCRUDE")
        )  # overlapping category, never read for crude
        b = jodi_basket(rows, "crude", 5)
        excluded = {e["country"]: e["reason"] for e in b["excluded"]}
        self.assertIn("unit kt", excluded["BR"])
        self.assertIn("CONVBBL", excluded["AR"])
        self.assertIn("more than one stock series", excluded["AT"])
        self.assertNotIn("AT", [c["country"] for c in b["countries"]])
        self.assertNotIn("CL", excluded)
        self.assertEqual(len(b["countries"]), 11)
        with self.assertRaises(ValueError):
            jodi_basket(rows, "all_oil", 5)

    def test_invalid_values_only_matter_inside_the_period(self):
        old = full(start="2010-01")
        old["2011-10"] = -35.0
        recent = full()
        recent["2024-02"] = -1.0
        b = jodi_basket(
            basket_rows() + [stock_row("BZ", old), stock_row("BR", recent)], "crude", 5
        )
        members = [c["country"] for c in b["countries"]]
        self.assertIn("BZ", members)
        self.assertNotIn("BR", members)
        self.assertIn(
            "invalid closing stock -1.0",
            next(e["reason"] for e in b["excluded"] if e["country"] == "BR"),
        )

    def test_end_month_prefers_broad_coverage_over_recency(self):
        rows = basket_rows(20, end="2026-07") + [
            stock_row("BR", full()),
            stock_row("AR", full()),
        ]
        rows = [
            r
            if r["country"] not in COUNTRY_CODES[:2]
            else stock_row(r["country"], full(base=1.0))
            for r in rows
        ]
        # 2026-08 is reported by 4 countries; 2026-07 by 22: the newest month would drop most of the basket.
        b = jodi_basket(rows, "crude", 5)
        counts = {c["end"]: c["countries"] for c in b["candidates"]}
        self.assertEqual(counts["2026-08"], 4)
        self.assertEqual(counts["2026-07"], 22)
        self.assertEqual(b["end"], "2026-07")
        self.assertTrue(any("fewer countries" in w for w in b["warnings"]))
        # A small loss (within 5%) keeps the newest month.
        near = basket_rows(20) + [stock_row("BR", full(end="2026-07"))]
        self.assertEqual(jodi_basket(near, "crude", 5)["end"], "2026-08")
        # An explicit end month keeps its own fixed membership.
        self.assertEqual(len(jodi_basket(rows, "crude", 5, "2026-08")["countries"]), 4)
        with self.assertRaises(ValueError):
            jodi_basket(rows, "crude", 5, "2024-01")

    def test_combined_requires_both_disjoint_products_per_country(self):
        crude = basket_rows(12)
        products = basket_rows(
            11, code="TOTPRODS"
        )  # the 12th country reports crude only
        b = jodi_basket(crude + products, "combined", 5)
        self.assertEqual(len(b["countries"]), 11)
        self.assertNotIn(COUNTRY_CODES[11], [c["country"] for c in b["countries"]])
        last = b["totals"][-1]["value"]
        self.assertAlmostEqual(
            last,
            2 * sum(full(base=1000.0 * (i + 1))["2026-08"] for i in range(11)) / 1000,
        )
        self.assertEqual(b["codes"], ["CRUDEOIL", "TOTPRODS"])

    def test_seasonal_levels_and_changes_use_the_same_basket(self):
        rows = []
        for i, c in enumerate(COUNTRY_CODES[:12]):
            # A repeating seasonal shape plus a per-year step: monthly changes are known exactly.
            values = {
                p: 1000.0 * (i + 1) + 10 * int(p[5:7]) + 100 * (int(p[:4]) - 2019)
                for p in month_range("2019-12", "2026-08")
            }
            rows.append(stock_row(c, values))
        out = intel_api.jodi_basket(rows, CFG, "crude", 5, None)
        self.assertEqual(out["years"], [2021, 2022, 2023, 2024, 2025])
        level = {r["label"]: r for r in out["level"]["rows"]}
        change = {r["label"]: r for r in out["change"]["rows"]}
        total = lambda y, m: (
            sum(1000.0 * (i + 1) for i in range(12)) / 1000
            + 12 * (10 * m + 100 * (y - 2019)) / 1000
        )
        self.assertAlmostEqual(level["Aug"]["current"], total(2026, 8))
        self.assertAlmostEqual(
            level["Aug"]["mean"], sum(total(y, 8) for y in range(2021, 2026)) / 5
        )
        self.assertAlmostEqual(level["Aug"]["min"], total(2021, 8))
        self.assertAlmostEqual(level["Aug"]["max"], total(2025, 8))
        self.assertIsNone(
            level["Sep"]["current"]
        )  # after the last observation: nothing projected
        self.assertEqual(level["Sep"]["n"], 5)
        # January changes cross the year boundary, so the basket starts the December before the first compared year.
        self.assertAlmostEqual(change["Jan"]["mean"], total(2021, 1) - total(2020, 12))
        self.assertAlmostEqual(change["Mar"]["current"], 12 * 10 / 1000)
        self.assertEqual(out["latest"]["period"], "2026-08")
        self.assertAlmostEqual(out["latest"]["change"], 12 * 10 / 1000)
        self.assertAlmostEqual(
            out["latest"]["deviation"], total(2026, 8) - level["Aug"]["mean"]
        )
        self.assertFalse(out["quantiles"])
        self.assertIn("not a world total", out["scope"])
        empty = intel_api.jodi_basket(basket_rows(3), CFG, "crude", 5, None)
        self.assertIsNone(empty["level"])
        with self.assertRaises(intel_api.ApiError):
            intel_api.jodi_basket(rows, CFG, "crude", 5, "2020-01")
