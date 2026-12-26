"""Small, versioned prefix checkpoints for the producer's Depth Archive replay."""

from bisect import bisect_right
from contextlib import suppress
from hashlib import sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
import zlib

import numpy as np
import pyarrow.compute as pc

from backend.markets.market_depth.history import SECOND
from .compatibility import REPLAY_RECIPE

CHECKPOINT_NS = 10 * 60 * SECOND
REPLAY_FIELDS = ("lifecycle", "last_event", "last_price", "depth_ready", "depth_valid")
BOOK_FIELDS = (
    "state",
    "mbo_valid",
    "pending_since",
    "last_timestamp",
    "interruptions",
    "faults",
    "reconciliations",
    "reasons",
)


def checkpoint_directory(cache, capture, revision, stale_ns):
    if not capture.get("fingerprint"):
        return None
    key = sha256(
        json.dumps(
            [1, revision, capture["fingerprint"], capture["alias"], stale_ns]
        ).encode()
    )
    key.update(REPLAY_RECIPE.encode())
    return cache / key.hexdigest()


def indexed_replay(visual, *args):
    class Replay(visual.Replay):
        def first_outage(self, after, before):
            index = bisect_right(self.outage_ends, after)
            if index < len(self.outages):
                start, _ = self.outages[index]
                if start < before:
                    return max(start, after)
            return None

    replay = Replay(*args)
    replay.outage_ends = tuple(end for _, end in replay.outages)
    return replay


def snapshot(replay):
    continuity = replay.continuity
    return dict(
        replay={name: getattr(replay, name) for name in REPLAY_FIELDS},
        book={name: getattr(continuity, name) for name in BOOK_FIELDS},
        depth=[
            [
                (key * replay.depth[side].sign, quantity)
                for key, quantity in replay.depth[side].sizes.items()
            ]
            for side in (False, True)
        ],
        mbp=[list(side.sizes.items()) for side in continuity.mbp_levels],
        mbo=[list(side.sizes.items()) for side in continuity.mbo_levels],
        orders=continuity.orders,
        checked=list(continuity.checked),
        observed=list(replay.observed),
        recoveries=replay.recoveries_seen,
        counts=dict(replay.counts),
    )


def restore(replay, value):
    for name in REPLAY_FIELDS:
        setattr(replay, name, value["replay"][name])
    book = replay.continuity
    for name in BOOK_FIELDS:
        setattr(book, name, value["book"][name])
    for side, levels in zip((False, True), value["depth"], strict=True):
        for price, quantity in levels:
            replay.depth[side].set(price, quantity)
    for book_levels, key in ((book.mbp_levels, "mbp"), (book.mbo_levels, "mbo")):
        for side, levels in zip(book_levels, value[key], strict=True):
            for price_key, quantity in levels:
                side.set(price_key * side.sign, quantity)
    book.orders = {order: tuple(fields) for order, fields in value["orders"].items()}
    book.checked = set(map(tuple, value["checked"]))
    replay.observed = set(map(tuple, value["observed"]))
    replay.recoveries_seen = value["recoveries"]
    replay.counts.update(value["counts"])


def load_checkpoint(directory, start_ns):
    if directory is not None and directory.is_dir():
        for path in sorted(directory.glob("*.json.z"), reverse=True):
            try:
                timestamp, group = map(
                    int, path.name.removesuffix(".json.z").split("-")
                )
                if timestamp < start_ns:
                    return (
                        group,
                        timestamp,
                        json.loads(zlib.decompress(path.read_bytes())),
                    )
            except (OSError, ValueError, zlib.error):
                continue
    return 0, None, None


def save_checkpoint(directory, replay, timestamp, next_group):
    if directory is None:
        return
    target = directory / f"{timestamp:020d}-{next_group:06d}.json.z"
    if target.exists():
        return
    scratch = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, delete=False) as file:
            scratch = Path(file.name)
            file.write(
                zlib.compress(json.dumps(snapshot(replay), allow_nan=False).encode(), 1)
            )
        scratch.replace(target)
    except OSError:
        # A cache unavailable to this process must never make the archive inaccessible.
        if scratch:
            with suppress(OSError):
                scratch.unlink()


def replay_recording(visual, raw, replay, directory, *, deadline=None, resume=None):
    """Validate consecutive batches and resume from a committed replay cursor."""
    grid = replay.grid
    saved = resume.load(replay) if resume else None
    if saved is not None:
        group, skip, sequence, previous = saved
    else:
        group, previous, state = load_checkpoint(directory, grid.start)
        if state is not None:
            restore(replay, state)
        skip = 0
        sequence = sum(raw.metadata.row_group(i).num_rows for i in range(group))
    latest = checkpoint = previous
    cursor = group, skip, sequence, previous
    next_save = perf_counter() + 60
    for index in range(group, raw.num_row_groups):
        for number, batch in enumerate(
            raw.iter_batches(
                batch_size=visual.BATCH_ROWS, row_groups=[index], columns=visual.COLUMNS
            )
        ):
            if index == group and number < skip:
                continue
            now = perf_counter()
            expired = deadline is not None and now >= deadline
            if resume and cursor[3] is not None and (expired or now >= next_save):
                resume.save(replay, cursor)
                next_save = perf_counter() + 60
            if expired:
                raise TimeoutError("Replay reached its preparation time limit")
            times = batch.column("timestamp_ns").to_numpy()
            sequences = batch.column("sequence").to_numpy()
            if (
                np.any(times[1:] < times[:-1])
                or np.any(sequences[1:] != sequences[:-1] + 1)
                or sequences[0] != sequence
                or (previous is not None and times[0] < previous)
            ):
                raise ValueError(
                    "Raw Parquet events are not in recorded time and sequence order"
                )
            latest = previous = int(times[-1])
            sequence += len(sequences)
            if times[0] >= grid.end:
                break
            matching = pc.and_(
                pc.equal(batch.column("alias"), replay.alias),
                pc.is_in(batch.column("tag"), value_set=visual.TAGS),
            )
            if latest >= grid.end:
                matching = pc.and_(
                    matching, pc.less(batch.column("timestamp_ns"), grid.end)
                )
            selected = batch.filter(matching)
            for event in zip(
                *(selected.column(name).to_pylist() for name in visual.COLUMNS)
            ):
                replay.event(*event)
            if latest >= grid.end:
                break
            cursor = index, number + 1, sequence, latest
        if latest is not None and latest >= grid.end:
            break
        cursor = index + 1, 0, sequence, latest
        # Before the viewport Replay holds state only, with no accumulated chart statistics.
        if (
            latest is not None
            and latest < grid.start
            and (checkpoint is None or latest - checkpoint >= CHECKPOINT_NS)
        ):
            save_checkpoint(directory, replay, latest, index + 1)
            checkpoint = latest
    if latest is None:
        raise ValueError("Raw Parquet contains no events")
    replay.finish(min(grid.end, latest))
    return latest < grid.end, group
