"""Top-of-book analytics over a provider's already reconstructed order book."""

from dataclasses import dataclass
from enum import StrEnum
from math import isfinite


@dataclass(frozen=True, slots=True)
class Top:
    bid: float
    bid_size: float
    ask: float
    ask_size: float

    @property
    def valid(self):
        return (
            all(map(isfinite, (self.bid, self.bid_size, self.ask, self.ask_size)))
            and self.bid < self.ask
            and min(self.bid_size, self.ask_size) > 0
        )


def microprice(top, price_tick=None):
    """Return price and displacement in ticks, with tick size supplied by the instrument."""
    if not top.valid:
        return None, None
    bid, ask = float(top.bid), float(top.ask)
    bid_size, ask_size = float(top.bid_size), float(top.ask_size)
    half_spread = (ask - bid) / 2
    displacement = half_spread * ((bid_size - ask_size) / (bid_size + ask_size))
    tick = float(price_tick) if price_tick is not None else 0
    return bid + half_spread + displacement, (
        displacement / tick if isfinite(tick) and tick > 0 else None
    )


def order_flow_imbalance(previous, current):
    """Signed change in displayed best-quote liquidity, in the feed's size units."""
    bid = (
        current.bid_size
        if current.bid > previous.bid
        else -previous.bid_size
        if current.bid < previous.bid
        else current.bid_size - previous.bid_size
    )
    ask = (
        -current.ask_size
        if current.ask < previous.ask
        else previous.ask_size
        if current.ask > previous.ask
        else previous.ask_size - current.ask_size
    )
    return bid + ask


class Update(StrEnum):
    SNAPSHOT = "snapshot"
    EVENT = "event"
    PACKET = "packet"
    RECORDED = "recorded_update"


class BookAnalytics:
    """One instance per feed and instrument. The adapter verifies continuity and atomicity.

    Seed with SNAPSHOT. Reset on a gap, disconnect or session roll. EVENT is only for
    a single underlying event, PACKET for conflated messages and RECORDED for archive
    rows whose exchange granularity is unverified.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.top = None
        self.kind = Update.SNAPSHOT
        self.ofi = None
        self.total = 0.0
        self.count = 0

    def observe(self, top, kind):
        if top is None or not top.valid:
            self.reset()
            return
        if kind == Update.SNAPSHOT or (self.kind not in (Update.SNAPSHOT, kind)):
            self.reset()
        self.ofi = (
            float(order_flow_imbalance(self.top, top))
            if self.top is not None and kind != Update.SNAPSHOT
            else None
        )
        self.top, self.kind = top, kind
        if self.ofi is not None:
            self.total += self.ofi
            self.count += 1

    def reading(self, price_tick=None):
        if self.top is None:
            return None
        price, ticks = microprice(self.top, price_tick)
        return dict(
            microprice=price,
            displacement_ticks=ticks,
            ofi=self.ofi,
            ofi_kind=self.kind,
            cumulative_ofi=self.total if self.count else None,
        )
