"""Turn exchange messages into validated trades and order books."""

import logging
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from time import monotonic
from uuid import uuid4
import requests
from .binance import COIN, FUTURES, SPOT
from .catalog import now_ms
from .http import Throttled
from .model import dec, iso_ms
from .order_book import DEPTH, BookGap, OrderBook, price_tick
from . import spot_venues
from backend.markets.book_analytics import Update
from backend.markets.live_depth import BOOK_STALE_MS, WALL_LEVELS

log = logging.getLogger(__name__)

MAX_EVENT_DELAY_MS = 10_000

# Levels per side of a Binance REST book snapshot.
SNAPSHOT_LEVELS = 1000

# Shortest time between two snapshot requests that widen one valid Binance book.
REFRESH_SECONDS = 5

TRADE_EVIDENCE_IDS = frozenset(("binance:spot:BTCUSDT", "kraken:spot:XBTUSDT"))

TRADE_DEDUP_LIMIT = 8192

SIDES = {"A": "sell", "B": "buy", "b": "buy", "s": "sell", "buy": "buy", "sell": "sell"}


def timestamp_us(timestamp):
    if isinstance(timestamp, str) and "T" in timestamp:
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (datetime.fromisoformat(timestamp) - epoch) // datetime.resolution
    stamp = int(timestamp)
    return stamp if stamp >= 10**15 else stamp * 1000


def trade(identity, timestamp, side, price, quantity, fills=1):
    price, quantity = dec(price), dec(quantity)
    if (
        side not in SIDES
        or price is None
        or quantity is None
        or min(price, quantity) <= 0
        or fills < 1
    ):
        raise ValueError("Malformed trade")
    return dict(
        time_us=timestamp_us(timestamp),
        id=str(identity),
        side=SIDES[side],
        price=price,
        quantity=quantity,
        fills=fills,
    )


def binance_trade(row):
    fills = row["l"] - row["f"] + 1 if "a" in row else 1
    return trade(
        row.get("a", row.get("t")),
        row["T"],
        "sell" if row["m"] else "buy",
        row["p"],
        row["q"],
        fills,
    )


def hyperliquid_trade(row):
    return trade(
        f"{row['time']}:{row['tid']}", row["time"], row["side"], row["px"], row["sz"]
    )


def binance_api(item):
    return (
        SPOT + "/api/v3"
        if item.market == "spot"
        else COIN + "/dapi/v1"
        if item.inverse
        else FUTURES + "/fapi/v1"
    )


class TradeTransport:
    """Collector continuity for one websocket, independent of venue trade IDs."""

    def __init__(self, source):
        self.source = source
        self.session = uuid4().hex
        self.sequence = defaultdict(int)
        self.seen = defaultdict(dict)

    def annotate(self, key, trade, received):
        recent = self.seen[key]
        identity = trade["id"]
        fingerprint = tuple(
            trade[name] for name in ("time_us", "side", "price", "quantity")
        )
        if recent.get(identity) == fingerprint:
            return None
        recent[identity] = fingerprint
        if len(recent) > TRADE_DEDUP_LIMIT:
            del recent[next(iter(recent))]
        self.sequence[key] += 1
        return dict(
            trade,
            received_ms=received,
            source=self.source,
            transport_session=self.session,
            transport_sequence=self.sequence[key],
        )


def observe_book(item, state, capture, received, kind, *, reset=False):
    top = state.best_quote()
    if top is None:
        state.analytics.reset()
        state.last_reading = None
        with capture.lock:
            capture.invalidate_book(item)
        return
    if (
        state.last_update is not None
        and not 0 <= received - state.last_update < BOOK_STALE_MS
    ):
        state.analytics.reset()
    state.last_update = received
    state.analytics.observe(top, kind)
    levels = reading = None
    if (
        reset
        or state.last_reading is None
        or received // 1000 != state.last_reading // 1000
    ):
        state.last_reading = received
        levels = state.top(WALL_LEVELS)
        reading = dict(
            time_ms=received, **state.analytics.reading(price_tick(item, top))
        )
    capture.observe_depth(
        item, received, top, state.analytics.ofi, levels, reading, reset
    )


@contextmanager
def validated_update(capture, item, state, counters=None):
    with state.lock:
        try:
            yield
        except Exception as error:
            with capture.lock:
                invalidated = capture.invalidate_book(
                    item, str(error) if isinstance(error, BookGap) else "invalid_packet"
                )
                if counters is not None and invalidated:
                    counters["books_invalidated"] += 1
            raise


