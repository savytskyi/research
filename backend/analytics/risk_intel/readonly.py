"""Read-only access to the options database of the storage layer for the risk screen (docs/storage.md).

The options stack's tables (portfolio_positions, portfolio_live_quotes, option_contracts, option_observations,
option_snapshot_runs, option_underlying_quotes and its copy of futures_contracts; options/storage_map.py) live in the
``options`` DuckDB database. ``open_readonly`` opens it read-only through ``storage.read`` and wraps the connection in
the options stack's sqlite3-style face (options/duck.py: named rows, fully fetched cursors, SQLite NULL ordering), so
the options readers (options.portfolio, options.analytics) run on it unchanged. Nothing can be written through it.

The connection is short-lived (one request) and must be closed: it holds the database's shared lock.
"""

from contextlib import ExitStack

import backend.storage as storage
from backend.markets.options.duck import Connection
from backend.storage.path_io import storage_root

DATABASE = "options"


class ReadOnlyConnection(Connection):
    """options.duck.Connection over a read-only storage connection; ``close()`` releases it and its lock."""

    def __init__(self, raw, stack):
        super().__init__(raw)
        self._stack = stack

    def table_exists(self, table):
        return bool(
            self.raw.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [table]
            ).fetchall()
        )

    def close(self):
        stack, self._stack = self._stack, None
        if stack is not None:
            stack.close()

    def __exit__(self, *exc):
        self.close()
        return False


def open_readonly(source, require_table=None):
    """Read-only connection to the options database of ``source``'s application root, or ``None`` when that database
    (or ``require_table`` in it) does not exist yet. A missing database file is never created."""
    st = storage.for_root(
        storage_root(source),
        overrides={"lock_timeout": 4, "read_idle_seconds": 0},
    )
    if not st.database(DATABASE).path.exists():
        return None
    stack = ExitStack()
    try:
        db = ReadOnlyConnection(stack.enter_context(st.read(DATABASE)), stack)
        if require_table and not db.table_exists(require_table):
            db.close()
            return None
        return db
    except BaseException:
        stack.close()
        raise
