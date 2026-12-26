"""Batched ingestion of large Energy snapshots. Publication stays at its old cutoff
until every batch of an interrupted snapshot has been recovered.
"""

import hashlib
from pathlib import Path
from time import monotonic

import pyarrow as pa
import pyarrow.compute as pc

from backend.common.file_lock import locked
from backend.storage import ingest as storage_ingest
from backend.storage.locks import LockTimeout
from backend.storage.path_io import read_data_bytes
from .models import digest
from .store_ingest import (
    WITHDRAWN_METADATA,
    _INCOMING,
    _memory_exhausted,
    _transaction_cause,
    archive_input,
    read_raw_archive,
    utc_now,
)
from .vintage_store import timestamp

BATCH_ROWS = 8192
ENTSOG_DIFF_SERIES = 128
APPLYING = "applying"
_WITHDRAWALS = pa.schema([*list(_INCOMING)[1:], ("supersedes", pa.int64())])


def ingest_snapshot(store, source, dataset, loader, input_path, upstream_success_at):
    """Finish an interrupted snapshot from its immutable archive before accepting a new one."""
    lock = (
        "energy-comtrade-ingest" if source == "UN Comtrade" else "energy-entsog-ingest"
    )
    with locked(store.root, lock):
        run = None
        started_at = utc_now()
        try:
            pending = store.db.execute(
                """SELECT r.id, r.input_sha256, a.archive_path FROM sync_runs r
                   JOIN raw_inputs a ON a.sha256=r.input_sha256
                   WHERE r.source=? AND r.dataset=? AND r.status=? ORDER BY r.id DESC LIMIT 1""",
                [source, dataset, APPLYING],
            ).fetchone()
            content = read_data_bytes(input_path)
            acquired_at = utc_now()
            raw_hash = hashlib.sha256(content).hexdigest()
            source_path = str(Path(input_path).relative_to(store.root))
            if pending:
                run, pending_hash, archive = pending
                if pending_hash != raw_hash:
                    # The immutable predecessor can be hundreds of MiB.
                    # Release the newer input until the predecessor is applied.
                    del content
                    archived_content = read_raw_archive(store.root, archive)
                    archive_read_at = utc_now()
                    if hashlib.sha256(archived_content).hexdigest() != pending_hash:
                        raise ValueError(
                            f"{source} recovery archive checksum mismatch: {archive}"
                        )
                    _normalize(
                        store,
                        source,
                        dataset,
                        loader,
                        archived_content,
                        run,
                        archive_read_at,
                        pending_hash,
                        archive,
                        source_path,
                    )
                    del archived_content
                    run = None
                    content = read_data_bytes(input_path)
                    acquired_at = utc_now()
                    raw_hash = hashlib.sha256(content).hexdigest()
            if run is None:
                # Archive and validate before marking any stored reporter data as in flight.
                archive = archive_input(store.root, content)
                with store.db.write(priority="background") as con:
                    run = con.execute(
                        """INSERT INTO sync_runs(source,dataset,started_at,status,upstream_success_at)
                           VALUES (?,?,?,?,?) RETURNING id""",
                        [source, dataset, started_at, "running", upstream_success_at],
                    ).fetchone()[0]
            _normalize(
                store,
                source,
                dataset,
                loader,
                content,
                run,
                acquired_at,
                raw_hash,
                archive,
                source_path,
            )
            return True
        except Exception as exc:
            cause = _transaction_cause(exc)
            detail = f"{type(cause).__name__}: {cause}"
            print(f"{source}/{dataset}: {detail[:300]}", flush=True)
            try:
                if run is not None and not isinstance(cause, LockTimeout):
                    with store.db.write(priority="background") as con:
                        con.execute(
                            """UPDATE sync_runs SET detail=?,
                               status=CASE WHEN status=? THEN status ELSE 'error' END,
                               finished_at=CASE WHEN status=? THEN NULL ELSE ? END WHERE id=?""",
                            [detail, APPLYING, APPLYING, utc_now(), run],
                        )
            except LockTimeout:
                # A committed batch already marked the run as applying. The next
                # attempt can recover it even if the diagnostic write is busy.
                pass
            return False


