"""Storage engine: owns every database of one application root and coordinates access to it.

Application code never opens a database file itself:

    st = storage.for_root(root)
    with st.write('options', priority='urgent') as con:      # one transaction, commits on success
        con.execute('INSERT ...')
    with st.read('options') as con:                          # consistent read-only view
        df = con.execute('SELECT ...').df()
    with st.analytics(['options', 'ibkr']) as con:           # cross-database query (ATTACH ... READ_ONLY)
        con.execute('SELECT ... FROM options.main.option_observations o JOIN ibkr.main.futures_quotes q ...')

Why the design looks like this (DuckDB 2.0.1, verified): a process that opens a DuckDB file read-write locks every
other process out of it, even read-only ones; several processes may open a file read-only together; inside one
process, any number of cursors of one connection read and write concurrently (MVCC). Opening a connection costs
~30 ms, a cursor on an open connection ~0.5 ms. Our jobs run as separate processes (scheduler tiers, the web
server's CLI calls, IBKR captures), so:

* **Write lease (per process, per database).** The first write opens the file read-write under the cross-process
  exclusive lock (``storage/locks.py``) and keeps that connection: later writes and reads of the same process use
  cursors of it (no reconnects, no lock traffic; reads run concurrently with writes through MVCC). The lease is
  released (connection closed, which checkpoints the WAL into the file) when the database has been idle for
  ``lease_idle_seconds`` or as soon as another process is waiting for it — never in the middle of a transaction.
  Write transactions of one process on one database are serialized by a mutex; they are bounded (see ingest).
* **Reads by other processes (portable default: ``SR_STORAGE_SNAPSHOTS=locked``).** A process that does not hold
  the lease opens the file read-only under the database's shared lock for the duration of its read; writers of that
  database wait for it, urgent writers queue ahead of new readers (writer preference, ``storage/locks.py``), other
  databases are not affected. This works on any filesystem with working locks (APFS, exFAT, ext4, NTFS). The idle
  lease of another process is handed over within ~50 ms; closing it checkpoints only a WAL larger than
  ``handover_checkpoint_bytes`` (DuckDB checkpoints automatically at ``checkpoint_bytes``), so a handover after a
  small write costs no checkpoint and the reader replays the small WAL in memory.
* **Optional clone snapshots (``SR_STORAGE_SNAPSHOTS=clone``).** Where the database directory supports
  copy-on-write clones (APFS), the reader instead clones file + WAL under the shared lock with ``clonefile``
  (~2 ms, no data copied), releases the lock and reads the clone for as long as it likes. The shared lock
  excludes every writer process (a writer holds the exclusive lock for as long as it has the file open), so the
  file and WAL are cloned at rest: no commit, automatic or explicit checkpoint, WAL truncation or recovery can be
  in progress, and the pair is exactly the last committed state (a read-only open replays the WAL in memory). A
  reader announces itself, so an idle writer hands its lease over within ~50 ms (closing it checkpoints). The
  snapshot is reused without any lock while the file and WAL are unchanged (same size/mtime/inode: no write has
  happened since the clone, so it is still the latest committed state) and deleted when idle. Clone files belong
  to an owner lock held by their process; files whose owner is gone (crash, kill -9) are deleted by the next
  snapshot or ``python -m backend.storage check``. On a filesystem without clones (exFAT, ext4, cross-volume) clone mode
  falls back to locked reads (logged once per process); a database file is never copied for a read.
* **Cross-database analytics** attach the databases involved read-only: under their shared locks (taken in sorted
  order, no deadlock) for the whole query in locked mode, or as clone snapshots without locks in clone mode.

Nested use: within one thread, a read inside a write of the same database uses the write's cursor (sees its
uncommitted rows); a nested write joins the outer transaction (DuckDB has no savepoints: any exception rolls all of
it back). Nested work on another database tries a free slot without waiting. If none are available, a thread
can share its existing slot with one extra light connection. SQLite
(system.sqlite) keeps short connections in WAL mode, which handles multi-process access natively.
"""

from contextlib import ExitStack, closing, contextmanager, nullcontext, suppress
import atexit
import ctypes
import ctypes.util
from datetime import datetime, timezone
import errno
import fcntl
import itertools
import logging
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import time
import weakref

import duckdb

from backend.common import obs, testguard

from . import config as storage_config
from . import metrics
from . import migrations
from .locks import DatabaseLock, LockTimeout, Slots, try_flock

_instances = {}
_instances_lock = threading.Lock()
_all_databases = weakref.WeakSet()
log = logging.getLogger("storage")
_snapshot_ids = itertools.count()


class StorageError(RuntimeError):
    pass


class SchemaError(StorageError):
    pass


class StorageUnavailable(StorageError):
    """The configured database directory is missing (external disk not mounted) or was never initialised."""


class SchemaPending(SchemaError):
    """The database has migrations this code knows but that are not applied. Reads never apply them; production writes
    refuse them until the explicit deploy step ``python -m backend.storage migrate`` has run (deploy/README.md)."""


class ReadOnlyStorage(StorageError):
    """A write (or migration) through read-only settings: production storage opened from another checkout with
    SR_STORAGE_PRODUCTION_READONLY=1 (storage/config.py)."""


class _ReadLockBusy(LockTimeout):
    """Read admission encountered a queued or active writer."""


class SnapshotUnsupported(StorageError):
    """The filesystem cannot clone files (exFAT, ext4, cross-volume). Clone mode then falls back to locked reads."""


CLONE_UNSUPPORTED = {
    errno.ENOTSUP,
    errno.EXDEV,
    getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
}


def check_managed_dir(directory):
    """Raise StorageUnavailable unless ``directory`` exists and carries the ``python -m backend.storage init`` marker."""
    directory = Path(directory)
    if not (directory / storage_config.MARKER).is_file():
        state = "has no storage marker" if directory.is_dir() else "does not exist"
        raise StorageUnavailable(
            f"database directory {directory} {state}: the external disk is not mounted, or the directory was "
            f"never initialised (python -m backend.storage init --dir {directory}). Nothing was created or written."
        )


def utc_now():
    return datetime.now(timezone.utc)


def one(con, sql, params=None):
    """First row or None, consuming the whole result (DuckDB 2 refuses register()/unregister() while a result is
    only partly fetched, and fetchone() leaves it partly fetched)."""
    rows = con.execute(sql, params or []).fetchall()
    return rows[0] if rows else None


def connect_duckdb(path, *, read_only=False, config=None):
    """Open local storage without downloading extensions during WAL replay."""
    # A cold open can bind constraints (such as isfinite on options volatility)
    # before DuckDB loads its static extensions. Allow autoloading the bundled
    # functions, but skip the auto-install attempt that otherwise comes first.
    return duckdb.connect(
        str(path),
        read_only=read_only,
        config={**(config or {}), "autoinstall_known_extensions": "false"},
    )


def _quote(name):
    return '"' + str(name).replace('"', '""') + '"'


class _Local(threading.local):
    def __init__(self):
        self.heavy_slots = set()
        self.slots_held = 0
        self.shared_light_slot = False
        self.locked_reads = set()
        self.snapshot_reads = frozenset()
        self.open = {}  # database name -> [cursor, mode('read'|'write'), depth]


# -- clonefile ------------------------------------------------------------------------------------------------
_libc = None


