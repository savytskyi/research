"""Saxo contract option spaces and read-only InfoPrices snapshots."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
import re
import time
from urllib.parse import quote
from uuid import uuid4

import requests

from backend.common.common import atomic_write_json, read_json
from backend.common.data_providers import ProviderDisabled, require
from backend.common.testguard import under_test
from backend.storage.locks import LockTimeout, flock

from .chain_collection import (
    ChainListings,
    ListingTerms,
    QuoteBatch,
    unambiguous_mappings,
)
from .collector import chunks
from .domain import ContractMapping, OptionGreeks, OptionQuote, ProviderReference
from .providers import CollectionUnavailable, ProviderCapabilities
from .values import normalized_delta, number, option_price, size
from .chain_values import decimal_value, tick_time
from .standard_equity import (
    SAXO_PRIMARY,
    occ_root,
    option_instrument,
    primary_venue,
    standard_terms,
)

ASSET_TYPES = {
    "stock": "StockOption",
    "etf": "StockOption",
    "index": "StockIndexOption",
    "future": "FuturesOption",
}
SETTLEMENT = {"CashDelivery": "cash", "PhysicalDelivery": "physical"}
SEARCH_PATH = "ref/v1/instruments"
CLIENT_PATH = "port/v1/clients/me"
ACCOUNTS_PATH = "port/v1/accounts"
ROOT_PATH = "ref/v1/instruments/contractoptionspaces"
PRICES_PATH = "trade/v1/infoprices/list"
PRICE_PATH = "trade/v1/infoprices"
PRECHECK_PATH = "trade/v2/orders/precheck"
MULTILEG_PRECHECK_PATH = "trade/v2/orders/multileg/precheck"
ACCOUNT_PATH = "port/v1/accounts/"
PRICE_FIELDS = frozenset(
    {"bid", "ask", "last", "volume", "open_interest", "delta", "gamma"}
)


@dataclass(frozen=True)
class SaxoBinding:
    root_id: int
    underlying_uic: int
    exchange_id: str
    terms: ListingTerms
    # InfoPrices documents the fields but leaves these scale conventions implicit.
    iv_scale: float | None = None
    theta_scale: float | None = None
    vega_scale: float | None = None
    rho_scale: float | None = None

    def __post_init__(self):
        if self.root_id <= 0 or self.underlying_uic <= 0 or not self.exchange_id:
            raise ValueError(
                "Saxo bindings require exact positive identifiers and an exchange"
            )
        for scale in (self.iv_scale, self.theta_scale, self.vega_scale, self.rho_scale):
            if scale is not None and (number(scale) is None or scale <= 0):
                raise ValueError("Saxo Greek scales must be finite and positive")

    @property
    def quote_fields(self):
        return PRICE_FIELDS | {
            field
            for field, scale in (
                ("implied_volatility", self.iv_scale),
                ("theta", self.theta_scale),
                ("vega", self.vega_scale),
                ("rho", self.rho_scale),
            )
            if scale is not None
        }


class SaxoSnapshotClient:
    def __init__(
        self,
        root,
        *,
        token,
        environment,
        client_key,
        account_key,
        interval=0.55,
        renew_token=None,
    ):
        self.root = Path(root)
        self.token = token
        self.renew_token = renew_token
        self.client_key = client_key
        self.account_key = account_key
        self.interval = interval
        if environment not in {"live", "sim"} or interval < 0.5:
            raise ValueError("Invalid Saxo snapshot settings")
        suffix = "/sim/openapi/" if environment == "sim" else "/openapi/"
        self.base = "https://gateway.saxobank.com" + suffix

    def get(self, path, params, deadline):
        if not (
            path in (PRICES_PATH, PRICE_PATH, SEARCH_PATH)
            or re.fullmatch(ROOT_PATH + r"/[1-9][0-9]*", path)
        ):
            raise ValueError(
                "Saxo collection only supports reference and InfoPrices endpoints"
            )
        return self._request(path, deadline, params=params)

    def ensure_account(self, deadline, asset_type):
        if self.client_key and self.account_key:
            return
        profile = self._request(CLIENT_PATH, deadline)
        key = profile.get("ClientKey")
        if not key or self.client_key and self.client_key != key:
            raise CollectionUnavailable("Saxo did not verify the configured client")
        params = {"ClientKey": key, "$top": 1000}
        payload = self._request(ACCOUNTS_PATH, deadline, params=params)
        if payload.get("__next"):
            raise CollectionUnavailable("Set SAXO_ACCOUNT_KEY to choose a Saxo account")
        accounts = [
            row
            for row in payload.get("Data", ())
            if row.get("AccountKey") and row.get("Active", True)
        ]
        if self.account_key:
            eligible = [
                row for row in accounts if row["AccountKey"] == self.account_key
            ]
        else:
            eligible = [
                row
                for row in accounts
                if row.get("IsMarginTradingAllowed", True)
                and asset_type in row.get("LegalAssetTypes", ())
            ]
            if not eligible:
                eligible = [row for row in accounts if not row.get("LegalAssetTypes")]
            defaults = [
                row
                for row in eligible
                if row.get("AccountId")
                and row.get("AccountId") == profile.get("DefaultAccountId")
            ]
            eligible = defaults or eligible
        if len(eligible) != 1:
            raise CollectionUnavailable(
                "Saxo requires a unique active options account. Set SAXO_ACCOUNT_KEY to select one."
            )
        self.client_key, self.account_key = key, eligible[0]["AccountKey"]

    def account_details(self, deadline):
        if not self.account_key:
            raise CollectionUnavailable("Saxo requires an AccountKey")
        return self._request(ACCOUNT_PATH + quote(self.account_key, safe=""), deadline)

    def precheck_option(self, *, uic, asset_type, quantity, side, price, deadline):
        if not self.account_key:
            raise CollectionUnavailable("Saxo requires an AccountKey")
        if (
            type(uic) is not int
            or uic <= 0
            or asset_type not in ASSET_TYPES.values()
            or type(quantity) is not int
            or quantity <= 0
            or side not in {"Buy", "Sell"}
            or option_price(price) is None
            or price <= 0
        ):
            raise ValueError("Invalid Saxo option precheck")
        return self._request(
            PRECHECK_PATH,
            deadline,
            body={
                "AccountKey": self.account_key,
                "Amount": quantity,
                "AssetType": asset_type,
                "BuySell": side,
                "FieldGroups": ["MarginImpactBuySell"],
                "ManualOrder": False,
                "OrderDuration": {"DurationType": "DayOrder"},
                "OrderPrice": price,
                "OrderType": "Limit",
                "ToOpenClose": "ToOpen",
                "Uic": uic,
            },
        )

    def precheck_multileg(self, *, legs, price, deadline):
        if not self.account_key:
            raise CollectionUnavailable("Saxo requires an AccountKey")
        if not 2 <= len(legs) <= 4 or option_price(price) is None or price <= 0:
            raise ValueError("Invalid Saxo multi-leg precheck")
        return self._request(
            MULTILEG_PRECHECK_PATH,
            deadline,
            body={
                "AccountKey": self.account_key,
                "FieldGroups": ["MarginImpactBuySell"],
                "Legs": legs,
                "ManualOrder": False,
                "OrderDuration": {"DurationType": "DayOrder"},
                "OrderPrice": price,
                "OrderType": "Limit",
            },
        )

    def _request(self, path, deadline, *, params=None, body=None):
        if body is not None and path not in (PRECHECK_PATH, MULTILEG_PRECHECK_PATH):
            raise ValueError("Saxo POST is restricted to order prechecks")
        if under_test():
            raise RuntimeError("Use a synthetic Saxo client in tests")
        try:
            require("saxo", self.root)
            timing = self.root / "state/saxo_option_pacing.json"
            precheck = body is not None
            interval = max(1.05, self.interval) if precheck else self.interval
            headers = {"Accept": "application/json"}
            if precheck:
                headers["x-request-id"] = str(uuid4())
            rejected = None
            for attempt in range(3):
                held = flock(
                    timing.with_suffix(".lock"), True, min(2, deadline.remaining())
                )
                try:
                    token = (
                        self.renew_token(deadline, rejected=rejected)
                        if self.renew_token
                        else self.token()
                    )
                    if not token:
                        raise CollectionUnavailable(
                            "Saxo requires an authorized access token"
                        )
                    wait = (
                        float((read_json(timing, {}) or {}).get("next_at", 0))
                        - time.time()
                    )
                    if wait > 0:
                        if wait >= deadline.remaining():
                            raise CollectionUnavailable(
                                "Saxo rate-limit wait exceeds the scan timeout"
                            )
                        time.sleep(wait)
                    timeout = min(5, deadline.remaining())
                    atomic_write_json({"next_at": time.time() + interval}, timing)
                    transport_issue = None
                    try:
                        request = requests.post if precheck else requests.get
                        with request(
                            self.base + path,
                            **({"json": body} if precheck else {"params": params}),
                            headers={**headers, "Authorization": f"Bearer {token}"},
                            timeout=(min(2, timeout), timeout),
                            allow_redirects=False,
                        ) as response:
                            status = response.status_code
                            retry = saxobank_cooldown(response.headers)
                            if response.ok and status == 200:
                                payload = (
                                    response.json(parse_float=Decimal)
                                    if precheck
                                    else response.json()
                                )
                                if isinstance(payload, dict):
                                    if retry > interval:
                                        atomic_write_json(
                                            {"next_at": time.time() + retry}, timing
                                        )
                                    return payload
                                raise CollectionUnavailable(
                                    "Saxo returned an invalid response"
                                )
                    except requests.Timeout:
                        status, retry = 0, 0
                        transport_issue = "Saxo broker request timed out"
                    except requests.RequestException:
                        status, retry = 0, 0
                        transport_issue = "Saxo broker transport failed"
                    if status == 401 and self.renew_token and rejected is None:
                        rejected = token
                        continue
                    if status not in (0, 429, 500, 502, 503, 504):
                        raise CollectionUnavailable(
                            f"Saxo request failed (HTTP {status})"
                        )
                    atomic_write_json(
                        {"next_at": time.time() + max(retry, interval * 2**attempt)},
                        timing,
                    )
                finally:
                    held.release()
            raise CollectionUnavailable(
                transport_issue or f"Saxo request exhausted its retries (HTTP {status})"
            )
        except (LockTimeout, ProviderDisabled, OSError) as exc:
            raise CollectionUnavailable("Saxo transport is unavailable") from exc


def saxobank_cooldown(headers):
    return max(
        size(headers.get("Retry-After")) or 0,
        *(
            (size(headers.get(f"X-RateLimit-{dimension}-Reset")) or 0)
            if headers.get(f"X-RateLimit-{dimension}-Remaining") == "0"
            else 0
            for dimension in ("AppDay", "Session", "SessionOrders")
        ),
    )


class SaxoChainProvider:
    def __init__(self, client, bindings, *, catalog=None, batch_size=50):
        if not 1 <= batch_size <= 100:
            raise ValueError("Invalid Saxo option quote batch size")
        self.client = client
        self.bindings = dict(bindings)
        self.catalog = catalog or {}
        self.batch_size = batch_size
        self.roots = {}
        self.expiries = {}
        self.registered = {}

    def capabilities(self, underlying):
        bindings = self.bindings.get(underlying, ())
        item = option_instrument(self.catalog, underlying.id)
        automatic = (
            item and item.option_underlying == underlying and standard_terms(item)
        )
        if underlying.kind not in ASSET_TYPES or not (bindings or automatic):
            return ProviderCapabilities(
                False,
                limitations=(
                    "Saxo requires a reviewed option root and exact underlying UIC",
                ),
            )
        return ProviderCapabilities(
            True,
            frozenset.intersection(*(binding.quote_fields for binding in bindings))
            if bindings
            else PRICE_FIELDS,
            (
                "InfoPrices are indicative snapshots",
                "Scaled Greeks require verified units. Multi-leg pricing is unavailable",
            ),
            listing_series=frozenset(binding.terms.series for binding in bindings)
            if underlying.kind == "index"
            else None,
        )

    def _bindings(self, underlying, deadline):
        asset_type = ASSET_TYPES[underlying.kind]
        if hasattr(self.client, "ensure_account"):
            self.client.ensure_account(deadline, asset_type)
        if not self.client.client_key or not self.client.account_key:
            raise CollectionUnavailable("Saxo requires a ClientKey and AccountKey")
        if underlying in self.bindings:
            return self.bindings[underlying]
        item = option_instrument(self.catalog, underlying.id)
        terms = standard_terms(item)
        params = dict(
            Keywords=occ_root(item.symbol),
            AccountKey=self.client.account_key,
            AssetTypes="Stock,Etf,StockOption",
            IncludeNonTradable="true",
        )
        summaries = []
        for offset in range(0, 300, 100):
            page = self.client.get(
                SEARCH_PATH, {**params, "$top": 100, "$skip": offset}, deadline
            )
            rows = page.get("Data", [])
            summaries.extend(rows)
            if not page.get("__next") and len(rows) < 100:
                break
        else:
            raise CollectionUnavailable(
                "Saxo instrument search exceeded its page limit"
            )
        securities = {
            (uic, venue)
            for row in summaries
            if row.get("SummaryType") == "Instrument"
            and row.get("AssetType") in {"Stock", "Etf"}
            and row.get("CurrencyCode", "USD") == terms.currency
            and occ_root(symbol_root(row)) == occ_root(item.symbol)
            and (venue := primary_listing(row, item.venue))
            and (uic := identifier(row.get("Identifier")))
        }
        if len(securities) != 1:
            raise CollectionUnavailable("Saxo found no unique matching primary listing")
        underlying_uic, venue = next(iter(securities))
        terms = standard_terms(item, primary=venue)
        roots = {
            root_id
            for row in summaries
            if row.get("SummaryType") == "ContractOptionRoot"
            and row.get("AssetType") == asset_type
            and symbol_root(row) == occ_root(item.symbol)
            and (root_id := identifier(row.get("Identifier")))
        }
        found = []
        for root_id in sorted(roots):
            root = self.client.get(
                f"{ROOT_PATH}/{root_id}",
                {"ClientKey": self.client.client_key, "OptionSpaceSegment": "None"},
                deadline,
            )
            exchange = root.get("Exchange") or {}
            related = {
                uic
                for row in root.get("RelatedInstruments", ())
                if row.get("AssetType") in {"Stock", "Etf"}
                and (uic := identifier(row.get("Uic")))
            }
            linked = identifier((root.get("DefaultOption") or {}).get("UnderlyingUic"))
            if (
                symbol_root(root) != occ_root(item.symbol)
                or not exchange.get("ExchangeId")
                or exchange.get("CountryCode") != "US"
                or any(
                    identifier(row.get("OptionRootId")) == root_id
                    and row.get("OptionType") not in (None, "Default")
                    for row in root.get("RelatedOptionRootsEnhanced", ())
                )
                or linked not in (None, underlying_uic)
                or (linked is None and related != {underlying_uic})
            ):
                continue
            binding = SaxoBinding(
                root_id, underlying_uic, exchange["ExchangeId"], terms
            )
            if root_matches(root, asset_type, binding):
                self.roots[binding] = root
                found.append(binding)
        if len(found) != 1:
            raise CollectionUnavailable("Saxo found no unique standard US option root")
        self.bindings[underlying] = found
        return found

    def discover_options(self, underlying, filters, deadline):
        mappings, issues = [], []
        asset_type = ASSET_TYPES[underlying.kind]
        for binding in self._bindings(underlying, deadline):
            if filters.series and binding.terms.series not in filters.series:
                continue
            try:
                mappings.extend(
                    self._discover(
                        underlying, asset_type, binding, filters, deadline, issues
                    )
                )
            except CollectionUnavailable as exc:
                issues.append(str(exc))
        result = unambiguous_mappings(mappings)
        for mapping in result.mappings:
            self.registered[mapping] = asset_type
        return ChainListings(
            result.mappings, tuple(dict.fromkeys((*issues, *result.issues)))
        )

    def _root(self, asset_type, binding, deadline):
        path = f"{ROOT_PATH}/{binding.root_id}"
        params = dict(ClientKey=self.client.client_key)
        if binding not in self.roots:
            root = self.client.get(
                path, {**params, "OptionSpaceSegment": "None"}, deadline
            )
            if not root_matches(root, asset_type, binding):
                raise CollectionUnavailable(
                    "Saxo option root differs from its reviewed listing terms"
                )
            self.roots[binding] = root
        return self.roots[binding]

    def equity_expirations(self, underlying, deadline):
        return {
            (expiry, binding.terms.series)
            for binding in self._bindings(underlying, deadline)
            for row in self._root(ASSET_TYPES[underlying.kind], binding, deadline).get(
                "OptionSpace", []
            )
            if (expiry := expiry_date(row.get("Expiry"))) is not None
        }

    def _discover(self, underlying, asset_type, binding, filters, deadline, issues):
        path = f"{ROOT_PATH}/{binding.root_id}"
        params = dict(ClientKey=self.client.client_key)
        root = self._root(asset_type, binding, deadline)
        dates = sorted(
            {
                expiry
                for row in root.get("OptionSpace", [])
                if (expiry := expiry_date(row.get("Expiry"))) is not None
                and filters.accepts_expiry(expiry)
            }
        )
        pending = [expiry for expiry in dates if (binding, expiry) not in self.expiries]
        for batch in chunks(pending, 4):
            try:
                result = self.client.get(
                    path,
                    {
                        **params,
                        "OptionSpaceSegment": "SpecificDates",
                        "ExpiryDates": ",".join(expiry.isoformat() for expiry in batch),
                    },
                    deadline,
                )
            except CollectionUnavailable as exc:
                issues.append(str(exc))
                break
            if not root_matches(result, asset_type, binding) or (
                root.get("Symbol") and result.get("Symbol") != root["Symbol"]
            ):
                issues.append("Saxo option space differs from the verified root")
                continue
            for row in result.get("OptionSpace", []):
                expiry = expiry_date(row.get("Expiry"))
                if expiry in batch and "SpecificOptions" in row:
                    self.expiries[binding, expiry] = row["SpecificOptions"]
        for expiry in dates:
            options = self.expiries.get((binding, expiry))
            if options is None:
                issues.append("Some Saxo expirations were unavailable")
                continue
            for option in options:
                strike = decimal_value(option.get("StrikePrice"))
                right = {"Call": "C", "Put": "P"}.get(option.get("PutCall"))
                uic = identifier(option.get("Uic"))
                if (
                    not uic
                    or strike is None
                    or right is None
                    or option.get("TradingStatus") in {"NonTradable", "ReduceOnly"}
                    or (
                        identifier(option.get("UnderlyingUic"))
                        != binding.underlying_uic
                    )
                ):
                    continue
                if filters.accepts(expiry, strike, right, binding.terms.series):
                    contract = binding.terms.contract(underlying, expiry, strike, right)
                    mapping = ContractMapping(
                        contract, ProviderReference("saxo", "uic", str(uic))
                    )
                    yield mapping

    def underlying_reference_price(self, contract, deadline):
        """Use only the exact underlying and quote currency of the reviewed root."""
        binding = next(
            row
            for row in self.bindings[contract.underlying]
            if row.terms.series == contract.series
        )
        root = self._root(ASSET_TYPES[contract.underlying.kind], binding, deadline)
        asset_type = root.get("UnderlyingAssetType")
        if not isinstance(asset_type, str) or not asset_type:
            return None
        payload = self.client.get(
            PRICE_PATH,
            dict(
                Uic=binding.underlying_uic,
                AssetType=asset_type,
                AccountKey=self.client.account_key,
                Amount=1,
                FieldGroups="Quote,DisplayAndFormat,PriceInfoDetails",
            ),
            deadline,
        )
        if (
            identifier(payload.get("Uic")) != binding.underlying_uic
            or payload.get("AssetType") != asset_type
            or (payload.get("DisplayAndFormat") or {}).get("Currency")
            != contract.strike_currency
        ):
            return None
        quote = payload.get("Quote") or {}
        if quote.get("ErrorCode") not in (None, "None", "NoError") or payload.get(
            "ErrorCode"
        ) not in (None, "None", "NoError"):
            return None
        bid, ask = number(quote.get("Bid")), number(quote.get("Ask"))
        mid = (
            (bid + ask) / 2
            if bid is not None and ask is not None and bid <= ask
            else None
        )
        for price in (
            number(quote.get("Mid")),
            mid,
            number(quote.get("ReferencePrice")),
            number((payload.get("PriceInfoDetails") or {}).get("LastTraded")),
        ):
            if price is not None and (
                price > 0 or contract.underlying.kind == "future"
            ):
                return price
        return None

    def quote_options(self, mappings, deadline):
        by_asset = defaultdict(dict)
        for mapping in mappings:
            asset_type = self.registered[mapping]
            by_asset[asset_type][mapping.reference.value] = mapping
        quotes, issues = [], []
        for asset_type, by_uic in by_asset.items():
            for batch in chunks(list(by_uic), self.batch_size):
                try:
                    payload = self.client.get(
                        PRICES_PATH,
                        dict(
                            AccountKey=self.client.account_key,
                            Amount=1,
                            AssetType=asset_type,
                            FieldGroups="Quote,Greeks,PriceInfoDetails,InstrumentPriceDetails,DisplayAndFormat",
                            ToOpenClose="ToOpen",
                            Uics=",".join(batch),
                        ),
                        deadline,
                    )
                except CollectionUnavailable as exc:
                    issues.append(str(exc))
                    return QuoteBatch(tuple(quotes), tuple(dict.fromkeys(issues)))
                captured_at = datetime.now(UTC)
                rows = defaultdict(list)
                for row in payload.get("Data", []):
                    if row.get("AssetType") == asset_type:
                        rows[str(identifier(row.get("Uic")))].append(row)
                for uic in batch:
                    if len(rows[uic]) != 1:
                        continue
                    mapping = by_uic[uic]
                    binding = next(
                        bound
                        for bound in self.bindings[mapping.contract.underlying]
                        if bound.terms.series == mapping.contract.series
                    )
                    row = rows[uic][0]
                    reported = row.get("Quote") or {}
                    if "NoAccess" in (
                        reported.get("PriceTypeBid"),
                        reported.get("PriceTypeAsk"),
                    ):
                        issues.append(
                            "Saxo reported missing market-data access for some quote sides"
                        )
                    quote = normalize_quote(mapping.contract, row, binding, captured_at)
                    if quote is not None:
                        quotes.append(quote)
        return QuoteBatch(tuple(quotes), tuple(dict.fromkeys(issues)))


def symbol_root(row):
    return str(row.get("Symbol") or "").upper().partition(":")[0]


def primary_listing(row, venue):
    suffix = str(row.get("Symbol") or "").upper().partition(":")[2]
    exchange = str(row.get("ExchangeId") or "").upper()
    primary = (
        suffix if suffix in SAXO_PRIMARY else primary_venue(exchange, SAXO_PRIMARY)
    )
    if primary is not None and venue in {"US", primary}:
        return primary


def root_matches(root, asset_type, binding):
    terms = binding.terms
    return (
        identifier(root.get("OptionRootId")) == binding.root_id
        and root.get("AssetType") == asset_type
        and root.get("Exchange", {}).get("ExchangeId") == binding.exchange_id
        and root.get("CurrencyCode") == terms.currency
        and root.get("PriceCurrency", terms.currency) == terms.currency
        and decimal_value(root.get("ContractSize")) == terms.multiplier
        and decimal_value(root.get("PriceToContractFactor", terms.multiplier))
        == terms.multiplier
        and SETTLEMENT.get(root.get("SettlementStyle")) == terms.settlement
        and str(root.get("ExerciseStyle", "")).lower() == terms.exercise_style
    )


def expiry_date(value):
    try:
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError):
        return None


def identifier(value):
    return int(str(value)) if str(value).isascii() and str(value).isdigit() else None


def normalize_quote(contract, row, binding, captured_at):
    quote = row.get("Quote") or {}
    if row.get("ErrorCode") not in (None, "None") or quote.get("ErrorCode") not in (
        None,
        "None",
    ):
        return None
    currency = (row.get("DisplayAndFormat") or {}).get("Currency")
    if currency is not None and currency != contract.quote_currency:
        return None
    prices = row.get("PriceInfoDetails") or {}
    details = row.get("InstrumentPriceDetails") or {}
    greeks = row.get("Greeks") or {}

    def scaled(name, scale):
        raw = number(greeks.get(name))
        return raw * scale if raw is not None and scale is not None else None

    def side(name):
        quality = quote.get(f"PriceType{name}")
        if quality not in {"Indicative", "OldIndicative", "Tradable"}:
            return None
        return option_price(quote.get(name))

    delayed = size(quote.get("DelayedByMinutes"))
    quality = [
        quote.get(f"PriceType{name}") or ""
        for name in ("Bid", "Ask")
        if side(name) is not None
    ]
    frozen = any(value.startswith("Old") for value in quality)
    market_data = (
        "delayed_frozen"
        if frozen and delayed
        else "frozen"
        if frozen
        else "delayed"
        if delayed
        else None
    )
    iv = scaled("MidVol", binding.iv_scale)
    analytics = {
        "implied_volatility": iv if iv is not None and iv >= 0 else None,
        "delta": normalized_delta(greeks.get("Delta")),
        "gamma": number(greeks.get("Gamma")),
        "theta": scaled("Theta", binding.theta_scale),
        "vega": scaled("Vega", binding.vega_scale),
        "rho": scaled("Rho", binding.rho_scale),
    }
    bid, ask = side("Bid"), side("Ask")
    result = OptionQuote(
        contract,
        "saxo",
        captured_at,
        tick_time(row.get("LastUpdated")),
        bid=bid,
        ask=ask,
        last=option_price(prices.get("LastTraded")),
        volume=size(prices.get("Volume")),
        open_interest=size(details.get("OpenInterest")),
        greeks=OptionGreeks(**analytics, source="mid")
        if any(value is not None for value in analytics.values())
        else None,
        market_data=market_data,
        delay_minutes=delayed,
        indicative=True,
    )
    return (
        result
        if any(
            getattr(result, field) is not None
            for field in ("bid", "ask", "last", "volume", "open_interest", "greeks")
        )
        else None
    )
