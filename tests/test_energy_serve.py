"""The web server's energy worker (energy/serve.py): JSON lines protocol over a real published generation."""

import duckdb
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.markets.energy import generation
from backend.orchestration import energy_serve as serve
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store

REPO = Path(__file__).resolve().parents[1]


def series(source="JODI", name="a", country="US", **kw):
    return Series(
        source,
        name,
        country,
        "oil",
        "crude",
        kw.pop("metric", "production"),
        "monthly",
        "kb/d",
        f"{source} {name}",
        **kw,
    )


class ServeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def ingest(self, source, dataset, batches, unit="KBD"):
        path = self.root / f"{source}-{dataset}.json"
        path.write_text(repr(batches))
        loader = lambda content: [
            (d, [Observation(p, v, v, unit, {}) for p, v in obs]) for d, obs in batches
        ]
        self.assertTrue(self.store.ingest(source, dataset, loader, path))

    def run_worker(self, requests):
        stdin = io.StringIO("".join(json.dumps(r) + "\n" for r in requests))
        stdout = io.StringIO()
        with patch.object(sys, "stdin", stdin), patch.object(sys, "stdout", stdout):
            serve.main(self.root)
        answers = []
        for line in stdout.getvalue().splitlines():
            try:
                answers.append(json.loads(line))
            except ValueError:
                pass  # a stream that failed midway: discarded, as frontend/server/energy/energyDb.ts does
        return answers

    def test_oil_fundamentals_reads_published_weekly_eia_levels(self):
        crude = Series(
            "EIA",
            "WCESTUS1",
            "US",
            "oil",
            "crude",
            "stocks",
            "weekly",
            "kb",
            "Commercial crude",
        )
        self.ingest("EIA", "weekly", [(crude, [("2025-01-03", 425000.0)])], unit="MBBL")
        generation.publish(self.store, log=lambda *a: None)
        answers = self.run_worker([dict(id=1, op="oil_fundamentals")])
        self.assertTrue(answers[0]["ok"], answers[0])
        score = answers[0]["result"]["current"]
        self.assertEqual(score["week"], "2025-01-03")
        self.assertEqual(score["basis"], "Published EIA API snapshot")
        self.assertEqual(score["components"][0]["value"], 425)
        self.assertIsNone(score["score"])
        indicators = answers[0]["result"]["indicators"]
        self.assertEqual(
            {row["key"] for row in indicators},
            {
                "production",
                "consumption",
                "refinery",
                "flows",
                "balance",
                "steo",
                "curve",
                "positioning",
            },
        )
        self.assertTrue(all(row["current"] is None for row in indicators))

    def test_gas_fundamentals_worker_returns_storage_and_independent_readings(self):
        from datetime import date, datetime, timedelta, timezone

        import pandas as pd
        from backend.storage.path_io import atomic_write_csv
        from backend.markets.energy.gas_storage import NATIONAL, definitions
        from backend.markets.energy.sync import publish_weekly_gas_storage

        week = date(2026, 12, 4)
        storage = pd.DataFrame(
            {
                "period": str(week - timedelta(weeks=n)),
                "value": 3500 if n else 3430,
                "units": "BCF",
                "series": "NW2_EPG0_SWO_R48_BCF",
            }
            for n in reversed(range(320))
        )
        atomic_write_csv(
            storage, self.root / "data/clean/eia/us_working_gas_storage_weekly.csv"
        )
        publish_weekly_gas_storage(
            self.root, {NATIONAL: definitions(self.root)[NATIONAL]}
        )
        with patch("backend.analytics.assessment.gas_fundamentals.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
            answers = self.run_worker([dict(id=1, op="gas_fundamentals")])
        self.assertTrue(answers[0]["ok"], answers[0])
        readings = {row["key"]: row for row in answers[0]["result"]["indicators"]}
        self.assertEqual(readings["storage"]["current"]["score"], 100)
        self.assertEqual(readings["pace"]["current"]["value"], -10)
        self.assertIsNone(readings["pace"]["current"]["contribution"])
        self.assertIsNone(readings["outlook"]["current"])
        self.assertIsNone(readings["positioning"]["current"])

    def test_operations_answer_from_one_generation(self):
        self.ingest(
            "JODI",
            "world",
            [
                (series(name="prod"), [("2025-01", 10.0), ("2025-02", 12.0)]),
                (
                    series(name="stocks", country="DE", metric="stocks"),
                    [("2025-01", 5.0)],
                ),
            ],
        )
        self.ingest(
            "UN Comtrade",
            "US",
            [
                (
                    series(
                        "UN Comtrade",
                        "pair",
                        metric="imports",
                        origin_country="CA",
                        scope="bilateral",
                    ),
                    [("2025-01", 3.0)],
                )
            ],
        )
        summary = generation.publish(self.store, log=lambda *a: None)
        ids = {
            r["title"]: r["id"]
            for r in self.store.db.execute(
                "SELECT id, json_extract_string(definition, '$.title') AS title FROM series"
            )
        }
        answers = self.run_worker(
            [
                dict(id=1, op="generation"),
                dict(id=2, op="catalog"),
                dict(id=3, op="view", args=dict(view="production")),
                dict(id=4, op="view", args=dict(view="inventories", country="DE")),
                dict(id=5, op="history", args=dict(id=ids["JODI prod"], compact=True)),
                dict(id=6, op="trade", args=dict(country="US", period="2025-01-01")),
                dict(id=7, op="inventory"),
                dict(id=8, op="overview_index"),
                dict(id=9, op="history", args=dict(id="f" * 32)),
                dict(id=10, op="nonsense"),
                dict(id=11, op="view", args=dict(view="countries")),
                dict(id=12, op="view", args=dict(view="data-sources")),
            ]
        )
        by = {a["id"]: a for a in answers}
        self.assertEqual(by[1]["result"]["generation"], summary["generation"])
        catalog = by[2]["result"]
        self.assertEqual(
            {s["title"] for s in catalog["series"]}, {"JODI prod", "JODI stocks"}
        )  # public only
        self.assertEqual(catalog["generation"], summary["generation"])
        self.assertEqual([s["title"] for s in by[3]["result"]["series"]], ["JODI prod"])
        self.assertNotIn("sha256", by[3]["result"]["series"][0])
        self.assertEqual(by[3]["result"]["series"][0]["sync_status"], "ok")
        self.assertEqual(
            [s["title"] for s in by[4]["result"]["series"]], ["JODI stocks"]
        )
        self.assertEqual(
            by[4]["result"]["country_sections"],
            {"DE": by[4]["result"]["country_sections"]["DE"]},
        )
        self.assertIn("inventories", by[4]["result"]["country_sections"]["DE"])
        self.assertEqual(
            by[5]["result"]["payload"]["points"],
            [dict(date="2025-01-01", value=10.0), dict(date="2025-02-01", value=12.0)],
        )
        self.assertEqual(by[5]["result"]["item"]["id"], ids["JODI prod"])
        self.assertEqual(
            [r["trade_points"][0]["value"] for r in by[6]["result"]], [3.0]
        )
        self.assertEqual(
            [s["title"] for s in by[7]["result"]["series"]], ["JODI stocks"]
        )
        self.assertTrue(by[8]["result"]["groups"])
        self.assertEqual((by[9]["ok"], by[9]["kind"]), (False, "not_found"))
        self.assertEqual((by[10]["ok"], by[10]["kind"]), (False, "invalid"))
        self.assertEqual(by[11]["result"]["country_counts"]["US"], 1)
        self.assertEqual(
            by[12]["result"]["source_summaries"]["JODI"]["series_count"], 2
        )
        self.assertEqual(
            by[12]["result"]["source_summaries"]["UN Comtrade"]["records"], 1
        )

    def test_not_published_and_a_failing_stream_keep_the_worker_answering(self):
        answers = self.run_worker(
            [dict(id=1, op="catalog"), dict(id=2, op="generation")]
        )
        self.assertEqual(
            [a["kind"] for a in answers], ["not_published", "not_published"]
        )
        self.ingest("JODI", "world", [(series(), [("2025-01", 1.0)])])
        generation.publish(self.store, log=lambda *a: None)

        def broken(self, **kw):
            yield '{"partial":'
            raise RuntimeError("disk gone")

        with patch("backend.markets.energy.catalog.View.document_parts", broken):
            answers = self.run_worker(
                [dict(id=1, op="catalog"), dict(id=2, op="generation")]
            )
        self.assertEqual((answers[0]["id"], answers[0]["kind"]), (1, "error"))
        self.assertTrue(answers[1]["ok"])

    def test_a_line_that_is_not_a_json_object_is_refused_and_the_worker_keeps_answering(
        self,
    ):
        answers = self.run_worker([[1, 2], "catalog", dict(id=3, op="generation")])
        self.assertEqual(
            [(a["id"], a["kind"]) for a in answers],
            [(None, "invalid"), (None, "invalid"), (3, "not_published")],
        )

    def test_catalog_memory_retry_reopens_reader_and_preserves_generation(self):
        self.ingest("JODI", "world", [(series(name="prod"), [("2025-01", 1.0)])])
        generation.publish(self.store, log=lambda *a: None)
        worker = serve.Worker(self.root)
        view = worker.view()
        db = view.db.storage.database(view.db.name)
        request = dict(
            op="provider_catalog",
            args=dict(generation=view.generation, providers={"JODI": ["prod"]}),
        )
        original = view.provider_catalog
        calls = []

        def exhausted_reader(selections):
            calls.append(selections)
            if len(calls) == 1:
                self.ingest("JODI", "world", [(series(name="new"), [("2025-01", 2.0)])])
                generation.publish(self.store, log=lambda *a: None)
                raise duckdb.OutOfMemoryException("reader exhausted")
            return original(selections)

        with (
            patch.object(view, "provider_catalog", exhausted_reader),
            patch.object(db, "release", wraps=db.release) as release,
        ):
            result = json.loads(worker.handle(request))
            self.assertEqual([r["title"] for r in result], ["JODI prod"])
            self.assertEqual(json.loads(worker.handle(request)), result)
            self.assertEqual(len(calls), 2)
            self.assertTrue(release.called)
        self.assertGreater(worker.view().generation, view.generation)

    def test_persistent_memory_failure_is_not_cached_or_retried_forever(self):
        self.ingest("JODI", "world", [(series(), [("2025-01", 1.0)])])
        generation.publish(self.store, log=lambda *a: None)
        worker = serve.Worker(self.root)
        request = dict(op="view", args=dict(view="production"))
        with patch.object(
            worker.view(),
            "prepared_view_text",
            side_effect=duckdb.OutOfMemoryException("exhausted"),
        ) as compute:
            with self.assertRaises(duckdb.OutOfMemoryException):
                worker.handle(request)
            self.assertEqual(compute.call_count, 2)
        self.assertEqual(len(json.loads(worker.handle(request))["series"]), 1)

    def test_a_new_generation_is_seen_by_the_next_request(self):
        self.ingest("JODI", "world", [(series(), [("2025-01", 1.0)])])
        generation.publish(self.store, log=lambda *a: None)
        worker = serve.Worker(self.root)
        first = json.loads(worker.handle(dict(op="view", args=dict(view="production"))))
        self.ingest("JODI", "world", [(series(), [("2025-01", 2.0)])])
        generation.publish(self.store, log=lambda *a: None)
        second = json.loads(
            worker.handle(dict(op="view", args=dict(view="production")))
        )
        self.assertEqual(
            [
                s["summary"]["latest_value"]
                for s in (first["series"][0], second["series"][0])
            ],
            [1.0, 2.0],
        )
        self.assertGreater(second["generation"], first["generation"])

    def test_run_log_is_read_by_the_worker_without_a_process_per_request(self):
        import backend.storage as storage

        answers = self.run_worker(
            [dict(id=1, op="run_log", args=dict(sources=["GACC / China Customs"]))]
        )
        self.assertEqual(answers[0]["result"], [])  # system.sqlite not created yet
        with storage.for_root(self.root).write("system") as con:
            for source in ("GACC / China Customs", "Other"):
                con.execute(
                    "INSERT INTO run_log (synced_at_utc, source, dataset, status, rows_before, rows_after, new_rows, "
                    "revised_rows, note) VALUES ('2026-12-08T00:00:00Z', ?, 'd', 'ok', 0, 1, 1, 0, '')",
                    [source],
                )
        with (
            patch("subprocess.run", side_effect=AssertionError("no subprocess")),
            patch("subprocess.Popen", side_effect=AssertionError("no subprocess")),
        ):
            answers = self.run_worker(
                [
                    dict(
                        id=2, op="run_log", args=dict(sources=["GACC / China Customs"])
                    ),
                    dict(id=3, op="run_log", args=dict(sources=[1])),
                ]
            )
        self.assertEqual(
            [r["source"] for r in answers[0]["result"]], ["GACC / China Customs"]
        )
        self.assertEqual(answers[1]["kind"], "invalid")

    def test_oil_market_operations_read_saved_assessments_from_the_database(self):
        from backend.analytics.assessment.history import publish

        answers = self.run_worker(
            [
                dict(id=1, op="oil_market"),
                dict(id=2, op="oil_market", args=dict(history=True)),
            ]
        )
        self.assertEqual(answers[0]["kind"], "not_published")
        self.assertEqual(answers[1]["result"], [])
        saved = publish(
            self.root,
            dict(
                as_of="2026-10-12",
                overall={"direction": "bullish", "confidence": "low"},
                dimensions={},
                supplemental=[],
                audit={"audited_series": 3},
            ),
        )
        answers = self.run_worker(
            [
                dict(id=1, op="oil_market"),
                dict(id=2, op="oil_market", args=dict(head=True)),
                dict(id=3, op="oil_market_audit"),
                dict(id=4, op="oil_market", args=dict(id="../x")),
            ]
        )
        self.assertEqual(answers[0]["result"], saved)
        self.assertEqual(
            (answers[1]["result"]["assessment_id"], answers[1]["result"]["immutable"]),
            (saved["assessment_id"], True),
        )
        self.assertEqual(answers[2]["result"], {"audited_series": 3})
        self.assertEqual(answers[3]["kind"], "invalid")
        self.assertFalse((self.root / "data/derived/oil_market/history.json").exists())

    def test_worker_process_speaks_json_lines(self):
        self.ingest("JODI", "world", [(series(), [("2025-01", 1.0)])])
        generation.publish(self.store, log=lambda *a: None)
        self.store.close()
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "backend.orchestration.energy_serve",
                str(self.root),
            ],
            cwd=REPO,
            text=True,
            input='{"id":7,"op":"generation"}\n',
            capture_output=True,
            timeout=120,
        )
        self.assertEqual(json.loads(process.stdout)["id"], 7, process.stderr)


if __name__ == "__main__":
    unittest.main()