def clone_file(src, dst):
    """Copy-on-write clone (APFS clonefile). Raises OSError when the filesystem or platform cannot clone."""
    global _libc
    if sys.platform != "darwin":
        raise OSError(errno.ENOTSUP, "clonefile is only available on macOS/APFS")
    if _libc is None:
        _libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    if _libc.clonefile(os.fsencode(src), os.fsencode(dst), 0) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(src))


# -- snapshot ownership -----------------------------------------------------------------------------------------
# Every process that makes snapshots holds an exclusive flock on ``<snapshot dir>/<token>.owner`` until it exits
# (the kernel drops it on any termination, including kill -9). Snapshot files are named ``<db>.<token>.<n>.duckdb``,
# so any process can tell abandoned clones from live ones without trusting PIDs (which are reused).
_owners = {}  # snapshot dir -> (fd, token, pid)
_owners_lock = threading.Lock()
ORPHAN_GRACE_SECONDS = (
    60  # a clone file without any owner file is only collected after this age
)


def _snapshot_owner(directory):
    key = str(directory)
    with _owners_lock:
        entry = _owners.get(key)
        if entry is not None and entry[2] == os.getpid():
            return entry[1]
        token = f"{os.getpid()}-{secrets.token_hex(4)}"
        tmp = directory / f".{token}.owner.tmp"
        fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.rename(
                tmp, directory / f"{token}.owner"
            )  # visible to collectors only once locked
        except BaseException:
            os.close(fd)
            raise
        _owners[key] = (fd, token, os.getpid())
        return token


def collect_orphan_snapshots(directory):
    """Delete clone files of processes that no longer run. Returns (files removed, bytes freed)."""
    directory = Path(directory)
    if not directory.is_dir():
        return 0, 0
    with _owners_lock:
        entry = _owners.get(str(directory))
    live = {entry[1]} if entry is not None and entry[2] == os.getpid() else set()
    dead = set()
    for owner in directory.glob("*.owner"):
        token = owner.name[: -len(".owner")]
        if token in live:
            continue
        held = try_flock(owner, True)
        if held is None:
            live.add(token)
            continue
        dead.add((token, owner, held))
    removed = freed = 0
    now = time.time()
    for p in list(directory.iterdir()):
        if p.suffix == ".owner" or not (
            ".duckdb" in p.name or p.name.endswith(".owner.tmp")
        ):
            continue
        parts = p.name.lstrip(".").split(".")
        token = (
            parts[1]
            if len(parts) > 2 and not p.name.endswith(".owner.tmp")
            else parts[0]
        )
        if token in live:
            continue
        try:
            st = p.stat()
        except FileNotFoundError:
            continue
        if any(token == d[0] for d in dead) or now - st.st_mtime > ORPHAN_GRACE_SECONDS:
            try:
                p.unlink()
                removed += 1
                freed += st.st_blocks * 512
            except FileNotFoundError:
                pass
    for token, owner, held in dead:
        try:
            owner.unlink()
        except FileNotFoundError:
            pass
        held.release()
    return removed, freed


def _usable(cur):
    """Whether a DuckDB cursor still answers after a failed write (an invalidated instance raises)."""
    try:
        cur.execute("ROLLBACK")
    except duckdb.Error:
        pass  # no transaction left to roll back, or the instance is invalidated: the probe decides
    try:
        cur.execute("SELECT 1").fetchall()
        return True
    except duckdb.Error:
        return False


class _Lease:
    """This process's read-write connection of one database, held while the cross-process write lock is held."""

    def __init__(self, con, lock_cm, open_ms=0.0):
        self.con, self.lock_cm = con, lock_cm
        self.open_ms = open_ms
        self.heavy_written = False
        self.fatal = (
            False  # DuckDB invalidated the instance: close it instead of reusing it
        )
        self.closed = threading.Event()
        self.users = 0
        self.last_used = time.monotonic()


class _Snapshot:
    """A read-only connection to a clone of the database file, valid while the file is unchanged."""

    def __init__(self, key, path, con):
        self.key, self.path, self.con = key, path, con
        self.users = 0
        self.retired = False
        self.last_used = time.monotonic()

    def close(self):
        try:
            if self.con is not None:
                self.con.close()
        finally:
            for p in (self.path, Path(str(self.path) + ".wal")):
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass


class _View:
    """A read-only connection to the database file itself, held with the shared lock between reads (locked mode).

    Without it every read of a process that does not hold the write lease opened the file (catalog load + WAL replay):
    0.1-0.4 s on an idle HDD, 2-6 s under memory pressure (2026-12-07: the futures job made ~45 such opens of
    fundamentals in 3 minutes). Kept while reads follow each other; closed after ``read_idle_seconds`` idle, at once
    when a writer of another process waits for this database (it announces on <db>.wait.lock and holds the gate,
    DatabaseLock.writer_queued; the monitor checks every 50 ms), and before this process takes the write lock. Other
    readers do not close it: shared locks coexist, and closing for them made every view reopen about once a minute in
    production (2026-12-08: ~20 short-lived reader processes a minute, 2.5-3.5 s per open of fundamentals)."""

    def __init__(self, con, lock_cm):
        self.con, self.lock_cm = con, lock_cm
        self.users = 0
        self.retired = False
        self.last_used = time.monotonic()

    def close(self):
        try:
            self.con.close()
        finally:
            self.lock_cm.__exit__(None, None, None)


