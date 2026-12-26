"""Bounded as-of reads using the shared crypto archives and Market Depth tiles."""

from collections import defaultdict
from contextlib import suppress

from backend.markets.crypto.book_validity import (
    UNKNOWN_AGE,
    VALIDATED,
    needs_exchange_time,
)
from backend.markets.crypto.continuous_books import (
    Recorder,
    Replay,
    ReplayContinuityError,
    archived_rows,
)
from backend.markets.crypto.flow_api import analytical_connection
from backend.markets.crypto.model import MINUTE
from backend.markets.crypto.order_book import DEPTH
from backend.markets.crypto.store import existing
from backend.storage import LockTimeout, StorageUnavailable

from . import crypto_tiles
from .crypto_aggregate import Book, MAX_AGE_MS, decimal, fx_rank, fx_sources
from .crypto_tiles import freshness_windows

FX_AGE_MS = 15 * MINUTE
LOOKBACK = MAX_AGE_MS - 1


def _fx_observations(store, exchange, cutoffs, ids):
    # Constant predicates let the archive skip observation row groups in the
    # gaps between sparse cutoffs. The grid still verifies each vintage.
    windows = freshness_windows([at - MINUTE for at in cutoffs], FX_AGE_MS)
    predicates = " OR ".join("(time_ms BETWEEN ? AND ?)" for _ in windows)
    params = [bound for window in windows for bound in window]
    with existing(store.storage.database_for(exchange)) as con:
        if con is None:
            return []
        return con.execute(
            f"""
            WITH grid AS (SELECT unnest(?::BIGINT[]) AS cutoff)
            SELECT cutoff, instrument, time_ms + ?, close
            FROM crypto_observations JOIN grid
              ON time_ms BETWEEN cutoff - ? AND cutoff - ?
              AND received_ns <= cutoff * 1000000
            WHERE feed = 'bars' AND instrument IN (SELECT unnest(?))
              AND ({predicates}) AND close > 0
            QUALIFY row_number() OVER (
                PARTITION BY cutoff, instrument ORDER BY time_ms DESC, received_ns DESC
            ) = 1
            """,
            [cutoffs, MINUTE, FX_AGE_MS + MINUTE, MINUTE, ids, *params],
        ).fetchall()


def fx_rates(store, cutoffs, quotes, catalog=()):
    """Select closed direct FX bars using only vintages known at each cutoff."""
    sources = defaultdict(dict)
    for instrument, item in fx_sources(catalog, quotes).items():
        sources[item.exchange][instrument] = item.base
    result = defaultdict(dict)
    for exchange, ids in sources.items():
        with suppress(LockTimeout, StorageUnavailable):
            for cutoff, instrument, closed, price in _fx_observations(
                store, exchange, cutoffs, list(ids)
            ):
                currency = ids[instrument]
                previous = result[cutoff].get(currency)
                if previous is None or fx_rank(currency, closed, instrument) > fx_rank(
                    currency, previous[1], previous[2]
                ):
                    result[cutoff][currency] = (price, closed, instrument)
    return result


def normalized_levels(levels):
    return tuple(
        (decimal(level["price"]), decimal(level["quantity"]))
        if isinstance(level, dict)
        else tuple(map(decimal, level))
        for level in levels
    )


def recorded_states(store, ids, cutoffs):
    """Stream native revisions and materialize only the books at requested cuts."""
    replay = Replay()
    previous = {}
    next_cut = dict.fromkeys(ids, 0)
    result = defaultdict(dict)

    def advance(key, before):
        index = next_cut[key]
        received, event, status, sequence, _ = previous.get(
            key, (None, None, None, None, 0)
        )
        snapshot = None
        while index < len(cutoffs) and cutoffs[index] < before:
            at = cutoffs[index]
            if received is not None and (status or at - received <= MAX_AGE_MS):
                if snapshot is None:
                    if status:
                        bids, asks = (), ()
                    else:
                        bids, asks = (
                            tuple(
                                (price, side[price])
                                for price in sorted(side, reverse=reverse)[:DEPTH]
                            )
                            for side, reverse in zip(
                                replay.states[key][2], (True, False), strict=True
                            )
                        )
                    snapshot = Book(
                        received, bids, asks, event, status, "incremental", sequence
                    )
                result[at][key] = snapshot
            index += 1
        next_cut[key] = index

    for row in archived_rows(store, ids, cutoffs[0] - LOOKBACK, cutoffs[-1] + 1):
        key = row["instrument"]
        received = row["time_ms"]
        available = max(received, row.get("available_ms") or received)
        # Within a listing, availability cannot precede an earlier applied revision.
        available = max(available, previous.get(key, (None, None, None, None, 0))[-1])
        advance(key, available)
        if available > cutoffs[-1]:
            continue
        try:
            sides = replay.apply(row)
            status = (
                None if sides is not None else (row["reason"] or "unbridged_recording")
            )
        except ReplayContinuityError:
            replay.states.pop(key, None)
            status = "broken_recording"
        previous[key] = received, row["event_ms"], status, row["sequence"], available
    for key in ids:
        advance(key, cutoffs[-1] + 1)
    return result


def historical_states(store, state, items, cutoffs, recorded=False):
    recorded_ids = tuple(
        item.id for item in items if recorded and item.id in Recorder.instruments
    )
    snapshots = defaultdict(dict)
    sampled = defaultdict(list)
    for item in items:
        if item.id not in recorded_ids:
            sampled[item.exchange].append(item)
    with analytical_connection() as con:
        con.execute("SET threads=1")
        # Schema inspection and the scan bind the same immutable Parquet files.
        con.execute("SET parquet_metadata_cache=true")
        for exchange, listings in sampled.items():
            try:
                with store.read_lock((exchange,)):
                    for (
                        key,
                        at,
                        received,
                        event,
                        status,
                        bids,
                        asks,
                        _,
                    ) in crypto_tiles.synchronized_samples(
                        con, state, store, listings, cutoffs, LOOKBACK
                    ):
                        if (
                            status in (None, VALIDATED)
                            and event is None
                            and needs_exchange_time(key)
                        ):
                            status = UNKNOWN_AGE
                        snapshots[at][key] = Book(
                            received,
                            normalized_levels(bids),
                            normalized_levels(asks),
                            event,
                            None if status == VALIDATED else status,
                            "sampled" if status else "legacy_sample",
                        )
            except (LockTimeout, StorageUnavailable, OSError):
                for at in cutoffs:
                    for item in listings:
                        snapshots[at][item.id] = Book(
                            None, (), (), status="archive_unavailable"
                        )
    if recorded_ids:
        try:
            with store.read_lock(("binance",)):
                for at, books in recorded_states(store, recorded_ids, cutoffs).items():
                    snapshots[at].update(books)
        except (LockTimeout, StorageUnavailable, OSError):
            for at in cutoffs:
                for key in recorded_ids:
                    snapshots[at][key] = Book(
                        None, (), (), status="recording_unavailable"
                    )
    return snapshots
