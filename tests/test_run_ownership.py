"""A run's locks last as long as its processes: real runners, collectors and schedulers killed at a known point."""

import fcntl
import json
import os
import select
import signal
import subprocess
import sys

import pytest

from backend.analytics.market_intelligence import jobrun
from backend.common import process_group
from backend.common.file_lock import try_lock
from backend.common.paths import CHECKOUT
from backend.orchestration import scheduler as scheduling
from backend.orchestration.source_status import utc_now

LIMIT = 60  # only a failing test waits this long
LOCKS = (
    "sync_fast.lock",
    "sync_stage_jodi_01_sync_primary_py.lock",
    "slot.memory_heavy.0.lock",
)

# Reports its pid, then "term" on SIGTERM. It never exits by itself, as a collector stuck in a write would.
COLLECTOR = """
import os, signal, sys
channel = open(sys.argv[1], "w", buffering=1)
signal.signal(signal.SIGTERM, lambda *_: print("term", file=channel))
print(os.getpid(), file=channel)
while True:
    signal.pause()
"""

# A step that starts its collector in another process group, as energy/sync.py does.
NESTED = """
import os, sys
from pathlib import Path
from backend.common.process_group import run_process_group
Path(sys.argv[2]).write_text(str(os.getpid()))
run_process_group(
    [sys.executable, "-c", sys.argv[3], sys.argv[1]],
    cwd=Path.cwd(), env=os.environ.copy(), timeout=600, termination_grace=float(sys.argv[4]),
)
"""

# A real tier run whose one collection step is the command in argv.
RUNNER = """
import functools, json, sys
from backend.orchestration import run_status, runner, step_execution
from backend.orchestration.tiers import Step, Tier
runner.ensure_run_isolated = lambda *a, **kw: None
run_status.write_provider_health = lambda *a, **kw: None
runner.job_command = lambda *a: json.loads(sys.argv[2])
step_execution.run_job_process = functools.partial(step_execution.run_job_process, termination_grace=float(sys.argv[1]))
tier = Tier("fast", "ownership test", collection=(Step("jodi/01_sync_primary.py", 600),), model=False)
raise SystemExit(runner.cli(tier, []))
"""


