"""Per-run normalization counts, including revisions, never cumulative totals.

Reads sync_runs of the energy catalog (fundamentals.duckdb; formerly data/energy/catalog.sqlite3)."""

from .db import Database


def _catalog(root):
    db = Database(root)
    return db if db.exists() else None


def watermark(root):
    db = _catalog(root)
    if db is None:
        return 0
    with db.read() as con:
        return con.execute("SELECT COALESCE(MAX(id),0) FROM sync_runs").fetchone()[0]


def report(root, after):
    db = _catalog(root)
    if db is None:
        return []
    with db.read() as con:
        return [
            dict(r)
            for r in con.execute(
                """SELECT source,
            SUM(COALESCE(inserted,0)) inserted, SUM(COALESCE(revised,0)) revised,
            SUM(CASE WHEN status='error' THEN 1 ELSE 0 END) failures,
            string_agg(DISTINCT CASE WHEN status!='ok' THEN status || ': ' || COALESCE(detail,'') END, ',') detail
            FROM sync_runs WHERE id>? GROUP BY source ORDER BY source""",
                (after,),
            )
        ]
