"""Store append-only historical vintages with conservative timestamp bounds."""

from datetime import date, datetime, timedelta, timezone

from backend.common.timestamp import timestamp as timestamp


def date_bound(value, *, latest):
    day = datetime.combine(date.fromisoformat(value), datetime.min.time(), timezone.utc)
    return day + timedelta(hours=36 if latest else -14)


VINTAGE_BATCH_ROWS = 20_000


_VINTAGE_COLUMNS = (
    "series_id",
    "period",
    "value",
    "original_value",
    "unit",
    "availability_date",
    "valid_through_date",
    "availability_quality",
    "source_dataset",
    "retrieved_at",
    "raw_path",
    "raw_sha256",
    "content_hash",
    "publication_date",
)


def _insert_vintages(db, staged, batch_rows=None, *, extra_columns=()):
    """Insert new vintage rows (dedupe on the unique content_hash) in bounded, set-based transactions.

    Each batch is one transaction: stage the rows, insert those whose content_hash is not stored yet. A crash between
    batches keeps the committed ones; the caller records vintage_checks only after every batch, so the next run
    re-imports the whole payload and the content_hash anti-join makes that idempotent. Bulk priority: urgent writers
    of fundamentals go first, and nobody waits longer than one batch (~0.1-1 s)."""
    import pandas as pd

    batch_rows = batch_rows or VINTAGE_BATCH_ROWS
    vintage_columns = (*_VINTAGE_COLUMNS, *extra_columns)
    added = 0
    for start in range(0, len(staged), batch_rows):
        frame = pd.DataFrame(
            staged[start : start + batch_rows], columns=vintage_columns
        )
        frame["value"] = frame["value"].astype("float64")
        # Large publisher matrices need the batch memory budget on a populated
        # catalog. The unique index handles retries without hashing the entire
        # historical archive for each batch.
        with db.write(priority="bulk", heavy=bool(extra_columns)) as connection:
            con = connection.con
            con.register("_vintage_batch", frame)
            columns = ", ".join(vintage_columns)
            inserted = con.execute(
                f"INSERT INTO historical_vintages ({columns}, revision_date) "
                f"SELECT DISTINCT ON (b.content_hash) {', '.join('b.' + c for c in vintage_columns)}, "
                "NULL FROM _vintage_batch b "
                "ON CONFLICT (content_hash) DO NOTHING"
            ).fetchone()
            # A failed transaction releases the registered frame with its
            # connection. Unregister only on success to keep the original error.
            con.unregister("_vintage_batch")
        added += int(inserted[0]) if inserted else 0
    return added
