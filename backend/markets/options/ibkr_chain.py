"""Research adapter for the existing read-only IBKR market-data gateway."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from math import exp, sqrt
from pathlib import Path
from statistics import NormalDist
import time

from backend.common.data_providers import ProviderDisabled, require
from backend.common.testguard import under_test
from backend.markets.equities import option_chains
from backend.markets.instruments import futures_multiplier_conflict
from backend.markets.pricing.futures_history import options_lane_busy

from . import market_data_lock
from .analytics.formulas import canonical_greek, price_magnifier, quote_unit_greek
from .chain_collection import (
    ChainListings,
    QUOTE_FIELDS,
    QuoteBatch,
    unambiguous_mappings,
)
from .chain_values import decimal_value, tick_time
from .collector import chunks
from .discovery import option_months, parse_expiry
from .expiration import contract_expiration, futures_expiration, next_cash_session
from .domain import ContractMapping, OptionGreeks, OptionQuote
from .ibkr import IbkrGateway
from .models import GatewayConnectError, GatewayError
from .providers import CollectionUnavailable, ProviderCapabilities
from .standard_equity import (
    IBKR_PRIMARY,
    occ_root,
    option_instrument,
    primary_venue,
    standard_terms,
)
from .values import future_fields, option_fields, reference_price

FEEDS = {1: "live", 2: "frozen", 3: "delayed", 4: "delayed_frozen"}
OPTION_WAIT = dict(min_wait=2, quiet=2, timeout=7)

MARKET_DATA_ERRORS = {
    200: "IBKR did not recognize the qualified contract for market data",
    354: "IBKR market-data subscription is missing",
    10089: "IBKR market data requires an additional API subscription",
    10090: "Some IBKR market-data fields require a subscription",
    10091: "Some IBKR market-data fields require an additional API subscription",
    10167: "IBKR live market-data subscription is missing (delayed data may be available)",
    10168: "IBKR market-data subscription is missing and delayed data is disabled",
    10186: "IBKR market-data subscription is missing and delayed data is disabled",
    10197: "IBKR market data is blocked by a competing session",
}


LANE_POLL_SECONDS = 5
LINES_WAIT_SECONDS = 180


def normalize_quote(contract, result):
    raw = result.raw or {}
    fields = option_fields(raw, contract.right)
    magnifier = float(contract.price_magnifier)

    def model_amount(name):
        value = fields[name]
        return value * magnifier if value is not None else None

    names = ("iv", "delta", "gamma", "theta", "vega")
    for source in ("model", "last", "bid", "ask"):
        greeks = [fields[f"{source}_{name}"] for name in names]
        if any(value is not None for value in greeks):
            iv, delta, gamma, theta, vega = greeks
            if delta is None:
                delta = canonical_greek(fields, "delta")
            greeks = OptionGreeks(
                iv if iv is not None and iv >= 0 else None,
                delta,
                quote_unit_greek(gamma, "gamma", magnifier),
                quote_unit_greek(theta, "theta", magnifier),
                quote_unit_greek(vega, "vega", magnifier),
                source=source,
            )
            break
    else:
        greeks = None
    return OptionQuote(
        contract,
        "ibkr",
        result.captured_at,
        tick_time(result.last_tick_at),
        bid=fields["bid"],
        ask=fields["ask"],
        last=fields["last"],
        volume=fields["volume"]
        if fields["volume"] is not None
        else fields["option_volume"],
        open_interest=fields["open_interest"],
        greeks=greeks,
        market_data=FEEDS.get(fields["market_data_type"]),
        dividend_pv=model_amount("model_pv_dividend"),
        model_underlying_price=model_amount("model_und_price"),
        model_price=model_amount("model_opt_price"),
        model_implied_volatility=fields["model_iv"],
        bid_implied_volatility=fields["bid_iv"],
        underlying_price=next(
            (
                model_amount(f"{source}_und_price")
                for source in ("model", "last", "bid", "ask")
                if fields[f"{source}_und_price"] is not None
            ),
            None,
        ),
    )


def sample_equity_templates(templates, filters, spot, iv, limit):
    """Allocate the existing request cap across expiries, sides and requested legs."""
    groups = {}
    for key in templates:
        groups.setdefault((key[1], key[2], key[4]), []).append(key)
    ranked = {}
    normal = NormalDist()
    for (_, day, right), keys in groups.items():
        expiry = exact_date(day)
        targets = [
            t
            for t in filters.strike_targets
            if t.right == right and t.first_expiry <= expiry <= t.last_expiry
        ]
        if spot is None:
            centers = [float((filters.min_strike + filters.max_strike) / 2)]
        else:
            centers = []
            underlying = float(spot)
            direction = 1 if right == "C" else -1
            if filters.as_of_date is not None:
                years = max(1, (expiry - filters.as_of_date).days) / 365
                for target in targets:
                    if target.delta is None:
                        center = underlying * (1 + direction * (target.otm or 0))
                        centers.append(center)
                    else:
                        z = normal.inv_cdf(min(0.99, max(0.01, target.delta)))
                        # When IBKR has no underlying IV, spread the sample over
                        # plausible moneyness bands. Actual Greeks still decide.
                        vols = (iv,) if iv is not None else (0.25, 0.45, 0.15)
                        for vol in vols:
                            root_var = vol * sqrt(years)
                            center = underlying * exp(
                                0.5 * root_var**2 - direction * z * root_var
                            )
                            centers.append(center)
                            if target.wing_cash:
                                centers.append(
                                    center + direction * target.wing_cash / 100
                                )
            if not centers:
                centers = [underlying]
        # Never let a deep wing center dominate a manual range. Deduplicate
        # nearest strikes before spending the next round on their neighbors.
        for center in dict.fromkeys(centers):
            candidates = sorted(
                keys, key=lambda key: (abs(float(key[3]) - center), key[3])
            )
            for rank, key in enumerate(candidates[:limit]):
                ranked[key] = min(ranked.get(key, limit), rank)
    return sorted(
        ranked, key=lambda key: (ranked[key], key[2], key[1], key[4], key[3])
    )[:limit]


class IbkrChainProvider:
    def __init__(
        self,
        root,
        catalog,
        equity_terms,
        future_terms,
        config,
        *,
        market_data_type=3,
        gateway_factory=IbkrGateway,
        quote_batch_size=16,
        max_templates=256,
    ):
        self.root = Path(root)
        self.catalog = catalog
        self.equity_terms = equity_terms
        self.future_terms = future_terms
        self.config = config
        self.market_data_type = market_data_type
        self.gateway_factory = gateway_factory
        self.quote_batch_size = quote_batch_size
        self.max_templates = max_templates
        self.registered = {}
        self.definitions = {}
        self.qualified = {}
        self.future_months = {}
        self.spot = {}
        self.underlying_iv = {}
        self.next_lease = 0.0
        self.connect_failure = None
        lines = (
            config["collection"]["max_market_data_lines"]
            - config["collection"]["reserved_lines"]
        )
        if (
            market_data_type not in FEEDS
            or not 1 <= quote_batch_size <= min(lines, 32)
            or not 1 <= max_templates <= 1024
        ):
            raise ValueError("Invalid IBKR research market-data settings")

    def capabilities(self, underlying):
        if underlying.kind == "future":
            product, _, delivery = underlying.id.partition(":")
            supported = (
                product in self.future_terms
                and product in self.config["underlyings"]
                and len(delivery) == 6
                and delivery.isascii()
                and delivery.isdigit()
                and 1 <= int(delivery[4:]) <= 12
            )
        else:
            item = option_instrument(self.catalog, underlying.id)
            supported = (
                item is not None
                and item.option_underlying == underlying
                and (
                    (underlying.id in self.equity_terms and "ibkr" in item.references)
                    or standard_terms(item) is not None
                )
            )
        if not supported:
            return ProviderCapabilities(
                False,
                limitations=(
                    "IBKR requires reviewed listing terms and an exact underlying binding",
                ),
            )
        return ProviderCapabilities(
            True,
            QUOTE_FIELDS - {"rho"},
            (
                "Greeks, volume and open interest depend on the feed and market-data entitlement",
                "Rho is unavailable",
            ),
            listing_series=frozenset(
                terms.series for terms in self.equity_terms[underlying.id].values()
            )
            if underlying.kind == "index"
            else None,
        )

    @contextmanager
    def _gateway(self, deadline, *, preview_factory=None, request_timeout=6):
        if under_test() and (
            self.gateway_factory is IbkrGateway or preview_factory is not None
        ):
            raise RuntimeError("Use a synthetic gateway for IBKR research tests")
        try:
            require("ibkr", self.root)
            remaining = deadline.remaining()
            if self.connect_failure is not None:
                retry_at, reason = self.connect_failure
                if time.monotonic() < retry_at:
                    raise CollectionUnavailable(reason)
                self.connect_failure = None
            # Give the scheduler and the futures curve a chance to acquire the lines
            # between the scan's small leases.
            pause = min(max(0, self.next_lease - time.monotonic()), remaining)
            if pause:
                time.sleep(pause)
            # A scheduled snapshot has priority. Wait for it within this scan's
            # deadline instead of failing every remaining instrument at once.
            while reason := options_lane_busy(self.root):
                try:
                    left = deadline.remaining()
                except CollectionUnavailable:
                    left = 0
                if left <= LANE_POLL_SECONDS:
                    raise CollectionUnavailable(reason)
                time.sleep(LANE_POLL_SECONDS)
            purpose = (
                "options margin preview" if preview_factory else "options research scan"
            )
            # Scheduled jobs hold the lines for a few minutes at most. Wait within
            # the scan deadline; the poll checks cancellation and the deadline.
            wait = min(LINES_WAIT_SECONDS, max(0, deadline.remaining() - 1))

            def poll(seconds):
                deadline.remaining()
                time.sleep(seconds)

            with market_data_lock.hold(
                self.root, purpose, wait_seconds=wait, sleep=poll
            ) as permit:
                if not permit.acquired:
                    raise CollectionUnavailable(
                        f"IBKR market-data lines held by {permit.describe()}"
                    )
                settings = dict(
                    self.config["ibkr"],
                    market_data_type=self.market_data_type,
                    connect_attempts=1,
                    connect_timeout_seconds=min(4, deadline.remaining()),
                    request_attempts=1,
                    request_timeout_seconds=min(request_timeout, deadline.remaining()),
                )
                gateway = (preview_factory or self.gateway_factory)(settings)
                try:
                    try:
                        gateway.connect()
                    except GatewayConnectError as exc:
                        # Keep a disconnected scan from taking the shared lease
                        # and opening the same failing socket for each ticker.
                        self.connect_failure = (time.monotonic() + 10, str(exc))
                        raise
                    settings["request_timeout_seconds"] = min(
                        request_timeout, deadline.remaining()
                    )
                    yield gateway
                finally:
                    gateway.close()
                    self.next_lease = time.monotonic() + 0.25
        except (GatewayError, ProviderDisabled, OSError) as exc:
            raise CollectionUnavailable(str(exc)) from exc

    def discover_options(self, underlying, filters, deadline):
        if underlying.kind == "future":
            return self._futures(underlying, filters, deadline)
        return self._equity(underlying, filters, deadline)

    def _equity_definitions(self, underlying, deadline):
        item = option_instrument(self.catalog, underlying.id)
        if underlying not in self.definitions:
            # Use the scheduled equity collector's request budget for definition discovery.
            with self._gateway(deadline, request_timeout=14) as gateway:
                qualified = self._qualify_equity(gateway, item)
                gateway.settings["request_timeout_seconds"] = min(
                    14, deadline.remaining()
                )
                self.definitions[underlying] = (
                    qualified,
                    option_chains.option_definitions(gateway, qualified),
                )
        return self.definitions[underlying]

    def _qualify_equity(self, gateway, item):
        ref = item.references.get("ibkr")
        if ref is not None:
            con_id = int(ref.value)
            if con_id not in gateway.qualify({con_id: ref.exchange}):
                raise CollectionUnavailable("IBKR did not qualify the mapped listing")
            qualified = gateway.contracts[con_id]
        else:
            from ib_async import Stock

            matches = (
                gateway._request(
                    "qualify US equity listing",
                    lambda: gateway.ib.reqContractDetailsAsync(
                        Stock(
                            item.symbol.replace(".", " ").replace("-", " "),
                            "SMART",
                            item.currency,
                        )
                    ),
                )
                or ()
            )
            contracts = {
                row.contract.conId: row.contract
                for row in matches
                if row.contract.conId > 0
                and row.contract.secType == "STK"
                and row.contract.currency == item.currency
                and (venue := primary_venue(row.contract.primaryExchange, IBKR_PRIMARY))
                and item.venue in {"US", venue}
                and occ_root(row.contract.symbol) == occ_root(item.symbol)
            }
            if len(contracts) != 1:
                raise CollectionUnavailable(
                    "IBKR found no unique matching primary listing"
                )
            qualified = next(iter(contracts.values()))
        expected = "IND" if item.kind == "index" else "STK"
        if qualified.secType != expected or qualified.currency != item.currency:
            raise CollectionUnavailable("IBKR underlying terms differ from the listing")
        return qualified

    def _equity_terms(self, underlying, qualified):
        reviewed = self.equity_terms.get(underlying.id)
        if reviewed:
            return reviewed
        item = option_instrument(self.catalog, underlying.id)
        venue = primary_venue(qualified.primaryExchange, IBKR_PRIMARY)
        spec = standard_terms(item, primary=venue)
        if (
            spec is None
            or occ_root(qualified.symbol) != occ_root(item.symbol)
            or venue is None
            or item.venue not in {"US", venue}
        ):
            raise CollectionUnavailable("IBKR could not verify the US primary listing")
        return {occ_root(qualified.symbol): spec}

    def equity_expirations(self, underlying, deadline):
        qualified, chains = self._equity_definitions(underlying, deadline)
        terms = self._equity_terms(underlying, qualified)
        return {
            (expiry, spec.series)
            for chain in chains
            if (spec := terms.get(chain.tradingClass)) is not None
            and decimal_value(chain.multiplier) == spec.multiplier
            for day in chain.expirations
            if (expiry := chain_expiration(day, spec)) is not None
        }

    def _equity(self, underlying, filters, deadline):
        from ib_async import Option

        qualified, chains = self._equity_definitions(underlying, deadline)
        terms = self._equity_terms(underlying, qualified)
        templates = {}
        for chain in sorted(
            chains, key=lambda row: (row.exchange != "SMART", row.exchange)
        ):
            spec = terms.get(chain.tradingClass)
            if spec is None or decimal_value(chain.multiplier) != spec.multiplier:
                continue
            for day in sorted(chain.expirations):
                expiry = chain_expiration(day, spec)
                if expiry is None or not filters.accepts_expiry(expiry):
                    continue
                for strike in sorted(chain.strikes):
                    value = decimal_value(strike)
                    if value is None:
                        continue
                    for right in sorted(filters.rights):
                        if not filters.accepts(
                            expiry,
                            value,
                            right,
                            spec.series,
                        ):
                            continue
                        key = (underlying, chain.tradingClass, day, value, right)
                        templates.setdefault(
                            key,
                            Option(
                                qualified.symbol,
                                day,
                                strike,
                                right,
                                exchange=chain.exchange,
                                currency=qualified.currency,
                                multiplier=chain.multiplier,
                                tradingClass=chain.tradingClass,
                            ),
                        )
        issues = []
        limit = min(self.max_templates, 5 * self.quote_batch_size)
        if len(templates) > limit:
            spot = self._equity_spot(underlying, qualified, deadline)
            if spot is None and (
                filters.min_strike is None or filters.max_strike is None
            ):
                raise CollectionUnavailable(
                    "IBKR could not price the underlying to bound the chain. Enter a strike range."
                )
            selected = sample_equity_templates(
                templates, filters, spot, self.underlying_iv.get(underlying), limit
            )
            templates = {key: templates[key] for key in selected}
            strikes = [key[3] for key in templates]
            issues.append(
                f"IBKR sampled {len(templates)} contracts at strikes "
                f"{min(strikes):g}-{max(strikes):g} within the scan budget"
            )
        pending = [
            template for key, template in templates.items() if key not in self.qualified
        ]
        for batch in chunks(pending, 20):
            try:
                with self._gateway(deadline) as gateway:
                    rows, failures = option_chains.qualify_listed_options(
                        gateway, qualified, batch
                    )
                    errors = gateway.drain_session_errors()
                    failures += sum(error["code"] != 200 for error in errors)
                    self._register(gateway, rows)
            except CollectionUnavailable as exc:
                issues.append(str(exc))
                break
            if failures:
                issues.append("Some IBKR contract qualifications were unavailable")
            else:
                for template in batch:
                    self.qualified[template_key(underlying, template)] = ()
            for row in rows:
                key = (
                    underlying,
                    row.trading_class,
                    row.expiry,
                    decimal_value(row.strike),
                    row.right,
                )
                if key in templates:
                    self.qualified[key] = (*self.qualified.get(key, ()), row)
        unmatched = sum(self.qualified.get(key) == () for key in templates)
        if unmatched:
            issues.append(
                f"{unmatched} IBKR strike and expiration combinations were not listed"
            )
        rows = [row for key in templates for row in self.qualified.get(key, ())]
        return self._listings(underlying, filters, terms, rows, issues)

    def _futures(self, underlying, filters, deadline):
        product, delivery = underlying.id.split(":", 1)
        spec = self.config["underlyings"][product]
        terms = self.future_terms[product]
        if underlying not in self.definitions:
            with self._gateway(deadline) as gateway:
                matched = [
                    future
                    for future in gateway.futures(spec)
                    if future.contract_month == delivery
                    and future.trading_class == spec["future_trading_class"]
                ]
            if len(matched) != 1:
                raise CollectionUnavailable(
                    "IBKR did not qualify the exact futures delivery"
                )
            future = matched[0]
            if warning := futures_multiplier_conflict(future.symbol, future.multiplier):
                raise CollectionUnavailable(
                    f"IBKR future conId {future.con_id}: {warning}"
                )
            self.definitions[underlying] = future
        future = self.definitions[underlying]
        # IBKR looks up the option's own month. A January serial can expire in
        # December and deliver a March future, so include the month after expiry.
        # Keep the delivery key and require the exact underlying conId below.
        keys = set(
            month
            for first, last in filters.expiry_windows
            or ((filters.first_expiry, filters.last_expiry),)
            for month in option_months(
                [], first, last_month=last.replace(day=1) + timedelta(days=32)
            )
        )
        if future.contract_month:
            keys.add(future.contract_month[:6])
        if len(keys) > 24:
            raise CollectionUnavailable(
                "IBKR futures discovery limit reached; narrow the expiration window"
            )
        issues = []
        rows = []
        for month in sorted(keys):
            key = product, month
            if key not in self.future_months:
                try:
                    with self._gateway(deadline) as gateway:
                        found = gateway.option_contracts(
                            spec, month, trading_classes=terms
                        )
                        self._register(gateway, found)
                        self.future_months[key] = found
                except CollectionUnavailable as exc:
                    issues.append(str(exc))
                    continue
            rows.extend(
                row
                for row in self.future_months[key]
                if row.underlying_con_id == future.con_id
            )
        return self._listings(underlying, filters, terms, rows, issues)

    def _register(self, gateway, rows):
        for row in rows:
            if row.provider_reference is not None:
                self.registered[row.provider_reference] = gateway.contracts[row.con_id]

    def _listings(self, underlying, filters, terms, rows, issues):
        mappings = []
        for row in rows:
            spec = terms.get(row.trading_class)
            if (
                spec is None
                or row.provider_reference is None
                or row.right not in {"C", "P"}
            ):
                continue
            real = exact_date(row.details.get("realExpirationDate"))
            expiry = (
                real
                if spec.deliverable == "opening-settlement-value"
                else real or exact_date(row.expiry)
            )
            strike = decimal_value(row.strike)
            if (
                spec.venue == "OPRA"
                and spec.deliverable == "100-standard-shares"
                and not standard_option_symbol(row, spec, expiry, strike)
            ):
                issues.append("IBKR excluded contracts without a standard OCC symbol")
                continue
            if expiry is None or strike is None:
                issues.append("IBKR listings with incomplete identity were excluded")
                continue
            if not filters.accepts(expiry, strike, row.right, spec.series):
                continue
            if (
                row.currency != spec.currency
                or decimal_value(row.multiplier) != spec.multiplier
            ):
                issues.append(
                    "IBKR listings with mismatched currency or multiplier were excluded"
                )
                continue
            contract = spec.contract(underlying, expiry, strike, row.right)
            if underlying.kind == "future":
                timing = futures_expiration(
                    row.symbol,
                    row.trading_class,
                    row.expiry,
                    venue=spec.venue,
                    expiration_date=expiry,
                )
            else:
                timing = contract_expiration(contract)
            if timing is None:
                issues.append(
                    "IBKR excluded contracts with unverified expiration timing"
                )
                continue
            if underlying.kind == "future":
                contract = replace(
                    contract,
                    last_trade_date=timing.last_trade.date(),
                    price_magnifier=decimal_value(
                        price_magnifier(row.details, row.symbol)
                    ),
                )
            mappings.append(ContractMapping(contract, row.provider_reference))
        result = unambiguous_mappings(mappings)
        return ChainListings(
            result.mappings, tuple(dict.fromkeys((*issues, *result.issues)))
        )

    def _equity_spot(self, underlying, qualified, deadline):
        if underlying not in self.spot:
            item = option_instrument(self.catalog, underlying.id)
            reference = item.references.get("ibkr")
            exchange = reference.exchange if reference else qualified.exchange
            fields = self._reference_fields(
                qualified.conId, exchange, deadline, generic="106"
            )
            value = decimal_value(reference_price(fields)[0])
            iv = fields.get("implied_volatility")
            self.underlying_iv[underlying] = (
                iv if iv is not None and 0.01 <= iv <= 5 else None
            )
            self.spot[underlying] = value if value is not None and value > 0 else None
        return self.spot[underlying]

    def underlying_reference_price(self, contract, deadline):
        underlying = contract.underlying
        if underlying.kind == "future":
            future = self.definitions.get(underlying)
            if future is None or future.currency != contract.strike_currency:
                return None
            return self._reference_price(future.con_id, future.exchange, deadline)
        item = option_instrument(self.catalog, underlying.id)
        if item.currency != contract.strike_currency:
            return None
        qualified, _ = self._equity_definitions(underlying, deadline)
        return self._equity_spot(underlying, qualified, deadline)

    def _reference_price(self, con_id, exchange, deadline):
        fields = self._reference_fields(con_id, exchange, deadline)
        return decimal_value(reference_price(fields)[0])

    def _reference_fields(self, con_id, exchange, deadline, *, generic=""):
        with self._gateway(deadline) as gateway:
            if con_id not in gateway.qualify({con_id: exchange}):
                return future_fields({})
            wait = dict(
                OPTION_WAIT, timeout=min(OPTION_WAIT["timeout"], deadline.remaining())
            )
            result = gateway.snapshot([con_id], generic, wait).get(con_id)
        return future_fields((result.raw or {}) if result else {})

    def quote_options(self, mappings, deadline):
        quotes, issues, error_codes = [], [], set()
        silent = 0
        if len(mappings) > self.max_templates:
            return QuoteBatch(
                (),
                (
                    "IBKR quote limit reached; narrow expiration, strike or series filters",
                ),
            )
        for batch in chunks(mappings, self.quote_batch_size):
            for attempt in range(2):
                try:
                    with self._gateway(deadline) as gateway:
                        ids = {}
                        for mapping in batch:
                            contract = self.registered[mapping.reference]
                            gateway.contracts[contract.conId] = contract
                            ids[contract.conId] = mapping.contract
                        wait = dict(
                            OPTION_WAIT,
                            timeout=min(OPTION_WAIT["timeout"], deadline.remaining()),
                        )
                        results = gateway.snapshot(list(ids), "100,101", wait)
                    for con_id in ids:
                        result = results.get(con_id)
                        if result is None:
                            silent += 1
                            continue
                        error_codes.update(error["code"] for error in result.errors)
                        quote = normalize_quote(ids[con_id], result)
                        if quote.missing_fields != QUOTE_FIELDS:
                            quotes.append(quote)
                        elif not result.errors:
                            silent += 1
                    break
                except CollectionUnavailable as exc:
                    # Busy scans yield immediately to the existing jobs.
                    if attempt == 0 and isinstance(exc.__cause__, GatewayError):
                        continue
                    issues.append(str(exc))
                    break
            if issues:
                break
        issues.extend(
            f"{MARKET_DATA_ERRORS[code]} (code {code})"
            if code in MARKET_DATA_ERRORS
            else f"IBKR market-data error {code}"
            for code in sorted(error_codes)
        )
        if silent:
            issues.append(
                f"No IBKR option fields arrived within the quote wait for {silent} contracts"
            )
        return QuoteBatch(tuple(quotes), tuple(issues))


def standard_option_symbol(row, terms, expiry, strike):
    if expiry is None or strike is None or strike <= 0:
        return False
    # OSI encodes the option root, date, side and strike in thousandths.
    try:
        root = terms.series.partition("@")[0]
        symbol = f"{root:<6}{expiry:%y%m%d}{row.right}{int(strike * 1000):08d}"
    except (ValueError, OverflowError):
        return False
    return (
        strike * 1000 == int(strike * 1000)
        and len(symbol) == 21
        and (row.local_symbol or "") == symbol
    )


def chain_expiration(value, spec):
    day = exact_date(value)
    if day is None or spec.deliverable != "opening-settlement-value":
        return day
    # IBKR advertises the last trading date for these AM series. Actual
    # contract mappings still require the settlement date from contract details.
    return next_cash_session(day)


def exact_date(value):
    if isinstance(value, str) and len(value) == 8 and value.isdigit():
        try:
            return parse_expiry(value)
        except ValueError:
            pass
    return None


def template_key(underlying, template):
    return (
        underlying,
        template.tradingClass,
        template.lastTradeDateOrContractMonth,
        decimal_value(template.strike),
        template.right,
    )
