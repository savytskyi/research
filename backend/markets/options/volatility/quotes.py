"""Option quote normalization and filtering for the volatility strip (pure, no IBKR).

Input is one listed option with whatever IBKR delivered; output is a usable midpoint or an
explicit exclusion reason. Rejected quotes are never repaired or interpolated.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from ..values import number

LIVE, FROZEN, DELAYED, DELAYED_FROZEN = 1, 2, 3, 4


@dataclass(frozen=True)
class OptionQuote:
    strike: float
    right: str  # 'C' or 'P'
    bid: float | None
    ask: float | None
    last: float | None = None
    volume: float | None = None
    open_interest: float | None = None
    quote_time: datetime | None = None  # last tick (or capture) time, timezone-aware
    market_data_type: int | None = None
    con_id: int | None = None


@dataclass(frozen=True)
class QuotePolicy:
    require_positive_bid: bool = True  # VIX convention: zero-bid options are excluded
    max_quote_age_seconds: float | None = (
        600  # distance from the expiry's reference (median) capture time
    )
    max_relative_spread: float | None = 1.5  # (ask - bid) / mid; None disables
    accepted_market_data_types: tuple = (LIVE, FROZEN, DELAYED, DELAYED_FROZEN)

    @classmethod
    def from_config(cls, settings):
        settings = dict(settings or {})
        if "accepted_market_data_types" in settings:
            settings["accepted_market_data_types"] = tuple(
                settings["accepted_market_data_types"]
            )
        return cls(**settings)


@dataclass(frozen=True)
class StrikeRow:
    """One listed strike after filtering: usable call/put midpoints or None."""

    strike: float
    call: float | None = None
    put: float | None = None
    call_reason: str | None = None
    put_reason: str | None = None


@dataclass
class FilteredChain:
    rows: list  # [StrikeRow] sorted by strike
    rejected: Counter = field(default_factory=Counter)  # reason -> count
    accepted: int = 0
    market_data_types: Counter = field(default_factory=Counter)  # of accepted quotes
    stale: int = 0


def exclusion_reason(quote, policy, as_of):
    """None when the quote is usable, else a short machine-readable reason."""
    bid, ask = quote.bid, quote.ask
    if bid is None and ask is None:
        return "missing_bid_ask"
    if bid is None:
        return "missing_bid"
    if ask is None:
        return "missing_ask"
    if number(bid) is None or number(ask) is None:
        return "invalid_number"
    if bid < 0 or ask < 0:
        return "negative_price"
    if ask < bid:
        return "crossed"
    if policy.require_positive_bid and bid <= 0:
        return "zero_bid"
    if ask <= 0:
        return "zero_ask"
    if (
        quote.market_data_type is not None
        and quote.market_data_type not in policy.accepted_market_data_types
    ):
        return "market_data_type"
    # Quotes far from the expiry's reference time (either side) are not synchronous with the strip.
    if (
        policy.max_quote_age_seconds is not None
        and as_of is not None
        and quote.quote_time is not None
        and abs((as_of - quote.quote_time).total_seconds())
        > policy.max_quote_age_seconds
    ):
        return "stale"
    mid = (bid + ask) / 2
    if (
        policy.max_relative_spread is not None
        and (ask - bid) / mid > policy.max_relative_spread
    ):
        return "wide_spread"
    return None


def midpoint(quote):
    return (quote.bid + quote.ask) / 2


def filter_chain(quotes, policy, as_of):
    """Group by strike; keep every listed strike (needed for the consecutive-missing stop rule)."""
    by_strike, result = {}, FilteredChain(rows=[])
    for quote in quotes:
        if number(quote.strike) is None:
            result.rejected["invalid_strike"] += 1
            continue
        slot = by_strike.setdefault(float(quote.strike), {})
        side = "call" if quote.right == "C" else "put" if quote.right == "P" else None
        if side is None:
            result.rejected["invalid_right"] += 1
            continue
        if side in slot:
            result.rejected["duplicate"] += 1
            continue
        reason = exclusion_reason(quote, policy, as_of)
        if reason is None:
            slot[side] = (midpoint(quote), None)
            result.accepted += 1
            result.market_data_types[quote.market_data_type] += 1
        else:
            slot[side] = (None, reason)
            result.rejected[reason] += 1
            result.stale += reason == "stale"
    for strike in sorted(by_strike):
        call, call_reason = by_strike[strike].get("call", (None, "not_listed"))
        put, put_reason = by_strike[strike].get("put", (None, "not_listed"))
        result.rows.append(StrikeRow(strike, call, put, call_reason, put_reason))
    return result