def _normalize(
    store,
    source,
    dataset,
    loader,
    content,
    run,
    acquired_at,
    raw_hash,
    archive,
    source_path,
):
    started = monotonic()
    store.db.storage.database(store.db.name).release()
    plan = store._prepare(source, loader(content))
    if not plan["series"]:
        raise ValueError("Empty source snapshot; refusing to erase existing data")
    validated_at = max(acquired_at, utc_now(), key=timestamp)
    series = pa.Table.from_pylist(plan["series"])
    incoming = plan["incoming"]
    new_series, changed, gone = _diff(store.db, source, dataset, series, incoming)

    with store.db.write(priority="background") as con:
        con.execute("INSERT OR IGNORE INTO sources(id) VALUES (?)", [source])
        con.execute(
            "INSERT OR IGNORE INTO raw_inputs VALUES (?,?,?,?)",
            [raw_hash, archive, source_path, acquired_at],
        )
        con.execute(
            "UPDATE sync_runs SET status=?,input_sha256=?,"
            "input_acquired_at=CASE WHEN status=? THEN input_acquired_at ELSE ? END,"
            "input_validated_at=COALESCE(input_validated_at,?),detail=NULL WHERE id=?",
            [APPLYING, raw_hash, APPLYING, acquired_at, validated_at, run],
        )

    for batch in new_series.to_batches(max_chunksize=1024):
        frame = pa.Table.from_batches([batch])
        with store.db.write(priority="background") as connection:
            con = connection.con
            con.register("_comtrade_series", frame.select(["id"]))
            try:
                con.execute(
                    "INSERT OR IGNORE INTO dataset_series SELECT ?, ?, id FROM _comtrade_series",
                    [source, dataset],
                )
                storage_ingest.upsert(
                    con, "series", frame, keys=["id"], compare=["definition"]
                )
            finally:
                con.unregister("_comtrade_series")

    for frame, inserts in _revision_batches(incoming, changed):
        _apply_batch(store, run, validated_at, raw_hash, frame, inserts)

    for offset in range(0, len(gone), BATCH_ROWS):
        rows = gone[offset : offset + BATCH_ROWS]
        frame = pa.Table.from_pylist(
            [
                dict(
                    series_id=sid,
                    period=period,
                    supersedes=old,
                    original_value=value,
                    original_unit=unit,
                    conversion=conversion,
                    metadata=WITHDRAWN_METADATA,
                    content_hash=digest(["withdrawn", old]),
                )
                for sid, period, old, value, unit, conversion in rows
            ],
            schema=_WITHDRAWALS,
        )
        warnings = [
            (
                (0, 1, i),
                sid,
                period,
                "withdrawn",
                "Absent from complete replacement snapshot",
            )
            for i, (sid, period, *_) in enumerate(rows)
        ]
        _apply_batch(store, run, validated_at, raw_hash, frame, withdrawals=warnings)

    with store.db.write(priority="background") as con:
        store._warn_many(con.con, run, plan["warnings"])
        inserted, revised = con.execute(
            """UPDATE sync_runs SET finished_at=?,status='ok',detail=NULL WHERE id=?
               RETURNING inserted,revised""",
            [max(validated_at, utc_now(), key=timestamp), run],
        ).fetchone()
    print(
        f"{source}/{dataset}: {len(incoming)} observations checked, "
        f"{inserted} inserted, {revised} revised, {monotonic() - started:.1f}s",
        flush=True,
    )


def _revision_batches(incoming, changed):
    """Gather changes from one input batch at a time, keeping Arrow offsets bounded."""
    changed = changed.sort_by("idx")
    indexes = changed["idx"].combine_chunks().to_numpy()
    start = end = 0
    for incoming_batch in incoming.to_batches():
        stop = end + incoming_batch.num_rows
        # Table.take on the entire snapshot can concatenate gigabytes of
        # string payloads before selecting even a handful of changed rows.
        finish = indexes.searchsorted(stop)
        source = pa.Table.from_batches([incoming_batch])
        for batch in changed.slice(start, finish - start).to_batches(
            max_chunksize=BATCH_ROWS
        ):
            idx, predecessors, inserts = batch.columns
            revisions = source.take(pc.subtract(idx, end)).drop_columns(["series_ord"])
            yield revisions.append_column("supersedes", predecessors), inserts
        start, end = finish, stop


