"""sqlite3-style access to tables that live in storage-layer DuckDB databases, without holding a connection.

Market Intelligence keeps its tables in two files (docs/storage.md): ``research.duckdb`` (schema
``market_intelligence``: drivers, developments, catalysts, scenarios, Hermes records, physical observations) and
``polymarket.duckdb`` (``pm_*`` and ``polymarket_contracts``). Market signals use ``research.duckdb`` (schema
``market_signals``). The modules were written against one SQLite connection (``db.execute(...).fetchall()``,
``row['col']``, ``with db:`` for a transaction); :class:`Db` keeps that interface on top of ``storage``:

* **Routing is explicit.** Each table is mapped to its database (and DuckDB schema) in a ``routes`` table given to
  :class:`Db`. A statement runs on the database of the tables it names; an unknown table goes to the default
  database.
* **No connection is held.** Outside a transaction every statement opens a short storage connection (``st.read`` or
  ``st.write``), fetches its whole result and closes it (opening a DuckDB file costs tens of milliseconds, so batch
  work belongs in a transaction). ``with db:`` is one transaction per database touched (reads included): it commits on
  normal exit and rolls back on an exception (nested ``with db:`` joins the outer one). There is no atomic
  commit across two databases: write to one database per transaction, and order cross-database steps so a retry
  repairs a partial run.
* **Cross-database reads are explicit and read-only.** A statement naming tables of two databases (e.g. Polymarket
  mappings joined to research drivers) runs on ``storage.analytics([...])`` with both files attached READ_ONLY; there
  is no cross-file foreign key. Such a read is refused inside a transaction that writes one of those databases (it
  would wait for its own lock), and writes naming two databases are refused.
* ``db.reading()`` opens one analytics connection for a whole read-only request (the API's read endpoints), with a
  temporary view per routed table so every unqualified query (single- or cross-database) works on it.

Results are materialized :class:`Row` objects that behave like ``sqlite3.Row`` (index, column name, ``keys()``,
``dict(row)``). NULL ordering follows SQLite (NULLs first ascending, last descending) so ORDER BY results are unchanged.
"""

from contextlib import ExitStack, contextmanager
from pathlib import Path
import re
import threading

from backend.storage import StorageError
from backend.storage.sqlite_compat import BufferedCursor, NULL_ORDER, Row, column_index

_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_STRINGS = re.compile(r"'(?:[^']|'')*'")
_WRITE = ("insert", "update", "delete", "replace", "create", "drop", "alter")


class Cursor(BufferedCursor):
    def __iter__(self):
        return iter(self.fetchall())


def _verb(sql):
    text = sql.lstrip()
    while text.startswith("--"):
        text = text.split("\n", 1)[1].lstrip() if "\n" in text else ""
    return text[:7].lower()


def is_write(sql):
    return _verb(sql).startswith(_WRITE)


def run(con, sql, params=None):
    """Execute on a raw DuckDB connection and return a materialized :class:`Cursor`."""
    result = con.execute(
        sql,
        list(params)
        if isinstance(params, tuple)
        else (params if params is not None else []),
    )
    verb = _verb(sql)
    if verb.startswith(("insert", "update", "delete")) and not re.search(
        r"\breturning\b", sql, re.I
    ):
        rows = result.fetchall()
        return Cursor(rowcount=int(rows[0][0]) if rows else 0)
    if result.description is None:
        return Cursor()
    index = column_index(result.description)
    rows = [Row(r, index) for r in result.fetchall()]
    return Cursor(
        rows,
        result.description,
        len(rows) if verb.startswith(("insert", "update", "delete")) else -1,
    )


class Connection:
    """sqlite3-style wrapper around a raw DuckDB connection whose transaction someone else owns."""

    def __init__(self, con):
        self.con = con

    def execute(self, sql, params=None):
        return run(self.con, sql, params)

    def executemany(self, sql, seq):
        total = 0
        for params in seq:
            total += max(run(self.con, sql, params).rowcount, 0)
        return Cursor(rowcount=total)


@contextmanager
def configured(con, search_path=None):
    """Apply SQLite-compatible NULL ordering (and a schema search path) to ``con`` for the block, then restore."""
    previous = con.execute(
        "SELECT current_setting('default_null_order'), current_setting('search_path')"
    ).fetchall()[0]
    con.execute(NULL_ORDER)
    if search_path:
        con.execute(f"SET search_path = '{search_path}'")
    try:
        yield Connection(con)
    finally:
        try:
            con.execute(f"SET default_null_order = '{previous[0]}'")
            con.execute(
                f"SET search_path = '{previous[1]}'"
                if previous[1]
                else "RESET search_path"
            )
        except Exception:
            pass  # the connection is being closed after a failure; nothing to restore


class _State(threading.local):
    def __init__(self):
        self.depth = 0  # nesting of ``with db:``
        self.stack = None  # ExitStack of the write transactions opened in the current ``with db:``
        self.open = {}  # database -> Connection written in the current ``with db:``
        self.heavy = False
        self.session = None  # Connection of db.reading()


