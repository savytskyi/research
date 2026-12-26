import copy
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.collectors.weather.core import (
    measures,
    parse_daily,
    regional_daily,
    summaries,
    parse_atcf,
    parse_hurdat,
    storm_context,
    select_stations,
    validate_config,
)
from backend.collectors.weather.sync import Cache, sync, storm_sync, validate_snapshot
from backend.collectors.weather.adapter import load
from backend.markets.energy.store import Store
from backend.markets.energy.registry import SOURCE_PIPELINES
from tests import energy_published as published

ROOT = Path(__file__).resolve().parents[1]


def cfg():
    c = json.loads((ROOT / "config/weather_regions.json").read_text())
    c.pop("supplemental", None)
    c["minimum_stations"] = 1
    c.update(
        start_date="2024-01-01",
        normal_years=[2024, 2024],
        minimum_normal_years=1,
        base_c=18,
    )
    c["regions"] = [c["regions"][0]]
    return c


def dly(element, values, sid="USW00000001", year=2024, month=1):
    chunks = []
    for i in range(31):
        v = values[i] if i < len(values) else -9999
        chunks.append(f"{v:5d}  W")
    return f"{sid}{year:04d}{month:02d}{element}" + "".join(chunks)


def stations():
    return [dict(id="a", weight=1), dict(id="b", weight=1)]


