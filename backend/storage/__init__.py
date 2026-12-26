"""Storage layer: several DuckDB databases (one per data domain/workload) plus system.sqlite.

    import storage
    st = storage.for_root(root)                 # all databases of an application root
    st.route('cftc.disaggregated')              # -> 'positioning' (config/storage.json)
    with st.write('options', priority='urgent') as con: ...
    with st.read('positioning') as con: ...
    with st.analytics(['options', 'ibkr']) as con: ...

See docs/storage.md for the layout, transaction model and writer coordination.
"""

from .engine import (
    Database,
    ReadOnlyStorage,
    SchemaError,
    SchemaPending,
    SnapshotUnsupported,
    Storage,
    StorageError,
    StorageUnavailable,
    for_root,
    release_all,
    reset_cache,
)
from .locks import LockTimeout

__all__ = [
    "Database",
    "LockTimeout",
    "ReadOnlyStorage",
    "SchemaError",
    "SchemaPending",
    "SnapshotUnsupported",
    "Storage",
    "StorageError",
    "StorageUnavailable",
    "for_root",
    "release_all",
    "reset_cache",
]
