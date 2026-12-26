"""Heatmap requests and failure markers shared by the archive preparation steps."""

from contextlib import suppress
import json
from time import time
from uuid import uuid4

import duckdb
import pyarrow as pa

from backend.common.common import atomic_write_json

EXPECTED_ERRORS = (
    OSError,
    ValueError,
    RuntimeError,
    KeyError,
    TypeError,
    IndexError,
    duckdb.Error,
    pa.ArrowException,
)
HEATMAP_REQUEST = "market_depth_heatmap_request.json"
HEATMAP_COMPLETED = "market_depth_heatmap_completed.json"
QUOTE_RETRY_SECONDS = 3600
DEFERRED_RETRY_SECONDS = 24 * 3600


def read_record(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def request_heatmap(state, reader, contract, day, *, quotes=False):
    request = dict(revision=reader.revision, contract=contract, date=str(day))
    pending = requested_heatmap(reader, state)
    changed = any(pending.get(key) != value for key, value in request.items())
    if quotes:
        request["quotes"] = True
    if changed or quotes and not pending.get("quotes"):
        with suppress(OSError):
            atomic_write_json(dict(request, id=uuid4().hex), state / HEATMAP_REQUEST)


def requested_heatmap(reader, state):
    request = read_record(state / HEATMAP_REQUEST)
    if request.get("revision") == reader.revision and request != read_record(
        state / HEATMAP_COMPLETED
    ):
        return request
    return {}


def read_failure(marker):
    try:
        return marker.read_text(errors="replace")[:500]
    except FileNotFoundError:
        return None


def retry_later(marker, *, resumable=False):
    try:
        timed_out = marker.read_text().startswith("Preparation time limit:")
        if timed_out and resumable:
            return False
        retry = DEFERRED_RETRY_SECONDS if timed_out else QUOTE_RETRY_SECONDS
        return time() - marker.stat().st_mtime < retry
    except FileNotFoundError:
        return False


def write_failure(marker, error):
    marker.parent.mkdir(parents=True, exist_ok=True)
    prefix = "Preparation time limit: " if isinstance(error, TimeoutError) else ""
    marker.write_text(prefix + str(error))
