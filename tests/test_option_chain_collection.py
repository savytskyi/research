"""Research chain collection with synthetic IBKR and Saxo responses."""

import asyncio
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from backend.markets.equities.catalog import Instrument, Reference
from backend.markets.options import ibkr_chain, saxo_chain
from backend.markets.options.chain_collection import (
    ChainFilter,
    ChainListings,
    ListingTerms,
    OptionChainScan,
    QuoteBatch,
    ScanDeadline,
    unambiguous_mappings,
)
from backend.markets.options.domain import (
    ContractMapping,
    OptionQuote,
    ProviderReference,
    Underlying,
)
from backend.markets.options.models import (
    FutureContract,
    MarketDataResult,
    OptionContract,
)
from backend.markets.options.providers import (
    CollectionUnavailable,
    ProviderCapabilities,
)

DAY = date(2027, 1, 15)
TEXT = "20270115"
STOCK = Underlying("stock", "test-listing")
TERM = ListingTerms(
    "OPRA", "TEST", Decimal(100), "USD", "american", "physical", "100-standard-shares"
)
NOW = datetime.now(UTC)
FILTER = ChainFilter(DAY, DAY, Decimal(25), Decimal(30))
IBKR_LISTED_CALLS = replace(FILTER, rights=frozenset({"C"}))


class SyntheticProvider:
    def __init__(self, name, contracts, *, unavailable=False):
        self.name = name
        self.contracts = contracts
        self.unavailable = unavailable
        self.discovery = []
        self.requests = []

    def capabilities(self, underlying):
        return ProviderCapabilities(True, frozenset({"bid"}))

    def discover_options(self, underlying, filters, deadline):
        self.discovery.append(filters)
        return ChainListings(
            tuple(
                ContractMapping(
                    contract, ProviderReference(self.name, "test", str(index))
                )
                for index, contract in enumerate(self.contracts)
                if filters.matches(contract)
            )
        )

    def quote_options(self, mappings, deadline):
        self.requests.append(mappings)
        if self.unavailable:
            raise CollectionUnavailable("synthetic feed outage")
        return QuoteBatch(
            tuple(
                OptionQuote(mapping.contract, self.name, NOW, NOW, bid=0)
                for mapping in mappings
            )
        )


def test_scan_reuses_superset_listings_and_overlapping_quotes():
    contracts = [
        TERM.contract(STOCK, DAY, Decimal(strike), "P") for strike in (25, 30, 35)
    ]
    broker = SyntheticProvider("test", contracts)
    scan = OptionChainScan({"test": broker})
    assert scan.collect(
        STOCK, FILTER, provider="test", include_quotes=False
    ).chain.contracts == tuple(contracts[:2])
    narrow = replace(FILTER, max_strike=Decimal(25))
    result = scan.collect(
        STOCK, narrow, provider="test", required_fields=frozenset({"bid"})
    )
    assert result.status == "ok" and result.chain.quotes[0].bid == 0
    assert "ask" in result.chain.quotes[0].missing_fields
    assert len(broker.discovery) == 1
    assert (
        scan.collect(
            STOCK, replace(FILTER, max_strike=Decimal(35)), provider="test"
        ).status
        == "ok"
    )
    assert [[m.contract.strike for m in batch] for batch in broker.requests] == [
        [25],
        [30, 35],
    ]


def test_reviewed_series_distinguishes_unsupported_from_no_matching_listings(
    monkeypatch,
):
    broker = SyntheticProvider("test", [])
    monkeypatch.setattr(
        broker,
        "capabilities",
        lambda _: ProviderCapabilities(True, listing_series=frozenset({"TEST"})),
    )
    scan = OptionChainScan({"test": broker})
    for series, status in (("UNREVIEWED", "unsupported"), ("TEST", "empty")):
        filters = replace(FILTER, series=frozenset({series}))
        assert (
            scan.collect(STOCK, filters, provider="test", include_quotes=False).status
            == status
        )
    assert len(broker.discovery) == 1


