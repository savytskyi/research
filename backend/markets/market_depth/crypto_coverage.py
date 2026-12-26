"""Small daily indexes of retained Crypto observations, without reading book levels."""

from calendar import monthrange
from contextlib import nullcontext, suppress
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from backend.common.common import atomic_write_json
from backend.markets.crypto.continuous_books import Recorder, directory
from backend.markets.crypto.flow_api import analytical_connection
from backend.markets.crypto.flow_rollup import (
    BLOCK,
    cached_blocks,
    cache_folder,
    files_by_block,
)
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import DAY, MINUTE
from . import crypto_tiles
from .heatmap import _merge

CACHE = "crypto-coverage-v1"
BATCH_SECONDS = 75
# A page load may scan this much unindexed raw depth. The worker indexes the rest.
SCAN_BYTES = 32 * 1024**2
# Opening a file on the archive drive costs far more than its bytes suggest. Recent days
# hold hundreds of small batches until they are compacted.
FILE_COST = 4 * 1024**2


def _millisecond(day):
    return (
        int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
        * 1000
    )


def _partition(store, exchange, day, start):
    revisions = directory(store)
    paths = [
        str(path)
        for partition in (day - timedelta(days=1), day)
        for path in sorted((revisions / partition.isoformat()).glob("*.parquet"))
        if int(path.name.split("-", 1)[0]) < start + DAY
        and int(path.name.split("-", 2)[1]) >= start
    ]
    return {
        "books": store.files(exchange, "books", start, start + DAY),
        "trades": store.files(exchange, "trades", start, start + DAY),
        "incremental": paths
        if any(key.startswith(exchange + ":") for key in Recorder.instruments)
        else [],
    }


def _index(con, files, feed, start, exchange):
    if not files:
        return {}
    stamp = "time_us // 1000" if feed == "trades" else "time_ms"
    gaps = "count(*) FILTER (WHERE kind = 'gap')" if feed == "incremental" else "0"
    if feed == "incremental":
        observation = "FILTER (WHERE kind <> 'gap')"
    else:
        observation = ""
    summary = {}
    rows = con.execute(
        f"""
        WITH input AS (SELECT instrument, {stamp} AS stamp{", kind" if feed == "incremental" else ""}
                       FROM read_parquet(?) {"WHERE len(bids)>0 AND len(asks)>0" if feed == "books" else ""})
        SELECT instrument, (stamp - $2) // $3 AS minute,
               min(stamp) {observation}, max(stamp) {observation}, {gaps}
        FROM input WHERE stamp >= $2 AND stamp < $4 AND starts_with(instrument, $5)
        GROUP BY 1, 2 ORDER BY 1, 2
        """,
        [files, start, MINUTE, start + DAY, exchange + ":"],
    ).fetchall()
    for instrument, minute, first, last, gaps in rows:
        item = summary.setdefault(
            instrument, dict(first=None, last=None, minutes=[], resets=0)
        )
        item["resets"] += gaps
        if first is not None:
            item["minutes"].append((minute, minute + 1))
            item["last"] = last
            if item["first"] is None:
                item["first"] = first
    for item in summary.values():
        item["minutes"] = _merge(item["minutes"])
    return summary


def _extend(previous, additions):
    updated = previous.copy()
    for instrument, added in additions.items():
        old = updated.get(instrument)
        if old is None:
            updated[instrument] = added
            continue
        first = [value for value in (old["first"], added["first"]) if value is not None]
        last = [value for value in (old["last"], added["last"]) if value is not None]
        updated[instrument] = dict(
            first=min(first, default=None),
            last=max(last, default=None),
            minutes=_merge(old["minutes"] + added["minutes"]),
            resets=old["resets"] + added["resets"],
        )
    return updated


def _update_feed(con, paths, feed, start, exchange, cached):
    fingerprint = sha256("\n".join(paths).encode()).hexdigest()
    if cached.get("key") == fingerprint:
        return {**cached, "files": paths}
    previous = cached.get("files")
    if previous is not None and set(previous).issubset(paths):
        retained = set(previous)
        additions = [path for path in paths if path not in retained]
        listings = _extend(
            cached["listings"], _index(con, additions, feed, start, exchange)
        )
    else:
        listings = _index(con, paths, feed, start, exchange)
    return dict(key=fingerprint, files=paths, listings=listings)


