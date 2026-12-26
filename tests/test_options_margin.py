from contextlib import contextmanager
from copy import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from ib_async import IB, LimitOrder, Option
import pytest

from backend.markets.options import saxo_chain
from backend.markets.options.chain_collection import (
    ChainListings,
    OptionChainScan,
    QuoteBatch,
    ScanDeadline,
)
from backend.markets.options.domain import (
    ContractMapping,
    MarginEstimate,
    MarginOrder,
    OptionContract,
    OptionGreeks,
    OptionQuote,
    ProviderReference,
    StrategyCandidate,
    StrategyLeg,
    Underlying,
)
from backend.markets.options.ibkr_margin import IbkrMarginEstimator, IbkrPreviewGateway
from backend.markets.options.margin import (
    FXRate,
    MarginConfig,
    MarginFilter,
    MarginSession,
    exact_mapping,
)
from backend.markets.options.margin_scan import scan_short_options
from backend.markets.options.providers import (
    CollectionUnavailable,
    ProviderCapabilities,
    ScanCancelled,
)
from backend.markets.options.readonly import ReadOnlyViolation, harden
from backend.markets.options.saxo_margin import SaxoMarginEstimator, parse_precheck
from backend.markets.options.strategies.__main__ import parse_preset
from backend.markets.options.strategies.history import ResearchContext
from backend.markets.options.strategies.scan import ScanInstrument, StrategyScanner

D = Decimal
NOW = datetime(2026, 8, 4, 18, tzinfo=UTC)
TODAY = NOW.date()
EXPIRY = TODAY + timedelta(days=35)
STOCK = Underlying("stock", "synthetic")


def contract(right="P", strike=100, **terms):
    listed = OptionContract(
        STOCK,
        "OPRA",
        "SYNTH",
        EXPIRY,
        D(strike),
        right,
        D(100),
        "USD",
        "USD",
        "american",
        "physical",
        "USD",
        "100-standard-shares",
    )
    return replace(listed, **terms)


def order(*legs, name="synthetic"):
    strategy = StrategyCandidate(
        name, tuple(StrategyLeg(listed, D(size)) for listed, size, _ in legs)
    )
    return MarginOrder(strategy, tuple(D(price) for _, _, price in legs))


class Preview:
    def __init__(self, broker="test", *, currency="USD", initial=D(500), **fields):
        self.broker = broker
        self.currency = currency
        self.initial = initial
        self.fields = fields
        self.orders = []

    def supports_margin(self, request):
        return True

    def estimate_margin(self, request, *, deadline):
        deadline.remaining()
        self.orders.append(request)
        return MarginEstimate(
            self.broker,
            request.candidate,
            NOW,
            self.currency,
            self.initial,
            D(325),
            method="synthetic_preview",
            **self.fields,
        )


def test_theoretical_cash_secured_put_and_bounded_vertical_use_different_capital():
    provider = Preview()
    session = MarginSession(MarginConfig(), {"test": provider})
    put = session.compare(order((contract(), -2, "2.50")), TODAY)
    assert put.premium == 500
    assert put.theoretical_maximum_loss == 19500
    assert put.theoretical_capital_requirement == 20000
    assert put.theoretical_basis == "gross_cash_secured_strike"
    assert put.theoretical.return_on_margin == D("0.025")
    assert put.theoretical.annualized_return_on_margin == D("0.025") * 365 / 35
    assert put.return_basis == "gross_premium_credit"
    assert put.brokers == ()

    vertical = session.compare(
        order((contract(), -2, "2.50"), (contract(strike=95), 2, "1.25")), TODAY
    )
    assert vertical.premium == 250
    assert (
        vertical.theoretical_maximum_loss
        == vertical.theoretical_capital_requirement
        == 750
    )
    assert vertical.theoretical.return_on_margin == D(250) / 750
    assert vertical.return_basis == "maximum_expiration_profit"
    assert provider.orders == []


