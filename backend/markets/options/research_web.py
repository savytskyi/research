"""Private dashboard reads for shared volatility and option chain research."""

import argparse
from dataclasses import asdict, is_dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import re
import signal
import sys
from zoneinfo import ZoneInfo

from backend.common.common import read_json
from backend.common.data_providers import environment
from backend.common.paths import ROOT
from backend.common.process_group import exit_on_term
from backend.common.redaction import redact_sensitive_text
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.providers import Unavailable
from backend.markets.equities.store import EquityStore
from backend.storage import for_root
from backend.storage.locks import LockTimeout, flock

from .analytics.chain_analytics import broker_chain
from .chain_collection import ChainFilter
from .config import load_config
from .models import GatewayError
from .rates import rate_provider
from .providers import CollectionUnavailable
from .research_chain import collection_config, new_scan, saxo_bindings
from .saxo_auth import SaxoToken
from .standard_equity import IBKR_PRIMARY, primary_venue, standard_terms
from .volatility import research
from .volatility.collection import STATE
from .volatility.service import HistoricalVolatility, LOOKBACKS, equity_closes
from .volatility.universe import universe, update_watchlist


def chain_catalog(root, catalog):
    config = collection_config(root)
    ibkr = config.get("ibkr", {}).get("equities", {})
    token = SaxoToken(root, environment(root))
    saxo = {
        (row["kind"], row["underlying_id"])
        for row in saxo_bindings(config, token.realm)
    }
    saxo_ready = token.configured()
    result = []
    for item in catalog.values():
        standard = standard_terms(item) is not None
        providers = []
        if standard or (item.id in ibkr and "ibkr" in item.references):
            providers.append("ibkr")
        if (item.kind, item.id) in saxo or (standard and saxo_ready):
            providers.append("saxo")
        if not providers:
            continue
        result.append(
            dict(
                id=item.id,
                symbol=item.symbol,
                name=item.name,
                kind=item.kind,
                currency=item.currency,
                venue=item.venue,
                providers=providers,
            )
        )
    return result


def chain_request(root, storage, item, provider, mode, params, now):
    underlying = item.option_underlying
    today = now.astimezone(ZoneInfo(item.timezone)).date()
    scan = new_scan(root, timeout_seconds=65, provider_names=(provider,))
    caps = scan.capabilities(underlying)[provider]
    if not caps.discovery:
        return dict(status="unavailable", issues=caps.limitations)
    # Live reads share the same broker pacing infrastructure. Keep only one
    # dashboard discovery/quote operation active across web workers.
    lock = flock(
        storage.settings.lock_dir / "research_chain_web.lock", exclusive=True, timeout=1
    )
    try:
        if mode == "expirations":
            provider_adapter = scan.providers[provider]
            try:
                expiries = provider_adapter.equity_expirations(
                    underlying, scan.deadline
                )
            except CollectionUnavailable as error:
                return dict(
                    status="unavailable", issues=[redact_sensitive_text(str(error))]
                )
            listings = [
                {"date": expiry, "series": series}
                for expiry, series in sorted(expiries)
                if expiry >= today
            ]
            try:
                data = equity_closes(
                    EquityStore(storage), item, today - timedelta(days=30), today, now
                )
            except LockTimeout:
                data = {}
            closes = data.get("closes", {})
            price_day = max(closes, default=None)
            return dict(
                status="ok" if listings else "empty",
                expirations=listings,
                price_day=price_day,
                reference_price=closes.get(price_day),
                price_source=data.get("price_source"),
            )
        expiry = date.fromisoformat(params.get("expiry", ""))
        if not today <= expiry <= today + timedelta(days=365 * 6):
            raise ValueError("Select an available future expiration")
        try:
            low, high = (
                Decimal(params.get(name, "")) for name in ("minStrike", "maxStrike")
            )
        except InvalidOperation as error:
            raise ValueError("Enter a minimum and maximum strike") from error
        if not all(
            bound.is_finite() and 0 <= bound <= 100_000_000 for bound in (low, high)
        ):
            raise ValueError("Strike limits must be between 0 and 100,000,000")
        series = params.get("series", "")
        if not series:
            raise ValueError("Select an option series")
        result = scan.collect(
            underlying,
            ChainFilter(expiry, expiry, low, high, series=frozenset({series})),
            provider=provider,
            required_fields=frozenset({"bid", "ask"}),
            as_of=now,
        )
        quotes = (
            {quote.contract: quote for quote in result.chain.quotes}
            if result.chain
            else {}
        )
        return dict(
            status=result.status,
            issues=[
                redact_sensitive_text(issue)
                for attempt in result.attempts
                for issue in attempt.issues
            ],
            provider=provider,
            captured_at=result.chain.captured_at if result.chain else None,
            analytics=broker_chain(
                result.chain,
                rate_provider(
                    load_config(root)["volatility"]["rates"],
                    root,
                )
                if quotes
                else None,
            ),
            contracts=[
                dict(
                    contract=mapping.contract,
                    reference=mapping.reference,
                    quote=asdict(quotes[mapping.contract])
                    if mapping.contract in quotes
                    else None,
                )
                for mapping in result.mappings
            ],
        )
    finally:
        lock.release()


