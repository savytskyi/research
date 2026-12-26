"""Premium and expiration economics for normalized option legs."""

from dataclasses import dataclass
from decimal import Decimal
from statistics import median
from typing import Literal

from ..domain import OptionContract, OptionQuote, StrategyLeg
from .config import Pricing

ZERO = Decimal(0)
GREEKS = ("delta", "gamma", "theta", "vega", "rho")


def decimal(value: float) -> Decimal:
    return Decimal(str(value))


def underlying_mark(chain):
    if chain.underlying_price is not None:
        return chain.underlying_price, "chain"
    marks = [
        quote.underlying_price
        for quote in chain.quotes
        if quote.underlying_price is not None
        and (quote.underlying_price > 0 or chain.underlying.kind == "future")
    ]
    return (median(marks), "option_snapshot") if marks else (None, None)


def series_key(contract: OptionContract) -> tuple:
    """Constrain spreads to fungible listing terms and one exact underlying."""
    return (
        contract.underlying,
        contract.venue,
        contract.series,
        contract.deliverable,
        contract.price_magnifier,
        contract.strike_currency,
        contract.quote_currency,
        contract.settlement_currency,
        contract.exercise_style,
        contract.settlement,
    )


def linear(contract: OptionContract) -> bool:
    """Recognize the reviewed linear deliverables in the normalized catalog."""
    key = contract.deliverable
    kind = contract.underlying.kind
    return (
        kind in ("stock", "etf")
        and key.endswith("-standard-shares")
        and key.removesuffix("-standard-shares").isdigit()
        and Decimal(key.removesuffix("-standard-shares")) == contract.multiplier
        or kind == "index"
        and key in ("opening-settlement-value", "closing-settlement-value")
        or kind == "future"
        and key == "one-underlying-futures-contract"
    )


def two_sided(quote: OptionQuote) -> bool:
    return (
        quote.bid is not None
        and quote.ask is not None
        and 0 <= quote.bid <= quote.ask
        and quote.ask > 0
    )


def leg_price(
    quote: OptionQuote, quantity: Decimal, pricing: Pricing
) -> Decimal | None:
    if pricing == Pricing.MIDPOINT:
        if not two_sided(quote):
            return None
        return (decimal(quote.bid) + decimal(quote.ask)) / 2
    if quote.bid is not None and quote.ask is not None and not two_sided(quote):
        return None
    price = quote.ask if quantity > 0 else quote.bid
    return decimal(price) if price is not None and price > 0 else None


def net_premium(legs, prices) -> Decimal:
    """Net cash in the common transaction currency for the stated execution prices."""
    return sum(
        (
            -leg.quantity * leg.contract.point_value * price
            for leg, price in zip(legs, prices, strict=True)
        ),
        ZERO,
    )


@dataclass(frozen=True)
class Premium:
    currency: str
    midpoint: Decimal | None
    bid_ask: Decimal | None

    def for_pricing(self, pricing: Pricing) -> Decimal | None:
        """Positive is a cash credit, negative is a debit."""
        return self.midpoint if pricing == Pricing.MIDPOINT else self.bid_ask


def premiums(
    legs: tuple[StrategyLeg, ...], quotes: dict[OptionContract, OptionQuote]
) -> Premium | None:
    currencies = {leg.contract.quote_currency for leg in legs}
    if len(currencies) != 1 or any(leg.contract not in quotes for leg in legs):
        return None

    def net(pricing):
        prices = tuple(
            leg_price(quotes[leg.contract], leg.quantity, pricing) for leg in legs
        )
        return net_premium(legs, prices) if None not in prices else None

    return Premium(next(iter(currencies)), net(Pricing.MIDPOINT), net(Pricing.NATURAL))


@dataclass(frozen=True)
class Payoff:
    kind: Literal["expiration", "different_expirations", "unsupported_terms"]
    max_profit: Decimal | None = None
    max_loss: Decimal | None = None
    unbounded_profit: bool = False
    unbounded_loss: bool = False
    breakevens: tuple[Decimal, ...] = ()
    zero_intervals: tuple[tuple[Decimal | None, Decimal | None], ...] = ()


