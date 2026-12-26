"""Listed futures roll decisions and research return calculations."""

import math

from backend.analytics.positioning_research.data import Prices
from backend.markets.pricing.clprices import ROLL_DAYS
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION
from backend.markets.pricing.cme_calendar import roll_session
from backend.markets.pricing.front_month import GRAIN_MONTHS, MONTHLY, previous_delivery

# The nearby CL, MCL, NG, GC and SI deliveries are consecutive even where
# the exchange lists only selected months further out on the curve.
DELIVERY_MONTHS = {
    **dict.fromkeys(("CL", "MCL", "NG", "GC", "SI"), MONTHLY),
    **GRAIN_MONTHS,
}


def series(days, levels, changes, rolls=None, *, basis=None):
    n = len(days)
    return Prices(
        days,
        changes,
        changes,
        levels,
        rolls if rolls is not None else [False] * n,
        [None] * n,
        basis if basis is not None else [None] * n,
    )


def ratio_return(before, after):
    return (
        math.log(after / before)
        if before is not None
        and after is not None
        and math.isfinite(before)
        and math.isfinite(after)
        and before > 0
        and after > 0
        else None
    )


def non_positive_mark(*marks):
    return any(mark is not None and math.isfinite(mark) and mark <= 0 for mark in marks)


def next_contract(schedule, day):
    return next((cid for cid, roll in schedule if day < roll), None)


def roll_schedule(contracts):
    return [
        (c["con_id"], roll_session(c["expiration_date"], ROLL_DAYS)) for c in contracts
    ]


class VerifiedRollSchedule:
    def __init__(self, contracts, market):
        self.listed = DELIVERY_MONTHS.get(market, ())
        self.months = {
            c["con_id"]: c["delivery_month"]
            for c in contracts
            if int(c["delivery_month"][5:7]) in self.listed
        }
        self.schedule = roll_schedule(
            c for c in contracts if c["con_id"] in self.months
        )
        self.deliveries = set(self.months.values())

    def contract_at(self, day):
        candidate = next_contract(self.schedule, day)
        if candidate is not None:
            # All earlier known deliveries are past their roll. Require the
            # immediately preceding listed delivery to be among those witnesses.
            predecessor = previous_delivery(self.months[candidate], self.listed)
            if predecessor in self.deliveries:
                return candidate
        return None

    def adjacent(self, outgoing, incoming):
        before, after = self.months.get(outgoing), self.months.get(incoming)
        return bool(
            before
            and after
            and (before == after or before == previous_delivery(after, self.listed))
        )


def futures_series(contracts, bars, days, end):
    """Hold the nearest listed delivery until the close five sessions before last trade.

    Choose by dated identities, independently of whether that day's bar is present.
    At a switch the incoming contract's close establishes the new exposure. The
    return to that close still belongs to the outgoing contract.
    """
    levels, changes, rolls, identities, roll_marks = [], [], [], [], []
    non_positive = []
    held, previous_day = None, None
    schedule = roll_schedule(contracts)
    for day in days:
        if day > end:
            break
        next_held = next_contract(schedule, day)
        level = bars.get((next_held, day))
        previous_mark, held_mark = bars.get((held, previous_day)), bars.get((held, day))
        rolled = held is not None and next_held is not None and held != next_held
        levels.append(level)
        changes.append(ratio_return(previous_mark, held_mark))
        non_positive.append(non_positive_mark(previous_mark, held_mark, level))
        rolls.append(rolled)
        identities.append(next_held)
        if rolled:
            roll_marks.append(
                dict(
                    day=day,
                    outgoing_contract=held,
                    outgoing_close=held_mark,
                    previous_close=previous_mark,
                    incoming_contract=next_held,
                    incoming_close=level,
                )
            )
        held, previous_day = next_held, day
    result = series(
        days[: len(levels)], levels, changes, rolls, basis=["ibkr_trades"] * len(levels)
    )
    result.non_positive = non_positive
    result.lineage = dict(
        contracts=contracts,
        held_contracts=identities,
        roll_marks=roll_marks,
        roll_sessions=ROLL_DAYS,
        roll_method_version=LISTED_ROLL_VERSION,
    )
    return result
