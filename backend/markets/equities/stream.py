"""Opt-in IBKR top-of-book and one-minute updates for a small collection set."""

import argparse
from datetime import datetime
import logging
import os
import time
from zoneinfo import ZoneInfo

from backend.common.app_settings import load_environment

from backend.markets.pricing.ibkr_history import bar_dict
from backend.markets.options.market_data_lock import hold
from backend.markets.options.models import GatewayError
from backend.common.testguard import under_test
from backend.storage import for_root
from backend.storage.locks import try_flock

from . import collection
from .broker import broker_busy
from .catalog import ROOT, load_catalog
from .providers import MINUTE, PRICE_FIELDS, UTC, Unavailable, bar, number
from .sessions import regular_hours
from .store import EquityStore

from backend.common.data_providers import enabled

log = logging.getLogger(__name__)
FEED_TYPES = {1: "realtime", 2: "frozen", 3: "delayed", 4: "delayed_frozen"}
MAX_QUOTES = 2
BROKER_LOSS = {502, 504, 1100, 1101, 1300, 2103, 2105, 2110}


def save_status(store, item, status, now, feed="unverified", error=None):
    with store.db.write() as con:
        con.execute(
            """
            INSERT INTO equity_stream_status VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (instrument_id) DO UPDATE SET status = excluded.status, feed = excluded.feed,
                error = excluded.error, checked_at = excluded.checked_at
        """,
            [item.id, status, feed, error, now],
        )


def quote(ticker):
    feed = FEED_TYPES.get(ticker.marketDataType, "unverified")
    received = ticker.time
    prices = tuple(number(getattr(ticker, k)) or None for k in ("bid", "ask", "last"))
    if received is None or not any(prices):
        return None
    # Ticker.time is the API receive time. Report the separately delivered trade time when present.
    trade_at = (
        getattr(ticker, "delayedLastTimestamp", None)
        if feed.startswith("delayed")
        else getattr(ticker, "lastTimestamp", None) or getattr(ticker, "rtTime", None)
    )
    if isinstance(trade_at, (int, float)) and 0 < trade_at < 4_102_444_800:
        trade_at = datetime.fromtimestamp(trade_at, UTC)
    if not isinstance(trade_at, datetime) or trade_at.utcoffset() is None:
        trade_at = None
    return received, trade_at, feed, *prices


def save_quotes(store, item, ref, rows):
    if rows:
        with store.db.write(priority="bulk") as con:
            con.executemany(
                "INSERT INTO equity_quote_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                [(item.id, ref.value, *row) for row in rows],
            )


def closed_bars(item, values, now):
    result = []
    for value in values:
        raw = bar_dict(value)
        at = datetime.fromisoformat(raw["start"])
        if at.utcoffset() is None or at + MINUTE > now:
            continue
        at = at.astimezone(UTC)
        hours = regular_hours(item, at.astimezone(ZoneInfo(item.timezone)).date())
        if (
            at.second
            or at.microsecond
            or hours == ()
            or (hours and not hours[0] <= at < hours[1])
        ):
            continue
        observed = bar(
            at,
            (raw[k] for k in PRICE_FIELDS),
            raw["volume"] if item.kind != "index" else None,
            raw=raw,
        )
        if observed:
            result.append(observed)
    return sorted(result, key=lambda row: row.start_at)


def session_state(item, now):
    local = now.astimezone(ZoneInfo(item.timezone))
    hours = regular_hours(item, local.date())
    if hours is None:
        return "provider"
    if hours and hours[0] <= now < hours[1]:
        return "regular"
    if hours and 4 <= local.hour < 20:
        return "extended"
    return "closed"


