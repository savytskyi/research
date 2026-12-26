"""Configure a read-only option scan using the existing market catalog and gateway."""

from decimal import Decimal
import json
from pathlib import Path

from backend.common.data_providers import environment
from backend.common.paths import CHECKOUT, ROOT
from backend.markets.equities.catalog import load_catalog
from backend.markets.ibkr_specs import option_underlying_request
from backend.markets.instruments import FUTURES, INDEX_OPTIONS
from backend.markets.equities.option_chains import defaults, gateway_for

from .chain_collection import ListingTerms, OptionChainScan
from .config import load_config
from .domain import Underlying
from .ibkr_chain import IbkrChainProvider
from .providers import ProviderCapabilities
from .saxo_auth import SaxoToken
from .saxo_chain import SaxoBinding, SaxoChainProvider, SaxoSnapshotClient


class UnconfiguredProvider:
    def __init__(self, reason):
        self.reason = reason

    def capabilities(self, underlying):
        return ProviderCapabilities(False, limitations=(self.reason,))


def _listing_fields(values):
    if not isinstance(values, str):
        return values
    spec = INDEX_OPTIONS[values]
    return dict(
        venue=spec.exchange,
        series=values,
        multiplier=str(spec.multiplier),
        currency=spec.currency,
        exercise_style=spec.exercise_style,
        settlement=spec.settlement,
        deliverable=spec.deliverable,
    )


def listing_terms(values):
    return ListingTerms(**{**values, "multiplier": Decimal(str(values["multiplier"]))})


def _futures_fields(products):
    bindings = {}
    for product in products:
        spec = FUTURES[product]
        options = spec.options
        if options is None:
            raise ValueError(f"{product} has no registered monthly option series")
        bindings[product] = {
            options.monthly_class: dict(
                venue=spec.exchange,
                series=options.monthly_class,
                multiplier=str(spec.multiplier),
                currency=spec.currency,
                exercise_style=options.exercise_style,
                settlement=options.settlement,
                deliverable=options.deliverable,
            )
        }
    return bindings


def collection_config(root, config_path=None):
    root = Path(root)
    base = (
        Path(config_path)
        if config_path is not None
        else root / "config/option_collection.json"
    )
    if config_path is None and not base.is_file():
        base = CHECKOUT / "config/option_collection.json"
    collection = json.loads(base.read_text())
    local = root / "config/option_collection.local.json"
    if config_path is None and local.is_file():
        for provider, settings in json.loads(local.read_text()).items():
            if provider not in collection or not isinstance(settings, dict):
                raise ValueError(
                    f"Invalid local option collection settings for {provider}"
                )
            collection[provider].update(settings)
    ibkr = collection.get("ibkr", {})
    if "futures" not in ibkr and "futures_monthly" in ibkr:
        ibkr["futures"] = _futures_fields(ibkr["futures_monthly"])
    for listings in ibkr.get("equities", {}).values():
        for alias, terms in listings.items():
            listings[alias] = _listing_fields(terms)
    for name in ("bindings", "sim_bindings", "live_bindings"):
        for row in collection.get("saxo", {}).get(name, ()):
            if (terms := row.get("terms")) is not None:
                row["terms"] = _listing_fields(terms)
    return collection


def saxo_bindings(collection, realm):
    settings = collection.get("saxo", {})
    explicit = settings.get("bindings", ())
    reviewed = {(row["kind"], row["underlying_id"]) for row in explicit}
    return (
        *explicit,
        *(
            row
            for row in settings.get(f"{realm}_bindings", ())
            if (row["kind"], row["underlying_id"]) not in reviewed
        ),
    )


def new_scan(
    root=ROOT,
    *,
    timeout_seconds=90,
    config_path=None,
    provider_names=("ibkr", "saxo"),
    check_cancel=None,
):
    root = Path(root)
    collection = collection_config(root, config_path)
    providers = {}
    catalog = load_catalog(root / "config/equities.json")
    if "ibkr" in provider_names:
        # Share the scheduled equity options client ID under the same cross-process lock.
        config = load_config(root)
        try:
            config["ibkr"] = gateway_for(root, defaults(root), True).settings
        except ValueError as exc:
            providers["ibkr"] = UnconfiguredProvider(str(exc))
        else:
            ibkr = collection["ibkr"]
            futures = ibkr.get("futures", {})
            config["underlyings"] = {
                **{
                    product: option_underlying_request(product)
                    for product in futures
                    if product in FUTURES
                },
                **ibkr.get("futures_underlyings", {}),
                **config["underlyings"],
            }
            terms = {
                section: {
                    product: {
                        alias: listing_terms(values) for alias, values in rows.items()
                    }
                    for product, rows in ibkr.get(section, {}).items()
                }
                for section in ("equities", "futures")
            }
            providers["ibkr"] = IbkrChainProvider(
                root,
                catalog,
                terms["equities"],
                terms["futures"],
                config,
                market_data_type=ibkr.get("market_data_type", 3),
                quote_batch_size=ibkr.get("quote_batch_size", 16),
                max_templates=ibkr.get("max_templates", 256),
            )
    if "saxo" in provider_names:
        env = environment(root)
        saxo = collection.get("saxo", {})
        token = SaxoToken(root, env)
        bindings = {}
        for row in saxo_bindings(collection, token.realm):
            underlying = Underlying(row["kind"], row["underlying_id"])
            binding = SaxoBinding(
                **{
                    **{
                        key: value
                        for key, value in row.items()
                        if key not in {"kind", "underlying_id", "terms"}
                    },
                    "terms": listing_terms(row["terms"]),
                }
            )
            current = bindings.setdefault(underlying, [])
            if any(
                bound.terms.series == binding.terms.series
                or bound.root_id == binding.root_id
                for bound in current
            ):
                raise ValueError(f"Duplicate Saxo binding for {underlying.id}")
            current.append(binding)
        providers["saxo"] = SaxoChainProvider(
            SaxoSnapshotClient(
                root,
                token=None,
                renew_token=token,
                environment=token.realm,
                client_key=env.get("SAXO_CLIENT_KEY"),
                account_key=env.get("SAXO_ACCOUNT_KEY"),
            ),
            bindings,
            catalog=catalog,
            batch_size=saxo.get("batch_size", 50),
        )
    return OptionChainScan(
        providers, timeout_seconds=timeout_seconds, check_cancel=check_cancel
    )