def _diff(db, source, dataset, series, incoming):
    """Compare only keys and hashes on a consistent read, leaving wide rows in Arrow."""
    narrow = incoming.select(["series_id", "period", "content_hash"]).append_column(
        "idx", pa.array(range(len(incoming)), type=pa.int64())
    )
    with db.read(heavy=True, prefer_snapshot=True) as connection:
        con = connection.con
        con.register("_comtrade_series", series.select(["id", "definition"]))
        try:
            if con.execute(
                """SELECT 1 FROM dataset_series d JOIN _comtrade_series s ON s.id=d.series_id
                   WHERE d.source<>? OR d.dataset<>? LIMIT 1""",
                [source, dataset],
            ).fetchall():
                raise ValueError("A series must have exactly one snapshot owner")
            definitions = con.execute(
                """SELECT i.id FROM _comtrade_series i LEFT JOIN series s USING (id)
                   LEFT JOIN dataset_series d ON i.id=d.series_id
                   WHERE d.series_id IS NULL OR s.definition IS DISTINCT FROM i.definition"""
            ).fetchall()
            if source == "ENTSOG":
                # ENTSOG has millions of daily rows in one snapshot. Compare
                # complete groups of series, including series absent upstream.
                stored = con.execute(
                    "SELECT series_id FROM dataset_series WHERE source=? AND dataset=?",
                    [source, dataset],
                ).fetchall()
                all_ids = sorted(
                    set(series["id"].to_pylist()) | {row[0] for row in stored}
                )
                changes, gone = [], []
                for offset in range(0, len(all_ids), ENTSOG_DIFF_SERIES):
                    ids = all_ids[offset : offset + ENTSOG_DIFF_SERIES]
                    selected = narrow.filter(
                        pc.is_in(narrow["series_id"], value_set=pa.array(ids))
                    )
                    changed, withdrawn = _diff_heads(
                        con, source, dataset, selected, ids
                    )
                    changes.append(changed)
                    gone.extend(withdrawn)
                changed = pa.concat_tables(changes)
            else:
                changed, gone = _diff_heads(con, source, dataset, narrow)
        finally:
            con.unregister("_comtrade_series")
    ids = {row[0] for row in definitions}
    new_series = series.filter(
        pa.array([sid.as_py() in ids for sid in series["id"]], type=pa.bool_())
    )
    return new_series, changed, gone


def _diff_heads(con, source, dataset, incoming, series_ids=None):
    heads = """WITH heads AS (
               SELECT h.* FROM observation_heads h JOIN dataset_series d USING (series_id)
               WHERE d.source=? AND d.dataset=?"""
    params = [source, dataset]
    if series_ids is not None:
        heads += " AND d.series_id = ANY(?::VARCHAR[])"
        params.append(series_ids)
    heads += ")"
    con.register("_comtrade_incoming", incoming)
    try:
        changed = con.sql(
            heads
            + """ SELECT i.idx, h.revision_id, h.series_id IS NULL OR h.is_deleted=1 AS is_insert
                   FROM _comtrade_incoming i LEFT JOIN heads h USING (series_id,period)
                   WHERE h.series_id IS NULL OR h.is_deleted=1 OR h.content_hash<>i.content_hash
                   ORDER BY i.idx""",
            params=params,
        ).to_arrow_table()
        gone = con.execute(
            heads
            + """, gone AS (
                   SELECT h.series_id,h.period,h.revision_id FROM heads h
                   WHERE h.is_deleted=0 AND NOT EXISTS (
                       SELECT 1 FROM _comtrade_incoming i WHERE i.series_id=h.series_id AND i.period=h.period))
                   SELECT g.series_id,g.period,g.revision_id,r.original_value,r.original_unit,r.conversion
                   FROM gone g JOIN observation_revisions r ON r.id=g.revision_id
                   ORDER BY g.series_id,g.period""",
            params,
        ).fetchall()
    finally:
        con.unregister("_comtrade_incoming")
    return changed, gone


def _apply_batch(
    store, run, validated_at, raw_hash, frame, inserts=None, *, withdrawals=()
):
    try:
        _write_batch(store, run, validated_at, raw_hash, frame, inserts, withdrawals)
    except Exception as exc:
        if len(frame) <= 1 or not _memory_exhausted(exc):
            raise
        # The failed transaction rolled back, including its counters. Retry
        # with less work per transaction under the same storage limits.
        halfway = len(frame) // 2
        for offset, size in ((0, halfway), (halfway, len(frame) - halfway)):
            _apply_batch(
                store,
                run,
                validated_at,
                raw_hash,
                frame.slice(offset, size),
                inserts.slice(offset, size) if inserts is not None else None,
                withdrawals=withdrawals[offset : offset + size],
            )


def _write_batch(store, run, validated_at, raw_hash, frame, inserts, withdrawals):
    inserted = inserts.true_count if inserts is not None else 0
    frame = frame.append_column(
        "id", pa.array(range(1, len(frame) + 1), type=pa.int64())
    )
    frame = frame.append_column(
        "is_deleted",
        pa.repeat(pa.scalar(int(bool(withdrawals)), pa.int32()), len(frame)),
    )
    for heavy in (False, True):
        try:
            with store.db.write(priority="background", heavy=heavy) as connection:
                con = connection.con
                base = con.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM observation_revisions"
                ).fetchall()[0][0]
                con.register("_comtrade_revisions", frame)
                try:
                    store._write_revisions(
                        con,
                        "_comtrade_revisions",
                        validated_at,
                        raw_hash,
                        run,
                        base=base,
                        withdrawals=bool(withdrawals),
                    )
                    store._warn_many(con, run, withdrawals)
                finally:
                    con.unregister("_comtrade_revisions")
                con.execute(
                    "UPDATE sync_runs SET inserted=inserted+?,revised=revised+? WHERE id=?",
                    [inserted, len(frame) - inserted, run],
                )
            return
        except Exception as exc:
            if heavy or not _memory_exhausted(exc):
                raise
