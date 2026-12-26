import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest

from backend.collectors.energy_institute.oil_trade import (
    parse_trade,
    parse_inter_area,
    parse_movements,
    check,
)
from backend.collectors.energy_institute.sync import sync, CLEAN, TRADE_CLEAN
from backend.collectors.energy_institute.validate import validate
from backend.collectors.energy_institute.workbook import parse, sheets
from tests.test_energy_institute import Session, annual_sheets, workbook, xlsx

URL = "https://www.energyinst.org/statistical-review/resources-and-data-downloads"

# Synthetic EI oil trade workbook: the three official sheet layouts (sections, footnoted labels, n/a gaps, stray cell
# below the source line, merged year blocks, Mt and kb/d sections, inter-area matrices with Total column and Total
# imports row) filled with invented values that satisfy the same reconciliation identities as the published tables.
# Every value is a multiple of 0.5, so sums are exact in binary floating point.
YEARS = list(range(1990, 2026))
DESTINATIONS = ["Canada", "Mexico", "US", "Europe", "Middle East", "China"]
ORIGINS = [
    "Canada",
    "Mexico",
    "US",
    "Europe",
    "Russia",
    "Saudi Arabia",
    "Rest of World",
]
TRADE_AREAS = [
    "Canada",
    "Mexico",
    "US",
    "Europe ",
    "Middle East",
    "China",
    "Russia",
    "Saudi Arabia",
    "Rest of World",
    "Total World",
]
IMPORTS = ["US", "Europe ", "China", "Japan", "Rest of World", "Total World"]
EXPORTS = ["Canada", "US", "Europe1", "Saudi Arabia", "Rest of World ", "Total World"]


def flow(product, origin, destination):
    o, d = ORIGINS.index(origin), DESTINATIONS.index(destination)
    if origin == destination or (origin, destination) == ("Canada", "Mexico"):
        return 0.0
    return 0.5 * (1 + (o * 5 + d * 3 + (7 if product == "product" else 0)) % 9)


def matrix(product):
    rows = {o: [flow(product, o, d) for d in DESTINATIONS] for o in ORIGINS}
    exports = {o: sum(v) for o, v in rows.items()}
    imports = {d: sum(rows[o][i] for o in ORIGINS) for i, d in enumerate(DESTINATIONS)}
    return rows, exports, imports, sum(imports.values())


def trade_value(area, year, product, flow_, unit):
    """Area-trade cell; the 2025 Mt cells repeat the inter-area totals they are reconciled against."""
    name = area.strip()
    if unit == "Mt" and year == 2025:
        _, exports, imports, total = matrix(product)
        if name == "Total World":
            return total
        if flow_ == "imports" and name in imports:
            return imports[name]
        if flow_ == "exports" and name in exports:
            return exports[name]
    a = TRADE_AREAS.index(area)
    scale = 20.0 if unit == "kb/d" else 1.0
    return (
        scale
        * 0.5
        * (
            2
            + (
                a * 3
                + (year - 2024) * 2
                + (1 if product == "product" else 0)
                + (4 if flow_ == "exports" else 0)
            )
            % 11
        )
    )


def movement(area, flow_, year):
    name = area.strip().rstrip("1")
    if year in (2024, 2025) and any(t.strip() == name for t in TRADE_AREAS):
        t = next(t for t in TRADE_AREAS if t.strip() == name)
        return trade_value(t, year, "crude", flow_, "kb/d") + trade_value(
            t, year, "product", flow_, "kb/d"
        )
    if name == "China" and year < 1993:
        return "n/a"
    rank = (IMPORTS if flow_ == "imports" else EXPORTS).index(area)
    return 500.0 + 250.0 * rank + 10.0 * (year - 1990)


