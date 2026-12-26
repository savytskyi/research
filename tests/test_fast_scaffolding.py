import json
import tempfile
import importlib.util
import unittest
from pathlib import Path
from backend.common.job_module import job_module
from types import SimpleNamespace
from unittest.mock import patch

from backend.collectors.monitoring import registry
from backend.collectors.monitoring.schemas import SCHEMAS
from sync_entry import run_sync_all


class FastScaffoldingTests(unittest.TestCase):
    def test_summary_queries_close_database_handles(self):
        """The sync report reads the energy catalog (fundamentals.duckdb) without holding it afterwards: a
        writer can take the database immediately (DuckDB admits no other process while a handle is open)."""
        import backend.storage as storage
        from backend.markets.energy import sync_report

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            st = storage.for_root(root)
            db = st.database_for("energy.catalog")
            db.migrate()
            st.release()  # the migration's write lease
            for query in (
                lambda: sync_report.watermark(root),
                lambda: sync_report.report(root, 0),
            ):
                query()
                self.assertIsNone(db._lease)  # reads take no write lease
                with db.lock.exclusive(
                    timeout=1
                ):  # (a snapshot read holds no lock at all)
                    pass

    def test_summary_distinguishes_skip_partial_and_validation_failure(self):
        from backend.orchestration.run_report import fast_source_status

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "state/gfw_health.json"
            path.parent.mkdir()
            for health, expected in [
                ("ok", "OK"),
                ("skipped", "SKIPPED"),
                ("partial", "PARTIAL"),
            ]:
                path.write_text(json.dumps({"poll_status": health}))
                self.assertEqual(fast_source_status(root, "gfw", 0), expected)
                self.assertEqual(fast_source_status(root, "gfw", 0, 1), "FAILED")
                self.assertEqual(fast_source_status(root, "gfw", 124), "FAILED")
            path.write_text(
                json.dumps({"poll_status": "ok", "freshness_status": "stale"})
            )
            self.assertEqual(fast_source_status(root, "gfw", 0), "STALE")
            path.unlink()
            self.assertEqual(fast_source_status(root, "gfw", 0), "UNKNOWN")

    def setUp(self):
        from contextlib import nullcontext

        gate = patch(
            "backend.orchestration.runner.memory_heavy_slot",
            side_effect=lambda *args: nullcontext(),
        )
        gate.start()
        self.addCleanup(gate.stop)
        argv = patch("sys.argv", ["sync_all.py"])
        argv.start()
        self.addCleanup(argv.stop)
        health = patch("backend.markets.energy.health_report.write_health_report")
        health.start()
        self.addCleanup(health.stop)
        # Orchestration mocks must not overwrite the workspace's live source health.
        telemetry = patch.object(registry, "report_noncollection")
        telemetry.start()
        self.addCleanup(telemetry.stop)
        check_patch = patch.object(registry, "SOURCE_CHECKS", ())
        check_patch.start()
        self.addCleanup(check_patch.stop)

    def test_registered_collectors_exist(self):
        required = {
            "gfw",
            "gfw_shipping",
            "portwatch",
            "portwatch_global",
            "official_notices",
            "aramco",
            "copernicus",
        }
        names = [s.source for s in registry.SOURCE_PIPELINES]
        self.assertTrue(required.issubset(names))
        self.assertEqual(len(names), len(set(names)))
        for source in registry.SOURCE_PIPELINES:
            self.assertTrue(
                importlib.util.find_spec(job_module(source.collect)) is not None
            )
            self.assertTrue(
                importlib.util.find_spec(job_module(source.validate)) is not None
            )

    def test_both_gfw_collectors_run_when_shipping_configured(self):
        sources = tuple(
            s for s in registry.SOURCE_PIPELINES if s.source.startswith("gfw")
        )
        calls = []
        with (
            patch.object(registry, "SOURCE_PIPELINES", sources),
            patch.dict("os.environ", {"GFW_SHIPPING_ENABLED": "0"}),
        ):
            registry.run_fast_pipeline(lambda *args: calls.append(args[0]) or 0)
        self.assertEqual(calls, [sources[0].collect, sources[0].validate])
        calls.clear()
        with (
            patch.object(registry, "SOURCE_PIPELINES", sources),
            patch.dict("os.environ", {"GFW_SHIPPING_ENABLED": "1"}),
        ):
            registry.run_fast_pipeline(lambda *args: calls.append(args[0]) or 0)
        self.assertEqual(
            calls, [step for s in sources for step in (s.collect, s.validate)]
        )

    def test_failure_attempts_other_sources_but_gates_derivation(self):
        sources = (
            registry.SourcePipeline("a", "a.py", "av.py"),
            registry.SourcePipeline("b", "b.py", "bv.py"),
        )
        called = []

        def run(step, timeout):
            called.append(step)
            return 2 if step == "a.py" else 0

        with (
            patch.object(registry, "SOURCE_PIPELINES", sources),
            patch.object(registry, "DERIVED_STEPS", ("derive.py",)),
        ):
            self.assertEqual(registry.run_fast_pipeline(run), [("a.py", 2)])
        self.assertEqual(called, ["a.py", "b.py", "bv.py"])

    def test_fast_failure_does_not_block_legacy_outputs(self):
        called = []

        def run(args, cwd, **kwargs):
            step = kwargs["env"]["SR_STEP"].split()[0]
            called.append(step)
            return SimpleNamespace(returncode=1 if step == "fast/future.py" else 0)

        source = registry.SourcePipeline("future", "fast/future.py", "fast/validate.py")
        with (
            patch.object(registry, "SOURCE_PIPELINES", (source,)),
            patch(
                "backend.orchestration.runner.ibkr_reachable",
                return_value=(False, "closed"),
            ),
            patch("subprocess.run", side_effect=run),
            patch("builtins.print"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch("backend.collectors.monitoring.provider_state.report_noncollection"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch.dict(
                "os.environ",
                {
                    "SR_SYNC_STATUS_PATH": str(
                        Path(tempfile.gettempdir()) / "oil_sync_status_test.json"
                    )
                },
            ),
            self.assertRaises(SystemExit) as raised,
        ):
            with patch("sys.argv", ["sync_all.py"]):
                run_sync_all()
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("asof/61_current_trading_snapshot.py", called)
        self.assertNotIn("fast/validate.py", called)

    def test_success_preserves_legacy_order_and_runs_fast_derivation(self):
        from backend.common import data_providers

        called = []
        enabled = {
            data_providers.env_name(provider): "true"
            for provider in data_providers.registry()
        }

        def run(args, cwd, **kwargs):
            called.append(kwargs["env"]["SR_STEP"].split()[0])
            return SimpleNamespace(returncode=0)

        source = registry.SourcePipeline("future", "fast/future.py", "fast/validate.py")
        with (
            patch.object(registry, "SOURCE_PIPELINES", (source,)),
            patch.object(registry, "DERIVED_STEPS", ("fast/derive.py",)),
            patch(
                "backend.orchestration.runner.ibkr_reachable",
                return_value=(False, "closed"),
            ),
            patch("subprocess.run", side_effect=run),
            patch("builtins.print"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch("backend.collectors.monitoring.provider_state.report_noncollection"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch.dict(
                "os.environ",
                {
                    **enabled,
                    "SR_SYNC_STATUS_PATH": str(
                        Path(tempfile.gettempdir()) / "oil_sync_status_test.json"
                    ),
                },
            ),
        ):
            with patch("sys.argv", ["sync_all.py"]):
                run_sync_all()
        from backend.orchestration.tiers import ALL, VALIDATION_STEP

        # sync_all = every tier in one pass: collectors, validation/model, fast sources
        # (every registered one), then offline stages in dependency order. Frozen stages
        # (tanker_activity/sync.py) are skipped.
        self.assertEqual(
            called,
            [s.script for s in ALL.collection if s.script != "crypto/sync_history.py"]
            + [VALIDATION_STEP.script]
            + [s.script for s in ALL.model_steps]
            + [
                "fast/future.py",
                "fast/validate.py",
                "fast/derive.py",
                "weather/gfs_sync.py",
                "equities/scheduled.py",
                "options/volatility/scheduled.py",
                "equities/options_scheduled.py",
                "events/sync.py",  # Release ingestion
                "events/sync.py",  # Reaction analytics
                "fast/build_infrastructure_status.py",
                "energy/sync.py",
                "asof/61_current_trading_snapshot.py",
                "petroleum_trade/sync.py",
                "trade_mirror/build.py",
                "russian_seaborne/sync.py",
                "macro_market/sync_publisher_vintages.py",
                "market_context/prepare.py",
                "sync_options.py",
                "sync_options.py",
                "sync_options.py",
                "market_signals/sync.py",
                "trading_signals/sync.py",
                "assessment/prepare.py",
            ],
        )

    def test_offline_trade_preparation_does_not_mask_collection_failure(self):
        from backend.orchestration.runner import TierRun
        from backend.orchestration.tiers import ALL, STAGES, Step

        run = TierRun(ALL)
        with (
            patch(
                "subprocess.run",
                side_effect=[
                    SimpleNamespace(returncode=1),
                    SimpleNamespace(returncode=0),
                ],
            ),
            patch("builtins.print"),
        ):
            run.run(Step("petroleum_trade/sync.py", 300))
            run.run(STAGES["petroleum_trade/sync.py --prepare-only"], kind="stage")
        self.assertEqual(run.records["petroleum_trade/sync.py"].exit, 1)
        self.assertEqual(run.records["petroleum_trade/sync.py --prepare-only"].exit, 0)

    def test_mirror_keeps_previous_publication_when_preparation_fails(self):
        from contextlib import nullcontext
        from dataclasses import replace
        from backend.orchestration.runner import TierRun
        from backend.orchestration.tiers import SLOW, PETROLEUM_PREPARE, TRADE_MIRROR

        run = TierRun(replace(SLOW, stages=(PETROLEUM_PREPARE, TRADE_MIRROR)))
        with (
            patch(
                "subprocess.run", return_value=SimpleNamespace(returncode=1)
            ) as child,
            patch("builtins.print"),
            patch("backend.orchestration.runner.write_progress"),
            patch(
                "backend.orchestration.runner.stage_lock", return_value=nullcontext()
            ),
        ):
            run.run_stages()
        child.assert_called_once()
        self.assertEqual(run.records[PETROLEUM_PREPARE].status, "failed")
        self.assertEqual(run.records[TRADE_MIRROR].status, "skipped")

    def test_timeout_is_reported_and_next_source_runs(self):
        import subprocess

        called = []

        def run(args, cwd, **kwargs):
            step = kwargs["env"]["SR_STEP"].split()[0]
            called.append(step)
            if step == "fast/a.py":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return SimpleNamespace(returncode=0)

        sources = (
            registry.SourcePipeline("a", "fast/a.py", "fast/av.py"),
            registry.SourcePipeline("b", "fast/b.py", "fast/bv.py"),
        )
        with (
            patch.object(registry, "SOURCE_PIPELINES", sources),
            patch(
                "backend.orchestration.runner.ibkr_reachable",
                return_value=(False, "closed"),
            ),
            patch("subprocess.run", side_effect=run),
            patch("builtins.print"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch("backend.collectors.monitoring.provider_state.report_noncollection"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch.dict(
                "os.environ",
                {
                    "SR_SYNC_STATUS_PATH": str(
                        Path(tempfile.gettempdir()) / "oil_sync_status_test.json"
                    )
                },
            ),
            self.assertRaises(SystemExit),
        ):
            with patch("sys.argv", ["sync_all.py"]):
                run_sync_all()
        self.assertIn("fast/bv.py", called)
        self.assertNotIn("fast/av.py", called)

    def test_schema_headers_are_unambiguous(self):
        for name, columns in SCHEMAS.items():
            self.assertEqual(len(columns), len(set(columns)), name)
        self.assertNotIn("inferred_status", SCHEMAS["claims"])
        self.assertIn(
            "evidence_revision_ids_json", SCHEMAS["infrastructure_status_daily"]
        )


if __name__ == "__main__":
    unittest.main()
