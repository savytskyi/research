"""Activity semantics, strict geography, completeness and failure retention."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from backend.collectors.aviation.activity import load, eurocontrol_load
from backend.collectors.aviation.activity_sync import sync, ec_rows, qatar_rows, commit
from backend.collectors.aviation.indicators import indicators
from backend.markets.energy.models import Observation
from tests import energy_published as published


def row(day="2026-10-01", value=100):
    return {
        "traffic": {
            "rankingCategory": "network",
            "date": day + "T00:00:00+00:00",
            "sync": {
                "dataType": "network-wide",
                "syncDate": day + "T00:00:00+00:00",
                "appUpdated": "2026-10-10T00:00:00+00:00",
            },
        },
        "networkType": "total",
        "dateRange": "DY",
        "value": value,
    }


def sg(value="100", extra=True):
    return {
        "Data": {
            "id": "M650031",
            "frequency": "Monthly",
            "row": [
                {
                    "rowText": "Aircraft Departures",
                    "uoM": "Number",
                    "columns": [
                        {"key": "1988 Dec", "value": "20"},
                        {"key": "1989 Jan", "value": "30"},
                        {"key": "2026 Aug", "value": value},
                    ]
                    if extra
                    else [{"key": "2026 Aug", "value": value}],
                },
                {
                    "rowText": "Total Passengers",
                    "uoM": "Number",
                    "columns": [{"key": "2026 Aug", "value": "9000000"}],
                },
            ],
        }
    }


class ActivityTests(unittest.TestCase):
    def test_singapore_uses_aircraft_only_and_changi_history(self):
        s, points = list(
            load(
                json.dumps(
                    {
                        "schema_version": 1,
                        "source": "SingStat",
                        "retrieved_at": "2026-10-10",
                        "payload": sg(),
                    }
                )
            )
        )[0]
        self.assertEqual((s.facility, s.country, s.unit), ("WSSS", "SG", "departures"))
        self.assertEqual([p.value for p in points], [30, 100])
        self.assertEqual(points[0].period, "1989-01-01")
        with self.assertRaises(ValueError):
            list(
                load(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "source": "SingStat",
                            "retrieved_at": "2026-10-10",
                            "payload": sg("-1"),
                        }
                    )
                )
            )

    def test_qatar_uses_passenger_aircraft_movements_and_licence(self):
        b = {
            "schema_version": 1,
            "source": "Qatar CAA",
            "retrieved_at": "2026-10-10",
            "source_metadata": {
                "metas": {
                    "default": {
                        "license_url": "https://creativecommons.org/licenses/by/4.0/"
                    }
                }
            },
            "payload": {
                "total_count": 1,
                "results": [
                    {
                        "year": "2024",
                        "month": "January",
                        "aircraft_movement": 100,
                        "number_of_passengers": 1000000,
                    }
                ],
            },
        }
        s, points = list(load(json.dumps(b)))[0]
        self.assertEqual(
            (s.facility, s.country, s.frequency), ("OTHH", "QA", "monthly")
        )
        self.assertEqual(points[0].value, 100)
        b["source_metadata"]["metas"]["default"]["license_url"] = "restricted"
        with self.assertRaises(ValueError):
            list(load(json.dumps(b)))

    def test_qatar_long_layout_uses_the_aircraft_movement_indicator(self):
        # data.gov.qa since 2026-12: one row per (year, month, indicator) with a value column.
        b = {
            "schema_version": 1,
            "source": "Qatar CAA",
            "retrieved_at": "2026-12-08",
            "source_metadata": {
                "metas": {
                    "default": {
                        "license_url": "https://creativecommons.org/licenses/by/4.0/"
                    }
                }
            },
            "payload": {
                "total_count": 3,
                "results": [
                    {
                        "year": "2024",
                        "month": "April",
                        "indicator": "Aircraft Movement",
                        "value": 22262.0,
                    },
                    {
                        "year": "2024",
                        "month": "April",
                        "indicator": "Air Cargo Mail",
                        "value": 200778744.36,
                    },
                    {
                        "year": "2024",
                        "month": "April",
                        "indicator": "Number of Passengers",
                        "value": 4301236.0,
                    },
                ],
            },
        }
        s, points = list(load(json.dumps(b)))[0]
        self.assertEqual([(p.period, p.value) for p in points], [("2024-04-01", 22262)])

    def test_ec_revised_day_republished_later_keeps_the_latest_publication(self):
        # 2025-12-31 was republished with syncDate 2026-11-19; the API filters on syncDate.
        revised = row("2025-12-31", 22500)
        revised["traffic"]["sync"]["syncDate"] = "2026-11-19T00:00:00+00:00"
        data = [row("2025-12-31", 22403), row("2026-01-01", 22950), revised]
        rows = ec_rows(
            "2025-12-01",
            "2026-12-07",
            lambda *a: {"meta": {"totalItems": 3, "currentPage": 1}, "data": data},
        )
        self.assertEqual(
            [(r["traffic"]["date"][:10], r["value"]) for r in rows],
            [("2025-12-31", 22500), ("2026-01-01", 22950)],
        )
        envelope = {
            "rows": rows,
            "retrieved_at": "2026-12-08",
            "rights_reference": "test fixture only",
            "allow_derived_indicators": True,
        }
        self.assertEqual(
            [p.value for p in list(eurocontrol_load(envelope))[0][1]], [22500, 22950]
        )
        early = row("2026-01-02")
        early["traffic"]["sync"]["syncDate"] = (
            "2026-01-01T00:00:00+00:00"  # before its own day
        )
        with self.assertRaises(ValueError):
            list(eurocontrol_load(dict(envelope, rows=[early])))

    def test_ec_actual_totals_reject_curves_overlap_and_rights(self):
        envelope = {
            "rows": [row()],
            "retrieved_at": "2026-10-10",
            "rights_reference": "test fixture only",
            "allow_derived_indicators": True,
        }
        s, points = list(eurocontrol_load(envelope))[0]
        self.assertEqual((s.country, s.region, s.frequency), (None, "Europe", "daily"))
        self.assertEqual(points[0].metadata["availability_date"], "2026-10-10")
        for bad in [
            dict(envelope, rights_reference=""),
            dict(envelope, allow_derived_indicators=False),
            dict(envelope, rows=[row(), row()]),
            dict(envelope, rows=[row(value=100.1429)]),
        ]:
            with self.assertRaises(ValueError):
                list(eurocontrol_load(bad))
        r = row()
        r["traffic"]["sync"]["dataType"] = "state-specific"
        with self.assertRaises(ValueError):
            list(eurocontrol_load(dict(envelope, rows=[r])))

    def test_ec_pagination_and_filters(self):
        def fetch(url, params):
            self.assertEqual(params["traffic.sync.dataType"], "network-wide")
            self.assertEqual(params["dateRange"], "DY")
            return {"meta": {"totalItems": 1, "currentPage": 1}, "data": [row()]}

        self.assertEqual(len(ec_rows("2026-10-01", "2026-10-09", fetch)), 1)
        with self.assertRaises(ValueError):
            ec_rows("2026-10-02", "2026-10-09", fetch)
        with self.assertRaises(ValueError):
            ec_rows(
                "2026-10-01",
                "2026-10-09",
                lambda *a: {
                    "meta": {"totalItems": 2, "currentPage": 1},
                    "data": [row()],
                },
            )

    def test_validation_fails_promptly_for_cloud_placeholder_without_reading(self):
        from types import SimpleNamespace
        from backend.collectors.aviation.activity_validate import validate_snapshot

        with (
            patch(
                "backend.collectors.aviation.activity_validate.Path.stat",
                return_value=SimpleNamespace(st_flags=0x40000000),
            ),
            patch(
                "backend.collectors.aviation.activity_validate.Path.read_bytes"
            ) as read,
        ):
            with self.assertRaisesRegex(OSError, "iCloud placeholder"):
                validate_snapshot(Path("/tmp"), "fixture", {"sha256": "unused"})
            read.assert_not_called()

    def test_selected_activity_discovery_skips_unrelated_snapshots(self):
        from backend.markets.energy.adapters import datasets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            activity = root / "data/clean/aviation/activity"
            activity.mkdir(parents=True)
            (activity / "europe_daily.json").write_text(
                "source identity comes from state"
            )
            (activity / "LTFM.json").write_text("unreadable unrelated snapshot")
            gie = root / "data/clean/gie"
            gie.mkdir(parents=True)
            (gie / "broken.json").write_text("invalid unrelated snapshot")
            (root / "state/aviation_activity.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "europe_daily": {
                                "source": "EUROCONTROL",
                                "sha256": "fixture",
                            },
                            "LTFM": {
                                "source": "Eurostat airports",
                                "sha256": "fixture",
                            },
                        }
                    }
                )
            )
            jobs = datasets(root, sources={"EUROCONTROL"})
            self.assertEqual(
                [(d.source, d.name) for d in jobs], [("EUROCONTROL", "europe_daily")]
            )

    def test_full_discovery_uses_gie_state_without_opening_its_snapshot(self):
        from backend.markets.energy.adapters import datasets

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            gie = root / "data/clean/gie"
            gie.mkdir(parents=True)
            (gie / "fixture.json").write_text("must not be opened during discovery")
            (root / "state/gie_sync.json").write_text(
                json.dumps({"files": {"fixture": {"entity": {"platform": "agsi"}}}})
            )
            jobs = datasets(root)
            self.assertIn(("GIE AGSI", "fixture"), [(d.source, d.name) for d in jobs])

    def test_cloud_airport_snapshot_does_not_block_enabled_daily_collection(self):
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "state").mkdir()
            activity = root / "data/clean/aviation/activity"
            activity.mkdir(parents=True)
            cloud = activity / "LTFM.json"
            cloud.write_text("must not be read")
            cfg = {
                "schema_version": 1,
                "airports": [
                    {
                        "icao": "LTFM",
                        "country": "TR",
                        "name": "Istanbul",
                        "source": "Eurostat airports",
                        "code": "TR_LTFM",
                    },
                    {
                        "icao": "WSSS",
                        "country": "SG",
                        "name": "Changi",
                        "source": "SingStat",
                        "code": "M650031",
                    },
                ],
                "canada_weekly": False,
                "eurocontrol": {
                    "enabled": True,
                    "rights_reference": "Personal use",
                    "allow_derived_indicators": True,
                    "start": "2026-10-01",
                    "revision_overlap_days": 35,
                },
            }
            (root / "config/aviation_activity.json").write_text(json.dumps(cfg))
            (root / "state/aviation_activity.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "LTFM": {
                                "source": "Eurostat airports",
                                "status": "ok",
                                "sha256": "previous-valid-checksum",
                            }
                        }
                    }
                )
            )
            original_stat = Path.stat

            def inspect(path, *args, **kwargs):
                return (
                    SimpleNamespace(st_flags=0x40000000)
                    if path == cloud
                    else original_stat(path, *args, **kwargs)
                )

            def fetch(url, params):
                if "singstat" in url:
                    return sg()
                self.assertIn("eurocontrol", url)
                return {"meta": {"totalItems": 1, "currentPage": 1}, "data": [row()]}

            with patch("backend.collectors.aviation.activity_sync.Path.stat", inspect):
                self.assertTrue(sync(root, fetch=fetch, end="2026-10-01"))
            state = json.loads((root / "state/aviation_activity.json").read_text())
            self.assertEqual(state["files"]["europe_daily"]["status"], "ok")
            self.assertEqual(state["files"]["WSSS"]["status"], "ok")
            self.assertEqual(state["files"]["LTFM"]["status"], "error")
            self.assertEqual(
                state["files"]["LTFM"]["sha256"], "previous-valid-checksum"
            )
            self.assertEqual(cloud.read_text(), "must not be read")

    def test_canada_activity_is_not_blocked_by_same_agency_production_health(self):
        from backend.markets.energy.adapters import Dataset
        from backend.markets.energy.sync import sync as normalize

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "state/aviation_activity.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "canada_weekly": {
                                "source": "Statistics Canada",
                                "status": "ok",
                            }
                        }
                    }
                )
            )
            (root / "state/official_production.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "canada_production": {
                                "source": "Statistics Canada",
                                "status": "error",
                            }
                        }
                    }
                )
            )
            jobs = [
                Dataset(
                    "Statistics Canada",
                    "canada_weekly",
                    "data/clean/aviation/activity/canada_weekly.json",
                    load,
                ),
                Dataset(
                    "Statistics Canada",
                    "canada_production",
                    "data/clean/official_production/canada_production.json",
                    load,
                ),
            ]
            with (
                patch("backend.markets.energy.sync.datasets", return_value=jobs),
                patch("backend.markets.energy.sync.Store") as store,
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
            ):
                self.assertTrue(
                    normalize(
                        root, normalize_only=True, only_sources={"Statistics Canada"}
                    )
                )
                store.return_value.ingest.assert_called_once()
                self.assertEqual(
                    store.return_value.ingest.call_args.args[:2],
                    ("Statistics Canada", "canada_weekly"),
                )

    def test_enabled_personal_eurocontrol_backfill_and_incremental_revisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            config = {
                "schema_version": 1,
                "airports": [],
                "canada_weekly": False,
                "eurocontrol": {
                    "enabled": True,
                    "rights_reference": "Personal non-commercial use; no redistribution",
                    "allow_derived_indicators": True,
                    "start": "2026-10-01",
                    "revision_overlap_days": 35,
                },
            }
            (root / "config/aviation_activity.json").write_text(json.dumps(config))
            calls = []
            rows = [row("2026-10-01"), row("2026-10-02")]

            def fetch(url, params):
                calls.append(params)
                return {
                    "meta": {"totalItems": len(rows), "currentPage": 1},
                    "data": rows,
                }

            self.assertFalse(
                sync(
                    root,
                    full=True,
                    end="2026-10-02",
                    fetch=fetch,
                    only=["europe_daily"],
                )
            )
            self.assertEqual(calls[-1]["traffic.sync.syncDate[after]"], "2026-10-01")
            rows = [row("2026-10-01"), row("2026-10-02", 110), row("2026-10-03", 120)]
            self.assertFalse(
                sync(root, end="2026-10-03", fetch=fetch, only=["europe_daily"])
            )
            self.assertEqual(calls[-1]["traffic.sync.syncDate[after]"], "2026-08-28")
            snapshot = root / "data/clean/aviation/activity/europe_daily.json"
            series, points = list(load(snapshot.read_bytes()))[0]
            self.assertEqual([p.value for p in points], [100, 110, 120])
            self.assertEqual((series.country, series.region), (None, "Europe"))
            state = json.loads((root / "state/aviation_activity.json").read_text())
            self.assertEqual(state["eurocontrol"]["status"], "enabled")
            self.assertEqual(
                state["files"]["europe_daily"]["last_period"], "2026-10-03"
            )
            before = snapshot.read_bytes()
            self.assertTrue(
                sync(
                    root,
                    end="2026-10-03",
                    fetch=lambda *args: (_ for _ in ()).throw(ValueError("outage")),
                    only=["europe_daily"],
                )
            )
            self.assertEqual(snapshot.read_bytes(), before)

    def test_calendar_totals_partial_month_leap_day_and_missing_zero(self):
        points = [
            Observation(f"2024-02-{i:02}", 0 if i == 1 else 10, 10, "count", {})
            for i in range(1, 30)
        ]
        result = indicators(points, "daily")
        self.assertEqual(result["aggregates"]["monthly"][0]["value"], 280)
        self.assertEqual(result["points"][-1]["average7"], 10)
        self.assertIsNone(result["points"][-1]["yoy"])
        missing = indicators(points[1:], "daily")
        self.assertIsNone(missing["aggregates"]["monthly"][0]["value"])
        self.assertEqual(missing["aggregates"]["monthly"][0]["reported_days"], 28)
        self.assertIsNone(result["aggregates"]["weekly"][0]["value"])
        bad = indicators(points[:-1], "daily")
        self.assertIsNone(bad["aggregates"]["monthly"][0]["value"])

    def test_entire_missing_month_stays_a_null_aggregate(self):
        points = [
            Observation("2024-01-31", 10, 10, "count", {}),
            Observation("2024-03-01", 10, 10, "count", {}),
        ]
        rows = indicators(points, "daily")["aggregates"]["monthly"]
        self.assertEqual(
            [r["date"] for r in rows], ["2024-01-01", "2024-02-01", "2024-03-01"]
        )
        self.assertIsNone(rows[1]["value"])
        self.assertEqual(rows[1]["reported_days"], 0)
        self.assertEqual(rows[1]["expected_days"], 29)

    def test_daily_and_complete_weekly_activity_changes(self):
        from datetime import date, timedelta

        points = [
            Observation(
                (date(2026, 1, 5) + timedelta(days=i)).isoformat(),
                100 if i < 7 else 120,
                100 if i < 7 else 120,
                "count",
                {},
            )
            for i in range(14)
        ]
        result = indicators(points, "daily")
        self.assertAlmostEqual(result["points"][7]["change"], 20)
        self.assertAlmostEqual(result["points"][-1]["weekly_change"], 20)
        self.assertAlmostEqual(result["aggregates"]["weekly"][1]["change"], 20)
        missing = indicators(points[:2] + points[3:], "daily")
        self.assertIsNone(missing["points"][-1]["weekly_change"])
        self.assertIsNone(missing["aggregates"]["weekly"][1]["change"])

    def test_weekly_yoy_uses_52_weeks(self):
        points = [
            Observation("2025-10-04", 100, 100, "count", {}),
            Observation("2026-10-03", 120, 120, "count", {}),
        ]
        self.assertAlmostEqual(indicators(points, "weekly")["points"][-1]["yoy"], 20)

    def test_weekly_2019_baseline_matches_iso_week_and_annual_has_no_seasonality(self):
        points = [
            Observation("2019-10-05", 100, 100, "count", {}),
            Observation("2026-10-03", 120, 120, "count", {}),
        ]
        self.assertAlmostEqual(
            indicators(points, "weekly")["points"][-1]["versus2019"], 20
        )
        week53 = [Observation("2020-12-31", 120, 120, "count", {})]
        self.assertIsNone(indicators(week53, "weekly")["points"][0]["versus2019"])
        annual = [
            Observation(f"{year}-01-01", 100, 100, "count", {})
            for year in range(2019, 2026)
        ]
        result = indicators(annual, "annual")["points"][-1]
        self.assertIsNone(result["normal"])
        self.assertIsNone(result["versus_normal"])
        self.assertEqual(result["yoy"], 0)

    def test_qatar_pagination_handles_more_than_100_months(self):
        calls = []

        def fetch(url, params):
            calls.append(params["offset"])
            return {
                "total_count": 101,
                "results": list(
                    range(params["offset"], min(101, params["offset"] + 100))
                ),
            }

        self.assertEqual(len(qatar_rows("fixture", fetch)["results"]), 101)
        self.assertEqual(calls, [0, 100])
        with self.assertRaises(ValueError):
            qatar_rows("fixture", lambda *args: {"total_count": 101, "results": [1]})

    def test_state_last_period_is_latest_numeric_not_trailing_null(self):
        payload = sg()
        payload["Data"]["row"][0]["columns"].append({"key": "2026 Sep", "value": "na"})
        with tempfile.TemporaryDirectory() as tmp:
            state = commit(
                Path(tmp),
                "WSSS",
                {
                    "schema_version": 1,
                    "source": "SingStat",
                    "retrieved_at": "2026-10-10",
                    "payload": payload,
                },
                {},
            )
            self.assertEqual(state["last_period"], "2026-08-01")

    def test_corrupt_snapshot_does_not_abort_discovery_or_block_valid_sibling(self):
        import hashlib
        from backend.markets.energy.adapters import datasets
        from backend.markets.energy.sync import sync as normalize

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            directory = root / "data/clean/aviation/activity"
            directory.mkdir(parents=True)
            content = json.dumps(
                {
                    "schema_version": 1,
                    "source": "SingStat",
                    "retrieved_at": "2026-10-10",
                    "payload": sg(),
                }
            ).encode()
            (directory / "WSSS.json").write_bytes(content)
            (directory / "BROKEN.json").write_text("{invalid json")
            (root / "state/aviation_activity.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "WSSS": {
                                "source": "SingStat",
                                "status": "ok",
                                "sha256": hashlib.sha256(content).hexdigest(),
                            },
                            "BROKEN": {
                                "source": "Eurostat airports",
                                "status": "ok",
                                "sha256": "wrong",
                            },
                        }
                    }
                )
            )
            jobs = [d for d in datasets(root) if "/aviation/activity/" in d.path]
            self.assertEqual(len(jobs), 2)
            failure = [("Aviation activity", "aviation/activity_validate.py", 1)]
            with (
                patch("backend.markets.energy.sync.run_sources", return_value=failure),
                patch("backend.markets.energy.sync.datasets", return_value=jobs),
                patch("backend.markets.energy.sync.Store") as store,
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
            ):
                self.assertTrue(normalize(root))
                store.return_value.ingest.assert_called_once()
                self.assertEqual(
                    store.return_value.ingest.call_args.args[:2], ("SingStat", "WSSS")
                )
            # Cached normalization also refuses checksum corruption.
            with (
                patch("backend.markets.energy.sync.datasets", return_value=jobs),
                patch("backend.markets.energy.sync.Store") as store,
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
            ):
                self.assertTrue(normalize(root, normalize_only=True))
                store.return_value.ingest.assert_called_once()

    def test_independent_sync_retains_valid_history_and_does_not_fetch_disabled_ec(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            config = {
                "schema_version": 1,
                "airports": [
                    {
                        "icao": "WSSS",
                        "country": "SG",
                        "name": "Changi",
                        "source": "SingStat",
                        "code": "M650031",
                    }
                ],
                "canada_weekly": False,
                "eurocontrol": {
                    "enabled": False,
                    "rights_reference": "",
                    "start": "2024-01-01",
                    "revision_overlap_days": 35,
                    "airports": [],
                },
            }
            (root / "config/aviation_activity.json").write_text(json.dumps(config))

            def fetch(url, params):
                self.assertIn("singstat", url)
                return sg()

            self.assertFalse(sync(root, fetch=fetch))
            path = root / "data/clean/aviation/activity/WSSS.json"
            before = path.read_bytes()
            self.assertTrue(sync(root, fetch=lambda *a, **k: sg(extra=False)))
            self.assertEqual(before, path.read_bytes())
            self.assertTrue(
                sync(
                    root,
                    fetch=lambda *a, **k: (_ for _ in ()).throw(ValueError("outage")),
                )
            )
            self.assertEqual(before, path.read_bytes())
            self.assertEqual(
                json.loads((root / "state/aviation_activity.json").read_text())[
                    "files"
                ]["WSSS"]["status"],
                "error",
            )

    def test_targeted_repair_keeps_unresolved_sibling_failure_in_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "state").mkdir()
            config = {
                "schema_version": 1,
                "airports": [
                    {
                        "icao": "WSSS",
                        "country": "SG",
                        "name": "Changi",
                        "source": "SingStat",
                        "code": "M650031",
                    }
                ],
                "canada_weekly": True,
                "eurocontrol": {
                    "enabled": False,
                    "start": "2024-01-01",
                    "revision_overlap_days": 35,
                },
            }
            (root / "config/aviation_activity.json").write_text(json.dumps(config))
            (root / "state/aviation_activity.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "canada_weekly": {
                                "source": "Statistics Canada",
                                "status": "error",
                                "detail": "outage",
                            }
                        }
                    }
                )
            )
            self.assertTrue(sync(root, fetch=lambda *args: sg(), only=["WSSS"]))
            state = json.loads((root / "state/aviation_activity.json").read_text())
            self.assertEqual(state["status"], "error")
            self.assertEqual(
                state["errors"], ["Statistics Canada/canada_weekly: outage"]
            )

    def test_registered_activity_validator_runs_after_partial_collection_failure(self):
        from backend.markets.energy.registry import SOURCE_PIPELINES, run_sources

        pipeline = next(p for p in SOURCE_PIPELINES if p.source == "Aviation activity")
        calls = []

        def run(step, timeout):
            calls.append(step)
            return int(step == pipeline.collect)

        failures = run_sources(run)
        self.assertIn(pipeline.validate, calls)
        self.assertEqual(failures, [("Aviation activity", pipeline.collect, 1)])

    def test_selected_publication_retains_other_immutable_history(self):
        from backend.markets.energy.store import Store
        from backend.markets.energy.models import Series
        from backend.markets.energy.publish import publish

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root)
            try:
                path = root / "other.json"
                path.write_text("{}")
                definition = Series(
                    "Fixture",
                    "oil",
                    "US",
                    "oil",
                    "crude",
                    "production",
                    "monthly",
                    "bbl/day",
                    "Other history",
                )
                loader = lambda content: [
                    (definition, [Observation("2024-01-01", 10, 10, "bbl/day", {})])
                ]
                self.assertTrue(store.ingest("Fixture", "oil", loader, path))
                original = publish(store)["series"][0]
                content = published.history(root, original)
                path.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "source": "SingStat",
                            "retrieved_at": "2026-10-10",
                            "payload": sg(),
                        }
                    )
                )
                self.assertTrue(store.ingest("SingStat", "WSSS", load, path))
                result = publish(store, sources={"SingStat"})
                self.assertEqual(len(result["series"]), 2)
                other = next(s for s in result["series"] if s["source"] == "Fixture")
                self.assertEqual(
                    other["sha256"], original["sha256"]
                )  # history fingerprint unchanged
                self.assertGreater(other["generation"], original["generation"])
                self.assertEqual(published.history(root, other), content)
                aviation = next(
                    s for s in result["series"] if s["source"] == "SingStat"
                )
                snapshot = published.history(root, aviation)
                self.assertIn("aviation_indicators", snapshot)
                self.assertEqual(aviation["aviation_coverage"]["geography"], "WSSS")
            finally:
                store.close()

    def test_normalization_keeps_successful_airport_when_another_fails(self):
        from backend.markets.energy.sync import sync as normalize
        from backend.markets.energy.adapters import Dataset

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "state/aviation_activity.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "WSSS": {"source": "SingStat", "status": "error"},
                            "LFPG": {
                                "source": "Eurostat airports",
                                "status": "ok",
                                "last_sync": "2026-10-10",
                            },
                        }
                    }
                )
            )
            jobs = [
                Dataset("SingStat", "WSSS", "WSSS.json", load),
                Dataset("Eurostat airports", "LFPG", "LFPG.json", load),
            ]
            with (
                patch("backend.markets.energy.sync.datasets", return_value=jobs),
                patch("backend.markets.energy.sync.Store") as store,
                patch(
                    "backend.markets.energy.sync.publish", return_value={"series": []}
                ),
            ):
                self.assertTrue(
                    normalize(
                        root,
                        normalize_only=True,
                        only_sources={"SingStat", "Eurostat airports"},
                    )
                )
                store.return_value.ingest.assert_called_once()
                self.assertEqual(
                    store.return_value.ingest.call_args.args[:2],
                    ("Eurostat airports", "LFPG"),
                )
                store.return_value.record_failure.assert_called_once()

    def test_airport_filter_never_becomes_national_or_passengers(self):
        from tests.test_aviation import eurostat_content

        b = json.loads(eurostat_content())["payload"]
        b["id"][b["id"].index("geo")] = "rep_airp"
        b["dimension"]["rep_airp"] = b["dimension"].pop("geo")
        b["dimension"]["rep_airp"]["category"]["index"] = {"FR_LFPG": 0}
        envelope = {
            "schema_version": 1,
            "source": "Eurostat airports",
            "retrieved_at": "2026-10-10",
            "payload": b,
            "airport": {
                "code": "FR_LFPG",
                "icao": "LFPG",
                "country": "FR",
                "name": "Paris",
            },
        }
        s, points = list(load(json.dumps(envelope)))[0]
        self.assertEqual(
            (s.facility, s.frequency, s.country), ("LFPG", "monthly", "FR")
        )
        self.assertEqual([p.value for p in points], [10, None, 30])
        from backend.markets.energy.store import Store

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "airport.json"
            path.write_text(json.dumps(envelope))
            store = Store(Path(tmp))
            try:
                self.assertTrue(store.ingest("Eurostat airports", "LFPG", load, path))
            finally:
                store.close()
        b["dimension"]["unit"]["category"]["index"] = {"PAS": 0}
        with self.assertRaises(ValueError):
            list(load(json.dumps(envelope)))


if __name__ == "__main__":
    unittest.main()