class Db:
    """Tables of one feature routed to their storage databases; see the module docstring.

    ``routes``: {table: (database, schema)}; ``default``: (database, schema) for statements naming no routed table;
    ``priorities``: {database: writer priority} (e.g. Polymarket captures are 'urgent').
    """

    def __init__(self, storage, routes, default, priorities=None, readonly=False):
        self.storage = storage
        self.routes = dict(routes)
        self.default = default
        self.priorities = dict(priorities or {})
        self.readonly = readonly
        self._state = _State()
        schemas = {}
        for database, schema in [*self.routes.values(), default]:
            schemas.setdefault(database, [])
            if schema and schema not in schemas[database]:
                schemas[database].append(schema)
        self._search_path = {
            db: ",".join([*s, "main"]) if s else None for db, s in schemas.items()
        }

    # ------------------------------------------------------------------ routing
    def databases(self, sql):
        """Databases of the routed tables a statement names (the default database when it names none)."""
        words = set(_WORD.findall(_STRINGS.sub("''", sql)))
        found = {self.routes[w][0] for w in words if w in self.routes}
        return found or {self.default[0]}

    def database_of(self, table):
        return self.routes.get(table, self.default)[0]

    # ------------------------------------------------------------------ connections
    @contextmanager
    def connect(self, database, write=False):
        """A sqlite3-style Connection (raw DuckDB connection at ``.con``) to one database: inside ``with db:`` it is
        that block's transaction on the database; otherwise a short read, or (``write``) a short write transaction
        of its own."""
        state = self._state
        if database in state.open:
            yield state.open[database]
            return
        if state.depth and not self.readonly and state.session is None:
            yield self._transaction_connection(
                database
            )  # inside ``with db:``: part of its transaction
            return
        if write:
            self._check_writable()
            with self.storage.write(
                database, priority=self.priorities.get(database, "normal")
            ) as con:
                with configured(con, self._search_path.get(database)) as wrapped:
                    yield wrapped
        else:
            with self.storage.read(database) as con:
                with configured(con, self._search_path.get(database)) as wrapped:
                    yield wrapped

    def _check_writable(self):
        if self.readonly:
            raise StorageError("this Market Intelligence handle is read-only")
        if self._state.session is not None:
            raise StorageError(
                "cannot write inside db.reading() (a read-only analytics session)"
            )

    def _transaction_connection(self, database):
        state = self._state
        if database not in state.open:
            self._check_writable()
            raw = state.stack.enter_context(
                self.storage.write(
                    database,
                    priority=self.priorities.get(database, "normal"),
                    heavy=state.heavy,
                )
            )
            state.open[database] = state.stack.enter_context(
                configured(raw, self._search_path.get(database))
            )
        return state.open[database]

    @contextmanager
    def transaction(self, *, heavy=False):
        """Transaction block with optional heavy-slot admission (bulk derived writes)."""
        state = self._state
        if state.depth == 0:
            state.heavy = heavy
        with self:
            yield self

    @contextmanager
    def _analytics(self, databases):
        with self.storage.analytics(sorted(databases)) as con:
            con.execute(NULL_ORDER)
            for table, (database, schema) in self.routes.items():
                if database in databases:
                    con.execute(
                        f'CREATE TEMP VIEW "{table}" AS SELECT * FROM "{database}"."{schema or "main"}"."{table}"'
                    )
            yield Connection(con)

    @contextmanager
    def reading(self, databases=None):
        """One read-only connection for a block of reads: a plain storage read when every routed table is in one
        database, else an analytics connection with all routed databases attached."""
        state = self._state
        if state.session is not None:
            yield self
            return
        if state.depth:
            raise StorageError("db.reading() inside a write transaction")
        dbs = set(databases or {d for d, _ in self.routes.values()} | {self.default[0]})
        session = (
            self.connect(next(iter(dbs))) if len(dbs) == 1 else self._analytics(dbs)
        )
        with session as con:
            state.session = con
            try:
                yield self
            finally:
                state.session = None

    # ------------------------------------------------------------------ sqlite3-style API
    def execute(self, sql, params=None):
        state = self._state
        write = is_write(sql)
        if state.session is not None:
            if write:
                self._check_writable()
            return state.session.execute(sql, params)
        dbs = self.databases(sql)
        if len(dbs) > 1:
            if write:
                raise StorageError(
                    f"one statement cannot write to several databases ({', '.join(sorted(dbs))})"
                )
            if any(d in state.open for d in dbs):
                raise StorageError(
                    "cross-database read inside a transaction that writes one of the databases; "
                    "read before the transaction or query each database separately"
                )
            with self._analytics(dbs) as con:
                return con.execute(sql, params)
        database = next(iter(dbs))
        if state.depth and not self.readonly:
            # Inside ``with db:`` every statement of a database runs in that database's transaction (as in SQLite:
            # one consistent view, reads see the block's own writes).
            return self._transaction_connection(database).execute(sql, params)
        with self.connect(database, write=write) as con:
            return con.execute(sql, params)

    def executemany(self, sql, seq):
        with self:
            total = 0
            for params in seq:
                total += max(self.execute(sql, params).rowcount, 0)
        return Cursor(rowcount=total)

    def commit(self):
        """No-op: outside ``with db:`` each statement commits on its own; inside, the block commits on exit."""

    def rollback(self):
        """No-op: a failing ``with db:`` block rolls back by itself."""

    def close(self):
        """No-op: nothing is held between operations."""

    def __enter__(self):
        state = self._state
        if state.depth == 0:
            state.stack = ExitStack()
            state.open = {}
        state.depth += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        state = self._state
        state.depth -= 1
        if state.depth:
            return False
        stack, state.stack, state.open, state.heavy = state.stack, None, {}, False
        stack.__exit__(exc_type, exc, tb)
        return False


# ---------------------------------------------------------------------------- legacy paths
def root_from_legacy_path(path, relative):
    """Application root of a legacy SQLite path ``<root>/<relative>`` (e.g. MARKET_INTELLIGENCE_DB), else None.

    The storage layer addresses databases per application root, never per file, so a legacy file path can only
    select a root. A path that is not ``<root>/<relative>`` (a custom file name or directory) names no root and is
    ignored by the callers.
    """
    if not path:
        return None
    path = Path(path).expanduser()
    rel = Path(relative)
    if path.parts[-len(rel.parts) :] != rel.parts:
        return None
    root = path
    for _ in rel.parts:
        root = root.parent
    return root
