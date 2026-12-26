import copy
from datetime import timedelta
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from shapely.geometry import box, mapping
from backend.collectors.monitoring import satellite_evidence as s
from backend.collectors.monitoring.registry import SOURCE_PIPELINES
from storage_seed import seed_text
from backend.storage.path_io import read_data_bytes, read_dataset_csv

from tests.synthetic_viirs import VIIRS_CSV

NOW = "2026-10-11T18:00:00+00:00"


def roi(geometry=None):
    return dict(
        id="abqaiq",
        name="Test vicinity",
        region_id="saudi_arabia",
        geometry=geometry or mapping(box(49.69, 25.92, 49.72, 25.95)),
        geometry_method="Test polygon",
        references=[{"url": "https://www.worldbank.org/"}],
    )


def config(r=None):
    return dict(
        rois=[r or roi()],
        firms_product="VIIRS_NOAA20_NRT",
        initial_days=45,
        max_requests=100,
        flare_workbook_url=s.FLARES,
    )


class SatelliteTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def meta(self, source, payload):
        return s.metadata(
            self.root,
            source,
            SimpleNamespace(content=payload),
            NOW,
            "https://example.com/public",
        )

    def thermal(self):
        data = VIIRS_CSV
        return s.parse_firms(
            data,
            roi(),
            self.meta("firms", data),
            "VIIRS_NOAA20_NRT",
            "2026-10-01",
            "2026-10-01",
        )

    def test_viirs_time_quality_frp_and_exact_polygon(self):
        rows = self.thermal()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["observed_at"], "2026-10-01T00:42:00+00:00")
        self.assertEqual(rows[0]["frp_mw"], "8.4")
        self.assertEqual(rows[2]["frp_mw"], "0.0")
        self.assertEqual({r["confidence"] for r in rows}, {"l", "n", "h"})
        self.assertTrue(
            all(r["source_class"] == "satellite_thermal_detection" for r in rows)
        )

    def test_error_bodies_bad_numbers_and_dates_fail_closed(self):
        raw = VIIRS_CSV
        for bad in (
            b"Invalid MAP_KEY",
            raw.replace(b"8.4", b"nan"),
            raw.replace(b"0042", b"2460"),
        ):
            with self.subTest(bad=bad[:20]), self.assertRaises(ValueError):
                s.parse_firms(
                    bad,
                    roi(),
                    self.meta("firms", bad),
                    "VIIRS_NOAA20_NRT",
                    "2026-10-01",
                    "2026-10-01",
                )
        with self.assertRaises(ValueError):
            s.parse_firms(
                raw,
                roi(),
                self.meta("firms", raw),
                "VIIRS_NOAA20_NRT",
                "2026-10-02",
                "2026-10-02",
            )

    def test_immutable_revisions_idempotence_and_geometry_versions(self):
        rows = self.thermal()
        ledger = s.add_revisions([], rows)
        self.assertEqual(s.add_revisions(ledger, rows), ledger)
        changed = copy.deepcopy(rows[0])
        changed["frp_mw"] = "12.0"
        changed["content_sha256"] = s.semantic_hash(changed)
        updated = s.add_revisions(ledger, [changed])
        self.assertEqual(
            updated[-1]["supersedes_revision_id"], ledger[0]["revision_id"]
        )
        self.assertEqual(len(s.latest(updated)), 3)
        raw = VIIRS_CSV
        other = s.parse_firms(
            raw,
            roi(mapping(box(49.68, 25.91, 49.73, 25.96))),
            self.meta("firms", raw),
            "VIIRS_NOAA20_NRT",
            "2026-10-01",
            "2026-10-01",
        )
        self.assertNotEqual(other[0]["record_id"], rows[0]["record_id"])

    def test_atomic_generations_integrity_and_last_good_survives_failure(self):
        tables = dict(
            observations=s.add_revisions([], self.thermal()), coverage=[], indicators=[]
        )
        s.publish(self.root, "firms", tables, NOW)
        self.assertEqual(s.read_tables(self.root, "firms"), tables)
        path = self.root / "data/clean/firms/current.json"
        previous = path.read_bytes()
        bad = copy.deepcopy(tables)
        bad["observations"][0]["frp_mw"] = "999"
        with self.assertRaises(ValueError):
            s.publish(self.root, "firms", bad, NOW)
        self.assertEqual(path.read_bytes(), previous)
        manifest = json.loads(previous)
        # Corrupt the stored table (DuckDB), not its CSV export: exports are never read back.
        seed_text(self.root / manifest["files"]["observations"]["path"], "tampered\n")
        with self.assertRaises(ValueError):
            s.read_tables(self.root, "firms")

    def test_missing_key_is_not_success_and_retains_snapshot(self):
        tables = dict(
            observations=s.add_revisions([], self.thermal()), coverage=[], indicators=[]
        )
        s.publish(self.root, "firms", tables, NOW)
        previous = (self.root / "data/clean/firms/current.json").read_bytes()
        with patch.dict("os.environ", {"FIRMS_MAP_KEY": ""}):
            self.assertEqual(s.sync(self.root, "firms", config(), now=NOW), 20)
        self.assertEqual(
            (self.root / "data/clean/firms/current.json").read_bytes(), previous
        )
        health = s.read_json(self.root / "state/firms_health.json")
        self.assertEqual(health["poll_status"], "permission_required")
        self.assertNotIn("last_success_at", health)

    def test_complete_queries_not_missing_days_form_count_baseline(self):
        rows = s.add_revisions([], self.thermal())
        end = (s.utc_timestamp(NOW) - timedelta(days=3)).date()
        coverage = [
            dict(
                roi_sha256=s.digest(roi()),
                product="VIIRS_NOAA20_NRT",
                date=(end - timedelta(days=i)).isoformat(),
                settled="true",
                detection_record_ids_json=json.dumps(
                    [r["record_id"] for r in rows] if i == 7 else []
                ),
            )
            for i in range(35)
        ]
        result = s.indicators(rows, coverage, [roi()], "VIIRS_NOAA20_NRT", NOW)[0]
        self.assertEqual(result["status"], "query_complete")
        self.assertEqual(result["baseline_count"], "2")  # low confidence excluded
        self.assertEqual(result["current_count"], "0")
        self.assertEqual(result["ratio"], "0.0")
        missing = s.indicators(rows, coverage[:-1], [roi()], "VIIRS_NOAA20_NRT", NOW)[0]
        self.assertEqual(missing["current_count"], "")
        self.assertEqual(missing["status"], "insufficient_query_history")
        self.assertEqual(
            s.indicators(rows, coverage, [roi()], "VIIRS_NOAA21_NRT", NOW)[0][
                "baseline_days"
            ],
            "0",
        )
        coverage[7]["detection_record_ids_json"] = (
            "[]"  # corrected provider response removes detections
        )
        corrected = s.indicators(rows, coverage, [roi()], "VIIRS_NOAA20_NRT", NOW)[0]
        self.assertEqual(corrected["baseline_count"], "0")
        self.assertEqual(corrected["ratio"], "")  # division by zero never infinity

    def test_firms_transport_key_is_not_written_and_budget_is_explicit(self):
        raw = VIIRS_CSV
        calls = []

        def fetch(url, **kwargs):
            calls.append(url)
            return SimpleNamespace(
                content=b"data_id,min_date,max_date\nVIIRS_NOAA20_NRT,2026-10-01,2026-10-01\n"
                if "data_availability" in url
                else raw
            )

        with patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}):
            self.assertEqual(
                s.sync(self.root, "firms", config(), fetch=fetch, now=NOW), 0
            )
        self.assertEqual(len(calls), 2)
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"TEST_SECRET", path.read_bytes())
        self.assertEqual(
            s.read_tables(self.root, "firms")["indicators"][0]["status"],
            "insufficient_query_history",
        )

    def test_budget_limit_is_partial_and_prepared_membership_tracks_removal(self):
        def fetch(*args, **kwargs):
            return SimpleNamespace(
                content=b"data_id,min_date,max_date\nVIIRS_NOAA20_NRT,2026-10-01,2026-10-01\n"
            )

        cfg = config()
        cfg["max_requests"] = 1
        with patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}):
            s.sync(self.root, "firms", cfg, fetch=fetch, now=NOW)
        self.assertEqual(
            s.read_json(self.root / "state/firms_health.json")["poll_status"], "partial"
        )
        rows = s.add_revisions([], self.thermal())
        s.publish(
            self.root, "firms", dict(observations=rows, coverage=[], indicators=[]), NOW
        )
        m = s.read_json(self.root / "data/clean/firms/current.json")
        prepared = read_dataset_csv(
            self.root / m["files"]["display_observations"]["path"]
        )
        self.assertEqual(
            set(prepared.collection_membership), {"historical_not_in_latest_query"}
        )

    def test_sync_all_registration_and_geography_config(self):
        registered = {r.source for r in SOURCE_PIPELINES}
        self.assertTrue(set(s.SOURCES) <= registered)
        cfg = config()
        self.assertEqual(
            [r["id"] for r in s.regions(self.root, cfg)], [r["id"] for r in cfg["rois"]]
        )

    def test_header_checks_include_empty_tables(self):
        s.publish(
            self.root, "firms", dict(observations=[], coverage=[], indicators=[]), NOW
        )
        path = self.root / "data/clean/firms/current.json"
        manifest = s.read_json(path)
        entry = manifest["files"]["indicators"]
        seed_text(self.root / entry["path"], "wrong_header\n")
        entry["sha256"] = s.digest(read_data_bytes(self.root / entry["path"]))
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "header"):
            s.read_tables(self.root, "firms")

    def test_sensor_and_processing_stream_are_checked(self):
        raw = VIIRS_CSV
        for bad in (raw.replace(b"N20", b"N21"), raw.replace(b"2.0NRT", b"2.0")):
            with self.assertRaises(ValueError):
                s.parse_firms(
                    bad,
                    roi(),
                    self.meta("firms", bad),
                    "VIIRS_NOAA20_NRT",
                    "2026-10-01",
                    "2026-10-01",
                )

    def test_provisional_urt_rows_in_nrt_feed_are_skipped_not_fatal(self):
        raw = VIIRS_CSV
        nrt = s.parse_firms(
            raw,
            roi(),
            self.meta("firms", raw),
            "VIIRS_NOAA20_NRT",
            "2026-10-01",
            "2026-10-01",
        )
        header, *lines = raw.decode().splitlines(keepends=True)
        mixed = (
            header + "".join(lines) + lines[0].replace("2.0NRT", "2.1URT")
        ).encode()
        rows = s.parse_firms(
            mixed,
            roi(),
            self.meta("firms", mixed),
            "VIIRS_NOAA20_NRT",
            "2026-10-01",
            "2026-10-01",
        )
        self.assertEqual(len(rows), len(nrt))
        self.assertTrue(all("NRT" in r["processing_version"] for r in rows))

    def test_latest_workbook_discovery_is_official_and_unambiguous(self):
        html = f'<a href="{s.FLARES}">2012–2025 Individual Flare Location</a><a href="https://example.com/new-2030.xlsx">Individual flare</a>'
        self.assertEqual(s.discover_flare_workbook(html), s.FLARES)
        with self.assertRaises(ValueError):
            s.discover_flare_workbook(
                '<a href="https://example.com/individual-flare-2030.xlsx">Individual flare</a>'
            )
        newer = s.FLARES.replace("2012-2025.xlsx", "2012-2026.xlsx")
        self.assertEqual(
            s.discover_flare_workbook(
                html + f'<a href="{newer}">Individual Flare 2026</a>'
            ),
            newer,
        )

    def test_config_changed_polygons_are_excluded_from_browser(self):
        ledger = s.add_revisions([], self.thermal())
        s.publish(
            self.root,
            "firms",
            dict(observations=ledger, coverage=[], indicators=[]),
            NOW,
            active_rois={"new_geometry"},
        )
        manifest = s.read_json(self.root / "data/clean/firms/current.json")
        self.assertTrue(
            read_dataset_csv(
                self.root / manifest["files"]["display_observations"]["path"]
            ).empty
        )
        self.assertEqual(len(s.read_tables(self.root, "firms")["observations"]), 3)

    def test_indicator_owner_and_nonfinite_values_are_rejected(self):
        rows = s.add_revisions([], self.thermal())
        indicator = s.indicators(rows, [], [roi()], "VIIRS_NOAA20_NRT", NOW)[0]
        for field, value in [
            ("source", "gdacs"),
            ("difference", "nan"),
            ("ratio", "inf"),
        ]:
            bad = {**indicator, field: value}
            with self.subTest(field=field), self.assertRaises(ValueError):
                s.validate(
                    self.root,
                    "firms",
                    dict(observations=rows, coverage=[], indicators=[bad]),
                )


if __name__ == "__main__":
    unittest.main()
