"""Regression coverage for non-collection versus genuine pipeline failures."""

import json
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import dataclasses
import pytest

from backend.orchestration import runner
from backend.orchestration.tiers import ALL
from backend.markets.energy.shipping import PortWatchProvider
from backend.collectors.monitoring import (
    collect_portwatch,
    collect_portwatch_global,
    portwatch,
    portwatch_global,
    registry,
)
from backend.collectors.monitoring.provider_state import ProviderResult


def grant(root):
    path = root / "config/portwatch_usage.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "basis": "written_permission",
                "written_permission": True,
                "permission_reference": "OFFLINE TEST ONLY",
                "decided_on": "2026-10-10",
            }
        )
    )


class ProviderStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.test_root = Path(directory.name)

    def test_collection_states_and_enabled_failure_isolation(self):
        for state, code in [
            ("permission_required", 20),
            ("disabled", 21),
            ("unavailable", 22),
            ("failed", 1),
            ("failed", 124),
            ("success", 0),
        ]:
            with self.subTest(state=state, code=code):
                sources = (
                    registry.SourcePipeline("a", "a.py", "av.py"),
                    registry.SourcePipeline("b", "b.py", "bv.py"),
                )
                calls, results = [], {}

                def run(step, timeout):
                    calls.append(step)
                    return code if step == "a.py" else 0

                with patch.object(registry, "SOURCE_PIPELINES", sources):
                    failures = registry.run_fast_pipeline(
                        run, provider_results=results, root=self.test_root
                    )
                self.assertEqual(results["a"]["state"], state)
                self.assertEqual(
                    failures, [("a.py", code)] if state == "failed" else []
                )
                self.assertIn("bv.py", calls)
                self.assertEqual("av.py" in calls, state == "success")

    def test_opt_in_disabled_and_preflight_states_skip_subprocesses(self):
        for state in ["permission_required", "disabled", "unavailable"]:
            sources = (
                registry.SourcePipeline(
                    "off", "off.py", "offv.py", opt_in_env="TEST_PROVIDER_ENABLED"
                ),
                registry.SourcePipeline(
                    "gated",
                    "gated.py",
                    "gatedv.py",
                    access_check=lambda *_: ProviderResult(state, "review pending"),
                ),
            )
            run, results = Mock(return_value=0), {}
            with (
                patch.object(registry, "SOURCE_PIPELINES", sources),
                patch.object(registry, "DERIVED_STEPS", ("derive.py",)),
                patch.dict("os.environ", {"TEST_PROVIDER_ENABLED": "0"}),
            ):
                self.assertEqual(
                    registry.run_fast_pipeline(run, results, root=self.test_root), []
                )
            run.assert_not_called()
            self.assertEqual(results["off"]["state"], "disabled")
            self.assertEqual(results["gated"]["state"], state)

    def test_validation_exit_codes_are_never_skips(self):
        for code in (1, 20, 21, 22):
            source = registry.SourcePipeline("a", "a.py", "av.py")
            with patch.object(registry, "SOURCE_PIPELINES", (source,)):
                results = {}
                failed = registry.run_fast_pipeline(
                    lambda step, _: code if step == "av.py" else 0,
                    results,
                    root=self.test_root,
                )
            self.assertEqual(failed, [("av.py", code)])
            self.assertEqual(results["a"]["state"], "failed")

    def test_preflight_exception_isolated(self):
        source = registry.SourcePipeline(
            "a", "a.py", "av.py", access_check=Mock(side_effect=ValueError("broken"))
        )
        other = registry.SourcePipeline("b", "b.py", "bv.py")
        run = Mock(return_value=0)
        with patch.object(registry, "SOURCE_PIPELINES", (source, other)):
            results = {}
            self.assertEqual(
                registry.run_fast_pipeline(run, results, root=self.test_root),
                [("a.py", 1)],
            )
        self.assertEqual(results["a"]["state"], "failed")
        self.assertEqual(run.call_count, 2)

    def test_sync_all_noncollection_does_not_fail_or_claim_success(self):
        for state in ["permission_required", "disabled", "unavailable", "failed"]:
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = registry.SourcePipeline(
                    "gated",
                    "fast/gated.py",
                    "fast/validate_gated.py",
                    access_check=lambda *_: ProviderResult(state, "pending"),
                )
                with (
                    patch.object(runner, "ROOT", root),
                    patch.object(registry, "SOURCE_PIPELINES", (source,)),
                    patch(
                        "backend.orchestration.runner.ibkr_reachable",
                        return_value=(False, "closed"),
                    ),
                    patch("backend.orchestration.runner.record_snapshot_skip"),
                    patch("subprocess.run", return_value=SimpleNamespace(returncode=0)),
                    patch.object(runner.sync_report, "watermark", return_value=0),
                    patch.object(runner.sync_report, "report", return_value=[]),
                    patch("builtins.print"),
                    patch.dict(
                        "os.environ", {"SR_SYNC_STATUS_PATH": str(root / "status.json")}
                    ),
                ):
                    code = runner.run_tier(dataclasses.replace(ALL, collection=()))
                    self.assertEqual(code, 1 if state == "failed" else 0)
                status = json.loads((root / "status.json").read_text())
                self.assertEqual(status["providers"]["gated"]["state"], state)
                self.assertEqual(bool(status["failed"]), state == "failed")
                self.assertNotIn("fast/gated.py", status["steps"])
                self.assertIn("energy/sync.py", status["steps"])

    def test_permission_guard_precedes_invalid_config_manifest_and_history(self):
        for module, source, reader in [
            (portwatch, "portwatch", "read_generation"),
            (portwatch_global, "portwatch_global", "read_manifest"),
        ]:
            for malformed in [b'{"invalid":true}', b"{not json"]:
                with (
                    self.subTest(source=source, malformed=malformed),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    pointer = root / f"data/clean/{source}/current.json"
                    pointer.parent.mkdir(parents=True)
                    pointer.write_bytes(malformed)
                    history = pointer.parent / "historical.bin"
                    history.write_bytes(b"preserve history")
                    health = root / "state" / f"{source}_health.json"
                    health.parent.mkdir()
                    health.write_text(
                        json.dumps(
                            {
                                "last_success_at": "2026-10-01",
                                "freshness_status": "stale",
                            }
                        )
                    )
                    client = Mock()
                    with (
                        patch.object(
                            module,
                            reader,
                            side_effect=AssertionError("History must not be read"),
                        ),
                        patch.object(
                            module,
                            "check_config",
                            side_effect=AssertionError("Config must not be parsed"),
                        ),
                    ):
                        result = module.sync(root, {}, client=client)
                    self.assertEqual(result.state, "permission_required")
                    self.assertEqual(result.exit_code, 20)
                    self.assertEqual(client.mock_calls, [])
                    self.assertEqual(pointer.read_bytes(), malformed)
                    self.assertEqual(history.read_bytes(), b"preserve history")
                    row = json.loads(health.read_text())
                    self.assertEqual(row["poll_status"], "permission_required")
                    self.assertEqual(row["last_success_at"], "2026-10-01")
                    self.assertEqual(row["freshness_status"], "stale")

    def test_recovery_after_explicit_grant_resumes_validation_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".env").write_text("DATA_SOURCE_PORTWATCH_ENABLED=true\n")
            pointer = root / "data/clean/portwatch/current.json"
            pointer.parent.mkdir(parents=True)
            pointer.write_text('{"invalid":true}')
            self.assertEqual(portwatch.sync(root, {}).state, "permission_required")
            grant(root)
            self.assertEqual(PortWatchProvider(root).status().state, "available")
            config = json.loads(
                (
                    Path(__file__).resolve().parents[1] / "config/portwatch.json"
                ).read_text()
            )
            with self.assertRaises(
                KeyError
            ):  # Enabled runs must expose genuine cache errors.
                portwatch.sync(root, config, client=Mock(receipts=[]))
            self.assertEqual(pointer.read_text(), '{"invalid":true}')
            source = registry.SourcePipeline(
                "portwatch",
                "collect.py",
                "validate.py",
                access_check=registry.portwatch_access,
            )
            with patch.object(registry, "SOURCE_PIPELINES", (source,)):
                run, results = Mock(return_value=0), {}
                self.assertEqual(registry.run_fast_pipeline(run, results, root), [])
            self.assertEqual(run.call_count, 2)
            self.assertEqual(results["portwatch"]["state"], "success")

    def test_collector_commands_emit_reserved_skip_and_real_failure_codes(self):
        for command, entry, loader in [
            (collect_portwatch, "sync_from_global", "load_json"),
            (collect_portwatch_global, "sync", "load_config"),
        ]:
            for state in ("permission_required", "disabled", "unavailable"):
                outcome = ProviderResult(state, "offline test")
                with (
                    self.subTest(command=command.__name__, state=state),
                    patch.object(command, entry, return_value=outcome),
                    patch.object(command, loader, return_value={}),
                    patch.object(command, "portwatch_access", return_value=None),
                    patch.object(command, "append_run_log") as log,
                    patch("builtins.print"),
                ):
                    self.assertEqual(command.main([]), outcome.exit_code)
                log.assert_not_called()
        with (
            patch.object(
                collect_portwatch_global, "portwatch_access", return_value=None
            ),
            patch.object(collect_portwatch_global, "load_config", return_value={}),
            patch.object(
                collect_portwatch_global,
                "sync",
                return_value={
                    "datasets": {
                        "ports": {"status": "ok"},
                        "chokepoints": {"status": "failed"},
                    }
                },
            ),
            patch.object(collect_portwatch_global, "append_run_log") as log,
            patch("builtins.print"),
        ):
            self.assertEqual(collect_portwatch_global.main([]), 1)
        self.assertEqual(log.call_args.args[2], "failed")

    def test_granted_permission_recovers_to_verified_fixture_collection(self):
        from tests.test_portwatch_global import (
            FakeArcGIS,
            synthetic_config as sample_config,
        )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            api = FakeArcGIS()
            client = portwatch_global.GlobalClient(root, fetch=api)
            config = sample_config()
            self.assertEqual(
                portwatch_global.sync(root, config, client=client).state,
                "permission_required",
            )
            self.assertEqual(api.calls, [])
            grant(root)
            countries = root / "config/countries.json"
            countries.write_bytes(
                (
                    Path(__file__).resolve().parents[1] / "config/countries.json"
                ).read_bytes()
            )
            with patch("builtins.print"):
                manifest = portwatch_global.sync(root, config, client=client)
                portwatch_global.validate_committed(root, config)
            self.assertTrue(api.calls)
            self.assertTrue(
                all(row["status"] == "ok" for row in manifest["datasets"].values())
            )
            pointer = root / "data/clean/portwatch_global/current.json"
            committed = pointer.read_bytes()
            (root / "config/portwatch_usage.json").unlink()
            self.assertEqual(
                portwatch_global.sync(root, config, client=client).state,
                "permission_required",
            )
            self.assertEqual(pointer.read_bytes(), committed)

    def test_pruning_never_deletes_current_objects_when_commit_times_tie(self):
        for current_id in range(4):
            with (
                self.subTest(current_id=current_id),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                base = root / portwatch_global.CLEAN
                (base / "generations").mkdir(parents=True)
                (base / "objects").mkdir()
                for i in range(4):
                    entry = {
                        "path": f"{portwatch_global.CLEAN}/objects/{i}.json",
                        "sha256": "",
                    }
                    (root / entry["path"]).write_text(str(i))
                    manifest = {
                        "generation": str(i),
                        "committed_at": "2026-10-10T00:00:00Z",
                        "files": {
                            "coverage": entry,
                            "disruptions": entry,
                            "snapshot": entry,
                            "series": {},
                        },
                    }
                    (base / "generations" / f"{i}.json").write_text(
                        json.dumps(manifest)
                    )
                    if i == current_id:
                        (base / "current.json").write_text(json.dumps(manifest))
                portwatch_global.prune(root, 2)
                self.assertEqual(len(list((base / "generations").glob("*.json"))), 2)
                self.assertTrue((base / "objects" / f"{current_id}.json").exists())
                self.assertTrue((base / "generations" / f"{current_id}.json").exists())

    def test_existing_optional_gfw_commands_use_noncollection_protocol(self):
        from backend.collectors.monitoring import gfw, gfw_shipping

        root = Path(__file__).resolve().parents[1]
        for module, script in [
            (gfw, "collect_gfw.py"),
            (gfw_shipping, "collect_gfw_shipping.py"),
        ]:
            with (
                self.subTest(script=script),
                patch.object(module, "sync", return_value=None),
                patch.object(gfw, "token_from_env", return_value=""),
                patch("sys.argv", [script]),
                patch("builtins.print"),
                patch("backend.storage.system.append_run_log"),
                self.assertRaises(SystemExit) as raised,
            ):
                runpy.run_path(
                    str(root / "backend/collectors/monitoring" / script),
                    run_name="__main__",
                )
            self.assertEqual(raised.exception.code, 20)

    def test_invalid_preflight_results_are_failures_and_other_sources_continue(self):
        for hook in (
            lambda *_: SimpleNamespace(state="unknown"),
            lambda *_: ProviderResult("typo"),
        ):
            sources = (
                registry.SourcePipeline(
                    "broken", "broken.py", "brokenv.py", access_check=hook
                ),
                registry.SourcePipeline("other", "other.py", "otherv.py"),
            )
            run, results = Mock(return_value=0), {}
            with patch.object(registry, "SOURCE_PIPELINES", sources):
                self.assertEqual(
                    registry.run_fast_pipeline(run, results, root=self.test_root),
                    [("broken.py", 1)],
                )
            self.assertEqual(results["broken"]["state"], "failed")
            self.assertEqual(run.call_count, 2)

    def test_opt_in_disabled_updates_health_without_claiming_a_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "state/optional_health.json"
            path.parent.mkdir()
            prior = {
                "poll_status": "ok",
                "last_success_at": "2026-10-01",
                "latest_observation_at": "2026-09-30",
                "freshness_status": "stale",
            }
            path.write_text(json.dumps(prior))
            source = registry.SourcePipeline(
                "optional", "collect.py", "validate.py", opt_in_env="OPTIONAL_ENABLED"
            )
            with (
                patch.object(registry, "SOURCE_PIPELINES", (source,)),
                patch.dict("os.environ", {"OPTIONAL_ENABLED": "0"}),
            ):
                run, results = Mock(return_value=0), {}
                self.assertEqual(registry.run_fast_pipeline(run, results, root), [])
            run.assert_not_called()
            current = json.loads(path.read_text())
            self.assertEqual(current["poll_status"], "disabled")
            report = (root / "reports/fast_source_freshness.csv").read_text()
            self.assertIn("optional", report)
            self.assertIn("disabled", report)
            for field in (
                "last_success_at",
                "latest_observation_at",
                "freshness_status",
            ):
                self.assertEqual(current[field], prior[field])

    def test_direct_portwatch_commands_guard_before_reading_configuration(self):
        for command, loader in [
            (collect_portwatch, "load_json"),
            (collect_portwatch_global, "load_config"),
        ]:
            with (
                tempfile.TemporaryDirectory() as directory,
                self.subTest(command=command.__name__),
                patch.object(command, "ROOT", Path(directory)),
                patch.object(
                    command,
                    loader,
                    side_effect=AssertionError("Config must not be read"),
                ) as load,
                patch("builtins.print"),
            ):
                self.assertEqual(command.main([]), 20)
            load.assert_not_called()

    def test_orchestrator_failure_keeps_collector_detail(self):
        from backend.collectors.monitoring.provider_state import record_noncollection

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "state/portwatch_global_health.json"
            path.parent.mkdir()
            path.write_text(
                json.dumps(
                    {
                        "poll_status": "partial",
                        "last_success_at": "2026-10-10",
                        "detail": "chokepoints: failed (refusing to withdraw them)",
                    }
                )
            )
            record_noncollection(
                root, "portwatch_global", ProviderResult("failed", "collect.py: exit 1")
            )
            row = json.loads(path.read_text())
            self.assertEqual(row["poll_status"], "failed")
            self.assertIn("collect.py: exit 1", row["detail"])
            self.assertIn("refusing to withdraw", row["detail"])
            self.assertEqual(row["last_success_at"], "2026-10-10")

    def test_noncollection_telemetry_failure_cannot_change_permission_status(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "backend.collectors.monitoring.provider_state.record_noncollection",
                side_effect=OSError("disk full"),
            ),
            patch("builtins.print"),
        ):
            root = Path(directory)
            self.assertEqual(portwatch.sync(root, {}).state, "permission_required")
            self.assertEqual(
                portwatch.sync_from_global(root, {}).state, "permission_required"
            )
            self.assertEqual(
                portwatch_global.sync(root, {}).state, "permission_required"
            )

    def test_missing_gfw_credentials_stay_nonfatal_when_run_log_fails(self):
        from backend.collectors.monitoring import gfw, gfw_shipping

        repo = Path(__file__).resolve().parents[1]
        for module, script in [
            (gfw, "collect_gfw.py"),
            (gfw_shipping, "collect_gfw_shipping.py"),
        ]:
            with (
                self.subTest(script=script),
                patch.object(module, "sync", return_value=None),
                patch.object(gfw, "token_from_env", return_value=""),
                patch("sys.argv", [script]),
                patch("builtins.print"),
                patch(
                    "backend.storage.system.append_run_log",
                    side_effect=OSError("disk full"),
                ),
                self.assertRaises(SystemExit) as raised,
            ):
                runpy.run_path(
                    str(repo / "backend/collectors/monitoring" / script),
                    run_name="__main__",
                )
            self.assertEqual(raised.exception.code, 20)

    def test_enabled_portwatch_command_failure_updates_health(self):
        for command, loader, source, entry in [
            (collect_portwatch, "load_json", "portwatch", "sync_from_global"),
            (collect_portwatch_global, "load_config", "portwatch_global", "sync"),
        ]:
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with (
                    patch.object(command, "ROOT", root),
                    patch.object(command, loader, return_value={}),
                    patch.object(command, "portwatch_access", return_value=None),
                    patch.object(
                        command, entry, side_effect=ValueError("Corrupt generation")
                    ),
                    patch.object(command, "append_run_log"),
                    patch("builtins.print"),
                ):
                    self.assertEqual(command.main([]), 1)
                health = json.loads(
                    (root / "state" / f"{source}_health.json").read_text()
                )
                self.assertEqual(health["poll_status"], "failed")
                self.assertIn("Corrupt generation", health["detail"])

    def test_enabled_failures_replace_old_ok_health_and_preserve_prior_success(self):
        for failed_step in ("collect.py", "validate.py"):
            with (
                self.subTest(failed_step=failed_step),
                tempfile.TemporaryDirectory() as directory,
            ):
                root = Path(directory)
                path = root / "state/enabled_health.json"
                path.parent.mkdir()
                path.write_text(
                    json.dumps({"poll_status": "ok", "last_success_at": "2026-10-01"})
                )
                source = registry.SourcePipeline("enabled", "collect.py", "validate.py")
                with patch.object(registry, "SOURCE_PIPELINES", (source,)):
                    failures = registry.run_fast_pipeline(
                        lambda step, _: 1 if step == failed_step else 0, root=root
                    )
                self.assertEqual(failures, [(failed_step, 1)])
                health = json.loads(path.read_text())
                self.assertEqual(health["poll_status"], "failed")
                self.assertEqual(health["last_success_at"], "2026-10-01")
                self.assertIn(failed_step, health["detail"])

    def test_locked_count_reporting_does_not_gate_collection_or_hide_failures(self):
        import sqlite3

        for phase in ("watermark", "report"):
            for code in (0, 1):
                with (
                    self.subTest(phase=phase, code=code),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    source = registry.SourcePipeline(
                        "enabled", "fast/collect_enabled.py", "fast/validate_enabled.py"
                    )

                    def run(args, **kwargs):
                        return SimpleNamespace(
                            returncode=code
                            if args[2].endswith(".collect_enabled")
                            else 0
                        )

                    with (
                        patch.object(runner, "ROOT", root),
                        patch.object(registry, "SOURCE_PIPELINES", (source,)),
                        patch(
                            "backend.orchestration.runner.ibkr_reachable",
                            return_value=(False, "closed"),
                        ),
                        patch("backend.orchestration.runner.record_snapshot_skip"),
                        patch.object(
                            runner.sync_report, "watermark", return_value=0
                        ) as mark,
                        patch.object(
                            runner.sync_report, "report", return_value=[]
                        ) as counts,
                        patch("subprocess.run", side_effect=run) as steps,
                        patch("builtins.print"),
                        patch.dict(
                            "os.environ",
                            {"SR_SYNC_STATUS_PATH": str(root / "status.json")},
                        ),
                    ):
                        (
                            mark if phase == "watermark" else counts
                        ).side_effect = sqlite3.OperationalError("database is locked")
                        self.assertEqual(
                            runner.run_tier(dataclasses.replace(ALL, collection=())),
                            code,
                        )
                        if phase == "watermark":
                            counts.assert_not_called()
                    status = json.loads((root / "status.json").read_text())
                    self.assertTrue(status["reporting_warnings"])
                    self.assertEqual(bool(status["failed"]), bool(code))
                    self.assertEqual(
                        status["providers"]["enabled"]["state"],
                        "failed" if code else "success",
                    )
                    self.assertTrue(
                        any(
                            call.args[0][1:3] == ["-m", "backend.markets.energy.sync"]
                            for call in steps.call_args_list
                        )
                    )


@pytest.mark.integration
def test_registered_monitoring_source_preserves_success_on_skip(tmp_path, monkeypatch):
    from backend.collectors.monitoring.provider_state import record_noncollection
    from backend.orchestration.tiers import DAILY, focus

    pipeline = registry.SourcePipeline(
        "fixture_feed",
        "fast/collect_fixture_feed.py",
        "fast/validate_fixture_feed.py",
        tier="daily",
    )
    monkeypatch.setattr(
        registry, "SOURCE_PIPELINES", (*registry.SOURCE_PIPELINES, pipeline)
    )
    daily = dataclasses.replace(DAILY, fast_sources=registry.sources_for_tier("daily"))
    selected = focus(daily, jobs=("fast:fixture_feed",))
    calls = []
    failures = registry.run_fast_pipeline(
        lambda script, _: calls.append(script) or 0,
        root=tmp_path,
        sources=selected.fast_sources,
    )
    assert failures == []
    assert calls == [pipeline.collect, pipeline.validate]

    path = tmp_path / "state/fixture_feed_health.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"last_success_at": "2026-01-01T00:00:00Z"}))
    record_noncollection(tmp_path, pipeline.source, ProviderResult("unavailable"))
    state = json.loads(path.read_text())
    assert state["last_success_at"] == "2026-01-01T00:00:00Z"
    assert state["poll_status"] == "unavailable"
    assert state["checked_at"] == state["last_attempt_at"]
    assert (
        "fixture_feed" in (tmp_path / "reports/fast_source_freshness.csv").read_text()
    )