class Database:
    """One database file: its lock, its schema, its lease and snapshots."""

    def __init__(self, storage, spec):
        self.storage = storage
        self.spec = spec
        self.name = spec.name
        self.engine = spec.engine
        self.path = spec.path
        self.lock = DatabaseLock(storage.settings.lock_dir, spec.name)
        self._schema_ready = False
        self._schema_checked = False  # a read found pending steps (and left them)
        self._schema_lock = threading.RLock()
        self._mutex = threading.RLock()  # lease/snapshot state
        self._write_mutex = (
            threading.Lock()
        )  # one write transaction per process and database
        self._lease = None
        self._closing_lease = None
        self._snapshot = None
        self._view = None
        self._monitor = None
        self.stats = {
            "lease_opens": 0,
            "snapshot_clones": 0,
            "snapshot_reuses": 0,
            "locked_reads": 0,
            "view_opens": 0,
            "view_reuses": 0,
            "clone_ms_max": 0.0,
        }
        self._clones_unsupported = (
            False  # clone mode on a filesystem without clones: locked reads
        )
        _all_databases.add(self)

    @property
    def snapshot_dir(self):
        # Same directory as the database: clonefile works only within one volume.
        return self.path.parent / ".snapshots"

    def check_available(self):
        """Verify the database stays under its application root or initialized directory."""
        settings = self.storage.settings
        if self.path.parent in settings.managed_dirs:
            check_managed_dir(self.path.parent)
            anchor = self.path.parent.resolve()
        else:
            anchor = settings.root
        if not self.path.resolve().is_relative_to(anchor):
            raise StorageUnavailable(
                f"{self.name}: {self.path} resolves outside {anchor}; "
                "configure the database location explicitly with SR_STORAGE_DIR "
                f"or SR_STORAGE_DB_{self.name.upper()} and initialize its directory"
            )

    def _prepare_dir(self):
        """Verify the database location before opening it or creating its directory."""
        self.check_available()
        if self.path.parent not in self.storage.settings.managed_dirs:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    # -- schema -----------------------------------------------------------------------------------------------
    def steps(self):
        return migrations.steps_for(self.name, self.engine, self.storage.schema_dir)

    def migrate(self):
        """Apply pending migrations (idempotent; safe to call from several processes). The explicit, authorized
        operation (``python -m backend.storage migrate``): reads never migrate, and production writes never migrate implicitly."""
        if self.storage.settings.readonly:
            raise ReadOnlyStorage(
                f"{self.name}: storage opened read-only; migrations are refused"
            )
        with self._schema_lock:
            self._migrate_locked()

    def _migrate_locked(self):
        steps = self.steps()
        # DuckDB's write lease already serializes the whole migration scan.
        # SQLite's write lock only covers one transaction at a time.
        lock = (
            self.lock.exclusive(self.storage.settings.lock_timeout, "normal")
            if self.engine == "sqlite"
            else nullcontext()
        )
        with lock, self._raw_write(priority="normal") as con:
            con.execute(migrations.BOOKKEEPING)
            done = migrations.applied(con)
            problems = migrations.check(steps, done)
            if problems:
                raise SchemaError(f"{self.name}: " + "; ".join(problems))
            pending = migrations.pending(steps, done)
            renames = []
            if pending and self.engine == "duckdb":
                tables = [t for (t,) in con.execute("SHOW TABLES").fetchall()]
                renames = migrations.table_renames(steps, done, tables)
            for step in pending:
                self._begin(con)
                try:
                    while renames:
                        old, new = renames.pop()
                        con.execute(f'ALTER TABLE "{old}" RENAME TO "{new}"')
                    for statement in migrations.split_statements(step.sql):
                        con.execute(statement)
                    con.execute(
                        "INSERT INTO _schema_migrations VALUES (?, ?, ?, ?, ?)",
                        [
                            step.component,
                            step.version,
                            step.name,
                            step.checksum,
                            utc_now().isoformat(),
                        ],
                    )
                    self._commit(con)
                except Exception as exc:
                    self._rollback(con)
                    raise SchemaError(
                        f"{self.name}: migration {step.component}/{step.path.name} failed: {exc}"
                    ) from exc
        self._schema_ready = True

    def _ensure_schema(self, write=True, *, heavy=False, cursor=None):
        """Check this code against the database's applied migrations (refusing unknown or changed steps).

        Pending steps are applied implicitly only by a *write* through settings of a non-production root (a test or
        development root's private databases). A read never applies them: it proceeds on the existing schema (the
        2026-12-08 incident: a "read-only" benchmark migrated production fundamentals.duckdb). A production write with
        pending steps raises SchemaPending: migrating production is the explicit deploy step ``python -m backend.storage
        migrate``. Read-only settings never migrate."""
        if self._schema_ready or (not write and self._schema_checked):
            return
        with self._schema_lock:
            if self._schema_ready or (not write and self._schema_checked):
                return
            settings = self.storage.settings
            self._prepare_dir()  # never initialise a database in place of an unmounted disk
            if self.path.exists():
                with (
                    nullcontext(cursor)
                    if cursor is not None
                    else self._read_cursor(ensure_schema=False, heavy=heavy)
                ) as con:
                    done = migrations.applied(con)
                steps = self.steps()
                problems = migrations.check(steps, done)
                if problems:
                    raise SchemaError(f"{self.name}: " + "; ".join(problems))
                pending = migrations.pending(steps, done)
                if not pending:
                    self._schema_ready = True
                    return
                if not write:
                    self._schema_checked = True
                    log.warning(
                        "%s: %d pending migration(s) (%s) not applied by a read; run `python -m backend.storage migrate`",
                        self.name,
                        len(pending),
                        ", ".join(f"{p.component}/{p.path.name}" for p in pending),
                    )
                    return
                if settings.readonly:
                    raise ReadOnlyStorage(
                        f"{self.name}: storage opened read-only; pending migrations are not applied"
                    )
                if settings.production:
                    raise SchemaPending(
                        f"{self.name}: pending migration(s) "
                        + ", ".join(f"{p.component}/{p.path.name}" for p in pending)
                        + "; migrating production is an explicit deploy step: python -m backend.storage migrate"
                    )
            elif settings.readonly or (
                settings.production
                and (not write or self.path.parent in settings.managed_dirs)
            ):
                raise StorageUnavailable(
                    f"{self.name}: {self.path} does not exist; create it explicitly with "
                    "`python -m backend.storage migrate` (production databases are never created implicitly)"
                )
            self._migrate_locked()

    def pending_steps(self):
        """[(component, version)] of migrations this code would apply (all of them for a missing database)."""
        steps = self.steps()
        if not self.path.exists():
            return [(st.component, st.version) for st in steps]
        with self._read_cursor(ensure_schema=False) as con:
            done = migrations.applied(con)
        problems = migrations.check(steps, done)
        if problems:
            raise SchemaError(f"{self.name}: " + "; ".join(problems))
        return [(st.component, st.version) for st in migrations.pending(steps, done)]

    def prepare(self):
        """Open-time schema check for a store that creates its tables when opened (options/store.py): a development
        or test root's private database is created and migrated; production and read-only settings are only checked
        (pending steps stay for `python -m backend.storage migrate`, and its writes refuse them)."""
        settings = self.storage.settings
        self._ensure_schema(write=not (settings.production or settings.readonly))

    def schema_versions(self):
        with self.read() as con:
            return migrations.applied(con)

    # -- transactions -----------------------------------------------------------------------------------------
    def _begin(self, con):
        con.execute(
            "BEGIN TRANSACTION" if self.engine == "duckdb" else "BEGIN IMMEDIATE"
        )

    @staticmethod
    def _commit(con):
        con.execute("COMMIT")

    @staticmethod
    def _rollback(con):
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass

    def commit_marker(self, mark="data"):
        """File touched after every committed write of channel ``mark`` (cache keys of the web server)."""
        return self.storage.settings.lock_dir / f"{self.name}.{mark}.commit"

    def _touch(self, mark):
        path = self.commit_marker(mark)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(f"{time.time_ns()}\n")
            os.replace(tmp, path)
        except OSError:
            with suppress(OSError):
                tmp.unlink()
            raise

    def _publish_commit(self, mark):
        """Retry only the marker. The database transaction has already committed."""
        with suppress(OSError):
            self._touch(mark)
            return
        try:
            self._touch(mark)
        except OSError as exc:
            log.warning(
                "%s: database write committed but %s cache marker publication failed: %s",
                self.name,
                mark,
                exc,
            )

    @contextmanager
    def prefer_snapshot_reads(self):
        """Use copy-on-write views for this thread's new reads of this database."""
        local = self.storage._local
        saved = local.snapshot_reads
        local.snapshot_reads = saved | {self.name}
        try:
            yield
        finally:
            local.snapshot_reads = saved

    @contextmanager
    def read(self, *, heavy=False, prefer_snapshot=False):
        """A consistent read-only view. Long reads can use the existing heavy slot and prefer a CoW snapshot."""
        local = self.storage._local.open.get(self.name)
        if local is not None:
            local[2] += 1
            try:
                yield local[0]
            finally:
                local[2] -= 1
            return
        if self.engine == "sqlite":
            self._ensure_schema(write=False)
            with closing(self._open_sqlite(read_only=True)) as con, con:
                # The first read establishes the WAL snapshot without acquiring a write lock.
                con.execute("BEGIN DEFERRED")
                self.storage._local.open[self.name] = [con, "read", 1]
                try:
                    yield con
                finally:
                    self.storage._local.open.pop(self.name, None)
            return
        with self._read_cursor(heavy=heavy, prefer_snapshot=prefer_snapshot) as cur:
            self.storage._local.open[self.name] = [cur, "read", 1]
            try:
                yield cur
            finally:
                self.storage._local.open.pop(self.name, None)

    @contextmanager
    def write(self, priority="normal", heavy=False, mark="data"):
        """One transaction on this database: commit on normal exit, roll back on any exception.

        After the commit, publish ``commit_marker(mark)`` for the web cache. Marker I/O failures are retried
        and reported separately from the transaction. Writers of derived caches pass ``mark='derived'`` (or None)
        so they do not invalidate caches keyed on collected data.
        """
        local = self.storage._local.open.get(self.name)
        if local is not None and local[1] == "write":
            local[2] += 1
            try:
                yield local[0]  # joins the outer transaction
            finally:
                local[2] -= 1
            return
        if self.storage.settings.readonly:
            raise ReadOnlyStorage(
                f"{self.name}: storage opened read-only (SR_STORAGE_PRODUCTION_READONLY); writes are refused"
            )
        if local is not None and (
            self.name in self.storage._local.locked_reads or not self._schema_ready
        ):
            raise StorageError(
                f"{self.name}: cannot write inside a read holding a shared lock or awaiting schema migration"
            )
        try:
            self._ensure_schema(heavy=heavy or priority == "background")
            with self._raw_write(priority=priority, heavy=heavy) as con:
                self._begin(con)
                started = time.perf_counter()
                self.storage._local.open[self.name] = [con, "write", 1]
                try:
                    with metrics.active(self.name):
                        yield con
                except BaseException:
                    self._rollback(con)
                    metrics.count(self.name, rollbacks=1)
                    raise
                finally:
                    self.storage._local.open.pop(self.name, None)
                committing = time.perf_counter()
                self._commit(con)
                done = time.perf_counter()
                metrics.timed(self.name, "commit", (done - committing) * 1000)
                metrics.timed(
                    self.name, "transaction", (done - started) * 1000, priority=priority
                )
                if mark:
                    self._publish_commit(mark)
        finally:
            if local is not None:
                self.storage._local.open[self.name] = local

    # -- write lease ------------------------------------------------------------------------------------------
    @contextmanager
    def _raw_write(self, priority="normal", heavy=False):
        """A cursor (DuckDB) or connection (SQLite) for writing, without transaction handling."""
        if self.storage.settings.readonly:
            raise ReadOnlyStorage(
                f"{self.name}: storage opened read-only (SR_STORAGE_PRODUCTION_READONLY); writes are refused"
            )
        if self.engine == "sqlite":
            con = self._open_sqlite(read_only=False)
            try:
                yield con
            finally:
                con.close()
            return
        with (
            self._write_admission(priority, heavy) as lease,
            ExitStack() as stack,
        ):
            cur = lease.con.cursor()
            stack.callback(cur.close)
            if heavy:
                s = self.storage.settings
                cur.execute(f"SET memory_limit = '{s.heavy_memory // 2**20}MiB'")
                stack.callback(
                    lambda: _quiet(
                        cur.execute,
                        f"SET memory_limit = '{s.light_memory // 2**20}MiB'",
                    )
                )
            try:
                yield cur
            except duckdb.Error as exc:
                # An out-of-memory COMMIT can invalidate the instance even when it is reported as a
                # TransactionException. The next write must then reopen the database.
                if isinstance(exc, duckdb.FatalException) or not _usable(cur):
                    lease.fatal = True
                raise

    @contextmanager
    def _write_admission(self, priority, heavy):
        if priority == "background":
            with self._admit_background_write(heavy) as lease:
                yield lease
            return
        timeout = self.storage.settings.lock_timeout
        with ExitStack() as stack:
            # Reserve memory before serializing writers.
            if heavy:
                stack.enter_context(self.storage._heavy_slot(self.name))
            else:
                started = time.perf_counter()
                stack.enter_context(
                    self.storage._light_slot(
                        timeout,
                        reserve=self.storage.urgent_slots
                        if priority == "urgent"
                        else None,
                    )
                )
                metrics.timed(
                    self.name, "slot_wait", (time.perf_counter() - started) * 1000
                )
            if not self._write_mutex.acquire(timeout=timeout):
                raise LockTimeout(
                    f"timed out after {timeout:.1f}s waiting for this process's writer of {self.name}"
                )
            stack.callback(self._write_mutex.release)
            lease = self._acquire_lease(priority, heavy=heavy)
            stack.callback(self._release_lease, lease, heavy=heavy)
            yield lease

    @contextmanager
    def _admit_background_write(self, heavy):
        """Use the heavy slot only while attempting or holding the writer lease."""
        timeout = self.storage.settings.lock_timeout
        deadline = time.monotonic() + timeout
        while True:
            with (
                self.storage._heavy_slot(
                    self.name, timeout=max(0, deadline - time.monotonic())
                ),
                ExitStack() as stack,
            ):
                if self._write_mutex.acquire(blocking=False):
                    stack.callback(self._write_mutex.release)
                    try:
                        lease = self._acquire_lease(
                            "background", heavy=heavy, timeout=0
                        )
                    except LockTimeout:
                        pass
                    else:
                        stack.callback(self._release_lease, lease, heavy=heavy)
                        yield lease
                        return
            # A reader still uses the database. Leave both kinds of slots free
            # while the lock hands over, then retry in slot-before-lock order.
            started = time.perf_counter()
            try:
                with self.lock.exclusive(
                    max(0, deadline - time.monotonic()), "background"
                ):
                    pass
            finally:
                metrics.timed(
                    self.name,
                    "lock_wait_write_background",
                    (time.perf_counter() - started) * 1000,
                    priority="background",
                )
            if time.monotonic() >= deadline:
                raise LockTimeout(
                    f"timed out after {timeout:.1f}s admitting a write of {self.name}"
                )

    def _acquire_lease(self, priority, *, heavy=False, timeout=None):
        with self._mutex:
            if self._lease is not None:
                if heavy:
                    self._lease.heavy_written = True
                self._lease.users += 1
                return self._lease
        # Our own cached read view holds the shared lock: give it up first, or this process would wait for itself.
        # (A read still in progress in another thread finishes and closes it; then the exclusive lock is granted.)
        with self._mutex:
            self._retire_view()
        # Wait for the cross-process lock without holding the mutex, so this process's readers keep reading
        # (from snapshots) meanwhile. Only the thread holding _write_mutex gets here, so one opener at a time.
        timeout = self.storage.settings.lock_timeout if timeout is None else timeout
        lock_cm = self.lock.exclusive(timeout, priority)
        started = time.perf_counter()
        lock_cm.__enter__()
        metrics.timed(
            self.name,
            f"lock_wait_write_{priority}",
            (time.perf_counter() - started) * 1000,
            priority=priority,
        )
        try:
            started = time.perf_counter()
            con = self._open_duckdb(read_only=False, path=self.path, heavy=heavy)
            open_ms = (time.perf_counter() - started) * 1000
            metrics.timed(self.name, "open_write", open_ms)
        except BaseException:
            lock_cm.__exit__(None, None, None)
            raise
        with self._mutex:
            self._retire_snapshot()  # our own writes supersede any snapshot we hold
            lease = self._lease = _Lease(con, lock_cm, open_ms=open_ms)
            lease.heavy_written = heavy
            self.stats["lease_opens"] += 1
            self._start_monitor()
            lease.users += 1
            return lease

    def _release_lease(self, lease, *, heavy=False):
        closing = None
        with self._mutex:
            lease.users -= 1
            lease.last_used = time.monotonic()
            if lease.users == 0 and (lease.fatal or self.lock.others_waiting()):
                closing = self._detach_idle_lease()
        self._close_lease(closing, heavy=heavy)

    def _checkpoint_heavy_idle(self):
        """Fold an idle heavy-written lease before giving up the heavy slot."""
        if self.engine != "duckdb" or not self._write_mutex.acquire(blocking=False):
            return
        closing = None
        try:
            with self._mutex:
                lease = self._lease
                if (
                    lease is not None
                    and lease.users == 0
                    and lease.heavy_written
                    and self._should_checkpoint(lease, self.wal_bytes(), heavy=True)
                ):
                    closing = self._detach_idle_lease()
            self._close_lease(closing, heavy=True)
        finally:
            self._write_mutex.release()

    def wal_bytes(self):
        try:
            return os.path.getsize(str(self.path) + ".wal")
        except OSError:
            return 0

    def _db_bytes(self):
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def _should_checkpoint(self, lease, wal, *, heavy=False):
        if wal <= 0:
            return False
        s = self.storage.settings
        db_bytes = self._db_bytes()
        if heavy:
            return wal > s.handover_checkpoint_bytes or db_bytes >= s.light_memory
        if wal > s.handover_checkpoint_bytes:
            return True
        if db_bytes >= s.light_memory:
            return False
        return s.slow_ms > 0 and lease.open_ms >= s.slow_ms / 2

    def _detach_idle_lease(self):
        """Detach under the state mutex. The lease keeps its file lock until closed."""
        lease = self._lease
        if lease is not None and not lease.users:
            self._lease = None
            self._closing_lease = lease
            return lease
        return None

    def _close_lease(self, lease, *, heavy=False):
        """Close the idle lease and release the cross-process lock.

        The connection is opened with checkpoint-on-shutdown disabled, so closing does not rewrite the file after
        every small write; a WAL above ``handover_checkpoint_bytes`` (or one whose replay slowed opening on a
        small/medium database, or a heavy write on a large database) is checkpointed first. Committed data is
        durable either way: every commit is synced to the WAL."""
        if lease is None:
            return
        metrics.count(self.name, lease_closes=1)
        try:
            wal = self.wal_bytes()
            if not lease.fatal and self._should_checkpoint(lease, wal, heavy=heavy):
                if heavy:
                    s = self.storage.settings
                    lease.con.execute(
                        f"SET memory_limit = '{s.heavy_memory // 2**20}MiB'"
                    )
                self.checkpoint(lease.con, reason="handover", wal=wal)
        except (
            Exception
        ) as exc:  # a failed checkpoint loses nothing: the WAL stays and is replayed
            obs.error(
                "storage.checkpoint.failed", exc, stream="storage", database=self.name
            )
        try:
            lease.con.close()
        finally:
            try:
                lease.lock_cm.__exit__(None, None, None)
            finally:
                with self._mutex:
                    if self._closing_lease is lease:
                        self._closing_lease = None
                    lease.closed.set()

    def checkpoint(self, con, reason="explicit", wal=None):
        """CHECKPOINT on ``con`` (this process's lease), timed and logged with the WAL size it folded."""
        wal = self.wal_bytes() if wal is None else wal
        started = time.perf_counter()
        con.execute("CHECKPOINT")
        ms = (time.perf_counter() - started) * 1000
        metrics.timed(self.name, "checkpoint", ms, reason=reason, wal_bytes=wal)
        metrics.count(self.name, checkpoint_wal_bytes=wal)
        return ms

    def release(self):
        """Close this process's idle lease, read view and snapshot now (process exit, tests, before analytics)."""
        with self._mutex:
            self._retire_view()
            closing = self._detach_idle_lease()
            pending = self._closing_lease
            self._retire_snapshot()
        self._close_lease(closing)
        if pending is not None:
            pending.closed.wait()

    def _start_monitor(self):
        if self._monitor is not None and self._monitor.is_alive():
            return
        self._monitor = threading.Thread(
            target=self._monitor_loop, name=f"storage-{self.name}", daemon=True
        )
        self._monitor.start()

    def _monitor_loop(self):
        idle = self.storage.settings.lease_idle_seconds
        while True:
            time.sleep(min(0.05, idle / 4) if idle > 0 else 0.05)
            closing = None
            with self._mutex:
                now = time.monotonic()
                lease, snap = self._lease, self._snapshot
                if (
                    lease is not None
                    and lease.users == 0
                    and (now - lease.last_used >= idle or self.lock.others_waiting())
                ):
                    closing = self._detach_idle_lease()
                if (
                    snap is not None
                    and snap.users == 0
                    and now - snap.last_used >= max(idle, 1.0)
                ):
                    self._retire_snapshot()
                view = self._view
                # A writer waiting retires the view even while a read uses it: that read finishes and closes it, the
                # next read queues behind the writer at the gate. Only this monitor probes the gate (every 50 ms), so
                # back-to-back reads never contend with the writer for it.
                if view is not None and (
                    (
                        view.users == 0
                        and now - view.last_used
                        >= self.storage.settings.read_idle_seconds
                    )
                    or self._writer_waiting()
                ):
                    self._retire_view()
                finished = (
                    self._lease is None
                    and self._snapshot is None
                    and self._view is None
                )
                if finished:
                    self._monitor = None
            self._close_lease(closing)
            if finished:
                return

    # -- reads ------------------------------------------------------------------------------------------------
    @contextmanager
    def _read_cursor(self, ensure_schema=True, *, heavy=False, prefer_snapshot=False):
        prefer_snapshot = (
            prefer_snapshot or self.name in self.storage._local.snapshot_reads
        )
        if (
            self.engine == "duckdb"
            and ensure_schema
            and not (self._schema_ready or self._schema_checked)
            and self.path.exists()
        ):
            # Check and query the same admitted view, including in snapshot mode.
            # Keep the schema lock ahead of database locks.
            with ExitStack() as stack:
                with self._schema_lock:
                    self.check_available()
                    con = stack.enter_context(
                        self._read_cursor(
                            ensure_schema=False,
                            heavy=heavy,
                            prefer_snapshot=prefer_snapshot,
                        )
                    )
                    self._ensure_schema(write=False, cursor=con)
                yield con
            return
        if ensure_schema:
            self._ensure_schema(write=False, heavy=heavy)
        if self.engine == "sqlite":
            with closing(self._open_sqlite(read_only=True)) as con:
                yield con
            return
        started = time.perf_counter()
        try:
            if heavy:
                with (
                    self.storage._heavy_slot(self.name),
                    self._read_cursor_unslotted(
                        prefer_snapshot=prefer_snapshot, heavy=True
                    ) as cur,
                ):
                    yield cur
            else:
                with self._admit_light_read(prefer_snapshot) as cur:
                    yield cur
        finally:
            metrics.timed(self.name, "read", (time.perf_counter() - started) * 1000)

    @contextmanager
    def _read_lock(self, *, probe=False):
        timeout = 0 if probe else self.storage.settings.lock_timeout
        started = time.perf_counter()
        with ExitStack() as stack:
            try:
                stack.enter_context(self.lock.shared(timeout))
            except LockTimeout as exc:
                if probe:
                    raise _ReadLockBusy(str(exc)) from exc
                raise
            finally:
                metrics.timed(
                    self.name, "lock_wait_read", (time.perf_counter() - started) * 1000
                )
            yield

    @contextmanager
    def _admit_light_read(self, prefer_snapshot):
        timeout = self.storage.settings.lock_timeout
        deadline = time.monotonic() + timeout
        while True:
            with ExitStack() as stack:
                started = time.perf_counter()
                stack.enter_context(
                    self.storage._light_slot(max(0, deadline - time.monotonic()))
                )
                metrics.timed(
                    self.name, "slot_wait", (time.perf_counter() - started) * 1000
                )
                try:
                    cur = stack.enter_context(
                        self._read_cursor_unslotted(
                            prefer_snapshot=prefer_snapshot, probe=True
                        )
                    )
                except _ReadLockBusy:
                    pass
                else:
                    yield cur
                    return
            # Announce the waiter so an idle writer hands over its lease. Do
            # not hold a global slot while this database's writer has work.
            started = time.perf_counter()
            try:
                with self.lock.shared(max(0, deadline - time.monotonic())):
                    pass
            finally:
                metrics.timed(
                    self.name, "lock_wait_read", (time.perf_counter() - started) * 1000
                )
            if time.monotonic() >= deadline:
                raise LockTimeout(
                    f"timed out after {timeout:.1f}s admitting a read of {self.name}"
                )

    @contextmanager
    def _read_cursor_unslotted(
        self, *, prefer_snapshot=False, heavy=False, probe=False
    ):
        if not self.path.exists():
            self._ensure_schema(write=False)
        with self._mutex:
            lease = self._lease
            if lease is not None:
                lease.users += 1
        snap = None
        if lease is None:
            # Never wait for the shared lock while holding _mutex: a thread of this process that has just taken the
            # exclusive lock needs _mutex to register its lease (that wait was a deadlock until lock_timeout).
            snap = self._acquire_snapshot(prefer_snapshot=prefer_snapshot, probe=probe)
        if lease is not None:
            try:
                cur = lease.con.cursor()
                try:
                    cur.execute(
                        "BEGIN TRANSACTION READ ONLY"
                    )  # consistent view; writes refused as on a snapshot
                    try:
                        yield cur
                    finally:
                        self._rollback(cur)
                finally:
                    cur.close()
            finally:
                self._release_lease(lease)
            return
        if heavy:
            # An attached database replays its WAL with this connection's
            # budget. Keep it separate from reusable light connections because
            # DuckDB's memory limit is shared by all cursors of an instance.
            with ExitStack() as stack:
                path = self.path
                if snap is None:
                    stack.enter_context(self._read_lock())
                    self.stats["locked_reads"] += 1
                    self.storage._local.locked_reads.add(self.name)
                    stack.callback(self.storage._local.locked_reads.remove, self.name)
                else:
                    stack.callback(self._release_snapshot, snap)
                    path = snap.path
                with self.storage._attach_databases(
                    [(self.name, path)], heavy=True
                ) as con:
                    con.execute(f"USE {_quote(self.name)}")
                    yield con
            return
        if (
            snap is None
        ):  # SR_STORAGE_SNAPSHOTS=locked: read the file under the shared lock
            view = self._acquire_view(probe=probe)
            self.storage._local.locked_reads.add(self.name)
            try:
                cur = view.con.cursor()
                try:
                    yield cur
                finally:
                    cur.close()
            finally:
                self.storage._local.locked_reads.remove(self.name)
                self._release_view(view)
            return
        try:
            with self._mutex:
                if snap.con is None:
                    snap.con = self._open_duckdb(read_only=True, path=snap.path)
                cur = snap.con.cursor()
            try:
                yield cur
            finally:
                cur.close()
        finally:
            self._release_snapshot(snap)

    def _acquire_view(self, *, probe=False):
        """This process's read view with a user registered; opened under the shared lock if there is none.
        The caller must not hold ``_mutex`` (the shared lock may have to wait for a writer)."""
        with self._mutex:
            view = self._view
            if view is not None:
                view.users += 1
                view.last_used = time.monotonic()
                self.stats["view_reuses"] += 1
                metrics.count(self.name, view_reuses=1)
                return view
        lock_cm = self._read_lock(probe=probe)
        lock_cm.__enter__()
        self.stats["locked_reads"] += 1
        try:
            started = time.perf_counter()
            con = self._open_duckdb(read_only=True, path=self.path)
            metrics.timed(
                self.name, "open_read", (time.perf_counter() - started) * 1000
            )
        except BaseException:
            lock_cm.__exit__(None, None, None)
            raise
        view = _View(con, lock_cm)
        with self._mutex:
            if (
                self._view is not None
            ):  # another thread opened one meanwhile: use it, drop ours
                other = self._view
                other.users += 1
                view.close()
                return other
            self._view = view
            view.users += 1
            self.stats["view_opens"] += 1
            self._start_monitor()
            return view

    def _release_view(self, view):
        with self._mutex:
            view.users -= 1
            view.last_used = time.monotonic()
            if view.users == 0 and (
                view.retired or self.storage.settings.read_idle_seconds <= 0
            ):
                if self._view is view:
                    self._view = None
                view.retired = True
                view.close()

    def _writer_waiting(self):
        """Retire idle read views so either kind of waiting writer can proceed."""
        return self.lock.others_waiting() and (
            self.lock.writer_queued() or self.lock.background_waiting()
        )

    def _retire_view(self):
        """Stop handing out the current view; close it now if no read uses it (else its last reader closes it)."""
        view = self._view
        if view is None:
            return
        self._view = None
        view.retired = True
        if view.users == 0:
            view.close()

    def _file_key(self):
        def stat(p):
            try:
                s = os.stat(p)
                return (s.st_mtime_ns, s.st_size, s.st_ino)
            except FileNotFoundError:
                return None

        return stat(self.path), stat(str(self.path) + ".wal")

    def _acquire_snapshot(self, *, prefer_snapshot=False, probe=False):
        """A current snapshot with a user registered; None when SR_STORAGE_SNAPSHOTS=locked.

        Reuse needs no lock: an unchanged (size, mtime, inode) of file and WAL means no write since the clone, so the
        snapshot still is the latest committed state. A new clone is made under the shared lock, i.e. while no writer
        process has the file open (see module doc); the caller must not hold ``_mutex`` (deadlock)."""
        if self._clones_unsupported or (
            self.storage.settings.snapshot_mode == "locked" and not prefer_snapshot
        ):
            return None
        with self._mutex:
            snap = self._snapshot
            if snap is not None and snap.key == self._file_key():
                snap.users += 1
                self.stats["snapshot_reuses"] += 1
                return snap
        with self._read_lock(probe=probe):
            with self._mutex:
                key = self._file_key()
                snap = self._snapshot
                if snap is not None and snap.key == key:
                    self.stats["snapshot_reuses"] += 1
                else:
                    try:
                        snap = self._make_snapshot(key)
                    except SnapshotUnsupported as exc:
                        self._clones_unsupported = True
                        obs.event(
                            "storage.clone.unsupported",
                            stream="storage",
                            level="warning",
                            database=self.name,
                            detail=str(exc),
                            fallback="locked",
                        )
                        return None
                snap.users += 1
                return snap

    def _clone_pair(self, target):
        """Clone file + WAL to ``target`` (+ .wal). Caller holds the shared lock (no writer has the file open)."""
        directory = target.parent
        started = time.perf_counter()
        try:
            clone_file(self.path, target)
            wal = Path(str(self.path) + ".wal")
            if wal.exists():
                clone_file(wal, Path(str(target) + ".wal"))
        except OSError as exc:
            for p in (target, Path(str(target) + ".wal")):
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
            if exc.errno in CLONE_UNSUPPORTED:
                raise SnapshotUnsupported(
                    f"{self.name}: cannot clone {self.path} into {directory} ({exc.strerror}): this filesystem has no "
                    f"copy-on-write clones; reads use the shared lock instead (SR_STORAGE_SNAPSHOTS=locked)"
                ) from exc
            raise
        elapsed = (time.perf_counter() - started) * 1000
        self.stats["clone_ms_max"] = max(self.stats["clone_ms_max"], elapsed)

    def _make_snapshot(self, key):
        self._prepare_dir()
        directory = self.snapshot_dir
        directory.mkdir(exist_ok=True)
        collect_orphan_snapshots(directory)
        token = _snapshot_owner(directory)
        target = directory / f"{self.name}.{token}.{next(_snapshot_ids)}.duckdb"
        self._clone_pair(target)
        self._retire_snapshot()
        snap = self._snapshot = _Snapshot(key, target, None)
        self.stats["snapshot_clones"] += 1
        self._start_monitor()
        return snap

    def freeze_to(self, target, copy_fallback=True):
        """Clone this database's committed state (file + WAL) to ``target`` for a backup; None when it has no file.

        Taken like a snapshot (shared lock: no writer has the file open, so file and WAL are at rest). Where the
        filesystem cannot clone, ``copy_fallback`` copies the pair instead, still under the shared lock (writers of
        this database wait for the copy; backups only, never ordinary reads). The caller owns the files."""
        self._prepare_dir()
        target = Path(target)
        with self.lock.shared(self.storage.settings.lock_timeout):
            if not self.path.exists():
                return None
            try:
                self._clone_pair(target)
            except SnapshotUnsupported:
                if not copy_fallback:
                    raise
                import shutil

                started = time.perf_counter()
                shutil.copyfile(self.path, target)
                wal = Path(str(self.path) + ".wal")
                if wal.exists():
                    shutil.copyfile(wal, Path(str(target) + ".wal"))
                metrics.timed(
                    self.name,
                    "backup_copy_locked",
                    (time.perf_counter() - started) * 1000,
                    bytes=os.path.getsize(target),
                )
        return target

    def _release_snapshot(self, snap):
        with self._mutex:
            snap.users -= 1
            snap.last_used = time.monotonic()
            if snap.retired and snap.users == 0:
                snap.close()

    def _retire_snapshot(self):
        snap = self._snapshot
        if snap is None:
            return
        self._snapshot = None
        snap.retired = True
        if snap.users == 0:
            snap.close()

    # -- connections ------------------------------------------------------------------------------------------
    def _open_duckdb(self, read_only, path, *, heavy=False):
        s = self.storage.settings
        if Path(path) == self.path:
            self._prepare_dir()
        s.temp_dir.mkdir(parents=True, exist_ok=True)
        if not read_only:
            testguard.check_write_path(
                path, "open for writing"
            )  # SR_TEST_MODE=1: never a production database
        # DuckDB reads metadata and replays the WAL during connect(), so the resource
        # limits must already apply when it opens the file.
        limit = s.heavy_memory if heavy else s.light_memory
        config = {
            "temp_directory": str(s.temp_dir),
            "fsync_mode": s.fsync_mode.upper(),
            "memory_limit": f"{limit // 2**20}MiB",
            "threads": str(s.threads),
        }
        if read_only:
            config["access_mode"] = "READ_ONLY"
        con = connect_duckdb(path, read_only=read_only, config=config)
        con.execute("SET TimeZone = 'UTC'")
        if not read_only:
            con.execute(
                f"SET checkpoint_threshold = '{max(1, s.checkpoint_bytes // 2**20)}MiB'"
            )
            con.execute(
                "PRAGMA disable_checkpoint_on_shutdown"
            )  # _close_lease decides (WAL size)
        return con

    def _open_sqlite(self, read_only):
        timeout = self.storage.settings.lock_timeout
        if read_only:
            self.check_available()
            if not self.path.exists():
                raise StorageUnavailable(f"{self.name}: {self.path} does not exist")
            testguard.check_path(self.path, write=False)
            con = sqlite3.connect(
                f"{self.path.absolute().as_uri()}?mode=ro",
                uri=True,
                timeout=timeout,
                isolation_level=None,
            )
        else:
            testguard.check_write_path(self.path, "open for writing")
            self._prepare_dir()
            con = sqlite3.connect(self.path, timeout=timeout, isolation_level=None)
            con.execute("PRAGMA journal_mode=WAL")
        con.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        con.row_factory = sqlite3.Row
        return con

    def snapshot_path(self):
        """Path of a current snapshot for ATTACH (caller must hold it via ``_acquire_snapshot``)."""
        return self._snapshot.path if self._snapshot else None

    # -- convenience ------------------------------------------------------------------------------------------
    def query_df(self, sql, params=None):
        with self.read() as con:
            if self.engine == "duckdb":
                return con.execute(sql, params or []).df()
            import pandas as pd

            return pd.read_sql_query(sql, con, params=params)

    def table_exists(self, table, con=None):
        sql = (
            "SELECT 1 FROM information_schema.tables WHERE table_name = ?"
            if self.engine == "duckdb"
            else "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?"
        )
        if con is not None:
            return one(con, sql, [table]) is not None
        with self.read() as c:
            return one(c, sql, [table]) is not None


