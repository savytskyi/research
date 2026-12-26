"""Append-only, compressed high-frequency observations on each exchange's storage volume."""

from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import fcntl
import os
from uuid import uuid4

import pyarrow as pa
import pyarrow.parquet as pq

import backend.storage as storage
from backend.common.testguard import check_write_path
from backend.storage.engine import check_managed_dir
from .model import DAY
from .spot_venues import SOCKETS as SPOT_ONLY
from .flow_rollup import BLOCK_US, restrict_files

PARQUET_BATCH_ROWS = 8_192
DECIMAL = pa.decimal128(38, 18)
LEVELS = pa.list_(pa.struct([("price", DECIMAL), ("quantity", DECIMAL)]))
SCHEMAS = {
    "trades": pa.schema(
        [
            ("instrument", pa.string()),
            ("time_us", pa.int64()),
            ("id", pa.string()),
            ("side", pa.string()),
            ("price", DECIMAL),
            ("quantity", DECIMAL),
            ("fills", pa.int64()),
            ("received_ms", pa.int64()),
            ("source", pa.string()),
            ("transport_session", pa.string()),
            ("transport_sequence", pa.int64()),
        ]
    ),
    "books": pa.schema(
        [
            ("instrument", pa.string()),
            ("time_ms", pa.int64()),
            ("bids", LEVELS),
            ("asks", LEVELS),
            ("event_ms", pa.int64()),
            ("available_ms", pa.int64()),
            ("status", pa.string()),
        ]
    ),
    # Total quantity per price step, outward from the best price. See depth_summary.
    "depth": pa.schema(
        [
            ("instrument", pa.string()),
            ("time_ms", pa.int64()),
            ("unit", pa.float64()),
            ("bid", pa.float64()),
            ("ask", pa.float64()),
            ("bid_bin", pa.int64()),
            ("bids", pa.list_(pa.float32())),
            ("ask_bin", pa.int64()),
            ("asks", pa.list_(pa.float32())),
            ("event_ms", pa.int64()),
            ("available_ms", pa.int64()),
        ]
    ),
}