def test_automatic_routes_uncovered_risk_and_comparison_previews_atomic_strategy():
    provider = Preview()
    vertical = order((contract(), -2, "2.50"), (contract(strike=95), 2, "1.25"))
    short_call = order((contract("C"), -2, "2.50"))
    calendar = order(
        (contract(), -1, "2.50"),
        (contract(expiration=EXPIRY + timedelta(days=28)), 1, "3.25"),
    )
    auto = MarginSession(MarginConfig("automatic", ("test",)), {"test": provider})
    assert auto.compare(vertical, TODAY).selected_method == "theoretical"
    assert not provider.orders
    call = auto.compare(short_call, TODAY)
    assert (
        call.loss_status == "unbounded" and call.theoretical_capital_requirement is None
    )
    assert call.brokers[0].comparison.return_on_margin == 1
    assert (
        auto.compare(calendar, TODAY).brokers[0].comparison.annualized_return_on_margin
        is None
    )

    compare = MarginSession(
        MarginConfig("broker_comparison", ("test",)), {"test": provider}
    )
    assert compare.compare(vertical, TODAY).brokers[0].estimate.initial_change == 500
    assert provider.orders == [short_call, calendar, vertical]


def test_currency_conversion_preserves_reported_money_and_requires_known_pair():
    fx = FXRate("USD", "EUR", D("0.80"), "test closing FX")
    usd = Preview("usd")
    eur = Preview(
        "eur",
        currency="EUR",
        initial=D(400),
        account_currency="EUR",
        instrument_to_account_rate=D("0.79"),
    )
    gbp = Preview(
        "gbp",
        currency="GBP",
        initial=D(400),
        account_currency="CHF",
        instrument_to_account_rate=D("0.9"),
    )
    session = MarginSession(
        MarginConfig("broker_comparison", ("usd", "eur", "gbp"), fx_rates=(fx,)),
        {"usd": usd, "eur": eur, "gbp": gbp},
    )
    trade = order((contract(), -1, "2.50"))
    a, b, c = session.compare(trade, TODAY).brokers
    assert a.comparison.initial_capital == b.comparison.initial_capital == 500
    assert a.comparison.return_on_margin == b.comparison.return_on_margin == D("0.5")
    assert b.comparison.maintenance_impact == D("406.25")
    assert b.comparison.fx_rates == (fx,)
    assert b.estimate.currency == b.estimate.account_currency == "EUR"
    assert b.estimate.initial_change == 400
    assert b.estimate.instrument_to_account_rate == D("0.79")
    assert c.estimate.initial_change == 400 and c.estimate.currency == "GBP"
    assert c.comparison.initial_capital is c.comparison.return_on_margin is None

    broker_fx = MarginSession(
        MarginConfig("broker_comparison", ("eur",), "EUR"), {"eur": eur}
    )
    result = broker_fx.compare(trade, TODAY).brokers[0].comparison
    assert result.return_numerator == D("197.5")
    assert result.return_on_margin == D("0.49375")
    assert [rate.source for rate in result.fx_rates] == ["eur"]


def test_preview_cache_failure_isolation_budget_and_filtering():
    class Failing(Preview):
        def estimate_margin(self, *_args, **_kwargs):
            raise RuntimeError("sensitive provider message")

    bad = Failing("bad")
    good = Preview("good", initial=D("-50"), incremental_initial=D("-50"))
    config = MarginConfig(
        "broker_comparison",
        ("bad", "good"),
        "USD",
        filters=MarginFilter(max_initial_capital=D(1000), broker="good"),
        preview_limit_per_broker=1,
    )
    session = MarginSession(config, {"bad": bad, "good": good})
    trade = order((contract(), -1, "2.50"))
    result = session.compare(trade, TODAY)
    assert (
        result.brokers[0].estimate.unavailable_reason == "Broker margin preview failed"
    )
    assert result.brokers[1].estimate.incremental_initial == -50
    assert result.brokers[1].comparison.return_on_margin is None
    assert session.passes_filters(result)
    alias = replace(trade, candidate=replace(trade.candidate, strategy="alias"))
    assert (
        session.compare(alias, TODAY).brokers[1].estimate.candidate == alias.candidate
    )
    assert good.orders == [trade]
    changed = replace(trade, limit_prices=(D("2.55"),))
    assert (
        "budget"
        in session.compare(changed, TODAY).brokers[1].estimate.unavailable_reason
    )
    with pytest.raises(ScanCancelled):
        MarginSession(
            config, {"bad": bad}, check=lambda: (_ for _ in ()).throw(ScanCancelled())
        ).compare(trade, TODAY)