def ticker_alias(symbol):
    return re.sub(r"^([A-Z]{1,5})[ .-]([A-Z])$", r"\1.\2", symbol.upper())


def discover_instrument(root, catalog, params):
    from backend.markets.equities.discover import (
        EXCHANGES,
        listing_from_match,
        register_listing,
    )
    from backend.markets.pricing.ibkr_history import AmbiguousStockListing

    symbol = params.get("symbol", "").strip().upper()
    exchange, separator, ticker = symbol.partition(":")
    venue = None
    if separator:
        venue = primary_venue(exchange, IBKR_PRIMARY) or {
            "NYSEARCA": "ARCX",
            "NYSEAMERICAN": "XASE",
            "BZX": "BATS",
        }.get(exchange, exchange)
        symbol = ticker
    scope = params.get("scope")
    con_id = params.get("conId")
    if scope not in ("scan", "collection", "watchlist"):
        raise ValueError("Select an instrument catalog")

    matches = [
        item
        for item in catalog.values()
        if ticker_alias(item.symbol) == ticker_alias(symbol)
        and (venue is None or item.venue == venue)
        and (
            con_id is None
            or (
                (reference := item.references.get("ibkr"))
                and reference.value == str(con_id)
            )
        )
    ]
    if not matches:
        broker_exchange = next(
            (name for name, mic in EXCHANGES.items() if mic == venue), None
        )
        if venue and not broker_exchange:
            raise ValueError(f"{exchange} is outside the broker discovery scope")
        try:
            catalog, item = register_listing(
                root, symbol, con_id=con_id, primary_exchange=broker_exchange
            )
            matches = [item]
        except AmbiguousStockListing as error:
            choices = []
            for match in error.matches:
                try:
                    row = listing_from_match(match, symbol)
                except ValueError:
                    continue
                if venue is None or row["venue"] == venue:
                    choices.append(
                        dict(
                            symbol=row["symbol"],
                            name=row["name"],
                            venue=row["venue"],
                            conId=match["con_id"],
                        )
                    )
            if not choices:
                raise ValueError(f"{symbol} has no supported listing") from error
            return dict(choices=choices)

    if scope == "scan":
        supported = {
            row["id"]: row
            for row in chain_catalog(root, {item.id: item for item in matches})
        }
    elif scope == "collection":
        supported = {
            target.underlying.id: research.instrument(target)
            for target in universe(root, catalog, selection="available").values()
        }
    else:
        supported = {item.id: {} for item in matches}
    instruments = []
    for item in matches:
        details = supported.get(item.id)
        instruments.append(
            dict(
                id=item.id,
                key=f"{item.kind}:{item.id}",
                kind=item.kind,
                symbol=item.symbol,
                name=item.name,
                venue=item.venue,
                currency=item.currency,
                unavailable="Listing is outside this catalog"
                if details is None
                else None,
                **{
                    name: value
                    for name, value in (details or {}).items()
                    if name in ("sources", "providers")
                },
            )
        )
    return dict(instruments=instruments)


