"""A thin sqlite3-style face over a short-lived DuckDB connection, for the options/futures code ported from SQLite.

``OptionsStore.read()`` / ``OptionsStore.write()`` yield a :class:`Connection`. It is the DuckDB connection of that one
read or transaction (opened by the storage layer, closed at the end of the block), with three conveniences the
ported code relies on:

* ``execute(sql, params)`` returns a fully fetched :class:`Cursor`, so several statements can be interleaved while
  iterating a result (DuckDB reuses one result per connection) and ``register()`` is never blocked by a half-read
  result; ``rowcount`` is set for INSERT/UPDATE/DELETE;
* rows are :class:`Row` objects: positional like DuckDB tuples and by column name like ``sqlite3.Row``
  (``row['strike']``, ``dict(row)``, ``tuple(row)``);
* NULLs sort first ascending and last descending, as in SQLite (``SET default_null_order``), so ``ORDER BY`` results
  are unchanged by the port.

Transactions belong to the enclosing ``store.write()`` block: ``with con:`` and ``commit()`` are no-ops kept for code
written against sqlite3, and there is no ``lastrowid`` (use ``INSERT ... RETURNING id``). ``con.raw`` is the DuckDB
connection itself (pass it to ``storage.ingest``). The SQL is DuckDB's: quote the reserved column name ``"right"``
unless it is qualified (``c.right``), ``IS NOT`` between values is ``IS DISTINCT FROM``, ``/`` of integers is real
division, ``strftime(fmt, t)`` is ``strftime(t::TIMESTAMP, fmt)``.
"""

import re

from backend.storage.sqlite_compat import BufferedCursor, NULL_ORDER, column_index

_DML = re.compile(r"^\s*(INSERT|UPDATE|DELETE)\b", re.I)


class Row:
    """A result row: ``row[0]``, ``row['name']``, ``dict(row)``, ``tuple(row)``, ``row.keys()``."""

    __slots__ = ("_values", "_index")

    def __init__(self, values, index):
        self._values = tuple(values)
        self._index = index

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return self._values[self._index[key]]
            except KeyError:
                raise IndexError(f"no such column: {key}") from None
        return self._values[key]

    def get(self, key, default=None):
        index = self._index.get(key)
        return default if index is None else self._values[index]

    def keys(self):
        return list(self._index)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        if isinstance(other, Row):
            return self._values == other._values
        if isinstance(other, tuple):
            return self._values == other
        return NotImplemented

    def __hash__(self):
        return hash(self._values)

    def __repr__(self):
        return f"Row({dict(zip(self._index, self._values))!r})"


class Cursor(BufferedCursor):
    def __init__(self, raw, sql):
        description = raw.description
        dml = bool(_DML.match(sql)) and "RETURNING" not in sql.upper()
        if dml:
            rows = raw.fetchall()
            count = rows[0][0] if rows else None
            super().__init__(rowcount=int(count) if count is not None else 0)
        else:
            index = column_index(description)
            rows = (Row(row, index) for row in raw.fetchall()) if description else ()
            super().__init__(rows, description)

    def __iter__(self):
        return iter(self.fetchall())


class Connection:
    """sqlite3-style wrapper of one DuckDB connection (see the module docstring)."""

    def __init__(self, raw):
        self.raw = raw
        raw.execute(NULL_ORDER)

    def execute(self, sql, params=None):
        if params is None:
            params = []
        elif not isinstance(params, dict):
            params = list(params)
        return Cursor(self.raw.execute(sql, params), sql)

    def executemany(self, sql, seq):
        seq = [list(p) for p in seq]
        if seq:
            self.raw.executemany(sql, seq)

    def df(self, sql, params=None):
        return self.raw.execute(sql, list(params or [])).df()

    def rows(self, sql, params=None):
        """[dict] of every row."""
        return [dict(r) for r in self.execute(sql, params)]

    def row(self, sql, params=None):
        """The first row as a dict, or None."""
        row = self.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def scalar(self, sql, params=None):
        row = self.execute(sql, params).fetchone()
        return row[0] if row is not None else None

    def columns(self, table):
        return [
            r[0]
            for r in self.raw.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
                [table],
            ).fetchall()
        ]

    # sqlite3 compatibility: the transaction is the enclosing store.write() block.
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def commit(self):
        pass

    def close(self):
        pass  # the storage layer closes the connection at the end of its block

    def __getattr__(self, name):
        return getattr(self.raw, name)


def quote(name):
    return '"' + str(name).replace('"', '""') + '"'


_READ = re.compile(r"^\s*(SELECT|WITH|PRAGMA|DESCRIBE|SHOW|EXPLAIN|FROM)\b", re.I)


class OneShot:
    """sqlite3-connection look-alike over an OptionsStore where every statement runs in its own short read (SELECT)
    or write transaction (anything else, or a statement with RETURNING). For tests and one-off scripts only: jobs
    group their statements in one ``store.write()`` block. ``with oneshot:`` is a no-op."""

    def __init__(self, store, database="options", priority="normal"):
        self.store, self.database, self.priority = store, database, priority

    def execute(self, sql, params=None):
        if _READ.match(sql) and "RETURNING" not in sql.upper():
            with self.store.read(self.database) as con:
                return con.execute(sql, params)
        with self.store.write(self.database, priority=self.priority) as con:
            return con.execute(sql, params)

    def executemany(self, sql, seq):
        with self.store.write(self.database, priority=self.priority) as con:
            con.executemany(sql, seq)

    def scalar(self, sql, params=None):
        row = self.execute(sql, params).fetchone()
        return row[0] if row is not None else None

    def rows(self, sql, params=None):
        return [dict(r) for r in self.execute(sql, params)]

    def row(self, sql, params=None):
        row = self.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def commit(self):
        pass

    def close(self):
        pass
