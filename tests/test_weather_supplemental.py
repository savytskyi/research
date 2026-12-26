"""Regressions for explicit source identity, calendars, coverage and storage alignment."""

from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from backend.storage.path_io import atomic_write_bytes
from backend.collectors.weather.core import regional_daily, summaries
from backend.collectors.weather.supplemental import (
    parse_cpc,
    parse_cadb,
    parse_cadb_normals,
    gas_comparison,
    cpc_sync,
    cadb_sync,
    prepare_gas,
)
from backend.markets.energy.adapters import eia_loader


class SupplementalTests(unittest.TestCase):
    def test_cpc_weight_identity_units_missing_zero_and_calendar(self):
        text = "Product: Daily Heating Degree Days\nRegions: CPC::Regions::CensusDivisions\nWeights: Population\nRegion|20261231\nCONUS|18\n1|0\n2|-999"
        values = parse_cpc(text, "hdd", "Population", 2026)
        self.assertEqual(values["CONUS"]["2026-12-31"], 10)
        self.assertEqual(values["1"]["2026-12-31"], 0)
        self.assertIsNone(values["2"]["2026-12-31"])
        for bad in [
            text.replace("20261231", "20260230"),
            text.replace("CONUS|18", "CONUS|-1"),
            text + "\nCONUS|18",
        ]:
            with self.assertRaises(ValueError):
                parse_cpc(bad, "hdd", "Population", 2026)
        state_text = text.replace("CensusDivisions", "StatesCONUS").replace(
            "CONUS|18", "TX|18"
        )
        self.assertEqual(
            parse_cpc(state_text, "hdd", "Population", 2026, "StatesCONUS")["TX"][
                "2026-12-31"
            ],
            10,
        )
        with self.assertRaises(ValueError):
            parse_cpc(state_text, "hdd", "Population", 2026)
        with self.assertRaises(ValueError):
            parse_cpc(text, "hdd", "Utility Gas", 2026)
        self.assertEqual(
            parse_cpc(
                text.replace("CPC::Regions", "Regions"), "hdd", "Population", 2026
            ),
            values,
        )

    def test_cadb_station_identity_missing_and_changed_location(self):
        sample = {"03772": dict(latitude=51.48, longitude=-0.45)}
        text = "stn_id,date,lat,lon,tmax,tmin\n03772,20261008,51.48,-.45,20,10"
        self.assertEqual(parse_cadb(text, date(2026, 10, 8), sample), {"03772": 15})
        self.assertEqual(
            parse_cadb(text.replace("20,10", "-99999,10"), date(2026, 10, 8), sample),
            {"03772": None},
        )
        for bad in [
            text.replace("51.48", "52"),
            text.replace("51.48", "nan"),
            text.replace("-.45", "nan"),
            text.replace("20261008", "20261009"),
            text.replace("20,10", "5,10"),
        ]:
            with self.assertRaises(ValueError):
                parse_cadb(bad, date(2026, 10, 8), sample)

    def test_storage_failed_source_refresh_preserves_values_and_reports_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for directory in ("data/clean/eia", "data/raw/eia", "logs"):
                (root / directory).mkdir(parents=True)
            atomic_write_bytes(
                root / "data/clean/eia/us_working_gas_storage_weekly.csv",
                b"period,series,value,units\n2026-10-02,NW2_EPG0_SWO_R48_BCF,3500,BCF\n",
            )
            from backend.markets.energy.gas_storage import NATIONAL, definitions
            from backend.markets.energy.sync import publish_weekly_gas_storage

            configured = {NATIONAL: definitions(root)[NATIONAL]}
            publish_weekly_gas_storage(root, configured)
            publish_weekly_gas_storage(root, configured, failed={NATIONAL: "outage"})
            self.assertTrue(prepare_gas(root))
            data = json.loads(
                (root / "data/clean/weather/gas_storage.json").read_text()
            )
            self.assertEqual(data["points"][0]["working_gas_bcf"], 3500)
            self.assertEqual(data["source_health"]["status"], "error")
            publish_weekly_gas_storage(root, configured)
            self.assertEqual(prepare_gas(root), [])

    def test_cadb_relocated_identity_cannot_reinterpret_retained_history(self):
        from unittest.mock import Mock

        sample = dict(id="03772", latitude=51.48, longitude=-0.45, weight=1)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "data/clean/weather/cadb_stations.json"
            p.parent.mkdir(parents=True)
            previous = dict(
                stations={"03772": sample}, observations={"03772": {"2026-10-08": 10}}
            )
            p.write_text(json.dumps(previous))
            cfg = dict(
                supplemental=dict(regions=[dict(stations=[{**sample, "latitude": 52}])])
            )
            cache = Mock()
            with self.assertRaisesRegex(ValueError, "location changed"):
                cadb_sync(root, cache, cfg, date(2026, 10, 9))
            cache.get.assert_not_called()
            self.assertEqual(json.loads(p.read_text()), previous)

    def test_normals_keep_source_identity_and_leap_day(self):
        text = "stn_id,month,day,tavg,source\n03772,02,29,5.5,cadb\n03772,03,01,-99999,ghcn"
        self.assertEqual(
            parse_cadb_normals(text, {"03772"}),
            {"03772": {"02-29": dict(value=5.5, source="cadb")}},
        )
        with self.assertRaises(ValueError):
            parse_cadb_normals(text + "\n03772,02,29,4,cadb", {"03772"})

    def test_minimum_station_count_cannot_be_bypassed_by_weight(self):
        cfg = dict(
            normal_years=[2024, 2024],
            minimum_normal_years=1,
            base_c=18,
            minimum_coverage=0.8,
            minimum_stations=2,
            start_date="2024-01-01",
        )
        rows = regional_daily(
            [dict(id="a", weight=99), dict(id="b", weight=1)],
            {"a": {"2024-01-01": 10}, "b": {}},
            cfg,
            date(2024, 1, 1),
        )
        self.assertEqual(rows[0]["coverage"], 0.99)
        self.assertIsNone(rows[0]["hdd"])
        self.assertIsNone(rows[0]["hdd_normal"])

    def test_period_completion_zero_and_partial_reporting(self):
        rows = [
            dict(
                date=(date(2026, 7, 1) + timedelta(days=i)).isoformat(),
                temperature=20,
                hdd=0,
                cdd=2,
                hdd_normal=0,
                cdd_normal=1,
                station_count=2,
                coverage=0.8,
            )
            for i in range(30)
        ]
        result = summaries(rows)
        self.assertEqual(result["hdd"]["30D"]["value"], 0)
        self.assertEqual(result["hdd"]["season"]["status"], "complete")
        rows[1]["hdd"] = None
        result = summaries(rows)["hdd"]["30D"]
        self.assertIsNone(result["value"])
        self.assertEqual(result["partial_value"], 0)
        self.assertEqual(result["complete_days"], 29)

    def test_storage_alignment_delay_missing_week_and_reference(self):
        # First Friday of October, same calendar date +/- 3 days in prior years.
        storage = [
            dict(period=f"{year}-10-{day:02d}", value=str(v))
            for year, day, v in [
                (2021, 1, 100),
                (2022, 7, 200),
                (2023, 6, 300),
                (2024, 4, 400),
                (2025, 3, 500),
                (2026, 2, 700),
                (2026, 9, 750),
            ]
        ]
        # Oct 7 2022 is >3 days from Oct 2: incomplete five-year reference.
        points = [
            dict(
                date=(date(2026, 9, 19) + timedelta(days=i)).isoformat(),
                value=1,
                normal=2,
            )
            for i in range(21)
        ]
        weighted = dict(indices=[dict(id="Population/CONUS/hdd", points=points)])
        result = gas_comparison(storage, weighted)
        latest = result[-1]
        self.assertEqual(latest["stock_change_bcf"], 50)
        self.assertEqual(latest["weather"]["Population/CONUS/hdd"]["value"], 7)
        self.assertEqual(latest["weather"]["Population/CONUS/hdd"]["change"], 0)
        self.assertIsNone(result[-2]["stock_change_bcf"])
        self.assertIsNone(result[-2]["five_year_average_bcf"])
        weighted["indices"][0]["points"].pop()
        self.assertIsNone(
            gas_comparison(storage, weighted)[-1]["weather"]["Population/CONUS/hdd"][
                "value"
            ]
        )

    def test_prepared_weather_catalog_keeps_demand_comparisons(self):
        from backend.markets.energy.prepared import (
            page_matches,
            prepare_views,
            stable_row,
        )

        def row(commodity, product, metric):
            return dict(
                source="EIA",
                commodity=commodity,
                product=product,
                metric=metric,
                frequency="weekly",
                scope="national",
                country="US",
                observations=1,
                metadata={},
                summary={"latest_date": "2026-10-01", "latest_value": 1},
                stale_after_days=21,
                sync_status="ok",
            )

        included = [
            row("weather", "weather", "hdd"),
            row("gas", "natural_gas", "storage"),
            row("gas", "natural_gas", "consumption"),
            row("oil", "diesel_gasoil", "product_supplied"),
            row("oil", "diesel_gasoil", "stocks"),
            row("oil", "gasoline", "product_supplied"),
        ]
        excluded = [
            row("gas", "natural_gas", "production"),
            row("oil", "crude", "production"),
            row("oil", "diesel_gasoil", "price"),
        ]
        self.assertTrue(all(page_matches(r, "weather") for r in included))
        self.assertFalse(any(page_matches(r, "weather") for r in excluded))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref = prepare_views(
                dict(
                    series=included + excluded,
                    countries=[],
                    sync_runs=[],
                    published_at=None,
                ),
                root,
            )
            index = json.loads((root / "data/energy" / ref["file"]).read_text())
            weather = index["views"]["weather"]
            prepared = json.loads((root / "data/energy" / weather["file"]).read_text())
            self.assertEqual(len(prepared), 6)
            self.assertEqual(
                prepared, [stable_row(r) for r in included]
            )  # sync fields live in sync_states

    def test_invalid_storage_cannot_erase_retained_history(self):
        for rows in [
            [],
            [dict(period="2026-10-02", value="")],
            [dict(period="2026-10-02", value="1")] * 2,
            [dict(period="2026-10-02", value="-1")],
            [dict(period="2026-10-01", value="1")],
        ]:
            with self.assertRaises(ValueError):
                gas_comparison(rows, {})

    def test_storage_leap_friday_reference_and_complete_average(self):
        storage = []
        end = date(2036, 2, 29)  # Friday; previous years mostly have no February 29.
        for year in range(2031, 2036):
            target = date(year, 2, 28)
            friday = target + timedelta(days=((4 - target.weekday() + 3) % 7) - 3)
            storage.append(dict(period=friday.isoformat(), value="100"))
        storage.append(dict(period=end.isoformat(), value="150"))
        self.assertEqual(gas_comparison(storage, {})[-1]["five_year_average_bcf"], 100)

    def test_eia_storage_normalizes_as_gas_and_distillate_is_proxy(self):
        cfg = dict(
            series_id="NW2_EPG0_SWO_R48_BCF",
            expected_unit="BCF",
            description="Working gas",
        )
        content = (
            b"period,series,value,units\n2026-10-02,NW2_EPG0_SWO_R48_BCF,3500,BCF\n"
        )
        definition, observations = next(
            eia_loader("us_working_gas_storage_weekly", cfg)(content)
        )
        self.assertEqual(definition.commodity, "gas")
        self.assertEqual(definition.unit, "bcf")
        self.assertEqual(observations[0].value, 3500)
        cfg = dict(
            series_id="WDIUPUS2", expected_unit="MBBL/D", description="Distillate"
        )
        definition, _ = next(
            eia_loader("us_distillate_product_supplied_weekly", cfg)(
                b"period,series,value,units\n2026-10-02,WDIUPUS2,4000,MBBL/D\n"
            )
        )
        self.assertIn("diesel", definition.metadata["limitation"])

    def test_cpc_failure_preserves_previous_year_history(self):
        class Cache:
            def get(self, url, ttl):
                raise RuntimeError("outage")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "data/clean/weather/cpc.json"
            p.parent.mkdir(parents=True)
            p.write_text(
                json.dumps(
                    dict(series={"Population/CONUS/hdd": {"2026-10-08": 2}}, inputs={})
                )
            )
            errors = cpc_sync(root, Cache(), {}, date(2026, 10, 10))
            self.assertTrue(errors)
            data = json.loads(p.read_text())
            self.assertEqual(data["series"]["Population/CONUS/hdd"]["2026-10-08"], 2)
            self.assertEqual(data["indices"][0]["latest"], "2026-10-08")

    def test_storage_seasonal_reference_crosses_calendar_year(self):
        # For target Jan 1 2022, nearest Friday is Dec 31 2021.
        result = gas_comparison(
            [
                dict(period="2021-12-31", value="100"),
                dict(period="2027-01-01", value="150"),
            ],
            {},
        )
        self.assertEqual(result[-1]["reference_year_count"], 1)

    def test_storage_build_reference_requires_five_complete_week_pairs(self):
        refs = ["2021-10-01", "2022-09-30", "2023-09-29", "2024-10-04", "2025-10-03"]
        rows = []
        for i, d in enumerate(refs):
            end = date.fromisoformat(d)
            rows.extend(
                [
                    dict(period=d, value=str(100 + 10 * i)),
                    dict(
                        period=(end - timedelta(days=7)).isoformat(),
                        value=str(80 + 10 * i),
                    ),
                ]
            )
        rows.extend(
            [
                dict(period="2026-09-25", value="150"),
                dict(period="2026-10-02", value="180"),
            ]
        )
        latest = gas_comparison(rows, {})[-1]
        self.assertEqual(latest["five_year_average_bcf"], 120)
        self.assertEqual(latest["five_year_stock_change_bcf"], 20)
        self.assertEqual(latest["stock_change_deviation_bcf"], 10)
        rows = [r for r in rows if r["period"] != "2021-09-24"]
        latest = gas_comparison(rows, {})[-1]
        self.assertEqual(latest["five_year_average_bcf"], 120)
        self.assertIsNone(latest["five_year_stock_change_bcf"])

    def test_cadb_recent_unpublished_file_is_pending_but_old_404_is_failure(self):
        import requests

        sample = [
            dict(id="03772", name="London", latitude=51.48, longitude=-0.45, weight=1),
            dict(id="10384", name="Berlin", latitude=52.47, longitude=13.4, weight=1),
        ]
        checked = "2026-10-08T12:00:00Z"

        class Cache:
            def get(self, url, ttl):
                if "normals/" in url:
                    return (
                        "stn_id,month,day,tavg,source\n03772,10,08,8,cadb\n10384,10,08,8,cadb",
                        {"checked_at": checked},
                    )
                response = requests.Response()
                response.status_code = 404
                raise requests.HTTPError("Not published", response=response)

        cfg = dict(
            base_c=18,
            normal_years=[1991, 2020],
            minimum_normal_years=24,
            supplemental=dict(
                start_date="2026-10-08",
                regions=[dict(id="test-cadb", bbox=[-11, 35, 35, 65], stations=sample)],
            ),
        )
        for today, expected in [
            (date(2026, 10, 9), "ok"),
            (date(2026, 10, 12), "error"),
        ]:
            with self.subTest(today=today), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                path = root / "data/clean/weather/cadb_stations.json"
                path.parent.mkdir(parents=True)
                path.write_text(
                    json.dumps(
                        dict(
                            observations={s["id"]: {"2026-10-08": 10} for s in sample},
                            inputs={"2026-10-08": {"checked_at": checked}},
                        )
                    )
                )
                errors, states = cadb_sync(root, Cache(), cfg, today)
                self.assertEqual(states["test-cadb"]["status"], expected)
                self.assertEqual(bool(errors), expected == "error")
                snapshot = json.loads(
                    (root / "data/clean/weather/test-cadb.json").read_text()
                )
                self.assertEqual(snapshot["points"][0]["temperature"], 10)
                self.assertEqual(snapshot["fetched_at"], checked)
                if expected == "ok":
                    self.assertIn("2026-10-08", snapshot["pending_dates"])

    def test_cadb_outage_retains_prior_observations_and_normals(self):
        class Cache:
            def get(self, url, ttl):
                raise RuntimeError("offline")

        sample = [
            dict(id="03772", name="London", latitude=51.48, longitude=-0.45, weight=1),
            dict(id="10384", name="Berlin", latitude=52.47, longitude=13.4, weight=1),
        ]
        cfg = dict(
            base_c=18,
            normal_years=[1991, 2020],
            minimum_normal_years=24,
            supplemental=dict(
                start_date="2026-10-08",
                regions=[dict(id="test-cadb", bbox=[-11, 35, 35, 65], stations=sample)],
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "data/clean/weather/cadb_stations.json"
            p.parent.mkdir(parents=True)
            p.write_text(
                json.dumps(
                    dict(
                        observations={s["id"]: {"2026-10-08": 10} for s in sample},
                        inputs={},
                        normals={
                            s["id"]: {"10-08": dict(value=8, source="cadb")}
                            for s in sample
                        },
                        normal_input={"sha256": "retained"},
                    )
                )
            )
            errors, states = cadb_sync(root, Cache(), cfg, date(2026, 10, 9))
            self.assertTrue(errors)
            self.assertEqual(states["test-cadb"]["status"], "error")
            snapshot = json.loads(
                (root / "data/clean/weather/test-cadb.json").read_text()
            )
            self.assertEqual(snapshot["points"][0]["temperature"], 10)
            self.assertEqual(snapshot["points"][0]["temperature_normal"], 8)
            self.assertIsNone(snapshot["points"][0]["hdd_normal"])
            self.assertEqual(snapshot["inputs"]["normals"]["sha256"], "retained")


if __name__ == "__main__":
    unittest.main()
