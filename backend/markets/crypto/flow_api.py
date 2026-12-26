"""Bounded research queries over Crypto trades and sampled books."""

import argparse
from contextlib import contextmanager
from datetime import datetime
from tempfile import TemporaryDirectory
import json

import duckdb

from backend.common.common import ROOT
from backend.markets.book_analytics import Top, microprice
from backend.markets.market_depth.heatmap import sampled_viewport
from .book_validity import VALIDATED, book_state
from .catalog import FLOW_IDS, instruments, now_ms, selection
from .flow_storage import FlowStorage
from .flow_rollup import query_rollup
from .model import HOUR, MINUTE

WINDOWS = {"1h": HOUR, "6h": 6 * HOUR, "24h": 24 * HOUR}
DISTANCES = (5, 10, 25)


@contextmanager
def analytical_connection():
    with TemporaryDirectory(prefix="crypto-flow-query-") as scratch:
        with duckdb.connect(
            config={
                "threads": 2,
                "memory_limit": "384MB",
                "temp_directory": scratch,
                "max_temp_directory_size": "2GB",
            }
        ) as conn:
            yield conn


def base_quantity(item, price, quantity):
    face = item.usd_face_value
    if face:
        return quantity * float(face) / price
    return quantity if item.volume_unit == item.base else None


def book_metrics(item, snapshot):
    timestamp, bids, asks = snapshot
    bid, ask = float(bids[0]["price"]), float(asks[0]["price"])
    mid = (bid + ask) / 2
    bands = []
    for distance in DISTANCES:
        depths = []
        complete = []
        for levels, direction in ((bids, -1), (asks, 1)):
            cutoff = mid * (1 + direction * distance / 10_000)
            quantities = [
                base_quantity(item, float(row["price"]), float(row["quantity"]))
                for row in levels
                if direction * (float(row["price"]) - cutoff) <= 0
            ]
            supported = base_quantity(item, mid, 1) is not None
            depths.append(sum(quantities) if supported else None)
            complete.append(direction * (float(levels[-1]["price"]) - cutoff) >= 0)
        buy, sell = depths
        imbalance = (
            (buy - sell) / (buy + sell)
            if buy is not None and buy + sell and all(complete)
            else None
        )
        bands.append([*depths, imbalance, *complete])
    return [timestamp, mid, (ask - bid) * 10_000 / mid, *bands]


def sampled_microprice(snapshot):
    timestamp, bids, asks = snapshot
    bid, ask = bids[0], asks[0]
    price, _ = microprice(
        Top(
            float(bid["price"]),
            float(bid["quantity"]),
            float(ask["price"]),
            float(ask["quantity"]),
        )
    )
    return [timestamp, price]


def fetch_books(con, store, item, start, end, step):
    return fetch_instrument_books(con, store, item.id, start, end, step)


def fetch_instrument_books(con, store, instrument, start, end, step):
    """The last validated book in each step. Stale books and those of unknown age are left out."""
    exchange = instrument.split(":", 1)[0]
    files = store.files(exchange, "books", start, end)
    if not files:
        return []
    columns = con.from_parquet(files, union_by_name=True).columns
    return con.execute(
        f"""
        SELECT sample.time_ms, sample.bids, sample.asks
        FROM (
            SELECT arg_max(struct_pack(time_ms := time_ms, bids := bids, asks := asks),
                           time_ms) AS sample
            FROM read_parquet(?, union_by_name=true)
            WHERE instrument = ? AND time_ms >= ? AND time_ms < ?
              AND len(bids)>0 AND len(asks)>0
              AND {book_state(columns, instrument)} = '{VALIDATED}'
            GROUP BY time_ms // ?
        )
        ORDER BY 1
        """,
        [files, instrument, start, end, step],
    ).fetchall()


def compare_quotes(item, other):
    return other.quote == item.quote or {other.quote, item.quote} <= {
        "USD",
        "USDT",
        "USDC",
    }


def research(root, item, start, end, compare=False):
    st = FlowStorage(root)
    config = selection(root)
    candidates = [item]
    if compare:
        candidates.extend(
            other
            for other in instruments(root).values()
            if other.id != item.id
            and other.base == item.base
            and other.market == item.market
            and compare_quotes(item, other)
            and (
                other.id in FLOW_IDS
                or any(config.get(other.id, {}).get(k) for k in ("trades", "book"))
            )
        )
    step = max(1, (end - start) // (MINUTE * 360)) * MINUTE
    markets = []
    with (
        st.read_lock(item.exchange for item in candidates[:12]),
        analytical_connection() as con,
    ):
        for index, listing in enumerate(candidates[:12]):
            flows = query_rollup(
                con,
                st.files(listing.exchange, "trades", start, end),
                listing,
                start,
                end,
                step,
                index == 0,
                root / "state" / "crypto_flow_rollups",
            )
            books = fetch_books(
                con,
                st,
                listing,
                start,
                end,
                max(5000, step // 6) if index == 0 else step,
            )
            history = [book_metrics(listing, snapshot) for snapshot in books]
            markets.append(
                dict(
                    id=listing.id,
                    quote=listing.quote,
                    exchange=listing.exchange,
                    flow=flows,
                    book=history[-1] if history else None,
                    history=history if index == 0 else [],
                    microprice=[sampled_microprice(row) for row in books]
                    if index == 0
                    else [],
                    samples=len(history),
                )
            )
    return dict(
        instrument=item.id,
        start=start,
        end=end,
        step=step,
        distances=DISTANCES,
        markets=markets,
    )


def heatmap(root, item, start, end, left, right):
    st = FlowStorage(root)
    step = max(5000, ((right - left + 719 * 5000) // (720 * 5000)) * 5000)
    with st.read_lock([item.exchange]), analytical_connection() as con:
        books = fetch_books(con, st, item, left, right, step)
        files = st.files(item.exchange, "trades", left, right)
        if files:
            trades = con.execute(
                """
                WITH prints AS (
                    SELECT time_us, price::DOUBLE AS price, quantity::DOUBLE AS quantity, side
                    FROM read_parquet(?) WHERE instrument = ? AND time_us >= ? AND time_us < ?
                    QUALIFY row_number() OVER (PARTITION BY id ORDER BY (time_us % 1000 <> 0) DESC, time_us DESC) = 1
                )
                SELECT time_us // ?, arg_max(price, time_us), side, sum(quantity), max(time_us)
                FROM prints GROUP BY 1, side ORDER BY 5
            """,
                [files, item.id, left * 1000, right * 1000, step * 1000],
            ).fetchall()
        else:
            trades = []
    return sampled_viewport(books, trades, (start, end), left, right, step)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instrument")
    parser.add_argument("window", choices=WINDOWS)
    parser.add_argument("--end")
    parser.add_argument("--compare", action="store_true")
    parser.add_argument("--heatmap", action="store_true")
    parser.add_argument("--left")
    parser.add_argument("--right")
    args = parser.parse_args()
    item = instruments(ROOT).get(args.instrument)
    if item is None:
        parser.error("Unknown instrument")

    def millis(value, default):
        return (
            int(datetime.fromisoformat(value).timestamp() * 1000) if value else default
        )

    end = millis(args.end, now_ms())
    start = end - WINDOWS[args.window]
    left = max(start, millis(args.left, start))
    right = min(end, millis(args.right, end))
    if left >= right:
        parser.error("Choose a window within the captured range")
    result = (
        heatmap(ROOT, item, start, end, left, right)
        if args.heatmap
        else research(ROOT, item, start, end, args.compare)
    )
    print(json.dumps(result, allow_nan=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
