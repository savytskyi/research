"""The sync entry point is fail-closed under tests (orchestration/isolation.py).

A test ran sync_all.py through runpy as __main__; from a separate development virtualenv the launcher replaced pytest
with the repository's Python (os.execv), the mocks vanished and a real synchronization ran. Every test here runs with
interpreter replacement, child processes and network connections blocked, and asserts none of them was attempted.
"""

import dataclasses
import os
import runpy
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import scripts.sync_all as sync_all
from backend.common import process_group
from backend.orchestration import isolation, runner
from backend.orchestration.isolation import TestIsolationError
from backend.orchestration.tiers import ALL, DAILY


class Blocked(AssertionError):
    pass


class BlockedEffects(unittest.TestCase):
    """Interpreter replacement, process creation and network connections raise and are recorded."""

    def setUp(self):
        self.attempts = []

        def blocker(name):
            def blocked(*args, **kwargs):
                self.attempts.append(name)
                raise Blocked(f"{name} attempted under a test")

            return blocked

        targets = [
            ("os", name)
            for name in (
                "execv",
                "execve",
                "execvp",
                "execvpe",
                "posix_spawn",
                "posix_spawnp",
                "fork",
                "system",
            )
            if hasattr(os, name)
        ]
        for module, name in targets:
            self.patch(
                patch.object(
                    sys.modules[module], name, side_effect=blocker(f"{module}.{name}")
                )
            )
        self.patch(
            patch.object(subprocess, "Popen", side_effect=blocker("subprocess.Popen"))
        )
        self.patch(
            patch.object(
                socket,
                "create_connection",
                side_effect=blocker("socket.create_connection"),
            )
        )
        self.patch(
            patch.object(
                socket.socket, "connect", side_effect=blocker("socket.connect")
            )
        )
        self.patch(
            patch.object(
                socket.socket, "connect_ex", side_effect=blocker("socket.connect_ex")
            )
        )
        self.patch(patch("builtins.print"))
        self.temp = Path(tempfile.mkdtemp(prefix="oil-sync-isolation-"))
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.temp, ignore_errors=True)
        )
        self.status = self.temp / "state" / "sync_status.json"
        self.status.parent.mkdir()

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def tearDown(self):
        self.assertEqual(self.attempts, [], "a blocked effect was attempted")


class LauncherTests(BlockedEffects):
    def test_test_detection(self):
        self.assertTrue(isolation.under_test({isolation.TEST_ENV: "1"}, {}))
        self.assertTrue(isolation.under_test({"PYTEST_CURRENT_TEST": "x"}, {}))
        self.assertTrue(isolation.under_test({}, {"pytest": object()}))
        unittest_main = SimpleNamespace(
            __spec__=SimpleNamespace(name="unittest.__main__")
        )
        self.assertTrue(isolation.under_test({}, {"__main__": unittest_main}))
        production_main = SimpleNamespace(__spec__=None)
        self.assertFalse(
            isolation.under_test({"PATH": "/usr/bin"}, {"__main__": production_main})
        )


