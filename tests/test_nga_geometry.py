import unittest
from shapely.geometry import shape
from backend.collectors.monitoring.nga_geo import (
    source_geometry,
    geometry_matches,
    proximity,
    coordinates,
)
from backend.collectors.monitoring.nga_time import validity_details, parse_windows
from backend.collectors.monitoring.nga_security import (
    parse_archive,
    read_points,
    read_dbf,
)


class GeometryTests(unittest.TestCase):
    region = {
        "bbox": [-1, -1, 1, 1],
        "id": "target",
        "name": "Target",
        "aliases": [],
        "oil_context": [],
    }

    def test_polygon_intersection_without_vertices_inside(self):
        geometry, issues = source_geometry(
            "AREA BOUND BY 02-00S 002-00W, 02-00S 002-00E, 02-00N 002-00E, 02-00N 002-00W."
        )
        self.assertIn(
            "source_explicit_polygon", geometry_matches(geometry, self.region)
        )
        self.assertFalse(issues)

    def test_unrelated_points_do_not_become_area_or_track(self):
        geometry, _ = source_geometry("HAZARDS 00-00N 002-00W AND 00-00N 002-00E.")
        self.assertEqual(geometry_matches(geometry, self.region), [])
        self.assertTrue(
            all(f["geometry"]["type"] == "Point" for f in geometry["features"])
        )

    def test_separate_named_polygon_groups(self):
        text = "AREAS BOUND BY:\nA. 10-00N 010-00E, 10-00N 011-00E, 11-00N 011-00E.\nB. 20-00N 020-00E, 20-00N 021-00E, 21-00N 021-00E.\n2. CANCEL THIS MSG 121200Z OCT 26."
        geometry, _ = source_geometry(text)
        polygons = [
            f for f in geometry["features"] if f["geometry"]["type"] == "Polygon"
        ]
        self.assertEqual(len(polygons), 2)
        self.assertLess(shape(polygons[0]["geometry"]).area, 2)

    def test_tracks_intersect_and_do_not_join_independent_groups(self):
        geometry, _ = source_geometry(
            "ALONG TRACKLINES JOINING:\nA. 00-00N 002-00W, 00-00N 002-00E.\nB. 10-00N 002-00W, 10-00N 002-00E."
        )
        lines = [
            f for f in geometry["features"] if f["geometry"]["type"] == "LineString"
        ]
        self.assertEqual(len(lines), 2)
        self.assertIn("source_explicit_track", geometry_matches(geometry, self.region))

    def test_radius_and_corridor_have_explicit_distances(self):
        geometry, _ = source_geometry(
            "WITHIN 10 NAUTICAL MILES RADIUS OF 00-00N 000-00E."
        )
        radius = next(
            f
            for f in geometry["features"]
            if f["properties"]["method"] == "source_explicit_radius"
        )
        self.assertEqual(radius["properties"]["radius_m"], 18520)
        self.assertGreater(shape(radius["geometry"]).area, 0)
        geometry, _ = source_geometry(
            "WITHIN ONE MILE OF TRACKLINE JOINING 00-00N 000-00E, 00-00N 001-00E."
        )
        corridor = next(
            f
            for f in geometry["features"]
            if f["properties"]["method"] == "source_track_corridor"
        )
        self.assertEqual(corridor["properties"]["radius_m"], 1852)
        self.assertEqual(
            corridor["properties"]["distance_unit_basis"],
            "maritime_mile_assumed_nautical",
        )
        self.assertFalse(
            any(
                f["properties"]["method"] == "source_explicit_radius"
                for f in geometry["features"]
            )
        )

    def test_explicit_area_colon_is_a_polygon_without_joining_separate_positions(self):
        g, _ = source_geometry(
            "IN AREA: 00-00N 000-00E, 00-00N 001-00E, 01-00N 001-00E."
        )
        self.assertTrue(any(f["geometry"]["type"] == "Polygon" for f in g["features"]))
        g, _ = source_geometry(
            "IN AREAS:\nA. 00-00N 000-00E.\nB. 00-00N 001-00E.\nC. 01-00N 001-00E."
        )
        self.assertFalse(any(f["geometry"]["type"] == "Polygon" for f in g["features"]))

    def test_invalid_polygon_retains_positions_without_repairing_it(self):
        geometry, issues = source_geometry(
            "AREA BOUND BY 00-00N 000-00E, 01-00N 001-00E, 00-00N 001-00E, 01-00N 000-00E."
        )
        self.assertIn("invalid_source_explicit_polygon", issues)
        self.assertEqual(
            {f["geometry"]["type"] for f in geometry["features"]}, {"Point"}
        )

    def test_dateline_track_never_crosses_greenwich(self):
        geometry, _ = source_geometry(
            "TRACKLINE JOINING 00-00N 179-00E, 00-00N 179-00W."
        )
        self.assertEqual(geometry_matches(geometry, self.region), [])
        self.assertIn(
            "source_explicit_track",
            geometry_matches(geometry, {"bbox": [178, -1, 180, 1]}),
        )
        self.assertIn(
            "source_explicit_track",
            geometry_matches(geometry, {"bbox": [-180, -1, -178, 1]}),
        )

    def test_coordinate_formats_and_invalid_seconds(self):
        self.assertEqual(coordinates("26 30 00N 056 15 00E"), [(56.25, 26.5)])
        self.assertEqual(coordinates("26.5N 56.25E"), [(56.25, 26.5)])
        self.assertEqual(coordinates("26 30 61N 056 15 00E"), [])

    def test_infrastructure_distance_is_deterministic_and_not_market_impact(self):
        asset = {
            "id": "test",
            "name": "Port point",
            "geometry": {"type": "Point", "coordinates": [0, 0]},
            "geometry_method": "reference point",
            "references": [{"url": "https://example.org"}],
        }
        geometry, _ = source_geometry("00-00N 000-05E.")
        a = proximity(geometry, [asset])
        b = proximity(geometry, [asset])
        self.assertEqual(a, b)
        self.assertAlmostEqual(a[0]["distance_nm"], 5.009, delta=0.02)
        self.assertEqual(a[0]["market_impact"], "not_established")
        self.assertEqual(proximity(geometry, [asset], threshold_nm=1), [])
        polygon, _ = source_geometry(
            "AREA BOUND BY 01-00S 001-00W, 01-00S 001-00E, 01-00N 001-00E, 01-00N 001-00W."
        )
        self.assertEqual(
            proximity(polygon, [asset])[0]["relation"], "intersects_geometry"
        )


