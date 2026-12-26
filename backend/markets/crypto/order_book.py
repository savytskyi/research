"""Validate venue L2 messages and produce limited-depth snapshots for research."""

from bisect import bisect_left, insort
from decimal import Decimal
from itertools import count
from threading import Lock
from uuid import uuid4
from zlib import crc32

from backend.markets.book_analytics import BookAnalytics, Top

from .model import dec

DEPTH = 100
# Known Binance levels on a side below which a wider snapshot is requested.
REFRESH = 4 * DEPTH
SAMPLE_MS = 5000
LEVEL_SESSION = uuid4().hex
LEVEL_IDS = count(1)


class BookGap(ValueError):
    """The book must be rebuilt from a new venue snapshot."""


def level(price, quantity):
    price, quantity = dec(price), dec(quantity)
    if price is None or quantity is None or price <= 0 or quantity < 0:
        raise BookGap("Invalid price level")
    return price, quantity


def crc_digits(number):
    return format(number, "f").replace(".", "").lstrip("0")


def price_tick(item, top):
    if item.exchange != "hyperliquid":
        return item.specs.get("tickSize")
    decimals = item.specs.get("quantityDecimals")
    if decimals is None:
        return None
    places = (8 if item.market == "spot" else 6) - decimals
    exponents = [
        min(0, max(-places, price.adjusted() - 4)) for price in (top.bid, top.ask)
    ]
    # A spread straddling a change in price increment has no single tick scale.
    return Decimal(1).scaleb(exponents[0]) if exponents[0] == exponents[1] else None


