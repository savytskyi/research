import copy
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from backend.collectors.monitoring import copernicus as c
from backend.collectors.monitoring import copernicus_imagery as imagery
from backend.collectors.monitoring.official_store import read_json
from backend.common.common import ROOT

NOW = "2026-10-02T00:00:00+00:00"


def response(items=(), links=()):
    return Mock(
        status_code=200,
        json=lambda: {
            "type": "FeatureCollection",
            "features": list(items),
            "links": list(links),
        },
    )


def tar_response(request, product="fixture-sentinel-product", empty=False):
    png = io.BytesIO()
    Image.new(
        "RGBA",
        (request["output"]["width"], request["output"]["height"]),
        (120, 120, 120, 0 if empty else 255),
    ).save(png, "PNG")
    metadata = {"scenes": {"orbits": [{"tiles": [{"sentinel1ProductId": product}]}]}}
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, data in [
            ("default.png", png.getvalue()),
            ("userdata.json", json.dumps(metadata).encode()),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


class CopernicusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = read_json(ROOT / "config/copernicus.json")
        self.config.update(initial_days=30, overlap_days=30, chunk_days=30)
        coordinates = [
            [[38.2, 23.9], [38.24, 23.9], [38.24, 23.94], [38.2, 23.94], [38.2, 23.9]],
            [[38.3, 23.9], [38.34, 23.9], [38.3, 23.94], [38.3, 23.9]],
        ]
        self.rois = [
            dict(
                id=f"roi-{i}",
                asset_id="test-asset",
                region_id="test-region",
                geometry=dict(type="Polygon", coordinates=[ring]),
                geometry_method="Synthetic test geometry",
                references=["synthetic"],
            )
            for i, ring in enumerate(coordinates)
        ]
        self.roi = self.rois[0]
        acquired = "2026-09-22T15:29:21Z"
        self.item = {
            "type": "Feature",
            "id": "synthetic-sentinel-1",
            "collection": c.COLLECTION,
            "geometry": self.roi["geometry"],
            "properties": {
                "datetime": acquired,
                "start_datetime": acquired,
                "end_datetime": "2026-09-22T15:29:46Z",
                "published": "2026-09-23T12:00:00Z",
                "platform": "sentinel-1c",
                "instruments": ["c-sar"],
                "sar:instrument_mode": "IW",
                "sar:polarizations": ["VV", "VH"],
                "sat:absolute_orbit": 123,
                "sat:relative_orbit": 12,
                "sat:orbit_state": "ascending",
            },
            "assets": {"vv": {"file:checksum": "fixture-checksum", "roles": ["data"]}},
        }
        self.fetch = Mock(return_value=response([self.item]))

    def sync(self, **kwargs):
        return c.sync(
            self.root,
            self.config,
            [self.roi],
            fetch=self.fetch,
            clock=lambda: NOW,
            **kwargs,
        )

    def test_stac_metadata_and_idempotence(self):
        first = self.sync()
        r = first["observations"][0]
        self.assertEqual(r["platform"], "sentinel-1c")
        self.assertEqual(r["absolute_orbit"], 123)
        self.assertEqual(json.loads(r["polarizations_json"]), ["VV", "VH"])
        self.assertEqual(r["available_at"], NOW)
        self.assertLess(r["catalogue_published_at"], NOW)
        self.assertEqual(r["published_at"], "")
        self.assertEqual(r["coverage_fraction"], 1)
        self.assertEqual(r["new_scene_available"], 1)
        self.assertEqual(r["days_since_previous_scene"], "")
        self.assertEqual(first["observations"], self.sync()["observations"])
        self.assertEqual(
            len(list((self.root / "data/raw/copernicus/metadata").glob("*.json"))), 1
        )
        self.assertIn("1 satellite", c.validate_committed(self.root))

    def test_metadata_revision_preserves_old_vintage(self):
        old = self.sync()["observations"][0]
        self.item["properties"]["sat:relative_orbit"] = 15
        new = self.sync()["observations"]
        self.assertEqual(len(new), 2)
        self.assertEqual(new[0], old)
        self.assertEqual(new[1]["new_scene_available"], 0)
        self.assertEqual(new[1]["supersedes_revision_id"], old["revision_id"])
        c.validate(self.root, c.read_snapshot(self.root))

    def test_gap_uses_earlier_acquisition_not_poll_interval(self):
        older = copy.deepcopy(self.item)
        older["id"] = "older-fixture"
        for field in ("datetime", "start_datetime", "end_datetime"):
            older["properties"][field] = older["properties"][field].replace(
                "2026-09-22", "2026-09-10"
            )
        self.fetch.return_value = response([self.item, older, self.item])
        rows = self.sync()["observations"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["days_since_previous_scene"], 12)
        self.assertEqual(rows[1]["previous_scene_revision_id"], rows[0]["revision_id"])

    def test_late_scene_and_same_time_variants_do_not_rewrite_past(self):
        old = self.sync()["observations"][0]
        late = copy.deepcopy(self.item)
        late["id"] = "late-fixture"
        for k in ("datetime", "start_datetime", "end_datetime"):
            late["properties"][k] = late["properties"][k].replace(
                "2026-09-22", "2026-09-16"
            )
        self.fetch.return_value = response([late, self.item])
        rows = self.sync()["observations"]
        self.assertEqual(rows[0], old)
        self.assertEqual(rows[1]["days_since_previous_scene"], "")

    def test_exact_polygon_intersection_excludes_bbox_false_positives(self):
        self.item["geometry"] = {
            "type": "Polygon",
            "coordinates": [[[38, 23], [38.1, 23], [38.1, 23.1], [38, 23.1], [38, 23]]],
        }
        self.assertEqual(self.sync()["observations"], [])

    def test_partial_coverage(self):
        self.roi["geometry"] = {
            "type": "Polygon",
            "coordinates": [[[38, 23], [40, 23], [40, 25], [38, 25], [38, 23]]],
        }
        self.item["geometry"] = {
            "type": "Polygon",
            "coordinates": [[[38, 23], [39, 23], [39, 25], [38, 25], [38, 23]]],
        }
        r = self.sync()["observations"][0]
        self.assertAlmostEqual(r["coverage_fraction"], 0.5)
        self.assertEqual(json.loads(r["intersection_json"])["type"], "Polygon")

    def test_roi_hole_excludes_scene(self):
        self.roi["geometry"] = {
            "type": "Polygon",
            "coordinates": [
                [[38, 23], [40, 23], [40, 25], [38, 25], [38, 23]],
                [[38.2, 23.2], [38.2, 24.8], [39.8, 24.8], [39.8, 23.2], [38.2, 23.2]],
            ],
        }
        self.item["geometry"] = {
            "type": "Polygon",
            "coordinates": [
                [[38.3, 23.3], [39.7, 23.3], [39.7, 24.7], [38.3, 24.7], [38.3, 23.3]]
            ],
        }
        self.assertEqual(self.sync()["observations"], [])

    def test_roi_revision_has_separate_identity_and_checkpoint(self):
        old = self.sync()["observations"][0]
        self.roi["geometry_method"] += " revised provenance"
        snapshot = self.sync()
        self.assertEqual(len(snapshot["checkpoints"]), 2)
        self.assertNotEqual(old["record_id"], snapshot["observations"][1]["record_id"])

    def test_pagination_and_duplicate_items(self):
        next_link = {
            "rel": "next",
            "method": "GET",
            "href": c.STAC + "/search?token=next:abc",
        }
        self.fetch.side_effect = [
            response([self.item], [next_link]),
            response([self.item]),
        ]
        self.assertEqual(len(self.sync()["observations"]), 1)
        self.assertEqual(self.fetch.call_args_list[1].kwargs["params"], None)

    def test_failed_page_does_not_publish_or_advance(self):
        self.sync()
        path = self.root / "data/clean/copernicus/current.json"
        pointer = path.read_bytes()
        self.fetch.side_effect = [
            response(
                [self.item], [{"rel": "next", "href": c.STAC + "/search?token=x"}]
            ),
            RuntimeError("outage"),
        ]
        with self.assertRaises(RuntimeError):
            self.sync()
        self.assertEqual(pointer, path.read_bytes())
        health = read_json(self.root / "state/copernicus_health.json")
        self.assertEqual(health["poll_status"], "failed")
        self.assertEqual(health["last_success_at"], NOW)

    def test_pagination_host_cycle_and_cap(self):
        for url in ["https://evil.invalid/search", c.STAC + "/search?token=same"]:
            with self.subTest(url=url):
                self.fetch.side_effect = None
                self.fetch.return_value = response([], [{"rel": "next", "href": url}])
                with self.assertRaises(ValueError):
                    self.sync()
        self.config["max_pages"] = 1
        self.fetch.return_value = response(
            [], [{"rel": "next", "href": c.STAC + "/search?token=x"}]
        )
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse((self.root / "data/clean/copernicus/current.json").exists())

    def test_incremental_window_and_outage_catchup(self):
        self.sync()
        self.config["chunk_days"] = 100
        self.fetch.return_value = response([])
        later = "2026-12-02T00:00:00+00:00"
        c.sync(
            self.root, self.config, [self.roi], fetch=self.fetch, clock=lambda: later
        )
        query = self.fetch.call_args.kwargs["params"]["datetime"]
        self.assertEqual(query, "2026-09-02T00:00:00+00:00/2026-12-02T00:00:00+00:00")

    def test_bad_config_and_metadata_cannot_publish(self):
        bad = copy.deepcopy(self.roi)
        bad["references"] = []
        with self.assertRaises(ValueError):
            c.check_config(self.config, [bad])
        self.item["properties"]["datetime"] = None
        self.item["properties"]["start_datetime"] = "bad"
        with self.assertRaises(ValueError):
            self.sync()
        self.assertFalse((self.root / "data/clean/copernicus/current.json").exists())

    def test_raw_tampering_is_detected(self):
        snapshot = self.sync()
        (self.root / snapshot["observations"][0]["raw_path"]).write_text("{}")
        with self.assertRaises(ValueError):
            c.validate(self.root, snapshot)

    def test_derived_tampering_and_failed_commit_preserve_good_pointer(self):
        snapshot = self.sync()
        tampered = copy.deepcopy(snapshot)
        tampered["observations"][0]["coverage_fraction"] = 0.25
        with self.assertRaises(ValueError):
            c.validate(self.root, tampered)
        pointer = self.root / "data/clean/copernicus/current.json"
        before = pointer.read_bytes()
        real_write = c.atomic_write_json

        def fail_pointer(value, path):
            if path == pointer:
                raise OSError("disk failure")
            return real_write(value, path)

        self.item["properties"]["sat:relative_orbit"] = 15
        with patch.object(c, "atomic_write_json", side_effect=fail_pointer):
            with self.assertRaises(OSError):
                self.sync()
        self.assertEqual(pointer.read_bytes(), before)
        self.assertEqual(c.read_snapshot(self.root), snapshot)

    def test_optional_imagery_cached_and_failure_does_not_lose_metadata(self):
        self.config["imagery"]["enabled"] = True
        client = Mock()
        client.render.side_effect = lambda req, cap: tar_response(req)
        first = self.sync(image_client=client)
        self.assertEqual(client.render.call_count, 1)
        self.assertEqual(next(iter(first["imagery"].values()))["status"], "cached")
        self.sync(image_client=client)
        self.assertEqual(client.render.call_count, 1)
        # A lost generation pointer can recover from the on-disk cache receipt.
        row = first["observations"][0]
        imagery.cache_preview(
            self.root, row, self.config["imagery"], client, lambda: NOW
        )
        self.assertEqual(client.render.call_count, 1)
        self.item["properties"]["sat:relative_orbit"] = 15
        client.render.side_effect = RuntimeError(
            "secret material must not reach stored error"
        )
        snapshot = self.sync(image_client=client)
        self.assertEqual(len(snapshot["observations"]), 2)
        self.assertTrue(
            any(e["status"] == "failed" for e in snapshot["imagery"].values())
        )
        self.assertNotIn("secret material", json.dumps(snapshot))
        c.validate_committed(self.root)

    def test_preview_empty_response_and_limits(self):
        row = self.sync()["observations"][0]
        req = imagery.preview_request(row, self.config["imagery"])
        self.assertLessEqual(max(req["output"]["width"], req["output"]["height"]), 512)
        self.assertIn("geometry", req["input"]["bounds"])
        self.assertEqual(
            req["input"]["data"][0]["processing"]["backCoeff"], "GAMMA0_ELLIPSOID"
        )
        with self.assertRaises(ValueError):
            imagery.unpack_preview(tar_response(req, empty=True), req, 8388608)
        with self.assertRaises(ValueError):
            imagery.unpack_preview(tar_response(req), req, 1)
        self.assertEqual(
            imagery.unpack_preview(tar_response(req), req, 8388608)[2],
            ["fixture-sentinel-product"],
        )

    def test_imagery_missing_credentials_and_retry(self):
        self.config["imagery"]["enabled"] = True
        with (
            patch.dict("os.environ", {}, clear=True),
            patch.object(imagery.requests, "post") as post,
        ):
            snapshot = self.sync()
            post.assert_not_called()
        self.assertEqual(snapshot["imagery"], {})
        self.assertIn(
            "credentials absent",
            read_json(self.root / "state/copernicus_health.json")["detail"],
        )
        client = Mock()
        client.render.side_effect = RuntimeError("temporary")
        self.sync(image_client=client)
        client.render.side_effect = lambda req, cap: tar_response(req)
        # No immediate retry; failed work becomes eligible after its backoff.
        waiting = self.sync(image_client=client)
        self.assertTrue(
            any(e["status"] == "failed" for e in waiting["imagery"].values())
        )
        self.config["chunk_days"] = 31
        retried = c.sync(
            self.root,
            self.config,
            [self.roi],
            fetch=self.fetch,
            clock=lambda: "2026-10-02T02:00:00+00:00",
            image_client=client,
        )
        self.assertEqual(len(retried["observations"]), 1)
        self.assertTrue(
            all(e["status"] == "cached" for e in retried["imagery"].values())
        )

    def test_changed_preview_options_create_new_cache_entry(self):
        self.config["imagery"]["enabled"] = True
        client = Mock()
        client.render.side_effect = lambda req, cap: tar_response(req)
        self.sync(image_client=client)
        self.config["imagery"]["max_dimension"] = 256
        snapshot = self.sync(image_client=client)
        self.assertEqual(client.render.call_count, 2)
        self.assertEqual(len(snapshot["imagery"]), 2)

    def test_corrupt_preview_does_not_get_silently_redownloaded(self):
        self.config["imagery"]["enabled"] = True
        client = Mock()
        client.render.side_effect = lambda req, cap: tar_response(req)
        snapshot = self.sync(image_client=client)
        entry = next(iter(snapshot["imagery"].values()))
        (self.root / entry["image"]["path"]).write_bytes(b"broken")
        self.config["imagery"]["enabled"] = False
        self.item["properties"]["updated"] = "2026-09-23T00:00:00Z"
        result = self.sync(image_client=client)
        self.assertEqual(len(result["observations"]), 2)
        self.assertEqual(next(iter(result["imagery"].values()))["status"], "invalid")
        self.assertEqual(client.render.call_count, 1)
        self.assertEqual(
            read_json(self.root / "state/copernicus_health.json")["poll_status"], "ok"
        )
        self.assertIn("1 invalid", c.validate_committed(self.root))

    def test_preview_rejects_unsafe_tar_and_missing_product_metadata(self):
        row = self.sync()["observations"][0]
        req = imagery.preview_request(row, self.config["imagery"])
        with self.assertRaises(ValueError):
            imagery.unpack_preview(tar_response(req, product=""), req, 8388608)
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as archive:
            info = tarfile.TarInfo("../outside.png")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        with self.assertRaises(ValueError):
            imagery.unpack_preview(out.getvalue(), req, 8388608)

    def test_process_oauth_is_lazy_and_response_size_is_bounded(self):
        token = Mock(status_code=200)
        token.json.return_value = {"access_token": "fixture-token", "expires_in": 300}
        token.__enter__ = Mock(return_value=token)
        token.__exit__ = Mock(return_value=False)
        process = Mock(status_code=200)
        process.iter_content.return_value = [b"12345", b"67890"]
        process.__enter__ = Mock(return_value=process)
        process.__exit__ = Mock(return_value=False)
        client = imagery.ProcessClient("fixture-id", "fixture-secret")
        with patch.object(
            imagery.requests, "post", side_effect=[token, process]
        ) as post:
            with self.assertRaises(ValueError):
                client.render({}, 8)
        self.assertEqual(post.call_args_list[0].args[0], imagery.TOKEN)
        self.assertEqual(post.call_args_list[1].args[0], imagery.PROCESS)
        self.assertFalse(post.call_args_list[1].kwargs["allow_redirects"])

    def test_temporal_overlap_at_chunk_boundary_is_accepted_and_deduplicated(self):
        self.config.update(initial_days=2, chunk_days=1)
        # Both windows overlap the fixture acquisition 15:29:21--15:29:46.
        result = c.sync(
            self.root,
            self.config,
            [self.roi],
            fetch=self.fetch,
            clock=lambda: "2026-09-23T15:29:30+00:00",
        )
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(len(result["observations"]), 1)
        c.validate(self.root, result)

    def test_nonoverlapping_scene_still_rejected(self):
        self.config.update(initial_days=1, chunk_days=1)
        with self.assertRaises(ValueError):
            c.sync(
                self.root,
                self.config,
                [self.roi],
                fetch=self.fetch,
                clock=lambda: "2026-09-23T15:30:00+00:00",
            )
        self.assertFalse((self.root / "data/clean/copernicus/current.json").exists())

    def test_footprint_correction_supersedes_coverage_and_can_be_restored(self):
        from shapely.geometry import box, mapping

        self.roi = self.rois[1]  # nonrectangular anchorage
        self.item["geometry"] = mapping(box(*c.polygon(self.roi["geometry"]).bounds))
        original = copy.deepcopy(self.item)
        first = self.sync()["observations"][0]
        bounds = c.polygon(self.roi["geometry"]).bounds
        correction = box(
            bounds[2] - 0.0002,
            bounds[3] - 0.0002,
            bounds[2] - 0.0001,
            bounds[3] - 0.0001,
        )
        self.assertTrue(correction.intersects(box(*bounds)))
        self.assertFalse(correction.intersects(c.polygon(self.roi["geometry"])))
        self.item["geometry"] = mapping(correction)
        corrected = self.sync()["observations"]
        self.assertEqual(corrected[0], first)
        self.assertEqual(corrected[1]["supersedes_revision_id"], first["revision_id"])
        self.assertEqual(corrected[1]["processing_status"], "outside_roi")
        self.assertEqual(corrected[1]["coverage_fraction"], 0)
        self.assertEqual(corrected[1]["days_since_previous_scene"], "")
        self.assertEqual(len(self.sync()["observations"]), 2)
        client = Mock()
        imagery.process_pending(
            self.root,
            c.read_snapshot(self.root),
            self.config["imagery"],
            client,
            lambda: NOW,
        )
        client.render.assert_not_called()
        self.item.update(original)
        restored = self.sync()["observations"]
        self.assertEqual(restored[2]["processing_status"], "metadata_recorded")
        self.assertEqual(
            restored[2]["supersedes_revision_id"], corrected[1]["revision_id"]
        )
        self.assertEqual(restored[0], first)

    def test_metadata_only_update_reuses_preview_with_original_provenance(self):
        self.config["imagery"]["enabled"] = True
        client = Mock()
        client.render.side_effect = lambda req, cap: tar_response(req)
        first = self.sync(image_client=client)
        cached = copy.deepcopy(first["imagery"])
        self.item["properties"]["updated"] = "2026-09-23T00:00:00Z"
        result = self.sync(image_client=client)
        self.assertEqual(len(result["observations"]), 2)
        self.assertEqual(client.render.call_count, 1)
        self.assertEqual(result["imagery"], cached)
        # A real source-content checksum change requires a separate preview.
        self.item["assets"]["vv"]["file:checksum"] = "changed-content-checksum"
        self.sync(image_client=client)
        self.assertEqual(client.render.call_count, 2)

    def test_legacy_preview_key_reused_after_metadata_update(self):
        self.config["imagery"]["enabled"] = True
        client = Mock()
        client.render.side_effect = lambda req, cap: tar_response(req)
        snapshot = self.sync(image_client=client)
        entry = next(iter(snapshot["imagery"].values()))
        snapshot["imagery"] = {"legacy-content-hash-key": entry}
        c.publish(self.root, snapshot)
        self.item["properties"]["updated"] = "2026-09-23T00:00:00Z"
        self.sync(image_client=client)
        self.assertEqual(client.render.call_count, 1)

    def test_failed_previews_do_not_starve_older_work(self):
        older = copy.deepcopy(self.item)
        older["id"] = "older-scene"
        for field in ("datetime", "start_datetime", "end_datetime"):
            older["properties"][field] = older["properties"][field].replace(
                "2026-09-22", "2026-09-21"
            )
        self.fetch.return_value = response([older, self.item])
        snapshot = self.sync()
        options = {**self.config["imagery"], "max_per_run": 1}
        client = Mock()
        client.render.side_effect = RuntimeError("permanent failure")
        imagery.process_pending(self.root, snapshot, options, client, lambda: NOW)
        client.render.side_effect = lambda req, cap: tar_response(req)
        # Even when the newer failed request is due again, new work goes first.
        imagery.process_pending(
            self.root, snapshot, options, client, lambda: "2026-10-02T02:00:00+00:00"
        )
        self.assertIn(
            "2026-09-21",
            client.render.call_args.args[0]["input"]["data"][0]["dataFilter"][
                "timeRange"
            ]["from"],
        )
        self.assertEqual(
            sum(e["status"] == "cached" for e in snapshot["imagery"].values()), 1
        )
        imagery.process_pending(
            self.root, snapshot, options, client, lambda: "2026-10-02T02:00:00+00:00"
        )
        self.assertTrue(
            all(e["status"] == "cached" for e in snapshot["imagery"].values())
        )

    def test_missing_preview_is_quarantined_and_metadata_continues(self):
        self.config["imagery"]["enabled"] = True
        client = Mock()
        client.render.side_effect = lambda req, cap: tar_response(req)
        snapshot = self.sync(image_client=client)
        entry = next(iter(snapshot["imagery"].values()))
        image_path = self.root / entry["image"]["path"]
        original = image_path.read_bytes()
        image_path.unlink()
        self.fetch.reset_mock()
        result = self.sync(image_client=client)
        self.assertGreater(self.fetch.call_count, 0)
        self.assertEqual(client.render.call_count, 1)
        self.assertEqual(next(iter(result["imagery"].values()))["status"], "invalid")
        image_path.write_bytes(original)
        result = self.sync(image_client=client)
        self.assertEqual(next(iter(result["imagery"].values()))["status"], "cached")
        self.assertEqual(client.render.call_count, 1)

    def test_copernicus_failure_keeps_other_registered_sources_running(self):
        from backend.collectors.monitoring import registry

        source = next(s for s in registry.SOURCE_PIPELINES if s.source == "copernicus")
        called = []

        def run(step, timeout):
            called.append(step)
            return 1 if step == source.collect else 0

        with (
            patch.object(
                registry,
                "SOURCE_PIPELINES",
                (
                    source,
                    registry.SourcePipeline("other", "other.py", "other_validate.py"),
                ),
            ),
            patch.object(registry, "SOURCE_CHECKS", ()),
        ):
            self.assertEqual(
                registry.run_fast_pipeline(run, root=self.root), [(source.collect, 1)]
            )
        self.assertEqual(called, [source.collect, "other.py", "other_validate.py"])


if __name__ == "__main__":
    unittest.main()
