"""Reconstruct order books and charts from ordered Depth Archive Parquet events."""

from bisect import bisect_left, insort
from collections import Counter
from datetime import datetime, timezone
from math import ceil, floor, isfinite

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from .book_continuity import (
    OUTAGE,
    PARTIAL,
    PENDING,
    RECONCILED_TOP,
    STALE,
    STATES,
    BookContinuity,
)
from .coverage import EMPTY, intersect, merge, total

BATCH_ROWS = 128 * 1024
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MATRIX_VERSION = 2
RECONSTRUCTION_VERSION = 2
SCENE_TRACES = ("bid", "ask", "last", "cvd")
COLUMNS = """
sequence timestamp_ns tag alias pips size_multiplier is_bid price_ticks quantity order_id
is_bid_aggressor is_otc message_type interval time_unit flag_1 flag_2 mode_code
""".split()
MARKET_TAGS = (1, 2, 6, 11, 12, 13)
TAGS = pa.array((0, 7, 14, *MARKET_TAGS), type=pa.int16())


class DepthSide:
    """Keep prices ordered so sampling costs only the requested number of levels."""

    def __init__(self, sign):
        self.sign = sign
        self.prices = []
        self.sizes = {}
        self.total = 0
        self.seen = False

    def set(self, price, quantity):
        self.seen = True
        key = self.sign * price
        old = self.sizes.get(key, 0)
        if quantity:
            self.sizes[key] = quantity
            if not old:
                insort(self.prices, key)
        elif old:
            del self.sizes[key]
            self.prices.pop(bisect_left(self.prices, key))
        self.total += quantity - old

    def sample(self, levels):
        return (
            self.prices[0] * self.sign if self.prices else None,
            sum(self.sizes[p] for p in self.prices[:levels]),
            self.total,
        )

    def top(self, levels):
        return [(p * self.sign, self.sizes[p]) for p in self.prices[:levels]]


def immediate_depth_reset(message, immediate):
    return message == "RESET_DEPTH" and immediate is True


def instrument(raw, name):
    tag_col = raw.schema_arrow.names.index("tag")
    definitions = {}
    for i in range(raw.num_row_groups):
        stats = raw.metadata.row_group(i).column(tag_col).statistics
        if stats is not None and stats.has_min_max and not stats.min <= 0 <= stats.max:
            continue
        group = raw.read_row_group(
            i, columns=["tag", "alias", "symbol", "pips", "size_multiplier"]
        )
        definitions.update(
            (row["alias"], row)
            for row in group.filter(pc.equal(group["tag"], 0)).to_pylist()
            if row["alias"] not in definitions
        )
    matches = [
        row
        for alias, row in definitions.items()
        if name.casefold() in (alias.casefold(), (row["symbol"] or "").casefold())
    ]
    if not matches:
        matches = [
            row
            for row in definitions.values()
            if (row["symbol"] or "").casefold().startswith(name.casefold())
        ]
    if len(matches) != 1:
        choices = ", ".join(
            sorted(row["alias"] for row in matches or definitions.values())
        )
        raise ValueError(
            f"instrument {name!r} has {len(matches)} matches; choose an alias from {choices}"
        )
    return matches[0]


