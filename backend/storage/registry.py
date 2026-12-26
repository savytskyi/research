"""Dataset registry lookups that need no dataframe library: the web server's navigation list starts a process for them."""

from .engine import one


def registry_exists(con):
    return (
        one(
            con,
            "SELECT 1 FROM information_schema.tables WHERE table_name = '_datasets'",
        )
        is not None
    )


def snapshot_paths(storage, prefix, databases=None):
    """List current snapshot paths without loading immutable edition metadata."""
    out = []
    for name in databases if databases is not None else storage.databases:
        db = storage.database(name)
        if db.engine != "duckdb" or not db.path.exists():
            continue
        with db.read() as con:
            if registry_exists(con):
                out.extend(
                    path
                    for (path,) in con.execute(
                        """
                    SELECT coalesce(legacy_path, '') FROM _datasets
                    WHERE kind = 'snapshot' AND starts_with(coalesce(legacy_path, ''), ?)
                """,
                        [prefix],
                    ).fetchall()
                )
    return sorted(out)
