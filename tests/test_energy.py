import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from backend.markets.energy.countries import country, countries
from backend.markets.energy.units import convert, canonical_unit
from backend.markets.energy.time import period, prior_year, shift
from backend.markets.energy.models import Series, Observation, observation
from backend.markets.energy.store import Store
from backend.markets.energy.publish import publish
from backend.markets.energy.analytics import summary, derive_pair, preferred_series
from backend.markets.energy.registry import SourcePipeline, run_sources
from unittest.mock import patch

# The runner keeps the real subprocess.run at import. Importing it inside a test's
# patch would keep the mock instead and start real collector steps.
import backend.orchestration.runner  # noqa: F401
from sync_entry import run_sync_all
from backend.markets.energy.catalog import Catalog
from tests import energy_published as published


def series(**kwargs):
    return Series(
        **dict(
            dict(
                source="test",
                source_series_id="P",
                country="USA",
                commodity="oil",
                product="crude",
                metric="production",
                frequency="monthly",
                unit="kb/d",
                title="Production",
            ),
            **kwargs,
        )
    )


def point(date="2025-01", value=1):
    return Observation(date, value, value, "KBD", {})


class EnergyUnitTests(unittest.TestCase):
    def test_countries_share_names_codes_and_regions(self):
        self.assertEqual(len(countries()), len({c["iso3"] for c in countries()}))
        self.assertEqual(country("USA"), country("us"))
        self.assertEqual(country("Saudi Arabia")["iso3"], "SAU")
        self.assertEqual(country("United States of America")["iso2"], "US")
        with self.assertRaises(ValueError):
            country("World")
        with self.assertRaises(ValueError):
            country("Atlantis")

    def test_source_specific_units_and_scale(self):
        self.assertEqual(convert(1, "MBBL", "bbl", source="EIA").value, 1000)
        self.assertEqual(convert(1, "mb", "bbl").value, 1000000)
        self.assertEqual(convert(2, "Mt", "tonnes").value, 2000000)
        self.assertEqual(convert(1, "bcm", "m3").value, 1e9)
        self.assertEqual(convert(1, "TWh", "GWh").value, 1000)
        self.assertEqual(convert(1, "mb/d", "kb/d").value, 1000)
        self.assertEqual(convert(None, "KBD", "kb/d").value, None)
        for unit in ("MBBL", "MB", "mmbtu"):
            with self.assertRaises(ValueError):
                canonical_unit(unit)

    def test_explicit_conversion_assumptions_and_provenance(self):
        result = convert(29000, "KBBL", "kb/d", days=29)
        self.assertEqual(result.value, 1000)
        self.assertEqual(result.original_unit, "KBBL")
        self.assertIn("29", result.method)
        with self.assertRaises(ValueError):
            convert(1, "kb", "kb/d")
        with self.assertRaises(ValueError):
            convert(1, "tonnes", "bbl")
        with self.assertRaises(ValueError):
            convert(1, "bcm", "TWh")
        with self.assertRaises(ValueError):
            convert(float("nan"), "kb", "bbl")
        self.assertEqual(
            convert(
                1000,
                "tonnes",
                "kb",
                barrels_per_tonne=7.3,
                factor_reference="test factor",
            ).value,
            7.3,
        )

    def test_frequency_labels_and_calendar_math(self):
        self.assertEqual(period("2025", "annual"), "2025-01-01")
        self.assertEqual(period("2025-Q3", "quarterly"), "2025-07-01")
        self.assertEqual(
            period("2025-01-01T01:00:00+01:00", "hourly"), "2025-01-01T00:00:00+00:00"
        )
        self.assertEqual(shift("2024-12-01", "monthly"), "2025-01-01")
        self.assertIsNone(prior_year("2024-02-29", "daily"))
        for date, frequency in [
            ("2025-02-15", "monthly"),
            ("2025-02-01", "quarterly"),
            ("2025-01-01T00:00:00", "hourly"),
        ]:
            with self.assertRaises(ValueError):
                period(date, frequency)

    def test_calendar_stats_do_not_use_nearest_observation(self):
        points = [dict(date="2023-12-01", value=5), dict(date="2025-01-01", value=10)]
        result = summary(points, "monthly")
        self.assertIsNone(result["previous_change"])
        self.assertIsNone(result["yoy_pct"])
        self.assertIsNone(result["seasonal_average"])
        history = [
            dict(date=f"{year}-01-01", value=year - 2019) for year in range(2020, 2026)
        ]
        result = summary(history, "monthly")
        self.assertEqual(result["seasonal_average"], 3)
        self.assertEqual(result["seasonal_years"], 5)
        self.assertEqual(result["yoy_pct"], 20)
        self.assertIsNone(summary([dict(date="2025-01-01", value=None)], "monthly"))

    def test_comparable_source_precedence_never_merges_frequencies(self):
        a = series(priority=100).definition()
        b = series(source="second", priority=10).definition()
        weekly = series(frequency="weekly").definition()
        self.assertEqual(preferred_series([a, b, weekly]), {b["id"], weekly["id"]})

    def test_retained_fred_archive_never_outranks_a_live_publisher_series(self):
        archive = series(source="FRED", priority=1).definition()
        board = series(source="Federal Reserve Board", priority=100).definition()
        self.assertEqual(preferred_series([archive, board]), {board["id"]})

    def test_derived_metrics_require_compatible_inputs_and_exact_periods(self):
        a = dict(
            meta=series(metric="imports").definition(),
            points=[dict(date="2025-01-01", value=5, revision_id=1)],
        )
        b = dict(
            meta=series(metric="exports").definition(),
            points=[dict(date="2025-01-01", value=2, revision_id=2)],
        )
        self.assertEqual(
            derive_pair(a, b, "net_imports"),
            [dict(date="2025-01-01", value=3, input_revisions=[1, 2])],
        )
        b["meta"]["unit"] = "tonnes"
        with self.assertRaises(ValueError):
            derive_pair(a, b, "net_imports")


class EnergyStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.input = self.root / "input.csv"
        self.input.write_text("fixture")
        self.store = Store(self.root)
        self.addCleanup(self.store.close)

    def ingest(self, points, definition=None):
        return self.store.ingest(
            "test", "fixture", lambda _: [(definition or series(), points)], self.input
        )

    def count(self, table):
        return self.store.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_snapshot_export_runs_in_the_heavy_slot_and_keeps_superseded_values(self):
        from backend.markets.energy.publication_snapshot import Snapshot

        self.assertTrue(self.ingest([point("2025-01", 1), point("2025-02", 2)]))
        self.input.write_text("revised fixture")
        self.assertTrue(self.ingest([point("2025-01", 3), point("2025-02", 2)]))
        st = self.store.db.storage
        seen = {}
        original = Snapshot._export_observations

        def spy(snapshot, con, *args):
            seen["heavy_in_use"] = st.heavy_slots.in_use()
            seen["light_in_use"] = st.light_slots.in_use()
            seen["limit"] = con.execute(
                "SELECT current_setting('memory_limit')"
            ).fetchone()[0]
            return original(snapshot, con, *args)

        with patch.object(Snapshot, "_export_observations", spy):
            snapshot = Snapshot(self.store)
        self.addCleanup(snapshot.close)
        self.assertEqual((seen["heavy_in_use"], seen["light_in_use"]), (1, 0))
        self.assertEqual(
            float(seen["limit"].split()[0]), st.settings.heavy_memory // 2**20
        )
        self.assertEqual(st.heavy_slots.in_use(), 0)
        rows = {
            r["period"]: r for _, revisions, _ in snapshot.series() for r in revisions
        }
        self.assertEqual(
            (rows["2025-01-01"]["value"], rows["2025-01-01"]["_superseded_value"]),
            (3, 1),
        )
        self.assertIsNone(rows["2025-02-01"]["_superseded_value"])
        with st.database("fundamentals").read() as con:
            limit = con.execute("SELECT current_setting('memory_limit')").fetchone()[0]
        self.assertNotEqual(limit, f"{st.settings.heavy_memory // 2**20}MiB")

    def test_scoped_snapshot_keeps_series_order_across_observation_exports(self):
        from backend.markets.energy.publication_snapshot import Snapshot

        definitions = [series(source_series_id=f"series-{i}") for i in range(3)]
        self.assertTrue(
            self.store.ingest(
                "test",
                "fixture",
                lambda _: [(d, [point(value=i)]) for i, d in enumerate(definitions)],
                self.input,
            )
        )
        other = series(source="other", source_series_id="other-series")
        self.assertTrue(
            self.store.ingest(
                "other", "other", lambda _: [(other, [point()])], self.input
            )
        )
        with patch(
            "backend.markets.energy.publication_snapshot.OBSERVATIONS_PER_EXPORT", 1
        ):
            snapshot = Snapshot(self.store, {"test"}, overview=False)
        self.addCleanup(snapshot.close)
        self.assertEqual(len(snapshot.observation_files), 3)
        rows = list(snapshot.series())
        self.assertEqual(
            [r["id"] for r, _, _ in rows], sorted(d.id for d in [*definitions, other])
        )
        self.assertEqual(
            {r["id"]: [p["value"] for p in points] for r, points, _ in rows},
            {**{d.id: [i] for i, d in enumerate(definitions)}, other.id: []},
        )

    def test_snapshot_exports_series_in_small_row_groups(self):
        # One row group of all series made a 118 MB definition column chunk that the light memory limit could not
        # read back (2026-12-07); the exports are written in row groups of about 10,000 rows.
        import duckdb
        from backend.markets.energy.publication_snapshot import Snapshot

        with self.store.db.write() as db:
            db.con.execute(
                "INSERT INTO series SELECT 'sid'||i, 'test', 'x'||i, 'USA', NULL, 'oil', 'crude', 'imports', "
                "'monthly', 'kb/d', NULL, NULL, NULL, 'national', 'definition' FROM range(25000) t(i)"
            )
            db.con.execute(
                "INSERT INTO dataset_series (source, dataset, series_id) "
                "SELECT 'test', 'fixture', 'sid'||i FROM range(25000) t(i)"
            )
        snapshot = Snapshot(self.store)
        self.addCleanup(snapshot.close)
        groups = (
            duckdb.connect()
            .execute(
                "SELECT row_group_id, max(row_group_num_rows) FROM parquet_metadata(?) "
                "GROUP BY 1",
                [snapshot.files["series"]],
            )
            .fetchall()
        )
        self.assertGreaterEqual(len(groups), 2)
        self.assertLessEqual(
            max(n for _, n in groups), 10240
        )  # DuckDB rounds to whole 2,048-row vectors
        self.assertEqual(sum(1 for _ in snapshot.series()), 25000)

    def test_idempotence_revisions_originals_and_raw_audit(self):
        self.assertTrue(self.ingest([point()]))
        self.assertTrue(self.ingest([point()]))
        self.assertEqual(self.count("observation_revisions"), 1)
        self.input.write_text("revised fixture")
        self.assertTrue(self.ingest([point(value=3)]))
        self.assertEqual(self.count("observations"), 1)
        self.assertEqual(self.count("observation_revisions"), 2)
        revision = self.store.db.execute(
            "SELECT * FROM observation_revisions ORDER BY id DESC"
        ).fetchone()
        self.assertEqual(revision["supersedes"], 1)
        self.assertEqual(revision["original_unit"], "KBD")
        self.assertEqual(self.count("raw_inputs"), 2)
        catalog = publish(self.store)
        entry = catalog["series"][0]
        payload = published.history(self.root, entry)
        self.assertEqual(payload["points"][0]["value"], 3)
        self.assertEqual(payload["meta"]["summary"]["latest_value"], 3)
        self.assertIsNone(entry["last_upstream_success_at"])
        self.store.record_failure("test", "fixture", "source unavailable")
        after_failure = publish(self.store)
        self.assertEqual(
            after_failure["series"][0]["sha256"], entry["sha256"]
        )  # history unchanged
        self.assertEqual(after_failure["series"][0]["sync_status"], "error")

    def test_dataset_update_stamp_alone_does_not_rewrite_history_objects(self):
        def ingest(stamp, value=1):
            definition = series(
                metadata={
                    "dataset_updated_at": stamp,
                    "retrieved_at": stamp,
                    "dataset": "d",
                }
            )
            self.assertTrue(
                self.store.ingest(
                    "test",
                    "fixture",
                    lambda _: [(definition, [point("2025-01", value)])],
                    self.input,
                )
            )
            return publish(self.store)

        first = ingest("2026-11-19T23:00:00+0100")["series"][0]
        second = ingest("2026-11-20T23:00:00+0100")["series"][0]
        self.assertEqual(second["sha256"], first["sha256"])  # same history fingerprint
        self.assertEqual(
            second["metadata"]["dataset_updated_at"], "2026-11-20T23:00:00+0100"
        )  # catalog/API keep it
        self.assertEqual(second["metadata"]["retrieved_at"], "2026-11-20T23:00:00+0100")
        meta = published.history(self.root, second)["meta"]["metadata"]
        self.assertEqual(meta, {"dataset": "d"})
        self.assertNotEqual(
            ingest("2026-11-21T23:00:00+0100", value=2)["series"][0]["sha256"],
            first["sha256"],
        )  # data still does

    def test_unchanged_data_writes_no_derived_rows_and_reads_sync_status_from_runs(
        self,
    ):
        from backend.markets.energy.generation import publish as publish_generation

        stocks = series(
            source="other", source_series_id="S", metric="stocks", title="Stocks"
        )
        self.assertTrue(self.ingest([point("2025-01", 10), point("2025-02", 11)]))
        self.assertTrue(
            self.store.ingest(
                "other",
                "fixture2",
                lambda _: [(stocks, [point("2025-01", 5)])],
                self.input,
            )
        )
        quiet = dict(log=lambda *a: None)
        first = publish_generation(self.store, **quiet)
        self.assertEqual(first["changed"], 2)
        # Same data, new sync runs: a failure (status/time change) and a scoped publication.
        self.store.record_failure("test", "fixture", "source unavailable")
        for again in (
            publish_generation(self.store, **quiet),
            publish_generation(self.store, sources=["test"], **quiet),
        ):
            self.assertEqual(
                (again["changed"], again["retired"], again["groups_changed"]), (0, 0, 0)
            )
        with Catalog(self.root).at() as view:
            rows = {s["source"]: s for s in view.items()}
            self.assertEqual(
                rows["test"]["sync_status"], "error"
            )  # from sync_runs at the generation cutoff
            self.assertEqual(rows["other"]["sync_status"], "ok")
            self.assertEqual(
                [r["source"] for r in view.inventory_view()["series"]], ["other"]
            )
            self.assertEqual(
                {
                    r["title"]
                    for r in view.browser_rows("list_contains(d.views, 'oil')")
                },
                {"Production", "Stocks"},
            )
        with Catalog(self.root).at(
            first["generation"]
        ) as old:  # the earlier generation keeps its status
            self.assertEqual(
                {s["source"]: s["sync_status"] for s in old.items()},
                {"test": "ok", "other": "ok"},
            )
        # Changed data still writes a new row.
        self.input.write_text("revised fixture")
        self.assertTrue(self.ingest([point("2025-01", 10), point("2025-02", 12)]))
        self.assertEqual(publish_generation(self.store, **quiet)["changed"], 1)

    def test_sync_states_group_by_dataset_with_per_series_exceptions(self):
        from backend.markets.energy.prepared import sync_states

        rows = [
            dict(
                id="a", source="S", dataset="d", sync_status="ok", last_success_at="t1"
            ),
            dict(
                id="b", source="S", dataset="d", sync_status="ok", last_success_at="t1"
            ),
            dict(
                id="c",
                source="S",
                dataset="d",
                sync_status="error",
                last_success_at="t1",
            ),
            dict(
                id="e",
                source="S",
                dataset="x",
                sync_status="ok",
                last_success_at=None,
                cached_fallback=True,
            ),
        ]
        self.assertEqual(
            sync_states(rows),
            dict(
                by_dataset={
                    "S\td": dict(sync_status="ok", last_success_at="t1"),
                    "S\tx": dict(
                        sync_status="ok", last_success_at=None, cached_fallback=True
                    ),
                },
                by_series={"c": dict(sync_status="error", last_success_at="t1")},
            ),
        )

    def test_publish_prepares_overview_ranking_from_normalized_revision_rows(self):
        self.assertTrue(
            self.ingest(
                [point("2024-01", 10), point("2024-02", None), point("2025-01", 12)]
            )
        )
        catalog = publish(self.store)
        with Catalog(self.root).at() as view:
            group = next(
                g for g in view.overview_groups() if g["metric"] == "production"
            )
            self.assertEqual(group["count"], 1)
            self.assertIn("2024-02-01", group["periods"])
            payload = view.overview_cohort(group["key"])
        self.assertNotIn("2024-02-01", payload["series"][0]["rank_points"])
        prepared = payload["series"][0]["rank_points"]["2025-01-01"]
        self.assertEqual(prepared["value"], 12)
        self.assertEqual(prepared["growth"], 20)
        self.assertIsInstance(prepared["revision_id"], int)
        history = published.history(self.root, catalog["series"][0])
        self.assertEqual(history["points"][-1]["value"], 12)
        self.assertEqual(history["points"][-1]["original_value"], 12)

    def test_publication_marker_reconstructs_exact_point_in_time_series(self):
        from backend.analytics.assessment.migrate import Catalog

        self.assertTrue(self.ingest([point("2024-01", 10), point("2025-01", 12)]))
        first = publish(self.store)
        marker = first["revision_watermark"]
        self.assertEqual(
            marker,
            self.store.db.execute(
                "SELECT MAX(id) FROM observation_revisions"
            ).fetchone()[0],
        )
        self.assertEqual(first["revision_watermarks"], {"test": marker})
        sid = first["series"][0]["id"]
        old = published.history(self.root, first["series"][0])
        frozen = {p["date"]: (p["revision_id"], p["value"]) for p in old["points"]}
        self.store.db.commit()
        self.assertTrue(
            self.ingest([point("2024-01", 11), point("2025-01", 12)])
        )  # a later correction
        second = publish(self.store)
        self.store.db.commit()
        self.assertGreater(second["revision_watermark"], marker)
        catalog = Catalog(self.root)
        self.assertEqual(
            catalog.series_at(sid, marker), frozen
        )  # the correction never leaks into the old marker
        new = published.history(self.root, second["series"][0])
        self.assertEqual(
            catalog.series_at(sid, second["revision_watermark"]),
            {p["date"]: (p["revision_id"], p["value"]) for p in new["points"]},
        )
        getattr(catalog, "close", lambda: None)()

    def test_publication_refuses_a_catalog_written_during_publication(self):
        # Load the generation module before patching the function it imports.
        from backend.markets.energy import generation

        self.assertTrue(self.ingest([point("2024-01", 10)]))
        moving = iter(
            [
                dict(revision=1, vintage=0, sync_run=1),
                dict(revision=2, vintage=0, sync_run=1),
            ]
        )
        marks = lambda db: next(moving)
        with (
            patch(
                "backend.markets.energy.publication_snapshot.watermarks",
                side_effect=marks,
            ),
            patch.object(generation, "watermarks", side_effect=marks),
        ):
            with self.assertRaisesRegex(RuntimeError, "changed during publication"):
                publish(self.store)
        self.assertIsNone(Catalog(self.root).latest())  # nothing became visible

    def test_overview_never_ranks_partner_detail_beside_the_reporter_total(self):
        residual = lambda code: (
            series(
                source_series_id=f"partner/{code}",
                title=f"Imports · {code}",
                scope="eurostat_special_partner:O4100_TOT",
                metadata={"partner_code": code, "partner_kind": "residual"},
            ),
            [point()],
        )
        self.assertTrue(
            self.store.ingest(
                "test",
                "fixture",
                lambda _: [(series(), [point()]), residual("NSP"), residual("AFR_OTH")],
                self.input,
            )
        )
        publish(self.store)
        with Catalog(self.root).at() as view:
            self.assertEqual([g["count"] for g in view.overview_groups()], [1])

    def test_bad_snapshot_rolls_back_but_next_source_succeeds(self):
        self.assertTrue(self.ingest([point()]))
        self.assertFalse(self.ingest([point(value=2), point(value=3)]))
        self.assertEqual(self.count("observation_revisions"), 1)
        status = self.store.db.execute(
            "SELECT status FROM sync_runs ORDER BY id DESC"
        ).fetchone()[0]
        self.assertEqual(status, "error")
        catalog = publish(self.store)
        self.assertEqual(catalog["series"][0]["sync_status"], "error")
        self.assertIsNotNone(catalog["series"][0]["last_success_at"])
        self.assertTrue(
            self.store.ingest(
                "second",
                "ok",
                lambda _: [(series(source="second"), [point()])],
                self.input,
            )
        )
        self.assertEqual(self.count("observations"), 2)

    def test_missing_duplicate_gap_warning_and_failed_run_retention(self):
        self.assertTrue(self.ingest([point(), point(), point("2025-03", None)]))
        self.assertEqual(self.count("observations"), 2)
        codes = {
            r[0] for r in self.store.db.execute("SELECT code FROM validation_warnings")
        }
        self.assertEqual(codes, {"duplicate", "missing_value", "missing_periods"})
        self.input.unlink()
        self.assertFalse(self.ingest([point()]))
        catalog = publish(self.store)
        self.assertEqual(
            catalog["series"][0]["warning_counts"],
            dict(duplicate=1, missing_value=1, missing_periods=1),
        )

    def test_conversion_validation_and_empty_snapshot(self):
        self.assertFalse(self.ingest([replace(point(), value=99)]))
        self.assertFalse(self.ingest([]))
        self.assertEqual(self.count("observations"), 0)

    def test_snapshot_withdrawal_and_restoration_keep_chain(self):
        self.assertTrue(self.ingest([point(), point("2025-02", 2)]))
        self.assertTrue(self.ingest([point()]))
        self.assertEqual(self.count("observations"), 1)
        deleted = self.store.db.execute(
            "SELECT id FROM observation_revisions WHERE is_deleted=1"
        ).fetchone()[0]
        self.assertTrue(self.ingest([point(), point("2025-02", 4)]))
        restored = self.store.db.execute(
            "SELECT supersedes FROM observation_revisions ORDER BY id DESC"
        ).fetchone()[0]
        self.assertEqual(restored, deleted)

    def test_trade_dimensions_and_weekly_alignment(self):
        a = series(origin_country="SAU", destination_country="CHN")
        b = series(origin_country="CAN", destination_country="CHN")
        self.assertNotEqual(a.id, b.id)
        self.assertEqual(a.origin_country, "SA")
        self.assertFalse(
            self.ingest(
                [point("2025-01-03"), point("2025-01-14")], series(frequency="weekly")
            )
        )

    def test_source_registry_isolates_failure(self):
        calls = []

        def run(script, timeout):
            calls.append(script)
            return 1 if script == "a.py" else 0

        with patch(
            "backend.markets.energy.registry.SOURCE_PIPELINES",
            (
                SourcePipeline("a", "a.py", "av.py"),
                SourcePipeline("b", "b.py", "bv.py"),
            ),
        ):
            self.assertEqual(run_sources(run), [("a", "a.py", 1)])
        self.assertEqual(calls, ["a.py", "b.py", "bv.py"])


