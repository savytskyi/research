"""One canonical source per duplicated data path."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from backend.common.common import ROOT
from backend.storage.path_io import atomic_write_bytes, read_data_bytes
from backend.common import volatility
from backend.markets.pricing import spot_prices
from tests import energy_published as published

EIA_ROWS = "period,series,series-description,value,units\n"


def write_spot(root, name, rows, series=None):
    dataset, series_id, _ = spot_prices.CANONICAL_SPOT[name]
    path = Path(root) / "data/clean/eia" / f"{dataset}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(
        path,
        (
            EIA_ROWS
            + "".join(f"{d},{series or series_id},spot,{v},$/BBL\n" for d, v in rows)
        ).encode(),
    )
    return path


class SpotPriceTests(unittest.TestCase):
    def test_fred_spot_duplicates_are_frozen_and_point_to_eia(self):
        fred = json.loads((ROOT / "config/fred_series.json").read_text())
        pricing = json.loads((ROOT / "config/pricing_series.json").read_text())
        for name, (
            dataset,
            series_id,
            superseded,
        ) in spot_prices.CANONICAL_SPOT.items():
            self.assertIs(fred[name]["collect"], False)
            self.assertEqual(fred[name]["series_id"], superseded)
            self.assertEqual(fred[name]["superseded_by"], f"eia:{dataset}")
            self.assertEqual(pricing[dataset]["series_id"], series_id)
        for name, cfg in fred.items():
            if name in spot_prices.CANONICAL_SPOT or not cfg.get("publisher"):
                continue
            self.assertIs(cfg["collect"], False)
            self.assertEqual(cfg["superseded_by"], f"us_macro:{cfg['series_id']}")
        from backend.markets.macro_market.publisher_series import BINDINGS

        expected = {
            row["fred_id"]: f"sdmx:{dataset}:{key}"
            for dataset, entries in BINDINGS.items()
            for key, row in entries.items()
        }
        self.assertEqual(
            {
                cfg["series_id"]: cfg["superseded_by"]
                for name, cfg in fred.items()
                if cfg.get("collect") is False
                and not cfg.get("publisher")
                and name not in spot_prices.CANONICAL_SPOT
            },
            expected,
        )

    def test_canonical_loader_reads_eia_and_rejects_other_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(spot_prices.spot_values(tmp, "wti_daily"), {})
            self.assertIsNone(spot_prices.spot_series(tmp, "wti_daily"))
            write_spot(tmp, "wti_daily", [("2026-01-02", 60.5), ("2026-01-05", "")])
            self.assertEqual(
                spot_prices.spot_values(tmp, "wti_daily"),
                {"2026-01-02": 60.5, "2026-01-05": None},
            )
            self.assertEqual(
                spot_prices.spot_series(tmp, "wti_daily").index[0].isoformat()[:10],
                "2026-01-02",
            )
            write_spot(tmp, "brent_daily", [("2026-01-02", 61)], series="RWTC")
            with self.assertRaisesRegex(ValueError, "Unexpected EIA series"):
                spot_prices.spot_values(tmp, "brent_daily")

    def test_health_comes_from_pricing_collection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(spot_prices.spot_health(root, "wti_daily"), {})
            (root / "state").mkdir()
            path = root / "state/pricing_health.json"
            path.write_text(
                json.dumps(
                    {
                        "status": "ok",
                        "lastCollection": {
                            "finishedAt": "T",
                            "failures": [
                                {"series": "pricing_brent_spot", "error": "outage"}
                            ],
                        },
                    }
                )
            )
            self.assertEqual(spot_prices.spot_health(root, "wti_daily")["status"], "ok")
            self.assertEqual(
                spot_prices.spot_health(root, "brent_daily"),
                dict(status="error", checked_at="T", detail="outage"),
            )
            path.write_text(json.dumps({"status": "running", "startedAt": "S"}))
            self.assertEqual(
                spot_prices.spot_health(root, "wti_daily")["status"], "running"
            )

    def test_energy_catalog_uses_eia_spot_instead_of_frozen_fred(self):
        from backend.markets.energy.adapters import datasets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/fred_series.json").write_text(
                (ROOT / "config/fred_series.json").read_text()
            )
            found = {(d.source, d.name): d for d in datasets(root)}
            self.assertNotIn(("FRED", "wti_daily"), found)
            self.assertNotIn(("FRED", "brent_daily"), found)
            self.assertNotIn(("FRED", "ovx_daily"), found)
            wti = found[("EIA", "pricing_wti_spot")]
            self.assertEqual(wti.path, "data/clean/eia/pricing_wti_spot.csv")
            body = read_data_bytes(
                write_spot(root, "wti_daily", [("2026-01-02", 60.5)])
            )
            ((series, points),) = list(wti.loader(body))
            self.assertEqual(
                (series.source, series.source_series_id, series.unit, series.frequency),
                ("EIA", "RWTC", "USD/bbl", "daily"),
            )
            self.assertEqual(points[0].value, 60.5)
            with self.assertRaises(ValueError):
                list(found[("EIA", "pricing_brent_spot")].loader(body))

    def test_monthly_model_table_reads_canonical_spot(self):
        source = (
            ROOT / "backend/analytics/pipeline/build_monthly_model_table.py"
        ).read_text()
        self.assertIn(
            'spot_monthly(completeness, "brent_daily", "brent_usd_bbl")', source
        )
        self.assertIn('spot_monthly(completeness, "wti_daily", "wti_usd_bbl")', source)
        self.assertNotIn('fred_monthly("brent_daily"', source)


class FrozenFredConsumerTests(unittest.TestCase):
    """Downstream jobs neither refetch nor republish the frozen FRED spot copies."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config/fred_series.json").write_text(
            (ROOT / "config/fred_series.json").read_text()
        )

    def store_with(self, *names):
        from backend.markets.energy.adapters import macro_csv
        from backend.markets.energy.store import Store

        store = Store(self.root)
        self.addCleanup(store.close)
        config = json.loads((self.root / "config/fred_series.json").read_text())
        for name in names:
            path = self.root / f"data/clean/fred/{name}.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(
                path,
                (
                    f"observation_date,{config[name]['series_id']}\n2026-01-02,60\n"
                ).encode(),
            )
            store.ingest(
                "FRED",
                name,
                lambda content, cfg=config[name]: macro_csv(content, cfg, "FRED", {}),
                path,
            )
        return store

    def test_energy_catalog_does_not_publish_frozen_fred_history(self):
        from backend.markets.energy.publish import publish

        store = self.store_with("wti_daily", "ovx_daily")
        with redirect_stdout(io.StringIO()):
            publish(store)
        ids = {s["source_series_id"] for s in published.catalog(self.root)["series"]}
        self.assertIn("OVXCLS", ids)
        self.assertNotIn("DCOILWTICO", ids)
        # History is retained in the store.
        self.assertEqual(
            store.db.execute(
                "SELECT COUNT(*) FROM series WHERE source_series_id='DCOILWTICO'"
            ).fetchone()[0],
            1,
        )

    def test_spot_normalization_ignores_sibling_pricing_failures(self):
        from backend.markets.energy import sync as energy_sync
        from backend.markets.energy.adapters import Dataset, eia_spot_loader

        write_spot(self.root, "wti_daily", [("2026-01-02", 60.5)])
        dataset = Dataset(
            "EIA",
            "pricing_wti_spot",
            "data/clean/eia/pricing_wti_spot.csv",
            eia_spot_loader("wti_daily"),
            ("pricing/sync.py",),
        )
        health = self.root / "state/pricing_health.json"
        health.parent.mkdir(parents=True, exist_ok=True)

        def run(failures):
            health.write_text(
                json.dumps(
                    {
                        "status": "partial",
                        "lastCollection": {"finishedAt": "T", "failures": failures},
                    }
                )
            )
            with (
                patch.object(energy_sync, "datasets", return_value=[dataset]),
                patch.object(energy_sync, "publish"),
                redirect_stdout(io.StringIO()),
            ):
                energy_sync.sync(
                    self.root,
                    failed_steps=("pricing/sync.py",),
                    normalize_only=True,
                    only_sources=["EIA"],
                )
            from backend.markets.energy.store import Store

            store = Store(self.root)
            try:
                return store.db.execute(
                    "SELECT status FROM sync_runs WHERE dataset='pricing_wti_spot' ORDER BY id DESC LIMIT 1"
                ).fetchone()[0]
            finally:
                store.close()

        # An IBKR contract-source failure must not block the canonical spot series ...
        self.assertEqual(run([{"series": "contracts:ibkr", "error": "closed"}]), "ok")
        # ... but its own collection failure does.
        self.assertNotEqual(
            run([{"series": "pricing_wti_spot", "error": "outage"}]), "ok"
        )


