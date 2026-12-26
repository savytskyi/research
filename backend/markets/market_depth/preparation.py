"""One resumable, low-priority worker for the published historical archive."""

from . import session_replay as visual

from collections import Counter
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from hashlib import sha256
import fcntl
import json
from os import getloadavg
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter, sleep, time

import duckdb
import pyarrow as pa

from backend.common.common import atomic_write_json
from backend.common.obs import log_dir
from backend.markets.market_depth import (
    archive_heatmap as heatmaps,
    archive_quotes,
    preparation_status as status,
)
from backend.markets.market_depth.preparation_records import (
    EXPECTED_ERRORS,
    HEATMAP_COMPLETED,
    read_failure,
    read_record,
    requested_heatmap,
    retry_later,
    write_failure,
)
from backend.markets.market_depth.replay_checkpoints import checkpoint_directory

# Installed Market Depth plugin releases import these helpers by their earlier names.
_read = read_record
_read_error = read_failure
_retry_later = retry_later
_write_failure = write_failure

KINDS = ("heatmap",)
PROGRESS = "market_depth_preparation.json"
PRIORITY = "market_depth_priority.json"
PRIORITY_GROUPS = (
    {"CL", "MCL"},
    {"ES", "MES"},
    {"NG"},
    {"GC", "SI"},
    {"BTC", "ETH", "BTCUSDT", "BTCUSD_PERP", "ETHUSDT"},
)
REQUEST_BATCH_SECONDS = 240
TILE_BATCH_SECONDS = 8 * 60
TILE_BATCH_CAPTURES = 6
TILE_ROTATION = "market_depth_heatmap_turn.json"
REPLAY_SLICE_SECONDS = 75
BACKFILL_PAUSE = "market_depth_backfill.pause"
TURN_WAIT_SECONDS = 12 * 60
QUIET_WAIT_SECONDS = 8 * 60
TURN_POLL_SECONDS = 15


def backfill_blocker(state):
    reason = _blocking_reason(state)
    if reason is not None:
        status.record("pause", reason=reason, load=getloadavg()[0])
    return reason


def _blocking_reason(state):
    if (state / BACKFILL_PAUSE).exists():
        return "maintenance or collector acceptance"
    settings = read_record(state / "market_depth_viewer.json")
    limit = settings.get("backfill_max_load")
    if limit is not None and getloadavg()[0] >= float(limit):
        return "host load above configured threshold"
    db_limit = settings.get("backfill_max_db_open_ms")
    if db_limit is not None and _recent_crypto_db_open(int(time() // 10)) >= float(
        db_limit
    ):
        return "crypto database acquisition above configured threshold"
    return None


@lru_cache(maxsize=1)
def _recent_crypto_db_open(window):
    """Use existing recent storage telemetry rather than opening a live database."""
    now = datetime.fromtimestamp(window * 10, timezone.utc)
    cutoff = now - timedelta(seconds=90)
    maximum = 0
    for day in {cutoff.date(), now.date()}:
        path = log_dir() / f"storage-{day:%Y%m%d}.jsonl"
        with suppress(OSError):
            with path.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - 128 * 1024))
                if size > 128 * 1024:
                    stream.readline()
                for line in stream:
                    try:
                        record = json.loads(line)
                        stamp = datetime.fromisoformat(record["ts"])
                    except (ValueError, KeyError):
                        continue
                    if stamp < cutoff or record.get("kind") != "storage.summary":
                        continue
                    for venue in ("binance", "kraken", "hyperliquid"):
                        metrics = record.get("databases", {}).get(venue, {})
                        maximum = max(
                            maximum, metrics.get("open_write", {}).get("max_ms", 0)
                        )
    return maximum


def _resume_path(state, key):
    return state / "market_depth_replay_work" / f"v1-{key}.npz"


def record_checkpoint(path, artifact, capture, day):
    if not path.is_file():
        return 0
    size = path.stat().st_size
    status.record(
        "checkpoint", artifact=artifact, capture=capture, date=str(day), bytes=size
    )
    return size


def _request_matches(request, contract, day):
    return request.get("contract") == contract["id"] and request.get("date") == str(day)