class Listings:
    def __init__(self, broker, *rows):
        self.broker = broker
        self.rows = rows
        self.filters = []

    def capabilities(self, underlying):
        return ProviderCapabilities(True, frozenset({"bid", "ask"}))

    def discover_options(self, underlying, filters, deadline):
        deadline.remaining()
        self.filters.append(filters)
        return ChainListings(
            tuple(
                ContractMapping(
                    listed, ProviderReference(self.broker, namespace, str(key))
                )
                for listed, namespace, key in self.rows
            )
        )


@pytest.mark.parametrize(
    "difference",
    [
        {"expiration": EXPIRY + timedelta(days=1)},
        {"underlying": Underlying("stock", "other")},
        {"venue": "OTHER"},
        {"series": "AM"},
        {"exercise_style": "european"},
        {"settlement": "cash"},
        {"strike": D(101)},
        {"right": "C"},
        {"multiplier": D(50)},
        {"strike_currency": "CAD"},
        {"quote_currency": "CAD"},
        {"settlement_currency": "CAD"},
        {"deliverable": "adjusted"},
    ],
)
def test_contract_matching_rejects_nonidentical_listings(difference):
    requested = contract()
    provider = Listings("saxo", (replace(requested, **difference), "uic", 17))
    with pytest.raises(CollectionUnavailable, match="no unambiguous exact listing"):
        exact_mapping(provider, "saxo", requested, ScanDeadline(2))
    match = provider.filters[0]
    assert match.first_expiry == match.last_expiry == requested.expiration
    assert match.min_strike == match.max_strike == requested.strike


def test_contract_matching_rejects_two_distinct_references_and_reverse_conflict():
    listed = contract()
    for rows in (
        ((listed, "uic", 17), (listed, "uic", 18)),
        ((listed, "uic", 17), (contract(strike=99), "uic", 17)),
    ):
        with pytest.raises(CollectionUnavailable, match="Ambiguous"):
            exact_mapping(Listings("saxo", *rows), "saxo", listed, ScanDeadline(2))