class OrderBook:
    def __init__(self, *, track_levels=False, record_changes=False):
        self.lock = Lock()
        self.record_changes = record_changes
        self.changes = None
        self.level_ids = ({}, {}) if track_levels else None
        self.bids = {}
        self.asks = {}
        self.checksum_text = [{}, {}]
        self.best = [None, None]
        self.depth_prices = None
        self.sequence = None
        self.bounds = (None, None)
        self.initialized = False
        self.bridged = False
        self.last = -1
        self.analytics = BookAnalytics()
        self.last_update = None
        self.last_reading = None

    def apply(self, bids, asks, *, snapshot=False, depth=None):
        changes = ({}, {}) if self.record_changes and not snapshot else None
        self.changes = changes
        if snapshot:
            self.bids.clear()
            self.asks.clear()
        if depth is None:
            self.depth_prices = None
        elif snapshot or self.depth_prices is None:
            self.depth_prices = [sorted(self.bids), sorted(self.asks)]
        for i, (side, entries, bound, is_bid) in enumerate(
            zip((self.bids, self.asks), (bids, asks), self.bounds, (True, False))
        ):
            prices = self.depth_prices[i] if self.depth_prices is not None else None
            best = None if snapshot else self.best[i]
            dirty = False
            identities = self.level_ids[i] if self.level_ids is not None else None
            for price, quantity in entries:
                if bound is not None and (price < bound if is_bid else price > bound):
                    continue
                if changes is not None:
                    if (
                        prices is not None
                        and quantity
                        and price in changes[i]
                        and changes[i][price] is None
                    ):
                        # Re-insertion can change the stored Decimal price precision.
                        # A single coalesced delta cannot represent both mutations.
                        self.changes = changes = None
                    else:
                        changes[i][price] = quantity or None
                if quantity:
                    if identities is not None and price not in identities:
                        identities[price] = next(LEVEL_IDS)
                    if prices is not None and price not in side:
                        insort(prices, price)
                    side[price] = quantity
                    if best is None or (price > best if is_bid else price < best):
                        best = price
                else:
                    removed = side.pop(price, None)
                    if prices is not None and removed is not None:
                        prices.pop(bisect_left(prices, price))
                    if identities is not None:
                        identities.pop(price, None)
                    if best == price:
                        dirty = True
            if prices is not None and len(prices) > depth:
                # Trim the worst levels only after applying the entire venue message.
                cut = slice(None, -depth) if is_bid else slice(depth, None)
                removed_prices = prices[cut]
                del prices[cut]
                for price in removed_prices:
                    del side[price]
                    if changes is not None:
                        changes[i][price] = None
                    if identities is not None:
                        identities.pop(price, None)
            if snapshot and identities is not None:
                for price in identities.keys() - side.keys():
                    del identities[price]
            if prices is not None:
                self.best[i] = prices[-1 if is_bid else 0] if prices else None
            else:
                self.best[i] = (
                    (max if is_bid else min)(side, default=None) if dirty else best
                )
        self.initialized = True

    def track_levels(self):
        if self.level_ids is None:
            self.level_ids = tuple(
                {price: next(LEVEL_IDS) for price in side}
                for side in (self.bids, self.asks)
            )

    def best_quote(self):
        bid, ask = self.best
        if bid is None or ask is None:
            return None
        if bid >= ask:
            raise BookGap("Locked or crossed book")
        return Top(bid, self.bids[bid], ask, self.asks[ask])

    def top(self, count=DEPTH):
        if self.depth_prices is None:
            bids = sorted(self.bids, reverse=True)[:count]
            asks = sorted(self.asks)[:count]
        else:
            bids, asks = self.depth_prices
            bids = bids[max(0, len(bids) - count) :][::-1]
            asks = asks[:count]
        return (
            [(price, self.bids[price]) for price in bids],
            [(price, self.asks[price]) for price in asks],
        )

    def binance_snapshot(self, snapshot, limit):
        bids, asks = (
            [level(*entry) for entry in snapshot[side]] for side in ("bids", "asks")
        )
        self.bounds = (None, None)
        self.bridged = False
        self.apply(bids, asks, snapshot=True)
        self.bounds = (
            min(self.bids) if len(bids) >= limit else None,
            max(self.asks) if len(asks) >= limit else None,
        )
        self.sequence = snapshot["lastUpdateId"]

    def binance_update(self, packet, futures):
        first, last = packet["U"], packet["u"]
        if last < self.sequence or (
            last == self.sequence and (not futures or self.bridged)
        ):
            return False
        if futures and self.bridged:
            continuous = packet["pu"] == self.sequence
        else:
            target = self.sequence + (not futures)
            continuous = first <= target <= last
        if not continuous:
            raise BookGap("Binance update sequence gap")
        self.apply(
            [level(*row) for row in packet["b"]], [level(*row) for row in packet["a"]]
        )
        if any(
            bound is not None and len(side) < DEPTH
            for bound, side in zip(self.bounds, (self.bids, self.asks))
        ):
            raise BookGap("Binance known depth fell below the captured range")
        self.sequence, self.bridged = last, True
        return True

    def binance_thin(self):
        """Price has used up most of one side of the snapshot's range."""
        return any(
            bound is not None and len(side) < REFRESH
            for bound, side in zip(self.bounds, (self.bids, self.asks))
        )

    def binance_rebase(self, snapshot, limit, packets, futures):
        """Continue from a newer snapshot. False leaves the book as it was.

        The packets are every update since the snapshot was requested. They are
        tried on a copy first, so a snapshot that cannot be bridged costs nothing.
        """
        trial = OrderBook()
        try:
            trial.binance_snapshot(snapshot, limit)
            for packet in packets:
                trial.binance_update(packet, futures)
        except BookGap:
            return False
        if trial.best[0] is None or trial.best[1] is None:
            return False
        self.binance_snapshot(snapshot, limit)
        for packet in packets:
            self.binance_update(packet, futures)
        return True

    def kraken_update(self, row, snapshot, depth=DEPTH):
        if not snapshot and not self.initialized:
            raise BookGap("Kraken update arrived before its snapshot")
        self.apply(
            [level(x["price"], x["qty"]) for x in row.get("bids", ())],
            [level(x["price"], x["qty"]) for x in row.get("asks", ())],
            snapshot=snapshot,
            depth=depth,
        )
        if self.kraken_checksum() != row["checksum"]:
            raise BookGap("Kraken book checksum mismatch")

    def kraken_checksum(self):
        """CRC of the ten best levels. An update changes few, so the rest keep their text."""
        bids, asks = self.top(10)
        value = ""
        for i, levels in ((1, asks), (0, bids)):
            known, current = self.checksum_text[i], {}
            for price, quantity in levels:
                text = known.get(price)
                # Equal decimals can be written with different digits. Compare identity.
                if text is None or text[0] is not price or text[1] is not quantity:
                    text = price, quantity, crc_digits(price) + crc_digits(quantity)
                current[price] = text
                value += text[2]
            self.checksum_text[i] = current
        return crc32(value.encode("ascii"))

    def hyperliquid_update(self, row):
        bids, asks = (
            [level(x["px"], x["sz"]) for x in entries] for entries in row["levels"]
        )
        self.apply(bids, asks, snapshot=True)

    def sample(self, time_ms):
        if time_ms // SAMPLE_MS <= self.last // SAMPLE_MS or self.best_quote() is None:
            return None
        bids, asks = self.top()
        self.last = time_ms
        return dict(time_ms=time_ms, bids=bids, asks=asks)