def _quiet(fn, *args):
    try:
        fn(*args)
    except Exception:
        pass


class Storage:
    """All databases of one application root. Get it with ``storage.for_root(root)``."""

    def __init__(self, settings, schema_dir=None):
        self.settings = settings
        self.root = settings.root
        self.schema_dir = schema_dir or migrations.SCHEMA_DIR
        self._local = _Local()
        self.light_slots = Slots(settings.lock_dir, "light", settings.light_slots)
        self.heavy_slots = Slots(settings.lock_dir, "heavy", settings.heavy_slots)
        self.urgent_slots = Slots(
            settings.lock_dir, "urgent", 1
        )  # reserved: time-sensitive captures only
        self.databases = {
            name: Database(self, spec) for name, spec in settings.databases.items()
        }

    @contextmanager
    def _hold_slot(self, slots, timeout, reserve=None):
        # A nested operation can try another token, but waiting on one while
        # holding a token can deadlock with another caller doing the reverse.
        with slots.acquire(0 if self._local.slots_held else timeout, reserve=reserve):
            self._local.slots_held += 1
            try:
                yield
            finally:
                self._local.slots_held -= 1

    @contextmanager
    def _light_slot(self, timeout, reserve=None):
        """Admit light work with at most one extra light connection per thread."""
        with ExitStack() as stack:
            try:
                stack.enter_context(self._hold_slot(self.light_slots, timeout, reserve))
            except LockTimeout:
                if not self._local.slots_held or self._local.shared_light_slot:
                    raise
                self._local.shared_light_slot = True
                stack.callback(setattr, self._local, "shared_light_slot", False)
            yield

    @contextmanager
    def _heavy_slot(self, database, *, timeout=None):
        """A heavy stream reserves one slot across its batch transactions."""
        if database in self._local.heavy_slots:
            yield
            return
        started = time.perf_counter()
        with self._hold_slot(
            self.heavy_slots,
            self.settings.lock_timeout if timeout is None else timeout,
        ):
            metrics.timed(
                database, "slot_wait_heavy", (time.perf_counter() - started) * 1000
            )
            self._local.heavy_slots.add(database)
            try:
                yield
            finally:
                try:
                    db = self.databases.get(database)
                    if db is not None:
                        db._checkpoint_heavy_idle()
                finally:
                    self._local.heavy_slots.remove(database)

    # -- routing ----------------------------------------------------------------------------------------------
    def database(self, name):
        try:
            return self.databases[name]
        except KeyError:
            raise StorageError(
                f"unknown database {name!r}; configured: {sorted(self.databases)}"
            ) from None

    def route(self, dataset):
        """Database name for a dataset id: the longest dotted prefix found in the routing registry.

        'cftc.disaggregated' -> routes['cftc.disaggregated'] or routes['cftc']. Tabular outputs carry a namespace
        ('clean.fred.brent_daily'): the full id is tried first, then the id without the namespace, then the
        namespace itself.
        """
        parts = dataset.split(".")
        candidates = [".".join(parts[:i]) for i in range(len(parts), 0, -1)]
        if parts[0] in set(self.settings.path_routes.values()) and len(parts) > 1:
            rest = parts[1:]
            candidates = (
                candidates[:-1]
                + [".".join(rest[:i]) for i in range(len(rest), 0, -1)]
                + candidates[-1:]
            )
        for key in candidates:
            if key in self.settings.routes:
                return self.settings.routes[key]
        raise StorageError(
            f'no storage route for dataset {dataset!r}: add its source to config/storage.json "routes"'
        )

    def database_for(self, dataset):
        return self.database(self.route(dataset))

    # -- access -----------------------------------------------------------------------------------------------
    def read(self, database):
        return self.database(database).read()

    def write(self, database, priority="normal", heavy=False, mark="data"):
        return self.database(database).write(priority=priority, heavy=heavy, mark=mark)

    @contextmanager
    def analytics(self, databases, heavy=False):
        """In-memory DuckDB with each named DuckDB database ATTACHed read-only under its own alias.

        Each database is attached as a snapshot (made under a brief shared lock, taken in sorted order), so the
        query holds no database lock while it runs and writers are not blocked by it. A database this process
        holds a write lease on must not be in an open transaction; its idle lease is released first.
        """
        names = sorted(set(databases))
        dbs = [self.database(n) for n in names]
        for db in dbs:
            if db.engine != "duckdb":
                raise StorageError(
                    f"{db.name} is not a DuckDB database; query it with storage.read()"
                )
            if self._local.open.get(db.name, [None, None])[1] == "write":
                raise StorageError(
                    f"analytics over {db.name} inside a write transaction of it"
                )
        # Finish cold schema checks before reserving the shared analytics slot.
        for db in dbs:
            db._ensure_schema(write=False, heavy=heavy)
        timeout = self.settings.lock_timeout
        with ExitStack() as stack:
            stack.enter_context(
                self._hold_slot(self.heavy_slots, timeout)
                if heavy
                else self._light_slot(timeout)
            )
            attach = []
            for db in dbs:
                with db._mutex:
                    closing = db._detach_idle_lease()
                db._close_lease(closing)
                snap = (
                    db._acquire_snapshot()
                )  # a busy lease of ours is handed over after its transaction
                if snap is not None:
                    stack.callback(db._release_snapshot, snap)
                    attach.append((db.name, snap.path))
                else:  # locked mode (or no clones): attach the file under its shared lock
                    started = time.perf_counter()
                    stack.enter_context(db.lock.shared(timeout))
                    metrics.timed(
                        db.name,
                        "lock_wait_read",
                        (time.perf_counter() - started) * 1000,
                        analytics=True,
                    )
                    attach.append((db.name, db.path))
            with self._attach_databases(attach, heavy=heavy) as con:
                started = time.perf_counter()
                try:
                    yield con
                finally:
                    metrics.timed(
                        "+".join(names),
                        "analytics",
                        (time.perf_counter() - started) * 1000,
                    )

    @contextmanager
    def _attach_databases(self, databases, *, heavy):
        s = self.settings
        s.temp_dir.mkdir(parents=True, exist_ok=True)
        config = {
            "temp_directory": str(s.temp_dir),
            "memory_limit": f"{(s.heavy_memory if heavy else s.light_memory) // 2**20}MiB",
            "threads": str(s.threads),
            "fsync_mode": s.fsync_mode.upper(),
        }
        with closing(connect_duckdb(":memory:", config=config)) as con:
            con.execute("SET TimeZone = 'UTC'")
            for name, path in databases:
                escaped = str(path).replace("'", "''")
                con.execute(f"ATTACH '{escaped}' AS {_quote(name)} (READ_ONLY)")
            yield con

    def migrate_all(self):
        for db in self.databases.values():
            db.migrate()

    def release(self):
        for db in self.databases.values():
            if db.engine == "duckdb":
                db.release()

    def status(self):
        out = {}
        for name, db in self.databases.items():
            wal = Path(str(db.path) + ".wal")
            out[name] = {
                "engine": db.engine,
                "path": str(db.path),
                "exists": db.path.exists(),
                "bytes": db.path.stat().st_size if db.path.exists() else 0,
                "wal_bytes": wal.stat().st_size if wal.exists() else 0,
                "writer_active": db.lock.writer_active()
                if db.engine == "duckdb"
                else None,
                "workload": db.spec.workload,
            }
        out["_slots"] = {
            "light_in_use": self.light_slots.in_use(),
            "heavy_in_use": self.heavy_slots.in_use(),
            "light_memory_mib": self.settings.light_memory // 2**20,
            "heavy_memory_mib": self.settings.heavy_memory // 2**20,
        }
        out["_storage"] = {
            "storage_dir": str(self.settings.storage_dir),
            "snapshot_mode": self.settings.snapshot_mode,
            "fsync_mode": self.settings.fsync_mode,
            "checkpoint_mb": self.settings.checkpoint_bytes / 1e6,
            "handover_checkpoint_mb": self.settings.handover_checkpoint_bytes / 1e6,
            "managed_dirs": [str(d) for d in self.settings.managed_dirs],
            "lock_dir": str(self.settings.lock_dir),
            "temp_dir": str(self.settings.temp_dir),
        }
        unavailable = []
        for d in self.settings.managed_dirs:
            try:
                check_managed_dir(d)
            except StorageUnavailable as exc:
                unavailable.append(str(exc))
        out["_storage"].update(available=not unavailable, problems=unavailable)
        return out


