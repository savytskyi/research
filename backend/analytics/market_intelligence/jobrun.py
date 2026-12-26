"""Run one Market Intelligence job with a lock, a time limit and its own log (deploy/launchd/com.savytskyi-research.mi-*).

    python -m backend.analytics.market_intelligence.jobrun <name> <timeout seconds> -- <command> [args...]

- Lock: ``data/market_intelligence/run/<name>.lock`` (flock). A run that finds it held logs "skipped" and exits 75,
  so a manual run and a launchd run never overlap. The command holds the lock too. If this process dies, the command
  is stopped the same way as at the time limit, and the kernel then drops the lock.
- Time limit: the command runs in its own process group; after ``timeout`` seconds the group gets SIGTERM, then
  SIGKILL 20 s later. SQLite rolls back the unfinished transaction.
- Log: ``logs/market_intelligence/<name>.log`` (command output plus a start/finish line), rotated to ``.1`` above 5 MB.

Nothing here touches the collection scheduler, its lock or its state.
"""

from datetime import datetime, timezone
import fcntl
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from backend.common.paths import CHECKOUT, ROOT
from backend.common.process_group import owned_process

LOG_LIMIT = 5 * 1024 * 1024
KILL_GRACE = 20


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if (
        len(argv) < 4
        or argv[2] != "--"
        or not argv[0].replace("-", "").isalnum()
        or not argv[1].isdigit()
    ):
        print(
            "usage: python -m backend.analytics.market_intelligence.jobrun <name> <timeout seconds> -- <command> [args...]",
            file=sys.stderr,
        )
        return 64
    name, timeout, command = argv[0], int(argv[1]), argv[3:]

    log_path = ROOT / "logs" / "market_intelligence" / f"{name}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log_path.exists() and log_path.stat().st_size > LOG_LIMIT:
        log_path.replace(log_path.with_name(log_path.name + ".1"))
    log = open(log_path, "a", buffering=1)

    lock_path = (
        Path(
            os.environ.get("MARKET_INTELLIGENCE_DB")
            or ROOT / "data/market_intelligence/x"
        ).parent
        / "run"
        / f"{name}.lock"
    )
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(lock_path, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.write(f"{_now()} [{name}] skipped: previous run still holds {lock_path}\n")
        return 75
    os.set_inheritable(lock.fileno(), True)  # a lease (process_group.py)
    lock.write(f"{os.getpid()}\n")
    lock.flush()

    started = time.monotonic()
    log.write(f"{_now()} [{name}] start (timeout {timeout} s): {' '.join(command)}\n")
    with owned_process(
        command,
        cwd=CHECKOUT,
        stdout=log,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        termination_grace=KILL_GRACE,
    ) as proc:

        def _forward(signum, _frame):
            try:
                os.killpg(proc.pid, signum)
            except ProcessLookupError:
                pass

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, _forward)

        status = "ok"
        try:
            code = proc.wait(timeout=timeout)
            if code != 0:
                status = f"failed (exit {code})"
        except subprocess.TimeoutExpired:
            status = "timed out"
            _forward(signal.SIGTERM, None)
            try:
                proc.wait(timeout=KILL_GRACE)
            except subprocess.TimeoutExpired:
                _forward(signal.SIGKILL, None)
                proc.wait()
            code = 124
    log.write(
        f"{_now()} [{name}] finish: {status} after {time.monotonic() - started:.0f} s\n"
    )
    return code


if __name__ == "__main__":
    sys.exit(main())
