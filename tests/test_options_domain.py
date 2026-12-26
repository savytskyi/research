from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from backend.markets.options.domain import (
    ContractMapping,
    MarginEstimate,
    MarginOrder,
    OptionChain,
    OptionContract,
    OptionGreeks,
    OptionQuote,
    ProviderReference,
    StrategyCandidate,
    StrategyLeg,
    Underlying,
)
from backend.markets.options.chain_collection import (
    ChainFilter,
    ChainListings,
    OptionChainScan,
    QuoteBatch,
    ScanDeadline,
)
from backend.markets.options.providers import (
    CollectionProvider,
    MarginEstimator,
    ProviderCapabilities,
)
from backend.markets.options.models import OptionContract as IbkrOptionContract

NOW = datetime(2026, 12, 14, 15, tzinfo=UTC)
EXPIRY = date(2027, 1, 15)


@pytest.fixture
def contract():
    return OptionContract(
        underlying=Underlying("index", "spx"),
        venue="XCBO",
        series="SPX-AM",
        expiration=EXPIRY,
        strike=Decimal("6100"),
        right="C",
        multiplier=Decimal("100"),
        strike_currency="USD",
        quote_currency="USD",
        exercise_style="european",
        settlement="cash",
        settlement_currency="USD",
        deliverable="standard",
    )


def test_option_identity_keeps_economic_differences(contract):
    alternatives = (
        replace(contract, underlying=Underlying("etf", "spy")),
        replace(contract, venue="XBOX"),
        replace(contract, series="SPX-PM"),
        replace(contract, expiration=EXPIRY + timedelta(days=1)),
        replace(contract, strike=Decimal("6100.01")),
        replace(contract, right="P"),
        replace(contract, multiplier=Decimal("10")),
        replace(contract, strike_currency="EUR"),
        replace(contract, quote_currency="EUR"),
        replace(contract, exercise_style="american"),
        replace(contract, settlement="physical"),
        replace(contract, settlement_currency="EUR"),
        replace(contract, deliverable="adjusted-basket"),
    )
    assert len({contract, *alternatives}) == len(alternatives) + 1
    assert replace(contract, strike=Decimal("6100.00")) == contract


def test_futures_options_keep_actual_underlying_delivery(contract):
    january = replace(
        contract,
        underlying=Underlying("future", "nymex-cl-202701"),
        strike=Decimal("-5"),
    )
    february = replace(january, underlying=Underlying("future", "nymex-cl-202702"))
    assert january != february


def test_provider_ids_are_mappings_to_the_same_contract(contract):
    raw = IbkrOptionContract(
        123,
        42,
        "SPX",
        "SPX 270115C06100000",
        "SPX",
        "SMART",
        "USD",
        "20270115",
        6100,
        "C",
        100,
    )
    assert raw.provider_reference == ProviderReference("ibkr", "con_id", "123")
    assert replace(raw, con_id=0).provider_reference is None
    ibkr = ContractMapping(contract, raw.provider_reference)
    saxo = ContractMapping(contract, ProviderReference("saxo", "uic", "123"))
    assert ibkr.reference != saxo.reference
    assert ibkr.contract == saxo.contract


def test_partial_chains_preserve_unquoted_listings_and_quote_provenance(contract):
    other = replace(contract, right="P")
    quote = OptionQuote(
        contract, "data-feed", NOW, bid=0, greeks=OptionGreeks(implied_volatility=0.2)
    )
    chain = OptionChain(
        contract.underlying, "data-feed", NOW, (contract, other), (quote,)
    )
    assert chain.contracts == (contract, other)
    assert chain.quotes[0].bid == 0
    assert chain.quotes[0].ask is None

    for quotes in (
        (quote, quote),
        (replace(quote, provider="other"),),
        (replace(quote, captured_at=NOW + timedelta(seconds=1)),),
    ):
        with pytest.raises(ValueError, match="Chain quotes"):
            replace(chain, quotes=quotes)
    with pytest.raises(ValueError, match="Chain quotes"):
        replace(chain, contracts=(other,))
    with pytest.raises(ValueError, match="time zone"):
        replace(quote, captured_at=NOW.replace(tzinfo=None))


@pytest.mark.parametrize(
    "change",
    [
        {"strike": Decimal("NaN")},
        {"multiplier": Decimal("0")},
        {"series": ""},
        {"expiration": NOW},
    ],
)
def test_incomplete_or_invalid_contract_identity_is_rejected(contract, change):
    with pytest.raises(ValueError):
        replace(contract, **change)


def test_market_data_and_margin_are_independent_capabilities(contract):
    class MarketData:
        def capabilities(self, underlying):
            return ProviderCapabilities(True)

        def discover_options(self, underlying, filters, deadline):
            assert filters.matches(contract)
            return ChainListings(
                (ContractMapping(contract, ProviderReference("data-feed", "id", "1")),)
            )

        def quote_options(self, mappings, deadline):
            return QuoteBatch(())

    class Preview:
        def supports_margin(self, order):
            return len(order.candidate.legs) == 1

        def estimate_margin(self, order, *, deadline):
            return MarginEstimate(
                "preview-broker", order.candidate, NOW, "USD", Decimal("-20")
            )

    data: CollectionProvider = MarketData()
    margin: MarginEstimator = Preview()
    chain = (
        OptionChainScan({"data-feed": data})
        .collect(
            contract.underlying,
            ChainFilter(EXPIRY, EXPIRY),
            provider="data-feed",
            include_quotes=False,
        )
        .chain
    )
    leg = StrategyLeg(chain.contracts[0], Decimal("-2"))
    candidate = StrategyCandidate("short_call", (leg,))
    order = MarginOrder(candidate, (Decimal("1.25"),))
    assert margin.supports_margin(order)
    estimate = margin.estimate_margin(order, deadline=ScanDeadline(2))

    assert estimate.broker != chain.provider
    assert estimate.candidate == candidate
    assert estimate.initial_change == Decimal("-20")
    assert estimate.maintenance_change is None
    with pytest.raises(ValueError, match="reporting currency"):
        replace(estimate, currency=None)
    with pytest.raises(ValueError, match="Combine quantities"):
        replace(candidate, legs=(leg, leg))
    with pytest.raises(ValueError, match="nonzero"):
        replace(leg, quantity=Decimal("0"))

    unavailable = MarginEstimate(
        "other", candidate, NOW, unavailable_reason="No binding"
    )
    assert unavailable.initial_change is None
    with pytest.raises(ValueError, match="cannot report amounts"):
        replace(unavailable, currency="USD", initial_change=Decimal(0))
