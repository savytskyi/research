"""Result buffering and SQLite-compatible NULL ordering for the DuckDB facades."""

NULL_ORDER = "SET default_null_order = 'nulls_first_on_asc_last_on_desc'"


class Row(tuple):
    """A result row: a tuple with sqlite3.Row-style access by column name (first column of that name wins)."""

    def __new__(cls, values, index):
        row = super().__new__(cls, values)
        row._index = index
        return row

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._index[key])
            except KeyError:
                raise IndexError(f"No item with that key: {key}") from None
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self._index)

    def get(self, key, default=None):
        return (
            tuple.__getitem__(self, self._index[key]) if key in self._index else default
        )


class BufferedCursor:
    """A fully fetched result (the connection that produced it is already closed)."""

    def __init__(self, rows=(), description=None, rowcount=-1):
        self._rows = list(rows)
        self._pos = 0
        self.description = description
        self.rowcount = rowcount

    def fetchone(self):
        if self._pos >= len(self._rows):
            return None
        self._pos += 1
        return self._rows[self._pos - 1]

    def fetchall(self):
        rows, self._pos = self._rows[self._pos :], len(self._rows)
        return rows

    def fetchmany(self, size=1):
        rows = self._rows[self._pos : self._pos + size]
        self._pos += len(rows)
        return rows


def column_index(description):
    """Map each column name to its first occurrence."""
    index = {}
    for i, column in enumerate(description or ()):
        index.setdefault(column[0], i)
    return index