@contextmanager
def worker(state):
    state.mkdir(parents=True, exist_ok=True)
    with (state / "market_depth_prepare.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def wait_for_turn(state):
    """Let a research run and the load it leaves pass instead of losing the slot.

    Research starts minutes earlier on the same half-hour cycle and shares the
    worker lock. The limit leaves a full batch before its next start.
    """
    deadline = monotonic() + TURN_WAIT_SECONDS
    while not (state / BACKFILL_PAUSE).exists():
        with worker(state) as held:
            pass
        if held and _blocking_reason(state) is None:
            return
        if monotonic() >= deadline:
            return
        sleep(TURN_POLL_SECONDS)


def wait_for_quiet(state):
    """Wait out a brief pause between stages and return any remaining blocker."""
    deadline = monotonic() + QUIET_WAIT_SECONDS
    while _blocking_reason(state) is not None:
        if (state / BACKFILL_PAUSE).exists() or monotonic() >= deadline:
            return backfill_blocker(state)
        sleep(TURN_POLL_SECONDS)
    return None


def set_priority(reader, state, selection, first=None, last=None):
    if selection == "default":
        (state / PRIORITY).unlink(missing_ok=True)
        return {}
    if not any(
        selection in (row["id"], row["root"]) for row in reader.inventory()["contracts"]
    ):
        raise LookupError(
            "Choose an instrument root or exchange:contract from the archive"
        )
    if first and last and first > last:
        raise ValueError("The last trading date must be on or after the first")
    priority = dict(
        selection=selection,
        first=str(first) if first else None,
        last=str(last) if last else None,
    )
    atomic_write_json(priority, state / PRIORITY)
    return priority


def root_priority(root):
    return next(
        (rank for rank, roots in enumerate(PRIORITY_GROUPS) if root in roots),
        len(PRIORITY_GROUPS),
    )


def _order(item, priority, requested):
    contract, day, _ = item
    first = date.fromisoformat(priority["first"]) if priority.get("first") else date.min
    last = date.fromisoformat(priority["last"]) if priority.get("last") else date.max
    preferred = (
        priority.get("selection") in (contract["id"], contract["root"])
        and first <= day <= last
    )
    return (
        not _request_matches(requested, contract, day),
        not preferred,
        root_priority(contract["root"]),
        -day.toordinal(),
        contract["id"],
    )


PLANNING_TABLES = ("coverage_daily", "recording_segments", "coverage_gaps")


def _planning_files(reader, state):
    identity = [str(reader.root), reader.revision, reader._build_fingerprint]
    key = sha256(json.dumps(identity).encode()).hexdigest()
    directory = state / "market_depth_planning" / key
    return {table: directory / f"{table}.parquet" for table in PLANNING_TABLES}


def _warm_planning_catalog(reader, state):
    """Reuse the immutable publication's metadata across scheduled runs."""
    files = _planning_files(reader, state)
    missing = {table: path for table, path in files.items() if not path.is_file()}
    if not missing:
        return True
    with reader.catalog() as db:
        db.execute("SET threads=1")
        for table, path in missing.items():
            if backfill_blocker(state):
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=path.parent) as temp:
                draft = Path(temp) / path.name
                db.execute(
                    f"COPY (SELECT * FROM main.{table}) TO ? (FORMAT PARQUET)",
                    [str(draft)],
                )
                draft.replace(path)
    return True


@contextmanager
def _planning_catalog(reader, state=None):
    if state is not None:
        files = _planning_files(reader, state)
        if all(path.is_file() for path in files.values()):
            with duckdb.connect(config={"threads": 1, "memory_limit": "384MiB"}) as db:
                db.execute("SET enable_progress_bar = false")
                for table, path in files.items():
                    db.read_parquet(str(path)).create_view(table)
                yield db
            return
    with reader.catalog() as db:
        db.execute("SET threads=1")
        # Materialize only the metadata reused across contracts.
        for table in PLANNING_TABLES:
            db.execute(f"CREATE TEMP TABLE {table} AS SELECT * FROM main.{table}")
        yield db


def _plans(reader, state, contracts=None):
    cache = state / heatmaps.CACHE
    with _planning_catalog(reader, state) as db:
        if contracts is None:
            contracts = reader.inventory(connection=db)["contracts"]
        for contract in contracts:
            _, entries = heatmaps.plan(
                reader, contract["id"], connection=db, cache=cache
            )
            days = {}
            for entry in entries:
                tile = entry[0]
                captures = days.setdefault(tile.day, [])
                if not tile.reason:
                    target = tile.path(cache) / "metadata.json"
                    captures.append((entry, {"heatmap": target}))
            for day, captures in days.items():
                yield contract, day, captures


