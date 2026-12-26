"""Persistent request quotas and resumable cursors shared by API collectors.

state/sync_state.json keeps, per source, its quota counters, a cooldown, the
resume cursor and the outcome of the last run. A collector that reaches a quota
saves its cursor and stops; it never waits for a long reset, so sync_all.py goes
on with the next source and the next run resumes from the cursor.

Counters reset by themselves: calendar windows ('day', 'month', UTC) when the
date changes, fixed windows (seconds) once their start is older than the window.
Each collector's own committed manifest/snapshot stays the record of completed
work; the cursor here says where the next run starts and is logged.

Every write replaces state/sync_state.json atomically and then its copy
state/sync_state.json.bak. A corrupt primary is recovered from the copy (logged
loudly); if both are unusable SyncStateCorrupt is raised instead of starting from
empty counters and cursors. Only a first run, with neither file present, starts empty.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time

STATE_FILE = "state/sync_state.json"
# A Retry-After (or window reset) at most this long is waited out; anything longer
# stops only this source until the next run.
SHORT_WAIT_SECONDS = 5

# PARTIAL_QUOTA: the provider's quota/rate limit stopped the run.
# PARTIAL_BUDGET: our own configured per-run safety cap stopped it.
COMPLETE, PARTIAL_QUOTA, PARTIAL_BUDGET, ERROR = (
    "COMPLETE",
    "PARTIAL_QUOTA",
    "PARTIAL_BUDGET",
    "ERROR",
)


@dataclass(frozen=True)
class Limit:
    name: str  # what is counted: requests, processing_units, transactions
    window: str | int  # 'day' | 'month' (UTC calendar) or a fixed window in seconds
    allowance: float  # the provider's published limit
    target: float | None = None  # local stop point; default 90% of the allowance

    @property
    def stop_at(self):
        return self.allowance * 0.9 if self.target is None else self.target

    @property
    def key(self):
        return f"{self.name}/{self.window}" + (
            "s" if isinstance(self.window, int) else ""
        )

    def describe(self):
        return {"day": "today (UTC)", "month": "this month (UTC)"}.get(
            self.window, f"per {self.window}s window"
        )


class QuotaExhausted(Exception):
    """Normal resumable stop of one source; never a failure of the synchronization."""


class SyncStateCorrupt(RuntimeError):
    """state/sync_state.json and its backup are both unusable; quota/checkpoint collectors must not run."""


def backup_path(path):
    path = Path(path)
    return path.with_name(path.name + ".bak")


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _state_problem(state):
    """Why ``state`` is not a usable sync state, or None."""
    if not isinstance(state, dict):
        return "not a JSON object"
    if not isinstance(state.get("schema_version", 1), int):
        return "schema_version is not an integer"
    sources = state.get("sources", {})
    if not isinstance(sources, dict):
        return "'sources' is not an object"
    for name, entry in sources.items():
        if not isinstance(entry, dict):
            return f"source {name!r} is not an object"
        for field in ("blocked_until", "last_request_at"):
            if field in entry and not _number(entry[field]):
                return f"{name}.{field} is not a number"
        counters = entry.get("quota", {})
        if not isinstance(counters, dict):
            return f"{name}.quota is not an object"
        for key, counter in counters.items():
            if (
                not isinstance(counter, dict)
                or not _number(counter.get("used"))
                or ("window_start" in counter and not _number(counter["window_start"]))
            ):
                return f"{name}.quota[{key!r}] is malformed"
        for field in ("cursor", "last_run"):
            if entry.get(field) is not None and not isinstance(entry[field], dict):
                return f"{name}.{field} is not an object"
    return None


def _durable_write(state, path):
    """Atomic replace whose data reaches the disk before the rename (a power loss leaves old or new)."""
    from backend.common import testguard as _testguard

    _testguard.check_write_path(path)
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def load_state(path):
    """(state, recovered_from_backup) for the sync state at ``path``.

    Neither file present -> empty state (first run). A corrupt or missing primary
    falls back to the backup; if that is unusable too, SyncStateCorrupt is raised.
    """
    path, backup = Path(path), backup_path(path)
    problems, present = [], False
    for candidate in (path, backup):
        try:
            text = candidate.read_text(encoding="utf-8")
        except FileNotFoundError:
            problems.append(f"{candidate}: missing")
            continue
        except OSError as exc:
            present = True
            problems.append(f"{candidate}: unreadable ({exc})")
            continue
        present = True
        try:
            state = json.loads(text)
        except ValueError as exc:
            problems.append(f"{candidate}: invalid JSON ({exc})")
            continue
        problem = _state_problem(state)
        if problem:
            problems.append(f"{candidate}: {problem}")
            continue
        if candidate == backup:
            print(
                "!"
                * 78
                + f"\nWARNING: {path} is unusable ({problems[0].split(': ', 1)[1]}); "
                f"RECOVERED quota/checkpoint state from backup {backup}.\n"
                "Check why the primary was damaged.\n" + "!" * 78,
                file=sys.stderr,
                flush=True,
            )
        return state, candidate == backup
    if not present:
        return {}, False
    raise SyncStateCorrupt(
        "Quota/checkpoint state needs attention; refusing to start from empty counters and "
        "cursors (that could exceed provider quotas and restart historical downloads). "
        + "; ".join(problems)
        + f". Repair or restore {path} (or {backup}); delete both only to deliberately reset all sources."
    )


def retry_after(headers, now=None):
    """Seconds from a Retry-After header (delta seconds or HTTP date), else None."""
    from backend.common.http import retry_after_seconds

    value = (headers or {}).get("Retry-After") or (headers or {}).get("retry-after")
    return retry_after_seconds(value, default=None, now=now)


def replenished_in(text):
    """'Quota will be replenished in 13:47:21' (APIM style) -> seconds, else None."""
    match = re.search(r"replenished in (\d+):(\d{2}):(\d{2})", text or "")
    return int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]) if match else None


def status_code(response):
    """HTTP status of a response; test doubles without one count as 200."""
    code = getattr(response, "status_code", 200)
    return code if isinstance(code, int) else 200


def format_cursor(cursor):
    if not cursor:
        return "nothing pending"
    return " ".join(
        f"{k}={','.join(map(str, v)) if isinstance(v, (list, tuple)) else v}"
        for k, v in cursor.items()
    )


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec="seconds")


class Quota:
    """Quota counters, pacing and the resume cursor of one source.

    ``acquire`` reserves a request before it is sent (retries count too) and
    raises QuotaExhausted instead of waiting longer than SHORT_WAIT_SECONDS.
    """

    def __init__(
        self,
        root,
        source,
        limits=(),
        *,
        min_interval=0.0,
        label=None,
        clock=None,
        sleep=None,
    ):
        self.root, self.source, self.limits = Path(root), source, tuple(limits)
        self.min_interval, self.label = min_interval, label or source.upper()
        self.clock, self.sleep = clock or time.time, sleep or time.sleep
        self.path = self.root / STATE_FILE
        self.consumed = {}
        self.exhausted = None  # reason, once this run stopped on a quota

    # ----------------------------------------------------------------- storage
    @contextmanager
    def _locked(self):
        """The validated state under the lock; a recovery from backup is written back at once."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.with_suffix(".lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                state, recovered = load_state(self.path)
                if recovered:
                    _durable_write(state, self.path)
                yield state
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def _write(self, state):
        _durable_write(state, self.path)
        _durable_write(
            state, backup_path(self.path)
        )  # after the primary: a crash leaves one good copy

    @contextmanager
    def _entry(self):
        """Read-modify-write this source's entry under a lock; other sources are untouched."""
        with self._locked() as state:
            state.setdefault("schema_version", 1)
            entry = state.setdefault("sources", {}).setdefault(self.source, {})
            yield entry
            self._write(state)

    def snapshot(self):
        with self._locked() as state:
            return state.get("sources", {}).get(self.source, {})

    # ---------------------------------------------------------------- counters
    def _counter(self, entry, limit, now):
        counters = entry.setdefault("quota", {})
        counter = counters.get(limit.key) or {}
        if isinstance(limit.window, int):
            if now - counter.get("window_start", 0) >= limit.window:
                counter = {"window_start": now, "used": 0}
        else:
            stamp = datetime.fromtimestamp(now, timezone.utc)
            window = stamp.strftime("%Y-%m-%d" if limit.window == "day" else "%Y-%m")
            if counter.get("window") != window:
                counter = {"window": window, "used": 0}
        counter.update(allowance=limit.allowance, stop_at=limit.stop_at)
        counters[limit.key] = counter
        return counter

    def _reset_in(self, counter, limit, now):
        if isinstance(limit.window, int):
            return counter["window_start"] + limit.window - now
        return math.inf  # calendar windows are never waited for

    def acquire(self, **cost):
        """Reserve one request (and other costs, e.g. processing_units=1.5) or raise QuotaExhausted."""
        cost = cost or {limit.name: 1 for limit in self.limits} or {"requests": 1}
        cost.setdefault("requests", 1)
        paced = False
        for _ in range(4):
            wait, stop = 0.0, None
            with self._entry() as entry:
                now = self.clock()
                blocked = entry.get("blocked_until", 0)
                if blocked > now:
                    if blocked - now > SHORT_WAIT_SECONDS:
                        stop = f"provider cooldown until {_iso(blocked)}"
                    wait = blocked - now
                for limit in self.limits:
                    if wait or stop:
                        break
                    counter = self._counter(entry, limit, now)
                    if counter["used"] + cost.get(limit.name, 0) > limit.stop_at:
                        reset = self._reset_in(counter, limit, now)
                        if reset > SHORT_WAIT_SECONDS:
                            stop = (
                                f"{limit.name} {counter['used']:g}/{limit.allowance:g} {limit.describe()} "
                                f"(local stop at {limit.stop_at:g})"
                            )
                            break
                        wait = max(reset, 0.01)
                if stop:
                    # Written by leaving the block normally; raised below, after the state is saved.
                    entry["last_quota_stop"] = {"at": _iso(now), "reason": stop}
                    wait = 0.0
                if not wait and not stop and self.min_interval and not paced:
                    wait = max(
                        0.0, entry.get("last_request_at", 0) + self.min_interval - now
                    )
                    paced = bool(wait)
                if not wait and not stop:
                    for limit in self.limits:
                        self._counter(entry, limit, now)["used"] += cost.get(
                            limit.name, 0
                        )
                    entry["last_request_at"] = now
                    for name, value in cost.items():
                        self.consumed[name] = self.consumed.get(name, 0) + value
                    return
            if stop:
                self.exhausted = stop
                raise QuotaExhausted(stop)
            self.sleep(wait)  # short pacing only, outside the lock
        self.exhausted = f"{self.source}: short rate-limit wait did not clear"
        raise QuotaExhausted(self.exhausted)

    def record(self, **extra):
        """Add usage known only after the response (e.g. actual minus estimated processing units)."""
        with self._entry() as entry:
            now = self.clock()
            for limit in self.limits:
                if limit.name in extra:
                    self._counter(entry, limit, now)["used"] += extra[limit.name]
        for name, value in extra.items():
            self.consumed[name] = self.consumed.get(name, 0) + value

    def throttled(self, delay, reason="HTTP 429"):
        """Handle a rate-limit response: wait out a short delay, otherwise save a cooldown and stop."""
        if delay is not None and delay <= SHORT_WAIT_SECONDS:
            self.sleep(delay)
            return
        until = self.clock() + (delay if delay is not None else 3600)
        with self._entry() as entry:
            entry["blocked_until"] = max(entry.get("blocked_until", 0), until)
            self.exhausted = (
                f"{reason}; retry after {_iso(until)}"
                if delay is not None
                else f"{reason} without Retry-After"
            )
            entry["last_quota_stop"] = {
                "at": _iso(self.clock()),
                "reason": self.exhausted,
            }
        raise QuotaExhausted(self.exhausted)

    def exhaust(self, reason, name=None, delay=None):
        """The provider reported its quota as used up: fill the counter(s) so later runs in this window skip."""
        with self._entry() as entry:
            now = self.clock()
            for limit in self.limits:
                if name in (None, limit.name):
                    counter = self._counter(entry, limit, now)
                    counter["used"] = max(counter["used"], limit.allowance)
            if delay is not None:
                entry["blocked_until"] = max(entry.get("blocked_until", 0), now + delay)
            self.exhausted = reason
            entry["last_quota_stop"] = {"at": _iso(now), "reason": reason}
        raise QuotaExhausted(reason)

    def remaining(self):
        """{limit key: approximate units left before the local stop}."""
        entry, now = self.snapshot(), self.clock()
        result = {}
        for limit in self.limits:
            counter = (entry.get("quota") or {}).get(limit.key) or {}
            fresh = self._counter({"quota": {limit.key: dict(counter)}}, limit, now)
            result[limit.key] = max(0, limit.stop_at - fresh["used"])
        return result

    def is_new(self):
        return not self.snapshot()

    def used_today(self):
        """(UTC day, requests counted on this source's daily counter that day)."""
        day = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")
        counter = (self.snapshot().get("quota") or {}).get("requests/day") or {}
        return day, counter.get("used", 0) if counter.get("window") == day else 0

    def seed(self, name, window_key, used, blocked_until=0):
        """One-time migration of a legacy counter (e.g. state/comtrade_http.json)."""
        with self._entry() as entry:
            for limit in self.limits:
                if limit.name == name and limit.window in ("day", "month"):
                    entry.setdefault("quota", {})[limit.key] = {
                        "window": window_key,
                        "used": used,
                        "allowance": limit.allowance,
                        "stop_at": limit.stop_at,
                    }
            if blocked_until:
                entry["blocked_until"] = blocked_until

    # ------------------------------------------------------------------ cursor
    @property
    def cursor(self):
        return self.snapshot().get("cursor")

    def save_cursor(self, cursor, **progress):
        """Persist where the next run starts (the first unfinished item)."""
        with self._entry() as entry:
            entry["cursor"] = cursor
            entry["cursor_saved_at"] = _iso(self.clock())
            if progress:
                entry["progress"] = progress

    def begin(self):
        with self._entry() as entry:
            entry["last_run"] = {"started_at": _iso(self.clock()), "status": "RUNNING"}

    def finish(self, status, detail="", cursor=None, completed=None):
        """Record and print the run outcome: source, consumption, remaining quota, resume cursor, status."""
        remaining = self.remaining()
        used = (
            ", ".join(f"{value:g} {name}" for name, value in self.consumed.items())
            or "0 requests"
        )
        left = ", ".join(
            f"~{remaining[limit.key]:g} {limit.name} left {limit.describe()}"
            for limit in self.limits
        )
        with self._entry() as entry:
            if cursor is not None or status == COMPLETE:
                entry["cursor"] = cursor
                entry["cursor_saved_at"] = _iso(self.clock())
            run = entry.get("last_run") or {"started_at": _iso(self.clock())}
            run.update(
                finished_at=_iso(self.clock()),
                status=status,
                consumed=dict(self.consumed),
                remaining=remaining,
                detail=detail,
            )
            if completed is not None:
                run["completed"] = completed
            entry["last_run"] = run
            cursor = entry.get("cursor")
        parts = [f"{self.label}: {status}", f"{used} this run"]
        if left:
            parts.append(left)
        if status == PARTIAL_QUOTA:
            parts.append(f"stopped by provider quota: {self.exhausted or detail}")
            parts.append(f"resume next run from {format_cursor(cursor)}")
        elif status == PARTIAL_BUDGET:
            parts.append(f"stopped by local safety budget: {detail}")
            parts.append(f"resume next run from {format_cursor(cursor)}")
        elif detail:
            parts.append(detail)
        print("; ".join(parts), flush=True)


