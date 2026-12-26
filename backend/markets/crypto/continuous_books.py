"""Write the bounded book pilot directly from validated collector mutations."""

from datetime import datetime, timezone
from decimal import Decimal
import json
import logging
from os import fsync
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from time import monotonic, thread_time

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from backend.common.testguard import check_write_path
from backend.storage import StorageError

from .book_recording import PILOT_BOOKS, SCHEMA
from .catalog import now_ms
from .order_book import LEVEL_SESSION, crc_digits
from zlib import crc32

log = logging.getLogger(__name__)
CHECKPOINT_MS = 60_000
BATCH_ROWS = 32_768
FLUSH_SECONDS = 120
SCHEMA = (
    SCHEMA.append(pa.field("reason", pa.string()))
    .append(pa.field("first_sequence", pa.int64()))
    .append(pa.field("checksum", pa.int64()))
    .append(pa.field("available_ms", pa.int64()))
)


def directory(store):
    return store.directory("binance").parent / "book-revisions"


def encode_changes(sides):
    return json.dumps(
        [
            [(str(price), None if qty is None else str(qty)) for price, qty in side]
            for side in sides
        ],
        separators=(",", ":"),
    ).encode()


class Recorder:
    """One bounded queue and writer shared across existing flow sockets."""

    instruments = frozenset((*PILOT_BOOKS, "kraken:spot:XBTUSDT"))

    def __init__(self, store, queue_size=BATCH_ROWS):
        self.store = store
        self.queue = Queue(maxsize=queue_size)
        self.lock = Lock()
        self.stopped = Event()
        self.active = {}
        self.gaps = {}
        self.revision = 0
        self.dropped = 0
        self.high_water = 0
        self.closed = False
        self.thread = Thread(target=self.write, name="crypto-book-parquet", daemon=True)

    def offer(self, rows):
        stamp = monotonic()
        for row in rows:
            row.setdefault("_queued_at", stamp)
        try:
            self.queue.put_nowait(rows)
        except Full:
            return False
        self.high_water = max(self.high_water, self.queue.qsize())
        return True

    def gap(self, instrument, reason):
        with self.lock:
            self.mark_gap(instrument, reason)

    def mark_gap(self, instrument, reason, stamp=None):
        if self.active.pop(instrument, None) is None:
            return
        self.revision += 1
        row = dict(
            instrument=instrument,
            time_ms=now_ms() if stamp is None else stamp,
            kind="gap",
            reason=reason,
            available_ms=now_ms(),
            revision=self.revision,
            session=LEVEL_SESSION,
        )
        if not self.offer((row,)):
            self.gaps[instrument] = row

    def accept(self, instrument, book, stamp, event, reset, first_sequence, checksum):
        with self.lock:
            if self.closed:
                return
            prior = self.active.get(instrument)
            if prior is not None and prior[3] is not book:
                self.mark_gap(instrument, "book_source_changed", stamp)
            elif reset:
                self.mark_gap(instrument, "venue_reset", stamp)
            self.revision += 1
            base, generation, checkpoint, _ = self.active.get(
                instrument, (None, self.revision, None, None)
            )
            snapshot = (
                checkpoint is None
                or book.changes is None
                or stamp - checkpoint >= CHECKPOINT_MS
            )
            if snapshot:
                checkpoint = stamp
                sides = tuple(tuple(side.items()) for side in (book.bids, book.asks))
            else:
                sides = tuple(tuple(side.items()) for side in book.changes)
            row = dict(
                instrument=instrument,
                time_ms=stamp,
                event_ms=event,
                available_ms=now_ms(),
                kind="snapshot" if snapshot else "update",
                revision=self.revision,
                base=base,
                generation=generation,
                session=LEVEL_SESSION,
                sequence=book.sequence,
                first_sequence=first_sequence,
                checksum=checksum,
                changes=sides,
            )
            gap = self.gaps.get(instrument)
            if self.offer((gap, row) if gap else (row,)):
                self.active[instrument] = (self.revision, generation, checkpoint, book)
                self.gaps.pop(instrument, None)
            else:
                self.dropped += 1
                self.mark_gap(instrument, "queue_overflow", stamp)

    def close(self):
        with self.lock:
            self.closed = True
            for key in tuple(self.active):
                self.mark_gap(key, "collector_stopped")
        self.stopped.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=20)
            if self.thread.is_alive():
                log.error("Crypto book recorder shutdown timed out before draining")

    def publish(self, batch, timings=None):
        settings = self.store.storage.settings
        if settings.readonly:
            raise OSError("Crypto flow storage is read-only")
        self.store.check_available("binance")
        first = min(row["time_ms"] for row in batch)
        last = max(row["time_ms"] for row in batch)
        day = datetime.fromtimestamp(first / 1000, timezone.utc).date().isoformat()
        folder = directory(self.store) / day
        check_write_path(folder, "Continuous crypto book recording")
        folder.mkdir(parents=True, exist_ok=True)
        path = (
            folder
            / f"{first:013d}-{last:013d}-{LEVEL_SESSION}-{batch[0]['revision']:016d}.parquet"
        )
        temporary = path.with_suffix(".tmp")
        started = monotonic()
        rows = [
            {**row, "changes": encode_changes(row["changes"])}
            if "changes" in row
            else row
            for row in batch
        ]
        encoded = monotonic()
        table = pa.Table.from_pylist(rows, schema=SCHEMA)
        converted = monotonic()
        with temporary.open("wb") as handle:
            pq.write_table(
                table,
                handle,
                compression="zstd",
                row_group_size=4096,
            )
            compressed = monotonic()
            handle.flush()
            fsync(handle.fileno())
        temporary.replace(path)
        stat = path.stat()
        if timings is not None:
            timings.update(
                json_ms=round((encoded - started) * 1000, 2),
                arrow_ms=round((converted - encoded) * 1000, 2),
                compression_and_write_ms=round((compressed - converted) * 1000, 2),
                fsync_and_publish_ms=round((monotonic() - compressed) * 1000, 2),
            )
        return stat.st_size, stat.st_blocks * 512

    def write(self):
        next_flush = monotonic() + FLUSH_SECONDS
        batch = []
        queue_age = oldest = 0
        while True:
            try:
                rows = self.queue.get(timeout=0.25)
                stamp = monotonic()
                queued = rows[0]["_queued_at"]
                queue_age = max(queue_age, stamp - queued)
                oldest = min(oldest or queued, queued)
                batch.extend(rows)
            except Empty:
                with self.lock:
                    if self.queue.empty() and self.gaps:
                        oldest_gap = min(
                            row["_queued_at"] for row in self.gaps.values()
                        )
                        oldest = min(oldest or oldest_gap, oldest_gap)
                        queue_age = max(queue_age, monotonic() - oldest_gap)
                        batch.extend(self.gaps.values())
                        self.gaps.clear()
                if self.stopped.is_set() and not batch and self.queue.empty():
                    return
            if not batch or (
                not self.stopped.is_set()
                and len(batch) < BATCH_ROWS
                and monotonic() < next_flush
            ):
                continue
            # Preserve the same batch during a storage outage. Producers never wait for I/O.
            timings = {}
            retries = 0
            while True:
                started, cpu = monotonic(), thread_time()
                try:
                    logical, allocated = self.publish(batch, timings)
                except (OSError, StorageError, pa.ArrowException):
                    retries += 1
                    log.exception(
                        "Crypto book Parquet write failed for %s rows", len(batch)
                    )
                    if self.stopped.wait(5):
                        return
                    continue
                break
            with self.lock:
                peak, dropped = self.high_water, self.dropped
                self.high_water = self.queue.qsize()
            log.info(
                "Crypto book recording rows=%s queue_peak=%s queue_capacity=%s "
                "dropped_total=%s logical_bytes=%s allocated_bytes=%s write_ms=%.1f cpu_ms=%.1f "
                "queue_age_max_ms=%.1f oldest_published_ms=%.1f retries=%s stages=%s",
                len(batch),
                peak,
                self.queue.maxsize,
                dropped,
                logical,
                allocated,
                (monotonic() - started) * 1000,
                (thread_time() - cpu) * 1000,
                queue_age * 1000,
                (monotonic() - oldest) * 1000,
                retries,
                timings,
            )
            batch.clear()
            queue_age = oldest = 0
            next_flush = monotonic() + FLUSH_SECONDS


