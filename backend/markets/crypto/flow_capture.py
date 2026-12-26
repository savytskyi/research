"""The latest validated trades and books of one worker, and their way into storage."""

import logging
from collections import Counter, defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from queue import Empty, Full, Queue
from threading import Lock
from time import monotonic
from .catalog import now_ms
from .model import EXCHANGES
from .order_book import DEPTH, LEVEL_SESSION, OrderBook
from . import depth_summary, spot_venues
from backend.markets.live_depth import LiveDepth
from .flow_routes import (
    FAST_DEPTH,
    KRAKEN_SPOT_BOOK_ROUTES,
    KRAKEN_SPOT_ROUTES,
    KRAKEN_SPOT_TRADE_ROUTE,
    on_route,
    regular_flow_items,
)

log = logging.getLogger(__name__)

FAST_STALE_MS = 3000

BOOK_DEPTHS = {"kraken": 10, "hyperliquid": 20}


@dataclass(frozen=True)
class ValidatedBook:
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]
    received: int
    event: int | None
    revision: int
    sequence: int | None
    generation: int
    bid_ids: tuple[int, ...]
    ask_ids: tuple[int, ...]
    session: str
    confirmed: int | None = None


@dataclass(frozen=True)
class ValidatedDepth:
    state: OrderBook
    depth: int
    received: int
    event: int | None
    revision: int
    generation: int
    route: str | None = None

    def snapshot(self):
        bids, asks = self.state.top(self.depth)
        identities = self.state.level_ids
        return ValidatedBook(
            tuple(bids),
            tuple(asks),
            self.received,
            self.event,
            self.revision,
            self.state.sequence,
            self.generation,
            tuple(identities[0][price] for price, _ in bids)
            if identities is not None
            else (),
            tuple(identities[1][price] for price, _ in asks)
            if identities is not None
            else (),
            LEVEL_SESSION,
        )


