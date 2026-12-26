"""Run subprocesses that end with their starter and share its lock leases."""

from contextlib import contextmanager
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from typing import NamedTuple

from backend.common.redaction import redact_sensitive_text
from backend.common.testguard import check_command


WATCHED_EXEC = Path(__file__).with_name("watched_exec.py")
TREE_EXIT_SECONDS = 30


def subprocess_run_is_mocked():
    # The first import can itself happen inside a test's subprocess.run patch.
    return getattr(subprocess.run, "__module__", None) != "subprocess"


def _terminate_process_group(proc: subprocess.Popen, grace: float = 5.0) -> None:
    """Terminate a child started with start_new_session=True and all of its descendants."""
    if proc.returncode is not None:
        return
    if os.name == "nt":
        proc.terminate()
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    # Keep the unreaped leader's PID reserved until the last group signal.
    # A descendant may ignore SIGTERM even if the group leader has exited.
    try:
        time.sleep(grace)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS can return EPERM for a group containing only zombies.
            # Popen checks the direct child's status before trying to kill it.
            proc.kill()
        proc.wait()


def lease_descriptors():
    """Inheritable descriptors: the locks taken with ``lease=True`` here or by the job that started this process.

    Python opens every other file non-inheritable, and ordinary subprocess calls close these, so a lease reaches
    only the processes started with ``owned_process``."""
    leases = []
    for name in os.listdir("/dev/fd"):
        try:
            if int(name) > 2 and os.get_inheritable(int(name)):
                leases.append(int(name))
        except OSError:  # the descriptor of the listing itself
            pass
    return leases


def _end_process_tree(channel, command):
    """Kill what the finished command left in its group, then wait until nested groups have ended too."""
    failure = b""
    try:
        channel.sendall(b"x")
    except OSError:
        pass  # the watcher is gone
    channel.settimeout(TREE_EXIT_SECONDS)
    try:
        while data := channel.recv(16):
            failure += data
    except TimeoutError:
        print(
            f"Processes started by {command[0]} are still running and keep their locks",
            file=sys.stderr,
            flush=True,
        )
    except ConnectionResetError:
        pass  # closed without reading our byte
    if failure:
        code = int(failure)
        raise OSError(code, os.strerror(code), command[0])


@contextmanager
def owned_process(command, *, termination_grace=5.0, **options):
    """Start ``command`` in its own session; it and its descendants end with this block or with this process.

    The processes hold this process's leases as well (``lease_descriptors``). If this process dies, the group gets
    SIGTERM, then SIGKILL after the grace period, and the kernel frees the locks when the last holder has exited.
    One socket serves both directions: the group sees its end of file when this process dies, and this process sees
    end of file when every descendant that inherited it has exited."""
    ours, theirs = socket.socketpair()
    with ours:
        with theirs:
            descriptor = theirs.fileno()
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    str(WATCHED_EXEC),
                    str(descriptor),
                    str(termination_grace),
                    *command,
                ],
                pass_fds=(descriptor, *lease_descriptors()),
                start_new_session=True,
                **options,
            )
        try:
            yield proc
        except BaseException:
            _terminate_process_group(proc, grace=termination_grace)
            raise
        finally:
            _end_process_tree(ours, command)


def run_process_group(
    command: list[str],
    *,
    cwd: Path,
    timeout: int,
    env: dict[str, str],
    stdout=None,
    stderr=None,
    termination_grace: float = 5.0,
) -> int:
    """Run ``command`` in its own process group so timeout kills grandchildren too."""
    if subprocess_run_is_mocked():
        return subprocess.run(
            command, cwd=cwd, timeout=timeout, env=env, stdout=stdout, stderr=stderr
        ).returncode
    with owned_process(
        command,
        termination_grace=termination_grace,
        cwd=cwd,
        env=env,
        stdout=stdout,
        stderr=stderr,
    ) as proc:
        return proc.wait(timeout=timeout)


class JobInterrupted(SystemExit):
    """Signal-driven cancellation that unwinds active process groups."""

    def __init__(self, signum):
        self.signum = signum
        super().__init__(128 + signum)


def exit_on_term(signum, _frame):
    # A repeated SIGTERM must not interrupt process-group cleanup.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise JobInterrupted(signum)


class ProcessOutcome(NamedTuple):
    code: int
    timed_out: bool = False
    launch_error: str = ""


def run_job_process(
    command, *, cwd, timeout, env, stdout=None, stderr=None, termination_grace=5.0
):
    """Translate process startup and timeout errors into collector exit codes."""
    check_command(command)
    try:
        return ProcessOutcome(
            run_process_group(
                command,
                cwd=cwd,
                timeout=timeout,
                env=env,
                stdout=stdout,
                stderr=stderr,
                termination_grace=termination_grace,
            )
        )
    except subprocess.TimeoutExpired:
        return ProcessOutcome(124, timed_out=True)
    except OSError as error:
        return ProcessOutcome(
            1, launch_error="Could not start: " + redact_sensitive_text(error)
        )
