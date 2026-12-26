"""In-memory capital estimates and broker comparisons for priced option strategies."""

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from .chain_collection import ChainFilter, ScanDeadline, unambiguous_mappings
from .domain import MarginEstimate, MarginOrder
from backend.common.redaction import redact_sensitive_text

from .providers import CollectionUnavailable, ScanCancelled
from .strategies.economics import net_premium, payoff


class MarginMode(StrEnum):
    THEORETICAL = "theoretical"
    AUTOMATIC = "automatic"
    BROKER_COMPARISON = "broker_comparison"


def currency_code(value):
    return (
        isinstance(value, str)
        and len(value) == 3
        and value.isascii()
        and value.isalpha()
        and value.isupper()
    )


@dataclass(frozen=True)
class FXRate:
    """Units of target currency per unit of source currency."""

    source_currency: str
    target_currency: str
    rate: Decimal
    source: str

    def __post_init__(self):
        if (
            not currency_code(self.source_currency)
            or not currency_code(self.target_currency)
            or self.source_currency == self.target_currency
            or not self.rate.is_finite()
            or self.rate <= 0
            or not self.source.strip()
        ):
            raise ValueError(
                "Specify a positive FX rate, a currency pair and its source"
            )

    def between(self, source, target):
        if (source, target) == (self.source_currency, self.target_currency):
            return self.rate
        if (target, source) == (self.source_currency, self.target_currency):
            return 1 / self.rate
        return None


@dataclass(frozen=True)
class MarginFilter:
    max_initial_capital: Decimal | None = None
    min_return_on_margin: Decimal | None = None
    broker: str | None = None  # Omit to use the active calculation mode.

    def __post_init__(self):
        if any(
            value is not None and (not value.is_finite() or value < 0)
            for value in (self.max_initial_capital, self.min_return_on_margin)
        ):
            raise ValueError("Margin thresholds must be finite and nonnegative")