def stream_cycle(root, store, feed, targets, seconds):
    """Run one broker session and flush completed observations before reconnecting."""
    gateway = feed.gateway
    now = datetime.now(UTC)
    sessions = {item.id: session_state(item, now) for item, _ in targets}
    targets = [
        (item, policy)
        for item, policy in targets
        if sessions[item.id] in ("regular", "provider")
        or (sessions[item.id] == "extended" and policy["stream_quotes"])
    ]
    if not targets or broker_busy(root):
        return False

    # Protect admission and stream only within the configured headroom. The
    # options lane can claim capacity while the stream notices it and yields.
    with hold(root, "equities stream admission") as lines:
        if not lines.acquired:
            return False

    tickers, subscriptions, pending = {}, {}, {}
    last_quotes, last_feed = {}, {}
    try:
        gateway.reconnects_left = 1
        gateway.ensure_connected()
        ib = gateway.ib
        for item, policy in targets:
            save_status(store, item, "connecting", datetime.now(UTC))
            ref = item.references["ibkr"]
            con_id = feed.contract(item, ref)
            contract = gateway.contracts[con_id]
            if policy["stream_quotes"]:
                ticker = ib.reqMktData(contract, "", False, False)
                ticker.marketDataType = (
                    0  # ib_async defaults to 1 even before the broker callback.
                )
                tickers[item.id] = ticker
            if policy["stream_minutes"] and sessions[item.id] in (
                "regular",
                "provider",
            ):
                try:
                    feed.request((con_id, "stream-1m"))
                    values = ib.run(
                        ib.reqHistoricalDataAsync(
                            contract,
                            "",
                            "1 D",
                            "1 min",
                            "TRADES",
                            True,
                            formatDate=2,
                            keepUpToDate=True,
                            timeout=10,
                        )
                    )
                    subscriptions[item.id] = values
                    errors = gateway.errors.pop(con_id, [])
                    if not values:
                        raise Unavailable(
                            "minute subscription returned no bars"
                            + (
                                f" (IBKR codes {', '.join(str(e['code']) for e in errors)})"
                                if errors
                                else ""
                            )
                        )
                    if errors:
                        last_feed[item.id] = (
                            "partial",
                            "IBKR codes " + ", ".join(str(e["code"]) for e in errors),
                        )
                    series = next(feed.series(item, "1m"))
                    now = datetime.now(UTC)
                    store.append(
                        item,
                        ref,
                        series,
                        closed_bars(item, values[:-1], now),
                        now,
                        origin="stream",
                    )
                    pending[item.id] = []

                    def completed(bars, new_bar, buffer=pending[item.id]):
                        if new_bar and len(bars) >= 2:
                            buffer.append(bars[-2])
                        if len(bars) > 2:
                            del bars[:-2]

                    values.updateEvent += completed
                except Unavailable as exc:
                    if item.id in subscriptions:
                        ib.cancelHistoricalData(subscriptions.pop(item.id))
                    save_status(
                        store,
                        item,
                        "minute_unavailable",
                        datetime.now(UTC),
                        error=str(exc),
                    )
                    last_feed[item.id] = ("minute_unavailable", str(exc))
        end = time.monotonic() + seconds
        heartbeat = 0
        while (
            enabled("ibkr", root)
            and time.monotonic() < end
            and gateway.is_connected()
            and not broker_busy(root)
        ):
            ib.sleep(1)
            if any(
                e.get("code") in BROKER_LOSS for e in gateway.drain_session_errors()
            ):
                raise GatewayError("IBKR connectivity lost")
            now = datetime.now(UTC)
            if any(
                session_state(item, now) != sessions[item.id] for item, _ in targets
            ):
                break
            for item, policy in targets:
                ref = item.references["ibkr"]
                ticker = tickers.get(item.id)
                latest = quote(ticker) if ticker is not None else None
                if latest and latest != last_quotes.get(item.id):
                    save_quotes(store, item, ref, [latest])
                    last_quotes[item.id] = latest
                if buffer := pending.get(item.id):
                    store.append(
                        item,
                        ref,
                        next(feed.series(item, "1m")),
                        closed_bars(item, buffer, now),
                        now,
                        origin="stream",
                    )
                    buffer.clear()
                errors = gateway.errors.pop(int(ref.value), [])
                if errors:
                    last_feed[item.id] = (
                        "partial",
                        "IBKR codes " + ", ".join(str(e["code"]) for e in errors),
                    )
                if time.monotonic() >= heartbeat:
                    status, error = last_feed.get(item.id, ("connected", None))
                    save_status(
                        store,
                        item,
                        status,
                        now,
                        FEED_TYPES.get(ticker.marketDataType, "unverified")
                        if ticker is not None
                        else "unverified",
                        error,
                    )
            if time.monotonic() >= heartbeat:
                heartbeat = time.monotonic() + 10
                current = collection.settings(store)
                if any(current.get(item.id) != policy for item, policy in targets):
                    break
    finally:
        gateway.close()
        now = datetime.now(UTC)
        for item, _ in targets:
            ref = item.references["ibkr"]
            if buffer := pending.get(item.id):
                store.append(
                    item,
                    ref,
                    next(feed.series(item, "1m")),
                    closed_bars(item, buffer, now),
                    now,
                    origin="stream",
                )
            ticker = tickers.get(item.id)
            _, error = last_feed.get(item.id, (None, None))
            save_status(
                store,
                item,
                "disconnected",
                now,
                FEED_TYPES.get(ticker.marketDataType, "unverified")
                if ticker is not None
                else "unverified",
                error,
            )

    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--once",
        type=int,
        metavar="SECONDS",
        help="one bounded validation session (1–120 seconds)",
    )
    parser.add_argument(
        "--instrument", help="limit the session to an enabled instrument"
    )
    args = parser.parse_args(argv)
    if args.once is not None and not 1 <= args.once <= 120:
        parser.error("--once must be between 1 and 120 seconds")
    if under_test():
        parser.error(
            "test streaming through stream_cycle with fake broker and temporary storage"
        )
    load_environment(ROOT)
    if os.environ.get("EQUITIES_STREAM_ENABLED") != "1":
        parser.error("EQUITIES_STREAM_ENABLED=1 is required")
    from backend.markets.options.config import load_config
    from .sync import ibkr_feed

    logging.basicConfig(level=logging.INFO)
    config = load_config(ROOT)
    if int(config["collection"].get("reserved_lines", 0)) < MAX_QUOTES:
        parser.error(
            "the IBKR configuration must reserve at least two market-data lines"
        )
    storage = for_root(ROOT)
    lock = try_flock(storage.settings.lock_dir / "equity_stream.lock", exclusive=True)
    if lock is None:
        return 75
    try:
        feed = ibkr_feed(
            ROOT,
            config,
            os.environ.get("EQUITIES_STREAM_IBKR_CLIENT_ID", "0"),
            stream=True,
        )
        store = EquityStore(storage)
        catalog = load_catalog()
        delay = 5
        while True:
            if not enabled("ibkr", ROOT):
                time.sleep(2)
                continue
            targets = [
                (catalog[id_], policy)
                for id_, policy in collection.settings(store).items()
                if id_ in catalog
                and "ibkr" in catalog[id_].references
                and policy["enabled"]
                and (policy["stream_quotes"] or policy["stream_minutes"])
                and (args.instrument is None or id_ == args.instrument)
            ]
            targets.sort(key=lambda pair: (-pair[1]["priority"], pair[0].id))
            targets = targets[:MAX_QUOTES]
            store.register(item for item, _ in targets)
            try:
                started = stream_cycle(ROOT, store, feed, targets, args.once or 900)
                delay = 5 if started else 30
            except (GatewayError, ConnectionError, TimeoutError) as exc:
                log.warning("IBKR stream interrupted (%s)", type(exc).__name__)
                for item, _ in targets:
                    save_status(
                        store,
                        item,
                        "disconnected",
                        datetime.now(UTC),
                        error=type(exc).__name__,
                    )
                delay = min(delay * 2, 60)
            if args.once is not None:
                return 0
            time.sleep(delay)
    finally:
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
