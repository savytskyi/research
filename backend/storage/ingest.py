"""Batched, idempotent ingestion into DuckDB tables, with checkpoints committed atomically alongside the data.

``upsert(con, table, frame, keys)`` stages a whole batch (pandas or Arrow) in one statement and removes rows that
repeat a key within the batch. Identical repeats are simply dropped. Repeats of one key with *different* values
are a re-observation of the same identity inside one batch: the *last* one (by batch position) wins, as with the
former CSV merge, and they are counted in ``Result.conflicts`` and logged; ``strict=True`` refuses them instead.
Keys must therefore name the full identity (capture/run, instrument, observation time ...): two distinct snapshots
never share a key, so they are never merged. The batch is then applied with two set-based statements:

* rows whose key is new are inserted;
* rows whose key exists are updated only if a compared column actually differs (``IS DISTINCT FROM``, so NULL vs
  value is a change and NULL vs NULL is not; NaN, 0 and NULL stay distinct values).

Re-ingesting the same batch therefore changes nothing and reports zero new/revised rows. ``insert_new`` is the
append-only variant for immutable observations (options captures): existing keys are left untouched.

``stream(...)`` splits a large import into bounded transactions (rows and seconds), each committing its data
*and* the dataset checkpoint together, releasing the database between batches and letting queued urgent writers
go first. An interruption loses at most the batch in flight; ``get_checkpoint`` tells the caller where to resume.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import itertools
import json
import logging
from contextlib import nullcontext
import time

import pyarrow as pa

from . import metrics
from .engine import one

_staging_counter = itertools.count()
log = logging.getLogger(__name__)


def _q(name):
    return '"' + str(name).replace('"', '""') + '"'


@dataclass
class Result:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    duplicates_dropped: int = 0
    conflicts: int = (
        0  # repeated keys in one batch whose values differed (the last one was kept)
    )
    batches: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def received(self):
        return self.inserted + self.updated + self.unchanged

    def __iadd__(self, other):
        self.inserted += other.inserted
        self.updated += other.updated
        self.unchanged += other.unchanged
        self.duplicates_dropped += other.duplicates_dropped
        self.conflicts += other.conflicts
        self.batches += other.batches
        return self


def _as_arrow(frame):
    if isinstance(frame, pa.Table):
        return frame
    import pandas as pd

    if isinstance(frame, pd.DataFrame):
        return pa.Table.from_pandas(frame, preserve_index=False)
    if isinstance(frame, list):
        # Arrow infers columns from row one. Omitted fields would either be
        # discarded or overwrite prior values with NULL depending on row order.
        if frame:
            columns = frame[0].keys()
            if any(row.keys() != columns for row in frame):
                raise ValueError("inconsistent columns in batch; use explicit nulls")
        return pa.Table.from_pylist(frame)
    raise TypeError(f"unsupported batch type {type(frame).__name__}")


def table_columns(con, table):
    schema, _, name = table.rpartition(".")
    rows = con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = ? "
        + ("AND table_schema = ? " if schema else "")
        + "ORDER BY ordinal_position",
        [name, schema] if schema else [name],
    ).fetchall()
    if not rows:
        raise ValueError(f"table {table} does not exist")
    return [r[0] for r in rows]


def _stage(con, frame, keys, strict=False, table=None):
    """Register the batch and create a deduplicated temp staging table; returns (name, columns, dropped, conflicts).

    Positions come from an explicit column, so "last occurrence wins" holds however DuckDB parallelises the scan."""
    data = _as_arrow(frame)
    missing = [k for k in keys if k not in data.column_names]
    if missing:
        raise ValueError(f"batch lacks key columns {missing}")
    if "_pos" in data.column_names:
        raise ValueError("batch column name _pos is reserved")
    view = f"_batch_{next(_staging_counter)}"
    stage = f"_stage_{next(_staging_counter)}"
    con.register(
        view, data.append_column("_pos", pa.array(range(data.num_rows), pa.int64()))
    )
    try:
        key_list = ", ".join(_q(k) for k in keys)
        null_keys = one(
            con,
            f"SELECT count(*) FROM {view} WHERE "
            + " OR ".join(f"{_q(k)} IS NULL" for k in keys),
        )[0]
        if null_keys:
            raise ValueError(
                f"{null_keys} batch rows have a NULL key column ({', '.join(keys)})"
            )
        values = [c for c in data.column_names if c not in keys]
        conflicts = 0
        if one(con, f"SELECT count(*) - count(DISTINCT ({key_list})) FROM {view}")[0]:
            # Wrap a single value column in a 2-field tuple so DuckDB does not
            # collapse NULL vs non-NULL as scalar COUNT(DISTINCT col).
            distinct_expr = (
                f"({_q(values[0])}, 1)"
                if len(values) == 1
                else f"({', '.join(_q(c) for c in values)})"
            )
            distinct_rows = f"count(DISTINCT {distinct_expr})" if values else "1"
            found = con.execute(
                f"SELECT {key_list}, count(*) AS n FROM {view} GROUP BY ALL "
                f"HAVING count(*) > 1 AND {distinct_rows} > 1 LIMIT 3"
            ).fetchall()
            if found:
                conflicts = one(
                    con,
                    f"SELECT count(*) FROM (SELECT {key_list} FROM {view} GROUP BY ALL "
                    f"HAVING count(*) > 1 AND {distinct_rows} > 1)",
                )[0]
                message = (
                    f"{table or 'batch'}: {conflicts} key(s) repeated with different values in one batch "
                    f"(keys {keys}; e.g. {[r[:-1] for r in found]})"
                )
                if strict:
                    raise ValueError(message)
                log.warning("%s; the last occurrence was kept", message)
        con.execute(
            f"CREATE TEMP TABLE {stage} AS SELECT * EXCLUDE (_pos) FROM {view} "
            f"QUALIFY row_number() OVER (PARTITION BY {key_list} ORDER BY _pos DESC) = 1"
        )
        dropped = data.num_rows - one(con, f"SELECT count(*) FROM {stage}")[0]
    finally:
        con.unregister(view)
    return stage, list(data.column_names), dropped, conflicts


def upsert(con, table, frame, keys, compare=None, insert_only=False, strict=False):
    """Apply one batch to ``table`` inside the caller's transaction; returns a Result.
    ``strict``: refuse a batch that repeats a key with different values (instead of keeping the last one)."""
    keys = list(keys)
    frame = _as_arrow(frame)
    if frame.num_rows == 0:
        return Result(batches=1)
    stage, columns, dropped, conflicts = _stage(
        con, frame, keys, strict=strict, table=table
    )
    try:
        target_cols = table_columns(con, table)
        unknown = [c for c in columns if c not in target_cols]
        if unknown:
            raise ValueError(f"{table} has no columns {unknown}")
        values = [c for c in columns if c not in keys]
        compare = [
            c for c in (compare if compare is not None else values) if c in columns
        ]
        join = " AND ".join(f"t.{_q(k)} = s.{_q(k)}" for k in keys)
        total = one(con, f"SELECT count(*) FROM {stage}")[0]
        existing = one(
            con,
            f"SELECT count(*) FROM {stage} s WHERE EXISTS "
            f"(SELECT 1 FROM {table} t WHERE {join})",
        )[0]
        changed = 0
        if existing and values and not insert_only:
            differs = (
                " OR ".join(f"t.{_q(c)} IS DISTINCT FROM s.{_q(c)}" for c in compare)
                or "FALSE"
            )
            changed = one(
                con,
                f"SELECT count(*) FROM {stage} s JOIN {table} t ON {join} "
                f"WHERE {differs}",
            )[0]
            if changed:
                assignments = ", ".join(f"{_q(c)} = s.{_q(c)}" for c in values)
                con.execute(
                    f"UPDATE {table} AS t SET {assignments} FROM {stage} AS s WHERE {join} AND ({differs})"
                )
        col_list = ", ".join(_q(c) for c in columns)
        con.execute(
            f"INSERT INTO {table} ({col_list}) SELECT {col_list} FROM {stage} s "
            f"WHERE NOT EXISTS (SELECT 1 FROM {table} t WHERE {join})"
        )
        metrics.rows(
            inserted=total - existing,
            updated=changed,
            unchanged=existing - changed,
            duplicates=dropped,
            conflicts=conflicts,
            batch_rows=total,
        )
        return Result(
            inserted=total - existing,
            updated=changed,
            unchanged=existing - changed,
            duplicates_dropped=dropped,
            conflicts=conflicts,
            batches=1,
        )
    finally:
        con.execute(f"DROP TABLE IF EXISTS {stage}")


def insert_new(con, table, frame, keys):
    """Append-only: insert rows whose key is new, never modify an existing row."""
    return upsert(con, table, frame, keys, insert_only=True)


# -- checkpoints ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Checkpoint:
    dataset: str
    scope: str
    cursor: object
    rows_committed: int
    batches_committed: int
    mode: str
    complete: bool
    run_id: str
    updated_at: object


def get_checkpoint(con, dataset, scope=""):
    row = one(
        con,
        "SELECT dataset, scope, cursor, rows_committed, batches_committed, mode, complete, run_id, "
        "updated_at FROM _ingest_checkpoints WHERE dataset = ? AND scope = ?",
        [dataset, scope],
    )
    if row is None:
        return None
    cursor = json.loads(row[2]) if isinstance(row[2], str) else row[2]
    return Checkpoint(
        row[0], row[1], cursor, row[3], row[4], row[5], row[6], row[7], row[8]
    )


def set_checkpoint(
    con,
    dataset,
    cursor,
    scope="",
    rows=0,
    mode="incremental",
    complete=False,
    run_id=None,
):
    """Advance a checkpoint inside the caller's transaction (commit it together with the data it describes)."""
    con.execute(
        "INSERT INTO _ingest_checkpoints (dataset, scope, cursor, rows_committed, batches_committed, mode, complete, "
        "run_id, updated_at) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?) ON CONFLICT (dataset, scope) DO UPDATE SET "
        "cursor = excluded.cursor, rows_committed = _ingest_checkpoints.rows_committed + excluded.rows_committed, "
        "batches_committed = _ingest_checkpoints.batches_committed + 1, mode = excluded.mode, "
        "complete = excluded.complete, run_id = excluded.run_id, updated_at = excluded.updated_at",
        [
            dataset,
            scope,
            json.dumps(cursor, default=str, sort_keys=True),
            int(rows),
            mode,
            bool(complete),
            run_id,
            datetime.now(timezone.utc),
        ],
    )