@dataclass(frozen=True)
class MarginConfig:
    mode: MarginMode = MarginMode.THEORETICAL
    brokers: tuple[str, ...] = ()
    comparison_currency: str | None = None
    fx_rates: tuple[FXRate, ...] = ()
    filters: MarginFilter = field(default_factory=MarginFilter)
    shortlist_per_strategy: int = 12
    preview_limit_per_broker: int = 40
    preview_timeout_seconds: int = 18

    def __post_init__(self):
        object.__setattr__(self, "mode", MarginMode(self.mode))
        if (
            isinstance(self.brokers, str)
            or any(
                not isinstance(name, str) or not name.strip() for name in self.brokers
            )
            or len(set(self.brokers)) != len(self.brokers)
        ):
            raise ValueError("Select distinct broker IDs")
        if self.mode != MarginMode.THEORETICAL and not self.brokers:
            raise ValueError("Select at least one broker for live margin previews")
        if self.comparison_currency is not None and not currency_code(
            self.comparison_currency
        ):
            raise ValueError("Use a three-letter comparison currency")
        if (
            self.filters.max_initial_capital is not None
            and not self.comparison_currency
        ):
            raise ValueError(
                "A capital filter requires an explicit comparison currency"
            )
        if self.filters.broker and (
            self.mode == MarginMode.THEORETICAL
            or self.filters.broker not in self.brokers
        ):
            raise ValueError("Select a preview broker before filtering by its margin")
        pairs = {
            frozenset((fx.source_currency, fx.target_currency)) for fx in self.fx_rates
        }
        if len(pairs) != len(self.fx_rates):
            raise ValueError("Supply only one FX rate per pair")
        for value, maximum in (
            (self.shortlist_per_strategy, 100),
            (self.preview_limit_per_broker, 200),
            (self.preview_timeout_seconds, 60),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(
                    f"Margin scan limits must be integers between 1 and {maximum}"
                )


@dataclass(frozen=True)
class CapitalReturn:
    currency: str
    initial_capital: Decimal | None
    maintenance_impact: Decimal | None
    return_numerator: Decimal | None
    return_on_margin: Decimal | None
    annualized_return_on_margin: Decimal | None
    fx_rates: tuple[FXRate, ...] = ()


@dataclass(frozen=True)
class BrokerComparison:
    estimate: MarginEstimate
    comparison: CapitalReturn


@dataclass(frozen=True)
class MarginComparison:
    order: MarginOrder
    premium: Decimal
    transaction_currency: str
    loss_status: str
    theoretical_maximum_loss: Decimal | None
    theoretical_capital_requirement: Decimal | None
    theoretical_basis: str | None
    days_to_expiration: int | None
    return_basis: str | None
    comparison_currency: str
    theoretical: CapitalReturn
    brokers: tuple[BrokerComparison, ...]
    selected_method: str


def exact_mapping(provider, name, contract, deadline):
    """Discover the requested listing only and use full normalized identity equality."""
    capabilities = provider.capabilities(contract.underlying)
    if not capabilities.discovery:
        raise CollectionUnavailable(
            "; ".join(capabilities.limitations)
            or f"{name} cannot resolve this underlying"
        )
    filters = ChainFilter(
        contract.expiration,
        contract.expiration,
        contract.strike,
        contract.strike,
        frozenset({contract.right}),
        frozenset({contract.series}),
    )
    result = provider.discover_options(contract.underlying, filters, deadline)
    listings = unambiguous_mappings(result.mappings)
    matches = [
        row
        for row in listings.mappings
        if row.contract == contract and row.reference.provider == name
    ]
    if len(matches) != 1:
        details = "; ".join((*result.issues, *listings.issues))
        raise CollectionUnavailable(
            f"{name} has no unambiguous exact listing"
            + (f". {details}" if details else "")
        )
    return matches[0]


def capital_return(
    initial, maintenance, margin_currency, reward, quote_currency, target, days, rates
):
    used = []

    def convert(amount, currency):
        if amount is None:
            return None
        if currency == target:
            return amount
        for fx in rates:
            rate = fx.between(currency, target)
            if rate is not None:
                if fx not in used:
                    used.append(fx)
                return amount * rate
        return None

    capital = convert(initial, margin_currency)
    maintenance = convert(maintenance, margin_currency)
    numerator = convert(reward, quote_currency)
    rom = (
        numerator / capital
        if numerator is not None and capital is not None and capital > 0
        else None
    )
    return CapitalReturn(
        target,
        capital,
        maintenance,
        numerator,
        rom,
        rom * 365 / days if rom is not None and days is not None and days > 0 else None,
        tuple(used),
    )


class MarginSession:
    """One sequential scan's cache and broker request budget."""

    def __init__(
        self,
        config,
        providers,
        *,
        check=None,
        clock=lambda: datetime.now(UTC),
        unavailable=None,
    ):
        self.config = config
        self.providers = providers
        self.unavailable = unavailable or {}
        self.check = check
        self.clock = clock
        self.cache = {}
        self.attempts = Counter()

    def compare(self, order: MarginOrder, today: date) -> MarginComparison:
        legs = order.candidate.legs
        currencies = {leg.contract.quote_currency for leg in legs}
        if len(currencies) != 1:
            raise ValueError("Margin comparison requires one transaction currency")
        currency = next(iter(currencies))
        target = self.config.comparison_currency or currency
        cash = net_premium(legs, order.limit_prices)
        risk = payoff(legs, cash)
        single_short = len(legs) == 1 and legs[0].quantity < 0
        capital = risk.max_loss
        basis = "fully_funded_expiration_loss" if capital is not None else None
        if single_short and risk.max_loss is not None:
            # Assume cash reserves the gross strike obligation for a short put.
            # The received premium reduces maximum loss separately.
            leg = legs[0]
            if leg.contract.right == "P":
                capital = (
                    abs(leg.quantity) * leg.contract.point_value * leg.contract.strike
                )
                basis = "gross_cash_secured_strike"
        dates = {leg.contract.expiration for leg in legs}
        days = (next(iter(dates)) - today).days if len(dates) == 1 else None
        reward = cash if single_short else risk.max_profit
        if reward is not None and reward <= 0:
            reward = None
        return_basis = (
            ("gross_premium_credit" if single_short else "maximum_expiration_profit")
            if reward is not None
            else None
        )
        uncovered_short = any(
            sum(
                leg.quantity * leg.contract.multiplier
                for leg in legs
                if leg.contract.right == right
            )
            < 0
            for right in ("C", "P")
        )
        use_previews = self.config.mode == MarginMode.BROKER_COMPARISON or (
            self.config.mode == MarginMode.AUTOMATIC
            and (capital is None or uncovered_short)
        )
        theoretical = capital_return(
            capital,
            None,
            currency,
            reward,
            currency,
            target,
            days,
            self.config.fx_rates,
        )
        rows = []
        if use_previews:
            for broker in self.config.brokers:
                estimate = self._estimate(broker, order)
                rates = self.config.fx_rates
                if (
                    estimate.instrument_to_account_rate is not None
                    and estimate.account_currency != currency
                ):
                    rates = (
                        *rates,
                        FXRate(
                            currency,
                            estimate.account_currency,
                            estimate.instrument_to_account_rate,
                            broker,
                        ),
                    )
                rows.append(
                    BrokerComparison(
                        estimate,
                        capital_return(
                            estimate.initial_change,
                            estimate.maintenance_change,
                            estimate.currency,
                            reward,
                            currency,
                            target,
                            days,
                            rates,
                        ),
                    )
                )
        return MarginComparison(
            order,
            cash,
            currency,
            "unbounded"
            if risk.unbounded_loss
            else "bounded"
            if risk.max_loss is not None
            else risk.kind,
            risk.max_loss,
            capital,
            basis,
            days,
            return_basis,
            target,
            theoretical,
            tuple(rows),
            "broker_preview" if use_previews else "theoretical",
        )

    def _estimate(self, broker, order):
        if self.check:
            self.check()
        key = (
            broker,
            frozenset(zip(order.candidate.legs, order.limit_prices, strict=True)),
        )
        if key in self.cache:
            return replace(self.cache[key], candidate=order.candidate)
        provider = self.providers.get(broker)
        reason = self.unavailable.get(broker, "Broker margin capability is unavailable")
        try:
            if provider is not None and not provider.supports_margin(order):
                reason = (
                    "Broker has no verified preview for this order shape or quantity"
                )
            elif (
                provider is not None
                and self.attempts[broker] >= self.config.preview_limit_per_broker
            ):
                reason = "Broker preview budget reached"
            elif provider is not None:
                self.attempts[broker] += 1
                deadline = ScanDeadline(
                    self.config.preview_timeout_seconds, check_cancel=self.check
                )
                result = provider.estimate_margin(order, deadline=deadline)
                if result.candidate != order.candidate or result.broker != broker:
                    raise CollectionUnavailable(
                        "Broker returned a different margin request"
                    )
                self.cache[key] = result
                return result
        except ScanCancelled:
            raise
        except CollectionUnavailable as error:
            reason = redact_sensitive_text(str(error))
        except Exception:
            reason = "Broker margin preview failed"
        result = MarginEstimate(
            broker, order.candidate, self.clock(), unavailable_reason=reason
        )
        self.cache[key] = result
        return result

    def passes_filters(self, comparison):
        filters = self.config.filters
        if filters.max_initial_capital is None and filters.min_return_on_margin is None:
            return True
        if comparison.selected_method == "theoretical":
            rows = () if filters.broker else (comparison.theoretical,)
        else:
            rows = (
                row.comparison
                for row in comparison.brokers
                if filters.broker is None or row.estimate.broker == filters.broker
            )
        return any(
            (
                filters.max_initial_capital is None
                or (
                    row.initial_capital is not None
                    and row.initial_capital <= filters.max_initial_capital
                )
            )
            and (
                filters.min_return_on_margin is None
                or (
                    row.return_on_margin is not None
                    and row.return_on_margin >= filters.min_return_on_margin
                )
            )
            for row in rows
        )
