"""Evidence-based book continuity shared by every replay consumer.

A replayed book is complete only when it descends from an opening subscription snapshot
through events that were all recorded. A silence beyond the staleness limit breaks that chain:
a connection outage can lose events, and a scheduled closure can purge orders without a
recorded change. A feed can keep its book through a stall and, when data resumes, records the
changes against that book (the reconnect diff), so the carried book is not discarded. It is
withheld until two independently maintained books agree again:

- MBP levels carry absolute sizes, so every recorded MBP update overwrites a level outright.
- MBO orders carry relative changes, so their per-level sums are only correct when no send,
  cancel or replace was missed.

After the first timestamp of the resume, at each timestamp boundary with both sides present
and uncrossed, the books are compared:

- When every MBP level on both sides equals the MBO level sums, full depth is reconciled.
- When only the top ``levels`` levels agree, the book near the market is reconciled. Each
  level is then verified individually: the agreeing top levels, and any level that a recorded
  MBP update has since set. Other carried levels stay unverified until an update sets them or
  full depth reconciles.

MBO and MBP integrity are separate. An MBO operation on an unknown order, a send for a live
order or an invalid MBO field invalidates only the MBO book: no later interruption can be
reconciled until a new opening snapshot, but MBP levels and recorded MBP updates remain usable.
An invalid MBP update, an immediate reset request or a canonical cut loses the book.

States:

- ``opening``: continuous since an opening snapshot.
- ``reconciled_full``: carried across an interruption; every level revalidated since.
- ``reconciled_top``: carried across an interruption; the top levels revalidated since, and
  further levels only as `verified` reports.
- ``pending``: carried across an interruption and not yet revalidated.
- ``partial``: continuity lost. Only explicitly updated levels are known.

Time without market data is unknown depth regardless of state, and consumers keep it blank.
"""

from bisect import bisect_left, insort

OPENING, RECONCILED_FULL, RECONCILED_TOP = (
    "opening",
    "reconciled_full",
    "reconciled_top",
)
PENDING, PARTIAL = "pending", "partial"
STATES = (OPENING, RECONCILED_FULL, RECONCILED_TOP, PENDING, PARTIAL)
FULL = frozenset((OPENING, RECONCILED_FULL))
RECONCILED = frozenset((RECONCILED_FULL, RECONCILED_TOP))
TRUSTED = FULL | RECONCILED
CARRIED = TRUSTED | {PENDING}
# Why the book was interrupted, from the coverage classification of the silence.
OUTAGE, CLOSURE, QUIET, STALE = (
    "outage",
    "scheduled_closure",
    "quiet_market",
    "inferred_stale",
)


class Levels:
    """Sizes by price with ordered keys; `sign` orders asks ascending and bids descending."""

    __slots__ = ("keys", "sign", "sizes")

    def __init__(self, sign):
        self.sign = sign
        self.keys = []
        self.sizes = {}

    def set(self, price, quantity):
        key = self.sign * price
        old = self.sizes.get(key, 0)
        if quantity:
            self.sizes[key] = quantity
            if not old:
                insort(self.keys, key)
        elif old:
            del self.sizes[key]
            self.keys.pop(bisect_left(self.keys, key))

    def add(self, price, delta):
        self.set(price, self.sizes.get(self.sign * price, 0) + delta)

    def top(self, count):
        return [(key, self.sizes[key]) for key in self.keys[:count]]

    def best(self):
        return self.keys[0] * self.sign if self.keys else None


