"""Private Market Depth queries. Start no exchange subscriptions."""

import argparse
from functools import lru_cache
from decimal import Decimal
import json
import socket
import sys

import duckdb

from backend.common.common import ROOT
from backend.common.redaction import redact_sensitive_text
from backend.markets.crypto.book_stream import MAX_VIEW, VERSION
from backend.markets.crypto.catalog import now_ms, selection
from backend.markets.crypto.continuous_books import Recorder
from backend.markets.crypto.flow_routes import regular_flow_items
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import DAY, EXCHANGES, MINUTE
from backend.markets.crypto.spot_venues import SOCKETS
from backend.storage import LockTimeout, StorageUnavailable

from .crypto_aggregate import (
    Book,
    MARKETS,
    MAX_LISTINGS,
    Settings,
    aggregate,
    decimal,
    fx_rank,
    fx_sources,
    inspect_book,
)
from .crypto_aggregate_history import fx_rates, historical_states, normalized_levels
from .crypto_preparation import listing_paths, listings

MAX_PAGE = 24
VENUES = (*EXCHANGES, *SOCKETS)


def supported(item):
    return (
        item.exchange in VENUES
        and item.market in MARKETS
        and not (
            item.exchange == "hyperliquid" and item.market == "perp" and item.family
        )
    )


def public_listing(item, regular):
    return dict(
        id=item.id,
        exchange=item.exchange,
        symbol=item.symbol,
        base=item.base,
        quote=item.quote,
        market=item.market,
        active=item.active,
        regular=item.id in regular,
        incremental=item.id in Recorder.instruments,
    )


def filters(args, catalog, regular):
    matching = [
        item
        for item in catalog.values()
        if item.base == args.asset
        and (not args.market or item.market in args.market)
        and (not args.exchange or item.exchange in args.exchange)
        and (not args.quote or item.quote in args.quote)
    ]
    if args.instrument:
        items = [item for item in matching if item.id in args.instrument]
        if len(items) != len(set(args.instrument)):
            raise ValueError("Selected instruments do not match the group")
    else:
        items = [item for item in matching if item.id in regular]
    if len(items) > MAX_LISTINGS:
        raise ValueError(f"Select up to {MAX_LISTINGS} instruments")
    return sorted(items, key=lambda item: item.id)


def reference_listings(args, catalog, regular, items):
    if args.reference:
        item = catalog.get(args.reference)
        if item is None or item.base != args.asset:
            raise ValueError("The reference must be a listing of the selected asset")
        return [item]
    selected_spot = [item for item in items if item.market == "spot"]
    if selected_spot:
        return selected_spot
    venues = set(args.exchange or (item.exchange for item in items))
    return sorted(
        (
            item
            for item in catalog.values()
            if item.base == args.asset
            and item.market == "spot"
            and item.id in regular
            and item.exchange in venues
        ),
        key=lambda item: item.id,
    )[:MAX_LISTINGS]


def live_states(path, ids):
    if not ids:
        return now_ms(), {}
    try:
        if not path:
            raise OSError("collector socket unavailable")
        with socket.socket(socket.AF_UNIX) as channel:
            channel.settimeout(4)
            channel.connect(path)
            channel.sendall(
                json.dumps(
                    dict(version=VERSION, op="regular-depth", instruments=ids)
                ).encode()
                + b"\n"
            )
            with channel.makefile("rb") as stream:
                raw = stream.readline(MAX_VIEW + 1)
            if not raw or len(raw) > MAX_VIEW:
                raise OSError("collector view unavailable")
            response = json.loads(raw)
    except OSError:
        cutoff = now_ms()
        return cutoff, {
            key: Book(None, (), (), source="live", status="collector_unavailable")
            for key in ids
        }
    cutoff = response["at"]
    subscribed = set(response["subscribed"])
    books = {
        key: Book(
            None,
            (),
            (),
            source="live",
            status="disconnected_or_uninitialized"
            if key in subscribed
            else "not_collected_live",
        )
        for key in ids
    }
    for key, (receipt, event, sequence, bids, asks) in response["books"].items():
        books[key] = Book(
            receipt,
            normalized_levels(bids),
            normalized_levels(asks),
            event,
            None,
            "live",
            sequence,
        )
    return cutoff, books


def history_cutoffs(args):
    if (
        args.at is None
        or not 30_000 <= args.at <= now_ms()
        or not 5_000 <= args.step <= 7 * DAY
        or not 1 <= args.count <= MAX_PAGE
        or args.at - (args.count - 1) * args.step <= 30_000
        or args.detail
        and args.count > 16
        or args.recorded
        and (args.count - 1) * args.step > 15 * MINUTE
    ):
        raise ValueError("Invalid history page")
    return [args.at - index * args.step for index in reversed(range(args.count))]