def fast_book(capture, item, books, row, received, route, counters=None):
    """Validate a shallow Hyperliquid snapshot without touching the full book."""
    if item.id not in capture.tracked_ids:
        return None
    key = (item.stream_symbol, "fast")
    state = books.get(key)
    if state is None:
        state = books[key] = OrderBook(track_levels=True)
    with validated_update(capture, item, state, counters):
        reset = not state.initialized
        state.hyperliquid_update(row)
        event = timestamp_us(row["time"]) // 1000
        if state.best_quote() is None:
            with capture.lock:
                capture.fast.pop(item.id, None)
            return None
        capture.record_validated(item, state, received, event, reset, route, fast=True)
    return event


def binance_snapshot(api, item):
    return api.query(
        binance_api(item) + "/depth",
        params={"symbol": item.symbol, "limit": SNAPSHOT_LEVELS},
    )


class BinanceBootstrap:
    """Load per-symbol REST snapshots while the shared WebSocket keeps draining."""

    def __init__(self, executor, api, timings=None, counters=None):
        self.timings = timings
        self.counters = counters
        self.executor = executor
        self.api = api
        self.pending = {}
        self.retry_at = {}
        self.refresh_at = {}

    def prepare(self, item, row, state):
        pending = self.pending.get(item.id)
        if pending is None:
            if monotonic() < self.retry_at.get(item.id, 0):
                return False
            pending = (
                self.executor.submit(binance_snapshot, self.api, item),
                deque(maxlen=256),
                monotonic(),
            )
            self.pending[item.id] = pending
        future, packets, started = pending
        if self.counters is not None and len(packets) == packets.maxlen:
            self.counters["snapshot_buffer_evicted"] += 1
        packets.append(row)
        if not future.done():
            return False
        del self.pending[item.id]
        try:
            snapshot = future.result()
        except (requests.RequestException, Throttled) as error:
            if self.counters is not None:
                self.counters["snapshot_request_failed"] += 1
            # A throttled snapshot delays this book. The other streams of the socket go on.
            self.retry_at[item.id] = monotonic() + getattr(error, "delay", 5)
            log.warning("%s REST book snapshot unavailable: %s", item.id, error)
            return False
        self.retry_at.pop(item.id, None)
        state.binance_snapshot(snapshot, SNAPSHOT_LEVELS)
        # Ignore deltas already included in the snapshot. A lost bridge (including
        # buffer overflow) follows the usual gap path back to a clean snapshot.
        accepted = False
        for packet in packets:
            accepted = state.binance_update(packet, item.market != "spot") or accepted
        if self.timings is not None:
            self.timings["snapshot_to_bridge_ms"].append((monotonic() - started) * 1000)
        return accepted

    def refresh(self, item, row, state):
        """Widen a book that is running out of known levels, without a gap.

        The book stays valid and keeps taking updates while the snapshot loads.
        True once the book continues from the new snapshot.
        """
        pending = self.pending.get(item.id)
        if pending is None:
            if not state.binance_thin() or monotonic() < self.refresh_at.get(
                item.id, 0
            ):
                return False
            self.refresh_at[item.id] = monotonic() + REFRESH_SECONDS
            pending = self.pending[item.id] = (
                self.executor.submit(binance_snapshot, self.api, item),
                deque(maxlen=256),
                monotonic(),
            )
        future, packets, _ = pending
        packets.append(row)
        if not future.done():
            return False
        del self.pending[item.id]
        try:
            snapshot = future.result()
        except (requests.RequestException, Throttled) as error:
            self.refresh_at[item.id] = monotonic() + getattr(
                error, "delay", REFRESH_SECONDS
            )
            log.warning("%s REST book snapshot unavailable: %s", item.id, error)
            return False
        rebased = state.binance_rebase(
            snapshot, SNAPSHOT_LEVELS, packets, item.market != "spot"
        )
        if self.counters is not None:
            self.counters[
                "snapshot_refreshed" if rebased else "snapshot_refresh_failed"
            ] += 1
        return rebased

    def forget(self, item):
        pending = self.pending.pop(item.id, None)
        if pending is not None:
            pending[0].cancel()

    def close(self):
        for future, _, _ in self.pending.values():
            future.cancel()