def test_fallback_requires_the_same_contracts_and_retains_attempts():
    call = TERM.contract(STOCK, DAY, Decimal(25), "C")
    providers = {
        "preferred": SyntheticProvider("preferred", [call], unavailable=True),
        "wrong": SyntheticProvider("wrong", [replace(call, deliverable="adjusted")]),
        "other": SyntheticProvider("other", [call, replace(call, strike=Decimal(30))]),
    }
    scan = OptionChainScan(providers)
    result = scan.collect(
        STOCK, FILTER, provider="preferred", fallback=("wrong", "other")
    )
    assert [attempt.status for attempt in result.attempts] == [
        "partial",
        "incompatible",
        "ok",
    ]
    assert result.chain.provider == "other" and result.chain.contracts == (call,)
    assert not providers["wrong"].requests
    again = scan.collect(STOCK, FILTER, provider="preferred")
    assert again.attempts[0].issues[0] == "synthetic feed outage"
    assert len(providers["preferred"].requests) == 1


def test_ambiguous_mappings_are_excluded():
    call = TERM.contract(STOCK, DAY, Decimal(25), "C")
    ref = ProviderReference("test", "id", "1")
    one = ContractMapping(call, ref)
    two = ContractMapping(call, replace(ref, value="2"))
    three = ContractMapping(replace(call, right="P"), ref)
    assert unambiguous_mappings([one, one]).mappings == (one,)
    assert not unambiguous_mappings([one, two, three]).mappings


class FakeGateway:
    def __init__(self, settings):
        self.settings = settings
        self.contracts = {}
        self.ib = self
        self.batches = []
        self.requested = []
        self.closed = False

    def _request(self, label, request):
        return asyncio.run(request())

    def connect(self):
        pass

    def close(self):
        self.closed = True

    def drain_session_errors(self):
        return []

    def qualify(self, exchanges):
        for con_id in exchanges:
            self.contracts[con_id] = SimpleNamespace(
                conId=con_id,
                secType="IND" if con_id == 456 else "STK",
                currency="USD",
                symbol="TEST",
            )
        return list(exchanges)

    async def reqSecDefOptParamsAsync(self, symbol, exchange, sec_type, con_id):
        assert sec_type == ("IND" if con_id == 456 else "STK")
        return [
            SimpleNamespace(
                multiplier="100",
                tradingClass=series,
                exchange="SMART",
                expirations={text},
                strikes={25, 30, 35},
            )
            for series, text in (
                ("TEST", TEXT),
                ("ADJ", TEXT),
                ("SPX", "20270114"),
                ("SPXW", TEXT),
            )
        ]

    async def reqContractDetailsAsync(self, template):
        self.requested.append(template)
        if template.right == "P":
            return []
        idx = {"TEST": 1000, "SPX": 2000, "SPXW": 3000}[template.tradingClass]
        template.conId = idx + int(template.strike)
        if idx == 1000:
            template.localSymbol = (
                f"TEST  270115{template.right}{int(template.strike * 1000):08d}"
            )
        return [
            SimpleNamespace(
                contract=template,
                underConId=123 if idx == 1000 else 456,
                realExpirationDate=TEXT,
                contractMonth="",
                lastTradeTime="",
                timeZoneId="",
            )
        ]

    def futures(self, spec):
        return [
            FutureContract(
                456, "CL", "CLG7", "NYMEX", "USD", "202702", "20270120", 1000, "CL"
            ),
            FutureContract(
                457, "CL", "CLH7", "NYMEX", "USD", "202703", "20270220", 1000, "CL"
            ),
        ]

    def option_contracts(self, spec, month, *, trading_classes):
        assert set(trading_classes) == {"LO"}
        if month != "202702":
            return []
        for con_id in (91, 92):
            self.contracts[con_id] = SimpleNamespace(conId=con_id)
        return [
            OptionContract(
                con_id, future, "CL", "", "LO", "NYMEX", "USD", TEXT, 25, "C", 1000
            )
            for con_id, future in ((91, 456), (92, 457))
        ]

    def snapshot(self, ids, ticks, wait):
        self.batches.append(ids)
        assert ticks in ("", "106", "100,101") and wait["timeout"] <= 7
        if ticks in ("", "106"):
            assert ids == [123]
            return {
                123: MarketDataResult(
                    123, {"bid": 29, "ask": 31}, [], NOW, NOW.isoformat()
                )
            }
        return {
            con_id: MarketDataResult(
                con_id,
                {
                    "bid": -1,
                    "ask": 0.9,
                    "volume": -1,
                    "callVolume": 4,
                    "callOpenInterest": 0,
                    "putOpenInterest": 8,
                    "marketDataType": 3,
                    "modelGreeks": {
                        "impliedVol": 0.35,
                        "delta": 0.07,
                        "gamma": -2,
                        "theta": -0.02,
                    },
                },
                [],
                NOW,
                NOW.isoformat(),
            )
            for con_id in ids
        }