def checkpoints(con, dataset=None):
    sql = (
        "SELECT dataset, scope, cursor, rows_committed, batches_committed, mode, complete, run_id, updated_at "
        "FROM _ingest_checkpoints"
    )
    rows = con.execute(
        sql + (" WHERE dataset = ?" if dataset else "") + " ORDER BY dataset, scope",
        [dataset] if dataset else [],
    ).fetchall()
    return [
        Checkpoint(
            r[0], r[1], json.loads(r[2]) if isinstance(r[2], str) else r[2], *r[3:]
        )
        for r in rows
    ]


# -- bounded streaming ----------------------------------------------------------------------------------------
def _chunks(frame, max_rows):
    data = _as_arrow(frame)
    if data.num_rows <= max_rows:
        yield data
        return
    for offset in range(0, data.num_rows, max_rows):
        yield data.slice(offset, max_rows)


def stream(
    database,
    dataset,
    batches,
    apply,
    *,
    scope="",
    priority="bulk",
    mode="backfill",
    run_id=None,
    max_rows=None,
    max_seconds=None,
    heavy=True,
    on_commit=None,
):
    """Commit ``batches`` in bounded transactions; returns the summed Result.

    ``batches`` yields ``(cursor, frame)``: the frame's rows, and the checkpoint cursor that is true once they are
    committed (``cursor=None`` on a sub-batch means "do not advance yet"). ``apply(con, frame) -> Result`` writes
    the rows (usually ``upsert``/``insert_new``). Each transaction applies at most ``max_rows`` rows (this bounds
    how long it holds the database writer), and buffered rows are committed at least every ``max_seconds`` while
    the producer is slow (bounding what an interruption can lose). Between transactions the database is released
    so readers, urgent writers and other processes get their turn. A final ``(cursor, None)`` marks completion. The heavy-import slot is held for the
    whole stream (limits simultaneous heavy imports machine-wide); database locks are held per batch only.
    """
    settings = database.storage.settings
    max_rows = int(max_rows or settings.batch_rows)
    max_seconds = float(
        max_seconds if max_seconds is not None else settings.batch_seconds
    )
    total = Result()
    with database.storage._heavy_slot(database.name) if heavy else nullcontext():
        pending = []  # (cursor, chunk) awaiting commit
        pending_rows = 0
        uncounted = (
            0  # rows committed in sub-batches that could not advance the cursor yet
        )

        def flush(final_cursor=None, complete=False):
            nonlocal pending, pending_rows, uncounted
            if not pending and final_cursor is None:
                return
            started = time.monotonic()
            with database.write(priority=priority, heavy=heavy) as con:
                result = Result()
                cursor = None
                for chunk_cursor, chunk in pending:
                    result += apply(con, chunk)
                    if chunk_cursor is not None:
                        cursor = chunk_cursor
                if final_cursor is not None:
                    cursor = final_cursor
                written = result.inserted + result.updated
                if cursor is not None or complete:
                    set_checkpoint(
                        con,
                        dataset,
                        cursor,
                        scope=scope,
                        rows=written + uncounted,
                        mode=mode,
                        complete=complete,
                        run_id=run_id,
                    )
                    advanced = True
                else:
                    advanced = False
            uncounted = 0 if advanced else uncounted + written
            result.batches = 1
            result.extra["seconds"] = time.monotonic() - started
            total.__iadd__(result)
            if on_commit:
                on_commit(cursor, result)
            pending, pending_rows = [], 0

        batch_started = None
        for cursor, frame in batches:
            if frame is None:
                flush(final_cursor=cursor, complete=True)
                continue
            for chunk in _chunks(frame, max_rows):
                if pending_rows + chunk.num_rows > max_rows and pending:
                    flush()
                pending.append((None, chunk))
                pending_rows += chunk.num_rows
                batch_started = batch_started or time.monotonic()
            pending[-1] = (cursor, pending[-1][1])
            if pending_rows >= max_rows or (
                batch_started and time.monotonic() - batch_started >= max_seconds
            ):
                flush()
                batch_started = None
        flush()
    return total
