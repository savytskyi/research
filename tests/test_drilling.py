import unittest
import tempfile
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from pathlib import Path
from backend.markets.energy.adapters import rigs_loader, datasets
from backend.orchestration.tiers import TIERS
from tests import energy_published as published


class DrillingTests(unittest.TestCase):
    def test_existing_output_becomes_three_attributed_series(self):
        content = b"observation_date,total_rigs,oil_rigs,gas_rigs,component_residual_rigs\n2025-01-03,110,70,30,10\n"
        result = list(rigs_loader(content))
        self.assertEqual([points[0].value for _, points in result], [70, 30, 110])
        self.assertTrue(
            all(s.country == "US" and s.metric == "rig_count" for s, _ in result)
        )
        self.assertTrue(
            all(
                "historical observations via AOGR" in s.metadata["attribution"]
                for s, _ in result
            )
        )
        self.assertEqual(
            result[0][1][0].metadata["native"]["component_residual_rigs"], "10"
        )

    def test_bad_counts_fail(self):
        with self.assertRaises(ValueError):
            list(
                rigs_loader(
                    b"observation_date,total_rigs,oil_rigs,gas_rigs\n2025-01-03,10,-1,2\n"
                )
            )

    def test_bridge_uses_same_series_without_a_scheduled_collector(self):
        root = Path(__file__).resolve().parents[1]
        rigs = [d for d in datasets(root) if d.source == "BakerHughes"]
        self.assertEqual(len(rigs), 1)
        collector = "rigs/50_baker_hughes_north_america.py"
        self.assertEqual(rigs[0].dependencies, ())
        scheduled = [step.script for tier in TIERS.values() for step in tier.collection]
        self.assertNotIn(collector, scheduled)

    def test_publication_is_idempotent_and_bad_refresh_retains_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "rigs.csv"
            path.write_text(
                "observation_date,total_rigs,oil_rigs,gas_rigs\n2025-01-03,110,70,30\n"
            )
            store = Store(root)
            try:
                for _ in range(2):
                    self.assertTrue(
                        store.ingest(
                            "BakerHughes", "us_rig_count_weekly", rigs_loader, path
                        )
                    )
                self.assertEqual(
                    store.db.execute(
                        "SELECT count(*) FROM observation_revisions"
                    ).fetchone()[0],
                    3,
                )
                self.assertEqual(len(publish(store)["series"]), 3)
                path.write_text(
                    "observation_date,total_rigs,oil_rigs,gas_rigs\n2025-01-03,110,-1,30\n"
                )
                self.assertFalse(
                    store.ingest(
                        "BakerHughes", "us_rig_count_weekly", rigs_loader, path
                    )
                )
                catalog = publish(store)
                self.assertEqual(len(catalog["series"]), 3)
                self.assertTrue(
                    all(s["sync_status"] == "error" for s in catalog["series"])
                )
            finally:
                store.close()

    def test_holiday_report_dates_are_preserved_with_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "rigs.csv"
            path.write_text(
                "observation_date,total_rigs,oil_rigs,gas_rigs\n2011-11-18,110,70,30\n2011-11-23,111,71,30\n"
            )
            store = Store(root)
            try:
                self.assertTrue(
                    store.ingest(
                        "BakerHughes", "us_rig_count_weekly", rigs_loader, path
                    )
                )
                dates = {
                    r[0] for r in store.db.execute("SELECT period FROM observations")
                }
                self.assertEqual(dates, {"2011-11-18", "2011-11-23"})
                self.assertEqual(
                    store.db.execute(
                        "SELECT count(*) FROM validation_warnings WHERE code='irregular_report_date'"
                    ).fetchone()[0],
                    3,
                )
            finally:
                store.close()

    def test_empty_snapshot_retains_catalog_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "rigs.csv"
            header = "observation_date,total_rigs,oil_rigs,gas_rigs\n"
            path.write_text(header + "2025-01-03,110,70,30\n")
            store = Store(root)
            try:
                self.assertTrue(
                    store.ingest(
                        "BakerHughes", "us_rig_count_weekly", rigs_loader, path
                    )
                )
                path.write_text(header)
                self.assertFalse(
                    store.ingest(
                        "BakerHughes", "us_rig_count_weekly", rigs_loader, path
                    )
                )
                self.assertEqual(
                    store.db.execute("SELECT count(*) FROM observations").fetchone()[0],
                    3,
                )
                self.assertEqual(len(publish(store)["series"]), 3)
            finally:
                store.close()