@pytest.fixture
def ibkr(tmp_path, monkeypatch):
    monkeypatch.setattr(ibkr_chain.time, "sleep", lambda _: None)
    gateways = []

    def factory(settings):
        gateway = FakeGateway(settings)
        gateways.append(gateway)
        return gateway

    index = Underlying("index", "test-index")
    catalog = {
        item.id: Instrument(
            item.id,
            "TEST",
            "Test",
            item.kind,
            "XNYS",
            "USD",
            "America/New_York",
            {"ibkr": Reference(str(con_id), "SMART")},
        )
        for item, con_id in ((STOCK, 123), (index, 456))
    }
    ibkr = ibkr_chain.IbkrChainProvider(
        tmp_path,
        catalog,
        {
            STOCK.id: {"TEST": TERM},
            index.id: {
                "SPX": replace(
                    TERM,
                    venue="XCBO",
                    series="SPX-AM",
                    settlement="cash",
                    deliverable="opening-settlement-value",
                ),
                "SPXW": replace(
                    TERM,
                    venue="XCBO",
                    series="SPX-PM",
                    settlement="cash",
                    deliverable="closing-settlement-value",
                ),
            },
        },
        {
            "CL": {
                "LO": replace(
                    TERM, venue="NYMEX", series="LO", multiplier=Decimal(1000)
                )
            }
        },
        dict(
            ibkr={"readonly": True},
            underlyings={"CL": {"future_trading_class": "CL"}},
            collection={"max_market_data_lines": 100, "reserved_lines": 10},
        ),
        gateway_factory=factory,
        quote_batch_size=1,
    )
    return ibkr, gateways


@pytest.mark.integration
@pytest.mark.parametrize(
    "kind,instrument,expected",
    [
        ("stock", STOCK.id, {"TEST"}),
        ("index", "test-index", {"SPX-AM", "SPX-PM"}),
        ("future", "CL:202702", {"LO"}),
    ],
)
def test_ibkr_exact_listings_and_batched_quotes(ibkr, kind, instrument, expected):
    adapter, gateways = ibkr
    scan = OptionChainScan({"ibkr": adapter})
    result = scan.collect(
        Underlying(kind, instrument), IBKR_LISTED_CALLS, provider="ibkr"
    )
    assert result.status == "ok"
    if kind == "index":
        assert adapter.equity_expirations(
            Underlying(kind, instrument), scan.deadline
        ) == {(DAY, series) for series in expected}
    assert {contract.series for contract in result.chain.contracts} == expected
    assert all(contract.expiration == DAY for contract in result.chain.contracts)
    assert all(mapping.reference.namespace == "con_id" for mapping in result.mappings)
    if kind == "future":
        assert {mapping.reference.value for mapping in result.mappings} == {"91"}
    quote = result.chain.quotes[0]
    assert quote.tick_at == NOW and quote.market_data == "delayed"
    assert quote.ask == 0.9 and quote.bid is None
    assert quote.open_interest == 0 and quote.volume == 4
    assert quote.greeks.delta == 0.07 and quote.greeks.gamma is None
    assert all(gateway.closed and gateway.settings["readonly"] for gateway in gateways)
    assert all(len(batch) == 1 for gateway in gateways for batch in gateway.batches)


@pytest.mark.integration
def test_ibkr_strike_fallback_quotes_the_exact_underlying(ibkr):
    adapter, gateways = ibkr
    scan = OptionChainScan({"ibkr": adapter})
    result = scan.collect(
        STOCK, IBKR_LISTED_CALLS, provider="ibkr", include_quotes=False
    )
    quote = adapter.underlying_reference_price(result.chain.contracts[0], scan.deadline)
    assert quote == Decimal(30)
    assert gateways[-1].batches == [[123]] and gateways[-1].closed