@contextmanager
def daily_budget(root, job, budget, provider):
    """A job's own allowance of ``budget`` requests per UTC day, shared by all of its runs (scheduled or manual).

    Yields the requests left today. Afterwards the job is charged what ``provider``'s daily counter grew by during
    the run; the caller must hold the provider's lock so that no other run adds to that counter meanwhile."""
    ledger = Quota(root, job, (Limit("requests", "day", budget, budget),))
    left = int(ledger.remaining()["requests/day"])
    day, before = provider.used_today()
    try:
        yield left
    finally:
        after_day, after = provider.used_today()
        spent = after - before if after_day == day else after
        if spent > 0:
            ledger.record(requests=spent)


class Journal:
    """Append-only JSON lines: completed items not yet committed to a generation.

    Each line is flushed and fsynced, so a crash loses at most the item in flight.
    """

    def __init__(self, path):
        self.path = Path(path)

    def append(self, item):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(item, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def read(self):
        items = []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return items
        for line in lines:
            try:
                items.append(json.loads(line))
            except ValueError:
                break  # torn final line from a crash; everything before it is complete
        return items

    def clear(self):
        self.path.unlink(missing_ok=True)


@contextmanager
def connection_slot(root, name, limit):
    """Hold one of ``limit`` concurrent connection slots (across processes) or raise QuotaExhausted."""
    directory = Path(root) / "state"
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(limit):
        handle = (directory / f"{name}_slot{index}.lock").open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            continue
        try:
            yield index
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
            handle.close()
        return
    raise QuotaExhausted(f"{name}: all {limit} connection slots are in use")