class WeatherTests(unittest.TestCase):
    def test_existing_sync_registry(self):
        pipeline = next(p for p in SOURCE_PIPELINES if p.source == "NOAA Weather")
        self.assertEqual(pipeline.collect, "weather/sync.py")

    def test_degree_days_apply_before_weighting(self):
        rows = regional_daily(
            stations(),
            {"a": {"2024-01-01": 10}, "b": {"2024-01-01": 26}},
            cfg(),
            date(2024, 1, 1),
        )
        self.assertEqual(rows[0]["temperature"], 18)
        self.assertEqual(rows[0]["hdd"], 4)
        self.assertEqual(rows[0]["cdd"], 4)
        self.assertEqual(rows[0]["temperature_anomaly"], 0)
        self.assertEqual(measures(18, 18), dict(temperature=18, hdd=0, cdd=0))

    def test_missing_station_coverage_and_normals(self):
        c = cfg()
        rows = regional_daily(
            stations(), {"a": {"2024-01-01": 10}, "b": {}}, c, date(2024, 1, 2)
        )
        self.assertEqual(rows[0]["coverage"], 0.5)
        self.assertIsNone(rows[0]["hdd"])
        self.assertIsNone(rows[1]["temperature"])
        c["minimum_coverage"] = 0.5
        rows = regional_daily(
            stations(), {"a": {"2024-01-01": 10}, "b": {}}, c, date(2024, 1, 1)
        )
        self.assertEqual(rows[0]["hdd"], 8)
        self.assertEqual(rows[0]["hdd_normal"], 8)

    def test_no_fabricated_normal_and_leap_day(self):
        c = cfg()
        c.update(
            start_date="2024-02-29", normal_years=[1991, 2020], minimum_normal_years=24
        )
        observations = {
            "a": {"2024-02-29": 10, **{f"{y}-02-29": 8 for y in range(1992, 2021, 4)}}
        }
        r = regional_daily([stations()[0]], observations, c, date(2024, 2, 29))[0]
        self.assertEqual(r["temperature_anomaly"], 2)
        observations["a"] = {"2024-02-29": 10, "2020-02-29": 8}
        r = regional_daily([stations()[0]], observations, c, date(2024, 2, 29))[0]
        self.assertIsNone(r["temperature_anomaly"])
        self.assertEqual(r["hdd"], 8)

    def test_quality_flags_missing_and_inverted_extremes(self):
        high = dly("TMAX", [100, 200, -9999, 0])
        low = dly("TMIN", [0, 100, 0, 100])
        # QFLAG at offset 27 for day 1; flagged min must exclude the entire day.
        low = low[:27] + "X" + low[28:]
        data = parse_daily(high + "\n" + low, "USW00000001")
        self.assertEqual(data, {"2024-01-02": 15})
        with self.assertRaises(ValueError):
            parse_daily("<html>bad gateway</html>", "USW00000001")

    def test_calendar_totals_not_last_seven_rows(self):
        rows = [
            dict(
                date=f"2024-07-{d:02d}",
                temperature=10,
                hdd=8,
                cdd=0,
                hdd_normal=6,
                cdd_normal=0,
            )
            for d in (1, 2, 3, 4, 5, 6, 8)
        ]
        result = summaries(rows)
        self.assertIsNone(result["hdd"]["7D"]["value"])
        self.assertIsNone(result["hdd"]["season"]["value"])
        self.assertEqual(result["hdd"]["current"]["deviation"], 2)
        rows.append(dict(date="2024-07-09", temperature=None))
        self.assertEqual(summaries(rows)["date"], "2024-07-08")

    def test_heating_season_and_zero_degree_days(self):
        rows = [
            dict(
                date="2024-07-01",
                temperature=25,
                hdd=0,
                cdd=7,
                hdd_normal=0,
                cdd_normal=6,
            )
        ]
        result = summaries(rows)
        self.assertEqual(result["hdd"]["season"]["value"], 0)
        self.assertEqual(result["hdd"]["season"]["start"], "2024-07-01")
        self.assertEqual(result["cdd"]["season"]["start"], "2024-01-01")
        self.assertIsNone(result["cdd"]["season"]["value"])

    def test_normals_require_same_station_support(self):
        c = cfg()
        c["normal_years"] = [2023, 2023]
        obs = {"a": {"2023-01-01": 9, "2024-01-01": 10}, "b": {"2024-01-01": 26}}
        r = regional_daily(stations(), obs, c, date(2024, 1, 1))[0]
        self.assertEqual(r["temperature"], 18)
        self.assertIsNone(r["temperature_normal"])

    def test_station_selection_uses_region_state_and_spatial_cells(self):
        def station(sid, lat, lon, state):
            return f"{sid} {lat:8.4f} {lon:9.4f} {10:6.1f} {state} {'TEST':30s}         12345"

        ids = ["USW00000001", "USW00000002", "USW00000003"]
        text = "\n".join(
            [
                station(ids[0], 42, -72, "MA"),
                station(ids[1], 42.5, -72.5, "MA"),
                station(ids[2], 42, -77, "NY"),
            ]
        )
        inventory = "\n".join(
            f"{sid} {42:8.4f} {-72:9.4f} {m} 1991 2026"
            for sid in ids
            for m in ("TMIN", "TMAX")
        )
        c = cfg()
        region = dict(bbox=[-80, 40, -70, 45], states=["MA"])
        selected = select_stations(text, inventory, region, c, 2026)
        self.assertEqual([s["id"] for s in selected], [ids[0]])

    def test_atcf_duplicates_intensity_and_context(self):
        row = "AL, 01, 2024090106, , BEST, 0, 280N, 900W, 85, 970, HU, 34, NEQ, 0, 0, 0, 0"
        points = parse_atcf(row + "\n" + row)
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["longitude"], -90)
        self.assertEqual(points[0]["wind_kt"], 85)
        regions = cfg()["storm_regions"]
        self.assertIn("gulf-offshore", storm_context(points, regions)[0]["regions"])
        self.assertNotIn("disruption", points[0])
        with self.assertRaises(ValueError):
            parse_atcf(row.replace("900W", "900Q"))

    def test_hurdat_post_analysis_and_missing_pressure(self):
        text = "AL012024, TEST, 1,\n20240901, 0600, , TS, 28.0N, 90.0W, 50, -999, 0, 0"
        p = parse_hurdat(text)[0]
        self.assertIsNone(p["pressure_mb"])
        self.assertEqual(p["kind"], "post_analysis_best_track")
        with self.assertRaises(ValueError):
            parse_hurdat(text.replace("TEST, 1", "TEST, 2"))

    def test_raw_cache_conditional_fetch_and_corruption(self):
        class Response:
            def __init__(self, status, content=b"payload"):
                self.status_code, self.content = status, content
                self.headers = {"ETag": "abc"}

            def raise_for_status(self):
                pass

        class Session:
            def __init__(self):
                self.headers = {}
                self.calls = []
                self.responses = [Response(200), Response(304)]

            def mount(self, *args):
                pass

            def get(self, url, **kwargs):
                self.calls.append(kwargs)
                return self.responses.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            session = Session()
            cache = Cache(root, session)
            url = "https://www.ncei.noaa.gov/pub/data/ghcn/daily/test"
            a, _ = cache.get(url)
            b, meta = cache.get(url)
            self.assertEqual(a, b)
            self.assertEqual(session.calls[1]["headers"], {"If-None-Match": "abc"})
            (root / "data/raw/weather" / f"{meta['sha256']}.bin").write_bytes(
                b"corrupt"
            )
            with self.assertRaises(ValueError):
                cache.get(url)

    def test_normalized_store_idempotence_and_revision(self):
        c = cfg()
        points = regional_daily(
            [stations()[0]], {"a": {"2024-01-01": 10}}, c, date(2024, 1, 1)
        )
        snapshot = dict(
            region=c["regions"][0],
            config=c,
            config_hash="a" * 64,
            stations=stations(),
            inputs={},
            points=points,
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "weather.json"
            path.write_text(json.dumps(snapshot))
            store = Store(root)
            try:
                self.assertTrue(store.ingest("NOAA Weather", "us", load, path))
                count = store.db.execute(
                    "SELECT COUNT(*) FROM observation_revisions"
                ).fetchone()[0]
                self.assertTrue(store.ingest("NOAA Weather", "us", load, path))
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    count,
                )
                snapshot["points"][0]["hdd"] += 1
                path.write_text(json.dumps(snapshot))
                self.assertTrue(store.ingest("NOAA Weather", "us", load, path))
                self.assertEqual(
                    store.db.execute(
                        "SELECT COUNT(*) FROM observation_revisions"
                    ).fetchone()[0],
                    count + 1,
                )
            finally:
                store.close()

    def test_failed_sync_retains_last_good_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/weather_regions.json").write_text(json.dumps(cfg()))
            target = root / "data/clean/weather/us.json"
            target.parent.mkdir(parents=True)
            target.write_text('{"previous":true}')
            with patch(
                "backend.collectors.weather.sync.Cache.get",
                side_effect=RuntimeError("offline"),
            ):
                self.assertEqual(sync(root, today=date(2024, 1, 2)), 1)
            self.assertEqual(json.loads(target.read_text()), {"previous": True})
            self.assertEqual(
                json.loads((root / "state/weather_sync.json").read_text())["status"],
                "error",
            )

    def test_matched_normal_subset_keeps_actual_and_reference_comparable(self):
        c = cfg()
        c["normal_years"] = [2023, 2023]
        sample = [dict(id="a", weight=4), dict(id="b", weight=1)]
        obs = {"a": {"2023-01-01": 9, "2024-01-01": 10}, "b": {"2024-01-01": 30}}
        row = regional_daily(sample, obs, c, date(2024, 1, 1))[0]
        self.assertEqual(row["reporting_coverage"], 1)
        self.assertEqual(row["normal_coverage"], 0.8)
        self.assertEqual(row["temperature"], 10)
        self.assertEqual(row["temperature_normal"], 9)
        self.assertEqual(row["temperature_anomaly"], 1)

    def test_successful_sync_skips_unchanged_daily_snapshot(self):
        from hashlib import sha256

        c = cfg()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "state").mkdir()
            (root / "config/weather_regions.json").write_text(json.dumps(c))
            config_hash = sha256(json.dumps(c, sort_keys=True).encode()).hexdigest()
            sid = "USW00000001"
            manifest = dict(
                config_hash=config_hash, regions={"us": [dict(id=sid, weight=1)]}
            )
            (root / "state/weather_stations.json").write_text(json.dumps(manifest))
            text = dly("TMAX", [100]) + "\n" + dly("TMIN", [0])
            fetched = "2024-01-01T12:00:00+00:00"
            with (
                patch(
                    "backend.collectors.weather.sync.Cache.get",
                    return_value=(text, {"sha256": "a" * 64, "checked_at": fetched}),
                ),
                patch("backend.collectors.weather.sync.storm_sync"),
            ):
                self.assertEqual(sync(root, today=date(2024, 1, 2)), 0)
                target = root / "data/clean/weather/us.json"
                first = target.stat().st_mtime_ns
                self.assertEqual(sync(root, today=date(2024, 1, 2)), 0)
                self.assertEqual(target.stat().st_mtime_ns, first)
                self.assertEqual(
                    json.loads(target.read_text())["points"][0]["temperature"], 5
                )
                self.assertEqual(json.loads(target.read_text())["fetched_at"], fetched)
                self.assertEqual(
                    json.loads((root / "state/weather_sync.json").read_text())[
                        "regions"
                    ]["us"]["last_success"],
                    fetched,
                )

    def test_single_station_download_failure_keeps_fixed_denominator_and_other_reports(
        self,
    ):
        from hashlib import sha256

        c = cfg()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "state").mkdir()
            (root / "config/weather_regions.json").write_text(json.dumps(c))
            sample = [
                dict(id="USW00000001", weight=9),
                dict(id="USW00000002", weight=1),
            ]
            (root / "state/weather_stations.json").write_text(
                json.dumps(
                    dict(
                        config_hash=sha256(
                            json.dumps(c, sort_keys=True).encode()
                        ).hexdigest(),
                        regions={"us": sample},
                    )
                )
            )
            text = dly("TMAX", [100]) + "\n" + dly("TMIN", [0])

            def download(url, *args):
                if "USW00000002" in url:
                    raise RuntimeError("station offline")
                return text, {"sha256": "a" * 64}

            with (
                patch(
                    "backend.collectors.weather.sync.Cache.get", side_effect=download
                ),
                patch("backend.collectors.weather.sync.storm_sync"),
            ):
                self.assertEqual(sync(root, today=date(2024, 1, 2)), 1)
            data = json.loads((root / "data/clean/weather/us.json").read_text())
            self.assertEqual(data["points"][0]["coverage"], 0.9)
            self.assertEqual(data["points"][0]["station_count"], 1)
            self.assertEqual(data["points"][0]["temperature"], 5)
            self.assertEqual(data["stations"], sample)
            self.assertIsNone(data["inputs"]["USW00000002"])
            self.assertTrue(data["refresh_errors"])

    def test_supplemental_config_change_does_not_reselect_ghcn_stations(self):
        from hashlib import sha256

        old_cfg = cfg()
        c = {**old_cfg, "supplemental": {"enabled": False, "regions": []}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "state").mkdir()
            (root / "config/weather_regions.json").write_text(json.dumps(c))
            sample = [dict(id="USW00000001", weight=1)]
            (root / "state/weather_stations.json").write_text(
                json.dumps(
                    dict(
                        config_hash=sha256(
                            json.dumps(old_cfg, sort_keys=True).encode()
                        ).hexdigest(),
                        regions={"us": sample},
                    )
                )
            )
            target = root / "data/clean/weather/us.json"
            target.parent.mkdir(parents=True)
            target.write_text(json.dumps(dict(config=old_cfg)))
            text = dly("TMAX", [100]) + "\n" + dly("TMIN", [0])
            with (
                patch(
                    "backend.collectors.weather.sync.select_stations",
                    side_effect=AssertionError("must retain selection"),
                ),
                patch(
                    "backend.collectors.weather.sync.Cache.get",
                    return_value=(text, {"sha256": "a" * 64}),
                ),
                patch("backend.collectors.weather.sync.storm_sync"),
            ):
                self.assertEqual(sync(root, today=date(2024, 1, 2)), 0)
            self.assertEqual(json.loads(target.read_text())["stations"], sample)

    def test_final_storm_replaces_all_preliminary_records(self):
        class FakeCache:
            def get(self, url, *args):
                if url.endswith("data/"):
                    text = '<a href="/data/hurdat/hurdat2-1851-2024-01012025.txt">archive</a>'
                elif "hurdat2" in url:
                    text = "AL012024, TEST, 1,\n20240901, 0600, , TS, 28.0N, 90.0W, 50, 990, 0, 0"
                elif url.endswith("/btk/"):
                    text = 'Index of <a href="bal012024.dat">storm</a>'
                else:
                    text = "AL, 01, 2024090103, , BEST, 0, 280N, 900W, 45, 992, TS"
                return text, dict(url=url, sha256="a" * 64)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            storm_sync(root, FakeCache(), cfg(), date(2024, 10, 1))
            data = json.loads((root / "data/clean/weather/storms.json").read_text())
            self.assertEqual(len(data["points"]), 1)
            self.assertEqual(data["points"][0]["kind"], "post_analysis_best_track")
            self.assertEqual(data["points"][0]["raw_sha256"], "a" * 64)

    def test_config_and_nonfinite_validation(self):
        c = cfg()
        validate_config(c)
        c["base_c"] = float("nan")
        with self.assertRaises(ValueError):
            validate_config(c)
        rows = regional_daily(
            [stations()[0]], {"a": {"2024-01-01": 10}}, cfg(), date(2024, 1, 1)
        )
        bad = copy.deepcopy(rows)
        bad[0]["hdd"] = float("inf")
        with self.assertRaises(ValueError):
            validate_snapshot(dict(points=bad))