@pytest.mark.integration
def test_ibkr_scan_defers_when_existing_job_holds_market_data(ibkr):
    adapter, gateways = ibkr
    with ibkr_chain.market_data_lock.hold(adapter.root, "scheduled options"):
        result = OptionChainScan({"ibkr": adapter}, timeout_seconds=1.5).collect(
            STOCK, FILTER, provider="ibkr"
        )
    assert result.status == "unavailable"
    assert "scheduled options" in result.attempts[0].issues[0]
    assert not gateways


class FakeSaxo:
    client_key = "synthetic-client"
    account_key = "synthetic-account"

    def __init__(self, asset_type):
        self.asset_type = asset_type
        self.requests = []

    def get(self, path, params, deadline):
        self.requests.append((path, params))
        if path == saxo_chain.PRICES_PATH:
            uic = int(params["Uics"])
            if uic == 22:
                return {"Data": []}
            return {
                "Data": [
                    {
                        "Uic": uic,
                        "AssetType": self.asset_type,
                        "LastUpdated": NOW.isoformat(),
                        "Quote": {
                            "Bid": 0,
                            "Ask": 2,
                            "PriceTypeBid": "NoAccess",
                            "PriceTypeAsk": "OldIndicative",
                            "DelayedByMinutes": 15,
                        },
                        "Greeks": {"MidVol": 34.0, "Delta": 0.0, "Vega": 0.01},
                        "PriceInfoDetails": {"Volume": 0},
                        "InstrumentPriceDetails": {"OpenInterest": 17},
                    }
                ]
            }
        assert path.endswith("/6")
        row = dict(Expiry=f"{DAY.isoformat()}T00:00:00Z", DisplayExpiry="1900-01-01")
        if params["OptionSpaceSegment"] == "SpecificDates":
            row["SpecificOptions"] = [
                dict(Uic=uic, UnderlyingUic=linked, StrikePrice=strike, PutCall="Call")
                for uic, linked, strike in [(21, 100, 25), (22, 100, 30), (23, 101, 25)]
            ]
        return dict(
            OptionRootId=6,
            AssetType=self.asset_type,
            CurrencyCode="USD",
            Exchange={"ExchangeId": "SYNTHETIC"},
            ContractSize=100,
            ExerciseStyle="American",
            SettlementStyle="PhysicalDelivery",
            OptionSpace=[row],
        )


@pytest.mark.parametrize(
    "kind,asset_type", [("etf", "StockOption"), ("future", "FuturesOption")]
)
def test_saxo_exact_uic_batches_and_optional_fields(kind, asset_type):
    client = FakeSaxo(asset_type)
    underlying = Underlying(kind, "test")
    binding = saxo_chain.SaxoBinding(6, 100, "SYNTHETIC", TERM, iv_scale=0.01)
    scan = OptionChainScan(
        {
            "saxo": saxo_chain.SaxoChainProvider(
                client, {underlying: [binding]}, batch_size=1
            )
        }
    )
    result = scan.collect(underlying, FILTER, provider="saxo")
    assert result.status == "partial"
    assert "Saxo reported missing market-data access" in result.attempts[0].issues[0]
    assert [mapping.reference.value for mapping in result.mappings] == ["21", "22"]
    (quote,) = result.chain.quotes
    assert quote.market_data == "delayed_frozen" and quote.delay_minutes == 15
    assert quote.indicative and quote.tick_at == NOW
    assert (
        quote.bid is None
        and quote.ask == 2
        and quote.volume == 0
        and quote.open_interest == 17
    )
    assert quote.greeks.implied_volatility == 0.34 and quote.greeks.delta == 0
    assert "vega" in quote.missing_fields
    assert (
        scan.collect(
            underlying, FILTER, provider="saxo", required_fields=frozenset({"vega"})
        ).status
        == "unsupported"
    )
    assert len(client.requests) == 4


def test_saxo_transport_accepts_only_read_only_snapshot_paths(tmp_path):
    client = saxo_chain.SaxoSnapshotClient(
        tmp_path,
        token=lambda: "unused",
        environment="sim",
        client_key="synthetic",
        account_key="synthetic",
    )
    with pytest.raises(ValueError, match="only supports reference and InfoPrices"):
        client.get("trade/v2/orders", {}, ScanDeadline(2))


