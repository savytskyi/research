"""One position at a time over raw contract prices, decided at bar opens.

A decision at the open of bar i uses only values computed by that instant and fills
at that open. Protective stops and targets rest from the entry fill onward, so they
can fill inside the entry bar. Nothing here reads a signal or a database.
"""

from collections import Counter
from dataclasses import dataclass, field
import math

import numpy as np

from backend.analytics.events.reactions.study import StudyError

from ..signals.model import NEVER
from .execution import to_tick

MAX_TRADES = 20_000


@dataclass
class Plan:
    """Decisions per bar of ``path``. Distances are price differences, NaN when unknown."""

    enter_long: np.ndarray
    enter_short: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    latest_exit: np.ndarray  # first bar whose open ends the holding period of an entry
    average_range: np.ndarray | None = None


@dataclass
class Settings:
    capital: float
    sizing: dict
    terms: object
    stop: dict | None = None
    target: dict | None = None
    max_exposure: float = 100.0
    max_units: float | None = None
    per_unit: float = 0.0
    bps: float = 0.0
    roll: str = "roll"
    max_gap: int = NEVER
    whole_lots: bool = True
    funding: object | None = None  # settlements of a perpetual future


@dataclass
class Simulation:
    equity: np.ndarray  # marked at each bar close
    exposure: np.ndarray  # signed position value at each bar close
    trades: list = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    traded: float = 0.0
    depleted: bool = False
    breached: int = 0  # bars whose worst price would have used up the equity


@dataclass
class _Position:
    sign: int
    units: float
    entry: int  # bar index
    price: float  # fill of the leg now held
    trigger: float
    contract: str
    stop: float | None
    target: float | None
    due: int
    value: float
    gross: float = 0.0
    slippage: float = 0.0
    commission: float = 0.0
    funding: float = 0.0  # paid, negative when received
    funded: int = 0  # settlements up to this instant are charged
    unobserved: int = 0
    rolls: list = field(default_factory=list)
    initial: tuple = ()


