"""Wire Strategy Finder to Research catalogs, collection and volatility history."""

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.common.paths import ROOT
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.store import EquityStore
from backend.markets.equities.volatility_history import equity_iv_series
from backend.markets.pricing.contracts import settlement_history
from backend.storage import for_root
from backend.storage.locks import LockTimeout

from ..domain import Underlying
from ..margin import MarginMode, MarginSession
from ..saxo_chain import SaxoChainProvider
from ..saxo_margin import SaxoMarginEstimator
from ..standard_equity import occ_root, option_instrument, standard_terms
from ..research_chain import collection_config, new_scan
from ..volatility.research import primary
from ..volatility.service import (
    HistoricalVolatility,
    equity_closes,
    realized_for_sessions,
)
from ..volatility.sessions import Sessions
from ..volatility.universe import Target, universe
from .history import ResearchContext, VolatilityContext
from .scan import ScanInstrument, StrategyScanner


def exact_future_closes(root, underlying, *, end):
    product, _, delivery = underlying.id.partition(":")
    month = f"{delivery[:4]}-{delivery[4:]}"
    return {
        day: row["settlement"]
        for row in settlement_history(root, product)
        if str(row["delivery_month"])[:7] == month
        and (day := date.fromisoformat(row["date"])) <= end
        and row["settlement"] is not None
    }


def volatility_context(service, target, series_underlying, closes, config, as_of):
    sessions = target.sessions
    native = equity_iv_series(target.item) if target.item else None
    summaries = [
        service.analytics(
            series,
            sessions,
            as_of=as_of,
            lookback=config.volatility_lookback,
            closes=closes or None,
            rv_returns=config.rv_returns,
        )
        for series in service.series(series_underlying)
        if series.kind in ("implied", "volatility_index")
        and (series.tenor_days == 30 or series == native)
    ]
    selected = primary(summaries, native)
    if selected:
        rv = selected["realized"]
        fresh = selected["last"] == selected["expected"]
        value = rv["value"] if rv else None
        context = VolatilityContext(
            selected["series"],
            selected["status"],
            selected["iv"],
            selected["rank"] if fresh else None,
            selected["percentile"] if fresh else None,
            value,
            selected["observations"],
            selected["last"],
            target.underlying if value is not None else None,
            config.rv_returns if value is not None else None,
            selected["iv"] ** 2 - value**2
            if value is not None
            and fresh
            and selected["series"].underlying == target.underlying
            and selected["series"].tenor_days == config.rv_returns == 30
            else None,
            shorter_ranking=selected["shorter_ranking"],
        )
    else:
        expected = sessions.latest(as_of)
        value = realized_for_sessions(sessions, expected, closes, config.rv_returns)[
            "value"
        ]
        context = VolatilityContext(
            realized=value,
            realized_underlying=target.underlying if value is not None else None,
            realized_returns=config.rv_returns if value is not None else None,
        )
    return context