def test_quote_freshness_uses_provider_tick_time():
    call = TERM.contract(STOCK, DAY, Decimal(25), "C")
    provider = SyntheticProvider("test", [call])
    scan = OptionChainScan({"test": provider})
    result = scan.collect(
        STOCK, FILTER, provider="test", max_quote_age=timedelta(days=1)
    )
    assert result.status == "ok"
    mapping = result.mappings[0]
    scan.quotes[mapping] = replace(result.chain.quotes[0], tick_at=None), ()
    assert (
        scan.collect(
            STOCK, FILTER, provider="test", max_quote_age=timedelta(days=1)
        ).status
        == "partial"
    )


@pytest.mark.integration
def test_saxo_transport_retries_throttling_and_keeps_cooldown(tmp_path, monkeypatch):
    client = saxo_chain.SaxoSnapshotClient(
        tmp_path,
        token=lambda: "synthetic",
        environment="sim",
        client_key="synthetic",
        account_key="synthetic",
    )
    monkeypatch.setattr(saxo_chain, "under_test", lambda: False)
    start = NOW.timestamp()
    now = [start]
    monkeypatch.setattr(
        saxo_chain,
        "time",
        SimpleNamespace(
            time=lambda: now[0],
            sleep=lambda wait: now.__setitem__(0, now[0] + wait),
        ),
    )
    requests = []

    def get(url, **kwargs):
        requests.append((url, kwargs, now[0]))
        response = saxo_chain.requests.Response()
        response.status_code = 429 if len(requests) == 1 else 200
        response.headers["Retry-After"] = "2"
        response._content = b'{"Data":[]}'
        response._content_consumed = True
        return response

    monkeypatch.setattr(saxo_chain.requests, "get", get)
    assert client.get(saxo_chain.PRICES_PATH, {}, ScanDeadline(10)) == {"Data": []}
    assert [request[2] - start for request in requests] == [0, 2]
    assert all(
        request[0].endswith("/sim/openapi/" + saxo_chain.PRICES_PATH)
        for request in requests
    )
    assert all(request[1]["allow_redirects"] is False for request in requests)


def test_unconfigured_fallback_preserves_primary_outage():
    call = TERM.contract(STOCK, DAY, Decimal(25), "C")
    provider = SyntheticProvider("primary", [call])
    fallback = saxo_chain.SaxoChainProvider(FakeSaxo("StockOption"), {})

    def outage(*args):
        raise CollectionUnavailable("Broker is down")

    provider.discover_options = outage
    scan = OptionChainScan({"primary": provider, "saxo": fallback})
    result = scan.collect(STOCK, FILTER, provider="primary", fallback=("saxo",))
    assert result.status == "unavailable"
    assert [attempt.status for attempt in result.attempts] == [
        "unavailable",
        "unsupported",
    ]


@pytest.mark.integration
def test_local_saxo_bindings_preserve_shipped_ibkr_settings(tmp_path):
    from backend.markets.options.research_chain import collection_config

    base = collection_config(tmp_path)
    local = tmp_path / "config/option_collection.local.json"
    local.parent.mkdir()
    local.write_text('{"saxo": {"bindings": [{"root_id": 42}]}}')
    configured = collection_config(tmp_path)
    assert configured["ibkr"] == base["ibkr"]
    assert configured["saxo"] == {**base["saxo"], "bindings": [{"root_id": 42}]}
    assert collection_config(tmp_path, local) == {
        "saxo": {"bindings": [{"root_id": 42}]}
    }
    with pytest.raises(FileNotFoundError):
        collection_config(tmp_path, local.with_suffix(".missing"))


def test_ibkr_standard_equity_discovery_uses_qualified_class_and_osi_symbol(ibkr):
    adapter, _ = ibkr
    item = adapter.catalog[STOCK.id]
    adapter.equity_terms = {}
    qualified = SimpleNamespace(symbol="TEST", primaryExchange="NYSE")
    terms = adapter._equity_terms(STOCK, qualified)
    row = OptionContract(
        1234,
        123,
        "TEST",
        "TEST  270115C00025000",
        "TEST",
        "SMART",
        "USD",
        TEXT,
        25,
        "C",
        100,
    )
    filters = ChainFilter(DAY, DAY, Decimal(25), Decimal(25))
    result = adapter._listings(STOCK, filters, terms, [row], [])
    assert len(result.mappings) == 1
    assert result.mappings[0].contract.deliverable == "100-standard-shares"
    adjusted = replace(row, local_symbol="TEST1 270115C00025000")
    assert not adapter._listings(STOCK, filters, terms, [adjusted], []).mappings
    with pytest.raises(CollectionUnavailable, match="primary listing"):
        adapter._equity_terms(
            STOCK, SimpleNamespace(symbol=item.symbol, primaryExchange="TSE")
        )


