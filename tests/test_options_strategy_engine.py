"""Sanitized and synthetic tests of the read-only strategy path."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from backend.markets.options.chain_collection import (
    ChainListings,
    OptionChainScan,
    QuoteBatch,
)
from backend.markets.options.domain import (
    ContractMapping,
    OptionChain,
    OptionContract,
    OptionGreeks,
    OptionQuote,
    ProviderReference,
    StrategyLeg,
    Underlying,
)
from backend.markets.options.ibkr_chain import normalize_quote
from backend.markets.options.providers import ProviderCapabilities
from backend.markets.options.strategies.__main__ import parse_preset, serialize
from backend.markets.options.strategies.config import (
    MODES,
    Pricing,
    StrategyRules,
    strategy_rules,
)
from backend.markets.options.strategies.economics import payoff
from backend.markets.options.strategies.engine import StrategyEngine
from backend.markets.options.strategies.history import (
    ResearchContext,
)
from backend.markets.options.strategies.research import volatility_context
from backend.markets.options.strategies.scan import (
    InstrumentSelection,
    ScanConfig,
    ScanInstrument,
    StrategyScanner,
)
from backend.markets.options.volatility.observations import (
    VolatilityObservation,
    VolatilitySeries,
)
from backend.markets.options.volatility.service import (
    HistoricalVolatility,
    window_start,
)
from backend.markets.options.volatility.sessions import Sessions
from backend.markets.options.volatility.universe import Target

AS_OF = datetime(2026, 8, 6, 18, tzinfo=UTC)
TODAY = AS_OF.date()
STOCK = Underlying("stock", "synthetic")
FUTURE = Underlying("future", "CL:202611")


def option(right, strike, *, dte=35, underlying=STOCK, multiplier=100, **terms):
    contract = OptionContract(
        underlying,
        "OPRA" if underlying == STOCK else "NYMEX",
        "AAPL" if underlying == STOCK else "LO",
        TODAY + timedelta(days=dte),
        Decimal(str(strike)),
        right,
        Decimal(multiplier),
        "USD",
        "USD",
        "american",
        "physical",
        "USD",
        f"{multiplier}-standard-shares"
        if underlying == STOCK
        else "one-underlying-futures-contract",
    )
    return replace(contract, **terms)


def quote(right, strike, mark, *, dte=35, delta=0.25, iv=0.40, spread=0, **terms):
    contract = option(right, strike, dte=dte, **terms)
    return OptionQuote(
        contract,
        "fixture",
        AS_OF,
        AS_OF,
        float(Decimal(str(mark)) - Decimal(str(spread))),
        float(Decimal(str(mark)) + Decimal(str(spread))),
        volume=10,
        open_interest=200,
        greeks=OptionGreeks(
            iv, delta if right == "C" else -delta, 0.02, -0.04, 0.1, source="model"
        ),
        market_data="live",
        underlying_price=100,
    )


def chain(*quotes, unquoted=(), price=100):
    return OptionChain(
        quotes[0].contract.underlying,
        "fixture",
        AS_OF,
        tuple(q.contract for q in quotes) + tuple(unquoted),
        tuple(quotes),
        price,
    )


def only(engine, mode, rules=None):
    rows = engine.evaluate(mode, rules).candidates
    assert len(rows) == 1
    return rows[0]


def test_inventory_is_the_35_selectable_boris_routes():
    expected = """
        naked_put credit_put credit_call short_strangle short_straddle iron_condor
        naked_call long_call long_put overpriced_options debit_call debit_put
        long_strangle long_straddle put_call_ratio calendar_call calendar_put
        double_calendar ratio_calendar_call ratio_calendar_put reverse_calendar_call
        reverse_calendar_put diagonal_call diagonal_put calendar_straddle diagonal_butterfly
        ratio_spread_call ratio_spread_put ratio_backspread_call ratio_backspread_put
        butterfly_call butterfly_put short_butterfly_call short_butterfly_put iron_butterfly
    """.split()
    assert set(MODES) == set(expected)
    assert {key for key, mode in MODES.items() if mode.diagnostic} == {
        "overpriced_options",
        "put_call_ratio",
    }


def test_default_credit_width_screen_and_exact_cash_greeks_and_risk():
    marks = [quote("C", 110, 9.2, spread=0.2), quote("C", 125, 3.2, spread=0.2)]
    result = only(StrategyEngine(chain(*marks), TODAY), "credit_call")
    assert result.days_to_expiration == 35
    assert result.quotes == tuple(marks)
    assert result.premium.midpoint == Decimal(600)
    assert result.premium.bid_ask == Decimal(560)
    assert result.payoff.max_profit == Decimal(600)
    assert result.payoff.max_loss == Decimal(900)
    assert result.payoff.breakevens == (Decimal(116),)
    assert result.natural_payoff.max_loss == Decimal(940)
    assert result.credit_on_width == Decimal(".4")
    assert result.return_on_risk == Decimal(2) / 3
    assert result.greeks.delta == 0
    assert result.greeks.rho is None


def test_exact_futures_delivery_uses_economic_wing_width_and_signed_tail():
    short = quote("P", 66, 1.0, underlying=FUTURE, multiplier=1000)
    long = quote("P", 64, 0.30, underlying=FUTURE, multiplier=1000)
    other_delivery = replace(
        long.contract, underlying=Underlying("future", "CL:202612")
    )
    result = only(StrategyEngine(chain(short, long, price=70), TODAY), "credit_put")
    assert result.premium.midpoint == 700
    assert result.payoff.max_loss == 1300
    assert result.payoff.breakevens == (Decimal("65.3"),)
    naked = payoff((StrategyLeg(short.contract, Decimal(-1)),), Decimal(1000))
    assert naked.unbounded_loss and naked.max_loss is None
    assert (
        payoff(
            (
                StrategyLeg(short.contract, Decimal(1)),
                StrategyLeg(other_delivery, Decimal(-1)),
            ),
            Decimal(0),
        ).kind
        == "unsupported_terms"
    )


@pytest.mark.parametrize(
    "right,strikes,entry,max_profit,max_loss,roots",
    [
        ("C", (90, 100, 120), -2, 8, 12, (92, 108)),
        ("P", (80, 100, 110), -2, 8, 12, (92, 108)),
        ("C", (90, 100, 110), -2, 8, 2, (92, 108)),
        ("P", (90, 100, 110), -2, 8, 2, (92, 108)),
        ("C", (90, 100, 115), 1, 11, 4, (111,)),
        ("P", (85, 100, 110), 1, 11, 4, (89,)),
    ],
)
def test_boris_butterfly_fixture_economics(
    right, strikes, entry, max_profit, max_loss, roots
):
    legs = tuple(
        StrategyLeg(option(right, k), Decimal(n)) for k, n in zip(strikes, (1, -2, 1))
    )
    long = payoff(legs, Decimal(entry * 100))
    short = payoff(
        tuple(replace(leg, quantity=-leg.quantity) for leg in legs),
        Decimal(-entry * 100),
    )
    assert (long.max_profit, long.max_loss, long.breakevens) == (
        max_profit * 100,
        max_loss * 100,
        roots,
    )
    assert (short.max_profit, short.max_loss, short.breakevens) == (
        max_loss * 100,
        max_profit * 100,
        roots,
    )


def test_weighted_legs_and_payoff_domain():
    parts = (
        StrategyLeg(option("C", 100, multiplier=100), Decimal(1)),
        StrategyLeg(
            option("C", 110, multiplier=50, deliverable="100-standard-shares"),
            Decimal(-2),
        ),
    )
    assert payoff(parts, Decimal(-300)).kind == "unsupported_terms"
    euro = replace(option("P", 105), strike_currency="EUR")
    assert (
        payoff((StrategyLeg(euro, Decimal(1)),), Decimal(-200)).kind
        == "unsupported_terms"
    )
    naked_put = payoff((StrategyLeg(option("P", 90), Decimal(-2)),), Decimal(200))
    assert naked_put.max_loss == 17800 and naked_put.breakevens == (89,)
    naked_call = payoff((StrategyLeg(option("C", 105), Decimal(-2)),), Decimal(200))
    assert naked_call.unbounded_loss and naked_call.breakevens == (106,)
    flat = payoff((StrategyLeg(option("C", 105), Decimal(1)),), Decimal(0))
    assert flat.zero_intervals == ((Decimal(0), Decimal(105)),)


SCENARIOS = {
    "naked": ([("first", 110, 3, 35)], (-1,), 300),
    "long": ([("first", 105, 3, 60)], (1,), -300),
    "credit": ([("first", 105, 3, 35), ("first", 110, 1, 35)], (-1, 1), 200),
    "debit": ([("first", 105, 3, 35), ("first", 110, 1, 35)], (1, -1), -200),
    "ratio_spread": ([("first", 105, 3, 35), ("first", 110, 2, 35)], (1, -2), 100),
    "ratio_backspread": ([("first", 105, 4, 60), ("first", 110, 1, 60)], (-1, 2), 200),
    "butterfly": (
        [("first", 90, 6, 35), ("first", 100, 4, 35), ("first", 110, 3, 35)],
        (1, -2, 1),
        -100,
    ),
    "short_butterfly": (
        [("first", 90, 6, 35), ("first", 100, 4, 35), ("first", 110, 3, 35)],
        (-1, 2, -1),
        100,
    ),
    "long_straddle": ([("P", 100, 3, 60), ("C", 100, 4, 60)], (1, 1), -700),
    "short_straddle": ([("P", 100, 3, 35), ("C", 100, 4, 35)], (-1, -1), 700),
    "long_strangle": ([("P", 95, 2, 60), ("C", 105, 3, 60)], (1, 1), -500),
    "short_strangle": ([("P", 95, 2, 35), ("C", 105, 3, 35)], (-1, -1), 500),
    "iron_condor": (
        [("P", 90, 1, 35), ("P", 95, 3, 35), ("C", 105, 4, 35), ("C", 115, 1, 35)],
        (1, -1, -1, 1),
        500,
    ),
    "iron_butterfly": (
        [("P", 90, 1, 35), ("P", 100, 4, 35), ("C", 100, 4, 35), ("C", 110, 1, 35)],
        (1, -1, -1, 1),
        600,
    ),
    "calendar": ([("first", 115, 3, 35), ("first", 115, 5, 180)], (-1, 1), -200),
    "ratio_calendar": ([("first", 110, 3, 35), ("first", 110, 5, 180)], (-2, 1), 100),
    "reverse_calendar": ([("first", 110, 3, 35), ("first", 110, 7, 180)], (1, -1), 400),
    "diagonal": ([("first", 120, 3, 35), ("first", 105, 5, 180)], (-1, 1), -200),
    "double_calendar": (
        [("P", 85, 3, 35), ("C", 115, 3, 35), ("P", 85, 5, 180), ("C", 115, 5, 180)],
        (-1, -1, 1, 1),
        -400,
    ),
    "calendar_straddle": (
        [("P", 100, 4, 35), ("C", 100, 4, 35), ("P", 100, 5, 60), ("C", 100, 5, 60)],
        (-1, -1, 1, 1),
        -200,
    ),
    "diagonal_butterfly": (
        [("P", 100, 6, 35), ("C", 100, 6, 35), ("P", 95, 3, 60), ("C", 105, 3, 60)],
        (-1, -1, 1, 1),
        600,
    ),
}


def fixture_quote(spec, mode):
    right, strike, mark, dte = spec
    if right == "first":
        right = mode.right
        if right == "P" and mode.family not in {"butterfly", "short_butterfly"}:
            strike = 200 - strike
    # The reversal has richer far volatility, the diagonal has richer near IV
    # and a higher-delta far leg.
    iv = 0.45 if mode.family == "reverse_calendar" and dte == 180 else 0.4
    dt = 0.45 if mode.family == "diagonal" and dte == 180 else 0.25
    return quote(right, strike, mark, dte=dte, delta=dt, iv=iv)


@pytest.mark.parametrize(
    "name", [name for name, mode in MODES.items() if not mode.diagnostic]
)
def test_each_trade_mode_builds_its_normalized_leg_structure(name):
    mode = MODES[name]
    specs, quantities, cash = SCENARIOS[mode.family]
    rules = StrategyRules(
        min_dte=mode.rules.min_dte,
        max_dte=mode.rules.max_dte,
        far_min_dte=mode.rules.far_min_dte,
        far_max_dte=mode.rules.far_max_dte,
        premium_side=mode.rules.premium_side,
        min_width=1,
        max_width=15,
        limit=1,
    )
    row = only(
        StrategyEngine(chain(*(fixture_quote(spec, mode) for spec in specs)), TODAY),
        name,
        rules,
    )
    assert tuple(leg.quantity for leg in row.candidate.legs) == quantities
    assert row.premium.midpoint == cash
    assert row.premium.bid_ask == cash
    if mode.rules.far_min_dte:
        assert row.payoff.kind == "different_expirations"
        assert row.payoff.max_profit is row.payoff.max_loss is None
        assert not row.payoff.breakevens
    else:
        assert row.payoff.kind == "expiration"


def test_midpoint_cannot_be_substituted_for_crossing_or_mislabelled_as_live():
    buy = quote("C", 105, 2, dte=60, spread=1)
    sell = quote("C", 110, 1, dte=60, spread=0.5)
    fixture = chain(buy, sell)
    spec = dict(min_dte=46, max_dte=90, premium_side="debit", max_debit=150)
    assert (
        only(
            StrategyEngine(fixture, TODAY), "debit_call", StrategyRules(**spec)
        ).premium.midpoint
        == -100
    )
    assert (
        not StrategyEngine(fixture, TODAY)
        .evaluate("debit_call", StrategyRules(**spec, pricing=Pricing.NATURAL))
        .candidates
    )
    crossed = chain(replace(buy, bid=4))
    assert not StrategyEngine(crossed, TODAY).evaluate("long_call").candidates
    sided = chain(replace(buy, bid=None))
    result = only(
        StrategyEngine(sided, TODAY),
        "long_call",
        StrategyRules(
            min_dte=46,
            max_dte=90,
            pricing=Pricing.NATURAL,
        ),
    )
    assert result.premium.midpoint is None and result.premium.bid_ask == -300
    delayed = chain(replace(buy, market_data="delayed"))
    assert (
        not StrategyEngine(delayed, TODAY)
        .evaluate("long_call", StrategyRules(min_dte=46, max_dte=90, live_only=True))
        .candidates
    )
    stale = chain(replace(buy, tick_at=AS_OF - timedelta(minutes=5)))
    assert (
        not StrategyEngine(stale, TODAY)
        .evaluate(
            "long_call", StrategyRules(min_dte=46, max_dte=90, max_quote_age_seconds=60)
        )
        .candidates
    )


def test_currency_series_and_missing_quotes():
    short = quote("C", 110, 9)
    wing = quote("C", 125, 3)
    invalid = replace(wing, contract=replace(wing.contract, series="different"))
    result = StrategyEngine(
        chain(short, invalid, unquoted=(wing.contract,)), TODAY
    ).evaluate("credit_call")
    assert not result.candidates
    eur = replace(
        short,
        contract=replace(
            short.contract,
            quote_currency="EUR",
            settlement_currency="EUR",
            strike_currency="EUR",
        ),
    )
    assert (
        not StrategyEngine(chain(eur, wing), TODAY).evaluate("credit_call").candidates
    )
    naked = StrategyEngine(chain(eur), TODAY).evaluate("naked_call")
    assert not naked.candidates
    assert naked.issues == ("Cash filters require quotes in USD",)
    rules = strategy_rules("naked_call", cash_currency="EUR")
    assert (
        only(StrategyEngine(chain(eur), TODAY), "naked_call", rules).premium.currency
        == "EUR"
    )


def test_overpriced_model_bid_edge_with_hedge_and_volume_coverage():
    short = replace(
        quote("C", 110, 7.5, spread=0.5),
        model_price=5,
        model_implied_volatility=0.25,
        bid_implied_volatility=0.4,
    )
    wing = replace(
        quote("C", 115, 2, spread=0.25),
        model_price=2.5,
        model_implied_volatility=0.25,
        bid_implied_volatility=0.25,
    )
    put = replace(quote("P", 95, 2), volume=30)
    fixture = chain(short, wing, put, unquoted=(option("P", 90),))
    engine = StrategyEngine(fixture, TODAY)
    evaluation = engine.evaluate("overpriced_options")
    assert not evaluation.candidates
    (edge,) = evaluation.overpriced
    assert edge.net_edge == 198
    assert edge.hedge.net_edge == 221
    assert edge.hedge.max_loss == 25
    ratio = engine.evaluate("put_call_ratio").put_call
    assert ratio.ratio == Decimal("1.5")
    assert (
        ratio.observed_puts,
        ratio.listed_puts,
        ratio.observed_calls,
        ratio.listed_calls,
    ) == (1, 2, 2, 2)
    zero_call = (
        StrategyEngine(chain(replace(short, volume=0), put), TODAY)
        .evaluate("put_call_ratio")
        .put_call
    )
    assert zero_call.call_volume == 0 and zero_call.ratio is None


def test_provider_boundary_normalizes_model_and_underlying_marks():
    raw = dict(
        bid=7.0,
        ask=8.0,
        marketDataType=3,
        modelGreeks=dict(optPrice=5.0, impliedVol=0.25, undPrice=101.2, delta=0.25),
        bidGreeks=dict(impliedVol=0.4),
    )
    normalized = normalize_quote(
        option("C", 110),
        SimpleNamespace(raw=raw, captured_at=AS_OF, last_tick_at=AS_OF.isoformat()),
    )
    assert (
        normalized.model_price,
        normalized.model_implied_volatility,
        normalized.bid_implied_volatility,
    ) == (5, 0.25, 0.4)
    assert normalized.underlying_price == 101.2
    fixture = replace(
        chain(quote("C", 110, 3)),
        provider="ibkr",
        contracts=(normalized.contract,),
        quotes=(normalized,),
        underlying_price=None,
    )
    row = only(StrategyEngine(fixture, TODAY), "naked_call")
    assert row.underlying_price == Decimal("101.2") and row.market_data == ("delayed",)


def test_shared_volatility_service_supplies_rank_percentile_and_realized():
    sessions = Sessions("24/7", timezone="UTC")
    last = sessions.latest(AS_OF)
    series = VolatilitySeries(
        STOCK, "fixture", "implied", "native_atm", "synthetic", 30
    )
    days = sessions.dates(window_start(last, 1), last)
    closes = {day: (100, 110, 95)[i % 3] for i, day in enumerate(days)}
    observed = [
        VolatilityObservation(series, day, AS_OF, 0.2 + i / 100)
        for i, day in enumerate(days)
    ]
    # An edition first available later must have no effect.
    observed += [
        VolatilityObservation(series, last, AS_OF + timedelta(seconds=1), 0.01)
    ]
    service = object.__new__(HistoricalVolatility)
    service.series = lambda _: [series]
    service.volatility_history = lambda *_args, **_kwargs: observed
    config = ScanConfig(
        (InstrumentSelection("stock:synthetic"),),
        volatility_lookback="1M",
        rv_returns=2,
    )
    context = volatility_context(
        service, Target(STOCK, sessions, ()), STOCK, closes, config, AS_OF
    )
    assert context.series == series and context.rank == 100
    assert context.percentile > 98 and context.realized > 0
    row = quote("C", 110, 5, dte=60)
    rules = strategy_rules("long_call", min_iv_rank=90, min_realized_volatility=0.01)
    assert (
        StrategyEngine(chain(row), TODAY, ResearchContext(context))
        .evaluate("long_call", rules)
        .candidates
    )
    assert not StrategyEngine(chain(row), TODAY).evaluate("long_call", rules).candidates


class FakeProvider:
    def __init__(self, rows, cancel=None):
        self.rows = rows
        self.discovery = []
        self.requests = []
        self.cancel = cancel

    def capabilities(self, underlying):
        return ProviderCapabilities(True, frozenset({"bid", "ask"}))

    def discover_options(self, underlying, filters, deadline):
        self.discovery.append(filters)
        return ChainListings(
            tuple(
                ContractMapping(
                    row.contract, ProviderReference("fixture", "key", str(i))
                )
                for i, row in enumerate(self.rows)
                if filters.matches(row.contract)
            )
        )

    def quote_options(self, mappings, deadline):
        self.requests.append(mappings)
        if self.cancel:
            self.cancel()
        deadline.remaining()
        return QuoteBatch(
            tuple(self.rows[int(mapping.reference.value)] for mapping in mappings)
        )


def scanner_for(provider, *, history=lambda *_: ResearchContext()):
    return StrategyScanner(
        lambda _: ScanInstrument(STOCK, ZoneInfo("UTC")),
        lambda config, check: OptionChainScan(
            {"fixture": provider},
            timeout_seconds=config.timeout_seconds,
            check_cancel=check,
        ),
        history,
        clock=lambda: AS_OF,
    )


def test_scan_reuses_one_collection_pushes_expiry_union_and_reports_progress():
    near = quote("C", 115, 3)
    middle = quote("C", 115, 4, dte=110)
    far = quote("C", 115, 5, dte=180)
    collector = FakeProvider((near, middle, far))
    config = parse_preset(
        {
            "instruments": [
                {"key": "stock:synthetic", "min_strike": "110", "max_strike": "120"}
            ],
            "strategies": ["calendar_call", "naked_call"],
            "provider": "fixture",
        }
    )
    events = []
    calls = []
    scanner = scanner_for(
        collector, history=lambda *args: calls.append(args) or ResearchContext()
    )
    # The collection clock is live. Keep the synthetic capture cutoff deterministic.
    from unittest.mock import patch

    with patch("backend.markets.options.chain_collection.datetime") as clock:
        clock.now.return_value = AS_OF
        result = scanner.scan(config, on_progress=events.append)
    assert result.status == "complete"
    assert len(collector.requests) == len(collector.discovery) == len(calls) == 1
    assert collector.discovery[0].rights == {"C"}
    assert len(collector.requests[0]) == 2 and not collector.discovery[0].matches(
        middle.contract
    )
    assert [row.candidate.strategy for row in result.candidates] == [
        "calendar_call",
        "naked_call",
    ]
    assert [event.stage for event in events] == [
        "resolving",
        "collecting",
        "evaluating",
        "evaluating",
        "complete",
    ]
    assert '"rank' in serialize(result)


def test_scan_uses_exact_underlying_snapshot_when_option_quotes_omit_spot(monkeypatch):
    from unittest.mock import Mock

    call = replace(quote("C", 125, 3.0), underlying_price=None, greeks=None)
    provider = FakeProvider((call,))
    provider.underlying_reference_price = Mock(return_value=100)
    config = parse_preset(
        {
            "instruments": ["stock:synthetic"],
            "strategies": ["naked_call"],
            "provider": "fixture",
            "overrides": {"naked_call": {"select_by": "either"}},
        }
    )
    clock = Mock()
    clock.now.return_value = AS_OF
    monkeypatch.setattr("backend.markets.options.chain_collection.datetime", clock)

    result = scanner_for(provider).scan(config)

    assert len(result.candidates) == 1
    assert result.candidates[0].underlying_price == 100
    assert result.candidates[0].price_source == "chain"
    provider.underlying_reference_price.assert_called_once()
    assert provider.underlying_reference_price.call_args.args[0] == call.contract


def test_cancellation_inside_provider_collection_keeps_results_ephemeral():
    stopped = False

    def cancel():
        nonlocal stopped
        stopped = True

    provider = FakeProvider((quote("C", 115, 3),), cancel)
    config = ScanConfig(
        (InstrumentSelection("stock:synthetic"),), ("naked_call",), provider="fixture"
    )
    events = []
    result = scanner_for(provider).scan(
        config, on_progress=events.append, cancelled=lambda: stopped
    )
    assert (
        result.status == "cancelled"
        and not result.instruments
        and not result.candidates
    )
    assert events[-1].stage == "cancelled"


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_dte": 50},
        {"min_width": 8, "max_width": 6},
        {"max_delta": 2},
        {"size": 1.5},
        {"min_iv_rank": 101},
        {"cash_currency": "usd"},
        {"pricing": "ask"},
        {"far_min_dte": 50},
        {"min_credit": float("nan")},
    ],
)
def test_validates_overrides(overrides):
    with pytest.raises(ValueError):
        strategy_rules("credit_put", **overrides)


def test_reverse_calendar_uses_far_bid_and_near_ask_for_its_edge():
    near = quote("C", 110, 3.5, spread=1.5, iv=0.9)
    far = quote("C", 110, 8, dte=180, spread=1, iv=0.95)
    engine = StrategyEngine(chain(near, far), TODAY)
    assert not engine.evaluate("reverse_calendar_call").candidates
    rules = strategy_rules("reverse_calendar_call", min_price_ratio=1.4)
    result = only(engine, "reverse_calendar_call", rules)
    assert result.price_ratio == Decimal("1.4")
    assert result.premium.midpoint == 450 and result.premium.bid_ask == 200
    assert result.payoff.kind == "different_expirations"


def test_ratio_and_size_overrides_scale_all_legs_and_payoff():
    near = quote("C", 105, 5)
    far = quote("C", 110, 2)
    rules = strategy_rules("ratio_spread_call", ratio=3, size=2, min_credit=None)
    row = only(StrategyEngine(chain(near, far), TODAY), "ratio_spread_call", rules)
    assert [leg.quantity for leg in row.candidate.legs] == [2, -6]
    assert row.greeks.delta == -100 and row.premium.midpoint == 200
    assert row.payoff.unbounded_loss and row.payoff.max_profit == 1200
    assert row.payoff.breakevens == (113,)


def test_preset_keeps_boris_regime_thresholds_and_explicit_overrides():
    config = parse_preset(
        {
            "instruments": ["stock:synthetic"],
            "volatility_regime": "low_iv",
            "strategies": ["credit_put", "iron_condor"],
            "overrides": {"iron_condor": {"min_credit": 100}},
        }
    )
    assert config.rules_for("credit_put").min_credit_on_width == 0.25
    assert config.rules_for("iron_condor").min_credit_on_width == 0.30
    assert config.rules_for("iron_condor").min_credit == 100


def test_strategy_sampling_allocates_budget_to_target_delta_and_put_wings():
    from backend.markets.options.ibkr_chain import sample_equity_templates
    from backend.markets.options.strategies.scan import chain_filter

    selection = InstrumentSelection("stock:synthetic", max_strike=Decimal("101"))
    config = ScanConfig(
        (selection,),
        strategies=("naked_put", "credit_put"),
        overrides={
            "naked_put": strategy_rules("naked_put", min_delta=0.20, max_delta=0.30),
            "credit_put": strategy_rules(
                "credit_put", min_delta=0.20, max_delta=0.30, min_width=2
            ),
        },
    )
    filters = chain_filter(config, selection, TODAY)
    expiry = TODAY + timedelta(days=35)
    templates = {
        (STOCK, "AAPL", expiry.strftime("%Y%m%d"), Decimal(strike), "P"): None
        for strike in range(60, 102)
    }
    strikes = [
        key[3]
        for key in sample_equity_templates(templates, filters, Decimal(100), 0.30, 8)
    ]
    assert len(strikes) == 8
    assert min(strikes) <= 93 <= max(strikes) < 100
    assert (
        config.timeout_seconds
        < ScanConfig((selection, InstrumentSelection("stock:other"))).timeout_seconds
    )


def test_delta_mode_requires_reported_delta_when_bounds_are_set():
    from backend.markets.options.strategies.selection import selected

    put = replace(quote("P", 85, 2), greeks=None)
    rules = strategy_rules("naked_put", min_otm=0.10)
    assert not selected(put, Decimal(100), rules)
    assert selected(put, Decimal(100), replace(rules, select_by="either"))