class Simulator:
    """``fill`` prices an order. ``refine`` orders two touches inside one bar, or returns None."""

    def __init__(self, path, plan, settings, fill, refine=lambda *_: None):
        self.path, self.plan, self.settings = path, plan, settings
        self.fill, self.refine = fill, refine
        self.start, self.end = path.start.tolist(), path.end.tolist()
        self.open, self.high = path.open.tolist(), path.high.tolist()
        self.low, self.close = path.low.tolist(), path.close.tolist()
        self.contract = path.contract.tolist()
        gap = np.zeros(len(path), np.int64)
        if len(path) > 1:
            gap[1:] = np.maximum(path.missing(path.end[:-1], path.start[1:]), 0)
        self.gap = gap.tolist()
        rolls = path.roll_open
        self.roll_open = rolls.tolist() if rolls is not None else [math.nan] * len(path)
        self.cash = float(settings.capital)
        self.position = None
        self.result = None

    def run(self, first, last):
        """Trade bars [first, last). Earlier bars only supply the sizing reference."""
        count = len(self.path)
        plan = self.plan
        out = self.result = Simulation(np.full(count, self.cash), np.zeros(count))
        wanted = np.flatnonzero(plan.enter_long | plan.enter_short)
        i = first
        while i < last:
            if self.position is None:
                following = np.searchsorted(wanted, i)
                upcoming = int(wanted[following]) if following < len(wanted) else last
                if upcoming > i:
                    upcoming = min(upcoming, last)
                    out.equity[i:upcoming] = self.cash
                    i = upcoming
                    continue
            else:
                self._open(i)
            if self.position is None:
                self._enter(i)
            if self.position is not None:
                self._protect(i)
            held = self.position
            if held is not None:
                worst = self.low[i] if held.sign > 0 else self.high[i]
                out.breached += self.cash + self._unrealized(worst) <= 0
                if i == last - 1:
                    self._fund(self.end[i], self.close[i])
                equity = self.cash + self._unrealized(self.close[i])
                if i == last - 1 or equity <= 0:
                    out.depleted = equity <= 0
                    reason = "depleted" if out.depleted else "end_of_range"
                    self._exit(i, self.close[i], "market", reason, self.end[i])
            held = self.position
            out.equity[i] = self.cash + (self._unrealized(self.close[i]) if held else 0)
            if held:
                out.exposure[i] = held.sign * held.units * self.close[i] * self.settings.terms.point_value  # fmt: skip
            if out.depleted or self.cash <= 0 and held is None:
                out.depleted = True
                out.equity[i:] = self.cash
                break
            i += 1
        return out

    def _unrealized(self, price):
        held = self.position
        return held.sign * held.units * self.settings.terms.point_value * (price - held.price)  # fmt: skip

    def _order(self, i, kind, side, units, price, at):
        terms = self.settings.terms
        value = self.fill(kind, side, units, price, at, i)
        if value is None:
            return None
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise StudyError("The execution model returned an invalid price")
        notional = abs(value) * units * terms.point_value
        self.result.traded += notional
        commission = units * self.settings.per_unit + notional * self.settings.bps / 10_000  # fmt: skip
        return float(value), commission

    def _open(self, i):
        """Everything that happens to an open position before trading resumes at bar i."""
        held = self.position
        leaving = self.open[i]
        if self.gap[i] > self.settings.max_gap:
            return self._exit_before(i, "data_gap")
        rolled = self.contract[i] != self.contract[i - 1]
        if rolled:
            leaving = self.roll_open[i]
            if math.isnan(leaving):
                # No quote joins the contracts. The last bar of the old one is the last chance.
                return self._exit_before(i, "data_gap" if self.gap[i] else "contract_end")  # fmt: skip
        self._fund(self.start[i], self.close[i - 1])
        held.unobserved += self.gap[i]
        leave = self.plan.exit_long if held.sign > 0 else self.plan.exit_short
        if leave[i]:
            return self._exit(i, leaving, "market", "signal", self.start[i])
        if i >= held.due:
            return self._exit(i, leaving, "market", "max_holding", self.start[i])
        if rolled:
            if self.settings.roll == "exit":
                return self._exit(i, leaving, "market", "contract_roll", self.start[i])
            self._roll(i, leaving)

    def _fund(self, until, price, adverse=False):
        """Pay or receive every settlement up to ``until`` that is not charged yet.

        ``adverse`` charges only payments, for an exit at an unknown moment of the bar.
        """
        held, funding = self.position, self.settings.funding
        if funding is None:
            return
        for k in funding.between(held.funded, until):
            level = funding.mark[k] if funding.mark[k] > 0 else price
            paid = held.sign * held.units * self.settings.terms.point_value * level * funding.rate[k]  # fmt: skip
            if paid > 0 or not adverse:
                held.funding += float(paid)
                self.cash -= float(paid)
        held.funded = max(held.funded, until)

    def _exit_before(self, i, reason):
        """Close at the last observed close. It restates the mark of that bar."""
        self._fund(self.end[i - 1], self.close[i - 1])
        self._exit(i - 1, self.close[i - 1], "market", reason, self.end[i - 1])
        self.result.equity[i - 1] = self.cash
        self.result.exposure[i - 1] = 0.0

    def _book(self, held, raw, price, commission):
        """Realize the leg now held. The entry commission left cash when it was paid."""
        scale = held.units * self.settings.terms.point_value
        gross = held.sign * scale * (raw - held.trigger)
        net = held.sign * scale * (price - held.price)
        held.gross += gross
        held.slippage += gross - net
        held.commission += commission
        self.cash += net - commission

    def _roll(self, i, leaving):
        held, at = self.position, self.start[i]
        out = self._order(i, "market", -held.sign, held.units, leaving, at)
        into = self._order(i, "market", held.sign, held.units, self.open[i], at)
        if out is None or into is None:
            raise StudyError("The execution model did not fill a contract roll")
        self._book(held, leaving, *out)
        self.cash -= into[1]
        held.commission += into[1]
        held.rolls.append(
            dict(bar=i,
                time=at, from_contract=held.contract, to_contract=self.contract[i], sold_or_bought=out[0], reopened=into[0])
        )  # fmt: skip
        shift = self.open[i] - leaving
        held.contract, held.price, held.trigger = self.contract[i], into[0], self.open[i]  # fmt: skip
        held.stop = None if held.stop is None else held.stop + shift
        held.target = None if held.target is None else held.target + shift

    def _distance(self, rule, price, i):
        if rule["type"] == "percent":
            return abs(price) * rule["value"] / 100
        if rule["type"] == "price":
            return rule["value"]
        return rule["value"] * float(self.plan.average_range[i])

    def _units(self, i, reference):
        """(position size, whether a limit reduced it), or a reason for not trading."""
        settings, terms = self.settings, self.settings.terms
        sizing = settings.sizing
        value = sizing["value"]
        if reference <= 0:
            return None, "non_positive_price"
        worth = reference * terms.point_value
        if sizing["type"] == "units":
            units = value
        elif sizing["type"] == "capital":
            units = value / worth
        elif sizing["type"] == "equity":
            units = self.cash * value / 100 / worth
        else:
            distance = self._distance(settings.stop, reference, i)
            if not distance > 0:
                return None, "unknown_stop_distance"
            units = self.cash * value / 100 / (distance * terms.point_value)
        cap = self.cash * settings.max_exposure / 100 / worth
        if settings.max_units is not None:
            cap = min(cap, settings.max_units)
        reduced = units > cap * (1 + 1e-12)
        units = min(units, cap)
        if settings.whole_lots:
            units = round(math.floor(units / terms.lot + 1e-9) * terms.lot, 12)
            if units < terms.minimum:
                return None, "below_minimum_size"
        return units, reduced

    def _enter(self, i):
        plan, settings = self.plan, self.settings
        long, short = bool(plan.enter_long[i]), bool(plan.enter_short[i])
        if not long and not short:
            return
        if long and short:
            self.result.skipped["conflicting_directions"] += 1
            return
        if (plan.exit_long if long else plan.exit_short)[i]:
            self.result.skipped["exit_condition_holds"] += 1
            return
        sign, price = (1 if long else -1), self.open[i]
        # The order is sized before it fills, from the last close of the same contract.
        same = i > 0 and self.contract[i - 1] == self.contract[i]
        units, reduced = self._units(i, self.close[i - 1] if same else price)
        if units is None:
            self.result.skipped[reduced] += 1
            return
        for rule in (settings.stop, settings.target):
            if rule and not self._distance(rule, price, i) > 0:
                self.result.skipped["unknown_stop_distance"] += 1
                return
        order = self._order(i, "market", sign, units, price, self.start[i])
        if order is None:
            self.result.skipped["not_filled"] += 1
            return
        fill, commission = order
        stop = target = None
        if settings.stop:
            # Rounding puts the stop farther away and makes the target harder to reach.
            level = fill - sign * self._distance(settings.stop, fill, i)
            stop = to_tick(level, settings.terms.tick, -sign)
        if settings.target:
            level = fill + sign * self._distance(settings.target, fill, i)
            target = to_tick(level, settings.terms.tick, sign)
        if len(self.result.trades) >= MAX_TRADES:
            raise StudyError(
                f"The strategy makes more than {MAX_TRADES:,} trades. Shorten the range or use a longer timeframe."
            )
        self.cash -= commission
        self.position = _Position(
            sign, units, i, fill, price, self.contract[i], stop, target,
            int(plan.latest_exit[i]), abs(fill) * units * settings.terms.point_value,
            commission=commission, funded=self.start[i], initial=(fill, stop, target, reduced, self.contract[i]),
        )  # fmt: skip

    def _protect(self, i):
        """Resting stop and target inside bar i, on the assumption least favorable to the trade."""
        held = self.position
        stop, target, sign = held.stop, held.target, held.sign
        if stop is None and target is None:
            return
        worst, best = (self.low[i], self.high[i]) if sign > 0 else (self.high[i], self.low[i])  # fmt: skip
        opening = self.open[i]
        stopped = stop is not None and sign * (worst - stop) <= 0
        reached = target is not None and sign * (best - target) >= 0
        if not stopped and not reached:
            return
        resolution = None
        if stopped and reached:
            if sign * (opening - stop) <= 0:
                reached = False
            elif sign * (opening - target) >= 0:
                stopped = False
            else:
                found = self.refine(i, held.contract, stop, target, sign)
                resolution = "finer_bars" if found else "assumed_stop"
                stopped = found != "target"
        if stopped:
            price = min(opening, stop) if sign > 0 else max(opening, stop)
            self._exit(i, price, "stop", "stop_loss", None, resolution)
        else:
            price = max(opening, target) if sign > 0 else min(opening, target)
            self._exit(i, price, "limit", "take_profit", None, resolution)

    def _exit(self, i, raw, kind, reason, at, resolution=None):
        """``at`` is None for a fill at an unknown moment inside bar i."""
        held = self.position
        if at is None:
            self._fund(self.end[i] - 1, raw, adverse=True)
        order = self._order(i, kind, -held.sign, held.units, raw, at if at is not None else self.start[i])  # fmt: skip
        if order is None:
            raise StudyError("The execution model did not fill an exit")
        self._book(held, raw, *order)
        fill, stop, target, reduced, contract = held.initial
        net = held.gross - held.slippage - held.commission - held.funding
        funding, until = self.settings.funding, at if at is not None else self.end[i]
        self.result.trades.append(
            dict(
                side="long" if held.sign > 0 else "short",
                units=held.units,
                entry_bar=held.entry,
                exit_bar=i,
                entry_time=self.start[held.entry],
                # A fill inside a bar is only known to lie before its end.
                exit_time=at if at is not None else self.end[i],
                exit_inside_bar=at is None,
                entry_price=fill,
                exit_price=order[0],
                entry_contract=contract,
                exit_contract=held.contract,
                rolls=held.rolls,
                stop=stop,
                target=target,
                entry_value=held.value,
                gross=held.gross,
                slippage=held.slippage,
                commission=held.commission,
                funding=held.funding,
                funding_known=funding is None
                or funding.covers(self.start[held.entry], until),
                net=net,
                return_pct=100 * net / held.value if held.value else 0.0,
                reason=reason,
                same_bar=resolution,
                size_reduced=bool(reduced),
                unobserved_ns=held.unobserved,
            )
        )
        self.position = None