class Capture:
    def __init__(self, recorder=None, owns=lambda instrument: True):
        self.recorder = recorder
        self.owns = owns
        self.recorded_ids = frozenset()
        self.items = ()
        self.taps = {}
        self.public_ids = None
        self.tracked_ids = set()
        self.regular_depth_ids = frozenset()
        self.validated = {}
        self.fast = {}
        self.sampled = set()
        self.route_health = {}
        self.connections = Counter()
        self.transports = {}
        self.book_progress = {}
        self.validated_snapshots = {}
        self.revision = 0
        self.pending = {}
        self.recent = {}
        self.books = {}
        self.book_metrics = {}
        self.diagnostics = {}
        self.trade_ids = set()
        self.book_ids = set()
        self.shallow_kraken = set()
        self.kraken_shards = {}
        self.lock = Lock()
        self.last_overflow = {}
        self.accepting = True

    def set_items(self, listings, settings, tracked=(), taps=None):
        # Apply the per-exchange limit before keeping this process's share.
        by_id = {
            key: entry
            for key, entry in regular_flow_items(listings, settings).items()
            if self.owns(key)
        }
        public_ids = frozenset(by_id)
        regular_books = {key for key, (_, _, book) in by_id.items() if book}
        catalog = {item.id: item for item in listings}
        tracked = tuple(
            key
            for key in tracked
            if key in catalog
            and self.owns(key)
            and catalog[key].active
            and settings.get(key, {}).get("book") is not False
        )
        for key in tracked:
            if key not in regular_books:
                item, trades, _ = by_id.get(key, (catalog[key], False, False))
                by_id[key] = (item, trades, True)
        items = tuple(by_id.values())
        with self.lock:
            if self.recorder is not None:
                recording = regular_books & self.recorder.instruments
                for key in self.recorded_ids - recording:
                    self.recorder.gap(key, "subscription_removed")
                self.recorded_ids = recording
            self.items = items
            self.public_ids = public_ids
            self.tracked_ids = frozenset(tracked)
            self.regular_depth_ids = frozenset(
                item.id
                for item, _, _ in items
                if item.exchange in (*EXCHANGES, *spot_venues.SOCKETS)
                and item.id in regular_books
            )
            self.taps = taps or {}
            self.validated_snapshots = {
                k: v
                for k, v in self.validated_snapshots.items()
                if k in self.tracked_ids
            }
            self.validated = {
                k: v
                for k, v in self.validated.items()
                if k in self.tracked_ids or k in self.regular_depth_ids
            }
            self.fast = {k: v for k, v in self.fast.items() if k in self.tracked_ids}
            self.trade_ids = {item.id for item, trades, _ in items if trades}
            self.book_ids = {item.id for item, _, book in items if book}
            self.shallow_kraken = {
                item.stream_symbol
                for item, _, book in items
                if book
                and item.exchange == "kraken"
                and item.market == "spot"
                and item.id not in regular_books
            }
            self.diagnostics = {
                item.id: self.diagnostics.get(item.id) or LiveDepth()
                for item, _, _ in items
            }
            for item, trades, book in items:
                if not trades:
                    self.diagnostics[item.id].reset_trades()
                if not book:
                    self.diagnostics[item.id].reset_book()
            self.recent = {
                item.id: self.recent[item.id]
                for item, trades, _ in items
                if trades and item.id in self.recent
            }
            self.books = {
                item.id: self.books[item.id]
                for item, _, book in items
                if book and item.id in self.books
            }
            self.book_metrics = {
                item.id: self.book_metrics[item.id]
                for item, _, book in items
                if book and item.id in self.book_metrics
            }

    def routes(self, route):
        return {
            item.stream_symbol: (item, capture_trades, capture_book)
            for item, trades, book in self.items
            for capture_trades, capture_book in [on_route(route, item, trades, book)]
            if capture_trades or capture_book
        }

    def flow_subscriptions(self, route):
        with self.lock:
            if route not in KRAKEN_SPOT_ROUTES:
                items = self.routes(route)
                return items, {
                    symbol: FAST_DEPTH
                    for symbol, (item, _, book) in items.items()
                    if route == "hyperliquid" and book and item.id in self.tracked_ids
                }
            items = self.routes("kraken-spot")
            if route == KRAKEN_SPOT_TRADE_ROUTE:
                return {
                    symbol: (item, True, False)
                    for symbol, (item, trades, _) in items.items()
                    if trades
                }, {}
            symbols = sorted(
                (symbol for symbol, (_, _, book) in items.items() if book),
                key=lambda symbol: (symbol in self.shallow_kraken, symbol),
            )
            # Keep ownership stable even when a short-lived scanner lease changes
            # the plan. Different shard workers reconnect independently.
            counts = Counter(
                self.kraken_shards[s] for s in symbols if s in self.kraken_shards
            )
            for symbol in symbols:
                if symbol not in self.kraken_shards:
                    assigned = min(
                        range(len(KRAKEN_SPOT_BOOK_ROUTES)), key=counts.__getitem__
                    )
                    self.kraken_shards[symbol] = assigned
                    counts[assigned] += 1
            shard = KRAKEN_SPOT_BOOK_ROUTES.index(route)
            selected = {
                symbol: (items[symbol][0], False, True)
                for symbol in symbols
                if self.kraken_shards[symbol] == shard
            }
            return selected, {
                symbol: 10 for symbol in selected.keys() & self.shallow_kraken
            }

    def close(self):
        """Mark where each sampled book stops, then refuse further observations."""
        with self.lock:
            for item, _, _ in self.items:
                self.invalidate_sample(item, "collector_stopped")
            self.accepting = False

    def add(self, item, feed, row, *, received=None):
        with self.lock:
            if not self.accepting:
                return
            if feed == "books":
                self.begin_sample(item, row)
            self.enqueue(item, feed, row)
            if feed == "trades":
                recent = self.recent.setdefault(item.id, {})
                identity = row["id"]
                if identity not in recent:
                    if received is not None and item.id in self.trade_ids:
                        self.diagnostics[item.id].observe_trade(
                            row["time_us"] // 1000,
                            received,
                            float(row["quantity"]),
                            row["side"],
                            row["fills"],
                            identity,
                        )
                    recent[identity] = {
                        **{key: row[key] for key in ("id", "time_us", "side", "fills")},
                        "price": float(row["price"]),
                        "quantity": float(row["quantity"]),
                    }
                    if len(recent) > 50:
                        del recent[next(iter(recent))]
            else:
                self.books[item.id] = dict(
                    time_ms=row["time_ms"],
                    bids=[[float(p), float(q)] for p, q in row["bids"]],
                    asks=[[float(p), float(q)] for p, q in row["asks"]],
                )

    def add_depth_summary(self, item, state, sample):
        """Archive the wider range beside the exact sample taken at the same time."""
        if item.id not in depth_summary.LISTINGS:
            return
        summary = depth_summary.summarize(state)
        if summary is None:
            return
        keys = ("time_ms", "event_ms", "available_ms")
        with self.lock:
            if self.accepting and item.id in self.regular_depth_ids:
                self.enqueue(
                    item, "depth", summary | {key: sample[key] for key in keys}
                )

    def begin_sample(self, item, row):
        """Mark where this process takes over a sampled series, even after a crash."""
        if item.id in self.sampled:
            return
        self.sampled.add(item.id)
        stamp = row["time_ms"] - 1
        self.enqueue(
            item,
            "books",
            dict(
                time_ms=stamp,
                available_ms=stamp,
                status="collector_started",
                bids=[],
                asks=[],
            ),
        )

    def enqueue(self, item, feed, row):
        queue = self.pending.get(item.exchange)
        if queue is None:
            queue = self.pending[item.exchange] = Queue(maxsize=60_000)
        try:
            queue.put_nowait((item, feed, row))
        except Full:
            now = monotonic()
            if now >= self.last_overflow.get(item.exchange, 0):
                log.error(
                    "%s order flow buffer is full. Observations are being dropped",
                    item.exchange,
                )
                self.last_overflow[item.exchange] = now + 60

    def observe_depth(self, item, received, top, ofi, levels, reading, reset):
        with self.lock:
            if self.accepting and item.id in self.book_ids:
                diagnostics = self.diagnostics[item.id]
                if reset:
                    diagnostics.reset_book()
                diagnostics.observe_book(received, top, ofi, levels)
            if reading is not None:
                self.book_metrics[item.id] = reading

    def leased_books(self, keys):
        """The book each lease reads: the fast one unless its feed has gone quiet."""
        books = {}
        for key in keys:
            fast, full = self.fast.get(key), self.validated.get(key)
            if fast and full and full.received - fast.received > FAST_STALE_MS:
                fast = None
            if depth := fast or full:
                books[key] = depth
        return books

    def record_validated(
        self, item, state, received, event, reset, route=None, *, fast=False
    ):
        """Publish a validated book. The fast and full books of a listing stay separate."""
        key = item.id
        if key not in self.tracked_ids and key not in self.regular_depth_ids:
            return
        with self.lock:
            if not self.accepting or (
                key not in self.tracked_ids and key not in self.regular_depth_ids
            ):
                return
            if key in self.tracked_ids:
                state.track_levels()
            self.revision += 1
            views = self.fast if fast else self.validated
            prev = views.get(item.id)
            generation = self.revision if reset or prev is None else prev.generation
            depth = ValidatedDepth(
                state,
                FAST_DEPTH if fast else BOOK_DEPTHS.get(item.exchange, 1000),
                received,
                event,
                self.revision,
                generation,
                route,
            )
            views[item.id] = depth
            # A recording follows one book, so its revisions form a single sequence.
            taps = self.taps.get(item.id)
            if taps and self.leased_books((item.id,))[item.id] is depth:
                snapshot = depth.snapshot()
                for tap in taps:
                    tap("book", received, item.id, snapshot)

    def validated_view(self, ids, boundary, clock=now_ms, *, regular=False):
        with self.lock:
            eligible = self.regular_depth_ids if regular else self.tracked_ids
            views = self.validated if regular else self.leased_books(ids)
            states = {
                key: depth.state
                for key, depth in views.items()
                if key in ids and key in eligible
            }
        # Socket readers mutate one book at a time and take the capture lock second.
        # Taking book locks in listing order gives each caller a coherent scan/arrival view.
        with ExitStack() as locks:
            for _, state in sorted(states.items()):
                locks.enter_context(state.lock)
            with self.lock:
                eligible = self.regular_depth_ids if regular else self.tracked_ids
                subscribed = eligible & ids
                views = self.validated if regular else self.leased_books(ids)
                depths = {
                    key: depth
                    for key, depth in views.items()
                    if key in subscribed
                    and states.get(key) is depth.state
                    and (
                        self.transports.get(depth.route) == "connected"
                        if regular
                        else depth.state.level_ids is not None
                    )
                }
                # The view can include books received while the worker waited for the locks.
                stamp = clock()
                progress = self.book_progress.copy()
                extra = boundary(stamp, depths, progress)
                cached = self.validated_snapshots.copy()
            snapshots, fresh = {}, {}
            for key, depth in depths.items():
                if regular:
                    snapshots[key] = replace(depth, depth=DEPTH).snapshot()
                    continue
                view = cached.get(key)
                if view is None or view.revision != depth.revision:
                    view = fresh[key] = depth.snapshot()
                confirmed = progress.get(depth.route)
                if confirmed is not None and confirmed > depth.received:
                    view = replace(view, confirmed=confirmed)
                snapshots[key] = view
            if fresh:
                with self.lock:
                    for key, view in fresh.items():
                        if self.leased_books((key,)).get(key) is depths[key]:
                            self.validated_snapshots[key] = view
            return snapshots, subscribed, stamp, extra

    def coverage(self, ids):
        """The feed behind each viewed book and the most levels it can show per side."""
        with self.lock:
            return {
                key: dict(
                    feed="fast" if depth is self.fast.get(key) else "full",
                    levels=depth.depth,
                )
                for key, depth in self.leased_books(ids).items()
            }

    def report(self, route, summary):
        with self.lock:
            self.route_health[route] = summary

    def health(self):
        transports = self.transport_states()
        with self.lock:
            return dict(
                transports=transports,
                connections=dict(self.connections),
                routes=self.route_health.copy(),
            )

    def transport(self, route, status):
        with self.lock:
            self.transports[route] = status
            if status == "connected":
                self.connections[route] += 1
            else:
                self.book_progress.pop(route, None)

    def confirm_book_progress(self, route, received, event):
        with self.lock:
            if abs(received - event) <= 2_000:
                self.book_progress[route] = received
            else:
                self.book_progress.pop(route, None)

    def transport_states(self):
        with self.lock:
            transports = self.transports.copy()
            book_states = [transports.get(route) for route in KRAKEN_SPOT_BOOK_ROUTES]
            if "connected" in book_states:
                transports["kraken-spot"] = "connected"
            elif "connecting" in book_states:
                transports["kraken-spot"] = "connecting"
            elif "disconnected" in book_states:
                transports["kraken-spot"] = "disconnected"
            return transports

    def invalidate_sample(self, item, reason):
        prior = self.books.pop(item.id, None)
        if self.accepting and prior is not None and item.id in self.regular_depth_ids:
            stamp = now_ms()
            self.enqueue(
                item,
                "books",
                dict(
                    time_ms=stamp,
                    available_ms=stamp,
                    status=reason,
                    bids=[],
                    asks=[],
                ),
            )

    def invalidate_book(self, item, reason="transport_reset"):
        if item.id in self.recorded_ids:
            self.recorder.gap(item.id, reason)
        fast = self.fast.pop(item.id, None)
        invalidated = self.validated.pop(item.id, None) or fast
        self.validated_snapshots.pop(item.id, None)
        if invalidated:
            for tap in self.taps.get(item.id, ()):
                tap("disconnect", now_ms(), item.id, None)
        self.invalidate_sample(item, reason)
        self.book_metrics.pop(item.id, None)
        if item.id in self.diagnostics:
            self.diagnostics[item.id].reset_book()
        return invalidated is not None

    def observe_trade_transport(self, items, stamp):
        with self.lock:
            for item, trades, _ in items.values():
                if trades and item.id in self.trade_ids:
                    self.diagnostics[item.id].observe_trade_feed(stamp)

    def invalidate(self, items, reason="transport_reset"):
        invalidated = 0
        with self.lock:
            for item, trades, book in items.values():
                if trades and item.id in self.diagnostics:
                    self.diagnostics[item.id].reset_trades()
                if book:
                    invalidated += self.invalidate_book(item, reason)
        return invalidated

    def snapshot(self):
        with self.lock:
            stamp = now_ms()
            return {
                key: dict(
                    trades=list(self.recent.get(key, {}).values()),
                    book=self.books.get(key),
                    book_metrics=self.book_metrics.get(key),
                    diagnostics=self.diagnostics[key].reading(stamp)
                    if key in self.diagnostics
                    else None,
                )
                for key in (
                    self.recent.keys()
                    | self.books.keys()
                    | self.book_metrics.keys()
                    | self.diagnostics.keys()
                )
                if self.public_ids is None or key in self.public_ids
            }

    def persist(self, store, exchange, stop):
        batch = defaultdict(list)
        count = 0
        due = monotonic() + 120
        retry_at = 0
        while True:
            queue = self.pending.get(exchange)
            while queue is not None and count < 20_000:
                try:
                    item, feed, row = queue.get_nowait()
                except Empty:
                    break
                batch[feed].append({**row, "instrument": item.id})
                count += 1
            now = monotonic()
            if stop.is_set() or (now >= retry_at and (count >= 20_000 or now >= due)):
                for feed, rows in list(batch.items()):
                    started = monotonic()
                    try:
                        store.append_exchange(exchange, feed, rows)
                    except Exception:
                        log.exception("%s could not persist %s", exchange, feed)
                    else:
                        if feed == "books":
                            oldest = min(
                                row.get("available_ms", row["time_ms"]) for row in rows
                            )
                            log.info(
                                "%s sampled books archive rows=%s queue_depth=%s "
                                "oldest_published_ms=%s writer_ms=%.1f",
                                exchange,
                                len(rows),
                                queue.qsize() if queue else 0,
                                now_ms() - oldest,
                                (monotonic() - started) * 1000,
                            )
                        count -= len(rows)
                        del batch[feed]
                due = monotonic() + 120
                retry_at = monotonic() + 15 if count else 0
                if count:
                    due = retry_at
            if stop.is_set() and (count or queue is None or queue.empty()):
                return
            stop.wait(1)


def compact(store, exchanges, stop):
    if stop.wait(120):
        return
    while not stop.is_set():
        cutoff = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
        for exchange in exchanges:
            if stop.is_set():
                return
            try:
                store.compact(exchange, cutoff)
            except Exception:
                log.exception("%s could not compact old order flow files", exchange)
        if stop.wait(6 * 3600):
            return