def _error(target):
    return (
        target.parent.with_suffix(".error")
        if target.name == "metadata.json"
        else target.with_suffix(".error")
    )


def _snapshot(plans):
    counts = {
        kind: Counter(ready=0, remaining=0, unavailable=0, failed=0) for kind in KINDS
    }
    errors = []
    waiting = []
    for item in plans:
        contract, day, captures = item
        needs_work = False
        for kind in KINDS:
            targets = [targets[kind] for *_, targets in captures if kind in targets]
            missing = [target for target in targets if not target.is_file()]
            failed = [
                (target, _error(target))
                for target in missing
                if _error(target).is_file()
            ]
            counts[kind]["failed"] += bool(failed)
            if targets:
                counts[kind]["remaining" if missing else "ready"] += 1
            else:
                counts[kind]["unavailable"] += 1
            needs_work |= bool(missing)
            for _, marker in failed:
                try:
                    detail = marker.read_text(errors="replace")[:500]
                except FileNotFoundError:
                    continue
                errors.append(
                    dict(
                        contract=contract["id"], date=str(day), kind=kind, error=detail
                    )
                )
        if needs_work:
            waiting.append(item)
    return counts, errors, waiting


def _coverage(plans):
    return dict(
        available=len(plans),
        contracts=len({contract["id"] for contract, _, _ in plans}),
        trading_dates=len({day for _, day, _ in plans}),
    )


def progress(reader, state, *, refresh=False):
    report = read_record(state / PROGRESS)
    if set(report.get("counts", {})) != set(KINDS):
        report = {}
    if (
        refresh
        or report.get("archive") != str(reader.root)
        or report.get("revision") != reader.revision
    ):
        plans = list(_plans(reader, state))
        counts, errors, waiting = _snapshot(plans)
        report = dict(
            **_coverage(plans),
            counts=counts,
            remaining=len(waiting),
            errors=errors,
            revision=reader.revision,
            archive=str(reader.root),
        )
    if report.get("current"):
        try:
            with (state / "market_depth_prepare.lock").open() as lock:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                report["current"] = None
        except BlockingIOError:
            pass
        except FileNotFoundError:
            report["current"] = None
    return dict(report, priority=read_record(state / PRIORITY))


def _prepare_heatmap(reader, state, entry, deadline):
    tile, capture, raw, gaps, rule = entry
    target = tile.path(state / heatmaps.CACHE)
    marker = target.with_suffix(".error")
    checkpoints = checkpoint_directory(
        state / "market_depth_replay", capture, reader.revision, reader.stale_ns
    )
    try:
        heatmaps.prepare_tile(
            visual,
            reader.raw_path(raw),
            tile,
            capture,
            gaps,
            rule,
            reader.stale_ns,
            target,
            checkpoints=checkpoints,
            deadline=deadline,
            resume=_resume_path(state, tile.key),
        )
        marker.unlink(missing_ok=True)
        status.record(
            "published", artifact="heatmap", capture=capture["id"], date=str(tile.day)
        )
        return True
    except TimeoutError:
        marker.unlink(missing_ok=True)
        record_checkpoint(
            _resume_path(state, tile.key), "heatmap", capture["id"], tile.day
        )
        return False
    except EXPECTED_ERRORS as exc:
        write_failure(marker, exc)
        return False


def _needs_heatmap(state, tile):
    if tile.reason:
        return False
    target = tile.path(state / heatmaps.CACHE)
    if (target / "metadata.json").is_file():
        return False
    return not retry_later(target.with_suffix(".error"), resumable=True)


def _prepare_requested_heatmap(reader, state, request):
    day = date.fromisoformat(request["date"])
    deadline = perf_counter() + REQUEST_BATCH_SECONDS
    _, entries = heatmaps.plan(
        reader, request["contract"], day, day, cache=state / heatmaps.CACHE
    )
    for entry in entries:
        tile = entry[0]
        if (
            tile.reason
            or (tile.path(state / heatmaps.CACHE) / "metadata.json").is_file()
        ):
            continue
        if not _needs_heatmap(state, tile):
            # A capture that cannot be drawn is retried with the backlog, not ahead of it.
            continue
        if perf_counter() >= deadline:
            return False
        if not _prepare_heatmap(reader, state, entry, deadline) and _needs_heatmap(
            state, tile
        ):
            return False
    return True