class Grid:
    """Integer time edges and exact overlap integrals for piecewise-constant depth."""

    def __init__(self, start, end, bins):
        self.start, self.end = start, end
        self.edges = np.array(
            [start + (end - start) * i // bins for i in range(bins + 1)]
        )
        self.bins = bins
        self.widths = np.diff(self.edges)

    def index(self, timestamp):
        # Inverse of the integer floor used to construct edges.
        return ((timestamp - self.start + 1) * self.bins - 1) // (self.end - self.start)

    def integrate(self, array, start, end, value):
        if end <= start:
            return
        left, right = self.index(start), self.index(end - 1)
        if left == right:
            array[left] += value * (end - start)
            return
        array[left] += value * (int(self.edges[left + 1]) - start)
        array[right] += value * (end - int(self.edges[right]))
        array[left + 1 : right] += value * self.widths[left + 1 : right]

    def maximum(self, array, start, end, value):
        """Raise every bin that [start, end) overlaps to at least `value`."""
        if end <= start:
            return
        window = array[self.index(start) : self.index(end - 1) + 1]
        np.maximum(window, value, out=window)


class Trace:
    """Steps in event time, with None terminating each observed segment."""

    def __init__(self):
        self.times, self.values = [], []

    def set(self, timestamp, value):
        if self.times and self.times[-1] == timestamp:
            self.times.pop()
            self.values.pop()
        previous = self.values[-1] if self.values else None
        if value != previous:
            self.times.append(timestamp)
            self.values.append(value)

    def segments(self):
        for start, end, value in zip(self.times, self.times[1:], self.values):
            if value is not None and end > start:
                yield start, end, value

    def durations(self):
        for start, end, value in self.segments():
            yield end - start, value


class Replay:
    def __init__(self, grid, definition, price_range, stale_ns, coverage=EMPTY):
        self.grid = grid
        # Detected outages end coverage at their start even when they are shorter than stale_ns.
        self.history = coverage
        self.outages = coverage.outages
        self.recoveries = coverage.recoveries
        self.alias = definition["alias"]
        self.pips, self.size_multiplier = self.units(
            definition["pips"], definition["size_multiplier"]
        )
        self.price_range = price_range
        self.visible_bounds = (
            (-np.inf, np.inf)
            if price_range is None
            else (
                np.nextafter(price_range[0], -np.inf),
                np.nextafter(price_range[1], np.inf),
            )
        )
        self.stale_ns = stale_ns
        # Complete heat needs a trusted book, and with only the top levels reconciled, a verified
        # level. Partial heat holds levels explicitly updated since continuity was interrupted or
        # lost and, while only the top levels are reconciled, carried levels not yet verified.
        # Keyed by (is_bid, price): time integrals of resting size and the largest size per bin.
        self.heat, self.partial_heat = {}, {}
        self.heat_max, self.partial_max = {}, {}
        self.market_intervals, self.depth_intervals, self.partial_intervals = [], [], []
        self.unverified_intervals = []
        self.market_start = self.heat_start = self.heat_mode = None
        self.level_starts = {}
        self.observed = set()
        self.continuity = BookContinuity()
        self.state = Trace()
        self.recoveries_seen = []
        self.bid, self.ask, self.last, self.cvd = (Trace() for _ in range(4))
        self.spread, self.crossed = Trace(), Trace()
        self.counts = Counter()
        self.resets = []
        self.bubbles = {}
        self.profile = Counter()
        self.volume = np.zeros((3, grid.bins), dtype=np.int64)
        self.open = self.high = self.low = self.close = None
        self.notional = 0.0
        self.started = False
        self.clear_book()

    @staticmethod
    def units(pips, multiplier):
        multiplier = 1.0 if multiplier is None else multiplier
        if (
            pips is None
            or not isfinite(pips)
            or pips <= 0
            or not isfinite(multiplier)
            or multiplier <= 0
        ):
            raise ValueError("invalid instrument price or size multiplier")
        return pips, multiplier

    def clear_book(self):
        self.lifecycle = self.last_event = self.last_price = None
        self.depth = {False: DepthSide(1), True: DepthSide(-1)}
        self.depth_ready = False
        self.depth_valid = True
        self.observed = set()
        self.continuity.lose()
        self.delta = 0

    @property
    def book_unverified(self):
        return not self.continuity.trusted

    def invalidate_book(self, timestamp):
        """Continuity is lost: discard the book; later updates are observed partial depth."""
        self.close_heat(timestamp)
        self.continuity.lose()
        self.depth_ready = False
        self.observed = set()
        self.depth = {False: DepthSide(1), True: DepthSide(-1)}
        if self.market_start is not None:
            self.update_quotes(timestamp)

    def interrupt_book(self, timestamp, reason):
        """Market data resumes after a silence: keep the carried book, pending reconciliation."""
        self.close_heat(timestamp)
        if self.continuity.interrupt(timestamp, reason):
            self.recoveries_seen.append(
                dict(
                    resume_ns=timestamp,
                    reason=reason,
                    reconciled_ns=None,
                    full_depth_ns=None,
                )
            )
        self.depth_ready = False
        self.observed = set()
        if self.market_start is not None:
            self.update_quotes(timestamp)

    def reconciled(self, timestamp, state):
        if self.recoveries_seen:
            recovery = self.recoveries_seen[-1]
            if recovery["reconciled_ns"] is None:
                recovery["reconciled_ns"] = timestamp
            if state != RECONCILED_TOP:
                recovery["full_depth_ns"] = timestamp
        if self.market_start is not None:
            self.update_quotes(timestamp)

    def visible(self, price):
        low, high = self.visible_bounds
        return low <= price * self.pips <= high

    def accrue_level(self, side, price, timestamp, quantity):
        start = self.level_starts.pop((side, price), None)
        if start is not None and timestamp > start:
            complete = self.heat_mode == "full" or (
                self.heat_mode == "top" and self.continuity.verified(side, price)
            )
            heat, peak = (
                (self.heat, self.heat_max)
                if complete
                else (self.partial_heat, self.partial_max)
            )
            key = side, price
            if key not in heat:
                heat[key] = np.zeros(self.grid.bins, dtype=np.float64)
                peak[key] = np.zeros(self.grid.bins, dtype=np.float64)
            self.grid.integrate(heat[key], start, timestamp, float(quantity))
            if quantity:
                self.grid.maximum(peak[key], start, timestamp, float(quantity))

    def open_heat(self, timestamp, mode):
        self.heat_start, self.heat_mode = timestamp, mode
        for side, book in self.depth.items():
            for key in book.sizes:
                price = key * book.sign
                if self.visible(price) and (
                    mode != "partial" or (side, price) in self.observed
                ):
                    self.level_starts[side, price] = timestamp

    def close_heat(self, timestamp):
        if self.heat_start is None:
            return
        for side, price in list(self.level_starts):
            book = self.depth[side]
            self.accrue_level(
                side, price, timestamp, book.sizes.get(book.sign * price, 0)
            )
        if timestamp > self.heat_start:
            interval = self.heat_start, timestamp
            (
                self.partial_intervals
                if self.heat_mode == "partial"
                else self.depth_intervals
            ).append(interval)
            if self.heat_mode == "top":
                self.unverified_intervals.append(interval)
        self.heat_start = self.heat_mode = None

    def sync_heat(self, timestamp):
        """Accrue full heat for a trusted, paired book and partial heat otherwise."""
        if self.market_start is None or not self.depth_valid:
            self.close_heat(timestamp)
            self.state.set(timestamp, None if self.market_start is None else PARTIAL)
            return
        mode = "partial"
        if self.depth_ready and not self.book_unverified:
            mode = "full" if self.continuity.full else "top"
        # A trusted book that has not yet shown both sides is still awaiting evidence.
        self.state.set(
            timestamp,
            self.continuity.state
            if mode != "partial" or self.book_unverified
            else PENDING,
        )
        if self.heat_start is not None and self.heat_mode != mode:
            self.close_heat(timestamp)
        if self.heat_start is None:
            self.open_heat(timestamp, mode)

    def update_quotes(self, timestamp):
        bid_book, ask_book = self.depth[True], self.depth[False]
        bid = -bid_book.prices[0] if bid_book.prices else None
        ask = ask_book.prices[0] if ask_book.prices else None
        paired = (
            not self.book_unverified
            and self.depth_valid
            and bid is not None
            and ask is not None
            and self.continuity.verified(True, bid)
            and self.continuity.verified(False, ask)
        )
        self.depth_ready |= paired
        self.sync_heat(timestamp)
        crossed = paired and bid > ask
        self.crossed.set(timestamp, True if crossed else None)
        quote_valid = self.depth_ready and self.depth_valid and not crossed
        self.bid.set(timestamp, bid if quote_valid else None)
        self.ask.set(timestamp, ask if quote_valid else None)
        self.spread.set(timestamp, ask - bid if paired and not crossed else None)

    def open_market(self, timestamp):
        self.market_start = timestamp
        self.update_quotes(timestamp)
        self.last.set(timestamp, self.last_price)
        self.cvd.set(timestamp, self.delta)

    def close_market(self, timestamp):
        if self.market_start is None:
            return
        self.close_heat(timestamp)
        for trace in (
            self.bid,
            self.ask,
            self.last,
            self.cvd,
            self.spread,
            self.crossed,
            self.state,
        ):
            trace.set(timestamp, None)
        if timestamp > self.market_start:
            self.market_intervals.append((self.market_start, timestamp))
        self.market_start = None

    def first_outage(self, after, before):
        """Start of the first detected outage overlapping (after, before), clipped to `after`."""
        for start, end in self.outages:
            if start >= before:
                return None
            if end > after:
                return max(start, after)
        return None

    def advance(self, timestamp):
        if not self.started:
            self.started = True
            if (
                self.last_event is not None
                and self.last_event + self.stale_ns > self.grid.start
                and self.first_outage(self.last_event, self.grid.start + 1) is None
                and self.history.withheld_from(self.last_event) is None
                and self.history.withheld_from(self.grid.start) is None
            ):
                self.open_market(self.grid.start)
        if self.market_start is not None:
            cutoff = self.last_event + self.stale_ns
            stops = (
                self.first_outage(self.last_event, timestamp),
                self.history.withheld_after(self.last_event, timestamp),
            )
            stop = min((time for time in stops if time is not None), default=cutoff)
            if stop < cutoff:
                self.close_market(max(stop, self.market_start))
            elif timestamp > cutoff:
                self.close_market(cutoff)

    def depth_update(self, timestamp, in_window, side, price, quantity):
        if (
            side is None
            or price is None
            or not isfinite(price)
            or price != round(price)
            or quantity is None
            or quantity < 0
        ):
            self.counts[
                "invalid_depth_updates"
                if in_window
                else "invalid_depth_updates_before_window"
            ] += 1
            self.close_heat(timestamp)
            self.continuity.lose()
            self.depth_valid = False
        elif self.depth_valid:
            book = self.depth[side]
            previous = book.sizes.get(price * book.sign, 0)
            if self.heat_start is not None and (
                self.price_range is None or self.visible(price)
            ):
                # The time before this update keeps the level's earlier verification.
                self.accrue_level(side, price, timestamp, previous)
            self.continuity.depth(side, price, quantity)
            self.observed.add((side, price))
            if (
                self.heat_start is not None
                and quantity
                and (self.price_range is None or self.visible(price))
            ):
                self.level_starts[side, price] = timestamp
            book.set(price, quantity)
        if in_window:
            self.update_quotes(timestamp)
        elif (
            not self.book_unverified
            and self.depth_valid
            and self.depth[False].prices
            and self.depth[True].prices
        ):
            self.depth_ready = True

    def trade(self, timestamp, in_window, price, quantity, buy, otc):
        if (
            quantity is None
            or quantity < 0
            or (quantity and (price is None or not isfinite(price)))
        ):
            if in_window:
                self.counts["invalid_trades"] += 1
            return
        if not quantity or otc:
            if in_window:
                self.counts[
                    "zero_size_trade_rows" if not quantity else "otc_trades"
                ] += 1
            return
        self.last_price = price
        if not in_window:
            return
        self.last.set(timestamp, price)
        side = 2 if buy is None else int(buy)
        self.delta += (-1, 1, 0)[side] * quantity
        self.cvd.set(timestamp, self.delta)
        column = self.grid.index(timestamp)
        self.volume[side, column] += quantity
        self.counts["trades"] += 1
        if self.open is None:
            self.open = self.high = self.low = price
        self.close = price
        self.high, self.low = max(self.high, price), min(self.low, price)
        self.notional += price * quantity
        if self.visible(price):
            key = column, price, side
            previous, offset = self.bubbles.get(key, (0, 0))
            self.bubbles[key] = (
                previous + quantity,
                offset + (timestamp - self.grid.start) * quantity,
            )
            self.profile[price] += quantity
            self.counts["visible_trades"] += 1

    def mbo(self, timestamp, in_window, tag, order_id, side, price, quantity):
        if (
            not order_id
            or (tag == 11 and side is None)
            or (
                tag != 13
                and (
                    quantity is None
                    or quantity <= 0
                    or price is None
                    or not isfinite(price)
                )
            )
        ):
            if in_window:
                self.counts["invalid_mbo_updates"] += 1
            self.continuity.fault()
        elif not self.continuity.mbo(tag, order_id, side, price, quantity):
            # An unknown order or a repeated send proves that an MBO event was missed. MBP levels
            # stay usable, but no later interruption can be reconciled.
            self.counts["mbo_continuity_faults"] += 1

    def event(
        self,
        sequence,
        timestamp,
        tag,
        _alias,
        pips,
        multiplier,
        side,
        price,
        quantity,
        order_id,
        buy,
        otc,
        message,
        interval,
        time_unit,
        end_of_day,
        immediate,
        mode=None,
    ):
        in_window = timestamp >= self.grid.start
        if in_window:
            self.advance(timestamp)
        withheld = self.history.withheld_from(timestamp)
        if withheld is not None:
            # Another capture supplies this time. Keep this capture's own book current for the
            # handoff, without observing anything.
            if in_window:
                self.close_market(max(withheld, self.market_start or withheld))
            in_window = False
        if tag in (0, 14):
            self.close_market(timestamp)
            self.clear_book()
            if tag == 0:
                if self.units(pips, multiplier) != (self.pips, self.size_multiplier):
                    raise ValueError(
                        "instrument price or size multiplier changed across definitions"
                    )
                self.lifecycle = sequence
                self.continuity.opening()
            if in_window:
                self.counts["definitions" if tag == 0 else "removals"] += 1
            return
        if self.lifecycle is None:
            if in_window:
                self.counts["events_without_definition"] += 1
            return
        if tag == 7 and message == "RESET_DEPTH":
            if in_window:
                self.resets.append(
                    dict(
                        timestamp_ns=timestamp,
                        immediate=bool(immediate),
                        interval=interval,
                        time_unit=time_unit,
                        end_of_day=bool(end_of_day),
                    )
                )
            if immediate_depth_reset(message, immediate):
                self.invalidate_book(timestamp)
            return
        if tag not in MARKET_TAGS:
            return
        if tag == 6:
            # Market-mode announcements repeat during reconnect attempts and carry no book state.
            if in_window:
                self.counts["market_mode_events"] += 1
            if mode == 2:
                self.invalidate_book(timestamp)
            return
        if (
            self.last_event is not None
            and timestamp > self.last_event
            and (
                timestamp in self.recoveries
                or timestamp > self.last_event + self.stale_ns
                or (
                    # Gaps inside the other capture's time are not classified for this one,
                    # so the book must reconcile again after the handoff.
                    withheld is None
                    and self.history.withheld_from(self.last_event) is not None
                )
                or self.first_outage(self.last_event, timestamp) is not None
            )
        ):
            reason = (
                OUTAGE
                if timestamp in self.recoveries
                or self.first_outage(self.last_event, timestamp) is not None
                else self.history.silence(self.last_event, timestamp, self.stale_ns)
                or STALE
            )
            self.interrupt_book(timestamp, reason)
        state = self.continuity.advance(timestamp)
        if state is not None:
            self.reconciled(timestamp, state)
        if in_window:
            self.counts["market_events"] += 1
            if self.market_start is None:
                self.open_market(timestamp)
        self.last_event = timestamp
        if tag == 2:
            if in_window:
                state = self.continuity.state if self.depth_valid else PARTIAL
                self.counts["depth_updates"] += 1
                self.counts[f"{state}_depth_updates"] += 1
                self.counts["unverified_depth_updates"] += int(
                    self.book_unverified or not self.depth_valid
                )
            self.depth_update(timestamp, in_window, side, price, quantity)
        elif tag in (11, 12, 13):
            self.mbo(timestamp, in_window, tag, order_id, side, price, quantity)
        elif tag == 1:
            self.trade(timestamp, in_window, price, quantity, buy, otc)

    def finish(self, end):
        if end >= self.grid.start:
            self.advance(end)
            self.close_market(end)

    def coverage(self, intervals):
        result = np.zeros(self.grid.bins, dtype=np.int64)
        for start, end in intervals:
            self.grid.integrate(result, start, end, 1)
        return result

    def state_ns(self, closures=()):
        """Book-state time, excluding scheduled closures so it partitions observed open time."""
        totals = dict.fromkeys(STATES, 0)
        closures = merge(closures)
        for start, end, state in self.state.segments():
            totals[state] += end - start - total(intersect([(start, end)], closures))
        return totals

    def price_ticks(self, padding):
        if self.price_range is not None:
            # Include tick cells whose centers are within the requested range.
            lower = ceil(np.nextafter(self.price_range[0] / self.pips, -np.inf))
            upper = floor(np.nextafter(self.price_range[1] / self.pips, np.inf))
            if upper < lower:
                raise ValueError("price range contains no depth tick")
        else:
            prices = [
                value
                for trace in (self.bid, self.ask, self.last)
                for value in trace.values
                if value is not None
            ]
            if not prices and self.heat:
                prices = [float(np.median([price for _, price in self.heat]))]
            lower = floor(min(prices, default=0)) - padding
            upper = ceil(max(prices, default=0)) + padding
        if (upper - lower + 1) * self.grid.bins > 20_000_000:
            raise ValueError(
                "heatmap is too large; narrow --price-range or reduce --time-bins"
            )
        return np.arange(lower, upper + 1)

    def layer(self, heat, prices, bid, observed, peak=False):
        """One side's time-weighted mean (or per-bin maximum) size in display units; NaN unobserved."""
        lower, upper = prices[0], prices[-1]
        pixels = np.zeros((len(prices), self.grid.bins))
        for (side, price), values in heat.items():
            if side == bid and lower <= price <= upper:
                pixels[int(price - lower)] = values
        if peak:
            pixels /= self.size_multiplier
        else:
            np.divide(
                pixels, observed * self.size_multiplier, where=observed > 0, out=pixels
            )
        pixels[:, observed == 0] = np.nan
        return pixels

    def layers(self, covered, padding, partial):
        """Exact per-tick matrices by evidence, side and time reduction."""
        prices = self.price_ticks(padding)
        result = {}
        for kind, heat, peak, observed in (
            ("complete", self.heat, self.heat_max, covered),
            ("partial", self.partial_heat, self.partial_max, partial),
        ):
            result[kind] = {
                f"{name}_{reduce}": self.layer(
                    source, prices, bid, observed, reduce == "max"
                )
                for name, bid in (("bid", True), ("ask", False))
                for reduce, source in (("mean", heat), ("max", peak))
            }
        return prices, result

    def heatmap(self, covered, padding, partial=None):
        prices = self.price_ticks(padding)
        result = [prices]
        for heat, observed in ((self.heat, covered), (self.partial_heat, partial)):
            if observed is not None:
                result.append(
                    self.layer(heat, prices, True, observed)
                    + self.layer(heat, prices, False, observed)
                )
        return tuple(result)
