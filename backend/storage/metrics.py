"""Per-process storage instrumentation: aggregated, logged as periodic summaries; slow operations one by one.

Recorded per database: lock waits (write/read/slot), write transactions (duration, commit time), checkpoints
(duration, WAL folded), reads (duration; in locked mode this is the time writers of that database may wait),
rows written (inserted/updated/deleted/unchanged/duplicates, batch sizes) and lease handovers.

A summary event (``storage.summary`` in the ``storage`` stream) is written every ``SR_STORAGE_SUMMARY_SECONDS``
(default 60) while the process is active and once at exit, so a collector that wrote 3 million rows produces a few
lines, not one per row or batch. Operations slower than ``SR_STORAGE_SLOW_MS`` are logged individually as
``storage.slow`` with their database, kind and context (run, step, dataset).
"""

import atexit
import os
import threading
import time

from backend.common import obs

_lock = threading.Lock()
_data = {}
_started = time.time()
_flusher = None
SUMMARY_SECONDS = float(os.environ.get("SR_STORAGE_SUMMARY_SECONDS") or 60)


def _bucket(db):
    b = _data.get(db)
    if b is None:
        b = _data[db] = {}
    return b


def _timing(db, name, ms):
    with _lock:
        b = _bucket(db)
        t = b.get(name)
        if t is None:
            t = b[name] = {"count": 0, "total_ms": 0.0, "max_ms": 0.0}
        t["count"] += 1
        t["total_ms"] += ms
        t["max_ms"] = max(t["max_ms"], ms)
    _ensure_flusher()


def _add(db, **counts):
    with _lock:
        b = _bucket(db)
        for k, v in counts.items():
            if v:
                b[k] = b.get(k, 0) + v
    _ensure_flusher()


def _slow_threshold():
    try:
        return float(os.environ.get("SR_STORAGE_SLOW_MS") or 2000)
    except ValueError:
        return 2000.0


def timed(db, name, ms, **fields):
    """Record one timing; log it individually when it is slow."""
    _timing(db, name, ms)
    if ms >= _slow_threshold():
        obs.event(
            "storage.slow",
            stream="storage",
            level="warning",
            database=db,
            op=name,
            ms=round(ms, 1),
            **fields,
        )


_active = threading.local()


class active:
    """``with metrics.active(db): ...`` — rows recorded without a database name inside belong to ``db``."""

    def __init__(self, db):
        self.db = db

    def __enter__(self):
        self.prev = getattr(_active, "db", None)
        _active.db = self.db

    def __exit__(self, *exc):
        _active.db = self.prev
        return False


def rows(
    db=None,
    inserted=0,
    updated=0,
    deleted=0,
    unchanged=0,
    duplicates=0,
    conflicts=0,
    batch_rows=None,
):
    db = db or getattr(_active, "db", None) or "unknown"
    _add(
        db,
        rows_inserted=inserted,
        rows_updated=updated,
        rows_deleted=deleted,
        rows_unchanged=unchanged,
        rows_duplicate=duplicates,
        rows_conflicting=conflicts,
    )
    if batch_rows:
        with _lock:
            b = _bucket(db)
            b["batches"] = b.get("batches", 0) + 1
            b["batch_rows_max"] = max(b.get("batch_rows_max", 0), int(batch_rows))
            b["batch_rows_total"] = b.get("batch_rows_total", 0) + int(batch_rows)


def count(db, **counts):
    _add(db, **counts)


def snapshot(reset=False):
    with _lock:
        out = {
            db: {
                k: (
                    dict(
                        v,
                        total_ms=round(v["total_ms"], 1),
                        max_ms=round(v["max_ms"], 1),
                    )
                    if isinstance(v, dict)
                    else v
                )
                for k, v in b.items()
            }
            for db, b in _data.items()
        }
        if reset:
            _data.clear()
    return out


def flush(reason="periodic"):
    global _started
    data = snapshot(reset=True)
    if not data:
        return None
    window = time.time() - _started
    _started = time.time()
    return obs.event(
        "storage.summary",
        stream="storage",
        reason=reason,
        window_s=round(window, 1),
        max_rss_mb=obs.max_rss_mb(),
        databases=data,
    )


def _ensure_flusher():
    global _flusher
    if _flusher is not None and _flusher.is_alive():
        return
    with _lock:
        if _flusher is not None and _flusher.is_alive():
            return
        _flusher = threading.Thread(target=_loop, name="storage-metrics", daemon=True)
        _flusher.start()


def _loop():
    while True:
        time.sleep(SUMMARY_SECONDS)
        try:
            flush()
        except Exception:
            pass


atexit.register(lambda: flush("exit"))
