import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timezone

from backend.collectors.world_bank.sync import fetch_pages, normalize, sync
from backend.collectors.world_bank.adapter import load
from backend.markets.energy.store import Store
from backend.markets.energy.units import convert
from backend.markets.energy.registry import SOURCE_PIPELINES
from tests import energy_published as published


class Response:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


def row(value, year="2020", code="USA"):
    return {
        "countryiso3code": code,
        "indicator": {"id": "SP.POP.TOTL"},
        "date": year,
        "value": value,
    }


class WorldBankTests(unittest.TestCase):
    def test_pagination_and_errors(self):
        def request(url, params):
            return Response(
                [{"page": params["page"], "pages": 2, "total": 2}, [params["page"]]]
            )

        self.assertEqual(fetch_pages("country", request=request), [1, 2])
        for body in (
            [{"message": [{"id": "120"}]}],
            [{"page": 1, "pages": 1, "total": 2}, [1]],
            [{"page": 1, "pages": 0, "total": 0}, None],
        ):
            with self.assertRaises(ValueError):
                fetch_pages("country", request=lambda *a, **k: Response(body))

    def test_mapping_nulls_duplicates_and_finite(self):
        points = normalize(
            [row(3), row(None, "2021"), row(999, code="WLD")],
            "SP.POP.TOTL",
            {"USA": "US"},
        )
        self.assertEqual(len(points), 2)
        archived = {**row(5), "countryiso3code": "", "country": {"id": "USA"}}
        self.assertEqual(
            normalize([archived], "SP.POP.TOTL", {"USA": "US"})["US", "2020"]["value"],
            5,
        )
        self.assertIsNone(points["US", "2021"]["value"])
        for values in ([row(1), row(2)], [row(float("nan"))], [row(True)]):
            with self.assertRaises(ValueError):
                normalize(values, "SP.POP.TOTL", {"USA": "US"})
        with self.assertRaises(ValueError):
            convert(1, "USD", "constant 2015 USD")

    def test_backfill_incremental_revisions_failure_and_store(self):
        year = datetime.now(timezone.utc).year
        calls, fail, values = [], False, [row(1, "1960"), row(10, str(year - 1))]

        def pages(path, params=None, request=None):
            calls.append((path, params))
            if path == "country":
                return [
                    {"id": "USA", "region": {"id": "NAC"}},
                    {"id": "WLD", "region": {"id": "NA"}},
                ]
            if path.startswith("indicator/"):
                return [
                    {
                        "id": "SP.POP.TOTL",
                        "name": "Population, total",
                        "sourceNote": "Population",
                        "sourceOrganization": "WB",
                    }
                ]
            if fail:
                raise ValueError("outage")
            return values

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.world_bank.sync.fetch_pages", side_effect=pages),
            patch(
                "backend.collectors.world_bank.sync.INDICATORS",
                {"SP.POP.TOTL": ("Population", "people", "population")},
            ),
        ):
            root = Path(tmp)
            self.assertEqual(sync(root), [])
            path = root / "data/clean/world_bank/SP.POP.TOTL.json"
            first = path.read_bytes()
            self.assertEqual(calls[-1][1]["date"], f"1960:{year}")
            state_path = root / "state/world_bank.json"
            state = json.loads(state_path.read_text())
            state["indicators"]["SP.POP.TOTL"]["checked_at"] = (
                f"{year - 1}-01-01T00:00:00+00:00"
            )
            state_path.write_text(json.dumps(state))
            values = [row(None, str(year - 1)), row(20, str(year))]
            self.assertEqual(sync(root), [])
            self.assertEqual(calls[-1][1]["date"], f"{year - 5}:{year}")
            points = json.loads(path.read_text())["series"][0]["points"]
            self.assertEqual(points[0]["value"], 1)
            self.assertIsNone(points[1]["value"])
            store = Store(root)
            self.assertTrue(store.ingest("World Bank", "SP.POP.TOTL", load, path))
            self.assertTrue(store.ingest("World Bank", "SP.POP.TOTL", load, path))
            self.assertEqual(
                store.db.execute(
                    "SELECT COUNT(*) FROM observation_revisions"
                ).fetchone()[0],
                3,
            )
            store.close()
            # A weekly cache hit needs a matching checksum; tampering forces a full repair.
            calls.clear()
            self.assertEqual(sync(root), [])
            self.assertEqual(calls, [])  # country metadata is cached indirectly too
            path.write_text("{}")
            values = [row(1, "1960"), row(20, str(year))]
            self.assertEqual(sync(root), [])
            self.assertEqual(calls[-1][1]["date"], f"1960:{year}")
            before = path.read_bytes()
            fail = True
            self.assertEqual(sync(root, full=True), ["SP.POP.TOTL"])
            self.assertEqual(path.read_bytes(), before)
            self.assertNotEqual(first, before)

    def test_existing_aggregate_indicator_backfills_once_and_retains_omitted_periods(
        self,
    ):
        indicator = "NY.GDP.MKTP.KD.ZG"
        year = datetime.now(timezone.utc).year
        periods = []
        values = [
            {**row(2, "1999", "EMU"), "indicator": {"id": indicator}},
            {**row(4, str(year - 1)), "indicator": {"id": indicator}},
        ]

        def pages(path, params=None, request=None):
            if path == "country":
                return [{"id": "USA", "region": {"id": "NAC"}}]
            if path.startswith("indicator/"):
                return [
                    {
                        "id": indicator,
                        "name": "GDP growth",
                        "sourceNote": "",
                        "sourceOrganization": "World Bank",
                    }
                ]
            periods.append(params["date"])
            return values

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("backend.collectors.world_bank.sync.fetch_pages", side_effect=pages),
        ):
            root = Path(tmp)
            self.assertEqual(sync(root, indicator_ids=[indicator]), [])
            path = root / "data/clean/world_bank" / f"{indicator}.json"
            state_path = root / "state/world_bank.json"
            state = json.loads(state_path.read_text())
            del state["indicators"][indicator]["aggregate_codes"]
            state_path.write_text(json.dumps(state))
            self.assertEqual(sync(root, indicator_ids=[indicator]), [])
            self.assertEqual(periods, [f"1960:{year}", f"1960:{year}"])
            snapshot = path.read_bytes()
            state = json.loads(state_path.read_text())
            state["indicators"][indicator]["checked_at"] = "2000-01-01T00:00:00+00:00"
            state_path.write_text(json.dumps(state))
            values.pop(0)
            self.assertEqual(sync(root, indicator_ids=[indicator]), [])
            self.assertEqual(periods[-1], f"{year - 5}:{year}")
            self.assertEqual(path.read_bytes(), snapshot)

    def test_cached_snapshot_validation(self):
        data = {
            "schema_version": 1,
            "source": "World Bank",
            "indicator": "NY.GDP.MKTP.KD",
            "metadata": {
                "id": "NY.GDP.MKTP.KD",
                "name": "GDP (constant 2015 US$)",
                "sourceNote": "GDP",
                "sourceOrganization": "WB",
            },
            "series": [
                {"country": "US", "points": [{"period": "2020-01-01", "value": 1}]}
            ],
        }
        self.assertEqual(len(list(load(json.dumps(data)))), 1)
        for mutate in (
            lambda d: d["metadata"].update(name="GDP (constant 2020 US$)"),
            lambda d: d["series"][0]["points"].append(
                {"period": "2020-01-01", "value": 2}
            ),
            lambda d: d["series"][0].update(country="USA"),
            lambda d: d["series"][0]["points"][0].update(value=True),
            lambda d: d["series"][0]["points"][0].update(period="2020-02-01"),
        ):
            changed = json.loads(json.dumps(data))
            mutate(changed)
            with self.assertRaises(ValueError):
                list(load(json.dumps(changed)))

    def test_country_outage_records_only_due_indicators(self):
        from backend.common.common import utc_now
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/world_bank/SP.POP.TOTL.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            state_path = root / "state/world_bank.json"
            state_path.parent.mkdir()
            state = {
                "indicators": {
                    "SP.POP.TOTL": {
                        "checked_at": utc_now(),
                        "status": "ok",
                        "full_refresh_year": datetime.now(timezone.utc).year,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                }
            }
            state_path.write_text(json.dumps(state))
            with patch(
                "backend.collectors.world_bank.sync.fetch_pages",
                side_effect=ValueError("country endpoint unavailable"),
            ):
                failures = sync(root, indicator_ids=["SP.POP.TOTL", "SP.URB.TOTL"])
            self.assertEqual(failures, ["SP.URB.TOTL"])
            after = json.loads(state_path.read_text())["indicators"]
            self.assertEqual(after["SP.POP.TOTL"]["status"], "ok")
            self.assertEqual(after["SP.URB.TOTL"]["status"], "error")
            self.assertIn(
                "country endpoint unavailable", after["SP.URB.TOTL"]["detail"]
            )

    def test_indicator_failure_does_not_block_healthy_publication(self):
        from backend.markets.energy.adapters import Dataset
        from backend.markets.energy.sync import sync as energy_sync
        from backend.common.common import utc_now

        codes = ["SP.POP.TOTL", "SP.URB.TOTL"]

        def snapshot(code, value):
            return {
                "schema_version": 1,
                "source": "World Bank",
                "indicator": code,
                "metadata": {
                    "id": code,
                    "name": "Population",
                    "sourceNote": "Population",
                    "sourceOrganization": "WB",
                },
                "series": [
                    {
                        "country": "US",
                        "points": [{"period": "2020-01-01", "value": value}],
                    }
                ],
            }

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root)
            snapshots = []
            for code in codes:
                path = root / f"data/clean/world_bank/{code}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(snapshot(code, 1)))
                self.assertTrue(store.ingest("World Bank", code, load, path))
                path.write_text(json.dumps(snapshot(code, 2)))
                snapshots.append(
                    Dataset("World Bank", code, str(path.relative_to(root)), load)
                )
            store.close()
            state = root / "state/world_bank.json"
            state.parent.mkdir(exist_ok=True)
            state.write_text(
                json.dumps(
                    {
                        "indicators": {
                            codes[0]: {"status": "ok", "checked_at": utc_now()},
                            codes[1]: {"status": "error"},
                        }
                    }
                )
            )
            failure = [("World Bank", "world_bank/sync.py", 1)]
            with (
                patch("backend.markets.energy.sync.run_sources", return_value=failure),
                patch("backend.markets.energy.sync.SOURCE_PIPELINES", ()),
                patch("backend.markets.energy.sync.datasets", return_value=snapshots),
            ):
                self.assertTrue(energy_sync(root))
            catalog = published.catalog(root)
            by_code = {s["source_series_id"]: s for s in catalog["series"]}

            def value(code):
                return published.history(root, by_code[code])["points"][0]["value"]

            self.assertEqual(value(codes[0]), 2)
            self.assertEqual(value(codes[1]), 1)
            self.assertEqual(by_code[codes[1]]["sync_status"], "error")

    def test_pipeline_registration(self):
        self.assertTrue(
            any(
                p.source == "World Bank" and p.collect == "world_bank/sync.py"
                for p in SOURCE_PIPELINES
            )
        )


def test_macro_aggregates_remain_provider_series_with_no_country():
    indicator = "NY.GDP.MKTP.KD.ZG"
    rows = [
        {**row(2, code="EMU"), "indicator": {"id": indicator}},
        {**row(4, code="USA"), "indicator": {"id": indicator}},
        {**row(5, code="OED"), "indicator": {"id": indicator}},
    ]
    values = normalize(rows, indicator, {"USA": "US"})
    assert set(values) == {("EMU", "2020"), ("US", "2020")}
    snapshot = {
        "schema_version": 1,
        "source": "World Bank",
        "indicator": indicator,
        "metadata": {
            "id": indicator,
            "name": "GDP growth",
            "sourceNote": "Official aggregate",
            "sourceOrganization": "World Bank",
        },
        "series": [
            {"country": code, "points": [point]} for (code, _), point in values.items()
        ],
    }
    (euro_area, points), (us, _) = list(load(json.dumps(snapshot)))
    assert euro_area.country is None and euro_area.region == "Euro area"
    assert us.country == "US"
    assert euro_area.source_series_id == us.source_series_id == indicator
    assert points[0].period == "2020-01-01" and points[0].original_unit == "%"


if __name__ == "__main__":
    unittest.main()
