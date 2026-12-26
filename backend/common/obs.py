"""Structured, persistent operational logs: one JSON object per line, safe for many processes at once.

    from lib import obs
    obs.event('sync.step.end', source='eia', rows_inserted=120, duration_ms=8400)
    with obs.context(dataset='clean.eia.weekly'):          # fields added to every event of this thread
        ...
    obs.error('sync.step.failed', exc, source='eia')        # full exception with stack trace

Where: ``SR_LOG_DIR`` (default ``<checkout>/logs/structured``, on the internal SSD; never the external database
disk). Files are ``<stream>-YYYYMMDD.jsonl`` (UTC day) and every event is appended with a single ``write`` on an
``O_APPEND`` descriptor, so concurrent processes never interleave lines and no rotation step can race: a new day
starts a new file, and ``prune()`` (run by the scheduler) deletes files older than ``SR_LOG_RETENTION_DAYS``
(default 30) and, oldest first, beyond ``SR_LOG_MAX_MB`` in total (default 2048).

Streams: ``events`` (sync runs, steps, errors), ``http`` (requests: duration, size, status, retries, rate limits),
``storage`` (lock waits, transactions, checkpoints, slow queries, periodic per-process summaries) and ``system``
(periodic disk I/O, memory, swap, disk space, database sizes, coverage and schedule samples).

Every event carries ``ts`` (UTC ISO), ``kind``, ``level``, ``pid`` and the run context the scheduler passes to its
child processes (``SR_RUN_ID``, ``SR_TIER``, ``SR_STEP``) or that the code set with ``context()``. Values are
redacted: query-string credentials, ``Authorization`` headers and the values of environment variables whose name
contains KEY, TOKEN, SECRET or PASSWORD never reach a log file. Logging never raises into the caller.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import time
import traceback
from backend.common.paths import ROOT
from backend.common.redaction import redact_sensitive_text


STREAMS = ("events", "http", "storage", "system")
MAX_FIELD_CHARS = (
    4000  # one oversized value (a payload, a huge error) must not bloat the log
)
MAX_TRACE_CHARS = 16000

_local = threading.local()
_fds = {}  # (pid, path) -> fd
_fds_lock = threading.Lock()


def log_dir():
    return Path(
        os.environ.get("SR_LOG_DIR", "").strip() or ROOT / "logs" / "structured"
    ).expanduser()


def redact(text):
    return redact_sensitive_text(text, include_environment=True)


def _clean(value, depth=0):
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return (
            round(value, 3) if value == value and abs(value) != float("inf") else None
        )
    if isinstance(value, dict) and depth < 4:
        return {str(k): _clean(v, depth + 1) for k, v in list(value.items())[:200]}
    if isinstance(value, (list, tuple, set)) and depth < 4:
        return [_clean(v, depth + 1) for v in list(value)[:200]]
    if isinstance(value, datetime):
        return value.isoformat()
    text = redact(value)
    return (
        text
        if len(text) <= MAX_FIELD_CHARS
        else text[:MAX_FIELD_CHARS] + f"…[{len(text)} chars]"
    )


def run_context():
    """Context inherited from the scheduler/runner (environment) plus this thread's ``context()`` fields."""
    out = {}
    for env, key in (("SR_RUN_ID", "run_id"), ("SR_TIER", "tier"), ("SR_STEP", "step")):
        value = os.environ.get(env)
        if value:
            out[key] = value
    for frame in getattr(_local, "stack", ()):
        out.update(frame)
    return out


@contextmanager
def context(**fields):
    stack = getattr(_local, "stack", None)
    if stack is None:
        stack = _local.stack = []
    stack.append({k: v for k, v in fields.items() if v is not None})
    try:
        yield
    finally:
        stack.pop()


def _write_line(stream, now, line):
    path = log_dir() / f"{stream}-{now:%Y%m%d}.jsonl"
    key = (os.getpid(), str(path))
    with _fds_lock:
        fd = _fds.get(key)
        if fd is None:
            for old in [
                k
                for k in _fds
                if k[0] != os.getpid() or Path(k[1]).name.startswith(f"{stream}-")
            ]:
                try:
                    if old[0] == os.getpid():
                        os.close(_fds[old])
                except OSError:
                    pass
                _fds.pop(old, None)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = _fds[key] = os.open(
                path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644
            )
        os.write(fd, line)


def event(kind, stream="events", level="info", **fields):
    """Append one event. Returns the record (for tests); never raises."""
    try:
        now = datetime.now(timezone.utc)
        record = {
            "ts": now.isoformat(timespec="milliseconds"),
            "kind": kind,
            "level": level,
            "pid": os.getpid(),
        }
        record.update(run_context())
        record.update({k: _clean(v) for k, v in fields.items() if v is not None})
        line = (json.dumps(record, default=str, separators=(",", ":")) + "\n").encode(
            "utf-8", "replace"
        )
        if os.environ.get("SR_LOG_DISABLE") != "1":
            _write_line(stream if stream in STREAMS else "events", now, line)
        return record
    except Exception:
        return None


def error(kind, exc=None, stream="events", **fields):
    """An error event with the exception type, message and (bounded) stack trace."""
    if exc is not None:
        trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        fields.update(
            error_type=type(exc).__name__,
            error=str(exc),
            traceback=redact(trace)[-MAX_TRACE_CHARS:],
        )
    return event(kind, stream=stream, level="error", **fields)


class Timer:
    """``with obs.Timer() as t: ...; t.ms`` — wall-clock milliseconds."""

    def __enter__(self):
        self.started = time.perf_counter()
        self.ms = None
        return self

    def __exit__(self, *exc):
        self.ms = (time.perf_counter() - self.started) * 1000
        return False


def max_rss_mb():
    """Peak resident memory of this process in MB (ru_maxrss: bytes on macOS, KiB on Linux)."""
    try:
        import resource
        import sys

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(rss / 2**20 if sys.platform == "darwin" else rss / 2**10, 1)
    except Exception:
        return None


def prune(retention_days=None, max_mb=None, now=None):
    """Delete log files older than the retention, then the oldest beyond the size cap. Returns files removed."""
    retention_days = float(
        retention_days or os.environ.get("SR_LOG_RETENTION_DAYS") or 30
    )
    max_bytes = float(max_mb or os.environ.get("SR_LOG_MAX_MB") or 2048) * 2**20
    now = now or time.time()
    directory = log_dir()
    if not directory.is_dir():
        return 0
    files = sorted(
        (p for p in directory.glob("*.jsonl") if p.is_file()),
        key=lambda p: p.stat().st_mtime,
    )
    removed = 0
    keep = []
    for p in files:
        if now - p.stat().st_mtime > retention_days * 86400:
            p.unlink(missing_ok=True)
            removed += 1
        else:
            keep.append(p)
    total = sum(p.stat().st_size for p in keep)
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    for p in keep:
        if total <= max_bytes:
            break
        if today in p.name:  # never delete the files being written today
            continue
        total -= p.stat().st_size
        p.unlink(missing_ok=True)
        removed += 1
    return removed
