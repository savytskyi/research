"""Prepare the verified best bid and ask used by the Heatmap price overlay."""

from contextlib import suppress
from time import perf_counter
from types import SimpleNamespace

import pyarrow.parquet as pq

from backend.common.common import atomic_write_json

from . import archive_heatmap, session_replay as visual
from .coverage import AliasCoverage
from .history import SECOND
from .preparation_checkpoint import PreparationCheckpoint
from .preparation_records import (
    EXPECTED_ERRORS,
    read_record,
    request_heatmap,
    retry_later,
    write_failure,
)
from .replay_checkpoints import checkpoint_directory, indexed_replay, replay_recording

CACHE = "market_depth_quotes"
SAMPLE_SECONDS = 30
STEP = SAMPLE_SECONDS * SECOND


def _entries(reader, state, contract, day):
    """Every capture turn of the trading date, in recorded order."""
    _, entries = archive_heatmap.plan(
        reader, contract, day, day, cache=state / archive_heatmap.CACHE
    )
    return [entry for entry in entries if not entry[0].reason]


def read(reader, state, contract, day):
    entries = _entries(reader, state, contract, day)
    if not entries:
        return dict(status="unavailable", rows=[], sample_seconds=SAMPLE_SECONDS)
    parts = [read_record(state / CACHE / f"{tile.key}.json") for tile, *_ in entries]
    complete = all(parts)
    if not complete:
        request_heatmap(state, reader, contract, day, quotes=True)
    return dict(
        status="current" if complete else "pending",
        sample_seconds=SAMPLE_SECONDS,
        rows=[row for part in parts for row in part.get("rows", [])],
        profile=next(
            (part["profile"] for part in reversed(parts) if part.get("profile")), None
        ),
    )


class SampledTrace:
    """Track only the book immediately before each regularly spaced cutoff."""

    def __init__(self, start, end):
        self.cursor = (start + STEP - 1) // STEP * STEP
        self.end = end
        self.value = None
        self.samples = []

    def advance(self, timestamp):
        while self.cursor <= timestamp and self.cursor < self.end:
            self.samples.append((self.cursor // 1_000_000, self.value))
            self.cursor += STEP

    def set(self, stamp, value):
        self.advance(stamp)
        self.value = value


class QuoteReplay(visual.Replay):
    def __init__(self, grid, *args):
        super().__init__(grid, *args)
        self.profile = None
        self.bid = SampledTrace(grid.start, grid.end)
        self.ask = SampledTrace(grid.start, grid.end)
        self.last = self.cvd = self.spread = self.crossed = self.state = (
            archive_heatmap.IgnoreTrace()
        )

    def update_quotes(self, timestamp):
        super().update_quotes(timestamp)
        if (
            self.book_unverified
            or not self.continuity.full
            or self.market_start is None
        ):
            self.bid.set(timestamp, None)
            self.ask.set(timestamp, None)

    def advance(self, timestamp):
        first = len(self.bid.samples)
        super().advance(timestamp)
        self.bid.advance(timestamp)
        self.ask.advance(timestamp)
        for index in range(len(self.bid.samples) - 1, first - 1, -1):
            stamp, bid = self.bid.samples[index]
            _, ask = self.ask.samples[index]
            if bid is None or ask is None:
                continue
            self.profile = {"timestamp_ms": stamp}
            for name, side in (("bids", True), ("asks", False)):
                self.profile[name] = [
                    dict(price=price * self.pips, quantity=size / self.size_multiplier)
                    for price, size in self.depth[side].top(20)
                ]
            break

    def checkpoint_quotes(self):
        return dict(
            profile=self.profile,
            traces=[
                (trace.cursor, trace.value, trace.samples)
                for trace in (self.bid, self.ask)
            ],
        )

    def restore_quotes(self, saved):
        self.profile = saved["profile"]
        for trace, fields in zip((self.bid, self.ask), saved["traces"], strict=True):
            trace.cursor, trace.value, samples = fields
            trace.samples = [tuple(row) for row in samples]

    def sync_heat(self, _timestamp):
        pass

    def visible(self, _price):
        return False

    def trade(self, timestamp, _in_window, price, quantity, buy, otc):
        super().trade(timestamp, False, price, quantity, buy, otc)


def prepare(reader, state, contract, day):
    deadline = perf_counter() + 180
    results = [
        _prepare_entry(reader, state, entry, deadline)
        for entry in reversed(_entries(reader, state, contract, day))
    ]
    return all(results)


def _prepare_entry(reader, state, entry, deadline):
    tile, capture, raw, gaps, _rule = entry
    target = state / CACHE / f"{tile.key}.json"
    if target.is_file():
        return True
    marker = target.with_suffix(".error")
    resume = target.with_suffix(".npz")
    if retry_later(marker):
        return False
    checkpoints = checkpoint_directory(
        state / "market_depth_replay", capture, reader.revision, reader.stale_ns
    )
    try:
        with pq.ParquetFile(
            reader.raw_path(raw), page_checksum_verification=True
        ) as file:
            definition = visual.instrument(file, capture["alias"])
            if visual.Replay.units(
                definition["pips"], definition["size_multiplier"]
            ) != (capture["tick_size"], capture["size_multiplier"]):
                raise ValueError("Instrument units differ from archive metadata")
            grid = visual.Grid(
                tile.start, tile.end, max(1, (tile.end - tile.start) // STEP)
            )
            replay = indexed_replay(
                SimpleNamespace(Replay=QuoteReplay),
                grid,
                definition,
                (0.0, 0.0),
                reader.stale_ns,
                AliasCoverage(gaps),
            )
            progress = PreparationCheckpoint(
                resume,
                capture_extra=QuoteReplay.checkpoint_quotes,
                restore_extra=QuoteReplay.restore_quotes,
            )
            replay_recording(
                visual,
                file,
                replay,
                checkpoints,
                deadline=deadline,
                resume=progress,
            )
        rows = [
            dict(
                time=stamp,
                bid_price=None if bid is None else bid * tile.tick_size,
                ask_price=None if ask is None else ask * tile.tick_size,
            )
            for (stamp, bid), (_, ask) in zip(
                replay.bid.samples, replay.ask.samples, strict=True
            )
        ]
        atomic_write_json({"rows": rows, "profile": replay.profile}, target)
        resume.unlink(missing_ok=True)
        marker.unlink(missing_ok=True)
        return True
    except TimeoutError:
        return False
    except EXPECTED_ERRORS as error:
        with suppress(OSError):
            write_failure(marker, error)
        return False
