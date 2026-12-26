"""Cross-process coordination with flock(2): per-database reader/writer locks and machine-wide connection slots.

DuckDB lets exactly one process open a database file read-write, and while it is open no other process can open
the file at all, not even read-only ("Could not set lock on file"). DuckDB therefore does not coordinate
processes; this module does, per database file, so unrelated databases never wait for each other:

* ``DatabaseLock.shared()`` — readers. Many at once; they wait while a writer is active or queued.
* ``DatabaseLock.exclusive(priority)`` — one writer. ``urgent`` writers (time-sensitive observations: options
  snapshots, quotes) announce themselves before queueing; ``bulk`` writers (recoverable backfills) check for such
  announcements before every bounded transaction and let them go first. ``background`` also lets readers
  pass while waiting for the database. ``normal`` is everything else.
* ``Slots`` — N machine-wide tokens bound concurrent DuckDB work across processes and database files.
  Heavy work always requires a heavy token. Nested work cannot wait for another token. If light tokens
  are occupied, a thread already holding a token may admit at most one extra light connection.

Locks are kernel flock locks on files in the (local SSD) lock directory: a crashed process releases everything it held,
so there is no stale-lock recovery to get wrong. A database lock covers only work inside the process that holds it. A
job that starts others takes its lock as a lease (common/file_lock.py), which they hold as well. flock locks belong to
an open file description, so two threads of one process using separate descriptors also exclude each other.

Writer preference: a writer holds ``<db>.gate`` exclusively while it waits for ``<db>.rw``; readers pass through
the gate (shared) before taking ``<db>.rw`` shared, so a queued writer is not starved by a stream of readers.
"""

from contextlib import contextmanager
import errno
import fcntl
import os
from pathlib import Path
import time

PRIORITIES = ("urgent", "normal", "bulk", "background")


class LockTimeout(TimeoutError):
    """A database lock or connection slot was not obtained in time (the database is busy, not broken)."""


class _Held:
    __slots__ = ("fd", "path", "lease")

    def __init__(self, fd, path, lease):
        self.fd, self.path, self.lease = fd, path, lease

    def release(self):
        if self.fd is not None:
            try:
                if not self.lease:
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
            finally:
                os.close(self.fd)
                self.fd = None


def _open(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o644)


def try_flock(path, exclusive, *, lease=False):
    """Take the lock without waiting; returns a held lock or None. ``lease``: see common/file_lock.try_lock."""
    fd = _open(path)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
            return None
        raise
    os.set_inheritable(fd, lease)
    return _Held(fd, path, lease)


def flock(path, exclusive, timeout, what=None):
    """Take the lock, polling with backoff until ``timeout`` seconds; raises LockTimeout."""
    deadline = time.monotonic() + max(0.0, timeout)
    delay = 0.002
    while True:
        held = try_flock(path, exclusive)
        if held is not None:
            return held
        if time.monotonic() >= deadline:
            raise LockTimeout(
                f"timed out after {timeout:.1f}s waiting for {what or path}"
            )
        time.sleep(delay)
        delay = min(delay * 2, 0.05)