def test_broker_adapters_share_contract_side_quantity_and_limit_price():
    listed = contract()
    trade = order((listed, -2, "1.30"))
    ib = Listings("ibkr", (listed, "con_id", 117))
    ib.registered = {
        ProviderReference("ibkr", "con_id", "117"): SimpleNamespace(conId=117)
    }
    saxo = Listings("saxo", (listed, "uic", 418))

    class Saxo:
        account_key = "synthetic"
        submitted = []

        def account_details(self, deadline):
            return {"AccountKey": self.account_key, "Currency": "EUR"}

        def precheck_option(self, **params):
            self.submitted.append(params)
            return {
                "PreCheckResult": "Ok",
                "MarginImpactBuySell": {
                    "Currency": "EUR",
                    "InitialMarginSell": 1320,
                    "MaintenanceMarginSell": 889,
                    "InitialMarginBuy": 0,
                    "MarginSell": 890,
                },
                "InstrumentToAccountConversionRate": 0.8,
            }

    class IBKR:
        submitted = []

        def preview_option(self, instrument, **params):
            self.submitted.append((instrument, params))
            return SimpleNamespace(
                initMarginChange="1750", maintMarginChange="1000"
            ), "USD"

    saxo.client = Saxo()
    ibkr = IBKR()

    @contextmanager
    def gateway(deadline, *, preview_factory):
        assert preview_factory is IbkrPreviewGateway
        yield ibkr

    ib._gateway = gateway
    session = MarginSession(
        MarginConfig("broker_comparison", ("ibkr", "saxo")),
        {"saxo": SaxoMarginEstimator(saxo), "ibkr": IbkrMarginEstimator(ib)},
    )
    result = session.compare(trade, TODAY)
    assert ib.filters == saxo.filters
    assert ibkr.submitted[0][0].conId == 117
    assert ibkr.submitted[0][1]["quantity"] == -2
    assert saxo.client.submitted[0]["uic"] == 418
    assert saxo.client.submitted[0]["side"] == "Sell"
    assert saxo.client.submitted[0]["quantity"] == 2
    assert (
        D(str(saxo.client.submitted[0]["price"]))
        == ibkr.submitted[0][1]["price"]
        == D("1.30")
    )
    ib_result, saxo_result = result.brokers
    assert ib_result.estimate.incremental_initial == 1750
    assert saxo_result.estimate.initial_change == 1320
    assert saxo_result.estimate.generic_margin_impact == 890
    assert saxo_result.estimate.incremental_initial is None
    assert saxo_result.comparison.initial_capital == 1650
    combo = order((listed, -1, "1.30"), (contract(strike=95), 1, "0.50"))
    saxo.rows += ((contract(strike=95), "uic", 419),)

    def precheck_multileg(**params):
        saxo.client.submitted.append(params)
        return {
            "PreCheckResult": "Ok",
            "MarginImpactBuySell": {"Currency": "USD", "MarginSell": 420},
        }

    saxo.client.precheck_multileg = precheck_multileg
    ib_result, saxo_result = session.compare(combo, TODAY).brokers
    assert "no verified preview" in ib_result.estimate.unavailable_reason
    assert saxo_result.estimate.method == "saxo_multileg_precheck"
    assert saxo_result.estimate.generic_margin_impact == 420
    assert saxo_result.estimate.initial_change is None
    assert saxo_result.comparison.return_on_margin is None
    assert [m.reference.value for m in saxo_result.estimate.mappings] == ["418", "419"]
    assert len(ibkr.submitted) == 1
    assert len(saxo.client.submitted) == 2
    request = saxo.client.submitted[-1]
    assert request["price"] == 0.8
    assert [(leg["Uic"], leg["Amount"], leg["BuySell"]) for leg in request["legs"]] == [
        (418, 1, "Sell"),
        (419, 1, "Buy"),
    ]
    with pytest.raises(CollectionUnavailable, match="one whole-strategy"):
        parse_precheck(
            {
                "PreCheckResult": "Ok",
                "MarginImpactBuySell": {
                    "Currency": "USD",
                    "InitialMarginSell": 420,
                    "InitialMarginBuy": 0,
                },
            },
            combo,
            None,
            "USD",
        )


def test_saxo_unlabeled_impact_is_preserved_and_errors_cannot_be_margin():
    trade = order((contract(), -1, "2.50"))
    payload = {
        "PreCheckResult": "Ok",
        "MarginImpactBuySell": {"Currency": "USD", "MarginSell": 5},
    }
    row = parse_precheck(payload, trade, "Sell", "USD")
    assert row.generic_margin_impact == 5 and row.maintenance_change is None
    with pytest.raises(CollectionUnavailable, match="rejected"):
        parse_precheck({**payload, "PreCheckResult": "Rejected"}, trade, "Sell", "USD")


@pytest.mark.parametrize(
    "version,what_if_index", [(157, 85), (176, 85), (177, 84), (178, 84)]
)
def test_ibkr_wire_preview_can_only_emit_a_verified_what_if_packet(
    version, what_if_index
):
    ib = IB()
    messages = []
    ib.client._serverVersion = version
    ib.client.getAccounts = lambda: ["SYNTHETIC"]
    ib.client.sendMsg = messages.append
    harden(ib, allow_option_previews=True)
    option = Option("SYNTH", "20260907", 100, "P", "SMART", "100", "USD", conId=117)
    valid = LimitOrder("SELL", 2, 1.30, account="SYNTHETIC", whatIf=True, transmit=True)
    for name, value in (
        ("whatIf", False),
        ("transmit", False),
        ("account", "STRANGER"),
    ):
        prohibited = copy(valid)
        setattr(prohibited, name, value)
        with pytest.raises(ReadOnlyViolation):
            ib.client.placeOrder(42, option, prohibited)
    with pytest.raises(ReadOnlyViolation):
        ib.placeOrder(option, valid)
    with pytest.raises(ReadOnlyViolation):
        ib.client.sendMsg("3\0order")
    injected = copy(option)
    injected.symbol = "SYNTH\0injected"
    with pytest.raises(ReadOnlyViolation):
        ib.client.placeOrder(42, injected, valid)
    assert messages == []

    ib.client.placeOrder(42, option, valid)
    (packet,) = messages
    fields = packet.split("\0")
    assert fields[:3] == ["3", "42", "117"]
    assert fields[16:20] == ["SELL", "2", "LMT", "1.3"]
    assert fields[27] == fields[what_if_index] == "1"
    ib.client._serverVersion = 179
    with pytest.raises(ReadOnlyViolation):
        ib.client.placeOrder(43, option, valid)
    assert messages == [packet]