def for_root(root=None, layout=None, overrides=None, schema_dir=None):
    """The Storage of ``root`` (default: the production checkout root). Cached per process and root."""
    root = os.path.realpath(os.fspath(root or storage_config.production_root()))
    if layout is not None or overrides is not None or schema_dir is not None:
        return Storage(
            storage_config.for_root(root, layout=layout, overrides=overrides),
            schema_dir=schema_dir,
        )
    with _instances_lock:
        inst = _instances.get(root)
        if inst is None:
            inst = _instances[root] = Storage(storage_config.for_root(root))
        return inst


def release_all():
    """Close every idle lease and snapshot of this process (checkpoints WALs, releases locks)."""
    for db in list(_all_databases):
        if db.engine == "duckdb":
            try:
                db.release()
            except Exception:
                pass


atexit.register(release_all)


def reset_cache():
    """Forget cached Storage objects (tests that change the environment); their idle leases are released."""
    with _instances_lock:
        for inst in _instances.values():
            inst.release()
        _instances.clear()


__all__ = [
    "Storage",
    "Database",
    "StorageError",
    "SchemaError",
    "StorageUnavailable",
    "SnapshotUnsupported",
    "LockTimeout",
    "for_root",
    "reset_cache",
    "release_all",
    "clone_file",
    "collect_orphan_snapshots",
    "check_managed_dir",
]
