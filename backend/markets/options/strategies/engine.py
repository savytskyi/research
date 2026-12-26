"""Evaluate normalized option chains in memory, independently of collection."""

from collections import defaultdict
from itertools import groupby
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING
from datetime import date, datetime
from decimal import Decimal
from heapq import nlargest
from statistics import mean

from ..domain import OptionChain, OptionQuote, StrategyCandidate
from ..expiration import contract_expiration
from .config import MODES, Pricing, StrategyRules
from .diagnostics import (
    OverpricedOption,
    PutCallRatio,
    rank_overpriced,
    reference_edges,
    volume_ratio,
)
from .economics import (
    Payoff,
    PositionGreeks,
    Premium,
    aggregate_greeks,
    decimal,
    payoff,
    premiums,
    series_key,
    two_sided,
    underlying_mark,
)
from .history import HistoricalSignals, ResearchContext, chart_filter
from .selection import Expiry, between, offset, same_expiry, time_spreads


if TYPE_CHECKING:
    from ..margin import MarginComparison


@dataclass(frozen=True)
class EvaluatedCandidate:
    candidate: StrategyCandidate
    as_of: datetime
    provider: str
    premium: Premium
    pricing: Pricing
    payoff: Payoff
    greeks: PositionGreeks
    underlying_price: Decimal | None
    price_source: str | None
    reference_session: date | None
    market_data: tuple[str, ...]
    indicative: bool | None
    return_on_risk: Decimal | None
    credit_on_width: Decimal | None
    projected_roi: Decimal | None
    price_ratio: Decimal | None
    historical_move_percentile: float | None
    ranking: tuple[Decimal, ...]
    natural_payoff: Payoff | None = None
    margin: "MarginComparison | None" = None
    quotes: tuple[OptionQuote, ...] = ()
    days_to_expiration: int | None = None


@dataclass(frozen=True)
class Evaluation:
    candidates: tuple[EvaluatedCandidate, ...] = ()
    overpriced: tuple[OverpricedOption, ...] = ()
    put_call: PutCallRatio | None = None
    issues: tuple[str, ...] = ()


def no_check():
    pass


def quote_eligible(quote: OptionQuote, as_of, rules):
    if rules.live_only and (
        quote.market_data != "live" or quote.indicative is True or quote.delay_minutes
    ):
        return False
    if rules.max_quote_age_seconds is not None and (
        quote.tick_at is None
        or not 0
        <= (as_of - quote.tick_at).total_seconds()
        <= rules.max_quote_age_seconds
    ):
        return False
    if not between(quote.volume, rules.min_volume, None) or not between(
        quote.open_interest, rules.min_open_interest, None
    ):
        return False
    if rules.max_spread_fraction is not None:
        return (
            two_sided(quote)
            and (quote.ask - quote.bid) / ((quote.ask + quote.bid) / 2)
            <= rules.max_spread_fraction
        )
    return True


def quote_groups(quotes, today, rules, check):
    groups = defaultdict(lambda: defaultdict(list))
    for quote in quotes:
        check()
        contract = quote.contract
        dte = (contract.expiration - today).days
        if between(dte, rules.min_dte, rules.max_dte) or (
            rules.far_min_dte is not None
            and between(dte, rules.far_min_dte, rules.far_max_dte)
        ):
            groups[series_key(contract), contract.multiplier][dte].append(quote)
    for by_day in groups.values():
        yield [
            Expiry(
                dte,
                {q.contract.strike: q for q in rows if q.contract.right == "C"},
                {q.contract.strike: q for q in rows if q.contract.right == "P"},
            )
            for dte, quotes_at_expiry in sorted(by_day.items())
            for rows in [
                sorted(quotes_at_expiry, key=lambda quote: quote.contract.strike)
            ]
        ]