class Channel:
    """Lines written by a collector, and end of file once it has exited."""

    def __init__(self, path):
        self.path = path
        os.mkfifo(path)
        self.fd = None
        self.open()

    def open(self):
        if self.fd is not None:
            os.close(self.fd)
        self.fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK)
        self.pending = b""

    def line(self):
        while b"\n" not in self.pending:
            assert select.select([self.fd], [], [], LIMIT)[0], "collector is silent"
            data = os.read(self.fd, 100)
            assert data, "collector exited"
            self.pending += data
        line, self.pending = self.pending.split(b"\n", 1)
        return line.decode()

    def wait_closed(self):
        while True:
            assert select.select([self.fd], [], [], LIMIT)[0], "collector still runs"
            if not os.read(self.fd, 100):
                # Linux reports the end of file until the reader opens the pipe again.
                return self.open()


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Start runners of one isolated installation; every process group is gone afterwards."""
    state = tmp_path / "state"
    state.mkdir()
    for name, path in (
        ("SR_RUNTIME_ROOT", tmp_path),
        ("SR_SYNC_STATUS_PATH", state / "sync_status.json"),
        ("SR_STORAGE_DIR", tmp_path / "storage"),
        ("SR_LOG_DIR", tmp_path / "logs"),
        ("PYTHONPATH", CHECKOUT),
    ):
        monkeypatch.setenv(name, str(path))
    run = Run(tmp_path)
    yield run
    for pid in run.groups:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    for process in run.runners:
        process.wait()
    os.close(run.channel.fd)


class Run:
    def __init__(self, root):
        self.root = root
        # Files, not -c: the scheduler compares the command line that ps prints, which escapes line breaks.
        for name, source in (("collector", COLLECTOR), ("runner", RUNNER)):
            (root / f"{name}.py").write_text(source)
        self.channel = Channel(root / "channel")
        self.runners = []
        self.groups = []

    @property
    def collector(self):
        return [sys.executable, str(self.root / "collector.py"), str(self.channel.path)]

    def command(self, step=None, grace=LIMIT):
        return [
            sys.executable,
            str(self.root / "runner.py"),
            str(grace),
            json.dumps(step or self.collector),
        ]

    def start(self, step=None, grace=LIMIT):
        process = subprocess.Popen(self.command(step, grace), start_new_session=True)
        self.runners.append(process)
        self.groups.append(process.pid)
        return process

    def collector_pid(self):
        pid = int(self.channel.line())
        self.groups.append(pid)
        return pid

    def locks(self):
        return [self.root / "state" / name for name in LOCKS]

    def assert_locked(self):
        for path in self.locks():
            with path.open("a") as handle, pytest.raises(BlockingIOError):
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def wait_unlocked(self):
        for path in self.locks():
            with path.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)


@pytest.mark.parametrize("signum", [signal.SIGKILL, signal.SIGHUP])
def test_a_killed_runner_leaves_its_locks_to_the_collector_until_it_ends(run, signum):
    runner = run.start()
    collector = run.collector_pid()
    runner.send_signal(signum)
    assert runner.wait(LIMIT) == -signum
    assert run.channel.line() == "term"
    run.assert_locked()
    assert run.start().wait(LIMIT) == 75, "a second run started beside the collector"
    os.killpg(collector, signal.SIGKILL)
    run.channel.wait_closed()
    run.wait_unlocked()


def test_a_collector_that_ignores_termination_is_killed_and_the_next_run_starts(run):
    runner = run.start(grace=0.2)
    run.collector_pid()
    runner.kill()
    runner.wait(LIMIT)
    run.wait_unlocked()
    run.channel.wait_closed()
    run.start(grace=0.2)
    run.collector_pid()


def test_sigterm_stops_the_collector_before_the_runner_releases_its_locks(run):
    runner = run.start(grace=0.2)
    run.collector_pid()
    runner.terminate()
    assert run.channel.line() == "term"
    assert runner.wait(LIMIT) == 128 + signal.SIGTERM
    run.channel.wait_closed()
    run.wait_unlocked()


def nested(run, grace):
    parent = run.root / "parent"
    return parent, [
        sys.executable,
        "-c",
        NESTED,
        str(run.channel.path),
        str(parent),
        COLLECTOR,
        str(grace),
    ]


def test_a_nested_collector_keeps_the_locks_after_the_runner_and_its_step_are_killed(
    run,
):
    parent, step = nested(run, grace=LIMIT)
    runner = run.start(step)
    collector = run.collector_pid()
    runner.kill()
    runner.wait(LIMIT)
    os.killpg(int(parent.read_text()), signal.SIGKILL)
    assert run.channel.line() == "term"
    run.assert_locked()
    os.killpg(collector, signal.SIGKILL)
    run.wait_unlocked()


def test_the_runner_outlives_the_collector_of_a_crashed_step(run):
    parent, step = nested(run, grace=0.2)
    runner = run.start(step)
    run.collector_pid()
    os.kill(int(parent.read_text()), signal.SIGKILL)
    assert run.channel.line() == "term"
    assert runner.wait(LIMIT) == 1
    # The runner has exited, so the collector must be gone already.
    assert select.select([run.channel.fd], [], [], 0)[0]
    run.channel.wait_closed()
    run.wait_unlocked()


SCHEDULER = """
import json, os, signal, sys
from pathlib import Path
from backend.orchestration import scheduler as m
from backend.orchestration.source_status import utc_now
root = Path(sys.argv[1])
command = json.loads(sys.argv[2])
s = m.Scheduler(root, maintenance=False)
now = utc_now()
log = root / "logs" / "run.log"
s.track_run("fast", "fast", s._popen(command, log), command, log, now, [])
if sys.argv[3] == "saved":
    s.save(now)
