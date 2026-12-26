"""Scheduler handoff and runner interruption against controlled local processes."""

from datetime import timedelta
import fcntl
import signal
import subprocess
import sys
import time

import pytest

from backend.orchestration import scheduler as module
from backend.orchestration.source_status import iso, read_json, utc_now

pytestmark = pytest.mark.integration


def wait_for(predicate, process):
    deadline = time.monotonic() + 45
    while not predicate():
        if process.poll() is not None:
            pytest.fail(f"controlled subprocess exited early with {process.returncode}")
        if time.monotonic() > deadline:
            pytest.fail("controlled subprocess did not become ready")
        time.sleep(0.02)


def test_adoption_checks_process_identity_without_a_job_age_limit(tmp_path):
    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    with subprocess.Popen(command, start_new_session=True) as child:
        try:
            identity = module.process_identity(child.pid)
            if identity is None:
                pytest.skip("process metadata is unavailable in this sandbox")
            started, _, _, _ = identity
            run = {
                "pid": child.pid,
                "started_at": iso(started - timedelta(days=2)),
                "process_started_at": iso(started),
                "command": command[1:],
                "sources": [],
                "tier": "fast",
            }
            scheduler = module.Scheduler(tmp_path)
            scheduler.state["active"]["fast"] = run
            scheduler.save(utc_now())
            replacement = module.Scheduler(tmp_path)
            replacement.reap(utc_now())
            assert "fast" in replacement.state["active"]
            # Simulate the same PID and argv now referring to a different birth.
            run = replacement.state["active"]["fast"]
            run["process_started_at"] = iso(started - timedelta(days=2))
            assert not module.adopted_alive(run, run["command"])
            assert child.poll() is None
        finally:
            child.terminate()


def test_scheduler_term_preserves_collector_stops_transient_worker_and_drains_history(
    tmp_path,
):
    script = """
import os, signal, subprocess, sys
from pathlib import Path
from queue import Queue
from threading import Thread
from backend.orchestration import scheduler as m
from backend.orchestration.source_status import iso, utc_now

root = Path(sys.argv[1])
s = m.Scheduler(root, maintenance=False)
command = [sys.executable, "-c", "import time; time.sleep(30)"]
collector = subprocess.Popen(command, start_new_session=True)
worker = subprocess.Popen(command, start_new_session=True)
s.report_process = worker
s.state["active"]["fast"] = dict(pid=collector.pid, started_at=iso(utc_now()), command=command[1:])
m.record_job_history = lambda: (root / "history").touch()
s.history_queue = Queue()
s.history_queue.put(())
Thread(target=s.write_job_history, daemon=True).start()
def tick():
    os.kill(os.getpid(), signal.SIGTERM)
s.tick = tick
m.obs.prune = lambda: None
try:
    s.run_forever()
    assert collector.poll() is None
    assert worker.poll() is not None
    assert s.history_drained.is_set()
finally:
    collector.terminate()
    collector.wait(timeout=5)
    if worker.poll() is None:
        worker.kill()
        worker.wait(timeout=5)
"""
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], check=True, timeout=60
    )
    state = read_json(tmp_path / module.source_status.SCHEDULER_STATE, {})
    assert state["stopped_at"]
    assert state["active"]["fast"]
    assert (tmp_path / "history").exists()


def test_runner_sigterm_stops_its_step_before_releasing_lock(tmp_path):
    lock = tmp_path / "collector.lock"
    ready = tmp_path / "ready"
    term = tmp_path / "term"
    step = """
import fcntl, os, signal, sys, time
from pathlib import Path
with open(sys.argv[1], "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    signal.signal(signal.SIGTERM, lambda *_: (Path(sys.argv[3]).touch(), sys.exit(0)))
    Path(sys.argv[2]).write_text(str(os.getpid()))
    time.sleep(30)
"""
    parent = """
import os, sys
from pathlib import Path
from backend.orchestration import runner
from backend.orchestration.tiers import FAST
from backend.common.process_group import run_process_group
runner.ensure_run_isolated = lambda *a, **kw: None
runner.run_tier = lambda *a, **kw: run_process_group(
    [sys.executable, "-c", sys.argv[1], *sys.argv[2:]],
    cwd=Path.cwd(), env=os.environ.copy(), timeout=20, termination_grace=0.25,
)
raise SystemExit(runner.cli(FAST, []))
"""
    with subprocess.Popen(
        [sys.executable, "-c", parent, step, str(lock), str(ready), str(term)],
        start_new_session=True,
    ) as runner:
        try:
            wait_for(lambda: ready.exists() and ready.stat().st_size, runner)
            runner.send_signal(signal.SIGTERM)
            assert runner.wait(timeout=5) == 128 + signal.SIGTERM
            assert term.exists()
            with lock.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            if runner.poll() is None:
                runner.terminate()
                runner.wait(timeout=5)


def test_process_group_permission_error_still_reaps_the_child(monkeypatch):
    from unittest.mock import Mock

    from backend.common import process_group

    child = Mock(pid=12345, returncode=None)

    def signal_group(pid, signum):
        assert pid == child.pid
        if signum == signal.SIGKILL:
            raise PermissionError

    monkeypatch.setattr(process_group.os, "killpg", signal_group)
    process_group._terminate_process_group(child, grace=0)
    child.kill.assert_called_once_with()
    child.wait.assert_called_once_with()
