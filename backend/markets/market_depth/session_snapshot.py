"""Point-in-time order book views from checked archive replay."""

from math import floor

import pyarrow.parquet as pq

from . import session_replay
from .coverage import AliasCoverage, CLOSURE
from .history import SECOND
from .replay_checkpoints import indexed_replay, replay_recording


def book_at(path, alias, timestamp, levels, gaps):
    stale_ns = 60 * SECOND
    with pq.ParquetFile(path, page_checksum_verification=True) as raw:
        definition = session_replay.instrument(raw, alias)
        replay = indexed_replay(
            session_replay,
            session_replay.Grid(timestamp, timestamp + 1, 1),
            definition,
            None,
            stale_ns,
            AliasCoverage(gaps or ()),
        )
        replay_recording(session_replay, raw, replay, None)
    if gaps is None:
        replay.continuity.interrupt(timestamp, "coverage_unavailable")
    return snapshot(
        replay, gaps or (), timestamp, stale_ns, levels, (1, 5, 10, 20, 50), 10, None
    )


def market_status(replay, gaps, timestamp, stale_ns):
    closures = [
        row
        for row in gaps
        if row["alias"] == replay.alias
        and row["reason"] == CLOSURE
        and row["start_ns"] <= timestamp < row["end_ns"]
    ]
    if replay.lifecycle is None:
        return "no_definition"
    if closures:
        return "scheduled_closure"
    if replay.last_event is None:
        return "no_market_data"
    if replay.first_outage(replay.last_event, timestamp + 1) is not None:
        return "outage"
    if timestamp - replay.last_event > stale_ns:
        return "stale"
    return "observed"


def snapshot(
    replay, gaps, timestamp, stale_ns, levels, bands, bucket_ticks, price_range
):
    pips, multiplier = replay.pips, replay.size_multiplier
    continuity = replay.continuity
    books = {}
    for name, bid in (("bid", True), ("ask", False)):
        side = replay.depth[bid]
        rows = [
            (key * side.sign, size)
            for key, size in ((key, side.sizes[key]) for key in side.prices)
        ]
        books[name] = [
            dict(
                price=price * pips,
                price_ticks=int(price),
                size=size / multiplier,
                verified=bool(continuity.verified(bid, price)),
            )
            for price, size in rows
        ]
    best_bid = books["bid"][0]["price_ticks"] if books["bid"] else None
    best_ask = books["ask"][0]["price_ticks"] if books["ask"] else None

    def band_sums(rows, best, direction):
        # Bands count ticks from the side's own best price, inclusive.
        return {
            str(width): sum(
                row["size"]
                for row in rows
                if best is not None
                and 0 <= direction * (best - row["price_ticks"]) < width
            )
            for width in bands
        }

    buckets = {}
    for name in ("bid", "ask"):
        for row in books[name]:
            low = floor(row["price_ticks"] / bucket_ticks) * bucket_ticks
            item = buckets.setdefault(
                low,
                dict(
                    low=low * pips,
                    high=(low + bucket_ticks - 1) * pips,
                    bid=0.0,
                    ask=0.0,
                ),
            )
            item[name] += row["size"]
    ladder = None
    if price_range is not None:
        low, high = (round(value / pips) for value in price_range)
        buckets = {
            key: item
            for key, item in buckets.items()
            if key <= high and key + bucket_ticks - 1 >= low
        }
        sizes = {
            name: {row["price_ticks"]: row["size"] for row in books[name]}
            for name in ("bid", "ask")
        }
        ladder = [
            dict(
                price=tick * pips,
                bid=sizes["bid"].get(tick, 0.0),
                ask=sizes["ask"].get(tick, 0.0),
            )
            for tick in range(high, low - 1, -1)
        ]
    last_event = replay.last_event
    return {
        "alias": replay.alias,
        "timestamp_ns": timestamp,
        "price_tick": pips,
        "size_multiplier": multiplier,
        "market_status": market_status(replay, gaps, timestamp, stale_ns),
        "book_state": continuity.state,
        "book_trusted": continuity.trusted,
        "all_levels_verified": continuity.full,
        "depth_valid": replay.depth_valid,
        "last_market_event_ns": last_event,
        "seconds_since_last_market_event": None
        if last_event is None
        else (timestamp - last_event) / SECOND,
        "best_bid": None if best_bid is None else best_bid * pips,
        "best_ask": None if best_ask is None else best_ask * pips,
        "spread_ticks": None
        if best_bid is None or best_ask is None
        else best_ask - best_bid,
        "bid_levels": len(books["bid"]),
        "ask_levels": len(books["ask"]),
        "bid_total": sum(row["size"] for row in books["bid"]),
        "ask_total": sum(row["size"] for row in books["ask"]),
        "bid": books["bid"][:levels],
        "ask": books["ask"][:levels],
        "bands_from_best": {
            "bid": band_sums(books["bid"], best_bid, 1),
            "ask": band_sums(books["ask"], best_ask, -1),
        },
        "bucket_ticks": bucket_ticks,
        "price_buckets": [buckets[key] for key in sorted(buckets, reverse=True)],
        "ladder": ladder,
    }