def _day(con, store, state, item, day):
    from .preparation_records import read_record

    start = _millisecond(day)
    sources = _partition(store, item.exchange, day, start)
    path = state / crypto_tiles.CACHE / CACHE / item.exchange / f"{day}.json"
    previous = read_record(path)
    if con is not None:
        current = {
            feed: _update_feed(
                con, paths, feed, start, item.exchange, previous.get(feed, {})
            )
            for feed, paths in sources.items()
        }
        if current != previous and (previous or any(sources.values())):
            with suppress(OSError):
                atomic_write_json(current, path)
        pending = False
    else:
        current = {}
        pending = False
        for feed, paths in sources.items():
            cached = previous.get(feed, {})
            known = cached.get("files")
            pending |= known != paths if known is not None else bool(cached or paths)
            # Reuse an indexed prefix only while its source files still exist.
            # Compaction or removal invalidates the displayed coverage until reindexed.
            if known is not None and set(known).issubset(paths):
                current[feed] = cached
    feeds = {
        feed: current.get(feed, {}).get("listings", {}).get(item.id) for feed in sources
    }
    observed = [
        value for value in feeds.values() if value and value["first"] is not None
    ]
    books = feeds["books"]
    minutes = sum(b - a for a, b in books["minutes"]) if books else 0
    book_ready = 0
    if books:
        groups = files_by_block(
            sources["books"], start // BLOCK, (start + DAY) // BLOCK - 1
        )
        for hour in range(start, start + DAY, crypto_tiles.SPAN):
            first = (hour - start) // MINUTE
            stop = first + crypto_tiles.SPAN // MINUTE
            if not any(a < stop and b > first for a, b in books["minutes"]):
                continue
            paths = sorted(
                {
                    name
                    for block in range(
                        hour // BLOCK, (hour + crypto_tiles.SPAN) // BLOCK
                    )
                    for name in groups.get(block, ())
                }
            )
            if (
                paths
                and (
                    crypto_tiles.tile_path(
                        state, item, hour, paths, store.directory(item.exchange)
                    )
                    / "metadata.json"
                ).is_file()
            ):
                book_ready += 1
    trade_ready = (
        cached_blocks(
            cache_folder(state / "crypto_flow_rollups", item),
            sources["trades"],
            start,
            start + DAY,
        )
        if feeds["trades"]
        else ()
    )
    return dict(
        session_date=str(day),
        start_ms=start,
        end_ms=start + DAY,
        session_status="indexing"
        if pending
        else "complete"
        if minutes == 1440
        else "partial"
        if observed
        else "no data",
        coverage_pct=100 * minutes / 1440 if observed else None,
        first_recorded_ns=min((row["first"] for row in observed), default=None)
        * 1_000_000
        if observed
        else None,
        last_recorded_ns=max((row["last"] for row in observed), default=None)
        * 1_000_000
        if observed
        else None,
        feeds=feeds,
        index_pending=pending,
        ready_book_hours=book_ready,
        ready_trade_blocks=len(trade_ready),
    )


def _month_days(month):
    today = datetime.now(timezone.utc).date()
    for offset in range(monthrange(month.year, month.month)[1]):
        day = month + timedelta(days=offset)
        if day > today:
            break
        yield day


def calendar(root, item, month, *, prepared_only=False):
    store = FlowStorage(root)
    state = root / "state"
    connection = nullcontext() if prepared_only else analytical_connection()
    with connection as con:
        if con is not None:
            con.execute("SET threads=1")
        days = []
        for day in _month_days(month):
            with store.read_lock((item.exchange,)):
                days.append(_day(con, store, state, item, day))
    if any(row["index_pending"] for row in days):
        _request_month(state, item, month)
    return dict(days=days, timezone="UTC")


def _request_month(state, item, month):
    from .preparation_records import read_record

    path = _request_path(state, item.exchange)
    request = dict(instrument=item.id, month=str(month))
    # One outstanding month per venue. Switching listings within that
    # venue uses the same index and must not replace the scheduled job.
    if read_record(path).get("month") != request["month"]:
        with suppress(OSError):
            atomic_write_json(request, path)


def _request_path(state, exchange):
    return state / crypto_tiles.CACHE / CACHE / exchange / "requested.json"