def file_identity(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


@lru_cache(maxsize=1)
def cached_listings(root, identities):
    return listings(root)


def live_rates(snapshot, cutoff, quotes, catalog):
    """Use a fresh direct USD midpoint from the web-owned market feed."""
    rates = {}
    for key, item in fx_sources(catalog, quotes).items():
        quote = snapshot.get(key)
        if not quote:
            continue
        stamp, bid, ask = quote
        if not (0 <= cutoff - stamp <= MINUTE and 0 < bid <= ask):
            continue
        currency = item.base
        previous = rates.get(currency)
        if previous is None or fx_rank(currency, stamp, key) > fx_rank(
            currency, previous[1], previous[2]
        ):
            rates[currency] = (decimal(bid) + decimal(ask)) / 2, stamp, key
    return rates


def query(root, args, *, live_fx=None):
    known = cached_listings(root, tuple(map(file_identity, listing_paths(root))))
    catalog = {key: item for key, item in known.items() if supported(item)}
    regular = {
        key
        for key, (_, _, book) in regular_flow_items(
            known.values(), selection(root)
        ).items()
        if book
    }
    if args.view == "catalog":
        return dict(
            assets=sorted({item.base for item in catalog.values()}),
            listings=[
                public_listing(item, regular)
                for item in catalog.values()
                if item.base == args.asset
            ],
        )
    settings = Settings(
        args.mode,
        args.bucket,
        args.adjustment,
        args.reference,
        args.freshness,
        not args.allow_legacy,
    )
    items = filters(args, catalog, regular)
    references = reference_listings(args, catalog, regular, items)
    observed = {item.id: item for item in (*items, *references)}
    if args.view == "live":
        if len(observed) > 48:
            raise ValueError("Too many live books")
        at, books = live_states(args.socket, sorted(observed))
        cutoffs, states = [at], {at: books}
    else:
        cutoffs = history_cutoffs(args)
        states = historical_states(
            FlowStorage(root), root / "state", observed.values(), cutoffs, args.recorded
        )
    # Books rejected before conversion need no FX I/O. Use the same inspection
    # order as aggregation so their freshness and coverage diagnostics agree.
    fx_cutoffs = []
    quotes = set()
    for at in cutoffs:
        needed = {
            observed[key].quote
            for key, book in states.get(at, {}).items()
            if observed[key].quote != "USD"
            and inspect_book(observed[key], book, None, at, settings)[0]["status"]
            == "missing_usd_rate"
        }
        if needed:
            fx_cutoffs.append(at)
            quotes.update(needed)
    rates = {}
    if args.view == "live" and quotes:
        cutoff = cutoffs[0]
        rates[cutoff] = live_rates(live_fx or {}, cutoff, quotes, catalog.values())
        quotes.difference_update(rates[cutoff])
    if quotes:
        for at, observations in fx_rates(
            FlowStorage(root), fx_cutoffs, quotes, catalog.values()
        ).items():
            rates.setdefault(at, {}).update(observations)
    return dict(
        listings=[public_listing(item, regular) for item in items],
        frames=[
            aggregate(
                items,
                states.get(at, {}),
                rates.get(at, {}),
                at,
                settings,
                references=references,
                detail=args.detail or args.view == "live",
            )
            for at in cutoffs
        ],
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("view", choices=("catalog", "live", "history"))
    parser.add_argument("--asset", default="BTC")
    parser.add_argument("--market", action="append", choices=MARKETS)
    parser.add_argument("--exchange", action="append", choices=VENUES)
    parser.add_argument("--quote", action="append")
    parser.add_argument("--instrument", action="append")
    parser.add_argument("--mode", default="relative")
    parser.add_argument("--bucket", type=Decimal, default=Decimal(5))
    parser.add_argument("--adjustment", default="proportional")
    parser.add_argument("--reference")
    parser.add_argument("--freshness", type=int, default=10_000)
    parser.add_argument("--allow-legacy", action="store_true")
    parser.add_argument("--recorded", action="store_true")
    parser.add_argument("--socket")
    parser.add_argument("--at", type=int)
    parser.add_argument("--step", type=int, default=30_000)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--detail", action="store_true")
    return parser.parse_args(argv)


def encode(value):
    return json.dumps(value, default=float, allow_nan=False, separators=(",", ":"))


def serve():
    """Run read-only requests on the web process's private stdio pipe."""
    for line in sys.stdin:
        request_id = None
        try:
            request = json.loads(line)
            request_id = request["id"]
            payload = request["args"]
            args = parse_args(payload["argv"])
            result = query(ROOT, args, live_fx=payload.get("liveFx"))
            answer = encode(dict(id=request_id, ok=True, result=result))
        except (ValueError, SystemExit) as error:
            message = (
                str(error)
                if isinstance(error, ValueError)
                else "Invalid depth arguments"
            )
            answer = encode(
                dict(id=request_id, ok=False, kind="invalid", error=message)
            )
        except (LockTimeout, StorageUnavailable, duckdb.IOException):
            answer = encode(dict(id=request_id, ok=False, kind="busy"))
        except Exception as error:
            detail = redact_sensitive_text(
                f"{type(error).__name__}: {error}", include_environment=True
            )
            print(f"depth.serve: {detail}", file=sys.stderr, flush=True)
            answer = encode(dict(id=request_id, ok=False, kind="internal"))
        print(answer, flush=True)


def main():
    if sys.argv[1:] == ["--serve"]:
        serve()
        return
    args = parse_args()
    try:
        response = query(ROOT, args)
    except ValueError as error:
        raise SystemExit(f"Invalid depth request: {error}") from error
    print(encode(response))


if __name__ == "__main__":
    main()
