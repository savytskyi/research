"""Listed futures marks and holding returns evaluated at a research cutoff."""

from datetime import datetime
import math
from math import isfinite

from .futures_roll import (
    VerifiedRollSchedule,
    next_contract,
    non_positive_mark,
    ratio_return,
    roll_schedule,
    series,
)
from backend.markets.pricing.clprices import ROLL_DAYS
from backend.markets.pricing.clprices_ibkr import LISTED_ROLL_VERSION, sessions

from backend.markets.pricing import bar_editions
from backend.markets.pricing.contract_editions import ContractHistory


class DatedPrices:
    def __init__(self, prices, held, versions, identities=None, *, market=None):
        self.prices = prices
        self.sessions = prices.sessions
        self.index = prices.index
        self.held = held
        self.market = market
        self.versions = versions
        self.identities = identities
        self._schedules = {}

    @classmethod
    def from_editions(cls, versions, identities, *, market, day=None):
        day = day or str(datetime.now(bar_editions.NY).date())
        cutoff = bar_editions.day_cutoff(day)
        dates = [
            session
            for (_, session), rows in versions.items()
            if session <= day and rows[0][0] < cutoff
        ]
        days = sessions(min(dates), max(dates)) if dates else []
        history = ContractHistory(identities)
        contracts = history.at(cutoff)
        selection = VerifiedRollSchedule(contracts, market)
        held = [selection.contract_at(session) for session in days]
        rolls = [False] + [
            a is not None and b is not None and a != b and selection.adjacent(a, b)
            for a, b in zip(held, held[1:])
        ]
        prices = series(
            days,
            [None] * len(days),
            [None] * len(days),
            rolls[: len(days)],
            basis=["ibkr_trades"] * len(days),
        )
        prices.lineage = dict(
            contracts=contracts,
            held_contracts=held,
            roll_sessions=ROLL_DAYS,
            roll_method_version=LISTED_ROLL_VERSION,
        )
        result = cls(prices, held, versions, history, market=market)
        result._schedules[id(contracts)] = selection
        return result

    def selection_at(self, cutoff):
        catalog = self.identities.at(cutoff)
        key = id(catalog)
        if key not in self._schedules:
            self._schedules[key] = VerifiedRollSchedule(catalog, self.market)
        return self._schedules[key]

    def contract_at(self, i, cutoff):
        if self.market is not None:
            return self.selection_at(cutoff).contract_at(self.sessions[i])
        if self.identities is None:
            return self.held[i]
        # Retain the selector for saved inputs captured before delivery verification.
        catalog = self.identities.at(cutoff)
        key = id(catalog)
        if key not in self._schedules:
            first = min((c["expiration_date"] for c in catalog), default=None)
            self._schedules[key] = (first, roll_schedule(catalog))
        first, schedule = self._schedules[key]
        day = self.sessions[i]
        return next_contract(schedule, day) if first and day >= first else None

    def first_after(self, day):
        return self.prices.first_after(day)

    def close(self, contract, day, cutoff):
        edition = bar_editions.known(
            self.versions.get((contract, day), ()), cutoff, inclusive=False
        )
        return edition[-1] if edition else None

    def mark(self, i, cutoff):
        return self.close(self.contract_at(i, cutoff), self.sessions[i], cutoff)

    def returns(self, entry, stop, cutoff):
        returns = []
        selection = self.selection_at(cutoff) if self.market is not None else None
        contract = self.contract_at(entry, cutoff)
        for i in range(entry + 1, stop + 1):
            incoming = self.contract_at(i, cutoff)
            day = self.sessions[i]
            eligible = selection is None or (
                selection.adjacent(contract, incoming)
                and (
                    contract == incoming
                    or usable_close(self.close(incoming, day, cutoff))
                )
            )
            returns.append(
                ratio_return(
                    self.close(contract, self.sessions[i - 1], cutoff),
                    self.close(contract, day, cutoff),
                )
                if eligible
                else None
            )
            contract = incoming
        return returns

    def window(self, entry, stop, cutoff):
        marks = [self.mark(i, cutoff) for i in range(entry, stop + 1)]
        if not all(map(usable_close, marks)):
            return None
        returns = self.returns(entry, stop, cutoff)
        if all(value is not None for value in returns):
            return returns
        return None

    def through(self, day):
        cutoff = bar_editions.day_cutoff(day)
        marks = {
            key: known
            for key, editions in self.versions.items()
            if key[1] <= day and (known := [row for row in editions if row[0] < cutoff])
        }
        identities = None
        if self.identities is not None:
            identities = {
                cid: known
                for cid, editions in self.identities.versions.items()
                if (known := [row for row in editions if row[0] < cutoff])
            }
            if self.market is not None:
                return self.from_editions(
                    marks, identities, market=self.market, day=day
                )
            marks = {key: rows for key, rows in marks.items() if key[0] in identities}
        stop = self.prices.last_on_or_before(day)
        size = stop + 1 if stop is not None else 0
        schedule = series(
            self.sessions[:size],
            [None] * size,
            [None] * size,
            self.prices.roll[:size],
            basis=self.prices.basis[:size],
        )
        if hasattr(self.prices, "lineage"):
            schedule.lineage = {
                k: v
                for k, v in self.prices.lineage.items()
                if k not in ("roll_marks", "held_contracts")
            }
            schedule.lineage["held_contracts"] = self.held[:size]
        history = ContractHistory(identities) if identities is not None else None
        return DatedPrices(schedule, self.held[:size], marks, history)

    def settlement(self, day, cutoff, held, previous, *, index=None):
        """Freeze both sides of a roll before the exclusive decision cutoff."""
        if self.market is not None:
            selection = self.selection_at(cutoff)
            incoming = selection.contract_at(day)
            adjacent = selection.adjacent(held, incoming)
        else:
            incoming = self.contract_at(index, cutoff)
            adjacent = True
        mark = self.close(incoming, day, cutoff)
        outgoing = self.close(held, day, cutoff) if held is not None else None
        eligible = adjacent and (self.market is None or usable_close(mark))
        change = ratio_return(previous, outgoing) if eligible else None
        roll = (
            adjacent and held is not None and incoming is not None and held != incoming
        )
        return incoming, mark, outgoing, change, roll

    def as_traded(self, end):
        """Freeze each settlement at its session cutoff for chronological simulations."""
        stop = self.prices.last_on_or_before(end)
        size = stop + 1 if stop is not None else 0
        days = self.sessions[:size]
        marks, returns, rolls = [], [], []
        non_positive = []
        held = None
        for i, day in enumerate(days):
            cutoff = bar_editions.day_cutoff(day)
            previous = marks[-1] if i else None
            incoming, mark, outgoing, change, roll = self.settlement(
                day, cutoff, held, previous, index=i
            )
            returns.append(change)
            marks.append(mark)
            non_positive.append(non_positive_mark(previous, outgoing, mark))
            rolls.append(roll)
            held = incoming
        result = series(days, marks, returns, rolls, basis=self.prices.basis[:size])
        result.non_positive = non_positive
        return result


def usable_close(mark):
    return mark is not None and isfinite(mark) and mark > 0


def outcome(prices, entry, horizon, end):
    stop = entry + horizon
    if stop >= len(prices.sessions) or prices.sessions[stop] > end:
        return None
    if isinstance(prices, DatedPrices):
        returns = prices.window(entry, stop, bar_editions.day_cutoff(end))
        return 100 * math.expm1(math.fsum(returns)) if returns is not None else None
    if prices.price[entry] > 0 and prices.price[stop] > 0:
        value = prices.forward(entry, horizon)
        if value is not None:
            return 100 * math.expm1(value[0])
    return None
