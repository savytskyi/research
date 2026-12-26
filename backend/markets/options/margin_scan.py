"""Standalone short-option selection using the same margin session as Strategy Finder."""

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite

from .chain_collection import ChainFilter, CollectionAttempt, StrikeTarget
from .domain import (
    MarginOrder,
    OptionQuote,
    StrategyCandidate,
    StrategyLeg,
    Underlying,
    require_aware,
)
from .margin import MarginComparison, MarginConfig
from .providers import CollectionUnavailable, ScanCancelled
from .strategies.config import Pricing
from .strategies.economics import decimal, leg_price, two_sided, underlying_mark
from .strategies.history import VolatilityContext
from .strategies.scan import (
    InstrumentSelection,
    Progress,
    resolve_universe,
)
from .volatility.service import LOOKBACKS


@dataclass(frozen=True)
class ShortOptionConfig:
    instruments: tuple[InstrumentSelection, ...]
    margin: MarginConfig = field(default_factory=MarginConfig)
    provider: str = "ibkr"
    fallback: tuple[str, ...] = ()
    timeout_seconds: float = 90
    target_dte: int = 45
    expiration_tolerance: int = 10
    target_delta: Decimal = Decimal("0.30")
    quantity: int = 1
    rights: tuple[str, ...] = ("P", "C")
    pricing: Pricing = Pricing.NATURAL
    allow_strike_fallback: bool = True
    expiration: date | None = None
    volatility_lookback: str = "1Y"
    rv_returns: int = 30

    def __post_init__(self):
        if not self.instruments or not all(
            isinstance(item, InstrumentSelection) for item in self.instruments
        ):
            raise ValueError("Select at least one instrument")
        if not isinstance(self.margin, MarginConfig):
            raise ValueError("Provide typed margin settings")
        names = (self.provider, *self.fallback)
        if any(not isinstance(name, str) or not name.strip() for name in names) or len(
            set(names)
        ) != len(names):
            raise ValueError("Option-chain providers must be nonempty and distinct")
        if (
            type(self.timeout_seconds) not in (int, float)
            or not isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("Option-chain timeout must be positive")
        if (
            (self.expiration is not None and type(self.expiration) is not date)
            or type(self.target_dte) is not int
            or not 1 <= self.target_dte <= 3650
            or type(self.expiration_tolerance) is not int
            or not 0 <= self.expiration_tolerance <= 365
            or not self.target_delta.is_finite()
            or not 0 < self.target_delta < 1
            or type(self.quantity) is not int
            or self.quantity < 1
            or not self.rights
            or set(self.rights) - {"C", "P"}
            or len(set(self.rights)) != len(self.rights)
            or type(self.allow_strike_fallback) is not bool
        ):
            raise ValueError(
                "Invalid short-option expiration, delta, quantity, or side"
            )
        if (
            self.volatility_lookback not in LOOKBACKS
            or type(self.rv_returns) is not int
            or not 2 <= self.rv_returns <= 252
        ):
            raise ValueError("Invalid volatility window")
        object.__setattr__(self, "pricing", Pricing(self.pricing))


@dataclass(frozen=True)
class ShortOptionRow:
    selection_method: str
    quote: OptionQuote
    margin: MarginComparison
    selection_reference_price: Decimal | None = None
    selection_reference_source: str | None = None


@dataclass(frozen=True)
class ShortOptionInstrumentResult:
    instrument: Underlying
    status: str
    provider: str | None = None
    rows: tuple[ShortOptionRow, ...] = ()
    attempts: tuple[CollectionAttempt, ...] = ()
    issues: tuple[str, ...] = ()
    volatility: VolatilityContext = VolatilityContext()


@dataclass(frozen=True)
class ShortOptionResult:
    status: str
    instruments: tuple[ShortOptionInstrumentResult, ...]


def target_expiration(chain, today, config):
    expiries = {
        contract.expiration
        for contract in chain.contracts
        if contract.right in config.rights
        and (dte := (contract.expiration - today).days) >= 0
        and (
            contract.expiration == config.expiration
            if config.expiration is not None
            else abs(dte - config.target_dte) <= config.expiration_tolerance
        )
    }
    return min(
        expiries,
        key=lambda day: (abs((day - today).days - config.target_dte), day),
        default=None,
    )


def select_short_options(chain, today, config):
    """Select the target listed expiry, then choose a priced contract per side."""
    expiry = target_expiration(chain, today, config)
    if expiry is None:
        return
    for right in config.rights:
        priced = [
            (quote, price)
            for quote in chain.quotes
            if quote.contract.expiration == expiry
            and quote.contract.right == right
            and two_sided(quote)
            and quote.bid > 0
            and (price := leg_price(quote, -Decimal(config.quantity), config.pricing))
            is not None
        ]
        if not priced:
            continue
        with_delta = []
        for quote, price in priced:
            delta = quote.greeks.delta if quote.greeks else None
            if delta is not None and (
                0 <= delta <= 1 if right == "C" else -1 <= delta <= 0
            ):
                with_delta.append(
                    (abs(abs(decimal(delta)) - config.target_delta), quote, price)
                )
        if with_delta:
            _, quote, price = min(
                with_delta, key=lambda row: (row[0], selection_tiebreak(row[1]))
            )
            yield "target_delta", quote, price
        elif (
            config.allow_strike_fallback
            and chain.underlying_price is not None
            and len({contract.strike_currency for contract in chain.contracts}) == 1
        ):
            spot = decimal(chain.underlying_price)
            otm = [
                (quote, price)
                for quote, price in priced
                if (quote.contract.strike - spot) * (1 if right == "C" else -1) >= 0
            ]
            quote, price = min(
                otm or priced,
                key=lambda row: (
                    abs(row[0].contract.strike - spot),
                    selection_tiebreak(row[0]),
                ),
            )
            yield "nearest_otm" if otm else "nearest_strike", quote, price


def selection_tiebreak(quote):
    contract = quote.contract
    return (
        (quote.ask - quote.bid) / (quote.ask + quote.bid),
        contract.strike,
        contract.venue,
        contract.series,
        contract.deliverable,
        contract.multiplier,
        contract.price_magnifier,
        contract.exercise_style,
        contract.settlement,
        contract.strike_currency,
        contract.quote_currency,
        contract.settlement_currency,
    )


def scan_short_options(
    scanner,
    config: ShortOptionConfig,
    *,
    on_progress=None,
    on_instrument=None,
    cancelled=None,
):
    """Scan only the selected short contracts and reuse the volatility context."""
    results = []

    def check():
        if cancelled is not None and cancelled():
            raise ScanCancelled

    def progress(stage, instrument=None):
        if on_progress is not None:
            on_progress(
                Progress(stage, len(results), len(config.instruments), instrument)
            )

    try:
        progress("resolving")
        resolved = resolve_universe(config.instruments, scanner.resolve, check)
        collector = scanner.create_collection(config, check)
        margin = scanner.create_margin(config.margin, collector, check)
        for selection, instrument in resolved:
            check()
            progress("collecting", selection.key)
            try:
                result = _scan_instrument(
                    scanner,
                    config,
                    selection,
                    instrument,
                    collector,
                    margin,
                    check,
                    progress,
                )
            except CollectionUnavailable as error:
                result = ShortOptionInstrumentResult(
                    instrument.underlying,
                    "unavailable",
                    attempts=(
                        CollectionAttempt(
                            config.provider, "unavailable", (str(error),)
                        ),
                    ),
                )
            results.append(result)
            if on_instrument is not None:
                on_instrument(result)
        check()
    except ScanCancelled:
        progress("cancelled")
        return ShortOptionResult("cancelled", tuple(results))
    progress("complete")
    return ShortOptionResult("complete", tuple(results))


def _scan_instrument(
    scanner, config, selection, instrument, collector, margin, check, progress
):
    now = scanner.clock()
    require_aware(now)
    today = now.astimezone(instrument.timezone).date()
    if config.expiration is not None and config.expiration < today:
        return ShortOptionInstrumentResult(
            instrument.underlying, "empty", issues=("The expiration has passed",)
        )
    first = config.expiration or today + timedelta(
        days=max(0, config.target_dte - config.expiration_tolerance)
    )
    last = config.expiration or today + timedelta(
        days=config.target_dte + config.expiration_tolerance
    )
    filters = ChainFilter(
        first,
        last,
        selection.min_strike,
        selection.max_strike,
        frozenset(config.rights),
        selection.series,
        strike_targets=tuple(
            StrikeTarget(first, last, right, float(config.target_delta))
            for right in config.rights
        ),
        as_of_date=today,
    )
    expiry = config.expiration
    if expiry is None:
        listings = collector.collect(
            instrument.underlying,
            filters,
            provider=config.provider,
            fallback=config.fallback,
            include_quotes=False,
            as_of=now,
        )
        check()
        if listings.chain is None:
            return ShortOptionInstrumentResult(
                instrument.underlying,
                listings.status,
                attempts=listings.attempts,
            )
        expiry = target_expiration(listings.chain, today, config)
        if expiry is None:
            return ShortOptionInstrumentResult(
                instrument.underlying,
                "empty",
                listings.chain.provider,
                attempts=listings.attempts,
                issues=("No listed option in the target expiration window",),
            )
    collected = collector.collect(
        instrument.underlying,
        replace(filters, first_expiry=expiry, last_expiry=expiry),
        provider=config.provider,
        fallback=config.fallback,
        as_of=now,
    )
    check()
    chain = collected.chain
    if chain is None:
        return ShortOptionInstrumentResult(
            instrument.underlying,
            collected.status,
            attempts=collected.attempts,
        )
    today = chain.captured_at.astimezone(instrument.timezone).date()
    rows, issues = [], []
    spot, spot_source = underlying_mark(chain)
    chain = replace(chain, underlying_price=spot)
    selected = tuple(select_short_options(chain, today, config))
    if (
        config.allow_strike_fallback
        and spot is None
        and len(selected) < len(config.rights)
    ):
        quoted = next((quote for quote in chain.quotes if two_sided(quote)), None)
        provider = collector.providers.get(chain.provider)
        reference = getattr(provider, "underlying_reference_price", None)
        if quoted is not None and reference is not None:
            try:
                spot = reference(quoted.contract, collector.deadline)
            except CollectionUnavailable:
                issues.append(
                    "The underlying reference price was unavailable for strike fallback"
                )
            if spot is not None:
                spot_source = f"{chain.provider}_underlying_snapshot"
                selected = tuple(
                    select_short_options(
                        replace(chain, underlying_price=spot), today, config
                    )
                )
    for right in config.rights:
        if not any(quote.contract.right == right for _, quote, _ in selected):
            issues.append(f"No eligible {right} option at the target expiration")
    if selected:
        progress("margin", selection.key)
    for method, quote, price in selected:
        check()
        leg = StrategyLeg(quote.contract, -Decimal(config.quantity))
        candidate = StrategyCandidate(
            "short_put" if leg.contract.right == "P" else "short_call", (leg,)
        )
        with collector.deadline.pause():
            comparison = margin.compare(MarginOrder(candidate, (price,)), today)
        if margin.passes_filters(comparison):
            rows.append(
                ShortOptionRow(
                    method,
                    quote,
                    comparison,
                    decimal(spot) if method != "target_delta" else None,
                    spot_source if method != "target_delta" else None,
                )
            )
        else:
            issues.append(
                "A selected option did not meet the margin filters or had an unavailable estimate"
            )
    return ShortOptionInstrumentResult(
        instrument.underlying,
        collected.status,
        chain.provider,
        tuple(rows),
        collected.attempts,
        tuple(dict.fromkeys(issues)),
        scanner.history(instrument, chain.captured_at, config).volatility
        if rows
        else VolatilityContext(),
    )
