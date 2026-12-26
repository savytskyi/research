"""Collect public crypto observations using the dashboard's storage and run status."""

import argparse
from datetime import date
import logging
from time import time_ns

import requests

import backend.storage as storage
from backend.common.common import ROOT
from backend.storage.system import append_run_log
from . import trade_gaps
from .catalog import CLIENTS, instruments, selected
from .http import Throttled
from .hyperliquid import CANDLE_LIMIT
from .kraken import SPOT_RETENTION
from .model import DAY, HOUR, INSTRUMENTS, MINUTE, iso_ms
from .store import append, watermarks
from .health import publish

from backend.common.data_providers import enabled

INITIAL = {"bars": DAY, "funding": 7 * DAY, "oi": DAY}
OVERLAP = {"bars": 15 * MINUTE, "funding": 12 * HOUR, "oi": 30 * MINUTE}
DERIVATIVE_FEEDS = {
    "binance": (
        "account_ratio",
        "top_accounts",
        "top_positions",
        "taker",
        "interest_value",
        "mark",
        "index",
        "premium",
    ),
    "kraken": (
        "account_ratio",
        "top_accounts",
        "taker",
        "liquidation_total",
        "mark",
        "index",
    ),
    "hyperliquid": (),
}
PRICE_FEEDS = ("mark", "index", "premium")
BATCH_SIZE = 12_000
MAX_BAR_LAG = 5 * MINUTE
log = logging.getLogger(__name__)


def current_ms():
    return time_ns() // 1_000_000


def retention(instrument, feed):
    if feed == "bars":
        if instrument.exchange == "hyperliquid":
            return CANDLE_LIMIT * MINUTE
        if instrument.exchange == "kraken" and instrument.market == "spot":
            return SPOT_RETENTION
    if instrument.exchange == "binance" and feed in (
        "oi",
        *DERIVATIVE_FEEDS["binance"][:-3],
    ):
        return 30 * DAY - 10 * MINUTE
    return None


def provider_feeds(instrument):
    if instrument.market == "spot":
        return ("bars",)
    if instrument.exchange == "hyperliquid":
        return ("bars", "funding")
    return ("bars", "funding", "oi")


def derivative_feeds(instrument):
    if instrument.market == "spot":
        return ()
    feeds = DERIVATIVE_FEEDS[instrument.exchange]
    if instrument.inverse:
        # COIN-M sumOpenInterestValue is base-asset value, and premium-index candles are USD-M only.
        return tuple(
            feed for feed in feeds if feed not in ("interest_value", "premium")
        )
    return feeds


def collect(
    st,
    exchange,
    client,
    since=None,
    until=None,
    *,
    listing=None,
    only_feed=None,
    clock=current_ms,
    listings=INSTRUMENTS,
    backfill_ids=None,
    derivatives=False,
):
    db = st.database(st.route(exchange))
    now = clock()
    closed = now // MINUTE * MINUTE
    latest = watermarks(db) if since is None else {}
    end = min(until, closed) if until is not None else closed
    failures = []
    batch = []
    inserted = 0

    def flush():
        nonlocal inserted
        inserted += append(
            db,
            batch,
            advance=since is None,
            priority="urgent" if since is None else "bulk",
        )
        batch.clear()

    for instrument in listings:
        if instrument.exchange != exchange or (listing and instrument.id != listing):
            continue
        feeds = (
            (*provider_feeds(instrument), *derivative_feeds(instrument))
            if derivatives
            else provider_feeds(instrument)
        )
        for feed in feeds:
            if only_feed and feed != only_feed:
                continue
            prior = latest.get((instrument.id, feed))
            initial = (
                INITIAL
                if backfill_ids is None or instrument.id in backfill_ids
                else OVERLAP
            )
            start = (
                since
                if since is not None
                else (
                    end - initial.get(feed, DAY)
                    if prior is None
                    else prior - OVERLAP.get(feed, 30 * MINUTE)
                )
            )
            floor = retention(instrument, feed)
            if floor is not None and start < closed - floor:
                if since is not None or (prior is not None and prior < closed - floor):
                    failures.append(
                        f"{instrument.id} {feed}: part of the requested range is outside REST retention"
                    )
                start = closed - floor
            if start >= end:
                continue
            try:
                newest = None
                for page in client.pages(instrument, feed, start, end):
                    if page:
                        newest = (
                            max(row.time_ms for row in page)
                            if newest is None
                            else max(newest, max(row.time_ms for row in page))
                        )
                    batch.extend((instrument, feed, row) for row in page)
                    if len(batch) >= BATCH_SIZE:
                        flush()
                if newest is None and (feed != "funding" or prior is None):
                    failures.append(
                        f"{instrument.id} {feed}: provider returned no observations in the requested range"
                    )
                elif (
                    feed == "bars"
                    and since is None
                    and newest is not None
                    and end - newest > MAX_BAR_LAG
                ):
                    failures.append(
                        f"{instrument.id} {feed}: latest completed bar exceeds 5 minutes of lag"
                    )
            except (
                requests.RequestException,
                ValueError,
                KeyError,
                TypeError,
            ) as error:
                failures.append(f"{instrument.id} {feed}: {error}")
                if isinstance(error, Throttled):
                    flush()
                    return inserted, failures
        if since is None and only_feed is None and instrument.market == "perp":
            try:
                row = client.snapshot(instrument, clock)
                if any(value is not None for value in row.values):
                    batch.append((instrument, "context", row))
                if derivatives and hasattr(client, "derivative_snapshot"):
                    extra = client.derivative_snapshot(instrument, row.time_ms)
                    if any(value is not None for value in extra.values):
                        batch.append((instrument, "derivative_context", extra))
            except (
                requests.RequestException,
                ValueError,
                KeyError,
                TypeError,
            ) as error:
                failures.append(f"{instrument.id} context: {error}")
                if isinstance(error, Throttled):
                    flush()
                    return inserted, failures
    flush()
    return inserted, failures