class EnergySyncIntegrationTests(unittest.TestCase):
    def test_full_asian_backfill_flag_is_forwarded_only_to_its_collector(self):
        from types import SimpleNamespace

        calls = []

        def run(args, cwd, **kwargs):
            calls.append((kwargs["env"]["SR_STEP"].split()[0], args[3:]))
            return SimpleNamespace(returncode=0)

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("subprocess.run", side_effect=run),
            patch("builtins.print"),
            patch.dict(
                "os.environ",
                {"SR_SYNC_STATUS_PATH": str(Path(temp) / "sync_status.json")},
            ),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch("sys.argv", ["sync_all.py", "--asian-oil-full-backfill"]),
        ):
            run_sync_all(["--asian-oil-full-backfill"])
        self.assertEqual(
            [step for step, args in calls if "--full-backfill" in args],
            ["asian_oil/sync.py"],
        )

    def test_legacy_failure_still_runs_energy_and_energy_failure_is_reported(self):
        from types import SimpleNamespace

        calls = []

        def run(args, cwd, **kwargs):
            script = kwargs["env"]["SR_STEP"].split()[0]
            calls.append(script)
            if script == "energy/sync.py":
                self.assertIn("--failed-step", args)
                self.assertIn("jodi/01_sync_primary.py", args)
            return SimpleNamespace(
                returncode=1
                if script in ("jodi/01_sync_primary.py", "energy/sync.py")
                else 0
            )

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("subprocess.run", side_effect=run),
            patch("builtins.print"),
            patch.dict(
                "os.environ",
                {"SR_SYNC_STATUS_PATH": str(Path(temp) / "sync_status.json")},
            ),
            patch("sys.argv", ["sync_all.py"]),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            self.assertRaises(SystemExit) as result,
        ):
            run_sync_all()
        self.assertEqual(result.exception.code, 1)
        self.assertIn("energy/sync.py", calls)
        self.assertIn("eia/90_sync_all_eia.py", calls)
        self.assertIn("asian_oil/sync.py", calls)
        self.assertIn("asian_oil/validate.py", calls)
        self.assertLess(
            calls.index("asian_oil/sync.py"), calls.index("asian_oil/validate.py")
        )
        self.assertLess(
            calls.index("asian_oil/validate.py"), calls.index("energy/sync.py")
        )
        # The model is rebuilt from the previous clean JODI files; the failure is recorded.
        self.assertIn("pipeline/02_build_monthly_model_table.py", calls)