@pytest.mark.integration
@pytest.mark.parametrize(
    "environment,segment", [("sim", "sim/openapi"), ("live", "openapi")]
)
def test_saxo_transport_posts_only_to_fixed_preview_endpoint(
    environment, segment, tmp_path, monkeypatch
):
    client = saxo_chain.SaxoSnapshotClient(
        tmp_path,
        token=lambda: "synthetic",
        environment=environment,
        client_key="synthetic-client",
        account_key="synthetic-account",
    )
    monkeypatch.setattr(saxo_chain, "under_test", lambda: False)
    posts = []

    def post(url, **kwargs):
        posts.append((url, kwargs))
        response = saxo_chain.requests.Response()
        response.status_code = 200
        response._content = b'{"PreCheckResult":"Ok"}'
        response._content_consumed = True
        return response

    monkeypatch.setattr(saxo_chain.requests, "post", post)
    with pytest.raises(ValueError, match="restricted"):
        client._request("trade/v2/orders", ScanDeadline(2), body={})
    assert posts == []
    client.precheck_option(
        uic=418,
        asset_type="StockOption",
        quantity=2,
        side="Sell",
        price=1.30,
        deadline=ScanDeadline(2),
    )
    ((url, args),) = posts
    assert url == f"https://gateway.saxobank.com/{segment}/trade/v2/orders/precheck"
    assert args["json"]["ToOpenClose"] == "ToOpen"
    assert args["json"]["OrderPrice"] == 1.30 and args["json"]["Amount"] == 2
    assert args["allow_redirects"] is False

    timing = tmp_path / "state/saxo_option_pacing.json"
    timing.unlink()
    with pytest.raises(ValueError, match="restricted"):
        client._request("trade/v2/orders/multileg", ScanDeadline(2), body={})
    legs = [
        {
            "Uic": 418,
            "AssetType": "StockOption",
            "Amount": 2,
            "BuySell": "Sell",
            "ToOpenClose": "ToOpen",
        },
        {
            "Uic": 419,
            "AssetType": "StockOption",
            "Amount": 1,
            "BuySell": "Buy",
            "ToOpenClose": "ToOpen",
        },
    ]
    client.precheck_multileg(legs=legs, price=1.5, deadline=ScanDeadline(2))
    url, args = posts[1]
    assert (
        url
        == f"https://gateway.saxobank.com/{segment}/trade/v2/orders/multileg/precheck"
    )
    assert args["json"]["Legs"] == legs
    assert args["json"]["FieldGroups"] == ["MarginImpactBuySell"]
    assert args["allow_redirects"] is False


