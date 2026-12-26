"""A small sqlite3-style facade over the storage layer (docs/storage.md), for the energy catalog and the event database.

Both used to be SQLite files opened once per object (``store.db``). They now live in ``fundamentals.duckdb`` and,
as DuckDB locks a file against every other process while it is open, nothing may hold a connection between
operations. :class:`Database` keeps the familiar call shape without holding anything:

* ``db.execute(sql, params)`` opens a short-lived connection for that one statement (read-only for a query, one
  committed transaction for a change), fetches the whole result and closes it again;
* ``with db:`` opens ONE write transaction for the block (commit on success, rollback on any exception); every
  ``db.execute`` inside it, in this thread, joins it. Nested ``with db:`` joins the outer transaction;
* ``with db.reading():`` holds one read connection (one consistent snapshot) for a block of queries.

Rows are :class:`Row` objects: tuples that also support ``row['column']``, ``row.keys()`` and ``dict(row)``, like
``sqlite3.Row``. DECIMAL results (DuckDB types literals such as ``1.5`` as DECIMAL) come back as float.
Unsupported on purpose: ``executescript`` (schema lives in storage/schema/), ``lastrowid`` (use RETURNING).
"""

from contextlib import contextmanager, nullcontext
from decimal import Decimal
from pathlib import Path
import re
import threading

import backend.storage as storage
from backend.storage.sqlite_compat import BufferedCursor, Row, column_index

CATALOG = "energy.catalog"  # dataset ids, routed by config/storage.json (both to fundamentals.duckdb)
EVENTS = "events"
_QUERY = re.compile(
    r"^\s*(\(\s*)?(SELECT|WITH|PRAGMA|EXPLAIN|DESCRIBE|SHOW|VALUES|FROM|SUMMARIZE)\b",
    re.I,
)
_RETURNING = re.compile(r"\bRETURNING\b", re.I)


def is_query(sql):
    return bool(_QUERY.match(sql))


class Cursor(BufferedCursor):
    lastrowid = None

    def __iter__(self):
        while (row := self.fetchone()) is not None:
            yield row


def _plain(value):
    return float(value) if isinstance(value, Decimal) else value


def run(con, sql, params=()):
    """Execute one statement on a live DuckDB connection and return a fully fetched :class:`Cursor`."""
    result = con.execute(sql, list(params) if params is not None else [])
    description = result.description
    if description is None:
        return Cursor()
    rows = result.fetchall()
    if (
        not is_query(sql)
        and not _RETURNING.search(sql)
        and len(description) == 1
        and description[0][0] == "Count"
    ):
        return Cursor(rowcount=rows[0][0] if rows else -1)
    index = column_index(description)
    decimals = [
        i for i, d in enumerate(description) if str(d[1]).upper().startswith("DECIMAL")
    ]
    if decimals:
        rows = [
            tuple(_plain(v) if i in decimals else v for i, v in enumerate(r))
            for r in rows
        ]
    return Cursor([Row(r, index) for r in rows], description, len(rows))


class Connection:
    """sqlite3-style wrapper of one live DuckDB connection (inside ``st.read``/``st.write``)."""

    def __init__(self, con):
        self.con = con

    def execute(self, sql, params=()):
        return run(self.con, sql, params)

    def executemany(self, sql, seq):
        seq = [list(p) for p in seq]
        if seq:
            self.con.executemany(sql, seq)
        return Cursor()


class _Local(threading.local):
    def __init__(self):
        self.stack = []


class Database:
    """sqlite3.Connection-like access to one storage database; see the module docstring."""

    row_factory = None  # accepted and ignored: rows are always Row objects

    def __init__(self, root, dataset=CATALOG):
        """``dataset``: the dataset id whose database this is (``energy.catalog``, ``events``), resolved through the
        storage routing registry (config/storage.json, SR_STORAGE_ROUTE_*)."""
        self.root = Path(root)
        self.storage = storage.for_root(self.root)
        self.name = self.storage.route(dataset)
        self._local = _Local()

    def exists(self):
        """Whether the database file exists (readers report 'unavailable' instead of creating an empty one)."""
        return self.storage.database(self.name).path.exists()

    # -- connections ------------------------------------------------------------------------------------------
    @contextmanager
    def read(self, *, heavy=False, prefer_snapshot=False):
        """One read connection (a consistent snapshot); joins an open transaction of this thread."""
        with self.storage.database(self.name).read(
            heavy=heavy, prefer_snapshot=prefer_snapshot
        ) as con:
            yield Connection(con)

    @contextmanager
    def write(self, priority="normal", heavy=False):
        """One write transaction; nested use in the same thread joins the outer one."""
        with self.storage.write(self.name, priority=priority, heavy=heavy) as con:
            yield Connection(con)

    reading = read

    def __enter__(self):
        context = self.storage.write(self.name)
        context.__enter__()
        self._local.stack.append(context)
        return self

    def __exit__(self, kind, value, traceback):
        context = self._local.stack.pop()
        return context.__exit__(kind, value, traceback)

    @property
    def in_transaction(self):
        return bool(self._local.stack)

    # -- statements -------------------------------------------------------------------------------------------
    def execute(self, sql, params=()):
        if is_query(sql):
            with self.storage.read(
                self.name
            ) as con:  # reuses this thread's open transaction, if any
                return run(con, sql, params)
        with self.storage.write(self.name) as con:
            return run(con, sql, params)

    def executemany(self, sql, seq):
        with self.write() as con:
            return con.executemany(sql, seq)

    def executescript(self, script):
        raise NotImplementedError(
            "DDL belongs in storage/schema/<database>/<component>/NNNN_*.sql (docs/storage.md)"
        )

    def commit(self):
        """Statements outside ``with db:`` commit on their own; a ``with db:`` block commits when it ends."""

    def rollback(self):
        """Nothing to roll back outside ``with db:`` (each statement committed); inside, raise to roll back."""

    def close(self):
        """Nothing is held between operations."""


def catalog_database(root):
    """The fundamentals database facade of ``root``, or None when it has never been created."""
    db = Database(root)
    return db if db.exists() else None


@contextmanager
def catalog_snapshot(root, *, heavy=False):
    """Hold one read of the energy catalog for a whole API request: every Catalog/Events call inside joins it, so the
    request reads one committed snapshot. Nothing is held once the request returns."""
    db = catalog_database(root)
    with (
        db.storage.database(db.name).read(heavy=heavy)
        if db is not None
        else nullcontext()
    ):
        yield


def root_from_legacy_path(path, relative, *, temporary=None):
    """Application root for a former SQLite path.

    ``<root>/<relative>`` (e.g. ``<root>/data/events/events.sqlite3``) -> ``<root>``; a directory is a root; any other
    file path -> its parent directory, used as a self-contained root (tests and EVENTS_DB overrides);
    ``':memory:'`` -> a fresh temporary root (``temporary`` is called to create it).
    """
    if str(path) == ":memory:":
        return Path(temporary())
    path = Path(path).expanduser().absolute()
    parts = Path(relative).parts
    if path.parts[-len(parts) :] == parts:
        return Path(*path.parts[: -len(parts)])
    if path.is_dir():
        return path
    return path.parent