def test_saxo_automatic_resolution_verifies_linked_us_listing_and_excludes_adjusted():
    class ReferenceClient(FakeSaxo):
        def get(self, path, params, deadline):
            if path == saxo_chain.SEARCH_PATH:
                return {
                    "Data": [
                        dict(
                            Identifier=100,
                            AssetType="Etf",
                            SummaryType="Instrument",
                            Symbol="DIA:arcx",
                            ExchangeId="AMEX",
                        ),
                        dict(
                            Identifier=101,
                            AssetType="Etf",
                            SummaryType="Instrument",
                            Symbol="DIA:xtse",
                            ExchangeId="TSX",
                        ),
                        dict(
                            Identifier=6,
                            AssetType="StockOption",
                            SummaryType="ContractOptionRoot",
                            Symbol="DIA:xcbf",
                        ),
                        dict(
                            Identifier=7,
                            AssetType="StockOption",
                            SummaryType="ContractOptionRoot",
                            Symbol="DIA1:xcbf",
                        ),
                    ]
                }
            payload = super().get(path, params, deadline)
            payload.update(
                Symbol="DIA:xcbf",
                Exchange={"CountryCode": "US", "ExchangeId": "CBOE"},
                DefaultOption={"UnderlyingUic": 100},
            )
            return payload

    client = ReferenceClient("StockOption")
    underlying = Underlying("etf", "fund-us-dia")
    adapter = saxo_chain.SaxoChainProvider(client, {})
    result = adapter.discover_options(underlying, FILTER, ScanDeadline(10))
    assert adapter.capabilities(underlying).discovery
    assert {m.reference.value for m in result.mappings} == {"21", "22"}
    assert {m.contract.series for m in result.mappings} == {"DIA@ARCX"}
    assert all(path.endswith("/6") for path, _ in client.requests)


def test_saxo_account_resolution_chooses_only_the_eligible_default(
    monkeypatch, tmp_path
):
    client = saxo_chain.SaxoSnapshotClient(
        tmp_path,
        token=lambda: "test",
        environment="sim",
        client_key=None,
        account_key=None,
    )

    def request(path, _deadline, **kwargs):
        if path == saxo_chain.CLIENT_PATH:
            return dict(ClientKey="client", DefaultAccountId="options")
        assert path == saxo_chain.ACCOUNTS_PATH
        assert kwargs["params"]["ClientKey"] == "client"
        return {
            "Data": [
                dict(AccountKey="cash", LegalAssetTypes=["Stock"]),
                dict(AccountKey="first", LegalAssetTypes=["StockOption"]),
                dict(
                    AccountKey="default-key",
                    AccountId="options",
                    LegalAssetTypes=["StockOption"],
                ),
            ]
        }

    monkeypatch.setattr(client, "_request", request)
    client.ensure_account(ScanDeadline(10), "StockOption")
    assert (client.client_key, client.account_key) == ("client", "default-key")


@pytest.mark.integration
def test_saxo_renewal_uses_private_rotated_pkce_session(tmp_path, monkeypatch):
    from backend.common.common import atomic_write_json, read_json
    from backend.markets.equities.catalog import load_catalog
    from backend.markets.options import research_web, saxo_auth

    env = {"SAXO_API_KEY": "test-key", "SAXO_ENVIRONMENT": "sim"}
    token = saxo_auth.SaxoToken(tmp_path, env)
    atomic_write_json(
        dict(
            generation=token.generation,
            refresh_token="initial-refresh",
            code_verifier="verifier",
        ),
        token.path,
    )
    monkeypatch.setattr(saxo_auth, "under_test", lambda: False)

    class Reply:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def json(self):
            return dict(access_token="renewed", refresh_token="rotated", expires_in=600)

    calls = []

    def post(url, **settings):
        calls.append((url, settings))
        return Reply()

    monkeypatch.setattr(saxo_auth.requests, "post", post)
    monkeypatch.setattr(saxo_auth, "environment", lambda root: env)
    monkeypatch.setattr(research_web, "environment", lambda root: env)
    assert saxo_auth.browser_command("status", {}, tmp_path)["connected"]
    assert any(
        "saxo" in row["providers"]
        for row in research_web.chain_catalog(tmp_path, load_catalog())
    )
    assert calls == []
    assert read_json(token.path, {})["refresh_token"] == "initial-refresh"

    assert token(ScanDeadline(5)) == "renewed"
    assert token(ScanDeadline(5)) == "renewed"
    assert len(calls) == 1
    url, settings = calls[0]
    assert url == "https://sim.logonvalidation.net/token"
    assert settings["data"] == {
        "grant_type": "refresh_token",
        "refresh_token": "initial-refresh",
        "code_verifier": "verifier",
    }
    assert settings["auth"] is None and settings["allow_redirects"] is False
    assert token._read()["refresh_token"] == "rotated"
    assert "rotated" not in token.path.read_text()  # encrypted
    assert token.path.stat().st_mode & 0o077 == 0