def test_both_entry_points_share_margin_filters_and_use_original_data_source(
    monkeypatch,
):
    calls = [
        OptionQuote(
            contract("C", strike),
            "data",
            NOW,
            bid=price,
            ask=price + 0.2,
            greeks=OptionGreeks(delta=delta),
            underlying_price=100,
        )
        for strike, price, delta in [
            (105, 5, 0.21),
            (110, 3, 0.22),
            (115, 2, 0.25),
            (120, 1, 0.15),
        ]
    ]
    puts = [
        OptionQuote(
            contract("P", strike), "data", NOW, bid=1, ask=1.2, underlying_price=100
        )
        for strike in (90, 95, 105)
    ]

    class Data(Listings):
        def discover_options(self, underlying, filters, deadline):
            return ChainListings(
                tuple(
                    ContractMapping(
                        quote.contract, ProviderReference("data", "id", str(i))
                    )
                    for i, quote in enumerate(calls + puts)
                    if filters.matches(quote.contract)
                )
            )

        def quote_options(self, mappings, deadline):
            return QuoteBatch(
                tuple(
                    (calls + puts)[int(mapping.reference.value)] for mapping in mappings
                )
            )

    class Broker(Preview):
        def estimate_margin(self, request, *, deadline):
            self.initial = (
                D(10000) if request.candidate.legs[0].contract.strike == 105 else D(750)
            )
            return super().estimate_margin(request, deadline=deadline)

    data, broker = Data("data"), Broker("test")
    scanner = StrategyScanner(
        lambda _: ScanInstrument(STOCK, ZoneInfo("UTC")),
        lambda config, check: OptionChainScan({"data": data}, check_cancel=check),
        lambda *_: ResearchContext(),
        clock=lambda: NOW,
        create_margin=lambda config, _collector, check: MarginSession(
            config, {"test": broker}, check=check
        ),
    )
    monkeypatch.setattr(
        "backend.markets.options.chain_collection.datetime",
        SimpleNamespace(now=lambda _: NOW),
    )
    common = {
        "instruments": ["stock:synthetic"],
        "provider": "data",
        "margin": {
            "mode": "broker_comparison",
            "brokers": ["test"],
            "comparison_currency": "USD",
            "shortlist_per_strategy": 2,
            "filters": {"max_initial_capital": "800", "broker": "test"},
        },
    }
    finder = scanner.scan(
        parse_preset(
            {
                **common,
                "strategies": ["naked_call"],
                "overrides": {
                    "naked_call": {
                        "limit": 1,
                        "min_credit": None,
                        "max_strike_above": 0.3,
                    }
                },
            }
        )
    )
    assert len(finder.candidates) == 1
    (candidate,) = finder.candidates
    assert candidate.provider == "data"
    assert candidate.candidate.legs[0].contract.strike == 110
    assert candidate.margin.brokers[0].estimate.broker == "test"
    assert len(broker.orders) == 2

    streamed = []
    comparison = scan_short_options(
        scanner,
        parse_preset(
            {**common, "target_dte": 35, "target_delta": "0.21"}, short_options=True
        ),
        on_instrument=streamed.append,
    )
    assert tuple(streamed) == comparison.instruments
    (instrument,) = comparison.instruments
    (row,) = instrument.rows
    assert instrument.provider == "data"
    assert row.quote.contract.strike == 95 and row.selection_method == "nearest_otm"
    assert row.selection_reference_price == 100
    assert row.selection_reference_source == "option_snapshot"
    assert row.margin.order.candidate.legs[0].quantity == -1
    assert row.margin.order.limit_prices == (D("1"),)
    assert row.margin.brokers[0].estimate.initial_change == 750
    assert len(broker.orders) == 4


def test_ibkr_gateway_completes_what_if_over_mocked_sdk_wire():
    from ib_async import OrderState

    gateway = IbkrPreviewGateway({"request_attempts": 1})
    ib = IB()
    gateway.ib = ib
    gateway.accounts = ["SYNTHETIC"]
    gateway.ensure_connected = lambda: None
    ib.client._serverVersion = 178
    ib.client.getAccounts = lambda: gateway.accounts
    ib.client.getReqId = lambda: 42

    async def account_summary(account):
        assert account == "SYNTHETIC"
        return [
            SimpleNamespace(account=account, tag="InitMarginReq", currency="EUR"),
            SimpleNamespace(account=account, tag="MaintMarginReq", currency="EUR"),
        ]

    ib.accountSummaryAsync = account_summary
    option = Option("SYNTH", "20260907", 100, "P", "SMART", "100", "USD", conId=117)
    packets = []

    def respond(packet):
        packets.append(packet)
        preview = LimitOrder("SELL", 2, 1.30, orderId=42, whatIf=True)
        ib.wrapper.openOrder(
            42,
            option,
            preview,
            OrderState(initMarginChange="1275.13", maintMarginChange="1000.27"),
        )

    ib.client.sendMsg = respond
    harden(ib, allow_option_previews=True)
    state, currency = gateway.preview_option(
        option, account=None, quantity=D(-2), price=D("1.30"), deadline=ScanDeadline(2)
    )
    assert currency == "EUR"
    assert state.initMarginChange == "1275.13" and state.maintMarginChange == "1000.27"
    assert len(packets) == 1
    assert packets[0].split("\0")[84] == "1"


