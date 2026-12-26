"""Read existing crypto archives independently of live collection."""

from dataclasses import asdict
from itertools import islice
import argparse
import json
import os
import sys
from pathlib import Path

from backend.common.common import ROOT
from backend.storage import for_root
from .catalog import GROUPS, catalog_path, instruments, load

from .catalog import now_ms
from .book_validity import VALIDATED, book_state
from .flow_api import analytical_connection, fetch_instrument_books
from .flow_storage import FlowStorage
from .model import DAY, EXCHANGES, HOUR, MINUTE
from .spot_venues import SOCKETS
from .store import FIELDS, existing

VENUES = (*EXCHANGES, *SOCKETS)
OBSERVATION_FIELDS = {
    **{feed: ",".join(columns) for feed, columns in FIELDS.items()},
    "bars": "close",
    "funding": "funding,mark",
}


def valid_id(key, venues):
    if not isinstance(key, str) or len(key) > 160:
        return False
    parts = key.split(":", 2)
    return len(parts) == 3 and parts[0] in venues and all(parts[1:])


def sampled_books(root, listings, request):
    ids = request.get("instruments")
    start, stop = (request.get(key) for key in ("start", "stop"))
    step = request.get("step", 5000)
    source = request.get("source", "sampled")
    if (
        source not in ("sampled", "recorded")
        or not isinstance(ids, list)
        or not 1 <= len(ids) <= 4
        or any(not valid_id(key, VENUES) for key in ids)
        or any(type(value) is not int for value in (start, stop, step))
        or not 0 <= start < stop <= now_ms()
        or stop - start > HOUR
        or not 5000 <= step <= MINUTE
        or len(ids) * ((stop - start) // step + 2) > 1600
    ):
        raise ValueError("Invalid sampled book query")
    selected = [listings[key] for key in dict.fromkeys(ids) if key in listings]
    store = FlowStorage(root)
    if source == "recorded":
        from .continuous_books import sampled_replay

        return dict(
            listings=[asdict(item) for item in selected],
            books=sampled_replay(store, tuple(dict.fromkeys(ids)), start, stop, step),
        )
    with (
        store.read_lock(key.split(":", 1)[0] for key in ids),
        analytical_connection() as con,
    ):
        return dict(
            listings=[asdict(item) for item in selected],
            books={
                key: fetch_instrument_books(con, store, key, start, stop, step)
                for key in dict.fromkeys(ids)
            },
        )


def replay_query(root, operation, request):
    """Bounded access to validated sampled depth and the exact coverage of the raw archive.

    ``replay-coverage`` counts every recorded snapshot. ``replay-books`` returns only those
    whose age is known and small, so it can hold fewer than the coverage says.
    """
    exchange = request.get("exchange")
    ids = request.get("instruments")
    start, stop = (request.get(key) for key in ("start", "stop"))
    coverage = operation == "replay-coverage"
    native = request.get("native", False)
    include_trades = request.get("include_trades", True)
    spot_inventory = coverage and request.get("market") == "spot"
    compact = request.get("compact", False)
    limit = 20_000 if compact else 10_000
    if (
        exchange not in VENUES
        or type(native) is not bool
        or type(include_trades) is not bool
        or type(compact) is not bool
        or (native and compact)
        or (
            not (spot_inventory and ids is None)
            and (
                not isinstance(ids, list)
                or not 1 <= len(ids) <= 24
                or any(not valid_id(key, (exchange,)) for key in ids)
            )
        )
        or any(type(value) is not int for value in (start, stop))
        or not 0 <= start < stop <= now_ms()
        or (
            not coverage
            and (stop - start > 10 * MINUTE or len(ids) > (24 if compact else 10))
        )
    ):
        raise ValueError("Invalid archive replay query")
    store = FlowStorage(root)
    rows = []
    feeds = ("books", "trades") if coverage and include_trades else ("books",)
    with store.read_lock((exchange,)), analytical_connection() as con:
        con.execute("SET threads=1")
        for feed in feeds:
            files = (
                sorted(
                    str(path)
                    for path in (store.directory(exchange) / feed).glob("*/*.parquet")
                )
                if coverage
                else store.files(exchange, feed, start, stop)
            )
            if not files:
                continue
            if coverage:
                clock = "time_ms" if feed == "books" else "time_us"
                scale = 1 if feed == "books" else 1000
                predicates = []
                if spot_inventory:
                    predicates.append("split_part(instrument,':',2)='spot'")
                if ids:
                    predicates.append("instrument IN (SELECT unnest(?))")
                predicate = " OR ".join(predicates)
                identity = [ids] if ids else []
                rows.extend(
                    con.execute(
                        f"""SELECT instrument, ?, min({clock}) // {scale}, max({clock}) // {scale}, count(*)
                        FROM read_parquet(?) WHERE ({predicate})
                        AND {clock} >= ? AND {clock} < ? GROUP BY instrument""",
                        [feed, files, *identity, start * scale, stop * scale],
                    ).fetchall()
                )
            else:

                def levels(side):
                    sliced = side if native else f"list_slice({side},1,10)"
                    if compact:
                        return (
                            f"list_transform({sliced}, lambda x: [x.price, x.quantity])"
                        )
                    return sliced

                columns = con.from_parquet(files, union_by_name=True).columns
                rows = con.execute(
                    f"""SELECT instrument, time_ms, {levels("bids")}, {levels("asks")}
                    FROM read_parquet(?, union_by_name=true)
                    WHERE instrument IN (SELECT unnest(?))
                    AND time_ms >= ? AND time_ms < ? AND len(bids)>0 AND len(asks)>0
                    AND {book_state(columns)} = '{VALIDATED}'
                    QUALIFY row_number() OVER (PARTITION BY instrument,time_ms
                        ORDER BY bids,asks)=1 ORDER BY time_ms,instrument LIMIT ?""",
                    [files, ids, start, stop, limit + 1],
                ).fetchall()
                if len(rows) > limit:
                    if compact:
                        return None
                    raise ValueError("Replay window contains too many snapshots")
    if coverage and ids and exchange in EXCHANGES:
        with existing(store.storage.database_for(exchange)) as con:
            if con is not None:
                rows.extend(
                    con.execute(
                        """SELECT instrument,feed,min(time_ms),max(time_ms),count(*)
                        FROM crypto_observations WHERE instrument IN (SELECT unnest(?))
                        AND time_ms >= ? AND time_ms < ? AND
                        feed IN ('bars','live_mark','mark','funding','delivery')
                        GROUP BY instrument,feed""",
                        [ids, start, stop],
                    ).fetchall()
                )
    return sorted(rows) if coverage else rows


def trade_evidence(root, request):
    """Audit the shared trade archive without attributing backfilled prints to a socket."""
    exchange, ids = request.get("exchange"), request.get("instruments")
    start, stop = request.get("start"), request.get("stop")
    if (
        exchange not in VENUES
        or not isinstance(ids, list)
        or not 1 <= len(ids) <= 4
        or any(not valid_id(key, (exchange,)) for key in ids)
        or type(start) is not int
        or type(stop) is not int
        or not 0 <= start < stop <= now_ms()
        or stop - start > HOUR
    ):
        raise ValueError("Invalid trade evidence window")
    store = FlowStorage(root)
    with store.read_lock((exchange,)), analytical_connection() as con:
        con.execute("SET threads=1")
        files = store.files(exchange, "trades", start, stop)
        if not files:
            return {"sessions": [], "status": "no_trades"}
        listing = con.from_parquet(files, union_by_name=True)
        if "received_ms" not in listing.columns:
            return {"sessions": [], "status": "receipt_evidence_missing"}
        listing.create_view("archive_trades")
        sessions = con.execute(
            """WITH evidence AS (
                SELECT instrument, source, transport_session, transport_sequence,
                    received_ms, time_us, id, price, quantity, side
                FROM archive_trades WHERE instrument IN (SELECT unnest(?))
                  AND time_us >= ? AND time_us < ? AND received_ms < ?
                  AND transport_session IS NOT NULL AND transport_sequence IS NOT NULL
            ), distinct_rows AS (
                SELECT DISTINCT * FROM evidence
            ), ordered AS (
                SELECT *, lag(transport_sequence) OVER (
                    PARTITION BY instrument, source, transport_session
                    ORDER BY transport_sequence, received_ms, id
                ) AS previous_sequence
                FROM distinct_rows
            )
            SELECT instrument, source, transport_session, count(*), count(DISTINCT id),
                min(time_us), max(time_us), min(received_ms), max(received_ms),
                min(transport_sequence), max(transport_sequence),
                count(*) FILTER (WHERE transport_sequence != previous_sequence + 1)
            FROM ordered GROUP BY 1, 2, 3 ORDER BY 1, 2, min(received_ms), 3""",
            [ids, start * 1000, stop * 1000, stop],
        ).fetchall()
    fields = (
        "instrument",
        "source",
        "transport_session",
        "rows",
        "unique_ids",
        "first_event_us",
        "last_event_us",
        "first_receipt_ms",
        "last_receipt_ms",
        "first_sequence",
        "last_sequence",
        "sequence_breaks",
    )
    return {
        "status": "transport_evidence" if sessions else "receipt_evidence_missing",
        "sessions": [dict(zip(fields, row)) for row in sessions],
    }


def observations(storage, request):
    exchange, feed = request.get("exchange"), request.get("feed")
    start, stop, cutoff = (request.get(key) for key in ("start", "stop", "cutoff"))
    ids = request.get("instruments")
    interval = request.get("interval", MINUTE)
    if (
        exchange not in EXCHANGES
        or not isinstance(feed, str)
        or feed not in OBSERVATION_FIELDS
        or any(type(value) is not int for value in (start, stop, cutoff, interval))
        or not 0 <= start <= stop <= cutoff <= now_ms() + MINUTE
        or interval not in (MINUTE, 60 * MINUTE)
        or not isinstance(ids, list)
        or len(ids) > 32
        or any(not valid_id(key, (exchange,)) for key in ids)
    ):
        raise ValueError("Invalid observation query")
    if not ids:
        return []
    fields = OBSERVATION_FIELDS[feed]
    evidence = request.get("evidence", False)
    full = request.get("full", False)
    research = request.get("research", False)
    revisions = request.get("revisions", False)
    limit = request.get("limit")
    after = request.get("after")
    if (
        type(evidence) is not bool
        or type(full) is not bool
        or type(research) is not bool
        or (research and feed not in ("funding", "bars"))
        or type(revisions) is not bool
        or (
            revisions
            and (
                after is not None
                or not evidence
                or limit is not None
                or stop - start > 32 * DAY
            )
        )
        or (limit is not None and (type(limit) is not int or not 1 <= limit <= 10_000))
        or (
            after is not None
            and (
                limit is None
                or not isinstance(after, list)
                or len(after) != 2
                or type(after[0]) is not int
                or not start <= after[0] <= stop
                or not isinstance(after[1], str)
                or after[1] not in ids
            )
        )
    ):
        raise ValueError("Invalid observation page")
    if full:
        fields = ",".join(FIELDS[feed])
    if evidence:
        fields += ",received_ns,source,source_time_ms"
    bar_filter = ""
    params = [ids, feed, start, stop, cutoff * 1_000_000]
    if feed == "bars":
        bar_filter = "AND (time_ms + 60000) % ? = 0 AND time_ms + 60000 <= ?"
        params.extend((interval, cutoff))
    if after is not None:
        bar_filter += " AND (time_ms, instrument) > (?, ?)"
        params.extend(after)
    limit_sql = ""
    if limit is not None:
        limit_sql = "LIMIT ?"
        params.append(limit)
    latest = (
        ""
        if revisions
        else """QUALIFY row_number() OVER (
                PARTITION BY instrument,time_ms ORDER BY received_ns DESC
            )=1"""
    )
    with existing(storage.database_for(exchange), heavy=research) as con:
        if con is None:
            return []
        return con.execute(
            f"""SELECT instrument,time_ms,{fields} FROM crypto_observations
            WHERE instrument IN (SELECT unnest(?)) AND feed=? AND time_ms BETWEEN ? AND ?
            AND received_ns<=? {bar_filter}
            {latest} ORDER BY time_ms,instrument,received_ns {limit_sql}""",
            params,
        ).fetchall()


def depth_events(root, operation, request):
    from .continuous_books import Recorder, archived_rows

    key = request.get("instrument")
    start, stop, limit = (request.get(name) for name in ("start", "stop", "limit"))
    if (
        not valid_id(key, VENUES)
        or any(type(value) is not int for value in (start, stop, limit))
        or not 0 <= start < stop <= min(now_ms(), start + 10 * MINUTE)
        or not 1 <= limit <= 5000
    ):
        raise ValueError(
            "Choose one instrument, a ten-minute event window and at most 5,000 rows"
        )
    if operation == "incremental-events":
        if key not in Recorder.instruments:
            raise ValueError("This listing has no incremental recording")
        events = (
            row
            for row in archived_rows(FlowStorage(root), (key,), start, stop)
            if row["time_ms"] >= start
        )
        rows = list(islice(events, limit + 1))
        if len(rows) > limit:
            raise ValueError(
                "Too many incremental events. Shorten the requested interval."
            )
        return dict(events=rows)

    from backend.markets.market_depth.crypto_history import trade_events
    from backend.markets.market_depth.crypto_preparation import listings

    item = listings(root).get(key)
    if item is None:
        raise ValueError("Unknown listing")
    after = request.get("after")
    if after is not None and (
        not isinstance(after, list)
        or len(after) != 2
        or type(after[0]) is not int
        or not isinstance(after[1], str)
        or not start * 1000 <= after[0] < stop * 1000
    ):
        raise ValueError("Invalid trade cursor")
    events = trade_events(root, item, start, stop, after=after, limit=limit)
    return dict(events=events, next=events[-1][:2] if len(events) == limit else None)


def query(root, operation, request):
    """Run the same archive query as the local market socket, without a feed lease."""
    if operation.startswith("market-depth-"):
        from backend.markets.market_depth import archive_history

        operations = {
            "market-depth-catalog": archive_history.catalog,
            "market-depth-events": archive_history.event_page,
            "market-depth-book": archive_history.snapshot,
        }
        if operation in operations:
            return operations[operation](root, request)
    if operation in ("replay-coverage", "replay-books"):
        return replay_query(root, operation, request)
    if operation in ("trade-events", "incremental-events"):
        return depth_events(root, operation, request)
    if operation == "trade-evidence":
        return trade_evidence(root, request)
    if operation == "observations":
        return observations(for_root(root), request)
    if operation in ("catalog", "sampled-books"):
        snapshots = [
            load(catalog_path(root, exchange, group))
            for exchange, group in (*GROUPS, *((venue, "spot") for venue in SOCKETS))
        ]
        listings = instruments(root, snapshots=snapshots)
        if operation == "catalog":
            response = {"listings": [asdict(item) for item in listings.values()]}
            if request.get("replay") is True:
                response["compact_replay"] = True
            return response
        return sampled_books(root, listings, request)
    raise ValueError("Invalid history operation")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--low-priority", action="store_true")
    args = parser.parse_args()
    if args.low_priority:
        os.nice(10)
    for line in sys.stdin:
        request = json.loads(line)
        result = query(args.root, request.pop("op"), request)
        print(
            json.dumps(result, default=str, allow_nan=False, separators=(",", ":")),
            flush=True,
        )


if __name__ == "__main__":
    main()