print(s.state["active"]["fast"]["pid"], flush=True)
signal.pause()
"""


@pytest.mark.parametrize("state", ["saved", "lost"])
def test_a_killed_scheduler_leaves_one_collector_for_its_replacement(run, state):
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            SCHEDULER,
            str(run.root),
            json.dumps(run.command()),
            state,
        ],
        stdout=subprocess.PIPE,
        text=True,
    ) as killed:
        runner = int(killed.stdout.readline())
        run.groups.append(runner)
        collector = run.collector_pid()
        killed.kill()
    replacement = scheduling.Scheduler(run.root, maintenance=False)
    replacement.reap(utc_now())
    assert ("fast" in replacement.state["active"]) == (state == "saved")
    os.kill(collector, 0)
    os.kill(runner, 0)
    run.assert_locked()
    assert run.start().wait(LIMIT) == 75


def test_a_killed_market_intelligence_job_keeps_its_lock_until_the_command_ends(run):
    job = subprocess.Popen(
        [sys.executable, "-m", jobrun.__name__, "job", "600", "--", *run.collector],
        cwd=CHECKOUT,
        env={k: v for k, v in os.environ.items() if k != "MARKET_INTELLIGENCE_DB"},
    )
    collector = run.collector_pid()
    job.kill()
    job.wait()
    assert run.channel.line() == "term"
    lock = run.root / "data/market_intelligence/run/job.lock"
    with lock.open("a") as handle:
        with pytest.raises(BlockingIOError):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.killpg(collector, signal.SIGKILL)
        fcntl.flock(handle, fcntl.LOCK_EX)


MAINTENANCE = """
import json, sys
from scripts.maintenance import daily
daily.STEPS = [("step", json.loads(sys.argv[1]))]
raise SystemExit(daily.main())
"""


def test_killed_maintenance_keeps_its_lock_until_its_step_ends(run):
    command = [sys.executable, "-c", MAINTENANCE, json.dumps(run.collector[1:])]
    job = subprocess.Popen(command)
    collector = run.collector_pid()
    job.kill()
    job.wait()
    assert run.channel.line() == "term"
    assert subprocess.run(command, timeout=LIMIT).returncode == 75
    os.killpg(collector, signal.SIGKILL)
    run.channel.wait_closed()


def test_only_owned_processes_hold_a_lease(tmp_path):
    """An ordinary subprocess, such as a browser left open, must not keep the lock after the run."""
    path = tmp_path / "lease.lock"
    check = "import os, sys; print(len(os.listdir('/dev/fd')))"
    options = dict(stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def descriptors(start):
        return int(start([sys.executable, "-S", "-c", check], **options))

    def owned(command, **options):
        with process_group.owned_process(
            command, stdout=subprocess.PIPE, **options
        ) as process:
            return process.communicate()[0]

    ordinary, own = descriptors(subprocess.check_output), descriptors(owned)
    with try_lock(path, lease=True) as acquired:
        assert acquired
        assert descriptors(subprocess.check_output) == ordinary
        assert descriptors(owned) == own + 1
    with try_lock(path, blocking=False) as acquired:
        assert acquired


def test_an_owned_command_keeps_its_exit_status_and_start_errors(tmp_path):
    def outcome(*command):
        return process_group.run_job_process(
            command, cwd=tmp_path, timeout=LIMIT, env=os.environ.copy()
        )

    assert outcome("/bin/sh", "-c", "exit 76") == (76, False, "")
    assert outcome("/bin/sh", "-c", "kill -PIPE $$").code == -signal.SIGPIPE
    missing = outcome(str(tmp_path / "missing"))
    assert missing.code == 1 and "No such file" in missing.launch_error


def test_a_finished_command_leaves_nothing_running_in_its_group(run):
    step = "import subprocess, sys; subprocess.Popen(sys.argv[1:]); sys.stdin.read(1)"
    with process_group.owned_process(
        [sys.executable, "-c", step, *run.collector], stdin=subprocess.PIPE
    ) as process:
        run.collector_pid()
        process.communicate(b"x")
        assert process.returncode == 0
    run.channel.wait_closed()