def request(root, command, params, now):
    catalog = load_catalog(root / "config/equities.json")
    if command == "collection":
        status = read_json(root / STATE, {}) or {}
        targets = universe(root, catalog, now=now)
        available = universe(root, catalog, selection="available")
        return dict(
            checked_at=status.get("checked_at"),
            rows=[
                dict(
                    research.instrument(target),
                    expected=target.sessions.latest(now),
                    collection=status.get("instruments", {}).get(key),
                )
                for key, target in targets.items()
            ],
            candidates=[
                research.instrument(target)
                for key, target in available.items()
                if key not in targets and not target.retirement(now)
            ],
        )
    if command == "discover-instrument":
        return discover_instrument(root, catalog, params)
    if command == "update-collection":
        action = params.get("action")
        if action == "discover":
            from backend.markets.equities.discover import register_listing

            symbol = params.get("instrument")
            if not isinstance(symbol, str):
                raise ValueError("Enter a US equity or ETF ticker")
            catalog, item = register_listing(root, symbol)
            update_watchlist(root, catalog, "add", f"{item.kind}:{item.id}")
            return {"ok": True}
        if action not in ("add", "remove", "restore"):
            raise ValueError("Select an available collection action")
        update_watchlist(
            root, catalog, action, params.get("instruments", params.get("instrument"))
        )
        return {"ok": True}
    if command == "chain-instruments":
        return {"instruments": chain_catalog(root, catalog)}
    storage = for_root(root, overrides={"lock_timeout": 8, "read_idle_seconds": 0})
    if command in ("expirations", "chain"):
        identifier, provider = params.get("instrument"), params.get("provider")
        if not any(
            row["id"] == identifier and provider in row["providers"]
            for row in chain_catalog(root, catalog)
        ):
            raise ValueError("Select a reviewed instrument and provider")
        return chain_request(
            root, storage, catalog[identifier], provider, command, params, now
        )
    lookback = params.get("lookback") or "1Y"
    if lookback not in LOOKBACKS:
        raise ValueError("Select a supported lookback")
    service = HistoricalVolatility(storage, EquityStore(storage), catalog)
    if command == "monitor":
        return research.monitor(
            root, service, catalog, now, lookback, params.get("query", "")
        )
    available = universe(root, catalog, selection="available")
    key = params.get("instrument")
    target = available.get(key) or dict(
        research.archived_targets(service, available)
    ).get(key)
    if target is None:
        raise ValueError("Select an instrument in the Research volatility catalog")
    return research.detail(
        root,
        service,
        target,
        now,
        lookback,
        collection_status=research.inactive_status(
            target, universe(root, catalog, now=now), now
        ),
    )


def respond(command, params):
    try:
        return dict(ok=True, data=request(ROOT, command, params, datetime.now(UTC)))
    except ValueError as error:
        return dict(ok=False, status=400, error=redact_sensitive_text(str(error)))
    except (Unavailable, GatewayError) as error:
        return dict(ok=False, status=503, error=redact_sensitive_text(str(error)))
    except LockTimeout:
        return dict(
            ok=False, status=503, error="Market data is busy. Try again shortly."
        )


def write(payload):
    print(
        json.dumps(
            payload,
            default=lambda value: asdict(value) if is_dataclass(value) else str(value),
        ),
        flush=True,
    )


def serve():
    """Answer archived reads one at a time, keeping imports and exchange calendars loaded."""
    signal.signal(signal.SIGTERM, exit_on_term)
    for line in sys.stdin:
        call = json.loads(line)
        try:
            write(
                dict(id=call["id"], ok=True, result=respond(call["op"], call["args"]))
            )
        except Exception as error:
            detail = redact_sensitive_text(
                f"{type(error).__name__}: {error}", include_environment=True
            )
            print(f"research_web.serve: {detail}", file=sys.stderr, flush=True)
            write(dict(id=call["id"], ok=False, error=detail))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "monitor",
            "instrument",
            "collection",
            "update-collection",
            "discover-instrument",
            "chain-instruments",
            "expirations",
            "chain",
            "serve",
        ),
    )
    parser.add_argument("params", default="{}", nargs="?")
    args = parser.parse_args()
    if args.command == "serve":
        return serve()
    try:
        params = json.load(sys.stdin) if args.params == "-" else json.loads(args.params)
    except ValueError as error:
        return write(dict(ok=False, status=400, error=str(error)))
    write(respond(args.command, params))


if __name__ == "__main__":
    main()