def new_research_scanner(root=ROOT) -> StrategyScanner:
    root = Path(root)
    catalog = load_catalog(root / "config/equities.json")
    collection = collection_config(root)
    storage = for_root(root, overrides={"lock_timeout": 4, "read_idle_seconds": 0})
    service = HistoricalVolatility(storage, EquityStore(storage), catalog)
    histories = universe(root, catalog, selection="available")
    equity_bindings = collection.get("ibkr", {}).get("equities", {})
    future_bindings = collection.get("ibkr", {}).get("futures", {})
    alternative_bindings = {
        f"{row['kind']}:{row['underlying_id']}"
        for row in collection.get("saxo", {}).get("bindings", ())
    }

    def resolve(key):
        kind, _, identifier = key.partition(":")
        if kind == "future":
            product, _, delivery = identifier.partition(":")
            if (
                len(delivery) != 6
                or not delivery.isascii()
                or not delivery.isdigit()
                or not 1 <= int(delivery[4:]) <= 12
                or product not in future_bindings
                and key not in alternative_bindings
            ):
                raise ValueError(f"Select a reviewed exact futures delivery: {key}")
            product_target = histories.get(f"future:{product}")
            tz = (
                product_target.sessions.timezone
                if product_target
                else "America/New_York"
            )
            return ScanInstrument(Underlying("future", identifier), ZoneInfo(tz))
        item = option_instrument(catalog, identifier)
        if item and identifier not in catalog and key not in alternative_bindings:
            # Browser watchlists can still contain the original discovery key
            # after that listing has gained a durable catalog binding.
            matches = [
                candidate
                for candidate in catalog.values()
                if candidate.kind == kind
                and candidate.currency == item.currency
                and "ibkr" in candidate.references
                and standard_terms(candidate)
                and occ_root(candidate.symbol) == occ_root(item.symbol)
            ]
            if len(matches) == 1:
                item = matches[0]
        if (
            item
            and item.kind == kind
            and (
                standard_terms(item)
                or identifier in equity_bindings
                or key in alternative_bindings
            )
        ):
            return ScanInstrument(item.option_underlying, ZoneInfo(item.timezone))
        if key in alternative_bindings and (target := histories.get(key)) is not None:
            return ScanInstrument(target.underlying, ZoneInfo(target.sessions.timezone))
        raise ValueError(f"Select a supported options instrument: {key}")

    def get_history(instrument, as_of, config):
        underlying = instrument.underlying
        key = f"{underlying.kind}:{underlying.id}"
        target = histories.get(key)
        series_underlying = underlying
        if underlying.kind == "future":
            product = histories.get(f"future:{underlying.id.split(':', 1)[0]}")
            if product:
                # The shared IV series is a rolling product benchmark. The
                # underlying field distinguishes it from this delivery's RV.
                if not any(
                    s.kind == "implied" and s.tenor_days == 30
                    for s in service.series(underlying)
                ):
                    series_underlying = product.underlying
                target = replace(
                    product,
                    underlying=underlying,
                    sessions=replace(
                        product.sessions,
                        capture_start=None,
                        capture_end=None,
                    ),
                )
        if target is None:
            item = catalog.get(underlying.id)
            if item is None:
                return ResearchContext()
            target = Target(
                underlying, Sessions("XNYS", timezone=item.timezone), (), item
            )
        try:
            expected = target.sessions.latest(as_of)
            if underlying.kind == "future":
                closes = exact_future_closes(root, underlying, end=expected)
            elif target.item:
                closes = equity_closes(
                    service.equity.store,
                    target.item,
                    expected - timedelta(days=1250),
                    expected,
                    as_of,
                )["closes"]
            else:
                closes = {}
            context = volatility_context(
                service, target, series_underlying, closes, config, as_of
            )
        except LockTimeout:
            return ResearchContext(VolatilityContext(status="busy"))
        # Catalog prices may be sparse. Keep only the available dated closes.
        reference = closes.get(expected)
        return ResearchContext(
            context,
            tuple((day, value) for day, value in closes.items() if value is not None),
            reference_close=(expected, reference) if reference is not None else None,
        )

    def collection_for(config, check):
        supported = set(collection.keys())
        names = (config.provider, *config.fallback)
        if set(names) - supported:
            raise ValueError("Unknown options provider")
        return new_scan(
            root,
            timeout_seconds=config.timeout_seconds,
            provider_names=names,
            check_cancel=check,
        )

    def margin_for(config, collector, check):
        providers = {}
        if config.mode != MarginMode.THEORETICAL and "saxo" in config.brokers:
            provider = collector.providers.get("saxo")
            if provider is None:
                try:
                    provider = new_scan(root, provider_names=("saxo",)).providers[
                        "saxo"
                    ]
                except (KeyError, OSError, ValueError):
                    provider = None
            if isinstance(provider, SaxoChainProvider):
                providers["saxo"] = SaxoMarginEstimator(provider)
        return MarginSession(
            config,
            providers,
            check=check,
            unavailable={
                "ibkr": "IBKR What-If is unavailable with the read-only TWS API"
            },
        )

    return StrategyScanner(
        resolve, collection_for, get_history, create_margin=margin_for
    )