def expiration_value(legs, level) -> Decimal:
    """Net intrinsic value in settlement currency for a verified linear structure."""
    if not isinstance(level, Decimal):
        level = decimal(level)
    return sum(
        leg.quantity
        * leg.contract.point_value
        * max(
            ZERO,
            level - leg.contract.strike
            if leg.contract.right == "C"
            else leg.contract.strike - level,
        )
        for leg in legs
    )


def payoff(legs: tuple[StrategyLeg, ...], cash: Decimal) -> Payoff:
    """Piecewise-linear expiry P&L in cash, assuming all legs reach expiration.

    Equity and index underlyings have a zero floor. Futures use both real
    tails, which avoids assuming that an exact delivery cannot trade negative.
    """

    contracts = tuple(leg.contract for leg in legs)
    if len({c.expiration for c in contracts}) > 1:
        return Payoff("different_expirations")
    if len({series_key(c) for c in contracts}) != 1 or any(
        not linear(c)
        or c.quote_currency != c.settlement_currency
        or c.strike_currency != c.settlement_currency
        or c.underlying.kind != "future"
        and c.strike < 0
        for c in contracts
    ):
        return Payoff("unsupported_terms")

    futures = contracts[0].underlying.kind == "future"
    weights = [(leg.contract, leg.quantity * leg.contract.point_value) for leg in legs]
    strikes = {c.strike for c in contracts}
    if not futures:
        strikes.add(ZERO)
    knots = [
        (strike, cash + expiration_value(legs, strike)) for strike in sorted(strikes)
    ]
    breaks = {strike for strike, value in knots if value == 0}
    zero_intervals = []
    for (a, pa), (b, pb) in zip(knots, knots[1:]):
        if pa == pb == 0:
            zero_intervals.append((a, b))
        elif pa * pb < 0:
            breaks.add(a - pa * (b - a) / (pb - pa))

    right = sum(weight for c, weight in weights if c.right == "C")
    left = -sum(weight for c, weight in weights if c.right == "P") if futures else ZERO
    for (strike, value), slope, side in ((knots[0], left, -1), (knots[-1], right, 1)):
        if side < 0 and not futures:
            continue
        if slope == value == 0:
            zero_intervals.append((None, strike) if side < 0 else (strike, None))
        elif slope and (root := -value / slope) * side > 0:
            breaks.add(strike + root)

    unbounded_profit = right > 0 or left < 0
    unbounded_loss = right < 0 or left > 0
    return Payoff(
        "expiration",
        None if unbounded_profit else max(ZERO, max(p for _, p in knots)),
        None if unbounded_loss else max(ZERO, -min(p for _, p in knots)),
        unbounded_profit,
        unbounded_loss,
        tuple(sorted(breaks)),
        tuple(zero_intervals),
    )


@dataclass(frozen=True)
class PositionGreeks:
    delta: Decimal | None
    gamma: Decimal | None
    theta: Decimal | None
    vega: Decimal | None
    rho: Decimal | None
    sources: tuple[str, ...]


def aggregate_greeks(legs, quotes) -> PositionGreeks:
    marks = [quotes[leg.contract].greeks for leg in legs]
    values = {}
    for name in GREEKS:
        observations = [getattr(mark, name, None) for mark in marks]
        values[name] = (
            sum(
                leg.quantity
                * (
                    leg.contract.multiplier
                    if name in ("delta", "gamma")
                    else leg.contract.point_value
                )
                * decimal(value)
                for leg, value in zip(legs, observations, strict=True)
            )
            if all(value is not None for value in observations)
            else None
        )
    return PositionGreeks(
        **values,
        sources=tuple(
            sorted(
                {
                    (mark.source or "unspecified") if mark else "missing"
                    for mark in marks
                }
            )
        ),
    )
