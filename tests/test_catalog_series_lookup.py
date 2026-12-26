"""Energy-catalog series lookups used by Market Structure, Inventory Intelligence and Supply & Demand (offline).

The production catalog holds ~250k series (mostly UN Comtrade) with no index on (source, source_series_id) or
(source, metric, ...). Filtering `series` directly scanned every row (~30 s per lookup; the Market Structure overview
took 10m41s against a 120 s server timeout). The lookups now go through dataset_series' primary key (source, ...).
These tests pin identical results to the old SQL, including row order (the first matching series in insertion order).
The catalog now lives in fundamentals.duckdb: the SQLite query-plan check (no full scan of series) has no DuckDB
equivalent (a columnar filter of series is cheap there); the readers' observation lookups go through single-column
series_id indexes instead (energy.store.current_rows).
"""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.energy.units import convert
from backend.analytics.inventory_intel.data import Catalog as InventoryCatalog
from backend.analytics.supply_demand.data import Catalog as SupplyDemandCatalog

# The queries in use before the change, kept as the reference result.
OLD_INVENTORY = """SELECT s.id, s.frequency, s.unit, s.definition, ds.dataset FROM series s
    LEFT JOIN dataset_series ds ON ds.series_id=s.id WHERE s.source=? AND s.source_series_id=? ORDER BY s.rowid"""
OLD_JODI = "SELECT id, country, unit FROM series WHERE source='JODI' AND source_series_id=? ORDER BY rowid"
OLD_SUPPLY_DEMAND = """SELECT id, source_series_id, country, region, product, metric, unit FROM series
    WHERE source=? AND metric=? AND frequency=? AND product IN ({marks}) ORDER BY rowid"""


class NoEvents:
    def released_at(self, period):
        return None


class CatalogLookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        store = Store(cls.root)
        n = 0

        def ingest(source, dataset, definitions):
            nonlocal n
            n += 1
            path = cls.root / f"data/clean/{dataset}-{n}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(n))

            def loader(content):
                for series, values in definitions:
                    yield (
                        series,
                        [
                            Observation(
                                period=p,
                                value=convert(v, series.unit, series.unit).value,
                                original_value=v,
                                original_unit=series.unit,
                                conversion={},
                            )
                            for p, v in values
                        ],
                    )

            assert store.ingest(source, dataset, loader, path)

        def s(
            source,
            sid,
            *,
            product="crude",
            metric="stocks",
            frequency="weekly",
            country="US",
            scope="national",
            unit="kb",
        ):
            return Series(
                source=source,
                source_series_id=sid,
                country=country,
                commodity="oil",
                product=product,
                metric=metric,
                frequency=frequency,
                unit=unit,
                title=f"{source} {sid} {scope}",
                scope=scope,
            )

        weekly = [("2026-10-02", 100.0), ("2026-10-09", 101.5), ("2026-10-16", 99.0)]
        monthly = [("2026-07", 10.0), ("2026-08", 11.0)]
        # Bulk of another source first, carrying the same source_series_id as an EIA series: the source filter must hold.
        ingest(
            "UN Comtrade",
            "comtrade_bulk",
            [
                (
                    s(
                        "UN Comtrade",
                        f"C{i}",
                        metric="imports",
                        frequency="monthly",
                        unit="kb/d",
                    ),
                    monthly,
                )
                for i in range(40)
            ]
            + [
                (
                    s(
                        "UN Comtrade",
                        "WCESTUS1",
                        metric="imports",
                        frequency="monthly",
                        unit="kb/d",
                    ),
                    monthly,
                )
            ],
        )
        ingest(
            "EIA",
            "eia_a",
            [
                (s("EIA", "WCESTUS1", scope="commercial_excluding_spr"), weekly),
                (s("EIA", "WCRFPUS2", metric="production", unit="kb/d"), weekly),
            ],
        )
        # A second EIA series sharing a source_series_id (different identity) in a later dataset: the first by rowid wins.
        ingest("EIA", "eia_b", [(s("EIA", "WCESTUS1", scope="strategic"), weekly[:2])])
        ingest(
            "JODI",
            "jodi",
            [
                (
                    s(
                        "JODI",
                        "CRUDEOIL/CLOSTLV/KBBL",
                        country=c,
                        frequency="monthly",
                        unit="kb",
                    ),
                    monthly,
                )
                for c in ("DE", "FR", "JP")
            ]
            + [
                (
                    s(
                        "JODI",
                        "CRUDEOIL/PRODREFOBS/KBD",
                        country="DE",
                        metric="production",
                        frequency="monthly",
                        unit="kb/d",
                    ),
                    monthly,
                ),
                (
                    s(
                        "JODI",
                        "CRUDEOIL/EXPORTS/KBD",
                        country="NO",
                        metric="exports",
                        frequency="monthly",
                        unit="kb/d",
                    ),
                    monthly,
                ),
            ],
        )
        ingest(
            "EIA International",
            "eia_intl",
            [
                (
                    s(
                        "EIA International",
                        f"{c}-{p}",
                        country=c,
                        product=p,
                        metric="production",
                        frequency="monthly",
                        unit="kb/d",
                    ),
                    monthly,
                )
                for c in ("SA", "IQ")
                for p in ("total_liquids", "crude_and_condensate", "ngl")
            ],
        )
        store.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root)

    def reference(self, sql, params):
        """The old query's result (SQLite returned rows in rowid order: made explicit with ORDER BY rowid)."""
        return Store(self.root).db.execute(sql, params).fetchall()

    def watched(self, catalog):
        self.addCleanup(catalog.close)
        return catalog

    def test_inventory_series_matches_old_lookup(self):
        catalog = self.watched(InventoryCatalog(self.root))
        for sid in ("WCESTUS1", "WCRFPUS2", "MISSING"):
            old = next(iter(self.reference(OLD_INVENTORY, ("EIA", sid))), None)
            data = catalog.series("EIA", sid, NoEvents())
            if old is None:
                self.assertIsNone(data)
                continue
            self.assertEqual(
                (data.catalog_id, data.dataset, data.unit, data.frequency),
                (old["id"], old["dataset"], old["unit"], old["frequency"]),
            )
        commercial = catalog.series("EIA", "WCESTUS1", NoEvents())
        self.assertEqual(
            json.loads(
                self.reference(
                    "SELECT definition FROM series WHERE id=?", (commercial.catalog_id,)
                )[0][0]
            )["scope"],
            "commercial_excluding_spr",
        )
        self.assertEqual(
            [(p.period, p.value) for p in commercial.points],
            [("2026-10-02", 100.0), ("2026-10-09", 101.5), ("2026-10-16", 99.0)],
        )

    def test_jodi_stocks_matches_old_lookup(self):
        catalog = self.watched(InventoryCatalog(self.root))
        rows = catalog.jodi_stocks(["CRUDEOIL", "NONE"])
        old = [
            (r["id"], r["country"], r["unit"])
            for r in self.reference(OLD_JODI, ("CRUDEOIL/CLOSTLV/KBBL",))
        ]
        self.assertEqual(
            [(r["country"], r["unit"]) for r in rows], [(c, u) for _, c, u in old]
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["observations"][0][:2], ("2026-07", 10.0))

    def test_supply_demand_series_matches_old_lookup(self):
        catalog = self.watched(SupplyDemandCatalog(self.root))
        for source, metric, products in (
            (
                "EIA International",
                "production",
                ("total_liquids", "crude_and_condensate"),
            ),
            ("JODI", "production", ("crude",)),
            ("JODI", "exports", ("crude",)),
            ("JODI", "imports", ("crude",)),
        ):
            old = [
                dict(r)
                for r in self.reference(
                    OLD_SUPPLY_DEMAND.format(marks=",".join("?" * len(products))),
                    (source, metric, "monthly", *products),
                )
            ]
            self.assertEqual(
                catalog.series(source, metric=metric, products=products), old
            )
        self.assertEqual(
            len(
                catalog.series(
                    "EIA International",
                    metric="production",
                    products=("total_liquids", "crude_and_condensate"),
                )
            ),
            4,
        )


if __name__ == "__main__":
    unittest.main()