class DatabaseLock:
    def __init__(self, lock_dir, name):
        base = Path(lock_dir)
        self.name = name
        self.rw = base / f"{name}.rw.lock"
        self.gate = base / f"{name}.gate.lock"
        self.urgent = base / f"{name}.urgent.lock"
        self.waiting = base / f"{name}.wait.lock"
        self.background = base / f"{name}.background.lock"

    @contextmanager
    def _waiting(self):
        """Announce a waiter (shared lock on <db>.wait) so a process holding an idle lease releases it."""
        held = try_flock(self.waiting, False)
        try:
            yield
        finally:
            if held is not None:
                held.release()

    def others_waiting(self):
        """True while another process (or thread with its own descriptor) waits for this database.
        Never creates the file or its directory: a waiter creates it, so a missing file means nobody waits (and the
        background monitor never recreates a lock directory that is being removed)."""
        return self._busy(self.waiting, fcntl.LOCK_EX)

    def writer_queued(self):
        """True while a writer is queued: it holds <db>.gate.lock exclusively from joining the queue until it has
        the write lock. Readers take the gate shared only for an instant and never block this shared probe, so a read
        view (shared with other readers) yields to writers only. Never creates the file."""
        return self._busy(self.gate, fcntl.LOCK_SH)

    def background_waiting(self):
        """A background writer is waiting for readers to release their views."""
        return self._busy(self.background, fcntl.LOCK_EX)

    def _busy(self, path, mode):
        try:
            fd = os.open(path, os.O_RDWR)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return True
            raise
        finally:
            os.close(fd)
        return False

    @contextmanager
    def shared(self, timeout):
        deadline = time.monotonic() + timeout
        with self._waiting():
            gate = flock(self.gate, False, timeout, f"{self.name} (a writer is queued)")
            try:
                rw = flock(
                    self.rw,
                    False,
                    max(0.0, deadline - time.monotonic()),
                    f"{self.name} read lock",
                )
            finally:
                gate.release()
        try:
            yield
        finally:
            rw.release()

    @contextmanager
    def exclusive(self, timeout, priority="normal"):
        if priority not in PRIORITIES:
            raise ValueError(f"priority must be one of {PRIORITIES}")
        if priority == "background":
            with self._background_exclusive(timeout):
                yield
            return
        deadline = time.monotonic() + timeout
        announce = None
        if priority == "urgent":
            announce = flock(self.urgent, False, timeout, f"{self.name} urgent queue")
        elif priority == "bulk":
            self.wait_for_urgent(timeout)
        try:
            with self._waiting():
                gate = flock(
                    self.gate,
                    True,
                    max(0.0, deadline - time.monotonic()),
                    f"{self.name} writer queue",
                )
                try:
                    rw = flock(
                        self.rw,
                        True,
                        max(0.0, deadline - time.monotonic()),
                        f"{self.name} write lock",
                    )
                finally:
                    gate.release()
        finally:
            if announce is not None:
                announce.release()  # once we hold rw, bulk writers may queue again behind us
        try:
            yield
        finally:
            rw.release()

    @contextmanager
    def _background_exclusive(self, timeout):
        """Keep reader queueing brief while waking idle read views."""
        deadline = time.monotonic() + timeout
        delay = 0.002
        next_nudge = 0.0
        announce = flock(self.background, False, timeout)
        try:
            with self._waiting():
                while True:
                    if not self.urgent_waiting():
                        gate = try_flock(self.gate, True)
                        if gate is not None:
                            try:
                                # Older reader processes retire idle views only
                                # when their 50 ms monitor sees a queued writer.
                                # Advertise briefly, even if a live read holds rw.
                                now = time.monotonic()
                                turn = 0.0
                                if now >= next_nudge:
                                    turn = min(0.075, max(0, deadline - now))
                                    next_nudge = now + 1.0
                                rw = flock(self.rw, True, turn)
                            except LockTimeout:
                                pass
                            else:
                                break
                            finally:
                                gate.release()
                    if time.monotonic() >= deadline:
                        raise LockTimeout(
                            f"timed out after {timeout:.1f}s waiting for {self.name} write lock"
                        )
                    time.sleep(delay)
                    delay = min(delay * 2, 0.05)
        finally:
            announce.release()
        try:
            yield
        finally:
            rw.release()

    def urgent_waiting(self):
        """True while an urgent writer is queued for (or announcing on) this database."""
        probe = try_flock(self.urgent, True)
        if probe is None:
            return True
        probe.release()
        return False

    def wait_for_urgent(self, timeout):
        """Block until no urgent writer is queued (bulk writers call this before every transaction)."""
        flock(
            self.urgent, True, timeout, f"{self.name} urgent writers to finish"
        ).release()

    def writer_active(self):
        probe = try_flock(self.rw, False)
        if probe is None:
            return True
        probe.release()
        return False


class Slots:
    """N interchangeable machine-wide tokens backed by N lock files."""

    def __init__(self, lock_dir, kind, count, *, lease=False):
        self.kind = kind
        self.lease = lease
        self.paths = [
            Path(lock_dir) / f"slot.{kind}.{i}.lock" for i in range(max(1, int(count)))
        ]

    @contextmanager
    def acquire(self, timeout, reserve=None):
        """One slot; with ``reserve`` (another Slots), its slots may be used too once all of ours are busy (urgent
        writers get a reserved slot that ordinary and bulk work can never occupy)."""
        deadline = time.monotonic() + timeout
        delay = 0.002
        start = os.getpid() % len(self.paths)  # spread processes over slots
        order = [
            self.paths[(start + i) % len(self.paths)] for i in range(len(self.paths))
        ]
        if reserve is not None:
            order += reserve.paths
        while True:
            for path in order:
                held = try_flock(path, True, lease=self.lease)
                if held is not None:
                    try:
                        yield
                    finally:
                        held.release()
                    return
            if time.monotonic() >= deadline:
                raise LockTimeout(
                    f"timed out after {timeout:.1f}s waiting for a free {self.kind} connection slot "
                    f"({len(self.paths)} configured)"
                )
            time.sleep(delay)
            delay = min(delay * 2, 0.05)

    def in_use(self):
        busy = 0
        for path in self.paths:
            held = try_flock(path, True)
            if held is None:
                busy += 1
            else:
                held.release()
        return busy