class MonthlyCoverageTests(unittest.TestCase):
    def points(self, dates, values=None):
        return [
            dict(date=d, value=(values[i] if values else 10))
            for i, d in enumerate(dates)
        ]

    def test_partial_matches_leading_weeks_instead_of_full_previous_month(self):
        from backend.markets.energy.drilling import weekly_months, monthly_change

        points = self.points(
            [
                "2025-01-03",
                "2025-01-10",
                "2025-01-17",
                "2025-01-24",
                "2025-01-31",
                "2025-02-07",
                "2025-02-14",
            ],
            [10, 20, 100, 100, 100, 20, 30],
        )
        months = weekly_months(points, today="2025-02-15")
        self.assertEqual([p["status"] for p in months], ["complete", "partial"])
        self.assertEqual(
            monthly_change(months),
            dict(change=10, basis="matched leading reporting weeks", reports=2),
        )
        self.assertEqual(months[-1]["expected"], 4)

    def test_holiday_report_uses_same_week_slot_and_retains_actual_date(self):
        from backend.markets.energy.drilling import weekly_months

        months = weekly_months(
            self.points(["2025-11-07", "2025-11-14", "2025-11-21", "2025-11-26"]),
            today="2025-12-01",
        )
        self.assertEqual(months[0]["status"], "complete")
        self.assertEqual(months[0]["reporting_dates"][-1], "2025-11-26")
        self.assertEqual(months[0]["reporting_slots"][-1], "2025-11-28")
        self.assertEqual(
            weekly_months(self.points(["2025-12-31"]), today="2026-02-01")[0]["date"],
            "2026-01-01",
        )

    def test_missing_null_empty_duplicate_and_unfinished_month(self):
        from backend.markets.energy.drilling import weekly_months, monthly_change

        self.assertEqual(weekly_months([]), [])
        points = self.points(
            ["2025-01-03", "2025-01-10", "2025-01-17", "2025-01-24", "2025-01-31"],
            [0, 10, None, 10, 10],
        )
        month = weekly_months(points, today="2025-02-01")[0]
        self.assertEqual(
            (month["value"], month["reported"], month["status"]), (7.5, 4, "partial")
        )
        self.assertIsNone(
            monthly_change(
                weekly_months(points + self.points(["2025-02-07"]), today="2025-02-08")
            )
        )
        ambiguous = weekly_months(self.points(["2025-11-26", "2025-11-28"]))[0]
        self.assertEqual(ambiguous["ambiguous_slots"], ["2025-11-28"])
        self.assertIsNone(ambiguous["value"])
        complete_reports = self.points(
            ["2025-11-07", "2025-11-14", "2025-11-21", "2025-11-26"]
        )
        self.assertEqual(
            weekly_months(complete_reports, today="2025-11-29")[0]["status"], "partial"
        )

    def test_full_month_means_use_all_reports_even_for_four_vs_five_weeks(self):
        from backend.markets.energy.drilling import weekly_months, monthly_change

        points = self.points(
            [
                "2025-01-03",
                "2025-01-10",
                "2025-01-17",
                "2025-01-24",
                "2025-01-31",
                "2025-02-07",
                "2025-02-14",
                "2025-02-21",
                "2025-02-28",
            ],
            [10, 20, 30, 40, 50, 20, 30, 40, 50],
        )
        self.assertEqual(
            monthly_change(weekly_months(points, today="2025-03-01")),
            dict(change=5, basis="complete months", reports=None),
        )

    def test_canonical_price_alias_stays_at_adapter_boundary(self):
        from backend.markets.energy.models import Series
        from backend.markets.energy.units import convert

        self.assertEqual(convert(75, "USD/barrel", "USD/bbl").value, 75)
        with self.assertRaisesRegex(ValueError, "canonical"):
            Series(
                "test",
                "price",
                "US",
                "oil",
                "crude",
                "price",
                "daily",
                "USD/barrel",
                "Test",
            )

    def test_publication_prepares_monthly_coverage_during_sync_publication(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "rigs.csv"
            path.write_text(
                "observation_date,total_rigs,oil_rigs,gas_rigs\n"
                + "".join(
                    f"{day},110,70,30\n"
                    for day in ["2025-11-07", "2025-11-14", "2025-11-21", "2025-11-26"]
                )
            )
            store = Store(root)
            try:
                self.assertTrue(
                    store.ingest(
                        "BakerHughes", "us_rig_count_weekly", rigs_loader, path
                    )
                )
                with patch("backend.markets.energy.drilling.date") as clock:
                    from datetime import date

                    clock.today.return_value = date(2025, 12, 1)
                    clock.fromisoformat.side_effect = date.fromisoformat
                    catalog = publish(store)
                obj = published.history(root, catalog["series"][0])
                self.assertEqual(
                    obj["drilling_monthly"]["points"][0]["status"], "complete"
                )
                self.assertEqual(
                    obj["drilling_monthly"]["points"][0]["reporting_dates"][-1],
                    "2025-11-26",
                )
            finally:
                store.close()
