import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import pandas as pd
from backend.collectors.eia.international import (
    validate,
    sync_dataset,
    read_clean,
    country_map,
    PRIORITY,
)
from backend.collectors.eia.international_adapter import loader
from backend.collectors.eia.international_build import build
from backend.collectors.eia._sync import _fetch_all_pages
from storage_seed import seed_csv, seed_text
from backend.storage.path_io import data_digest, read_data_bytes, remove_data


def row(**changes):
    return dict(
        period="2025-01",
        productId="57",
        productName="Crude oil including lease condensate",
        activityId="1",
        countryRegionId="SAU",
        countryRegionName="Saudi Arabia",
        countryRegionTypeId="c",
        dataFlagId=None,
        dataFlagDescription=None,
        unit="TBPD",
        value="100",
        **changes,
    )


def changed(**changes):
    return {**row(), **changes}


def seal(root, path, status="ok"):
    state_path = root / "state/eia_international.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    state[path.stem] = {
        "status": status,
        "checked_at": "2026-10-13T10:00:00+00:00",
        "clean_sha256": data_digest(path),
    }
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state))


class InternationalTests(unittest.TestCase):
    def test_canonical_priority_identifiers_and_aggregate(self):
        self.assertEqual(
            [country_map()[c] for c in PRIORITY],
            [
                "SA",
                "RU",
                "IR",
                "IQ",
                "AE",
                "KW",
                "VE",
                "LY",
                "KZ",
                "BR",
                "CA",
                "NO",
                "NG",
                "GY",
                "CN",
                "US",
            ],
        )
        frame = validate(
            [changed(countryRegionId="WORL", countryRegionTypeId="r")], "monthly", "1"
        )
        frame["source_url"] = "https://api.eia.gov/v2/international/data/"
        series, points = next(
            loader("monthly", "1")(frame.to_csv(index=False).encode())
        )
        self.assertIsNone(series.country)
        self.assertEqual(series.region, "World")
        self.assertEqual(series.unit, "kb/d")
        self.assertEqual(series.product, "crude_and_condensate")
        self.assertEqual(points[0].original_unit, "TBPD")
        self.assertEqual(points[0].value, 100)
        self.assertIsNone(points[0].metadata["release_date"])

    def test_schema_dimensions_flags_and_nulls(self):
        for r in [
            changed(unit="MBBL"),
            changed(productId="58", activityId="2"),
            changed(countryRegionId="SUN"),
            changed(countryRegionTypeId="r"),
            changed(period="2025-13"),
            changed(value="oops"),
            changed(value="inf"),
            changed(value="-1"),
            changed(dataFlagId="99"),
            changed(dataFlagId="11"),
        ]:
            with self.assertRaises(ValueError):
                validate([r], "monthly", "1")
        with self.assertRaises(ValueError):
            validate([row(), row()], "monthly", "1")
        d = validate([changed(value="--", dataFlagId="11")], "monthly", "1")
        self.assertTrue(pd.isna(d.value.iloc[0]))
        self.assertEqual(
            validate([changed(value="0", dataFlagId="5")], "monthly", "1").value.iloc[
                0
            ],
            0,
        )
        self.assertEqual(
            validate(
                [changed(value="10", dataFlagId="10")], "monthly", "1"
            ).dataFlagId.iloc[0],
            "10",
        )
        self.assertEqual(
            validate(
                [
                    changed(
                        productId="53",
                        productName="Total petroleum and other liquids",
                        value="-.073",
                    )
                ],
                "monthly",
                "1",
            ).value.iloc[0],
            -0.073,
        )
        for value, flag in [("w", "6"), ("ie", "4"), ("NA", "1")]:
            self.assertTrue(
                pd.isna(
                    validate(
                        [changed(value=value, dataFlagId=flag)], "monthly", "1"
                    ).value.iloc[0]
                )
            )

    def fetch(self, rows):
        def response(url, params, *args):
            allowed = params["facets[countryRegionId][]"]
            values = [r for r in rows if r["countryRegionId"] in allowed]
            return None, {"response": {"data": values, "total": str(len(values))}}

        return response

    def test_withdrawn_region_keeps_history_only_when_the_catalog_confirms_it(self):
        region = dict(
            countryRegionId="AFRC",
            countryRegionName="Africa",
            countryRegionTypeId="r",
            countryRegionTypeName="Region",
        )
        module = "backend.collectors.eia.international."
        country = changed(period="2025-01")

        def run(root, rows, listed):
            catalog = Mock()
            catalog.json.return_value = {
                "response": {"facets": [{"id": code} for code in listed]}
            }
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(module + "_fetch_all_pages", side_effect=self.fetch(rows)),
                patch(module + "_get_page", return_value=catalog),
                patch(module + "append_run_log"),
            ):
                return sync_dataset(root, "monthly", "1")

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            run(root, [country, changed(period="2025-01", **region)], [])
            path = root / "data/clean/eia_international/monthly_production.csv"
            revised = changed(period="2025-01", value="110")
            code = country["countryRegionId"]
            for listed in (["WORL", code, "AFRC"], [code]):
                with self.assertRaises(ValueError):
                    run(root, [revised], listed)
            self.assertEqual(run(root, [revised], ["WORL", code]), 2)
            values = read_clean(path).set_index("countryRegionId").value
            self.assertEqual(values[code], "110")
            self.assertEqual(values["AFRC"], country["value"])
            state = json.loads((root / "state/eia_international.json").read_text())
            state = state["monthly_production"]
            self.assertEqual(state["withdrawn_geographies"], ["AFRC"])
            self.assertEqual(state["withdrawn"], 0)

    def test_revision_deletion_shards_and_failure_preserves_cache(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            initial = [
                changed(period=p) for p in ["2000-01", "2024-01", "2025-01", "2025-02"]
            ]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch(initial),
                ) as fetch,
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
                self.assertGreater(fetch.call_count, 1)
                self.assertTrue(
                    all(
                        len(c.args[1]["facets[countryRegionId][]"]) <= 40
                        for c in fetch.call_args_list
                    )
                )
            path = root / "data/clean/eia_international/monthly_production.csv"
            before = read_clean(path)
            rows = [changed(period="2025-01", value="110"), changed(period="2025-02")]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch(rows),
                ) as fetch,
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
                self.assertEqual(fetch.call_args.args[1]["start"], "2022-02")
            state = json.loads((root / "state/eia_international.json").read_text())[
                "monthly_production"
            ]
            self.assertEqual(state["revised"], 1)
            self.assertEqual(state["withdrawn"], 1)
            from backend.collectors.eia.international_validate import check

            with self.assertRaisesRegex(ValueError, "monthly_consumption"):
                check(root)
            current = read_clean(path)
            self.assertEqual(current.period.tolist(), ["2000-01", "2025-01", "2025-02"])
            self.assertEqual(
                current.first_seen_at.iloc[-2], before.first_seen_at.iloc[-2]
            )
            self.assertEqual(current.value.iloc[-2], "110")
            stable = read_data_bytes(path)
            for returned in [[changed(period="2024-01")], []]:
                with (
                    patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                    patch(
                        "backend.collectors.eia.international._fetch_all_pages",
                        side_effect=self.fetch(returned),
                    ),
                ):
                    with self.assertRaises(ValueError):
                        sync_dataset(root, "monthly", "1")
                self.assertEqual(read_data_bytes(path), stable)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=RuntimeError("outage"),
                ),
            ):
                with self.assertRaises(RuntimeError):
                    sync_dataset(root, "monthly", "1")
            self.assertEqual(read_data_bytes(path), stable)
            self.assertGreater(
                len(
                    list((root / "data/raw/eia_international/snapshots").glob("*.bin"))
                ),
                1,
            )

    def test_calendar_changes_coverage_and_generation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/eia_international/monthly_production.csv"
            path.parent.mkdir(parents=True)
            pd.DataFrame(
                [
                    changed(period="2024-01", value="0"),
                    changed(period="2025-01", value="10"),
                    changed(period="2025-03", value="20"),
                    changed(period="2025-04", value="--", dataFlagId="11"),
                ]
            ).pipe(lambda f: seed_csv(path, f))
            seal(root, path)
            catalog = build(root)
            meta = catalog["series"][0]
            self.assertEqual(meta["missing_periods"], 12)
            self.assertEqual(meta["numeric_observations"], 3)
            self.assertEqual(meta["last_numeric_period"], "2025-03-01")
            self.assertEqual(meta["last_period"], "2025-04")
            points = json.loads(
                (
                    root
                    / "data/derived/eia_international/generations"
                    / catalog["generation"]
                    / "series"
                    / f"{meta['id']}.json"
                ).read_text()
            )["points"]
            self.assertIsNone(points[1]["yoy_pct"])
            self.assertIsNone(points[2]["change"])
            self.assertIsNone(points[-1]["value"])
            self.assertIsNone(meta["publication_lag_days"])
            self.assertEqual(catalog["priority_coverage"]["RUS"], [])

    def test_source_comparison_exact_overlap_and_definition(self):
        from backend.collectors.eia.international_build import comparisons

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/jodi/crude_production_kbd.csv"
            path.parent.mkdir(parents=True)
            pd.DataFrame(
                [
                    {
                        "REF_AREA": "SA",
                        "TIME_PERIOD": "2025-01",
                        "ENERGY_PRODUCT": "CRUDEOIL",
                        "FLOW_BREAKDOWN": "INDPROD",
                        "UNIT_MEASURE": "KBD",
                        "OBS_VALUE": 90,
                    },
                    {
                        "REF_AREA": "SA",
                        "TIME_PERIOD": "2025-02",
                        "ENERGY_PRODUCT": "CRUDEOIL",
                        "FLOW_BREAKDOWN": "INDPROD",
                        "UNIT_MEASURE": "KBD",
                        "OBS_VALUE": None,
                    },
                ]
            ).pipe(lambda f: seed_csv(path, f))
            result = comparisons(
                root, {"SA": {"2025-01": 100, "2025-02": 101, "2025-03": 102}}
            )
            self.assertEqual(result[0]["observations"], 1)
            self.assertEqual(result[0]["latest"]["difference"], 10)
            self.assertIn("not an error estimate", result[0]["interpretation"])

    def test_normalization_conversion_and_revision_store(self):
        from backend.markets.energy.store import Store
        from backend.markets.energy.units import convert

        self.assertEqual(
            convert(1, "MBBL", "bbl", source="EIA International").value, 1000000
        )
        self.assertEqual(convert(1, "MBBL", "bbl", source="EIA").value, 1000)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "input.csv"
            d = validate([row()], "monthly", "1")
            d["source_url"] = "https://api.eia.gov/v2/international/data/"
            d.pipe(lambda f: seed_csv(path, f))
            store = Store(root)
            try:
                self.assertTrue(
                    store.ingest(
                        "EIA International",
                        "monthly_production",
                        loader("monthly", "1"),
                        path,
                    )
                )
                d["value"] = 101
                d.pipe(lambda f: seed_csv(path, f))
                self.assertTrue(
                    store.ingest(
                        "EIA International",
                        "monthly_production",
                        loader("monthly", "1"),
                        path,
                    )
                )
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    2,
                )
            finally:
                store.close()

    def test_opec_names_units_vintages_and_excluded_aggregates(self):
        from backend.collectors.eia.international_build import comparisons

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/opec/manifest.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            production = [
                {
                    "country": "Venezuela",
                    "quantity": "crude_production",
                    "value": 90,
                    "unit": "tb/d",
                    "basis": "secondary",
                    "period": "2025-01",
                },
                {
                    "country": "Total OPEC",
                    "quantity": "crude_production",
                    "value": 900,
                    "unit": "tb/d",
                    "basis": "secondary",
                    "period": "2025-01",
                },
            ]
            releases = [{"vintage": "2025-02", "production": production}]
            with patch(
                "backend.collectors.opec.sync.load_releases", return_value=releases
            ):
                result = comparisons(root, {"VE": {"2025-01": 100}})
            self.assertEqual(result[0]["country"], "VE")
            self.assertEqual(result[0]["latest"]["other_vintage"], "2025-02")
            self.assertIn("excludes condensate", result[0]["definition"])

    def test_publisher_decimal_precision_does_not_create_false_revisions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [changed(value="1155.514804495376615")]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch(rows),
                ),
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
                original = read_clean(
                    root / "data/clean/eia_international/monthly_production.csv"
                ).last_changed_at.iloc[0]
                sync_dataset(root, "monthly", "1")
            state = json.loads((root / "state/eia_international.json").read_text())[
                "monthly_production"
            ]
            self.assertEqual(state["revised"], 0)
            self.assertEqual(
                read_clean(
                    root / "data/clean/eia_international/monthly_production.csv"
                ).last_changed_at.iloc[0],
                original,
            )

    def test_incomplete_pagination_never_commits(self):
        class Response:
            def json(self):
                return {"response": {"total": "2", "data": []}}

        with patch("backend.collectors.eia._sync._get_page", return_value=Response()):
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                _fetch_all_pages("url", {}, "test", 10)

    def test_unchanged_null_is_idempotent(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [changed(value=None, dataFlagId="2")]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch(rows),
                ),
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
                before = read_clean(
                    root / "data/clean/eia_international/monthly_production.csv"
                ).last_changed_at.iloc[0]
                sync_dataset(root, "monthly", "1")
            self.assertEqual(
                json.loads((root / "state/eia_international.json").read_text())[
                    "monthly_production"
                ]["revised"],
                0,
            )
            self.assertEqual(
                read_clean(
                    root / "data/clean/eia_international/monthly_production.csv"
                ).last_changed_at.iloc[0],
                before,
            )

    def test_corrupt_cached_history_cannot_be_resealed_or_published(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [changed(period="2000-01"), changed(period="2025-01")]
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch(rows),
                ),
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
            first = build(root)
            path = root / "data/clean/eia_international/monthly_production.csv"
            frame = read_clean(path)
            frame.loc[frame.period == "2000-01", "value"] = "999"
            frame.pipe(lambda f: seed_csv(path, f))
            damaged = read_data_bytes(path)
            manifest = (root / "state/eia_international.json").read_bytes()
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch("backend.collectors.eia.international._fetch_all_pages") as fetch,
            ):
                with self.assertRaisesRegex(ValueError, "checksum"):
                    sync_dataset(root, "monthly", "1")
                fetch.assert_not_called()
            self.assertEqual(read_data_bytes(path), damaged)
            self.assertEqual(
                (root / "state/eia_international.json").read_bytes(), manifest
            )
            second = build(root)
            self.assertEqual(second["series"][0]["latest"]["value"], 100)
            self.assertEqual(second["health"]["monthly_production"]["status"], "error")
            self.assertTrue(second["series"][0]["cached_fallback"])
            file = (
                root
                / "data/derived/eia_international/generations"
                / second["generation"]
                / "series"
                / f"{second['series'][0]['id']}.json"
            )
            self.assertEqual(json.loads(file.read_text())["points"][0]["value"], 100)
            from backend.collectors.eia.international_adapter import datasets

            with self.assertRaisesRegex(ValueError, "checksum"):
                list(datasets(root)[0].loader(damaged))

    def test_required_description_rejected_before_commit(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch([changed()]),
                ),
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
            path = root / "data/clean/eia_international/monthly_production.csv"
            before = read_data_bytes(path)
            bad = changed()
            bad.pop("dataFlagDescription")
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch([bad]),
                ),
            ):
                with self.assertRaisesRegex(ValueError, "malformed"):
                    sync_dataset(root, "monthly", "1")
            self.assertEqual(read_data_bytes(path), before)

    def test_validator_requires_all_four_files_and_checksum_metadata(self):
        from backend.collectors.eia.international_validate import check
        from backend.collectors.eia.international_integrity import DATASETS

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, (frequency, activity) in DATASETS.items():
                path = root / "data/clean/eia_international" / f"{name}.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                r = changed(
                    period="2025" if frequency == "annual" else "2025-01",
                    activityId=activity,
                    productId="54" if activity == "2" else "57",
                    productName="Refined petroleum products"
                    if activity == "2"
                    else "Crude oil including lease condensate",
                )
                pd.DataFrame([r]).pipe(lambda f: seed_csv(path, f))
                seal(root, path)
            self.assertEqual(check(root), 4)
            state_path = root / "state/eia_international.json"
            state = json.loads(state_path.read_text())
            state["annual_consumption"].pop("clean_sha256")
            state_path.write_text(json.dumps(state))
            with self.assertRaisesRegex(ValueError, "Missing.*checksum"):
                check(root)
            health = json.loads(
                (root / "state/eia_international_validation.json").read_text()
            )["groups"]
            self.assertEqual(health["monthly_production"]["status"], "ok")
            self.assertEqual(health["annual_consumption"]["status"], "error")
            remove_data(root / "data/clean/eia_international/monthly_consumption.csv")
            with self.assertRaisesRegex(ValueError, "monthly_consumption"):
                check(root)

    def test_opec_failure_does_not_abort_eia_publication(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch([changed()]),
                ),
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
            first = build(root)
            manifest = root / "data/clean/opec/manifest.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text("{bad")
            second = build(root)
            self.assertNotEqual(first["generation"], second["generation"])
            self.assertEqual(second["series"][0]["latest"]["value"], 100)
            self.assertEqual(second["comparison_health"]["OPEC"]["status"], "error")
            self.assertEqual(second["health"]["monthly_production"]["status"], "ok")

    def test_healthy_datasets_normalize_despite_failed_siblings(self):
        from backend.collectors.eia.international_integrity import DATASETS
        from backend.collectors.eia.international_adapter import datasets
        from backend.markets.energy.sync import sync

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, (frequency, activity) in DATASETS.items():
                path = root / "data/clean/eia_international" / f"{name}.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                r = changed(
                    period="2025" if frequency == "annual" else "2025-01",
                    activityId=activity,
                    productId="54" if activity == "2" else "57",
                    productName="Refined petroleum products"
                    if activity == "2"
                    else "Crude oil including lease condensate",
                )
                r["source_url"] = "https://api.eia.gov/v2/international/data/"
                pd.DataFrame([r]).pipe(lambda f: seed_csv(path, f))
                seal(root, path, "error" if activity == "2" else "ok")
            with (
                patch(
                    "backend.markets.energy.sync.datasets", return_value=datasets(root)
                ),
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
            ):
                failed = sync(
                    root,
                    normalize_only=True,
                    only_sources=["EIA International"],
                    failed_steps=[
                        "eia/international.py",
                        "eia/international_validate.py",
                    ],
                    sync_started_at="2026-10-13T09:00:00+00:00",
                )
            self.assertEqual(len(failed), 2)
            import backend.storage as storage

            with storage.for_root(root).read(
                storage.for_root(root).route("energy.catalog")
            ) as db:
                statuses = dict(
                    db.execute("SELECT dataset,status FROM sync_runs").fetchall()
                )
            self.assertEqual(statuses["monthly_production"], "ok")
            self.assertEqual(statuses["annual_production"], "ok")
            self.assertEqual(statuses["monthly_consumption"], "error")
            self.assertEqual(statuses["annual_consumption"], "error")

    def test_retention_preserves_recent_pins_and_raw_evidence(self):
        from backend.collectors.eia.international_build import prune_generations
        from datetime import datetime, timezone, timedelta

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = root / "data/derived/eia_international"
            now = datetime(2026, 10, 13, tzinfo=timezone.utc)
            ids = [f"{i:032x}" for i in range(7)]
            for i, id in enumerate(ids):
                path = base / "generations" / id
                path.mkdir(parents=True)
                (path / "catalog.json").write_text(
                    json.dumps(
                        {"generated_at": (now - timedelta(hours=i * 12)).isoformat()}
                    )
                )
            raw = root / "data/raw/eia_international/receipt.bin"
            raw.parent.mkdir(parents=True)
            raw.write_bytes(b"evidence")
            prune_generations(base, ids[0], now)
            self.assertEqual(
                sorted(p.name for p in (base / "generations").iterdir()), ids[:3]
            )
            self.assertEqual(raw.read_bytes(), b"evidence")

    def test_broken_collector_state_retains_verified_presentation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with (
                patch.dict("os.environ", {"EIA_API_KEY": "test"}),
                patch(
                    "backend.collectors.eia.international._fetch_all_pages",
                    side_effect=self.fetch([changed()]),
                ),
                patch("backend.collectors.eia.international.append_run_log"),
            ):
                sync_dataset(root, "monthly", "1")
            build(root)
            (root / "state/eia_international.json").write_text("{bad")
            result = build(root)
            self.assertEqual(result["series"][0]["latest"]["value"], 100)
            self.assertEqual(result["health"]["collector_state"]["status"], "error")
            self.assertTrue(result["series"][0]["cached_fallback"])

    def test_malformed_comparison_table_is_isolated(self):
        from backend.collectors.eia.international_build import comparisons

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/jodi/crude_production_kbd.csv"
            path.parent.mkdir(parents=True)
            seed_text(path, "wrong,value\nSA,999\n")
            health = {}
            self.assertEqual(comparisons(root, {"SA": {"2025-01": 100}}, health), [])
            self.assertEqual(health["JODI"]["status"], "error")

    def test_signed_annual_total_liquids_growth_matches_monthly_convention(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/eia_international/annual_production.csv"
            path.parent.mkdir(parents=True)
            pd.DataFrame(
                [
                    changed(
                        period="2024",
                        productId="53",
                        productName="Total petroleum and other liquids",
                        value="-1",
                    ),
                    changed(
                        period="2025",
                        productId="53",
                        productName="Total petroleum and other liquids",
                        value="-.5",
                    ),
                ]
            ).pipe(lambda f: seed_csv(path, f))
            seal(root, path)
            result = build(root)
            self.assertEqual(result["series"][0]["latest"]["yoy_pct"], 50)


if __name__ == "__main__":
    unittest.main()