def historical_move(mode, shape, risk, spot, dte, signals):
    rules = mode.rules
    if rules.move_percentile is None or not rules.use_technical_filters:
        return True, None
    short = mode.family in {"iron_condor", "iron_butterfly"}
    levels = (
        [leg.contract.strike for leg in shape.legs if leg.quantity < 0]
        if mode.family == "iron_condor"
        else risk.breakevens
    )
    moves = [abs(move) for level in levels if (move := offset(level, spot)) is not None]
    if not moves:
        return not rules.require_history, None
    move = min(moves) if short else max(moves)
    percentile = signals.move_percentile(
        dte, move * rules.move_buffer, rules.history_min_samples
    )
    if percentile is None:
        return not rules.require_history, None
    return (
        percentile >= rules.move_percentile
        if short
        else percentile <= rules.move_percentile
    ), percentile


def has_cash_limits(rules):
    return any(
        value is not None
        for value in (
            rules.min_credit,
            rules.max_debit,
            rules.max_loss,
            rules.max_gross_width,
            rules.min_leg_credit,
        )
    )


def passes_cash(rules, shape, cash, risk, natural, spot, quotes):
    if rules.premium_side == "credit" and (
        cash <= 0 or rules.require_natural_sign and (natural is None or natural <= 0)
    ):
        return False
    if rules.premium_side == "debit" and (
        cash >= 0 or rules.require_natural_sign and (natural is None or natural >= 0)
    ):
        return False
    contract = shape.legs[0].contract
    if has_cash_limits(rules) and contract.quote_currency != rules.cash_currency:
        return False
    if (
        not between(cash, rules.min_credit, None)
        or not between(-cash, None, rules.max_debit)
        or not between(risk.max_loss, None, rules.max_loss)
        or not between(shape.width, None, rules.max_gross_width)
    ):
        return False
    if rules.min_credit_fraction is not None or rules.max_debit_fraction is not None:
        if spot is None or spot == 0:
            return False
        notional = abs(spot) * contract.point_value * rules.size
        if not between(cash / notional, rules.min_credit_fraction, None) or not between(
            -cash / notional, None, rules.max_debit_fraction
        ):
            return False
    if (
        rules.min_leg_credit is not None
        and contract.quote_currency == rules.cash_currency
    ):
        for leg in shape.legs:
            net = premiums((leg,), quotes).for_pricing(rules.pricing)
            if leg.quantity < 0 and not between(net, rules.min_leg_credit, None):
                return False
    if rules.min_breakeven_move is not None or rules.max_breakeven_move is not None:
        moves = [offset(level, spot) for level in risk.breakevens]
        if (
            len(moves) != 2
            or None in moves
            or not moves[0] < 0 < moves[1]
            or not all(
                between(abs(move), rules.min_breakeven_move, rules.max_breakeven_move)
                for move in moves
            )
        ):
            return False
    return True


def rank(mode, cash, shape, roi, credit_on_width, projected, spot, percentile):
    family = mode.family
    if shape.price_ratio is not None:
        if family in {"reverse_calendar", "diagonal_butterfly"}:
            return shape.price_ratio, cash
        if family == "ratio_calendar":
            return cash, -shape.price_ratio
        return -shape.price_ratio, cash
    if family == "ratio_backspread":
        return (
            credit_on_width or Decimal(0),
            Decimal(-101) if percentile is None else decimal(-percentile),
            cash,
        )
    if family in {"credit", "iron_condor", "iron_butterfly"}:
        return credit_on_width or Decimal(0), cash
    if family in {"debit", "long", "butterfly", "short_butterfly"}:
        return (projected if projected is not None else roi or Decimal(0)), cash
    if family == "long_strangle":
        distance = shape.legs[1].contract.strike - shape.legs[0].contract.strike
        return -distance / abs(spot), cash
    if family == "long_straddle" and spot:
        leg = shape.legs[0]
        return cash / (abs(spot) * leg.contract.point_value * leg.quantity), cash
    if roi is not None:
        return roi, cash
    return (cash,)


