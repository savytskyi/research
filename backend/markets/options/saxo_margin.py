"""Saxo single-option and whole-strategy prechecks."""

from datetime import UTC, datetime
from decimal import Decimal

from .domain import MarginEstimate
from .domain import broker_number
from .margin import currency_code, exact_mapping
from .providers import CollectionUnavailable
from .saxo_chain import ASSET_TYPES


class SaxoMarginEstimator:
    def __init__(self, chain_provider):
        self.chain_provider = chain_provider
        self.client = chain_provider.client
        self.account_currency = None

    def supports_margin(self, order):
        legs = order.candidate.legs
        first = legs[0].contract
        if not all(
            leg.contract.underlying.kind in ASSET_TYPES and leg.quantity % 1 == 0
            for leg in legs
        ):
            return False
        if len(legs) == 1:
            return True
        # The combo has one quoted price. Restrict it to standard equity/ETF
        # options with the same underlying, currency and contract terms.
        amounts = [abs(leg.quantity) for leg in legs]
        return (
            len(legs) <= 4
            and first.underlying.kind in ("stock", "etf")
            and first.multiplier == 100
            and first.price_magnifier == 1
            and first.deliverable == "100-standard-shares"
            and all(amount % min(amounts) == 0 for amount in amounts)
            and all(
                (contract := leg.contract).underlying == first.underlying
                and contract.series == first.series
                and contract.venue == first.venue
                and contract.quote_currency == first.quote_currency
                and contract.strike_currency == first.strike_currency
                and contract.settlement_currency == first.settlement_currency
                and contract.exercise_style == first.exercise_style
                and contract.settlement == first.settlement
                and contract.multiplier == first.multiplier
                and contract.price_magnifier == first.price_magnifier
                and contract.deliverable == first.deliverable
                for leg in legs
            )
        )

    def estimate_margin(self, order, *, deadline):
        if not self.supports_margin(order):
            raise CollectionUnavailable(
                "Saxo cannot preview these option legs as one strategy"
            )
        legs = order.candidate.legs
        mappings = tuple(
            exact_mapping(self.chain_provider, "saxo", leg.contract, deadline)
            for leg in legs
        )
        if len({mapping.reference for mapping in mappings}) != len(legs) or any(
            mapping.reference.namespace != "uic"
            or not mapping.reference.value.isascii()
            or not mapping.reference.value.isdigit()
            or int(mapping.reference.value) <= 0
            for mapping in mappings
        ):
            raise CollectionUnavailable(
                "Saxo legs require distinct verified option UICs"
            )
        if self.account_currency is None:
            try:
                account = self.client.account_details(deadline)
            except CollectionUnavailable:
                account = {}
            if account.get("AccountKey") == self.client.account_key and currency_code(
                account.get("Currency")
            ):
                self.account_currency = account["Currency"]
        if len(legs) == 1:
            leg = legs[0]
            side = "Buy" if leg.quantity > 0 else "Sell"
            payload = self.client.precheck_option(
                uic=int(mappings[0].reference.value),
                asset_type=ASSET_TYPES[leg.contract.underlying.kind],
                quantity=int(abs(leg.quantity)),
                side=side,
                price=limit_price(order.limit_prices[0]),
                deadline=deadline,
            )
        else:
            # Saxo receives the total limit for the given leg amounts in
            # quoted price units. The directions are carried on each leg.
            net = sum(
                leg.quantity * price
                for leg, price in zip(legs, order.limit_prices, strict=True)
            )
            payload = self.client.precheck_multileg(
                legs=[
                    {
                        "Uic": int(mapping.reference.value),
                        "AssetType": ASSET_TYPES[leg.contract.underlying.kind],
                        "Amount": int(abs(leg.quantity)),
                        "BuySell": "Buy" if leg.quantity > 0 else "Sell",
                        "ToOpenClose": "ToOpen",
                    }
                    for leg, mapping in zip(legs, mappings, strict=True)
                ],
                price=limit_price(abs(net)),
                deadline=deadline,
            )
            side = None
        return parse_precheck(
            payload, order, side, self.account_currency, mappings=mappings
        )


def limit_price(value):
    price = float(value)
    if value <= 0 or broker_number(price) != value:
        raise CollectionUnavailable("Saxo cannot represent the shared limit price")
    return price


def parse_precheck(payload, order, side, account_currency, *, mappings=()):
    if payload.get("ErrorInfo") or payload.get("PreCheckResult") != "Ok":
        raise CollectionUnavailable("Saxo rejected the option precheck")
    impact = payload.get("MarginImpactBuySell")
    if not isinstance(impact, dict):
        raise CollectionUnavailable("Saxo returned no margin impact")
    multileg = side is None
    if multileg:
        sides = [
            direction
            for direction in ("Buy", "Sell")
            if any(
                broker_number(impact.get(field + direction)) is not None
                for field in ("InitialMargin", "MaintenanceMargin", "Margin")
            )
        ]
        if len(sides) != 1:
            raise CollectionUnavailable(
                "Saxo did not identify one whole-strategy margin impact"
            )
        side = sides[0]
    currency = impact.get("Currency")
    initial = broker_number(impact.get("InitialMargin" + side))
    maintenance = broker_number(impact.get("MaintenanceMargin" + side))
    generic = broker_number(impact.get("Margin" + side))
    if not currency_code(currency) or all(
        value is None for value in (initial, maintenance, generic)
    ):
        raise CollectionUnavailable(
            "Saxo returned no usable margin amounts and currency"
        )
    rate = broker_number(payload.get("InstrumentToAccountConversionRate"))
    return MarginEstimate(
        "saxo",
        order.candidate,
        datetime.now(UTC),
        currency,
        initial,
        maintenance,
        account_currency=account_currency,
        method="saxo_multileg_precheck" if multileg else "saxo_order_precheck",
        generic_margin_impact=generic,
        mappings=mappings,
        instrument_to_account_rate=rate
        if account_currency and rate and rate > Decimal(0)
        else None,
    )