def test_ibkr_what_if_names_a_read_only_tws_api():
    gateway = IbkrPreviewGateway({"request_attempts": 1})
    ib = IB()
    gateway.ib = ib
    gateway.accounts = ["SYNTHETIC"]
    gateway.ensure_connected = lambda: None
    ib.client._serverVersion = 178
    ib.client.getAccounts = lambda: gateway.accounts
    ib.client.getReqId = lambda: 42

    async def account_summary(account):
        return [SimpleNamespace(account=account, tag="InitMarginReq", currency="USD")]

    ib.accountSummaryAsync = account_summary
    option = Option("SYNTH", "20260907", 100, "P", "SMART", "100", "USD", conId=117)

    def reject(packet):
        gateway._on_error(42, 321, "The API interface is in Read-Only mode.", option)

    ib.client.sendMsg = reject
    harden(ib, allow_option_previews=True)
    with pytest.raises(CollectionUnavailable, match="Read-Only mode"):
        gateway.preview_option(
            option,
            account=None,
            quantity=D(-1),
            price=D("1.30"),
            deadline=ScanDeadline(0.3),
        )


def test_standalone_prefers_earlier_expiration_and_discloses_nearest_strike():
    from backend.markets.options.domain import OptionChain
    from backend.markets.options.margin_scan import (
        ShortOptionConfig,
        select_short_options,
    )
    from backend.markets.options.strategies.scan import InstrumentSelection

    first = OptionQuote(contract("C", 95), "data", NOW, bid=1, ask=1.2)
    later = OptionQuote(
        contract("C", 110, expiration=EXPIRY + timedelta(days=2)),
        "data",
        NOW,
        bid=1,
        ask=1.2,
        greeks=OptionGreeks(delta=0.3),
    )
    chain = OptionChain(
        STOCK, "data", NOW, (first.contract, later.contract), (first, later), 100
    )
    config = ShortOptionConfig(
        (InstrumentSelection("stock:synthetic"),), target_dte=36, rights=("C",)
    )
    assert list(select_short_options(chain, TODAY, config)) == [
        ("nearest_strike", first, D(1))
    ]
    assert (
        list(
            select_short_options(
                chain, TODAY, replace(config, allow_strike_fallback=False)
            )
        )
        == []
    )

    config = parse_preset(
        {
            "instruments": ["stock:synthetic"],
            "target_dte": 1,
            "expiration": later.contract.expiration.isoformat(),
            "rights": ["C"],
        },
        short_options=True,
    )
    assert list(select_short_options(chain, TODAY, config)) == [
        ("target_delta", later, D(1))
    ]


def test_preview_time_does_not_consume_option_collection_budget(monkeypatch):
    clock = [0]
    monkeypatch.setattr(
        "backend.markets.options.chain_collection.monotonic", lambda: clock[0]
    )
    deadline = ScanDeadline(10)
    clock[0] = 3
    with deadline.pause():
        clock[0] += 60
    assert deadline.remaining() == 7


def test_saxo_cooldown_respects_exhausted_dimensions_only():
    assert (
        saxo_chain.saxobank_cooldown(
            {
                "Retry-After": "1",
                "X-RateLimit-AppDay-Remaining": "1",
                "X-RateLimit-AppDay-Reset": "30000",
                "X-RateLimit-Session-Remaining": "0",
                "X-RateLimit-Session-Reset": "15",
            }
        )
        == 15
    )


def test_corn_vertical_margin_uses_cash_per_quoted_cent():
    from backend.markets.instruments import FUTURES

    spec = FUTURES["ZC"]
    short = contract(
        strike=450,
        venue=spec.exchange,
        series=spec.options.monthly_class,
        underlying=Underlying("future", "ZC:202703"),
        multiplier=D(spec.multiplier),
        price_magnifier=D(spec.price_magnifier),
        deliverable=spec.options.deliverable,
    )
    hedge = replace(short, strike=D(440))
    trade = order((short, -2, "5.25"), (hedge, 2, "2.25"))
    comparison = MarginSession(MarginConfig(), {}).compare(trade, TODAY)
    assert comparison.premium == 300
    assert comparison.theoretical_maximum_loss == 700
    assert comparison.theoretical_capital_requirement == 700
    assert not IbkrMarginEstimator(None).supports_margin(order((short, -2, "5.25")))
