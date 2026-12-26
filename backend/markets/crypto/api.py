"""Read-only, bounded slices of crypto history for the dashboard chart engine."""

import json
import sys
from time import time_ns

import duckdb

import backend.storage as storage
from backend.common.common import ROOT
from .catalog import instruments, selected
from .model import DAY, EXCHANGES, HOUR, INSTRUMENTS, MINUTE
from .store import existing

RANGES = {
    "1d": (DAY, MINUTE),
    "7d": (7 * DAY, 15 * MINUTE),
    "30d": (30 * DAY, HOUR),
    "1y": (365 * DAY, DAY),
}


def rows(con, sql, params):
    return [
        [float(value) if hasattr(value, "as_tuple") else value for value in row]
        for row in con.execute(sql, params).fetchall()
    ]


def read_market(con, instrument, start, end, step, view="all"):
    snapshot = {
        "id": instrument.id,
        "symbol": instrument.symbol,
        "exchange": instrument.exchange,
        "market": instrument.market,
        "base": instrument.base,
        "quote": instrument.quote,
        "volumeUnit": instrument.volume_unit,
        "oiUnit": instrument.oi_unit,
        "bars": [],
        "funding": [],
        "openInterest": [],
        "context": None,
    }
    if con is None:
        return snapshot

    args = [step, step, instrument.id, start, end]
    snapshot["bars"] = rows(
        con,
        """
        SELECT (time_ms // ?) * ? AS bucket, arg_min(open, time_ms), max(high), min(low),
               arg_max(close, time_ms), sum(volume), max(time_ms), count(*)
        FROM (
            SELECT time_ms, open, high, low, close, volume
            FROM crypto_observations
            WHERE instrument = ? AND feed = 'bars' AND time_ms >= ? AND time_ms < ?
            QUALIFY row_number() OVER (PARTITION BY time_ms ORDER BY received_ns DESC) = 1
        ) candles
        GROUP BY bucket ORDER BY bucket
    """,
        args,
    )
    if instrument.market == "perp" and view == "all":
        snapshot["funding"] = rows(
            con,
            """
            SELECT time_ms, funding FROM crypto_latest
            WHERE instrument = ? AND feed = 'funding' AND time_ms >= ? AND time_ms < ?
            ORDER BY time_ms
        """,
            args[2:],
        )
        snapshot["openInterest"] = rows(
            con,
            """
            SELECT (time_ms // ?) * ? AS bucket, arg_max(open_interest, time_ms)
            FROM crypto_latest
            WHERE instrument = ? AND feed IN ('oi', 'context') AND open_interest IS NOT NULL
              AND time_ms >= ? AND time_ms < ?
            GROUP BY bucket ORDER BY bucket
        """,
            args,
        )
    if instrument.market == "perp" and view != "prices":
        snapshots = rows(
            con,
            """
            SELECT time_ms, mark, index_price FROM crypto_observations
            WHERE instrument = ? AND feed = 'context'
            ORDER BY time_ms DESC, received_ns DESC LIMIT 1
        """,
            [instrument.id],
        )
        snapshot["context"] = snapshots[0] if snapshots else None
    return snapshot


def response(st, asset, window, now, listings=INSTRUMENTS, view="all"):
    length, step = RANGES[window]
    cutoff = now - length
    markets = []
    failures = {}
    for exchange in EXCHANGES:
        matched = [
            instrument
            for instrument in listings
            if instrument.exchange == exchange
            and asset in (instrument.base, instrument.id)
        ]
        if not matched:
            continue
        try:
            with existing(st.database_for(exchange)) as con:
                venue = [
                    read_market(con, instrument, cutoff, now, step, view)
                    for instrument in matched
                ]
        except (
            storage.LockTimeout,
            storage.StorageUnavailable,
            duckdb.IOException,
            OSError,
        ) as error:
            failures[exchange] = error
        else:
            markets.extend(venue)
    if failures and not markets:
        raise next(iter(failures.values()))
    result = {"intervalMs": step, "markets": markets}
    if failures:
        result["unavailable"] = list(failures)
    return result


def main():
    asset, window, *view = sys.argv[1:]
    catalog = instruments(ROOT)
    if asset in catalog:
        listings = (catalog[asset],)
    else:
        tracked = {item.id for item in (*INSTRUMENTS, *selected(ROOT, catalog=catalog))}
        listings = tuple(item for item in catalog.values() if item.id in tracked)
    if (
        not any(asset in (item.id, item.base) for item in listings)
        or window not in RANGES
    ):
        raise SystemExit("Unknown crypto asset or chart range")
    st = storage.for_root(overrides={"lock_timeout": 3, "read_idle_seconds": 0})
    print(
        json.dumps(
            response(st, asset, window, time_ns() // 1_000_000, listings, *view),
            allow_nan=False,
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    main()
