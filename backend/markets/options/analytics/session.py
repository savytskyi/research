"""The connection object of one analytics request (or one test fixture) over an OptionsStore.

OptionsAnalytics and the analytics functions take a ``db`` with a sqlite3-like face (``db.execute(sql, params)``,
named rows; options/duck.py). A :class:`Session` is that object for requests that may also materialize derived
caches (snapshot catalog, gamma summaries/profiles/trace):

* reads run on ONE read-only connection of options.duckdb (shared lock), opened lazily on the first read and kept
  until the next write or :meth:`close` (opening a DuckDB connection costs tens of ms, so not per statement);
* ``with derived(db) as con:`` (or ``db.write(mark='derived')``) releases that read connection and runs one short
  write transaction whose commit touches only the ``derived`` commit marker, so materializing a cache never
  invalidates the web server's responses keyed on collected data (storage.engine.Database.write);
* sqlite3 compatibility for fixtures and one-off scripts: ``with db:`` is one write transaction of collected data
  (``mark='data'``); a lone INSERT/UPDATE/DELETE outside it runs in its own short write transaction.

``derived(con)`` on a plain options.duck.Connection (a caller's ``store.write()`` block, or the read-only connection
of risk_intel/readonly.py) yields that connection unchanged: inside a write it joins the caller's transaction, on a
read-only connection a cache write fails as it did on a read-only SQLite file.

The read connection holds the options database's shared lock: close the session at the end of the request.
``Session(store, hold=False)`` (jobs that interleave their own writes, e.g. volatility) closes it after every read
statement unless the statement runs inside a ``with session.reading():`` block, which keeps one connection for the
block.
"""

from contextlib import ExitStack, contextmanager
import re

from ..storage_map import IBKR, OPTIONS

_READ = re.compile(
    r"^\s*(SELECT|WITH|PRAGMA|DESCRIBE|SHOW|EXPLAIN|FROM|VALUES)\b", re.I
)


def _is_read(sql):
    return bool(_READ.match(sql)) and "RETURNING" not in sql.upper()


class Session:
    def __init__(self, store, database=OPTIONS, hold=True):
        self.store, self.database, self.hold = store, database, hold
        self._reading = 0  # depth of ``reading()`` blocks
        self._read = None  # (ExitStack, Connection)
        self._write = None  # Connection of the open write block
        self._entered = []  # context managers of nested ``with session:`` blocks

    # Connections ----------------------------------------------------------------------------------------------
    def _reader(self):
        if self._write is not None:
            return self._write
        if self._read is None:
            stack = ExitStack()
            try:
                con = stack.enter_context(self.store.read(self.database))
            except BaseException:
                stack.close()
                raise
            self._read = (stack, con)
        return self._read[1]

    def release(self):
        """Close the read connection (and its shared lock); the next read reopens one."""
        read, self._read = self._read, None
        if read is not None:
            read[0].close()

    close = release

    @contextmanager
    def reading(self):
        """Keep one read connection for the block (``hold=False`` sessions release it at the end)."""
        self._reading += 1
        try:
            yield self
        finally:
            self._reading -= 1
            if not self._reading and not self.hold:
                self.release()

    @contextmanager
    def write(self, mark="derived", priority="normal"):
        """One write transaction (joins an enclosing one of this session)."""
        if self._write is not None:
            yield self._write
            return
        self.release()
        with self.store.write(self.database, priority=priority, mark=mark) as con:
            self._write = con
            try:
                yield con
            finally:
                self._write = None

    @contextmanager
    def read_database(self, database):
        """A read-only connection to another database of the store (e.g. ibkr futures bars)."""
        if database == self.database:
            yield self._reader()
            return
        with self.store.read(database) as con:
            yield con

    # sqlite3-style surface --------------------------------------------------------------------------------------
    def execute(self, sql, params=None):
        if self._write is not None:
            return self._write.execute(sql, params)
        if _is_read(sql):
            cursor = self._reader().execute(sql, params)
            if not self.hold and not self._reading:
                self.release()
            return cursor
        with self.write(mark="data") as con:
            return con.execute(sql, params)

    def executemany(self, sql, seq):
        with self.write(mark="data") as con:
            con.executemany(sql, seq)

    def rows(self, sql, params=None):
        return [dict(r) for r in self.execute(sql, params)]

    def row(self, sql, params=None):
        row = self.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql, params=None):
        row = self.execute(sql, params).fetchone()
        return row[0] if row is not None else None

    def columns(self, table):
        with self.reading():
            return self._reader().columns(table)

    def df(self, sql, params=None):
        with self.reading():
            return self._reader().df(sql, params)

    @property
    def raw(self):
        return self._reader().raw

    def commit(self):
        pass

    def __enter__(self):
        cm = self.write(mark="data")
        cm.__enter__()
        self._entered.append(cm)
        return self

    def __exit__(self, *exc):
        return self._entered.pop().__exit__(*exc)


@contextmanager
def derived(db):
    """Write connection for a derived cache (see the module docstring)."""
    if isinstance(db, Session):
        with db.write(mark="derived") as con:
            yield con
    else:
        yield db


@contextmanager
def read_ibkr(db):
    """Read connection holding the ibkr tables (futures bars) for ``db``: a Session opens ibkr.duckdb; a plain
    connection is used as is (a combined connection whose search path includes ibkr, or None-safe callers)."""
    if isinstance(db, Session):
        with db.read_database(IBKR) as con:
            yield con
    else:
        yield db
