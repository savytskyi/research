"""Incrementally prepare selected Crypto viewports using the shared worker lock."""

from shutil import rmtree
from time import perf_counter

from backend.common.common import atomic_write_json
from backend.markets.crypto.catalog import (
    GROUPS,
    catalog_path,
    instruments,
    load,
    now_ms,
)
from backend.markets.crypto.depth_summary import LISTINGS
from backend.markets.crypto.flow_api import analytical_connection
from backend.markets.crypto.flow_rollup import (
    BLOCK,
    VERSION,
    cache_folder,
    cached_blocks,
    files_by_block,
    summarize,
)
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import DAY, HOUR, MINUTE
from backend.markets.crypto.spot_venues import SOCKETS
from . import crypto_profiles, crypto_tiles

REQUEST = "market_depth_crypto_request.json"
MAX_SECONDS = 75
MAX_TILES = 64
DEPTH_BUDGET = 256 * 1024**2
TRADE_BUDGET = 256 * 1024**2
PROFILE_BUDGET = 1024**3
# The default chart opens a week of one of these listings.
DEFAULT_SPAN = 7 * DAY
DEFAULTS = (
    "binance:spot:BTCUSDT",
    "kraken:spot:XXBTZUSD",
    "hyperliquid:perp:BTC",
    "binance:spot:ETHUSDT",
    "kraken:spot:XETHZUSD",
    "hyperliquid:perp:ETH",
)


def bytes_used(path):
    return sum(
        entry.stat().st_size for entry in path.rglob("*.parquet") if entry.is_file()
    )


def listing_paths(root):
    return tuple(
        catalog_path(root, venue, group)
        for venue, group in (*GROUPS, *((venue, "spot") for venue in SOCKETS))
    )


def listings(root):
    return instruments(root, snapshots=[load(path) for path in listing_paths(root)])


def request(state, item, start, end):
    from .preparation_records import read_record

    # Round by UTC date so a series of small pans doesn't republish the queue.
    since = start // DAY * DAY
    until = (end + DAY - 1) // DAY * DAY
    work = dict(instrument=item.id, start=since, end=until)
    if read_record(state / REQUEST) != work:
        atomic_write_json(work, state / REQUEST)


def trim_profiles(state, budget=PROFILE_BUDGET):
    """Drop the oldest profiles over the budget, including superseded copies."""
    folder = state / crypto_tiles.CACHE / crypto_profiles.FOLDER
    tiles = sorted(
        (path.parent.stat().st_mtime, path.parent)
        for path in folder.glob("*/metadata.json")
    )
    sizes = {path: bytes_used(path) for _, path in tiles}
    total = sum(sizes.values())
    for _, path in tiles:
        if total <= budget:
            break
        rmtree(path)
        total -= sizes[path]
    return total


def prepare_profiles(store, state, items, start, end, deadline):
    """Return how many hours remain for the first unfinished listing."""
    for item in items:
        with store.read_lock((item.exchange,)), analytical_connection() as con:
            con.execute("SET threads=1")
            # A wide chart and a close zoom read different tiles of these hours.
            for wide in (True, False) if item.id in LISTINGS else (False,):
                _, missing = crypto_profiles.prepare(
                    con,
                    state,
                    store,
                    item,
                    start,
                    end,
                    deadline - perf_counter(),
                    wide=wide,
                )
                if missing:
                    return len(missing)
    return 0


def prepare(root, state, items, start, end, *, trades=False):
    """Prepare complete tiles only. Bound a pass and never write raw storage."""
    if not 0 <= start < end <= start + 32 * DAY:
        raise ValueError("Choose a preparation range up to 32 UTC days")
    store = FlowStorage(root)
    end = min(end, (now_ms() - 5 * MINUTE) // crypto_tiles.SPAN * crypto_tiles.SPAN)
    deadline = perf_counter() + MAX_SECONDS
    if end > start:
        # Averages serve the default chart, so finish them before the other tiles.
        missing = prepare_profiles(store, state, items, start, end, deadline)
        if missing:
            return dict(prepared=0, profile_hours_missing=missing, more=True)
    prepared = 0
    depth_dir = state / crypto_tiles.CACHE / crypto_tiles.FOLDER
    trade_dir = state / "crypto_flow_rollups"
    depth_size = bytes_used(depth_dir)
    trade_size = bytes_used(trade_dir / VERSION) if trades else 0
    tiles = list(crypto_tiles.parts(start, end)) if end > start else []
    for base, _, _ in reversed(tiles):
        for item in items:
            if prepared >= MAX_TILES or perf_counter() >= deadline:
                return dict(prepared=prepared, more=True)
            with store.read_lock((item.exchange,)):
                files = store.files(
                    item.exchange, "books", base, base + crypto_tiles.SPAN
                )
                if not files:
                    continue
                path = crypto_tiles.tile_path(
                    state, item, base, files, store.directory(item.exchange)
                )
                if (path / "metadata.json").is_file() and not trades:
                    continue
                with analytical_connection() as con:
                    con.execute("SET threads=1")
                    if (
                        not (path / "metadata.json").is_file()
                        and depth_size < DEPTH_BUDGET
                    ):
                        crypto_tiles.prepare_tile(con, state, store, item, base, files)
                        depth_size += bytes_used(path)
                        prepared += 1
                    if trades and trade_size < TRADE_BUDGET:
                        for left in range(base, base + crypto_tiles.SPAN, HOUR):
                            if perf_counter() >= deadline:
                                return dict(prepared=prepared, more=True)
                            right = left + HOUR
                            prints = store.files(item.exchange, "trades", left, right)
                            if not prints or trade_size >= TRADE_BUDGET:
                                continue
                            folder = cache_folder(trade_dir, item)
                            groups = files_by_block(
                                prints, left // BLOCK, right // BLOCK - 1
                            )
                            if len(cached_blocks(folder, prints, left, right)) == len(
                                groups
                            ):
                                continue
                            before = bytes_used(folder)
                            summarize(con, prints, item, left, right, True, folder)
                            trade_size += bytes_used(folder) - before
    return dict(
        prepared=prepared,
        more=False,
        depth_bytes=depth_size,
        trade_bytes=trade_size,
        depth_budget_reached=depth_size >= DEPTH_BUDGET,
        trade_budget_reached=trade_size >= TRADE_BUDGET,
    )


def scheduled(root, state):
    from .preparation_records import read_record

    deadline = perf_counter() + MAX_SECONDS
    catalog = listings(root)
    work = read_record(state / REQUEST) or {}
    item = catalog.get(work.get("instrument"))
    result = None
    if item is not None:
        result = prepare(root, state, (item,), work["start"], work["end"], trades=True)
    defaults = [catalog[key] for key in DEFAULTS if key in catalog]
    if defaults and perf_counter() < deadline:
        end = (now_ms() - crypto_profiles.SETTLE) // crypto_tiles.SPAN
        end *= crypto_tiles.SPAN
        missing = prepare_profiles(
            FlowStorage(root), state, defaults, end - DEFAULT_SPAN, end, deadline
        )
        result = (result or {}) | dict(default_profile_hours_missing=missing)
        if missing:
            result["more"] = True
    trim_profiles(state)
    return result