class EnergyAdapterTests(unittest.TestCase):
    def test_jodi_wrong_product_cannot_masquerade_as_crude(self):
        from backend.markets.energy.adapters import jodi_loader

        payload = b"REF_AREA,TIME_PERIOD,ENERGY_PRODUCT,FLOW_BREAKDOWN,UNIT_MEASURE,OBS_VALUE\nUS,2025-01,TOTPRODS,INDPROD,KBD,1\n"
        with self.assertRaisesRegex(ValueError, "product/flow"):
            list(jodi_loader("crude_production_kbd")(payload))
        correct = payload.replace(b"TOTPRODS", b"CRUDEOIL")
        definition, values = list(jodi_loader("crude_production_kbd")(correct))[0]
        self.assertEqual(definition.country, "US")
        self.assertEqual(values[0].value, 1)
        self.assertEqual(values[0].original_unit, "KBD")

    def test_collection_times_are_not_catalog_revisions(self):
        row = dict(period="2026-10-02", value="420500", units="MBBL")
        self.assertEqual(
            observation(row, "period", "value", "MBBL", "mb", "EIA"),
            observation(
                dict(row, first_seen_at="a", revision_first_seen_at="b"),
                "period",
                "value",
                "MBBL",
                "mb",
                "EIA",
            ),
        )

    def test_eia_native_unit_retained_and_unexpected_series_rejected(self):
        from backend.markets.energy.adapters import eia_loader

        cfg = {
            "series_id": "WCRFPUS2",
            "expected_unit": "MBBL/D",
            "description": "Production",
        }
        payload = b"period,series,value,units\n2025-01-03,WCRFPUS2,13000,MBBL/D\n"
        definition, values = list(
            eia_loader("us_crude_production_weekly", cfg)(payload)
        )[0]
        self.assertEqual(definition.unit, "kb/d")
        self.assertEqual(values[0].original_unit, "MBBL/D")
        self.assertEqual(values[0].value, 13000)
        with self.assertRaisesRegex(ValueError, "Unexpected EIA"):
            list(
                eia_loader("us_crude_production_weekly", cfg)(
                    payload.replace(b"WCRFPUS2", b"OTHER")
                )
            )
