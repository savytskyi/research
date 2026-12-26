"""Operational events shared by the scheduled preparation workers."""

from contextlib import contextmanager
from datetime import timedelta
import json
from time import perf_counter

from backend.common import obs

EVENT = "market_depth.preparation"
EVENT_MARKER = EVENT.encode()


def record(action, **fields):
    if obs.run_context().get("archive_revision") is not None:
        obs.event(EVENT, action=action, **fields)


@contextmanager
def stage(name):
    start = perf_counter()
    record("stage", stage=name)
    try:
        yield
    finally:
        record("stage_end", stage=name, seconds=perf_counter() - start)


def events(now, revision):
    # The extra UTC day provides a coverage boundary for the trailing 24 hours.
    for days in (2, 1, 0):
        day = now.date() - timedelta(days=days)
        path = obs.log_dir() / f"events-{day:%Y%m%d}.jsonl"
        try:
            with path.open("rb") as stream:
                for line in stream:
                    if EVENT_MARKER not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if (
                        row.get("kind") == EVENT
                        and row.get("archive_revision") == revision
                    ):
                        yield row
        except FileNotFoundError:
            continue
