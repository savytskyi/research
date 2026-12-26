"""Bounded live diagnostics for validated books and normalized trades."""

from collections import deque
from dataclasses import dataclass, field
from math import log, sqrt
from statistics import median

WINDOW_SECONDS = 30
BOOK_STALE_MS = 20_000
TRADE_EVIDENCE_STALE_MS = 25_000  # The socket pings every 20 seconds.
WALL_LEVELS = 20
WALL_MEMORY_SECONDS = 60


@dataclass(slots=True)
class BookSecond:
    ofi: float = 0.0
    depth: float = 0.0
    mid: float | None = None
    withdrawals: int = 0
    reappearances: int = 0


@dataclass(slots=True)
class TradeSecond:
    identities: set = field(default_factory=set)
    fills: int = 0
    volume: float = 0.0
    buy: float = 0.0
    sell: float = 0.0


@dataclass(slots=True)
class Wall:
    since: int
    peak: float
    size: float
    withdrawn: int | None = None


class LiquidityWalls:
    """Track large displayed levels only while their prices remain observable."""

    def __init__(self):
        self.walls = {}
        self.changes = deque(maxlen=6)

    def observe(self, second, side, levels):
        withdrawals = reappearances = 0
        sizes = dict(levels)
        threshold = 3 * median(sizes.values()) if len(sizes) >= 5 else None
        for key, wall in list(self.walls.items()):
            wall_side, price = key
            if wall_side != side:
                continue
            # A price outside the visible range is censored, even if it later returns.
            covered = bool(levels) and (
                price >= levels[-1][0] if side == "bid" else price <= levels[-1][0]
            )
            if not covered or (
                wall.withdrawn is not None
                and second - wall.withdrawn > WALL_MEMORY_SECONDS
            ):
                del self.walls[key]
                continue
            size = float(sizes.get(price, 0))
            if wall.withdrawn is not None:
                if threshold is not None and size >= threshold and size > wall.peak / 2:
                    self.walls[key] = Wall(second, size, size)
                    self.record(second, side, price, wall.size, size, "reappearance")
                    reappearances += 1
            elif size <= wall.peak / 2:
                self.record(second, side, price, wall.size, size, "withdrawal")
                wall.size = size
                wall.withdrawn = second
                withdrawals += 1
            else:
                wall.size = size
                wall.peak = max(wall.peak, size)

        if threshold is not None:
            for price, size in levels:
                if size >= threshold:
                    self.walls.setdefault(
                        (side, price), Wall(second, float(size), float(size))
                    )
        return withdrawals, reappearances

    def record(self, second, side, price, previous_size, size, kind):
        self.changes.appendleft(
            dict(
                time_ms=second * 1000,
                side=side,
                price=float(price),
                previous_size=previous_size,
                size=size,
                kind=kind,
            )
        )

    def active(self, second):
        return [
            dict(
                side=side,
                price=float(price),
                size=wall.size,
                age_seconds=second - wall.since,
            )
            for (side, price), wall in self.walls.items()
            if wall.withdrawn is None
        ]


