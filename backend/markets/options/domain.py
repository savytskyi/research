"""Shared options identities and research observations."""

from dataclasses import dataclass, field, fields
from datetime import date, datetime
from decimal import Decimal
from math import isfinite
from typing import Literal

AssetKind = Literal["stock", "etf", "index", "future", "crypto"]
OptionRight = Literal["C", "P"]
ExerciseStyle = Literal["american", "european", "bermudan"]
Settlement = Literal["cash", "physical"]


def require_aware(value: datetime) -> None:
    if value.utcoffset() is None:
        raise ValueError("An options timestamp requires a time zone")


@dataclass(frozen=True)
class Underlying:
    """Reference to the existing market catalog's instrument or exact futures delivery."""

    kind: AssetKind
    id: str

    def __post_init__(self):
        if self.kind not in ("stock", "etf", "index", "future", "crypto"):
            raise ValueError("Unsupported underlying kind")
        if not self.id.strip():
            raise ValueError("An underlying requires a stable instrument ID")


@dataclass(frozen=True)
class OptionContract:
    """Economic identity. Series and deliverable keys use exchange specifications.

    A future underlying identifies the actual delivery contract. The series key
    distinguishes listings such as AM and PM expiries. The deliverable key
    distinguishes standard, adjusted, and inverse payout terms.
    """

    underlying: Underlying
    venue: str
    series: str
    expiration: date
    strike: Decimal
    right: OptionRight
    multiplier: Decimal
    strike_currency: str
    quote_currency: str
    exercise_style: ExerciseStyle
    settlement: Settlement
    settlement_currency: str
    deliverable: str
    last_trade_date: date | None = field(default=None, compare=False)

    price_magnifier: Decimal = Decimal(1)

    @property
    def point_value(self) -> Decimal:
        """Cash in quote currency per quoted price unit per contract."""
        return self.multiplier / self.price_magnifier

    def __post_init__(self):
        if not all(
            value.strip()
            for value in (
                self.venue,
                self.series,
                self.strike_currency,
                self.quote_currency,
                self.settlement_currency,
                self.deliverable,
            )
        ):
            raise ValueError("Option contract identity requires complete listing terms")
        if not isinstance(self.expiration, date) or isinstance(
            self.expiration, datetime
        ):
            raise ValueError("Option expiration must be the exchange-local date")
        if not self.price_magnifier.is_finite() or self.price_magnifier <= 0:
            raise ValueError("Option price magnifier must be positive and finite")
        if self.right not in ("C", "P"):
            raise ValueError("Option right must be C or P")
        if self.exercise_style not in ("american", "european", "bermudan"):
            raise ValueError("Unsupported option exercise style")
        if self.settlement not in ("cash", "physical"):
            raise ValueError("Unsupported option settlement")
        if (
            not self.strike.is_finite()
            or not self.multiplier.is_finite()
            or self.multiplier <= 0
        ):
            raise ValueError(
                "Option strike must be finite and multiplier must be positive"
            )


@dataclass(frozen=True)
class ProviderReference:
    """Provider-scoped identifier, e.g. ibkr/con_id or saxo/uic."""

    provider: str
    namespace: str
    value: str

    def __post_init__(self):
        if not all(
            value.strip() for value in (self.provider, self.namespace, self.value)
        ):
            raise ValueError(
                "Provider references require a provider, namespace and value"
            )


@dataclass(frozen=True)
class ContractMapping:
    contract: OptionContract
    reference: ProviderReference


@dataclass(frozen=True)
class OptionGreeks:
    """Price-sensitive Greeks use quoted price units. IV is annualized decimal volatility."""

    implied_volatility: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None  # per calendar day
    vega: float | None = None  # per IV percentage point
    rho: float | None = None  # per rate percentage point
    source: str | None = None  # e.g. model, bid, ask, or midpoint

    def __post_init__(self):
        for value in (
            self.implied_volatility,
            self.delta,
            self.gamma,
            self.theta,
            self.vega,
            self.rho,
        ):
            if value is not None and not isfinite(value):
                raise ValueError("Option Greeks and IV must be finite when present")
        if self.implied_volatility is not None and self.implied_volatility < 0:
            raise ValueError("Option IV must be nonnegative")


@dataclass(frozen=True)
class OptionQuote:
    """Prices in the contract's quote convention, before applying its point value."""

    contract: OptionContract
    provider: str
    captured_at: datetime
    tick_at: datetime | None = None
    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    volume: float | None = None
    open_interest: float | None = None
    greeks: OptionGreeks | None = None
    market_data: Literal["live", "frozen", "delayed", "delayed_frozen"] | None = None

    delay_minutes: float | None = None
    indicative: bool | None = None
    model_price: float | None = None  # The source's reference model, in quote units
    model_implied_volatility: float | None = None
    bid_implied_volatility: float | None = None
    underlying_price: float | None = None  # Price of this exact underlying

    dividend_pv: float | None = None  # Broker model PV through the option expiration
    model_underlying_price: float | None = None

    def __post_init__(self):
        require_aware(self.captured_at)
        if self.delay_minutes is not None and (
            not isfinite(self.delay_minutes) or self.delay_minutes < 0
        ):
            raise ValueError("Option quote delay must be finite and nonnegative")
        if self.tick_at is not None:
            require_aware(self.tick_at)
        if not self.provider.strip():
            raise ValueError("An option quote requires a source provider")
        for value in (
            self.bid,
            self.ask,
            self.last,
            self.volume,
            self.open_interest,
            self.model_price,
            self.model_implied_volatility,
            self.bid_implied_volatility,
            self.underlying_price,
            self.dividend_pv,
            self.model_underlying_price,
        ):
            if value is not None and not isfinite(value):
                raise ValueError("Option quote values must be finite when present")

    @property
    def missing_fields(self) -> frozenset[str]:
        return frozenset(
            name
            for name in ("bid", "ask", "last", "volume", "open_interest")
            if getattr(self, name) is None
        ) | frozenset(
            field.name
            for field in fields(OptionGreeks)
            if field.name != "source" and getattr(self.greeks, field.name, None) is None
        )