class ValidityTests(unittest.TestCase):
    published = "2026-10-12T00:00:00Z"

    def test_shared_month_and_daily_recurrence(self):
        windows = parse_windows(
            "OPERATIONS 0900Z TO 1200Z DAILY 13 THRU 26 OCT.", self.published
        )
        self.assertEqual(windows[0]["from_at"], "2026-10-13T00:00:00Z")
        self.assertEqual(windows[0]["to_at"], "2026-10-26T23:59:59Z")
        self.assertEqual(windows[0]["recurrence"]["start_utc"], "09:00")
        self.assertTrue(windows[0]["year_assumption"])

    def test_multiple_daily_schedules_keep_their_own_time_windows(self):
        windows = parse_windows(
            "0900Z TO 1200Z DAILY 13 THRU 15 OCT. 1800Z TO 2000Z DAILY 20 THRU 25 OCT.",
            self.published,
        )
        self.assertEqual(
            [w["recurrence"]["start_utc"] for w in windows], ["09:00", "18:00"]
        )

    def test_compact_until_and_indefinite(self):
        w = parse_windows("OPERATIONS UNTIL 14OCT.", self.published)[0]
        self.assertEqual(w["to_at"], "2026-10-14T23:59:59Z")
        self.assertEqual(w["from_at"], "")
        w = parse_windows("UNTIL FURTHER NOTICE.", self.published)[0]
        self.assertTrue(w["open_end"])
        self.assertEqual(w["to_at"], "")

    def test_explicit_datetime_and_shared_datetime(self):
        w = parse_windows("FROM 120900Z OCT 26 TO 131200Z OCT 26.", self.published)[0]
        self.assertEqual(w["from_at"], "2026-10-12T09:00:00Z")
        self.assertEqual(w["to_at"], "2026-10-13T12:00:00Z")
        w = parse_windows("120900Z TO 151800Z OCT 26.", self.published)[0]
        self.assertEqual(w["to_at"], "2026-10-15T18:00:00Z")

    def test_multiple_windows_preserve_gaps_and_solar_unknown(self):
        w = parse_windows(
            "SUNRISE TO SUNSET DAILY UNTIL 14 JUN AND 16 SEP THRU 31 DEC.",
            "2026-02-03T00:00:00Z",
        )
        self.assertEqual(len(w), 2)
        self.assertEqual(w[0]["recurrence"]["kind"], "daily_solar")
        self.assertNotIn("start_utc", w[0]["recurrence"])

    def test_source_date_lists_and_publication_month_assumption(self):
        windows = parse_windows(
            "0900Z TO 1200Z DAILY 09, 16, 23 AND 30 OCT.", self.published
        )
        self.assertEqual(
            [w["from_at"][8:10] for w in windows], ["09", "16", "23", "30"]
        )
        windows = parse_windows(
            "COULD CAUSE DAMAGE FROM 091820Z TO 092101Z.", self.published
        )
        self.assertEqual(windows[0]["from_at"], "2026-10-09T18:20:00Z")
        self.assertEqual(windows[0]["to_at"], "2026-10-09T21:01:00Z")
        self.assertTrue(windows[0]["year_assumption"])
        windows = parse_windows("120900Z TO 151800Z NOV 26.", self.published)
        self.assertEqual(windows[0]["from_at"], "2026-11-12T09:00:00Z")

    def test_operation_end_separate_from_warning_expiry(self):
        start, end, basis, w = validity_details(
            "OPERATIONS 13 THRU 26 OCT. CANCEL THIS MSG 270001Z OCT 26.", self.published
        )
        self.assertEqual(end, "2026-10-26T23:59:59Z")
        self.assertEqual(len(w), 1)

    def test_invalid_dates_do_not_get_repaired(self):
        self.assertEqual(parse_windows("UNTIL 31 FEB 26.", self.published), [])
        self.assertEqual(parse_windows("29 FEB 27 THRU 01 MAR 27.", self.published), [])
        self.assertEqual(parse_windows("SOMETIME NEXT WEEK.", self.published), [])


class SecurityTests(unittest.TestCase):
    def test_bad_archives_rejected(self):
        with self.assertRaises(Exception):
            parse_archive(
                b"not zip", {"regions": []}, "https://msi.nga.mil/Piracy", "2026-10-12"
            )
        with self.assertRaises(ValueError):
            read_points(b"bad")
        with self.assertRaises(ValueError):
            read_dbf(b"bad")


if __name__ == "__main__":
    unittest.main()
