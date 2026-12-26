"""Regression tests for ranking identity, fetch evidence and atomic activation."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from backend.markets.energy.adapters import Dataset, datasets
from backend.markets.energy.analytics import summary
from backend.markets.energy.cot_health import fetch_health, record_fetch, run_fetch
from backend.markets.energy.models import Series, Observation
from backend.markets.energy.overview import _rank_points
from backend.markets.energy.publish import publish
from backend.markets.energy.store import Store
from backend.markets.energy.sync import sync
from backend.markets.energy.catalog import Catalog
from tests import energy_published as published


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "input.csv"
        self.path.write_text("fixture")
        self.store = Store(self.root)
        self.addCleanup(self.store.close)

    def definition(self, **changes):
        return Series(
            **dict(
                source="JODI",
                source_series_id="crude",
                country="US",
                commodity="oil",
                product="crude",
                metric="imports",
                frequency="monthly",
                unit="kb/d",
                title="Crude",
            )
            | changes
        )

    def ingest(self, definitions):
        self.assertTrue(
            self.store.ingest(
                "JODI",
                "fixture",
                lambda _: [
                    (s, [Observation(d, v, v, s.unit, {}) for d, v in points])
                    for s, points in definitions
                ],
                self.path,
            )
        )

    def view(self, generation=None):
        return Catalog(self.root).at(generation)

    def test_rankings_separate_metrics_units_frequency_product_scope_and_country(self):
        base = self.definition()
        definitions = [
            (
                replace(base, metric=metric, country=country),
                [("2025-01-01", value), ("2025-02-01", None)],
            )
            for country in ("US", "CN")
            for metric, value in [
                ("imports", 10),
                ("exports", 4),
                ("production", 20),
                ("consumption", 15),
            ]
        ]
        definitions += [
            (replace(base, unit="kt"), [("2025-01-01", 100)]),
            (replace(base, frequency="annual"), [("2025-01-01", 200)]),
            (replace(base, product="gasoline"), [("2025-01-01", 300)]),
            (replace(base, scope="commercial"), [("2025-01-01", 400)]),
            (replace(base, facility="terminal"), [("2025-01-01", 500)]),
            (replace(base, origin_country="CA"), [("2025-01-01", 600)]),
        ]
        self.ingest(definitions)
        publish(self.store)
        with self.view() as view:
            groups = view.overview_groups()
            cohorts = {g["key"]: view.overview_cohort(g["key"]) for g in groups}
        self.assertEqual(len(groups), 8)
        for group in groups:
            rows = cohorts[group["key"]]["series"]
            self.assertEqual(len(rows), len({r["meta"]["country"] for r in rows}))
            for row in rows:
                for field in (
                    "source",
                    "metric",
                    "commodity",
                    "product",
                    "unit",
                    "frequency",
                    "scope",
                ):
                    self.assertEqual(row["meta"][field], group[field])
        imports = next(
            g
            for g in groups
            if g["metric"] == "imports"
            and g["unit"] == "kb/d"
            and g["frequency"] == "monthly"
            and g["product"] == "crude"
            and g["scope"] == "national"
        )
        self.assertEqual(imports["count"], 2)
        self.assertEqual(
            [
                r["rank_points"]["2025-01-01"]["value"]
                for r in cohorts[imports["key"]]["series"]
            ],
            [10, 10],
        )

    def test_duplicate_country_definitions_fail_before_activation(self):
        base = self.definition()
        self.ingest([(base, [("2025-01-01", 10)])])
        old = publish(self.store)["generation"]
        self.ingest(
            [
                (base, [("2025-01-01", 10)]),
                (replace(base, source_series_id="another"), [("2025-01-01", 20)]),
            ]
        )
        with self.assertRaisesRegex(ValueError, "Duplicate country"):
            publish(self.store)
        self.assertEqual(Catalog(self.root).latest(), old)

    def test_interrupted_publication_keeps_old_catalog_and_every_old_reference(self):
        base = self.definition()
        self.ingest([(base, [("2025-01-01", 10)])])
        original = publish(self.store)
        self.ingest([(base, [("2025-01-01", 20)])])
        # Interrupt while deriving, after the derived rows are written, and inside the final transaction.
        for target in (
            "backend.markets.energy.generation.derive",
            "backend.markets.energy.generation.health_rows",
            "backend.markets.energy.generation._supersede",
        ):
            with (
                self.subTest(target=target),
                patch(target, side_effect=OSError("interrupted")),
            ):
                with self.assertRaises(OSError):
                    publish(self.store)
            self.assertEqual(Catalog(self.root).latest(), original["generation"])
            self.assertEqual(
                published.history(self.root, original["series"][0])["points"][0][
                    "value"
                ],
                10,
            )
            with self.view() as view:
                self.assertTrue(view.overview_groups())
                self.assertEqual(view.items()[0]["summary"]["latest_value"], 10)
        updated = publish(self.store)
        self.assertEqual(
            published.history(self.root, updated["series"][0])["points"][0]["value"], 20
        )
        self.assertEqual(
            published.history(self.root, original["series"][0])["points"][0]["value"],
            10,
        )
        self.assertFalse(
            (self.root / "data/energy/objects").exists()
            or (self.root / "data/energy/current.json").exists()
        )

    def test_failed_final_transaction_publishes_nothing_of_the_generation(self):
        from backend.markets.energy import generation

        base = self.definition()
        self.ingest([(base, [("2025-01-01", 10)])])
        original = publish(self.store)
        self.ingest(
            [
                (base, [("2025-01-01", 20)]),
                (replace(base, country="CN"), [("2025-01-01", 5)]),
            ]
        )
        row = [None, "catalog", "X", "ok", None, "{}"]
        with patch.object(
            generation,
            "health_rows",
            side_effect=lambda g, *a: [[g, *row[1:]], [g, *row[1:]]],
        ):
            with self.assertRaises(Exception):
                publish(self.store)  # duplicate key in the last statement
        self.assertEqual(Catalog(self.root).latest(), original["generation"])
        with self.store.db.read() as con:
            failed = con.execute(
                "SELECT generation FROM energy_publications WHERE status = 'failed'"
            ).fetchone()[0]
            self.assertEqual(
                con.execute(
                    "SELECT count(*) FROM energy_overview_groups WHERE generation = ?",
                    [failed],
                ).fetchone()[0],
                0,
            )  # rolled back with the final transaction
            self.assertEqual(
                con.execute(
                    "SELECT count(*) FROM energy_source_health WHERE generation = ?",
                    [failed],
                ).fetchone()[0],
                0,
            )

    def test_overview_yoy_matches_summary_on_leap_day_and_weekly_dates(self):
        points = [
            {"date": d, "value": v, "revision_id": i}
            for i, (d, v) in enumerate(
                [("2023-02-28", 10), ("2023-03-01", 20), ("2024-02-29", 30)]
            )
        ]
        self.assertIsNone(_rank_points(points, "daily")["2024-02-29"]["growth"])
        self.assertEqual(
            _rank_points(points, "daily")["2024-02-29"]["growth"],
            summary(points, "daily")["yoy_pct"],
        )
        for frequency in ("daily", "weekly"):
            p = points + [{"date": "2024-03-01", "value": 40, "revision_id": 5}]
            self.assertEqual(
                _rank_points(p, frequency)["2024-03-01"]["growth"],
                summary(p, frequency)["yoy_pct"],
            )

    def legacy_log(
        self,
        rows=(
            ("disaggregated_futures_only", "2025-01-01T00:00:00Z"),
            ("cl_nymex", "2025-02-01T00:00:00Z"),
        ),
    ):
        # The collector run log (system.sqlite run_log, formerly logs/sync_runs.csv).
        import backend.storage as storage

        with storage.for_root(self.root).write("system") as con:
            for dataset, at in rows:
                con.execute(
                    "INSERT INTO run_log (synced_at_utc, source, dataset, status, rows_before, rows_after, new_rows, "
                    "revised_rows, note) VALUES (?, 'CFTC', ?, 'ok', 0, 0, 0, 0, '')",
                    (at, dataset),
                )

    def test_fetch_failure_retains_timestamp_and_running_survives_interruption(self):
        self.legacy_log()
        self.assertEqual(
            fetch_health(self.root, "CFTC")["last_success_at"], "2025-01-01T00:00:00Z"
        )
        with self.assertRaisesRegex(RuntimeError, "offline"):
            run_fetch(
                self.root,
                "CFTC",
                lambda: (_ for _ in ()).throw(RuntimeError("offline")),
            )
        health = fetch_health(self.root, "CFTC")
        self.assertEqual(health["status"], "error")
        self.assertEqual(health["last_success_at"], "2025-01-01T00:00:00Z")
        record_fetch(self.root, "CFTC", "running")
        self.assertEqual(fetch_health(self.root, "CFTC")["status"], "running")
        with patch(
            "backend.markets.energy.cot_health.utc_now",
            return_value="2025-03-01T00:00:00Z",
        ):
            run_fetch(self.root, "CFTC", lambda: None)
        self.assertEqual(
            fetch_health(self.root, "CFTC")["last_success_at"], "2025-03-01T00:00:00Z"
        )

    def test_failed_fetch_cannot_be_hidden_by_cached_extraction_or_normalize_only(self):
        self.legacy_log()
        definition = Series(
            "CFTC",
            "cl_nymex/open_interest",
            None,
            "oil",
            "crude",
            "open_interest",
            "weekly",
            "contracts",
            "OI",
            region="Global",
            scope="market:cl_nymex:open_interest",
        )
        dataset = Dataset(
            "CFTC",
            "cl_nymex",
            "input.csv",
            lambda _: [
                (definition, [Observation("2025-01-07", 10, 10, "contracts", {})])
            ],
            ("cftc/40_sync_disaggregated.py", "cftc/41_cl_nymex.py"),
        )
        with (
            patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
            patch(
                "backend.markets.energy.sync.run_sources",
                autospec=True,
                side_effect=lambda _, sources=None: [],
            ),
            patch("builtins.print"),
        ):
            self.assertFalse(sync(self.root, only_sources={"CFTC"}))
            initial = published.catalog(self.root)["series"][0]
            self.assertTrue(
                sync(
                    self.root,
                    only_sources={"CFTC"},
                    failed_steps=["cftc/40_sync_disaggregated.py"],
                )
            )
            self.assertTrue(sync(self.root, only_sources={"CFTC"}, normalize_only=True))
            after = published.catalog(self.root)["series"][0]
            self.assertEqual(after["summary"], initial["summary"])
            self.assertEqual(after["last_success_at"], initial["last_success_at"])
            self.assertEqual(after["last_upstream_success_at"], "2025-01-01T00:00:00Z")
            self.assertEqual(after["upstream_fetch_status"], "error")
            self.assertEqual(after["sync_status"], "error")
            self.assertTrue(after["cached_fallback"])
            run_fetch(self.root, "CFTC", lambda: None)
            self.assertFalse(sync(self.root, only_sources={"CFTC"}))
            recovered = published.catalog(self.root)["series"][0]
            self.assertEqual(recovered["upstream_fetch_status"], "ok")
            self.assertEqual(recovered["normalization_status"], "ok")
            self.assertFalse(recovered["cached_fallback"])
        registered = next(d for d in datasets(self.root) if d.source == "CFTC")
        self.assertIn("cftc/40_sync_disaggregated.py", registered.dependencies)

    def test_fetch_success_is_distinct_from_normalization_failure(self):
        definition = Series(
            "CFTC",
            "cl_nymex/open_interest",
            None,
            "oil",
            "crude",
            "open_interest",
            "weekly",
            "contracts",
            "OI",
            region="Global",
            scope="market:cl_nymex:open_interest",
        )
        self.assertTrue(
            self.store.ingest(
                "CFTC",
                "cl_nymex",
                lambda _: [
                    (definition, [Observation("2025-01-07", 1, 1, "contracts", {})])
                ],
                self.path,
            )
        )
        with patch(
            "backend.markets.energy.cot_health.utc_now",
            return_value="2025-03-01T00:00:00Z",
        ):
            run_fetch(self.root, "CFTC", lambda: None)
        self.assertFalse(self.store.ingest("CFTC", "cl_nymex", lambda _: [], self.path))
        meta = publish(self.store)["series"][0]
        self.assertEqual(meta["normalization_status"], "error")
        self.assertEqual(meta["upstream_fetch_status"], "ok")
        self.assertEqual(meta["last_upstream_success_at"], "2025-03-01T00:00:00Z")
        self.assertEqual(meta["summary"]["latest_value"], 1)
        self.assertTrue(meta["cached_fallback"])

    def test_extraction_without_fetch_evidence_has_unknown_upstream_timestamp(self):
        self.legacy_log(rows=(("cl_nymex", "2025-02-01T00:00:00Z"),))
        self.assertIsNone(fetch_health(self.root, "CFTC")["last_success_at"])

    def test_trade_period_index_keeps_values_outside_two_point_tail(self):
        definition = Series(
            "UN Comtrade",
            "crude/imports/weight",
            "US",
            "oil",
            "crude",
            "imports",
            "monthly",
            "tonnes",
            "Imports",
            origin_country="CA",
            scope="bilateral",
        )
        points = [
            Observation(f"2025-0{month}-01", value, value, "tonnes", {})
            for month, value in [(1, 0), (2, None), (3, 30), (4, 40)]
        ]
        self.assertTrue(
            self.store.ingest(
                "UN Comtrade", "trade", lambda _: [(definition, points)], self.path
            )
        )
        publish(self.store)

        def check():
            with self.view() as view:
                self.assertEqual(
                    view.trade_points("US", "2025-01-01")[definition.id]["value"], 0
                )
                self.assertIsNone(
                    view.trade_points("US", "2025-02-01")[definition.id]["value"]
                )
                self.assertEqual(view.trade_countries(), ["US"])
                self.assertEqual(
                    [i["id"] for i in view.items(public=False)], [definition.id]
                )

        check()
        publish(
            self.store, sources={"FRED"}
        )  # a scoped publication of another source carries trade forward
        check()
