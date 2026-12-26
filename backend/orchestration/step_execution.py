"""Run one step's command and describe its outcome."""

from collections import deque
from dataclasses import dataclass
import os
import re
import signal
import sys
import threading

from backend.collectors.monitoring.provider_state import SKIP_CODES
from backend.common.file_lock import LOCK_BUSY
from backend.common.paths import CHECKOUT
from backend.common.process_group import run_job_process
from backend.common.redaction import redact_sensitive_text as redact


@dataclass
class StepRecord:
    step: str
    tier: str
    status: str  # ok | failed | timeout | skipped
    started_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float = 0.0
    exit: int | None = None
    rows: dict | None = None
    reason: str = ""
    # energy/sync.py only: {source: [result, detail]} for the sources with complete evidence.
    outcomes: dict | None = None
    pid: int | None = None  # the run that recorded the step


def human(seconds):
    seconds = int(round(seconds or 0))
    hours, rest = divmod(seconds, 3600)
    return (
        f"{hours}h{rest // 60:02d}m{rest % 60:02d}s"
        if hours
        else f"{rest // 60}m{rest % 60:02d}s"
    )


def children_max_rss_mb():
    """Peak RSS of the largest child process so far (ru_maxrss: bytes on macOS, KiB on Linux)."""
    try:
        import resource

        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        return round(rss / 2**20 if sys.platform == "darwin" else rss / 2**10, 1)
    except Exception:
        return None


_EXCEPTION_LINE = re.compile(
    r"^([A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt|Expired)|Traceback)\b"
)


def failure_reason(lines, code):
    """The most useful line of a failed step's output, never a secret."""
    text = [line.strip() for line in lines if line.strip()]
    pick = next(
        (
            line
            for line in reversed(text)
            if _EXCEPTION_LINE.match(line)
            and line != "Traceback (most recent call last):"
        ),
        None,
    )
    pick = pick or next(
        (
            line
            for line in reversed(text)
            if re.search(
                r"error|fail|denied|refus|timed out|HTTP [45]\d\d|^collection deferred",
                line,
                re.I,
            )
        ),
        None,
    )
    pick = pick or (text[-1] if text else "")
    detail = f"exit {code}" + (f": {pick}" if pick else "")
    return redact(detail)[:400]


def execute(
    command: list[str], timeout: int, env: dict[str, str]
) -> tuple[int, bool, list[str]]:
    """Run a step in its own process group with live streamed output and retained tail."""
    tail = deque(maxlen=60)
    reader, writer = os.pipe()

    def pump():
        with os.fdopen(reader, "rb") as stream:
            for raw in iter(stream.readline, b""):
                line = raw.decode("utf-8", "replace")
                tail.append(line)
                sys.stdout.write(line)
                sys.stdout.flush()

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    try:
        outcome = run_job_process(
            command,
            cwd=CHECKOUT,
            timeout=timeout,
            env=env,
            stdout=writer,
            stderr=writer,
        )
        if outcome.launch_error:
            tail.append(outcome.launch_error)
    finally:
        os.close(writer)
        thread.join(timeout=5)
    return outcome.code, outcome.timed_out, list(tail)


def step_outcome(
    code,
    timed_out,
    tail,
    timeout,
    script,
    kind,
    pending_codes,
    *,
    disabled,
    interrupted,
):
    if interrupted:
        return "failed", "cancelled by " + signal.Signals(code - 128).name
    if disabled or (code in SKIP_CODES and kind == "fast_collect"):
        return "skipped", SKIP_CODES[code].replace("_", " ")
    if timed_out:
        return "timeout", f"timed out after {human(timeout)}"
    if code == LOCK_BUSY and script == "sync_options.py":
        return "skipped", "another options sync of this symbol is running"
    if code in pending_codes:
        # Prerequisites not collected yet (first synchronization): waiting, not a failure.
        return (
            "skipped",
            redact(
                "pending: "
                + next((l.strip() for l in reversed(tail) if l.strip()), f"exit {code}")
            )[:400],
        )
    if code:
        return "failed", failure_reason(tail, code)
    return "ok", ""