def utc_date(value):
    return iso_ms(date.fromisoformat(value).isoformat() + "T00:00:00Z")


def main(exchange, argv=None):
    if not enabled(exchange):
        print(f"{exchange} collection is disabled in Data Sources settings")
        return 21
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--since",
        type=utc_date,
        metavar="YYYY-MM-DD",
        help="Explicit UTC backfill start",
    )
    parser.add_argument(
        "--until",
        type=utc_date,
        metavar="YYYY-MM-DD",
        help="Exclusive UTC backfill end",
    )
    parser.add_argument("--instrument")
    parser.add_argument(
        "--feed",
        choices=sorted(
            {
                "bars",
                "funding",
                "oi",
                *(feed for feeds in DERIVATIVE_FEEDS.values() for feed in feeds),
            }
        ),
    )
    args = parser.parse_args(argv)
    if args.instrument:
        item = instruments(ROOT).get(args.instrument)
        if item is None or item.exchange != exchange:
            parser.error("Unknown instrument for this exchange")
        listings = (item,)
    else:
        listings = tuple(item for item in selected(ROOT) if item.exchange == exchange)
    if (
        args.feed
        and listings
        and not any(
            args.feed in (*provider_feeds(item), *derivative_feeds(item))
            for item in listings
        )
    ):
        parser.error("This feed is unavailable for the selected listings")
    if args.until is not None and (args.since is None or args.until <= args.since):
        parser.error("--until requires an earlier --since")
    if args.since is not None and args.since >= current_ms():
        parser.error("--since must be in the past")

    backfill_ids = (
        None if args.instrument else {item.id for item in selected(ROOT, backfill=True)}
    )
    st = storage.for_root(ROOT)
    try:
        with requests.Session() as session:
            count, failures = collect(
                st,
                exchange,
                CLIENTS[exchange](session),
                args.since,
                args.until,
                listing=args.instrument,
                only_feed=args.feed,
                listings=listings,
                backfill_ids=backfill_ids,
                derivatives=True,
            )
    except Exception as error:
        append_run_log(exchange, "crypto_observations", "failed", note=str(error))
        publish(ROOT, st, exchange, failures=[str(error)], refresh=False)
        raise
    recurring = args.since is None and not args.feed and not args.instrument
    if recurring and exchange == "kraken":
        failures += trade_gaps.check_recent(ROOT)
    status = ("partial" if count else "failed") if failures else "ok"
    note = " | ".join(failures)
    append_run_log(exchange, "crypto_observations", status, new_rows=count, note=note)
    publish(
        ROOT,
        st,
        exchange,
        failures=failures,
        recurring=recurring,
        refresh=bool(count) or not failures,
    )
    print(f"{exchange}: {count} new or revised observations")
    if failures:
        log.error("%s", note)
    return int(bool(failures))
