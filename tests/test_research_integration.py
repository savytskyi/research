import unittest
from unittest.mock import patch
from pathlib import Path
import json

from backend.markets.energy.adapters import cot_loader, macro_csv
from backend.markets.energy.sync_report import report, watermark
from backend.markets.energy.store import Store
import tempfile


class ResearchIntegrationTests(unittest.TestCase):
    def test_existing_market_history_has_explicit_nonphysical_scopes(self):
        root = Path(__file__).resolve().parents[1]
        f = list(
            macro_csv(
                b"observation_date,DCOILWTICO\n2025-01-01,0\n2025-01-02,.\n",
                json.loads((root / "config/fred_series.json").read_text())["wti_daily"],
                "FRED",
                {},
            )
        )
        self.assertIsNone(f[0][0].country)
        self.assertEqual(f[0][1][0].value, 0)
        self.assertIsNone(f[0][1][1].value)
        columns = [
            "open_interest",
            "producer_merchant_long",
            "producer_merchant_short",
            "swap_dealer_long",
            "swap_dealer_short",
            "managed_money_long",
            "managed_money_short",
            "producer_merchant_net",
            "swap_dealer_net",
            "managed_money_net",
        ]
        body = (
            "observation_date,"
            + ",".join(columns)
            + "\n2025-01-07,"
            + ",".join(["1"] * len(columns))
            + "\n"
        ).encode()
        result = list(cot_loader("cl_nymex")(body))
        self.assertEqual(len(result), 10)
        self.assertTrue(
            all(s.unit == "contracts" and s.country is None for s, p in result)
        )

    def test_timeout_does_not_escape_independent_step(self):
        import subprocess
        from backend.orchestration.runner import TierRun
        from backend.orchestration.tiers import ALL, Step

        run = TierRun(ALL)
        with (
            patch("subprocess.run", side_effect=subprocess.TimeoutExpired("test", 1)),
            patch("builtins.print"),
        ):
            self.assertEqual(run.run(Step("test", 1)), 124)
        self.assertEqual(run.failures(), [("test", 124)])
        self.assertEqual(run.records["test"].status, "timeout")

    def test_report_counts_only_current_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            before = watermark(tmp)
            store.record_failure("Example", "test", "outage")
            rows = report(tmp, before)
            self.assertEqual(rows[0]["failures"], 1)
            self.assertEqual(rows[0]["inserted"], 0)
            self.assertEqual(report(tmp, watermark(tmp)), [])
            store.close()

    def test_positioning_holiday_dates_are_retained_with_warning(self):
        from backend.markets.energy.models import Series, Observation

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "input.csv"
            path.write_text("fixture")
            store = Store(root)
            definition = Series(
                "CFTC",
                "cl_nymex/open_interest",
                None,
                "oil",
                "crude",
                "open_interest",
                "weekly",
                "contracts",
                "Open interest",
                region="Global",
                scope="market:cl_nymex:open_interest",
            )
            loader = lambda _: [
                (
                    definition,
                    [
                        Observation(d, 1, 1, "contracts", {})
                        for d in ("2006-06-27", "2006-07-03", "2006-07-11")
                    ],
                )
            ]
            self.assertTrue(store.ingest("CFTC", "test", loader, path))
            self.assertEqual(
                store.db.execute("select count(*) from observations").fetchone()[0], 3
            )
            self.assertEqual(
                store.db.execute(
                    "select count(*) from validation_warnings where code='irregular_report_date'"
                ).fetchone()[0],
                2,
            )
            store.close()

    def test_china_trade_keeps_monthly_mass_and_missing_values(self):
        from backend.markets.energy.adapters import china_loader

        result = list(
            china_loader("china_crude_oil_imports", "GACC")(
                b"period,value,units,country\n2025-01-01,1000,metric_tonnes,CN\n2025-02-01,,metric_tonnes,CN\n"
            )
        )
        self.assertEqual(result[0][0].frequency, "monthly")
        self.assertEqual(result[0][0].unit, "kt")
        self.assertEqual(result[0][1][0].value, 1)
        self.assertIsNone(result[0][1][1].value)

    def test_percentile_requires_five_year_span_and_coverage(self):
        from backend.markets.energy.analytics import percentile_5y

        points = [
            {"date": f"{year}-{month:02}-01", "value": 10}
            for year in range(2020, 2026)
            for month in range(1, 13)
        ]
        self.assertEqual(percentile_5y(points, "monthly"), 50)
        self.assertIsNone(percentile_5y(points[-40:], "monthly"))
        self.assertIsNone(percentile_5y(points, "annual"))