class ReplayContinuityError(ValueError):
    """An update cannot be applied to the preceding verified state."""


class Replay:
    """Reconstruct books and validate the captured revision and venue evidence."""

    def __init__(self):
        self.states = {}

    def apply(self, row):
        key, kind = row["instrument"], row["kind"]
        if kind == "gap":
            self.states.pop(key, None)
            return None
        identity = row["session"], row["generation"], row["revision"]
        prior = self.states.get(key)
        if prior is not None and prior[0][:2] == identity[:2]:
            if row["base"] != prior[0][2] or row["revision"] <= prior[0][2]:
                raise ReplayContinuityError(f"Broken revision chain for {key}")
            previous_sequence = prior[1]
            if previous_sequence is not None and (
                row["first_sequence"] is None
                or row["sequence"] is None
                or not row["first_sequence"] <= previous_sequence + 1 <= row["sequence"]
            ):
                raise ReplayContinuityError(f"Broken exchange sequence for {key}")
        elif kind != "snapshot":
            # A bounded read can start in the middle of a chain.
            return None
        payload = json.loads(row["changes"])
        sides = ({}, {}) if kind == "snapshot" else prior[2]
        checksum = row["checksum"]
        undo = []
        for side, changes in zip(sides, payload, strict=True):
            for price, quantity in changes:
                price = Decimal(price)
                if kind != "snapshot" and checksum is not None:
                    undo.append((side, price, side.get(price)))
                if quantity is None:
                    side.pop(price, None)
                else:
                    side[price] = Decimal(quantity)
        if checksum is not None:
            checksum_levels = (
                (price, side[price])
                for side, reverse in ((sides[1], False), (sides[0], True))
                for price in sorted(side, reverse=reverse)[:10]
            )
            value = "".join(crc_digits(p) + crc_digits(q) for p, q in checksum_levels)
            if crc32(value.encode("ascii")) != checksum:
                for side, price, quantity in reversed(undo):
                    if quantity is None:
                        side.pop(price, None)
                    else:
                        side[price] = quantity
                raise ReplayContinuityError(f"Broken replay checksum for {key}")
        self.states[key] = (identity, row["sequence"], sides)
        return sides