def prepare_retained_heatmaps(reader, state, *, futures_only=False):
    """Prepare futures tiles as they are found, within the shared worker budget."""
    started = perf_counter()
    deadline = started + TILE_BATCH_SECONDS
    cache = state / heatmaps.CACHE
    priority, requested = (
        read_record(state / PRIORITY),
        requested_heatmap(reader, state),
    )
    selection = priority.get("selection", "")
    group_count = len(PRIORITY_GROUPS) + 1
    turn = read_record(state / TILE_ROTATION).get("turn", 0) % group_count
    seen = set()
    counts = Counter(ready=0, missing=0, unavailable=0)
    results = []

    def exhausted():
        return (
            len(results) >= TILE_BATCH_CAPTURES
            or perf_counter() >= deadline
            or backfill_blocker(state) is not None
        )

    def prepare_contract(db, contract, first=None, last=None):
        _, entries = heatmaps.plan(
            reader, contract, first, last, connection=db, cache=cache
        )
        for entry in reversed(entries):
            if exhausted():
                return
            tile, capture, *_ = entry
            kind = (
                (capture.get("instrument_type") or "").split("@", 1)[0]
                if capture
                else None
            )
            if futures_only and capture is not None and kind not in ("FUT", "FUTURES"):
                continue
            key = contract, tile.day, tile.key
            if key in seen:
                continue
            seen.add(key)
            if tile.reason:
                counts["unavailable"] += 1
                continue
            if (tile.path(cache) / "metadata.json").is_file():
                counts["ready"] += 1
            elif not _needs_heatmap(state, tile):
                counts["missing"] += 1
            else:
                begin = perf_counter()
                target = tile.path(cache)
                success = _prepare_heatmap(
                    reader, state, entry, min(deadline, begin + REPLAY_SLICE_SECONDS)
                )
                counts["ready" if success else "missing"] += 1
                checkpoint = _resume_path(state, tile.key)
                row = dict(
                    contract=contract,
                    date=str(tile.day),
                    ready=success,
                    seconds=round(perf_counter() - begin, 3),
                    bytes=sum(path.stat().st_size for path in target.glob("*.npz"))
                    if success
                    else 0,
                    checkpoint_bytes=checkpoint.stat().st_size
                    if checkpoint.is_file()
                    else 0,
                    error=read_failure(target.with_suffix(".error")),
                )
                results.append(row)
                print(f"Archive heatmap {row}", file=sys.stderr, flush=True)

    with (
        reader.catalog() if ":" in selection else _planning_catalog(reader, state) as db
    ):
        if ":" in selection:
            first = (
                date.fromisoformat(priority["first"]) if priority.get("first") else None
            )
            last = (
                date.fromisoformat(priority["last"]) if priority.get("last") else None
            )
            # An exact operator priority needs only its own retained catalog partitions.
            with suppress(LookupError):
                prepare_contract(db, selection, first, last)
        if not results and not exhausted():
            directory = [
                row
                for row in reader.inventory(connection=db)["contracts"]
                if not futures_only or row["delivery_code"] is not None
            ]

            def order(row):
                requested_order, preferred, group, day, contract = _order(
                    (row, row["latest_date"], ()), priority, requested
                )
                return (
                    requested_order,
                    preferred,
                    (group - turn) % group_count,
                    day,
                    contract,
                )

            directory.sort(key=order)
            for contract in directory:
                if exhausted():
                    break
                prepare_contract(db, contract["id"])
    if results:
        atomic_write_json({"turn": (turn + 1) % group_count}, state / TILE_ROTATION)
    return dict(
        scanned=dict(counts),
        budget_reached=exhausted(),
        results=results,
        seconds=round(perf_counter() - started, 3),
    )


def limit_parallelism():
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)


def prepare_scheduled(reader, state):
    if blocker := backfill_blocker(state):
        return dict(revision=reader.revision, paused=blocker)
    with status.stage("heatmaps"):
        request = requested_heatmap(reader, state)
        if request:
            if not _prepare_requested_heatmap(reader, state, request):
                return dict(revision=reader.revision, heatmap_pending=True)
            if not request.get("quotes") or archive_quotes.prepare(
                reader, state, request["contract"], date.fromisoformat(request["date"])
            ):
                atomic_write_json(request, state / HEATMAP_COMPLETED)
        result = prepare_retained_heatmaps(reader, state)
    if not backfill_blocker(state):
        with status.stage("inventory"):
            report = dict(progress(reader, state, refresh=True), updated=time())
            atomic_write_json(report, state / PROGRESS)
    return dict(revision=reader.revision, heatmaps=result)