class BookContinuity:
    """Shadow MBP and MBO books for one instrument and the evidence state of their continuity."""

    def __init__(self, levels=10, *, opening=False):
        if levels <= 0:
            raise ValueError("validation levels must be positive")
        self.levels = levels
        self.interruptions = self.faults = 0
        self.reconciliations = {RECONCILED_TOP: 0, RECONCILED_FULL: 0}
        self.reasons = {}
        self.last_timestamp = None
        self.reset(OPENING if opening else PARTIAL)

    def reset(self, state):
        self.state = state
        # Indexed by is_bid: asks ascend, bids descend.
        self.mbp_levels = (Levels(1), Levels(-1))
        self.mbo_levels = (Levels(1), Levels(-1))
        self.orders = {}
        self.mbo_valid = True
        self.pending_since = None
        # (is_bid, price) set by an MBP update since the interruption, or verified at reconciliation.
        self.checked = set()

    @property
    def trusted(self):
        """The book near the market is complete."""
        return self.state in TRUSTED

    @property
    def full(self):
        """Every level is complete."""
        return self.state in FULL

    @property
    def carried(self):
        return self.state in CARRIED

    def verified(self, bid, price):
        """True when this level's size is known to be complete."""
        return self.state in FULL or (
            self.state == RECONCILED_TOP and (bool(bid), price) in self.checked
        )

    def opening(self):
        """A new instrument definition: its snapshot follows."""
        self.reset(OPENING)

    def lose(self):
        """Continuity is gone, for example after a reset request, a canonical cut or invalid MBP."""
        self.reset(PARTIAL)

    def interrupt(self, timestamp, reason=STALE):
        """Market data stops, or resumes at `timestamp`, around a silence classified as `reason`.

        Calling it again for the same interruption moves the validation point to the resume.
        Returns True for a new interruption of a carried book.
        """
        if self.state == PENDING:
            self.pending_since = max(self.pending_since, timestamp)
            return False
        if self.state not in CARRIED:
            return False
        self.state = PENDING
        self.pending_since = timestamp
        self.checked = set()
        self.interruptions += 1
        self.reasons[reason] = self.reasons.get(reason, 0) + 1
        return True

    def advance(self, timestamp):
        """Call before each market event. Returns the new state when this boundary reconciles."""
        previous, self.last_timestamp = self.last_timestamp, timestamp
        if (
            self.state not in (PENDING, RECONCILED_TOP)
            or previous is None
            or timestamp == previous
            or (self.state == PENDING and previous < self.pending_since)
            or not self.comparable()
        ):
            return None
        if self.state == RECONCILED_TOP:
            if not self.agrees_fully():
                return None
            state = RECONCILED_FULL
        elif self.agrees_fully():
            state = RECONCILED_FULL
        elif self.agrees_top():
            state = RECONCILED_TOP
            for bid in (False, True):
                levels = self.mbp_levels[bid]
                self.checked.update(
                    (bid, key * levels.sign) for key, _ in levels.top(self.levels)
                )
        else:
            return None
        self.state = state
        self.pending_since = None
        if state == RECONCILED_FULL:
            self.checked = set()
        self.reconciliations[state] += 1
        return state

    def depth(self, bid, price, quantity):
        self.mbp_levels[bool(bid)].set(price, quantity)
        if self.state in (PENDING, RECONCILED_TOP):
            self.checked.add((bool(bid), price))

    def mbo(self, tag, order_id, bid, price, quantity):
        """Apply one valid MBO event. Returns False when it proves a missed MBO event."""
        if not self.mbo_valid:
            return True
        previous = self.orders.get(order_id)
        if (previous is not None) == (tag == 11) and self.state in CARRIED:
            # A send for a live order or a change to an unknown one.
            return self.fault()
        if previous is None:
            if tag == 11:
                self.orders[order_id] = (bool(bid), price, quantity)
                self.mbo_levels[bool(bid)].add(price, quantity)
            # Without a snapshot, orders that predate the replay are expected to be unknown.
            return True
        side, old_price, old_quantity = previous
        self.mbo_levels[side].add(old_price, -old_quantity)
        if tag == 11:
            self.orders[order_id] = (bool(bid), price, quantity)
            self.mbo_levels[bool(bid)].add(price, quantity)
        elif tag == 13:
            del self.orders[order_id]
        else:
            self.orders[order_id] = (side, price, quantity)
            self.mbo_levels[side].add(price, quantity)
        return True

    def fault(self):
        """The MBO book is unreliable. MBP levels and their trust are unaffected."""
        if self.mbo_valid and self.state in CARRIED:
            self.faults += 1
        self.mbo_valid = False
        self.orders = {}
        self.mbo_levels = (Levels(1), Levels(-1))
        return False

    def comparable(self):
        ask, bid = self.mbp_levels
        return (
            self.mbo_valid
            and bool(self.orders)
            and bool(ask.keys)
            and bool(bid.keys)
            and bid.best() < ask.best()
        )

    def agrees_top(self):
        return all(
            self.mbp_levels[side].top(self.levels)
            == self.mbo_levels[side].top(self.levels)
            for side in (False, True)
        )

    def agrees_fully(self):
        return all(
            self.mbp_levels[side].sizes == self.mbo_levels[side].sizes
            for side in (False, True)
        )
