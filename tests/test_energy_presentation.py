import json
import tempfile
import unittest
from pathlib import Path
from backend.markets.energy.prepared import prepare_views, matches, has_data
from backend.markets.energy.source_health import external_health


def row(**kw):
    return dict(
        dict(
            id="x",
            source="World Bank",
            country="AL",
            metric="capacity",
            commodity="electricity",
            product="solar",
            frequency="annual",
            unit="MW",
            scope="national",
            source_series_id="a",
            metadata={},
            summary={"latest_date": "2025-01-01", "latest_value": 0},
            observations=20,
            stale_after_days=800,
            sync_status="ok",
        ),
        **kw,
    )


class PresentationTests(unittest.TestCase):
    def test_partitioned_shipping_outputs_are_verified_and_partial_queries_excluded(
        self,
    ):
        import gzip
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/clean/gfw_shipping"
            folder.mkdir(parents=True)
            (root / "state").mkdir()
            (root / "state/gfw_shipping_health.json").write_text(
                json.dumps({"poll_status": "partial"})
            )
            entries = {}
            for name, point in [
                ("complete", dict(date="2026-10-01", value=0, query_complete=True)),
                ("pending", dict(date="2026-10-02", value=5, query_complete=False)),
            ]:
                content = gzip.compress(json.dumps([point]).encode())
                path = folder / (name + ".json.gz")
                path.write_bytes(content)
                entries[name] = dict(
                    path=str(path.relative_to(root)),
                    sha256=hashlib.sha256(content).hexdigest(),
                )
            (folder / "current.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "daily": {
                                "encoding": "partitioned-json-v1",
                                "partitions": entries,
                            }
                        }
                    }
                )
            )
            health = external_health(root)["Global Fishing Watch"]
            self.assertEqual((health["records"], health["numeric_records"]), (2, 1))
            self.assertEqual(health["latest_observation"], "2026-10-01")
            self.assertEqual(health["status"], "partial")
            (folder / "pending.json.gz").write_bytes(b"corrupt")
            self.assertEqual(
                external_health(root)["Global Fishing Watch"]["status"], "error"
            )

    def test_sections_numeric_coverage_and_country_shards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [
                row(),
                row(id="mt", country="MT"),
                row(id="null", source="Energy Institute", summary=None),
                row(
                    id="bilateral",
                    source="UN Comtrade",
                    scope="partner:DE",
                    metric="imports",
                    observations=15,
                ),
            ]
            ref = prepare_views(
                dict(
                    series=rows,
                    countries=[{"iso2": "AL"}, {"iso2": "MT"}],
                    sync_runs=[],
                    published_at=None,
                ),
                root,
            )
            index = json.loads((root / "data/energy" / ref["file"]).read_text())
            for country in ["AL", "MT"]:
                self.assertIn("macro", index["country_sections"][country])
                self.assertNotIn("long-term", index["country_sections"][country])
                self.assertNotIn("refining", index["country_sections"][country])
                shard = json.loads(
                    (
                        root
                        / "data/energy"
                        / index["country_views"][country]["macro"]["file"]
                    ).read_text()
                )
                self.assertTrue(all(s["country"] == country for s in shard))
            self.assertEqual(index["source_summaries"]["UN Comtrade"]["records"], 15)
            self.assertIn("trade", index["country_sections"]["AL"])
            self.assertTrue(has_data(rows[0]))
            self.assertFalse(has_data(rows[2]))

    def test_new_sources_survive_prepared_views(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [
                row(id="supply", commodity="oil", metric="supply"),
                row(
                    id="activity",
                    source="BTS",
                    product="aviation",
                    metric="flights",
                    frequency="daily",
                    metadata={"archival": True, "licence": "Public domain"},
                ),
            ]
            ref = prepare_views(
                dict(
                    series=rows,
                    countries=[{"iso2": "AL"}],
                    sync_runs=[],
                    published_at=None,
                ),
                root,
            )
            index = json.loads((root / "data/energy" / ref["file"]).read_text())
            supply = json.loads(
                (root / "data/energy" / index["views"]["supply"]["file"]).read_text()
            )
            activity = json.loads(
                (root / "data/energy" / index["views"]["aviation"]["file"]).read_text()
            )
            self.assertEqual([s["id"] for s in supply], ["supply"])
            self.assertIn("supply", index["country_sections"]["AL"])
            self.assertTrue(activity[0]["metadata"]["archival"])
            self.assertEqual(activity[0]["metadata"]["licence"], "Public domain")

    def test_refinery_and_long_term_definitions(self):
        self.assertFalse(matches(row(), "refining"))
        self.assertFalse(
            matches(row(commodity="gas", metric="utilization"), "refining")
        )
        self.assertTrue(
            matches(
                row(commodity="oil", product="crude", metric="throughput"), "refining"
            )
        )
        self.assertTrue(
            matches(
                row(
                    commodity="oil", product="refinery_feedstocks", metric="throughput"
                ),
                "refining",
            )
        )
        self.assertFalse(matches(row(), "long-term"))
        self.assertTrue(matches(row(source="Energy Institute"), "long-term"))

    def test_unavailable_external_feed_has_no_invented_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            health = external_health(Path(tmp))
            self.assertEqual(health["Global Fishing Watch"]["numeric_records"], 0)
            self.assertIsNone(health["Global Fishing Watch"]["latest_observation"])
            self.assertEqual(health["Aramco"]["frequency"], "event")
            self.assertIsNone(health["Aramco"]["stale_after_days"])

    def test_external_counts_verified_snapshot_and_failure_retains_coverage(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "data/clean/gfw_shipping"
            folder.mkdir(parents=True)
            (root / "state").mkdir()
            (root / "state/gfw_shipping_health.json").write_text(
                json.dumps(
                    {
                        "poll_status": "failed",
                        "last_success_at": "2025-01-03",
                        "detail": "download failed",
                    }
                )
            )
            raw = json.dumps(
                [
                    {"date": "2025-01-01", "value": 0, "query_complete": True},
                    {"date": "2025-01-02", "value": None, "query_complete": False},
                ]
            ).encode()
            data = folder / "daily.json"
            data.write_bytes(raw)
            (folder / "current.json").write_text(
                json.dumps(
                    {
                        "files": {
                            "daily": {
                                "path": str(data.relative_to(root)),
                                "sha256": hashlib.sha256(raw).hexdigest(),
                            }
                        }
                    }
                )
            )
            health = external_health(root)["Global Fishing Watch"]
            self.assertEqual((health["records"], health["numeric_records"]), (2, 1))
            self.assertEqual(health["latest_observation"], "2025-01-01")
            self.assertEqual(health["status"], "failed")
            data.write_text("[]")
            health = external_health(root)["Global Fishing Watch"]
            self.assertEqual(health["status"], "error")
            self.assertIsNone(health["records"])

    def test_corrupt_external_health_does_not_abort_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "state/gfw_shipping_health.json").write_text("broken")
            self.assertEqual(
                external_health(root)["Global Fishing Watch"]["status"], "error"
            )
            self.assertIn("Aramco", external_health(root))
