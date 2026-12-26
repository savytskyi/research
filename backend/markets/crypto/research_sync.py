"""Daily collection of free Crypto research feeds, with independent provider health."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import logging
from urllib.parse import quote

import requests

import backend.storage as storage
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common import app_settings
from backend.common.data_providers import (
    SETTINGS_ERROR,
    ProviderDisabled,
    environment,
    permission_overrides,
    require,
    switch,
)
from backend.common.file_lock import locked
from backend.common.redaction import redact_sensitive_text
from .http import MAX_RESPONSE, PublicApi, Throttled
from .research_metrics import ASSETS, CHAINS, NETWORKS, PROTOCOLS, STABLES
from . import research_providers as feeds
from .research_store import Batch, DB, DYDX_MARKETS, dydx_coverage

log = logging.getLogger(__name__)

SECTION_PROVIDERS = {
    "stablecoins": "defillama",
    "defi": "defillama",
    "perps": "dydx",
    "assets": "coingecko",
}

NETWORK_PROVIDERS = {
    "Coin Metrics": "coin_metrics",
    "Blockchain.com": "blockchain_com",
    "Blockchair": "blockchair",
    "PublicNode": "publicnode",
}
UNVERIFIED_HISTORY = ("incomplete", "Historical coverage is unverified")
GROUP_PROVIDERS = {
    "network": set(NETWORK_PROVIDERS.values()),
    **{group: {provider} for group, provider in SECTION_PROVIDERS.items()},
}


def issue_provider(group, label):
    if group == "network":
        return next(
            (
                provider
                for prefix, provider in NETWORK_PROVIDERS.items()
                if label.startswith(prefix + " ")
            ),
            None,
        )
    return SECTION_PROVIDERS.get(group)


class Client:
    def __init__(self, session, root):
        self.api = PublicApi(session, {}, root=root)
        self.delayed = {}
        self.catalog = None

    def get(self, host, path, params=None, *, max_response=MAX_RESPONSE):
        if host in self.delayed:
            raise self.delayed[host]
        self.api.spacing[host] = 2 if "coingecko" in host else 0.6
        try:
            return self.api.query(
                host + quote(path, safe="/:.-"),
                params=params,
                lane=host,
                max_response=max_response,
            )
        except Throttled as exc:
            self.delayed[host] = exc
            raise

    def coin_catalog(self):
        if self.catalog is None:
            rows = self.get(feeds.CM, "/catalog/asset-metrics")["data"]
            self.catalog = {
                row["metric"]: {
                    asset
                    for f in row["frequencies"]
                    if f["frequency"] == "1d"
                    for asset in f["assets"]
                }
                for row in rows
            }
        return self.catalog


def collect_group(
    name,
    today,
    starts,
    caps,
    profiles,
    market_histories,
    root,
    perps,
    stable_entities=(),
):
    batch, issues, skips, completed = Batch(), {}, {}, set()
    section_provider = SECTION_PROVIDERS.get(name)

    def record_denial(error):
        if error.settings_unavailable:
            issues["Provider settings"] = ("invalid_settings", SETTINGS_ERROR)
        else:
            skips[error.provider] = str(error)

    if section_provider:
        try:
            require(section_provider, root)
        except ProviderDisabled as error:
            record_denial(error)
            return batch, issues, skips, completed

    with requests.Session() as session:
        coingecko = app_settings.get("COINGECKO_DEMO_API_KEY", root)
        if name == "assets" and coingecko:
            session.headers["x-cg-demo-api-key"] = coingecko
        client = Client(session, root)

        def collect(
            label,
            function,
            *args,
            provider=section_provider,
            metadata=False,
            allow_empty=False,
            **kwargs,
        ):
            if provider in skips or "Provider settings" in issues:
                return None
            staged = Batch()
            try:
                require(provider, root)
                result = function(client, staged, *args, **kwargs)
            except ProviderDisabled as error:
                record_denial(error)
                return None
            except Exception as error:
                kind = (
                    "incomplete"
                    if isinstance(error, feeds.IncompleteDydxCoverage)
                    else "provider_failure"
                )
                issues[label] = (kind, redact_sensitive_text(error)[:280])
                log.warning("%s: %s", label, issues[label][1])
                return None
            records = staged.entities if metadata else staged.points
            if records or staged.dydx_verified:
                completed.add(label)
            elif not allow_empty:
                issues[label] = ("incomplete", "Provider returned no usable records")
            batch.entities.update(staged.entities)
            batch.points.update(staged.points)
            batch.dydx_verified.update(staged.dydx_verified)
            return result

        if name == "network":
            for asset in NETWORKS:
                collect(
                    f"Coin Metrics {asset.upper()}",
                    feeds.coin_metrics,
                    asset,
                    starts.get(asset),
                    today,
                    provider="coin_metrics",
                )
            caps.update(
                {
                    day: value
                    for (section, asset, metric, day), value in batch.points.items()
                    if section == name and asset == "btc" and metric == "market_cap"
                }
            )
            for path, metric in (
                ("difficulty", "difficulty"),
                ("estimated-transaction-volume", "volume"),
                ("estimated-transaction-volume-usd", "nvt"),
            ):
                collect(
                    f"Blockchain.com Bitcoin {metric}",
                    feeds.bitcoin_chart,
                    today,
                    path,
                    metric,
                    caps,
                    provider="blockchain_com",
                    # NVT requires matching Coin Metrics market caps.
                    allow_empty=metric == "nvt",
                )
            collect(
                "Blockchair Ethereum burn",
                feeds.ethereum_burn,
                today,
                provider="blockchair",
            )
            collect(
                "Blockchair Ethereum volume",
                feeds.ethereum_volume,
                today,
                provider="blockchair",
            )
            collect(
                "PublicNode Ethereum staking",
                feeds.ethereum_staking,
                today,
                provider="publicnode",
            )
        elif name == "stablecoins":
            collect("DefiLlama stablecoin snapshots", feeds.stable_snapshot, today)
            totals = collect(
                "DefiLlama global stablecoin history",
                feeds.stable_history,
                "all",
                "All USD-pegged stablecoins",
                today,
                kind="Global",
            )
            for coin, label in STABLES.items():
                collect(
                    f"DefiLlama {label} supply",
                    feeds.stable_history,
                    "all",
                    label,
                    today,
                    coin=coin,
                    kind="Stablecoin",
                    totals=totals,
                    known_entities=batch.entities.keys() | stable_entities,
                )
            for chain in CHAINS:
                collect(
                    f"DefiLlama {chain} stablecoins",
                    feeds.stable_history,
                    chain,
                    chain,
                    today,
                    totals=totals,
                )
            collect(
                "DefiLlama historical stablecoin prices",
                feeds.stable_prices,
                today,
                known_entities=batch.entities.keys() | stable_entities,
            )
        elif name == "defi":
            totals = collect("DefiLlama global TVL", feeds.global_tvl, today) or {}
            ranked_total = collect(
                "DefiLlama chain TVL rankings", feeds.chain_rankings, today
            )
            collect(
                "DefiLlama protocol TVL rankings",
                feeds.protocol_rankings,
                today,
                ranked_total or 0,
            )
            for chain in CHAINS:
                collect(
                    f"DefiLlama {chain} TVL",
                    feeds.tvl_chain,
                    chain,
                    today,
                    totals,
                    known_entities=batch.entities.keys(),
                )
            for slug in PROTOCOLS:
                collect(
                    f"DefiLlama {slug} TVL", feeds.tvl_protocol, slug, today, totals
                )
            for metric in ("dex", "fees", "revenue"):
                aggregate = collect(
                    f"DefiLlama global {metric}",
                    feeds.dimensions,
                    metric,
                    today,
                    known_entities=batch.entities.keys(),
                )
                protocols = (
                    ("uniswap-v3", "pancakeswap")
                    if metric == "dex"
                    else ("aave-v3", "uniswap", "hyperliquid", "lido", "ethena")
                )
                for slug in protocols:
                    collect(
                        f"DefiLlama {slug} {metric}",
                        feeds.dimensions,
                        metric,
                        today,
                        protocol=slug,
                        total_chart=aggregate,
                        known_entities=batch.entities.keys(),
                    )
                if metric == "dex":
                    for chain in ("Ethereum", "Solana", "Base", "BSC"):
                        collect(
                            f"DefiLlama {chain} DEX volume",
                            feeds.dimensions,
                            metric,
                            today,
                            chain=chain,
                            total_chart=aggregate,
                            known_entities=batch.entities.keys(),
                        )
            pools = collect("DefiLlama yield rankings", feeds.yields, today)
            for pool in pools or []:
                collect(
                    f"DefiLlama yield {pool['project']} {pool['symbol']}",
                    feeds.yield_history,
                    today,
                    pool,
                )
        elif name == "perps":
            for market, (days, boundary) in perps.items():
                collect(f"dYdX {market}", feeds.dydx, market, today, days, boundary)
        else:
            collect("CoinGecko asset market snapshots", feeds.gecko, today)
            for asset in market_histories[:2]:
                collect(
                    f"CoinGecko {asset.upper()} market cap history",
                    feeds.gecko_history,
                    asset,
                    today,
                )
            for asset in profiles[:2]:
                collect(
                    f"CoinGecko {asset.upper()} classifications",
                    feeds.gecko_profile,
                    asset,
                    metadata=True,
                )
    return batch, issues, skips, completed


def collect_research(
    root=ROOT,
    sections=tuple(GROUP_PROVIDERS),
    today=None,
    full=False,
    perps_markets=DYDX_MARKETS,
):
    with locked(root, "crypto_research_health"):
        return _collect_research(
            root, tuple(dict.fromkeys(sections)), today, full, perps_markets
        )


def _collect_research(root, sections, today, full, perps_markets):
    report = {"collected_at": utc_now(), "feeds": {}, "skips": {}, "groups": {}}
    if permission_overrides(root) is None:
        report["groups"] = dict.fromkeys(sections, "skipped")
        return finish_collection(
            root,
            report,
            {},
            {},
            {"Provider settings": ("invalid_settings", SETTINGS_ERROR)},
        )

    today = today or datetime.now(timezone.utc).date()
    db = storage.for_root(root).database_for(DB)
    starts, caps = {}, {}
    stable_entities = set()
    perps_days, verified = {}, {}
    profiles = list(ASSETS)
    market_histories = ["hype", "sol", "btc", "eth", "aave", "uni", "ltc", "doge"]
    if db.path.is_file():
        with db.read() as con:
            for entity, latest in con.execute("""
                SELECT entity, max(day) FROM crypto_research_daily
                WHERE section = 'network' AND metric = 'transactions'
                GROUP BY entity
            """).fetchall():
                starts[entity] = latest - timedelta(days=395)
            if "perps" in sections:
                perps_days, verified = dydx_coverage(con)
            if "stablecoins" in sections:
                stable_entities = set(
                    con.execute("""
                        SELECT section, entity FROM crypto_research_entities
                        WHERE section = 'stablecoins' AND kind = 'Stablecoin'
                    """).fetchall()
                )
            caps = dict(
                con.execute("""
                SELECT day, value FROM crypto_research_daily
                WHERE section = 'network' AND entity = 'btc' AND metric = 'market_cap'
            """).fetchall()
            )
            if not full:
                existing = {
                    row[0]
                    for row in con.execute(
                        """
                    SELECT entity FROM crypto_research_daily
                    WHERE section = 'assets' AND metric = 'market_cap' AND day <= ?
                    GROUP BY entity HAVING count(*) > 30
                """,
                        [today - timedelta(days=60)],
                    ).fetchall()
                }
                market_histories = [
                    asset for asset in market_histories if asset not in existing
                ]
                known = {
                    row[0]
                    for row in con.execute(
                        "SELECT entity FROM crypto_research_entities WHERE section = 'assets'"
                    ).fetchall()
                }
                profiles = [asset for asset in profiles if asset not in known]
    perps = {
        market: ((), None)
        if full
        else (perps_days.get(market, ()), verified.get(market))
        for market in perps_markets
    }
    completed, group_errors, issues = {}, {}, {}
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(
                collect_group,
                name,
                today,
                {} if full else starts,
                caps,
                profiles,
                market_histories,
                root,
                perps,
                stable_entities,
            ): name
            for name in sections
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                batch, group_issues, skips, done = future.result()
                report["skips"].update(skips)
                if batch.points or batch.dydx_verified:
                    batch.commit(root)
                    dates = [key[3] for key in batch.points]
                    if name == "perps":
                        dates.extend(
                            day
                            for market, days in perps_days.items()
                            for day in days
                            if day < today
                            and ("defi", f"dydx:{market}", "perps", day)
                            not in batch.points
                        )
                    report["feeds"][name] = {
                        "records": len(dates),
                        "first": min(dates).isoformat(),
                        "last": max(dates).isoformat(),
                    }
                else:
                    done.clear()
                if name == "perps":
                    done = {f"dYdX {market}" for market in batch.dydx_verified}
            except Exception as error:
                labels = (
                    [f"dYdX {market}" for market in perps]
                    if name == "perps"
                    else [name]
                )
                failure = ("collection_failure", redact_sensitive_text(error))
                group_issues = dict.fromkeys(labels, failure)
                skips, done = {}, set()
            report["groups"][name] = (
                outcome((kind for kind, _ in group_issues.values()), bool(done))
                if not GROUP_PROVIDERS[name].issubset(skips)
                else "disabled"
            )
            if (
                done
                and not group_issues
                and (name != "perps" or perps.keys() == set(DYDX_MARKETS))
            ):
                # A complete retry resolves a group-wide collection error.
                done.add(name)
            completed[name] = done
            group_errors[name] = {
                label: issue
                for label, issue in group_issues.items()
                if issue[0] != "invalid_settings"
            }
            issues.update(group_issues)
    if "perps" in group_errors:
        for market, days in perps_days.items():
            if days and market not in perps and market not in verified:
                group_errors["perps"].setdefault(
                    f"dYdX {market}",
                    UNVERIFIED_HISTORY,
                )
    return finish_collection(root, report, group_errors, completed, issues)


def outcome(kinds, succeeded):
    kinds = set(kinds)
    if "invalid_settings" in kinds:
        return "invalid_settings"
    if kinds == {"incomplete"}:
        return "partial" if succeeded else "incomplete"
    if kinds:
        return "partial" if succeeded else "failed"
    return "ok" if succeeded else "skipped"


def archived_group_issues(archived):
    if "group_issues" in archived:
        return {
            group: {label: tuple(issue) for label, issue in errors.items()}
            for group, errors in archived["group_issues"].items()
        }
    # Older summaries retained messages per group, but kinds only for recent errors.
    kinds = {row["item"]: row.get("kind") for row in archived.get("errors", [])}
    return {
        group: {
            label: (
                kinds.get(label)
                or (
                    "incomplete"
                    if message
                    in {
                        "Historical coverage is unverified",
                        "Provider returned no usable records",
                    }
                    else "collection_failure"
                    if label == group
                    else "provider_failure"
                ),
                message,
            )
            for label, message in errors.items()
            if label != "Provider settings"
        }
        for group, errors in archived.get("group_errors", {}).items()
    }


def finish_collection(root, report, group_errors, completed, issues):
    succeeded = any(completed.values())
    report["status"] = outcome((kind for kind, _ in issues.values()), succeeded)
    report["errors"] = {label: message for label, (_, message) in issues.items()}
    report["error_kinds"] = {label: kind for label, (kind, _) in issues.items()}

    path = root / "state" / "crypto_research_health.json"
    try:
        archived = json.loads(path.read_text())
    except (OSError, ValueError):
        archived = {}
    if not isinstance(archived, dict):
        archived = {}
    archived_feeds = {**archived.get("feeds", {}), **report["feeds"]}
    unresolved = archived_group_issues(archived)
    for group, errors in group_errors.items():
        pending = unresolved.setdefault(group, {})
        for label in completed[group]:
            pending.pop(label, None)
        for label, issue in errors.items():
            if issue == UNVERIFIED_HISTORY:
                pending.setdefault(label, issue)
            else:
                pending[label] = issue

    saved = permission_overrides(root)
    env = environment(root)
    # Invalid settings block collection but leave the underlying failures visible.
    disabled = {
        provider
        for provider in set().union(*GROUP_PROVIDERS.values())
        if saved is not None and not switch(provider, saved, env)[0]
    }
    applicable_groups = {
        group
        for group, providers in GROUP_PROVIDERS.items()
        if not providers.issubset(disabled)
    }
    applicable = {
        group: {
            label: issue
            for label, issue in errors.items()
            if group in applicable_groups
            and issue_provider(group, label) not in disabled
        }
        for group, errors in unresolved.items()
    }
    health_issues = [
        {"item": label, "kind": kind, "error": message}
        for errors in applicable.values()
        for label, (kind, message) in errors.items()
    ]
    if saved is None:
        health_issues.append(
            {
                "item": "Provider settings",
                "kind": "invalid_settings",
                "error": SETTINGS_ERROR,
            }
        )
    health_status = (
        "disabled"
        if not applicable_groups
        else outcome(
            (row["kind"] for row in health_issues),
            bool(applicable_groups.intersection(archived_feeds)) or succeeded,
        )
    )
    atomic_write_json(
        {
            "generated_at": utc_now(),
            "status": health_status,
            "latest_run": report,
            "feeds": archived_feeds,
            "group_issues": unresolved,
            "group_errors": {
                group: {label: message for label, (_, message) in errors.items()}
                for group, errors in applicable.items()
            },
            "skips": {
                provider: str(ProviderDisabled(provider))
                for provider in sorted(disabled)
            },
            "errors": health_issues,
            "counts": {key: feed["records"] for key, feed in archived_feeds.items()},
            "records": sum(feed["records"] for feed in archived_feeds.values()),
            "first": min(
                (feed["first"] for feed in archived_feeds.values()), default=None
            ),
            "last": max(
                (feed["last"] for feed in archived_feeds.values()), default=None
            ),
        },
        path,
    )
    return report