def archived_rows(store, ids, start, stop):
    """Stream published records in writer order, including a checkpoint lookback."""
    start = max(0, start - CHECKPOINT_MS)
    day_ms = 86_400_000
    root = directory(store)
    instruments = pa.array(ids, type=pa.string())
    for day in range(max(0, start // day_ms - 1), (stop - 1) // day_ms + 1):
        folder = (
            root / datetime.fromtimestamp(day * 86400, timezone.utc).date().isoformat()
        )
        for path in sorted(folder.glob("*.parquet")):
            first, last, *_ = path.stem.split("-")
            if int(last) < start or int(first) >= stop:
                continue
            with pq.ParquetFile(path) as source:
                for batch in source.iter_batches(batch_size=2048, use_threads=False):
                    stamps = batch.column("time_ms")
                    mask = pc.and_(
                        pc.is_in(batch.column("instrument"), value_set=instruments),
                        pc.and_(pc.greater_equal(stamps, start), pc.less(stamps, stop)),
                    )
                    yield from batch.filter(mask).to_pylist()


def sampled_replay(store, ids, start, stop, step, *, origin=0, gaps=None):
    """Return bounded point-in-time views in the existing sampled book format."""
    from .flow_decode import MAX_EVENT_DELAY_MS
    from .order_book import DEPTH

    books = {key: [] for key in ids}
    replay = Replay()
    pending = {}
    broken = {}

    def emit(key):
        stamp, sides = pending.pop(key)
        books[key].append(
            (
                stamp,
                *(
                    [
                        {"price": str(price), "quantity": str(side[price])}
                        for price in sorted(side, reverse=reverse)[:DEPTH]
                    ]
                    for side, reverse in zip(sides, (True, False), strict=True)
                ),
            )
        )

    for row in archived_rows(store, ids, start, stop):
        key, stamp = row["instrument"], row["time_ms"]
        previous = pending.get(key)
        if (
            previous is not None
            and (previous[0] - origin) // step != (stamp - origin) // step
        ):
            emit(key)
        try:
            sides = replay.apply(row)
        except ReplayContinuityError:
            if gaps is None:
                raise
            replay.states.pop(key, None)
            broken.setdefault(key, (stamp, "continuity check failed"))
            sides = None
        if gaps is not None:
            if row["kind"] == "gap":
                broken.setdefault(key, (stamp, row["reason"] or "recording gap"))
            elif sides is not None and key in broken:
                left, reason = broken.pop(key)
                if stamp > max(start, left):
                    gaps.append((key, max(start, left), stamp, reason))
        if stamp < start:
            continue
        event = row["event_ms"]
        if sides is None or (
            event is not None and abs(stamp - event) > MAX_EVENT_DELAY_MS
        ):
            pending.pop(key, None)
        else:
            pending[key] = (stamp, sides)
    for key in tuple(pending):
        emit(key)
    if gaps is not None:
        gaps.extend(
            (key, max(start, left), stop, reason)
            for key, (left, reason) in broken.items()
        )
    return books


def viewport_replay(store, instrument, start, stop, step):
    """Display the retained latest state and bracket any unchanged columns.

    Only successive fresh revisions on the same validated chain prove a span.
    A reset, stale observation or broken replay closes that span. In particular,
    the last revision alone cannot prove coverage to the viewport end.
    """
    from .flow_decode import MAX_EVENT_DELAY_MS
    from .order_book import DEPTH

    replay = Replay()
    samples, verified, gaps = {}, [], []
    previous = None
    broken = None

    def snapshot(stamp, sides):
        return (
            stamp,
            *(
                [
                    {"price": str(price), "quantity": str(side[price])}
                    for price in sorted(side, reverse=reverse)[:DEPTH]
                ]
                for side, reverse in zip(sides, (True, False), strict=True)
            ),
        )

    def add_span(left, right):
        left, right = max(left, start), min(right, stop)
        if left >= right:
            return
        if verified and verified[-1][1] >= left:
            verified[-1] = (verified[-1][0], max(verified[-1][1], right))
        else:
            verified.append((left, right))

    for row in archived_rows(store, (instrument,), start, stop):
        receipt, event = row["time_ms"], row["event_ms"]
        stamp = max(receipt, row.get("available_ms") or receipt)
        if stamp >= stop:
            continue
        col = (stamp - start) // step
        prior_col = (previous[0] - start) // step if previous else col
        reason = None
        if row["kind"] == "gap":
            reason = row["reason"] or "recording gap"
        elif event is not None and abs(receipt - event) > MAX_EVENT_DELAY_MS:
            reason = "stale exchange update"
        # Save the old book before the replay mutates it. This is also the
        # only state eligible for columns strictly between the two revisions.
        identity = row["session"], row["generation"]
        saved = None
        if previous and (
            col != prior_col or reason is not None or previous[1] != identity
        ):
            saved = snapshot(previous[0], previous[3])
            if prior_col >= 0:
                samples[prior_col] = (saved, False)
        try:
            sides = replay.apply(row)
        except ReplayContinuityError:
            replay.states.pop(instrument, None)
            if previous and saved is None and prior_col >= 0:
                samples[prior_col] = (snapshot(previous[0], previous[3]), False)
            reason = reason or "continuity check failed"
            sides = None
            if row["kind"] == "snapshot" and reason != "stale exchange update":
                # A full checkpoint can reseed an independent chain even if
                # the preceding revisions are missing.
                try:
                    sides = replay.apply(row)
                except ReplayContinuityError:
                    pass

        if previous and (reason or (sides and previous[1] != identity)):
            broken = (previous[0] + 1, reason or "recording session changed")
        elif broken is None and reason:
            broken = (stamp, reason)

        if sides is None or reason == "stale exchange update":
            previous = None
            continue
        if broken is not None:
            left, cause = broken
            if stamp > max(start, left):
                gaps.append((max(start, left), stamp, cause))
            broken = None

        native_evidence = event is not None and (
            row["checksum"] is not None
            or row["first_sequence"] is not None
            and row["sequence"] is not None
        )
        connected = (
            previous is not None
            and previous[1] == identity
            and previous[2]
            and native_evidence
            and stamp >= previous[0]
            and reason is None
        )
        add_span(previous[0] if connected else stamp, stamp + 1)
        if connected and saved:
            for index in range(max(0, prior_col + 1), col):
                samples[index] = ((start + index * step, *saved[1:]), True)
        previous = (stamp, identity, native_evidence, sides)

    if previous and previous[0] >= start:
        stamp, _, _, sides = previous
        samples[(stamp - start) // step] = (snapshot(stamp, sides), False)
    if broken is not None:
        left, cause = broken
        gaps.append((max(start, left), stop, cause))
    return samples, verified, gaps