class OrchestrationRegressionTests(BlockedEffects):
    """The orchestration test's pattern, from a separate dev venv: no interpreter replacement, no real child."""

    def mocked_run(self):
        calls = []

        def fake_run(args, cwd, **kwargs):
            calls.append(kwargs["env"]["SR_STEP"].split()[0])
            return SimpleNamespace(returncode=0)

        for patcher in (
            patch("subprocess.run", side_effect=fake_run),
            patch.object(
                runner, "ibkr_reachable", return_value=(False, "IBKR closed (test)")
            ),
            patch.object(runner, "record_snapshot_skip"),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch("backend.collectors.monitoring.provider_state.report_noncollection"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch.dict(os.environ, {"SR_SYNC_STATUS_PATH": str(self.status)}),
        ):
            self.patch(patcher)
        return calls

    def test_legacy_subprocess_mock_still_works_during_first_import(self):
        command = ["synthetic-job"]
        with patch(
            "subprocess.run", return_value=SimpleNamespace(returncode=7)
        ) as fake_run:
            # Load a fresh copy without changing the module cached by other tests.
            launcher = runpy.run_path(process_group.__file__)["run_process_group"]
            code = launcher(command, cwd=self.temp, timeout=1, env={})

        self.assertEqual(code, 7)
        fake_run.assert_called_once_with(
            command, cwd=self.temp, timeout=1, env={}, stdout=None, stderr=None
        )

    def test_main_from_a_separate_venv_runs_in_process_under_its_mocks(self):
        self.patch(
            patch.object(sys, "argv", [str(Path(sync_all.__file__).resolve())])
        )  # as runpy would set it
        calls = self.mocked_run()
        self.assertEqual(sync_all.main([]), 0)
        self.assertIn("pipeline/01_validate.py", calls)
        self.assertTrue(self.status.exists())


class RunGuardTests(BlockedEffects):
    """A sync started under a test without the isolation it needs is refused before any lock, status or job."""

    def setUp(self):
        super().setUp()
        self.patch(patch.dict(os.environ, {"SR_SYNC_STATUS_PATH": str(self.status)}))
        self.isolated = [
            patch("subprocess.run", return_value=SimpleNamespace(returncode=0)),
            patch.object(runner, "ibkr_reachable", return_value=(False, "closed")),
            patch.object(runner, "record_snapshot_skip"),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
        ]

    def isolate(self, *, without=()):
        for patcher in self.isolated:
            if patcher.attribute not in without:
                self.patch(patcher)

    def assert_refused(self, pattern, call=lambda: sync_all.main([])):
        with self.assertRaisesRegex(TestIsolationError, pattern):
            call()
        self.assertEqual(
            list(self.status.parent.iterdir()), [], "a lock or status file was written"
        )

    def test_real_job_launcher_is_refused(self):
        self.isolate(without=("run",))
        self.assert_refused("job launcher is real")

    def test_real_job_launcher_is_refused_for_a_direct_run_tier_call(self):
        self.isolate(without=("run",))
        self.assert_refused("job launcher is real", lambda: runner.run_tier(DAILY))

    def test_real_ibkr_preflight_is_refused(self):
        self.isolate(without=("ibkr_reachable",))
        self.assert_refused("connect to IBKR")

    def test_real_snapshot_skip_record_is_refused(self):
        self.isolate(without=("record_snapshot_skip",))
        self.assert_refused("Telegram alert")

    def test_skip_options_needs_no_ibkr_mocks(self):
        self.isolate(without=("ibkr_reachable", "record_snapshot_skip"))
        with patch.object(runner, "run_tier", return_value=0) as run_tier:
            self.assertEqual(sync_all.main(["--skip-options"]), 0)
        run_tier.assert_called_once()

    def test_status_path_must_be_temporary_and_outside_the_checkout(self):
        self.isolate()
        for value in (
            "",
            str(isolation.CHECKOUT / "state" / "sync_status.json"),
            str(Path.home() / "oil-sync-isolation-never-created" / "sync_status.json"),
        ):
            with (
                self.subTest(value=value),
                patch.dict(os.environ, {"SR_SYNC_STATUS_PATH": value}),
            ):
                self.assert_refused("SR_SYNC_STATUS_PATH")

    def test_storage_and_log_directories_must_be_temporary(self):
        self.isolate()
        for name in ("SR_STORAGE_DIR", "SR_LOG_DIR"):
            with (
                self.subTest(name=name),
                patch.dict(os.environ, {name: str(isolation.CHECKOUT / "data" / "db")}),
            ):
                self.assert_refused(name)

    def test_checkout_provider_health_writers_must_be_mocked(self):
        self.isolate(without=("write_health_report", "report_noncollection"))
        self.assert_refused("write_health_report.*\n.*report_noncollection")

    def test_health_writers_may_run_against_a_temporary_root(self):
        self.isolate(without=("write_health_report", "report_noncollection"))
        tier = dataclasses.replace(
            ALL, options=(), collection=(), fast_sources=(), stages=(), model=False
        )
        with (
            patch.object(runner, "ROOT", self.temp / "root"),
            patch.object(runner, "run_tier", return_value=0),
        ):
            runner.ensure_run_isolated(tier)

    def test_browser_is_refused(self):
        self.isolate()
        with patch.object(sys.stdin, "isatty", return_value=True):
            self.assert_refused("open Chrome")

    def test_guard_is_a_no_op_outside_tests(self):
        with patch.object(isolation, "under_test", return_value=False):
            runner.ensure_run_isolated(
                ALL
            )  # nothing mocked, no temporary paths: still no refusal


if __name__ == "__main__":
    unittest.main()
