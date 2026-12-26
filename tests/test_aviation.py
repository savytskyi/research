"""Flight-count definitions, licensing, ingestion and incremental failure safety."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.collectors.aviation.bts import DAILY, MONTHLY, INDICATORS, load
from backend.collectors.aviation.sync import fetch_rows, sync
from backend.collectors.aviation.validate import validate
from backend.markets.energy.adapters import jodi_loader
from backend.markets.energy.registry import SOURCE_PIPELINES
from backend.markets.energy.store import Store
from backend.markets.energy.sync import _read_collection_evidence
from backend.markets.energy.units import convert
from backend.collectors.eurostat.adapter import load as eurostat_load
from backend.collectors.world_bank.adapter import load as wb_load
from backend.collectors.world_bank.sync import normalize


def snapshot(dataset, rows):
    return json.dumps(
        {
            "schema_version": 1,
            "dataset": dataset,
            "source_metadata": {"licenseId": "USGOV_WORKS"},
            "retrieved_at": "2026-10-08T00:00:00+00:00",
            "rows": rows,
        }
    )


def daily_rows(day="2019-01-01", value=10):
    return [
        {"date": day + "T00:00:00.000", "indicator": indicator, "current": str(value)}
        for indicator in INDICATORS
    ]


def eurostat_content(**changes):
    axes = {
        "freq": ["M"],
        "unit": ["FLIGHT"],
        "tra_meas": ["CAF_PAS_DEP"],
        "tra_cov": ["TOTAL"],
        "schedule": ["TOTAL"],
        "geo": ["EL"],
        "time": ["2024-01", "2024-02", "2024-03"],
    }
    axes.update(changes)
    return json.dumps(
        {
            "dataset": "avia_paoc",
            "geo": "EL",
            "payload": {
                "class": "dataset",
                "version": "2.0",
                "id": list(axes),
                "size": [len(a) for a in axes.values()],
                "dimension": {
                    k: {"category": {"index": {v: i for i, v in enumerate(values)}}}
                    for k, values in axes.items()
                },
                "value": {"0": 10, "2": 30},
                "status": {"1": ":"},
            },
        }
    )


class AviationTests(unittest.TestCase):
    def test_cached_normalization_preserves_failed_bts_collection(self):
        from backend.markets.energy.sync import sync as energy_sync
        from backend.markets.energy.adapters import Dataset

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "state/aviation_bts.json").write_text(
                json.dumps({"files": {DAILY: {"status": "error"}}})
            )
            dataset = Dataset("BTS", DAILY, "cached.json", load)
            with (
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
                patch("backend.markets.energy.sync.Store") as store_cls,
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
            ):
                self.assertTrue(
                    energy_sync(root, normalize_only=True, only_sources={"BTS"})
                )
                store_cls.return_value.ingest.assert_not_called()
                store_cls.return_value.record_failure.assert_called_once()

    def test_prepared_aviation_view_includes_separate_fuel_comparisons(self):
        from backend.markets.energy.prepared import page_matches as matches

        base = dict(
            metric="flights",
            commodity="economy",
            product="aviation",
            source="BTS",
            frequency="daily",
        )
        self.assertTrue(matches(base, "aviation"))
        fuel = dict(
            base,
            metric="consumption",
            commodity="oil",
            product="jet_kerosene",
            source="JODI",
            frequency="monthly",
        )
        self.assertTrue(matches(fuel, "aviation"))
        self.assertTrue(matches(dict(fuel, frequency="annual"), "aviation"))
        self.assertFalse(matches(dict(fuel, metric="production"), "aviation"))
        self.assertFalse(matches(dict(fuel, product="gasoline"), "aviation"))

    def test_sync_rejects_history_loss_even_when_latest_date_is_unchanged(self):
        rows = (
            daily_rows("2019-01-01")
            + daily_rows("2022-09-20")
            + daily_rows("2022-09-21")
        )
        revision = 1

        def request(url, params=None):
            if "/api/views/" in url:
                return {
                    "id": DAILY,
                    "licenseId": "USGOV_WORKS",
                    "rowsUpdatedAt": revision,
                }
            if params.get("$select") == "count(*) as n":
                return [{"n": str(len(rows))}]
            return rows

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.aviation.sync.DATASETS", (DAILY,)),
        ):
            root = Path(tmp)
            self.assertFalse(sync(root, request=request))
            path = root / f"data/clean/aviation/{DAILY}.json"
            original = path.read_bytes()
            # One daily category disappears at the latest date; the other still exists.
            revision = 2
            rows = daily_rows("2022-09-20") + daily_rows("2022-09-21")[:1]
            self.assertTrue(sync(root, request=request))
            self.assertEqual(path.read_bytes(), original)
            # A full audit must also reject loss of the archive's oldest rows.
            rows = daily_rows("2022-09-20") + daily_rows("2022-09-21")
            self.assertTrue(sync(root, full=True, request=request))
            self.assertEqual(path.read_bytes(), original)

    def test_counts_not_fuel_and_domestic_international_not_double_counted(self):
        batches = list(load(snapshot(DAILY, daily_rows())))
        self.assertEqual(len(batches), 2)
        self.assertEqual({s.unit for s, _ in batches}, {"departures"})
        monthly = list(
            load(
                snapshot(
                    MONTHLY,
                    [
                        {
                            "date": "2024-01-01",
                            "domestic_departures": "100",
                            "outbound_international": "20",
                            "departures": "150",
                            "inbound_international": "30",
                        }
                    ],
                )
            )
        )
        self.assertEqual(
            next(
                obs[0].value
                for s, obs in monthly
                if s.source_series_id.endswith("/us_origin")
            ),
            120,
        )
        with self.assertRaises(ValueError):
            convert(100, "departures", "kb/d")
        for bad in (True, -1, "NaN", "inf", 1.5):
            rows = daily_rows()
            rows[0]["current"] = bad
            with self.assertRaises(ValueError):
                list(load(snapshot(DAILY, rows)))
        rows = daily_rows()
        rows[0]["current"] = None
        self.assertIsNone(list(load(snapshot(DAILY, rows)))[0][1][0].value)

    def test_reject_wrong_licence_passengers_duplicate_and_bad_date(self):
        body = json.loads(snapshot(DAILY, daily_rows()))
        bad = json.loads(json.dumps(body))
        bad["source_metadata"]["licenseId"] = "restricted"
        with self.assertRaises(ValueError):
            list(load(json.dumps(bad)))
        for rows in (
            daily_rows() * 2,
            daily_rows("2019-02-30"),
            daily_rows()[:1],
            [
                {
                    "date": "2020-01-01",
                    "indicator": "Person Throughput at All Airports",
                    "current": "999",
                }
            ],
        ):
            with self.assertRaises(ValueError):
                list(load(snapshot(DAILY, rows)))

    def test_eurostat_departures_validate_and_ingest_with_missing_month(self):
        content = eurostat_content()
        s, points = list(eurostat_load(content))[0]
        self.assertEqual(
            (s.country, s.frequency, s.unit), ("GR", "monthly", "departures")
        )
        self.assertEqual([p.value for p in points], [10, None, 30])
        for changes in (
            {"unit": ["PAS"]},
            {"tra_meas": ["CAF_PAS_ARR"]},
            {"schedule": ["SCHED"]},
            {"freq": ["A"]},
        ):
            with self.assertRaises(ValueError):
                list(eurostat_load(eurostat_content(**changes)))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "input.json"
            path.write_text(content)
            store = Store(root)
            self.assertTrue(
                store.ingest("Eurostat", "avia_paoc_EL", eurostat_load, path)
            )
            self.assertTrue(
                store.ingest("Eurostat", "avia_paoc_EL", eurostat_load, path)
            )
            self.assertEqual(
                store.db.execute(
                    "SELECT COUNT(*) FROM observation_revisions"
                ).fetchone()[0],
                3,
            )
            store.close()

    def test_global_is_provider_aggregate_and_annual(self):
        row = {
            "countryiso3code": "WLD",
            "indicator": {"id": "IS.AIR.DPRT"},
            "date": "2023",
            "value": 123.5,
        }
        self.assertIn(("WLD", "2023"), normalize([row], "IS.AIR.DPRT", {}))
        data = {
            "schema_version": 1,
            "source": "World Bank",
            "indicator": "IS.AIR.DPRT",
            "metadata": {
                "id": "IS.AIR.DPRT",
                "sourceNote": "Registered carrier departures",
                "sourceOrganization": "ICAO",
            },
            "series": [
                {"country": "WLD", "points": [{"period": "2023-01-01", "value": 123.5}]}
            ],
        }
        definition, _ = list(wb_load(json.dumps(data)))[0]
        self.assertEqual(
            (definition.country, definition.region, definition.frequency),
            (None, "World", "annual"),
        )
        self.assertEqual(definition.metadata["licence"], "CC BY 4.0")

    def test_jodi_jet_excludes_other_kerosene_and_total_products(self):
        header = "ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,REF_AREA,TIME_PERIOD,OBS_VALUE\n"
        loader = jodi_loader("jet_kerosene_demand_kbd")
        definition, points = list(
            loader((header + "JETKERO,TOTDEMO,KBD,US,2024-01,100\n").encode())
        )[0]
        self.assertEqual(
            (definition.product, definition.metric, definition.unit),
            ("jet_kerosene", "consumption", "kb/d"),
        )
        self.assertEqual(points[0].value, 100)
        for product in ("KEROSENE", "TOTPRODS"):
            with self.assertRaises(ValueError):
                list(
                    loader(
                        (header + f"{product},TOTDEMO,KBD,US,2024-01,100\n").encode()
                    )
                )

    def test_sync_backfill_incremental_license_failure_and_checksum(self):
        calls, revision = [], 1
        rows = daily_rows("2019-01-01") + daily_rows("2022-09-21")
        bad_licence = False

        def request(url, params=None):
            calls.append((url, params))
            if "/api/views/" in url:
                return {
                    "id": DAILY,
                    "licenseId": "restricted" if bad_licence else "USGOV_WORKS",
                    "rowsUpdatedAt": revision,
                }
            if params.get("$select") == "count(*) as n":
                return [{"n": str(len(rows))}]
            return rows[params["$offset"] : params["$offset"] + params["$limit"]]

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.aviation.sync.DATASETS", (DAILY,)),
        ):
            root = Path(tmp)
            self.assertFalse(sync(root, request=request))
            path = root / f"data/clean/aviation/{DAILY}.json"
            first = path.read_bytes()
            calls.clear()
            self.assertFalse(sync(root, request=request))
            self.assertEqual(path.read_bytes(), first)
            self.assertEqual(len(calls), 1)  # metadata-only check for unchanged data
            state_path = root / "state/aviation_bts.json"
            state = json.loads(state_path.read_text())
            state["files"][DAILY].update(
                last_sync="2026-12-08T14:54:18+00:00", detail="an old failure"
            )
            state_path.write_text(json.dumps(state))
            self.assertFalse(sync(root, request=request))
            checked = json.loads(state_path.read_text())["files"][DAILY]
            self.assertNotIn("detail", checked)
            evidence = _read_collection_evidence(root, Store(root), {"BTS"}, set(), [])
            self.assertEqual(
                evidence.upstream[("BTS", DAILY)], checked["last_checked_at"]
            )
            revision = 2
            rows = daily_rows("2022-09-21", 20) + daily_rows("2022-09-22", 30)
            self.assertFalse(sync(root, request=request))
            body = json.loads(path.read_text())
            self.assertEqual(len(body["rows"]), 6)
            self.assertTrue(
                any(
                    "date >=" in (params or {}).get("$where", "") for _, params in calls
                )
            )
            store = Store(root)
            self.assertTrue(store.ingest("BTS", DAILY, load, path))
            self.assertTrue(store.ingest("BTS", DAILY, load, path))
            self.assertEqual(
                store.db.execute(
                    "SELECT COUNT(*) FROM observation_revisions"
                ).fetchone()[0],
                6,
            )
            store.close()
            before = path.read_bytes()
            bad_licence = True
            self.assertTrue(sync(root, request=request))
            self.assertEqual(path.read_bytes(), before)
            bad_licence = False
            path.write_text("{}")
            calls.clear()
            rows = daily_rows("2019-01-01") + daily_rows("2022-09-22")
            self.assertFalse(sync(root, request=request))
            self.assertFalse(
                any(
                    "date >=" in (params or {}).get("$where", "") for _, params in calls
                )
            )
            with patch("backend.collectors.aviation.validate.DATASETS", (DAILY,)):
                validate(root)

    def test_pagination_completeness_and_failure_retains_snapshot(self):
        rows = daily_rows() + daily_rows("2019-01-02")

        def request(url, params):
            if params.get("$select") == "count(*) as n":
                return [{"n": "4"}]
            return rows[params["$offset"] : params["$offset"] + params["$limit"]]

        self.assertEqual(len(fetch_rows(DAILY, None, request, page_size=2)), 4)
        with self.assertRaises(ValueError):
            fetch_rows(
                DAILY,
                None,
                lambda url, params: (
                    [{"n": "4"}] if params.get("$select") == "count(*) as n" else []
                ),
                page_size=2,
            )
        self.assertTrue(
            any(
                p.source == "BTS" and p.collect == "aviation/sync.py"
                for p in SOURCE_PIPELINES
            )
        )


if __name__ == "__main__":
    unittest.main()