class FlowStorage:
    def __init__(self, root):
        self.storage = storage.for_root(root)

    def directory(self, exchange):
        settings = self.storage.settings
        archive = settings.archive_dir
        if archive is not None:
            base = archive / "db"
        elif exchange in SPOT_ONLY:
            base = settings.storage_dir
        else:
            base = self.storage.database_for(exchange).path.parent
        return base / "crypto-flow" / exchange

    def check_available(self, exchange):
        settings = self.storage.settings
        if exchange in SPOT_ONLY:
            if settings.storage_dir in settings.managed_dirs:
                check_managed_dir(settings.storage_dir)
        else:
            db = self.storage.database_for(exchange)
            db.check_available()
            if db.path.parent in settings.managed_dirs and not db.path.is_file():
                raise storage.StorageUnavailable(f"{db.path} is unavailable")
        if settings.archive_dir is not None and not settings.archive_dir.is_dir():
            raise storage.StorageUnavailable(f"{settings.archive_dir} is unavailable")

    def append(self, item, feed, rows):
        self.append_exchange(
            item.exchange, feed, [{**row, "instrument": item.id} for row in rows]
        )

    def append_exchange(self, exchange, feed, rows):
        if self.storage.settings.readonly:
            raise storage.ReadOnlyStorage("Crypto flow storage is read-only")
        self.check_available(exchange)
        groups = {}
        trades = feed == "trades"
        time_key = "time_us" if trades else "time_ms"
        for row in rows:
            instant = row[time_key] // 1000 if trades else row[time_key]
            groups.setdefault(instant // DAY, []).append(row)
        for day, batch in groups.items():
            stamp = (
                datetime.fromtimestamp(day * DAY / 1000, timezone.utc)
                .date()
                .isoformat()
            )
            directory = self.directory(exchange) / feed / stamp
            unit = 1 if trades else 1000
            first = min(row[time_key] for row in batch) * unit // BLOCK_US
            last = max(row[time_key] for row in batch) * unit // BLOCK_US
            path = directory / f"{first:08d}-{last:08d}-{uuid4().hex}.parquet"
            check_write_path(path, "Crypto flow archive")
            directory.mkdir(parents=True, exist_ok=True)
            lock_path = self.directory(exchange) / ".compact.lock"
            if not lock_path.exists():
                lock_path.touch(exist_ok=True)
            temporary = path.with_suffix(".tmp")
            try:
                batch.sort(key=lambda row: (row["instrument"], row[time_key]))
                table = pa.Table.from_pylist(batch, schema=SCHEMAS[feed])
                pq.write_table(
                    table,
                    temporary,
                    compression="zstd",
                    row_group_size=PARQUET_BATCH_ROWS,
                )
                with temporary.open("rb") as handle:
                    os.fsync(handle.fileno())
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def read_lock(self, exchanges):
        # The append path publishes immutable files without taking this lock. Only
        # publishing a compacted file and unlinking its source files needs exclusion.
        with ExitStack() as stack:
            for exchange in sorted(set(exchanges)):
                self.check_available(exchange)
                path = self.directory(exchange) / ".compact.lock"
                try:
                    handle = stack.enter_context(path.open("rb"))
                except FileNotFoundError:
                    continue
                fcntl.flock(handle, fcntl.LOCK_SH)
            yield

    def files(self, exchange, feed, start, end):
        folder = self.directory(exchange) / feed
        paths = (
            path
            for day in range(start // DAY * DAY, end, DAY)
            for path in sorted(
                (
                    folder
                    / datetime.fromtimestamp(day / 1000, timezone.utc)
                    .date()
                    .isoformat()
                ).glob("*.parquet")
            )
        )
        return [
            str(path)
            for path in restrict_files(
                paths, start * 1000 // BLOCK_US, (end - 1) * 1000 // BLOCK_US
            )
        ]

    def compact(self, exchange, before):
        """Pack old immutable batches into daily files. Readers see a consistent file set."""
        base = self.directory(exchange)
        if (
            self.storage.settings.readonly
            or (self.storage.root / "state/crypto_flow_compaction_paused").exists()
            or not base.is_dir()
        ):
            return
        lock_path = base / ".compact.lock"
        check_write_path(lock_path, "Crypto flow compaction")
        with lock_path.open("ab") as lock:
            for feed, schema in SCHEMAS.items():
                # Preserve the finer receipt-time pruning of book ingest batches.
                # Sparse historical scans read nested levels at row-group granularity.
                row_group_size = PARQUET_BATCH_ROWS if feed == "books" else None
                for day in sorted((base / feed).glob("????-??-??")):
                    if day.name >= before:
                        continue
                    files = sorted(day.glob("*.parquet"))
                    if len(files) < 16:
                        continue
                    target = day / f"{uuid4().hex}.parquet"
                    temporary = target.with_suffix(".tmp")
                    try:
                        with pq.ParquetWriter(
                            temporary, schema, compression="zstd"
                        ) as writer:
                            # Stream row groups instead of holding a whole day in memory.
                            batches = []
                            count = 0
                            for path in files:
                                with pq.ParquetFile(path) as source:
                                    for batch in source.iter_batches(
                                        batch_size=PARQUET_BATCH_ROWS, use_threads=False
                                    ):
                                        if batch.schema != schema:
                                            batch = pa.RecordBatch.from_arrays(
                                                [
                                                    batch.column(field.name)
                                                    if field.name in batch.schema.names
                                                    else pa.nulls(
                                                        batch.num_rows, field.type
                                                    )
                                                    for field in schema
                                                ],
                                                schema=schema,
                                            )
                                        batches.append(batch)
                                        count += batch.num_rows
                                        if count >= 32_768:
                                            writer.write_table(
                                                pa.Table.from_batches(
                                                    batches, schema=schema
                                                ),
                                                row_group_size=row_group_size,
                                            )
                                            batches.clear()
                                            count = 0
                            if batches:
                                writer.write_table(
                                    pa.Table.from_batches(batches, schema=schema),
                                    row_group_size=row_group_size,
                                )
                        with temporary.open("rb") as handle:
                            os.fsync(handle.fileno())
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        try:
                            if not all(path.exists() for path in files):
                                continue
                            temporary.replace(target)
                            for path in files:
                                path.unlink()
                        finally:
                            fcntl.flock(lock, fcntl.LOCK_UN)
                    finally:
                        temporary.unlink(missing_ok=True)