@pytest.mark.integration
def test_saxo_browser_login_persists_only_after_success_and_reuses_key(
    tmp_path, monkeypatch
):
    from urllib.parse import parse_qs, urlsplit

    from backend.common import sealed
    from backend.markets.options import saxo_auth

    monkeypatch.setattr(saxo_auth, "environment", lambda root: {})
    monkeypatch.setattr(saxo_auth, "under_test", lambda: False)

    def rejected(*args, **kwargs):
        raise saxo_auth.requests.ConnectionError()

    monkeypatch.setattr(saxo_auth.requests, "post", rejected)
    start = saxo_auth.browser_command(
        "start",
        dict(
            app_key="test-key", redirect="http://localhost:5310/api/saxo/oauth/callback"
        ),
        tmp_path,
    )
    url = urlsplit(start["url"])
    params = parse_qs(url.query)
    assert url.netloc == "sim.logonvalidation.net"
    assert params["client_id"] == ["test-key"]
    assert params["code_challenge_method"] == ["S256"]
    assert params["state"] == [start["state"]]
    finish = {**start, "code": "test-code"}
    with pytest.raises(
        CollectionUnavailable, match="token endpoint could not be reached"
    ):
        saxo_auth.browser_command("finish", finish, tmp_path)

    class RejectedReply:
        status_code = 400

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def json(self):
            return dict(
                error="invalid_grant", error_description="untrusted response text"
            )

    monkeypatch.setattr(
        saxo_auth.requests, "post", lambda *args, **kwargs: RejectedReply()
    )
    with pytest.raises(
        CollectionUnavailable,
        match=r"^Saxo token exchange failed \(HTTP 400, invalid_grant\)$",
    ):
        saxo_auth.browser_command("finish", finish, tmp_path)

    path = tmp_path / "state/saxo_oauth_sim.json"
    assert not path.exists()

    class Reply:
        status_code = 201

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def json(self):
            return dict(
                access_token="test-token",
                expires_in=600,
                refresh_token="test-refresh",
                refresh_token_expires_in=1200,
            )

    def post(url, **settings):
        assert url == "https://sim.logonvalidation.net/token"
        assert settings["data"] == {
            "grant_type": "authorization_code",
            "code": "test-code",
            "redirect_uri": start["redirect"],
            "client_id": "test-key",
            "code_verifier": start["verifier"],
        }
        assert settings["auth"] is None
        return Reply()

    monkeypatch.setattr(saxo_auth.requests, "post", post)
    saxo_auth.browser_command("finish", finish, tmp_path)
    assert saxo_auth.browser_command("status", {}, tmp_path) == {
        "connected": True,
        "hasKey": True,
        "realm": "sim",
    }
    assert sealed.read_json(tmp_path, path.name)["app_key"] == "test-key"
    assert path.stat().st_mode & 0o077 == 0
    assert saxo_auth.SaxoToken(tmp_path, {})(ScanDeadline(5)) == "test-token"
    assert saxo_auth.SaxoToken(tmp_path, {"SAXO_API_KEY": "legacy"}).realm == "live"


