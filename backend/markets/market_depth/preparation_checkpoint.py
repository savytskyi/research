"""Private, replaceable scratch state for a bounded archive replay."""

from contextlib import suppress
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

import numpy as np

from . import preparation_status
from .replay_checkpoints import restore, snapshot

# Include just the state read by the producer and the outputs of the two
# preparation consumers. Interactive replays continue to use prefix checkpoints.
FIELDS = (
    "started",
    "market_start",
    "heat_start",
    "heat_mode",
    "market_intervals",
    "depth_intervals",
    "partial_intervals",
    "unverified_intervals",
    "open",
    "close",
    "high",
    "low",
    "delta",
    "notional",
)
MAPS = ("level_starts", "bubbles")
# Accumulated depth, and where the replay keeps the peaks of the same levels.
HEAT = {"heat": "heat_max", "partial_heat": "partial_max"}


class PreparationCheckpoint:
    def __init__(self, path, *, heat=False, capture_extra=None, restore_extra=None):
        self.path = path
        self.heat = heat
        self.capture_extra = capture_extra
        self.restore_extra = restore_extra

    def load(self, replay):
        try:
            with np.load(self.path, allow_pickle=False) as data:
                row = json.loads(data["state"].tobytes())
                heat = {name: data[name] for name in HEAT} if self.heat else {}
        except (OSError, EOFError, ValueError, KeyError, BadZipFile):
            return None
        restore(replay, row["replay"])
        for name in FIELDS:
            value = row["fields"][name]
            if name.endswith("_intervals"):
                value = [tuple(interval) for interval in value]
            setattr(replay, name, value)
        replay.level_starts = {tuple(key): value for key, value in row["level_starts"]}
        replay.bubbles = {tuple(key): tuple(value) for key, value in row["bubbles"]}
        for name, matrix in heat.items():
            arrays = {
                tuple(key): values.copy()
                for key, values in zip(row[name], matrix, strict=True)
            }
            setattr(replay, name, arrays)
            setattr(replay, HEAT[name], {key: np.zeros(0) for key in arrays})
        if self.heat:
            replay.last.times, replay.last.values = row["last"]
        if self.restore_extra:
            self.restore_extra(replay, row["extra"])
        return row["cursor"]

    def save(self, replay, cursor):
        row = dict(
            cursor=cursor,
            replay=snapshot(replay),
            fields={name: getattr(replay, name) for name in FIELDS},
            **{name: list(getattr(replay, name).items()) for name in MAPS},
        )
        arrays = {}
        if self.heat:
            row["last"] = replay.last.times, replay.last.values
            for name in HEAT:
                values = getattr(replay, name)
                row[name] = list(values)
                arrays[name] = np.array(list(values.values()))
        if self.capture_extra:
            row["extra"] = self.capture_extra(replay)
        arrays["state"] = np.frombuffer(
            json.dumps(row, allow_nan=False).encode(), dtype=np.uint8
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        scratch = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, delete=False) as output:
                scratch = Path(output.name)
                np.savez_compressed(output, **arrays)
            scratch.replace(self.path)
            group, batch, rows, timestamp = cursor
            preparation_status.record(
                "checkpoint_cursor",
                file=self.path.name,
                row_group=group,
                batch=batch,
                rows=rows,
                timestamp_ns=str(timestamp),
            )
        finally:
            if scratch:
                with suppress(OSError):
                    scratch.unlink()