class StrategyEngine:
    def __init__(self, chain: OptionChain, today, context=ResearchContext()):
        self.chain = chain
        self.today = today
        self.context = context
        self.quotes = {quote.contract: quote for quote in chain.quotes}
        self.reference_session = None
        underlying, mark_source = underlying_mark(chain)
        if underlying is None and context.reference_close is not None:
            self.reference_session, underlying = context.reference_close
            mark_source = "completed_session_close"
        self.spot = (
            decimal(underlying)
            if underlying is not None
            and (underlying > 0 or chain.underlying.kind == "future")
            else None
        )
        self.price_source = mark_source if self.spot is not None else None
        self.signals = HistoricalSignals(context.closes, today)
        self.bands = self.signals.bands()

    def evaluate(
        self, strategy: str, rules: StrategyRules | None = None, *, check=no_check
    ) -> Evaluation:
        base = MODES.get(strategy)
        if base is None:
            raise ValueError(f"Unknown strategy mode {strategy}")
        rules = rules or base.rules
        if (rules.far_min_dte is None) != (base.rules.far_min_dte is None):
            raise ValueError(f"{strategy} has incompatible expiration bounds")
        if (
            base.right == "P"
            and rules.use_technical_filters
            and rules.aggressive_delta is not None
            and self.bands
            and self.spot is not None
        ):
            center = self.bands[0]
            current = float(self.spot)
            closes = [value for _, value in self.signals.closes[-60:]]
            if (
                base.family == "credit"
                and current <= center
                or base.family == "naked"
                and len(closes) >= 60
                and abs(center - current) < abs(current) * rules.risky_ma_distance
                and current > max(mean(closes[-40:]), mean(closes))
            ):
                rules = replace(rules, max_delta=rules.aggressive_delta)
        mode = replace(base, rules=rules)
        volatility = self.context.volatility
        if not all(
            between(value, minimum, maximum)
            for value, minimum, maximum in (
                (volatility.rank, rules.min_iv_rank, rules.max_iv_rank),
                (
                    volatility.percentile,
                    rules.min_iv_percentile,
                    rules.max_iv_percentile,
                ),
                (
                    volatility.realized,
                    rules.min_realized_volatility,
                    rules.max_realized_volatility,
                ),
            )
        ):
            return Evaluation(issues=("Historical volatility filter was not met",))
        live = {
            c
            for c in self.chain.contracts
            if (timing := contract_expiration(c)) is not None
            and self.chain.captured_at < timing.last_trade
        }
        quotes = {
            c: q
            for c, q in self.quotes.items()
            if c in live and quote_eligible(q, self.chain.captured_at, rules)
        }
        if strategy == "put_call_ratio":
            contracts = [
                c
                for c in self.chain.contracts
                if c in live
                and rules.min_dte <= (c.expiration - self.today).days <= rules.max_dte
            ]
            return Evaluation(put_call=volume_ratio(contracts, quotes))
        groups = list(quote_groups(quotes.values(), self.today, rules, check))
        if strategy == "overpriced_options":
            edges = (
                row
                for group in groups
                for expiry in group
                for side in (expiry.calls, expiry.puts)
                for row in reference_edges(side, rules, check)
            )
            issues = (
                ()
                if any(
                    q.model_price is not None
                    and q.model_implied_volatility is not None
                    and q.bid_implied_volatility is not None
                    for q in quotes.values()
                )
                else ("Comparable bid IV and model price/IV are unavailable",)
            )
            if any(c.quote_currency != rules.cash_currency for c in quotes):
                issues += (
                    f"Price and cost thresholds require quotes in {rules.cash_currency}",
                )
            return Evaluation(
                overpriced=tuple(nlargest(rules.limit, edges, key=rank_overpriced)),
                issues=issues,
            )

        if (
            rules.avoid_earnings
            and self.chain.underlying.kind in ("stock", "etf")
            and self.context.next_earnings is None
        ):
            return Evaluation(issues=("Earnings date unavailable",))
        if rules.require_history and self.bands is None:
            return Evaluation(issues=("Comparable daily price history is unavailable",))
        if not groups:
            return Evaluation(
                issues=("No eligible option quotes in the expiration windows",)
            )

        def rows():
            for group in groups:
                far = [
                    expiry
                    for expiry in group
                    if rules.far_min_dte is not None
                    and rules.far_min_dte <= expiry.dte <= rules.far_max_dte
                ]
                for expiry in group:
                    check()
                    if not rules.min_dte <= expiry.dte <= rules.max_dte:
                        continue
                    shapes = (
                        (
                            shape
                            for back in far
                            for shape in time_spreads(
                                mode, expiry, back, self.spot, check
                            )
                        )
                        if rules.far_min_dte is not None
                        else same_expiry(mode, expiry, self.spot, check)
                    )
                    for shape in shapes:
                        check()
                        row = self._candidate(strategy, mode, shape, expiry.dte, quotes)
                        if row is not None:
                            yield row

        # Use bounded heaps per quote currency. Cash values are never compared across currencies.
        # The chain may carry several currencies. Each group is contiguous by series,
        # so retain only the current leaders for each currency.
        leaders = {}
        for currency, matching in groupby(rows(), key=lambda row: row.premium.currency):
            leaders[currency] = nlargest(
                rules.limit,
                (
                    *leaders.get(currency, ()),
                    *nlargest(rules.limit, matching, key=lambda row: row.ranking),
                ),
                key=lambda row: row.ranking,
            )
        issues = ()
        if has_cash_limits(rules) and any(
            c.quote_currency != rules.cash_currency for c in quotes
        ):
            issues += (f"Cash filters require quotes in {rules.cash_currency}",)
        if self.spot is None:
            issues += (
                "Underlying reference price unavailable; spot-based filters could not be evaluated",
            )
        return Evaluation(
            tuple(row for currency in sorted(leaders) for row in leaders[currency]),
            issues=issues,
        )

    def _candidate(self, strategy, mode, shape, dte, quotes):
        rules = mode.rules
        next_earnings = self.context.next_earnings
        if (
            rules.avoid_earnings
            and self.chain.underlying.kind in ("stock", "etf")
            and next_earnings is not None
            and (
                self.today <= next_earnings
                and (
                    next_earnings - max(leg.contract.expiration for leg in shape.legs)
                ).days
                <= rules.earnings_buffer_days
            )
        ):
            return None
        premium = premiums(shape.legs, quotes)
        cash = premium.for_pricing(rules.pricing) if premium else None
        if cash is None:
            return None
        risk = payoff(shape.legs, cash)
        if not passes_cash(
            rules, shape, cash, risk, premium.bid_ask, self.spot, quotes
        ):
            return None
        reward = risk.max_profit
        loss = risk.max_loss
        roi = reward / loss if reward is not None and loss else None
        credit_on_width = cash / shape.width if cash > 0 and shape.width else None
        debit_roi = reward / -cash if reward is not None and cash < 0 else None
        if not all(
            between(value, minimum, None)
            for value, minimum in (
                (roi, rules.min_return_on_risk),
                (credit_on_width, rules.min_credit_on_width),
                (debit_roi, rules.min_debit_roi),
                (cash / loss if loss else None, rules.min_credit_on_loss),
            )
        ):
            return None
        if risk.kind == "expiration" and (reward == 0 or loss == 0):
            # Reject a structure with no positive payoff or an apparent static
            # arbitrage created by a dislocated, asynchronous leg snapshot.
            return None
        chart_ok, projected = chart_filter(
            mode, shape, self.spot, cash, risk, self.signals, self.bands
        )
        move_ok, percentile = historical_move(
            mode, shape, risk, self.spot, dte, self.signals
        )
        if not chart_ok or not move_ok:
            return None
        marks = [quotes[leg.contract] for leg in shape.legs]
        indicative = (
            True
            if any(mark.indicative is True for mark in marks)
            else False
            if all(mark.indicative is False for mark in marks)
            else None
        )
        return EvaluatedCandidate(
            StrategyCandidate(strategy, shape.legs),
            self.chain.captured_at,
            self.chain.provider,
            premium,
            Pricing(rules.pricing),
            risk,
            aggregate_greeks(shape.legs, quotes),
            self.spot,
            self.price_source,
            self.reference_session,
            tuple(sorted({mark.market_data or "unspecified" for mark in marks})),
            indicative,
            roi,
            credit_on_width,
            projected,
            shape.price_ratio,
            percentile,
            rank(
                mode,
                cash,
                shape,
                roi,
                credit_on_width,
                projected,
                self.spot,
                percentile,
            ),
            payoff(shape.legs, premium.bid_ask)
            if premium.bid_ask is not None
            else None,
            quotes=tuple(marks),
            days_to_expiration=dte,
        )