def measure_validation(metrics, receipt_mono, received, event, snapshot):
    metrics["receipt_to_validation_ms"].append((monotonic() - receipt_mono) * 1000)
    if event is not None:
        key = "snapshot_event_to_receipt_ms" if snapshot else "event_to_receipt_ms"
        metrics[key].append(received - event)


def measure_publication(metrics, receipt_mono, stale):
    key = "stale_publication_ms" if stale else "receipt_to_publication_ms"
    metrics[key].append((monotonic() - receipt_mono) * 1000)


def measure_recovery(recovering, item, route, event):
    if event is not None and recovering and item.id in recovering:
        elapsed = (monotonic() - recovering.pop(item.id)) * 1000
        log.info(
            "%s depth recovered route=%s recovery_ms=%.2f", item.id, route, elapsed
        )


def decode(
    route,
    packet,
    items,
    books,
    api,
    capture,
    received,
    kraken_depths=None,
    bootstrap=None,
    trade_transport=None,
    stages=None,
    counters=None,
    receipt_mono=None,
    instrument_timings=None,
    recovering=None,
):
    if route in spot_venues.SOCKETS:
        for symbol, snapshot, row in spot_venues.messages(route, packet):
            if symbol not in items:
                continue
            item = items[symbol][0]
            state = books.get(symbol)
            if state is None:
                state = books[symbol] = OrderBook(
                    track_levels=item.id in capture.tracked_ids
                )
            with validated_update(capture, item, state, counters):
                reset = not state.initialized
                accepted, event = spot_venues.apply(route, state, snapshot, row)
                if not accepted:
                    continue
                metrics = (
                    instrument_timings[item.id]
                    if instrument_timings is not None
                    else None
                )
                if metrics is not None:
                    measure_validation(metrics, receipt_mono, received, event, snapshot)
                stale = event is not None and abs(received - event) > MAX_EVENT_DELAY_MS
                if stale:
                    with capture.lock:
                        capture.invalidate_sample(item, "exchange_clock")
                else:
                    kind = Update.SNAPSHOT if snapshot else Update.PACKET
                    observe_book(item, state, capture, received, kind, reset=reset)
                if state.best[0] is not None and state.best[1] is not None:
                    capture.record_validated(item, state, received, event, reset, route)
                    if not stale:
                        measure_recovery(recovering, item, route, event)
                        sample = state.sample(received)
                        if sample:
                            capture.add(
                                item,
                                "books",
                                dict(
                                    sample,
                                    event_ms=event,
                                    available_ms=now_ms(),
                                    status="sample",
                                ),
                            )
                elif stale:
                    with capture.lock:
                        capture.invalidate_book(item, "empty_book")
                if metrics is not None:
                    measure_publication(metrics, receipt_mono, stale)
        return
    channel = packet.get("channel")
    if route.startswith("binance"):
        symbol = packet.get("s")
        rows = [packet] if symbol in items else []
    elif route.startswith("kraken") and channel in ("book", "trade"):
        rows = packet["data"]
    elif channel == "l2Book":
        rows = [packet["data"]]
    elif channel == "trades":
        rows = packet["data"]
    else:
        return

    latest_event = None
    for row in rows:
        symbol = row.get("s") or row.get("symbol") or row.get("coin")
        if symbol not in items:
            continue
        item, trades, book = items[symbol]
        kind = row.get("e", channel)
        if trades:
            event = None
            if kind in ("trade", "aggTrade") and item.exchange == "binance":
                event = binance_trade(row)
            elif kind == "trade" and item.exchange == "kraken":
                event = trade(
                    row["trade_id"],
                    row["timestamp"],
                    row["side"],
                    row["price"],
                    row["qty"],
                )
            elif kind == "trades":
                event = hyperliquid_trade(row)
            if event is not None:
                live = packet.get("type") != "snapshot" and not packet.get("isSnapshot")
                if live and trade_transport and item.id in TRADE_EVIDENCE_IDS:
                    event = trade_transport.annotate(item.id, event, received)
                elif live:
                    # Strict research needs to know when each print was in hand.
                    event["received_ms"] = received
                if event is not None:
                    capture.add(
                        item, "trades", event, received=received if live else None
                    )
        if not book or kind not in ("depthUpdate", "book", "l2Book"):
            continue
        if row.get("fast") is True:
            latest_event = fast_book(
                capture, item, books, row, received, route, counters
            )
            if instrument_timings is not None and latest_event is not None:
                measure_validation(
                    instrument_timings[item.id + "/fast"],
                    receipt_mono,
                    received,
                    latest_event,
                    False,
                )
            continue
        state = books.get(symbol)
        if state is None:
            state = books[symbol] = OrderBook(
                track_levels=item.id in capture.tracked_ids,
                record_changes=item.id in capture.recorded_ids,
            )
        stage_started = monotonic() if stages is not None else None
        with validated_update(capture, item, state, counters):
            if stages is not None:
                stages["book_lock_wait_ms"].append((monotonic() - stage_started) * 1000)
                stage_started = monotonic()
            update = Update.SNAPSHOT
            reset = not state.initialized
            if kind == "depthUpdate":
                if not state.initialized and bootstrap is not None:
                    if not bootstrap.prepare(item, row, state):
                        continue
                else:
                    if not state.initialized:
                        state.binance_snapshot(
                            binance_snapshot(api, item), SNAPSHOT_LEVELS
                        )
                    if state.bridged:
                        update = Update.PACKET
                    if not state.binance_update(row, item.market != "spot"):
                        continue
                    if bootstrap is not None and bootstrap.refresh(item, row, state):
                        update, reset = Update.SNAPSHOT, True
            elif kind == "book":
                snapshot = packet["type"] == "snapshot"
                reset = snapshot
                state.kraken_update(
                    row, snapshot, (kraken_depths or {}).get(symbol, DEPTH)
                )
                if not snapshot:
                    update = Update.PACKET
            else:
                state.hyperliquid_update(row)
            if counters is not None and reset:
                counters["snapshots_validated"] += 1
            if stages is not None:
                stages["validation_ms"].append((monotonic() - stage_started) * 1000)
                stage_started = monotonic()
            event = row.get("time") if kind == "l2Book" else row.get("E")
            if kind == "book" and row.get("timestamp"):
                event = iso_ms(row["timestamp"])
            # Binance spot uses a microsecond timestamp only when requested on the socket.
            if event is not None:
                event = timestamp_us(event) // 1000
            if instrument_timings is not None:
                metrics = instrument_timings[item.id]
                measure_validation(metrics, receipt_mono, received, event, reset)
            if state.record_changes:
                # Record only after native sequence/checksum and two-sided-book validation.
                top = state.best_quote()
                with capture.lock:
                    if capture.accepting and item.id in capture.recorded_ids:
                        if top is None:
                            capture.recorder.gap(item.id, "empty_book")
                        else:
                            capture.recorder.accept(
                                item.id,
                                state,
                                received,
                                event,
                                reset,
                                row.get("U"),
                                row.get("checksum"),
                            )
            if stages is not None:
                stages["recording_ms"].append((monotonic() - stage_started) * 1000)
                stage_started = monotonic()
            if event is not None:
                if route.startswith("kraken"):
                    # A snapshot carries the time of an older change.
                    if not reset:
                        latest_event = max(event, latest_event or event)
                elif route in ("binance-spot", "hyperliquid"):
                    latest_event = event
            stale = event is not None and abs(received - event) > MAX_EVENT_DELAY_MS
            two_sided = state.best[0] is not None and state.best[1] is not None
            if stale:
                # Preserve the validated revisions for replay and scanner clock checks.
                with capture.lock:
                    capture.invalidate_sample(item, "exchange_clock")
            else:
                observe_book(item, state, capture, received, update, reset=reset)

            if two_sided:
                capture.record_validated(item, state, received, event, reset, route)
            else:
                with capture.lock:
                    invalidated = capture.invalidate_book(item, "empty_book")
                    if counters is not None and invalidated:
                        counters["books_invalidated"] += 1

            if two_sided and not stale:
                measure_recovery(recovering, item, route, event)
                sample = state.sample(received)
                if sample:
                    sample.update(
                        event_ms=event, available_ms=now_ms(), status="sample"
                    )
                    capture.add(item, "books", sample)
                    capture.add_depth_summary(item, state, sample)
            if instrument_timings is not None:
                measure_publication(metrics, receipt_mono, stale)
            if stages is not None:
                stages["book_publish_ms"].append((monotonic() - stage_started) * 1000)
    return latest_event