@pytest.mark.integration
@pytest.mark.parametrize(
    "errors,message",
    [
        ([{"code": 354}], "IBKR market-data subscription is missing (code 354)"),
        ([], "No IBKR option fields arrived within the quote wait for 2 contracts"),
    ],
)
def test_ibkr_quote_errors_survive_a_data_less_batch(
    ibkr, monkeypatch, errors, message
):
    adapter, _ = ibkr

    def snapshot(gateway, ids, ticks, wait):
        return {con_id: MarketDataResult(con_id, {}, errors, NOW) for con_id in ids}

    monkeypatch.setattr(FakeGateway, "snapshot", snapshot)
    result = OptionChainScan({"ibkr": adapter}).collect(
        STOCK, IBKR_LISTED_CALLS, provider="ibkr"
    )
    assert result.status == "partial"
    assert len(result.mappings) == 2 and not result.chain.quotes
    assert result.attempts[0].issues == (
        message,
        "0 of 2 listings met quote requirements",
    )


@pytest.mark.integration
def test_ibkr_futures_discovery_includes_serial_option_month(ibkr, monkeypatch):
    adapter, _ = ibkr
    months = []

    def option_contracts(gateway, spec, month, *, trading_classes):
        months.append(month)
        if month != "202702":
            return []
        gateway.contracts[91] = SimpleNamespace(conId=91)
        return [
            OptionContract(
                91, 457, "CL", "SERIAL", "LO", "NYMEX", "USD", TEXT, 25, "C", 1000
            )
        ]

    monkeypatch.setattr(FakeGateway, "option_contracts", option_contracts)
    result = OptionChainScan({"ibkr": adapter}).collect(
        Underlying("future", "CL:202703"), FILTER, provider="ibkr", include_quotes=False
    )
    assert months == ["202701", "202702", "202703"]
    assert result.status == "ok"
    assert result.mappings[0].reference.value == "91"


def test_saxo_browser_redirect_allows_http_only_on_loopback_and_lan_names(tmp_path):
    from urllib.parse import parse_qs, urlsplit

    from backend.markets.options.saxo_auth import SaxoToken

    def start(redirect):
        token = SaxoToken(tmp_path, {}, app_key="test-key", redirect=redirect)
        return token.start_authorization(browser=True)

    lan = "http://dashboard.local:5310/api/saxo/oauth/callback"
    params = parse_qs(urlsplit(start(lan)["url"]).query)
    assert params["redirect_uri"] == [lan]
    assert start("http://localhost:5310/api/saxo/oauth/callback")["redirect"]
    with pytest.raises(ValueError, match="registered redirect"):
        start("http://research.example:5310/api/saxo/oauth/callback")


@pytest.mark.integration
def test_ibkr_scan_waits_for_a_scheduled_options_snapshot(ibkr, monkeypatch):
    adapter, gateways = ibkr
    busy = ["options lane running (snapshot)", "options lane running (snapshot)"]
    monkeypatch.setattr(ibkr_chain, "LANE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(
        ibkr_chain, "options_lane_busy", lambda root: busy.pop() if busy else None
    )
    result = OptionChainScan({"ibkr": adapter}).collect(STOCK, FILTER, provider="ibkr")
    assert result.chain is not None and not busy and gateways


@pytest.mark.integration
def test_ibkr_scan_reports_the_snapshot_when_its_deadline_runs_out(ibkr, monkeypatch):
    adapter, gateways = ibkr
    monkeypatch.setattr(ibkr_chain, "LANE_POLL_SECONDS", 0.1)
    monkeypatch.setattr(
        ibkr_chain, "options_lane_busy", lambda root: "options lane running (snapshot)"
    )
    result = OptionChainScan({"ibkr": adapter}, timeout_seconds=0.5).collect(
        STOCK, FILTER, provider="ibkr"
    )
    assert result.status == "unavailable" and not gateways
    assert "options lane running" in result.attempts[0].issues[0]


@pytest.mark.integration
def test_ibkr_scan_waits_for_market_data_lines_held_briefly(ibkr, monkeypatch):
    import threading

    adapter, gateways = ibkr
    held = threading.Event()

    def job():
        with ibkr_chain.market_data_lock.hold(adapter.root, "futures curves"):
            held.set()
            time.sleep(0.5)

    worker = threading.Thread(target=job)
    worker.start()
    held.wait()
    result = OptionChainScan({"ibkr": adapter}, timeout_seconds=30).collect(
        STOCK, FILTER, provider="ibkr"
    )
    worker.join()
    assert result.chain is not None and gateways