def prepare_requested(root, state, listings):
    """Refresh requested months on the existing worker, newest day first."""
    from .preparation_records import read_record

    store = FlowStorage(root)
    deadline = perf_counter() + BATCH_SECONDS
    prepared = 0
    exchanges = {item.exchange for item in listings.values()}
    requests = []
    for exchange in exchanges:
        path = _request_path(state, exchange)
        with suppress(FileNotFoundError):
            requests.append((path.stat().st_mtime, path))
    if not requests:
        return None
    with analytical_connection() as con:
        con.execute("SET threads=1")
        for _, path in sorted(requests):
            request = read_record(path)
            item = listings.get(request.get("instrument"))
            if item is None:
                continue
            month = date.fromisoformat(request["month"])
            for day in reversed(list(_month_days(month))):
                if perf_counter() >= deadline:
                    return dict(days=prepared, more=True)
                with store.read_lock((item.exchange,)):
                    if _day(None, store, state, item, day)["index_pending"]:
                        _day(con, store, state, item, day)
                        prepared += 1
            # Keep the one small request file so a reader publishing another
            # month cannot race with a worker removing it.
    return dict(days=prepared, more=False)


def _partition_dates(path, today):
    for entry in path.glob("????-??-??"):
        with suppress(ValueError):
            day = date.fromisoformat(entry.name)
            if day <= today:
                yield day


def _indexed_books(state, exchange, day, files):
    """Return (listings, complete) from the daily index, or None if it is unusable."""
    from .preparation_records import read_record

    path = state / crypto_tiles.CACHE / CACHE / exchange / f"{day}.json"
    cached = read_record(path).get("books", {})
    known = cached.get("files")
    if not known or not set(known).issubset(files):
        return None
    return cached["listings"], len(known) == len(files)


def _scan_cost(files):
    opening = len(files) * FILE_COST
    if opening > SCAN_BYTES:
        return opening
    return opening + sum(Path(path).stat().st_size for path in files)


def _sample_coverage(con, store, state, item, day, allowance):
    """Prefer the daily index. Return the row and the remaining scan allowance."""
    start = _millisecond(day)
    files = store.files(item.exchange, "books", start, start + DAY)
    indexed = _indexed_books(state, item.exchange, day, files)
    pending = False
    if indexed:
        listings, complete = indexed
        pending = not complete
        row = listings.get(item.id) or dict(first=None, last=None, minutes=[])
        first, last = row["first"], row["last"]
        minutes = sum(b - a for a, b in row["minutes"])
    elif files and (cost := _scan_cost(files)) > allowance:
        first, last, minutes, pending = None, None, 0, True
    elif files:
        allowance -= cost
        first, last, minutes = con.execute(
            """
            SELECT min(time_ms), max(time_ms), count(DISTINCT time_ms // 60000)
            FROM read_parquet(?)
            WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
            """,
            [files, item.id, start, start + DAY],
        ).fetchone()
    else:
        first, last, minutes = None, None, 0
    row = dict(
        session_date=day,
        session_status="complete"
        if minutes == 1440
        else "partial"
        if minutes
        else "indexing"
        if pending
        else "no data",
        coverage_pct=100 * minutes / 1440 if minutes else None,
        first_recorded_ns=first * 1_000_000 if first is not None else None,
        last_recorded_ns=last * 1_000_000 if last is not None else None,
        index_pending=pending,
    )
    return row, allowance


def selection_window(root, item, first=None, last=None, *, now=None):
    """Select UTC dates over retained sampled depth for one listing."""
    from .selection import default_window

    now = now or datetime.now(timezone.utc)
    today = now.date()
    if (first is None) != (last is None) or first and not 0 <= (last - first).days < 31:
        raise ValueError("Choose up to 31 UTC dates")
    store = FlowStorage(root)
    state = root / "state"
    allowance = SCAN_BYTES
    with store.read_lock((item.exchange,)), analytical_connection() as con:
        partitions = set(
            _partition_dates(store.directory(item.exchange) / "books", today)
        )
        days = {}

        def inspect(day):
            nonlocal allowance
            if day not in days:
                days[day], allowance = _sample_coverage(
                    con, store, state, item, day, allowance
                )
            return days[day]

        if first is None:
            latest = next(
                (
                    day
                    for day in sorted(partitions, reverse=True)
                    # An unindexed day may hold this listing, so do not skip past it.
                    if inspect(day)["first_recorded_ns"] is not None
                    or days[day]["index_pending"]
                ),
                None,
            )
            window = default_window(today, latest)
            first, last = window["from_date"], window["through"]
        # Newest first, so recent days use the scan allowance.
        selected = [day for day in sorted(partitions) if first <= day <= last]
        result = [inspect(day) for day in reversed(selected)][::-1]
    pending = [row["session_date"] for row in result if row["index_pending"]]
    if pending:
        _request_month(state, item, pending[-1].replace(day=1))
    return dict(
        from_date=first,
        through=last,
        start_ms=_millisecond(first),
        end_ms=min(_millisecond(last) + DAY, int(now.timestamp() * 1000)),
        historical=last < today,
        days=result,
    )