class WeatherReviewTests(unittest.TestCase):
    def test_atcf_minutes_and_cross_year_storm_identity(self):
        a = "AL, 01, 2025010100, 00, BEST, 0, 280N, 900W, 85, 970, HU"
        b = a.replace(", 00, BEST", ", 30, BEST")
        points = parse_atcf(a + "\n" + b, storm_id="AL012024")
        self.assertEqual(len(points), 2)
        self.assertEqual(points[1]["time"], "2025-01-01T00:30:00Z")
        self.assertEqual({p["id"] for p in points}, {"AL012024"})
        with self.assertRaises(ValueError):
            parse_atcf(a.replace(", 00, BEST", ", 75, BEST"))

    def test_pipeline_cannot_bypass_failed_weather_validator(self):
        from backend.markets.energy.sync import sync as energy_sync
        from backend.markets.energy.adapters import Dataset
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "state/weather_sync.json").write_text(
                json.dumps({"status": "ok", "regions": {"us": {"status": "ok"}}})
            )
            loader = Mock(
                side_effect=AssertionError("Failed validation must prevent loading")
            )
            dataset = Dataset("NOAA Weather", "us", "unused.json", loader)
            failures = [("NOAA Weather", "weather/validate.py", 1)]
            with (
                patch("backend.markets.energy.sync.run_sources", return_value=failures),
                patch("backend.markets.energy.sync.datasets", return_value=[dataset]),
                patch("builtins.print"),
            ):
                self.assertTrue(energy_sync(root))
            loader.assert_not_called()
            catalog = published.catalog(root)
            self.assertEqual(catalog["series"], [])
            self.assertTrue(
                any(
                    r["dataset"] == "us" and r["status"] == "error"
                    for r in catalog["sync_runs"]
                )
            )

    def test_missing_calendar_rows_and_empty_snapshot_rejected(self):
        with self.assertRaises(ValueError):
            validate_snapshot({"points": []})
        rows = regional_daily(
            [stations()[0]],
            {"a": {"2024-01-01": 10, "2024-01-03": 10}},
            cfg(),
            date(2024, 1, 3),
        )
        with self.assertRaises(ValueError):
            validate_snapshot({"points": [rows[0], rows[2]]})

    def test_adapter_enforces_validation_even_if_collection_health_is_ok(self):
        data = dict(
            region=cfg()["regions"][0],
            config=cfg(),
            config_hash="a" * 64,
            stations=stations(),
            inputs={},
            points=[],
        )
        with self.assertRaises(ValueError):
            list(load(json.dumps(data).encode()))

    def test_station_reselection_changes_series_identity(self):
        points = regional_daily(
            [stations()[0]], {"a": {"2024-01-01": 10}}, cfg(), date(2024, 1, 1)
        )
        data = dict(
            region=cfg()["regions"][0],
            config=cfg(),
            config_hash="a" * 64,
            stations=stations(),
            inputs={},
            points=points,
        )
        before = next(load(json.dumps(data).encode()))[0].id
        data["stations"][0]["id"] = "replacement"
        after = next(load(json.dumps(data).encode()))[0].id
        self.assertNotEqual(before, after)

    def test_collection_settings_do_not_change_series_identity_but_coordinates_do(self):
        points = regional_daily(
            [stations()[0]], {"a": {"2024-01-01": 10}}, cfg(), date(2024, 1, 1)
        )
        data = dict(
            region=cfg()["regions"][0],
            config=cfg(),
            config_hash="old",
            stations=stations(),
            inputs={},
            points=points,
        )
        before = next(load(json.dumps(data).encode()))[0].id
        data["config"]["supplemental"] = {"enabled": True, "regions": []}
        data["config"]["start_date"] = "2023-01-01"
        data["config_hash"] = "new"
        self.assertEqual(next(load(json.dumps(data).encode()))[0].id, before)
        data["stations"][0]["latitude"] = 40
        self.assertNotEqual(next(load(json.dumps(data).encode()))[0].id, before)

    def test_conflicting_shared_cadb_station_coordinates_rejected(self):
        c = json.loads((ROOT / "config/weather_regions.json").read_text())
        sample = c["supplemental"]["regions"][0]["stations"][0]
        c["supplemental"]["regions"].append(
            dict(
                id="test-cadb",
                bbox=[-180, -90, 180, 90],
                stations=[
                    {**sample, "latitude": sample["latitude"] + 0.01},
                    c["supplemental"]["regions"][0]["stations"][1],
                ],
            )
        )
        with self.assertRaisesRegex(ValueError, "Conflicting CADB"):
            validate_config(c)

    def test_invalid_storm_time_and_hemisphere_rejected(self):
        with self.assertRaises(ValueError):
            parse_atcf("AL, 01, 2024090199, , BEST, 0, 280N, 900W, 85, 970, HU")
        with self.assertRaises(ValueError):
            parse_hurdat(
                "AL012024, TEST, 1,\n20240901, 0661, , TS, 28.0N, 90.0W, 50, 990, 0, 0"
            )
        with self.assertRaises(ValueError):
            parse_hurdat(
                "AL012024, TEST, 1,\n20240901, 0600, , TS, 28.0Q, 90.0W, 50, 990, 0, 0"
            )

    def test_validator_rejects_missing_configured_snapshots(self):
        from backend.collectors.weather.validate import validate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/weather_regions.json").write_text(json.dumps(cfg()))
            with self.assertRaises(FileNotFoundError):
                validate(root)