def trade_workbook():
    header = {0: "Thousand barrels daily", **{1 + i: y for i, y in enumerate(YEARS)}}
    movements = [
        {0: "Oil: Trade movements", 5: "Contents"},
        {len(YEARS) + 2: "Growth rate per annum"},
        header,
        {0: "Imports"},
    ]
    movements += [
        {0: a, **{1 + i: movement(a, "imports", y) for i, y in enumerate(YEARS)}}
        for a in IMPORTS
    ]
    movements += [{0: "Exports"}]
    movements += [
        {0: a, **{1 + i: movement(a, "exports", y) for i, y in enumerate(YEARS)}}
        for a in EXPORTS
    ]
    movements += [
        {0: "Source: synthetic test workbook.", 22: 4321.5},
        {0: "Notes: synthetic test workbook; values are invented."},
        {
            0: "1 Synthetic footnote: the Europe area is defined differently before 1993."
        },
        {0: " n/a not available."},
    ]

    columns = [
        (year, product, flow_)
        for year in (2024, 2025)
        for flow_ in ("imports", "exports")
        for product in ("crude", "product")
    ]
    area_trade = [
        {0: "Oil trade in 2024 and 2025", 4: "Contents"},
        {2: 2024, 6: 2025},
        {1 + i: p.capitalize() for i, (_, p, _) in enumerate(columns)},
        {
            0: "Million tonnes",
            **{1 + i: f.capitalize() for i, (_, _, f) in enumerate(columns)},
        },
    ]
    area_trade += [
        {
            0: a,
            **{
                1 + i: trade_value(a, y, p, f, "Mt")
                for i, (y, p, f) in enumerate(columns)
            },
        }
        for a in TRADE_AREAS
    ]
    area_trade += [{}, {0: "Thousand barrels daily"}]
    area_trade += [
        {
            0: a,
            **{
                1 + i: trade_value(a, y, p, f, "kb/d")
                for i, (y, p, f) in enumerate(columns)
            },
        }
        for a in TRADE_AREAS
    ]
    area_trade += [
        {},
        {0: "Source: synthetic test workbook."},
        {0: "Notes: synthetic notes; biofuels are not included."},
        {0: "Crude includes condensates."},
    ]

    inter = [{0: "Oil: Inter-area movements 2024", 7: "Contents"}, {3: "To"}]
    for product in ("crude", "product"):
        rows, exports, imports, total = matrix(product)
        inter += [
            {
                0: f"{product.capitalize()} (million tonnes)",
                **(
                    {1 + i: d for i, d in enumerate(DESTINATIONS)}
                    if product == "crude"
                    else {}
                ),
                **({len(DESTINATIONS) + 1: "Total"} if product == "crude" else {}),
            },
            {0: "From"},
        ]
        inter += [
            {
                0: o,
                **{1 + i: v for i, v in enumerate(rows[o])},
                len(DESTINATIONS) + 1: exports[o],
            }
            for o in ORIGINS
        ]
        inter += [
            {
                0: "Total imports",
                **{1 + i: imports[d] for i, d in enumerate(DESTINATIONS)},
                len(DESTINATIONS) + 1: total,
            },
            {},
        ]
    inter += [
        {0: "Source: synthetic test workbook."},
        {0: "Notes: synthetic notes; biofuels are not included."},
    ]

    contents = [
        {0: "2026 Energy Institute Statistical Review of World Energy"},
        {0: "Synthetic test workbook; values are invented."},
        {0: "Oil: Inter-area movements (for 2025)"},
    ]
    return xlsx(
        [
            ("Contents", contents),
            *annual_sheets(),
            ("Oil trade movements", movements),
            ("Oil - Trade movements in 24-25", area_trade),
            ("Oil - Inter-area movements", inter),
        ]
    )


def find(records, **wanted):
    rows = [r for r in records if all(r.get(k) == v for k, v in wanted.items())]
    if len(rows) != 1:
        raise AssertionError(f"{len(rows)} records for {wanted}")
    return rows[0]


class EnergyInstituteOilTradeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.content = trade_workbook()
        cls.data = parse_trade(cls.content, URL, edition=2026)
        cls.sheets = {
            name: rows
            for name, rows in sheets(cls.content, all_sheets=True)
            if name in ("Oil trade movements", "Oil - Inter-area movements")
        }

    def test_published_rows_match_the_workbook(self):
        r = self.data["records"]
        us = lambda year: find(
            r, dataset="movements", flow="imports", area="us", year=year
        )["value"]
        self.assertEqual(us(1990), 500.0)
        self.assertEqual(us(2025), movement("US", "imports", 2025))
        self.assertEqual(
            find(
                r, dataset="movements", flow="exports", area="saudi_arabia", year=1990
            )["value"],
            1250.0,
        )
        self.assertEqual(
            find(
                r,
                dataset="area_trade",
                flow="imports",
                area="canada",
                year=2024,
                product="crude_and_condensate",
                unit="Mt",
            )["value"],
            trade_value("Canada", 2024, "crude", "imports", "Mt"),
        )
        self.assertEqual(
            find(
                r,
                dataset="area_trade",
                flow="exports",
                area="us",
                year=2025,
                product="crude_and_condensate",
                unit="Mt",
            )["value"],
            matrix("crude")[1]["US"],
        )
        self.assertEqual(
            find(
                r,
                dataset="area_trade",
                flow="imports",
                area="china",
                year=2024,
                product="crude_and_condensate",
                unit="kb/d",
            )["value"],
            trade_value("China", 2024, "crude", "imports", "kb/d"),
        )
        self.assertEqual(
            find(
                r,
                dataset="inter_area",
                origin="canada",
                destination="us",
                product="crude_and_condensate",
            )["value"],
            flow("crude", "Canada", "US"),
        )
        self.assertEqual(
            find(
                r,
                dataset="inter_area",
                origin="russia",
                destination="china",
                product="crude_and_condensate",
            )["value"],
            flow("crude", "Russia", "China"),
        )
        self.assertEqual(
            find(
                r,
                dataset="inter_area",
                origin="us",
                destination="mexico",
                product="refined_products",
            )["value"],
            flow("product", "US", "Mexico"),
        )

    def test_definitions_units_periods_and_coverage(self):
        d = self.data["datasets"]
        self.assertEqual(
            (
                d["movements"]["first_year"],
                d["movements"]["last_year"],
                d["movements"]["unit"],
            ),
            (1990, 2025, "kb/d"),
        )
        self.assertEqual(d["area_trade"]["years"], [2024, 2025])
        self.assertEqual(d["area_trade"]["units"], ["Mt", "kb/d"])
        self.assertIn("Crude includes condensates.", d["area_trade"]["notes"])
        self.assertTrue(
            any("biofuels are not included" in n for n in d["area_trade"]["notes"])
        )
        # The sheet title says 2024; Contents says "for 2025" and the totals reconcile with 2025.
        self.assertEqual(d["inter_area"]["title"], "Oil: Inter-area movements 2024")
        self.assertEqual(d["inter_area"]["year"], 2025)
        self.assertIn("title_note", d["inter_area"])
        counts = {
            k: sum(1 for r in self.data["records"] if r["dataset"] == k) for k in d
        }
        self.assertEqual(
            counts,
            {
                "movements": 12 * len(YEARS),
                "area_trade": 2 * len(TRADE_AREAS) * 8,
                "inter_area": 2 * len(ORIGINS) * len(DESTINATIONS),
            },
        )
        inter = [r for r in self.data["records"] if r["dataset"] == "inter_area"]
        self.assertEqual(len({r["origin"] for r in inter}), len(ORIGINS))
        self.assertEqual(len({r["destination"] for r in inter}), len(DESTINATIONS))
        self.assertEqual(
            {r["product"] for r in inter}, {"crude_and_condensate", "refined_products"}
        )
        # 7 areas x 2 flows x 2 years of crude + product = movements, and the inter-area totals against the 2025 Mt table.
        self.assertGreater(self.data["reconciled_cells"], 40)
        check(json.dumps(self.data))

    def test_areas_stay_published_areas_never_inferred_countries(self):
        areas = self.data["areas"]
        self.assertEqual(
            areas["china"], {"label": "China", "kind": "country", "country": "CN"}
        )
        self.assertEqual(areas["europe"]["kind"], "region")
        self.assertNotIn("country", areas["middle_east"])
        self.assertEqual(areas["rest_of_world"]["kind"], "residual")
        # Only countries that are their own trade area carry an ISO code.
        self.assertEqual(
            {a["country"] for a in areas.values() if "country" in a},
            {"US", "CA", "MX", "CN", "JP", "RU", "SA"},
        )
        self.assertFalse(
            {"DE", "NG", "KR", "IR"} & {a.get("country") for a in areas.values()}
        )

    def test_gaps_footnotes_and_excluded_intra_area_cells(self):
        r = self.data["records"]
        china = find(r, dataset="movements", flow="imports", area="china", year=1992)
        self.assertIsNone(china["value"])
        self.assertEqual(china["raw_value"], "n/a")
        self.assertIsNotNone(
            find(r, dataset="movements", flow="imports", area="china", year=1993)[
                "value"
            ]
        )
        europe = find(r, dataset="movements", flow="exports", area="europe", year=2000)
        self.assertEqual(europe["source_label"], "Europe1")
        self.assertTrue(
            europe["footnote"].startswith("Synthetic footnote: the Europe area")
        )
        same = find(
            r,
            dataset="inter_area",
            origin="us",
            destination="us",
            product="crude_and_condensate",
        )
        self.assertIsNone(same["value"])
        self.assertEqual(same["raw_value"], 0.0)
        self.assertTrue(same["intra_area_excluded"])
        # A published zero between different areas stays zero.
        self.assertEqual(
            find(
                r,
                dataset="inter_area",
                origin="canada",
                destination="mexico",
                product="crude_and_condensate",
            )["value"],
            0.0,
        )

    def test_stray_cell_below_source_note_is_not_data(self):
        rows = self.sheets["Oil trade movements"]
        source = next(
            i for i, row in enumerate(rows) if str(row.get(0, "")).startswith("Source")
        )
        self.assertTrue(
            any(isinstance(v, float) for c, v in rows[source].items() if c > 0)
        )
        meta, records = parse_movements("Oil trade movements", rows)
        self.assertEqual(len(records), 12 * len(YEARS))

    def test_inconsistent_or_unknown_rows_are_rejected(self):
        rows = copy.deepcopy(self.sheets["Oil - Inter-area movements"])
        rows[4][3] += 1  # Canada -> US crude no longer adds to its published Total
        with self.assertRaisesRegex(ValueError, "does not add"):
            parse_inter_area("Oil - Inter-area movements", rows, 2025)
        with self.assertRaisesRegex(ValueError, "Contents does not state"):
            parse_inter_area(
                "Oil - Inter-area movements",
                self.sheets["Oil - Inter-area movements"],
                None,
            )
        rows = copy.deepcopy(self.sheets["Oil trade movements"])
        rows[6][0] = "Atlantis"
        with self.assertRaisesRegex(ValueError, "Unmapped EI oil trade area"):
            parse_movements("Oil trade movements", rows)
        with self.assertRaisesRegex(ValueError, "undeclared area"):
            check(
                dict(self.data, records=[dict(self.data["records"][0], area="germany")])
            )

    def test_country_catalog_is_unchanged_and_trade_published_beside_it(self):
        annual = parse(self.content, URL)
        self.assertFalse(
            any(
                "trade" in s.lower() or "movement" in s.lower()
                for s in annual["imported_sheets"]
            )
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            local = root / "download.xlsx"
            local.write_bytes(self.content)
            now = datetime(2026, 10, 30, tzinfo=timezone.utc)
            state = sync(root, workbook=local, session=Session([]), now=now)
            self.assertTrue(validate(root))
            trade = json.loads((root / TRADE_CLEAN).read_text())
            self.assertEqual(
                (trade["edition"], trade["raw_sha256"]), (2026, state["raw_sha256"])
            )
            self.assertEqual(
                len(json.loads((root / CLEAN).read_text())["series"]),
                len(annual["series"]),
            )
            (root / TRADE_CLEAN).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "oil trade snapshot checksum"):
                validate(root)
            sync(
                root, session=Session([]), now=now
            )  # cache repair from the stored workbook, no network
            self.assertTrue(validate(root))
            # A later workbook without the trade sheets must not leave the earlier edition's trade behind.
            local.write_bytes(workbook(value=12))
            state = sync(root, session=Session([]), now=now)
            self.assertIsNone(state["trade_sha256"])
            self.assertFalse((root / TRADE_CLEAN).exists())
            self.assertTrue(validate(root))


if __name__ == "__main__":
    unittest.main()
