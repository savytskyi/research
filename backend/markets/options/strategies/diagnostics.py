"""Observations produced by the scanner without constructing trade candidates."""

from dataclasses import dataclass
from decimal import Decimal
from statistics import median

from ..domain import OptionContract, StrategyLeg
from .economics import decimal, payoff, premiums, two_sided
from .selection import wing_candidates


@dataclass(frozen=True)
class PutCallRatio:
    put_volume: Decimal | None
    call_volume: Decimal | None
    ratio: Decimal | None
    observed_puts: int
    listed_puts: int
    observed_calls: int
    listed_calls: int


def volume_ratio(contracts, quotes):
    def total(right):
        available = [
            quotes[c].volume
            for c in contracts
            if c.right == right
            and c in quotes
            and quotes[c].volume is not None
            and quotes[c].volume >= 0
        ]
        return (
            sum(map(decimal, available), Decimal(0)) if available else None,
            len(available),
            sum(c.right == right for c in contracts),
        )

    puts, np, lp = total("P")
    calls, nc, lc = total("C")
    ratio = puts / calls if puts is not None and calls else None
    return PutCallRatio(puts, calls, ratio, np, lp, nc, lc)


@dataclass(frozen=True)
class HedgeObservation:
    contract: OptionContract
    bid_ask_credit: Decimal
    model_credit: Decimal
    net_edge: Decimal
    max_loss: Decimal

    @property
    def edge_on_loss(self):
        return self.net_edge / self.max_loss


@dataclass(frozen=True)
class OverpricedOption:
    contract: OptionContract
    bid: Decimal
    ask: Decimal
    model_price: Decimal
    net_edge: Decimal
    bid_iv: float
    model_iv: float
    surface_z: float | None
    hedge: HedgeObservation | None

    @property
    def relative_price_edge(self):
        return (self.bid - self.model_price) / self.model_price


def rank_overpriced(row):
    return (
        row.hedge is not None,
        row.hedge.net_edge if row.hedge else 0,
        row.net_edge,
        row.surface_z if row.surface_z is not None else 0,
    )


def hedge_for(short, side, rules):
    direction = 1 if short.contract.right == "C" else -1
    multiplier = short.contract.point_value
    candidates = []
    for hedge, _ in wing_candidates(side, short.contract.strike, rules, direction):
        if not two_sided(hedge) or hedge.model_price is None or hedge.model_price <= 0:
            continue
        legs = (
            StrategyLeg(short.contract, Decimal(-1)),
            StrategyLeg(hedge.contract, Decimal(1)),
        )
        credit = premiums(legs, {short.contract: short, hedge.contract: hedge}).bid_ask
        fair = (decimal(short.model_price) - decimal(hedge.model_price)) * multiplier
        edge = credit - fair - 2 * decimal(rules.round_trip_cost)
        if credit <= 0 or fair <= 0 or edge <= 0:
            continue
        loss = payoff(legs, credit).max_loss
        if loss is not None and loss > 0:
            candidates.append(
                HedgeObservation(hedge.contract, credit, fair, edge, loss)
            )
    return max(
        candidates, key=lambda row: (row.edge_on_loss, row.net_edge), default=None
    )


def reference_edges(side, rules, check):
    vol_edges = {
        quote.contract: quote.bid_implied_volatility - quote.model_implied_volatility
        for quote in side.values()
        if quote.bid_implied_volatility is not None
        and quote.bid_implied_volatility > 0
        and quote.model_implied_volatility is not None
        and quote.model_implied_volatility > 0
    }
    center = median(vol_edges.values()) if vol_edges else None
    mad = (
        median(abs(edge - center) for edge in vol_edges.values()) if vol_edges else None
    )
    for quote in side.values():
        check()
        if quote.contract.quote_currency != rules.cash_currency:
            continue
        vol_edge = vol_edges.get(quote.contract)
        if vol_edge is None or vol_edge <= 0 or not two_sided(quote) or not quote.bid:
            continue
        if quote.model_price is None or quote.model_price <= 0:
            continue
        bid, ask, fair = map(decimal, (quote.bid, quote.ask, quote.model_price))
        price_edge = bid - fair
        if price_edge <= 0 or price_edge < max(
            decimal(rules.min_price_edge), fair * decimal(rules.min_relative_price_edge)
        ):
            continue
        net = price_edge * quote.contract.point_value - decimal(rules.round_trip_cost)
        if net <= 0:
            continue
        z = (vol_edge - center) / (1.4826 * mad) if mad else None
        yield OverpricedOption(
            quote.contract,
            bid,
            ask,
            fair,
            net,
            quote.bid_implied_volatility,
            quote.model_implied_volatility,
            z,
            hedge_for(quote, side, rules),
        )