class WeatherStormResilienceTests(unittest.TestCase):
    def test_archive_outage_still_commits_recent_track_and_preserves_final_history(
        self,
    ):
        class FakeCache:
            def get(self, url, *args):
                if url.endswith("data/"):
                    raise RuntimeError("archive unavailable")
                if url.endswith("/btk/"):
                    text = 'Index of <a href="bal022024.dat">storm</a>'
                else:
                    text = "AL, 02, 2024090103, , BEST, 0, 280N, 900W, 45, 992, TS"
                return text, dict(url=url, sha256="a" * 64)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data/clean/weather/storms.json"
            path.parent.mkdir(parents=True)
            historical = parse_hurdat(
                "AL012024, TEST, 1,\n20240901, 0600, , TS, 28.0N, 90.0W, 50, 990, 0, 0"
            )
            path.write_text(json.dumps(dict(points=historical)))
            errors = storm_sync(root, FakeCache(), cfg(), date(2024, 10, 1))
            self.assertIn("archive unavailable", errors[0])
            points = json.loads(path.read_text())["points"]
            self.assertEqual({p["id"] for p in points}, {"AL012024", "AL022024"})
            self.assertEqual(
                next(p for p in points if p["id"] == "AL012024")["kind"],
                "post_analysis_best_track",
            )


if __name__ == "__main__":
    unittest.main()