class LiveDepth:
    """One listing's metrics. The caller serializes access and resets broken feeds.

    Book inputs are received-time observations. Trade inputs are exchange-time executions
    and must exclude subscription snapshots. Book levels are sorted
    best first and contain positive size. A provider with snapshot-only depth omits OFI.
    """

    def __init__(self):
        self.reset_book()
        self.reset_trades()

    def reset_book(self):
        self.book_seconds = {}
        self.book_started = self.book_time_ms = None
        self.walls = LiquidityWalls()

    def reset_trades(self):
        self.trade_seconds = {}
        self.trade_started = self.trade_evidence_ms = None

    def observe_book(self, time_ms, top, ofi, levels=None):
        second = time_ms // 1000
        if (
            self.book_time_ms is None
            or not 0 <= time_ms - self.book_time_ms < BOOK_STALE_MS
        ):
            self.reset_book()
            self.book_started = second + 1
        if self.book_time_ms is not None and second > self.book_time_ms // 1000 + 1:
            self.book_started = second + 1
            self.walls = LiquidityWalls()
        self.book_time_ms = time_ms
        bucket = self.book_seconds.get(second)
        if bucket is None:
            bucket = self.book_seconds[second] = BookSecond()
        if ofi is not None:
            bucket.ofi += ofi
            bucket.depth += float(top.bid_size + top.ask_size)
        if levels is None:
            return
        bid, ask = float(top.bid), float(top.ask)
        mid = (bid + ask) / 2
        if mid > 0:
            bucket.mid = mid
        for side, rows in zip(("bid", "ask"), levels):
            withdrawals, reappearances = self.walls.observe(second, side, rows)
            bucket.withdrawals += withdrawals
            bucket.reappearances += reappearances

    def observe_trade(self, time_ms, received_ms, quantity, side, fills, identity):
        second = time_ms // 1000
        received = received_ms // 1000
        if not received - WINDOW_SECONDS <= second <= received:
            return
        self.observe_trade_feed(received_ms, trade=True)
        bucket = self.trade_seconds.get(second)
        if bucket is None:
            bucket = self.trade_seconds[second] = TradeSecond()
        if identity is not None:
            if identity in bucket.identities:
                return
            bucket.identities.add(identity)
        bucket.fills += fills
        bucket.volume += quantity
        if side == "buy":
            bucket.buy += quantity
        elif side == "sell":
            bucket.sell += quantity

    def observe_trade_feed(self, time_ms, *, trade=False):
        """Extend coverage after the first live print has confirmed the subscription."""
        last = self.trade_evidence_ms
        if last is None and not trade:
            return
        if last is None or not 0 <= time_ms - last < TRADE_EVIDENCE_STALE_MS:
            self.reset_trades()
            self.trade_started = time_ms // 1000 + 1
        self.trade_evidence_ms = time_ms

    def reading(self, now_ms):
        second = now_ms // 1000
        start = second - WINDOW_SECONDS
        for buckets in (self.book_seconds, self.trade_seconds):
            for stamp in list(buckets):
                if stamp < start or stamp > second:
                    del buckets[stamp]

        book = [
            self.book_seconds[t] for t in range(start, second) if t in self.book_seconds
        ]
        mids = [bucket.mid for bucket in book if bucket.mid is not None]
        gap = longest_gap = 0
        for t in range(start, second):
            bucket = self.book_seconds.get(t)
            gap = gap + 1 if bucket is None or bucket.mid is None else 0
            longest_gap = max(longest_gap, gap)
        fresh_book = (
            self.book_time_ms is not None and 0 <= now_ms - self.book_time_ms < 2_000
        )
        book_ready = fresh_book and start >= self.book_started and longest_gap == 0
        trades = None
        if (
            self.trade_evidence_ms is not None
            and 0 <= now_ms - self.trade_evidence_ms < TRADE_EVIDENCE_STALE_MS
            and start >= self.trade_started
        ):
            trades = [
                bucket
                for t, bucket in self.trade_seconds.items()
                if start <= t < second
            ]
        depth = sum(bucket.depth for bucket in book)
        walls = self.walls.active(second) if fresh_book else []
        return dict(
            time_ms=second * 1000,
            book_observed_seconds=len(mids),
            book_longest_gap_seconds=longest_gap,
            book_window_complete=book_ready,
            trade_window_complete=trades is not None,
            normalized_ofi=sum(bucket.ofi for bucket in book) / depth
            if book_ready and depth
            else None,
            realized_volatility_bps=10_000
            * sqrt(sum(log(b / a) ** 2 for a, b in zip(mids, mids[1:])))
            if book_ready and len(mids) >= 2
            else None,
            trades_per_second=sum(bucket.fills for bucket in trades) / WINDOW_SECONDS
            if trades is not None
            else None,
            volume_per_second=sum(bucket.volume for bucket in trades) / WINDOW_SECONDS
            if trades is not None
            else None,
            buy_volume=sum(bucket.buy for bucket in trades)
            if trades is not None
            else None,
            sell_volume=sum(bucket.sell for bucket in trades)
            if trades is not None
            else None,
            active_walls=len(walls) if fresh_book else None,
            oldest_wall_seconds=max((wall["age_seconds"] for wall in walls), default=0)
            if fresh_book
            else None,
            withdrawals=sum(bucket.withdrawals for bucket in book)
            if book_ready
            else None,
            reappearances=sum(bucket.reappearances for bucket in book)
            if book_ready
            else None,
            wall_changes=[
                change
                for change in self.walls.changes
                if change["time_ms"] >= start * 1000
            ]
            if fresh_book
            else [],
            walls=sorted(walls, key=lambda wall: (-wall["age_seconds"], -wall["size"]))[
                :6
            ],
        )