class VolatilityCategoryTests(unittest.TestCase):
    def test_contract_dashboard_tags_benchmarks_and_realized_volatility(self):
        from backend.markets.pricing.contracts import INDICATORS, prepare_dashboard
        from tests.test_contract_prices import NOW, configure

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            entries = {v["id"]: v for v in prepare_dashboard(root, NOW)["volatility"]}
        for indicator in INDICATORS:
            self.assertEqual(
                entries[indicator]["category"], volatility.EXTERNAL_BENCHMARK
            )
        self.assertEqual(entries["OVX"]["canonical"], volatility.CANONICAL_OVX)
        self.assertTrue(
            all(
                v["category"] == volatility.REALIZED
                for k, v in entries.items()
                if k.endswith("_RV20")
            )
        )

    def test_steo_bands_are_forecast_uncertainty(self):
        from backend.collectors.steo.market import parse_market
        from tests.synthetic_documents import steo_market

        bands = parse_market(steo_market("wti_probabilities"), "wti_probabilities")
        self.assertEqual(bands["volatility_category"], volatility.FORECAST_UNCERTAINTY)
        self.assertNotIn(
            "volatility_category", parse_market(steo_market("wti_market"), "wti_market")
        )

    def test_assessment_keeps_cl_iv_and_ovx_in_separate_categories(self):
        from datetime import date
        from backend.analytics.assessment.market_state import volatility_dimension

        rows = {
            r["id"]: r
            for r in volatility_dimension(None, [], date(2026, 10, 14))["evidence"]
        }
        self.assertEqual(
            rows["volatility/iv_percentile"]["volatility_category"],
            volatility.MARKET_OPTIONS_IV,
        )
        self.assertEqual(
            rows["volatility/ovx"]["volatility_category"], volatility.EXTERNAL_BENCHMARK
        )

    def test_frontend_mirrors_categories(self):
        text = (ROOT / "frontend/src/lib/optionsVolatility.ts").read_text()
        for category in volatility.CATEGORIES:
            self.assertIn(f"{category}:", text)


if __name__ == "__main__":
    unittest.main()