@dataclass(frozen=True)
class OptionChain:
    """Listed contracts, with quotes where available. A missing quote preserves the listing."""

    underlying: Underlying
    provider: str
    captured_at: datetime
    contracts: tuple[OptionContract, ...]
    quotes: tuple[OptionQuote, ...] = ()
    underlying_price: float | None = None

    def __post_init__(self):
        require_aware(self.captured_at)
        if not self.provider.strip():
            raise ValueError("An option chain requires a source provider")
        listed = set(self.contracts)
        if len(listed) != len(self.contracts) or any(
            contract.underlying != self.underlying for contract in self.contracts
        ):
            raise ValueError(
                "An option chain requires unique contracts for its underlying"
            )
        quoted = {quote.contract for quote in self.quotes}
        if (
            len(quoted) != len(self.quotes)
            or not quoted <= listed
            or any(
                quote.provider != self.provider or quote.captured_at > self.captured_at
                for quote in self.quotes
            )
        ):
            raise ValueError(
                "Chain quotes must be unique and from its listings and capture source"
            )
        if self.underlying_price is not None and not isfinite(self.underlying_price):
            raise ValueError("Underlying price must be finite when present")


@dataclass(frozen=True)
class StrategyLeg:
    contract: OptionContract
    quantity: Decimal  # positive is long, negative is short

    def __post_init__(self):
        if not self.quantity.is_finite() or self.quantity == 0:
            raise ValueError(
                "An options leg requires a finite, nonzero contract quantity"
            )


@dataclass(frozen=True)
class StrategyCandidate:
    strategy: str
    legs: tuple[StrategyLeg, ...]

    def __post_init__(self):
        if not self.strategy.strip() or not self.legs:
            raise ValueError("A strategy candidate requires a strategy and legs")
        if len({leg.contract for leg in self.legs}) != len(self.legs):
            raise ValueError("Combine quantities for repeated strategy contracts")


def broker_number(value):
    # IBKR represents missing amounts with the maximum double; Saxo uses null.
    try:
        number = Decimal(str(value))
    except (ArithmeticError, ValueError):
        return None
    return number if number.is_finite() and abs(number) < Decimal("1e100") else None


@dataclass(frozen=True)
class MarginOrder:
    """One hypothetical opening trade, with positive limit prices in each leg's quote units."""

    candidate: StrategyCandidate
    limit_prices: tuple[Decimal, ...]

    def __post_init__(self):
        if len(self.limit_prices) != len(self.candidate.legs) or any(
            not price.is_finite() or price <= 0 for price in self.limit_prices
        ):
            raise ValueError(
                "A margin request requires one positive limit price per leg"
            )


@dataclass(frozen=True)
class MarginEstimate:
    """Broker-reported margin impact for the complete candidate."""

    broker: str
    candidate: StrategyCandidate
    estimated_at: datetime
    currency: str | None = None
    initial_change: Decimal | None = None
    maintenance_change: Decimal | None = None
    unavailable_reason: str | None = None
    account_currency: str | None = None
    # Some previews return trade impacts without an explicit before/after delta.
    incremental_initial: Decimal | None = None
    incremental_maintenance: Decimal | None = None
    method: str | None = None
    account_specific: bool = True
    generic_margin_impact: Decimal | None = None
    mappings: tuple[ContractMapping, ...] = ()

    # Only usable for the stated transaction currency -> account currency pair.
    instrument_to_account_rate: Decimal | None = None

    def __post_init__(self):
        require_aware(self.estimated_at)
        if not self.broker.strip():
            raise ValueError("A margin estimate requires a broker")
        amounts = (
            self.initial_change,
            self.maintenance_change,
            self.incremental_initial,
            self.incremental_maintenance,
            self.generic_margin_impact,
        )
        if self.mappings and (
            len(self.mappings) != len(self.candidate.legs)
            or {row.contract for row in self.mappings}
            != {leg.contract for leg in self.candidate.legs}
            or any(row.reference.provider != self.broker for row in self.mappings)
        ):
            raise ValueError(
                "Margin mappings must identify the complete candidate at the reporting broker"
            )
        rate = self.instrument_to_account_rate
        if rate is not None and (
            not self.account_currency or not rate.is_finite() or rate <= 0
        ):
            raise ValueError(
                "A broker FX rate requires a positive rate and account currency"
            )
        if any(value is not None for value in amounts):
            if not self.currency or not self.currency.strip():
                raise ValueError("Margin amounts require a reporting currency")
            if self.unavailable_reason is not None:
                raise ValueError("An unavailable margin estimate cannot report amounts")
            if any(value is not None and not value.is_finite() for value in amounts):
                raise ValueError("Reported margin amounts must be finite")
        elif not self.unavailable_reason or not self.unavailable_reason.strip():
            raise ValueError("An unavailable margin estimate requires a reason")
