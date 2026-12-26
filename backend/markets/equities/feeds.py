"""Configure equity feeds and persist provider pacing cooldowns."""

from datetime import UTC, datetime
import os

from backend.common.common import atomic_write_json, read_json
from backend.common.data_providers import enabled
from backend.storage import for_root

from .broker import BrokerBudget
from .providers import Fmp, Ibkr, Yahoo


def ibkr_feed(root, config, raw_client_id, *, stream=False):
    from backend.markets.pricing.ibkr_history import HistoryGateway
    from backend.markets.pricing.equity_history import require_unique_client_id
    from backend.markets.pricing.ibkr_futures import require_source
    from backend.markets.options.config import equity_client_id_peers

    client_id = int(raw_client_id)
    if client_id <= 0:
        raise ValueError("EQUITIES_IBKR_CLIENT_ID must be positive")
    source, _ = require_source(root)
    peers = equity_client_id_peers(config, source, root)
    peers.update(
        {
            key: (source.get(key) or {}).get("client_id")
            for key in ("equity_history", "intraday")
        }
    )
    other = "EQUITIES_IBKR_CLIENT_ID" if stream else "EQUITIES_STREAM_IBKR_CLIENT_ID"
    peers[other] = int(os.environ[other]) if os.environ.get(other) else None
    require_unique_client_id(client_id, peers)
    return Ibkr(
        HistoryGateway(
            {
                **config["ibkr"],
                "client_id": client_id,
                "connect_attempts": 1,
                "market_data_type": 3 if stream else 1,
            }
        ),
        before_request=BrokerBudget(root, for_root(root).settings.lock_dir),
    )


def configured_feeds(root, providers, errors=None, *, interactive=False):
    from backend.common.app_settings import load_environment
    from backend.markets.options.config import load_config

    load_environment(root)
    feeds = {}
    providers = {provider for provider in providers if enabled(provider, root)}
    if "ibkr" in providers and (
        client_id := os.environ.get("EQUITIES_IBKR_CLIENT_ID", "").strip()
    ):
        try:
            feeds["ibkr"] = ibkr_feed(root, load_config(root), client_id)
            if interactive:
                feeds["ibkr"].timeout = 8
        except (OSError, KeyError, TypeError, ValueError):
            if errors is None:
                raise
            errors["ibkr"] = (
                "invalid IBKR connection, rights, or client ID configuration"
            )
    if "fmp" in providers and (key := os.environ.get("FMP_API_KEY", "").strip()):
        feeds["fmp"] = Fmp(key, timeout=6, retries=1) if interactive else Fmp(key)
    if (
        "yahoo" in providers
        and os.environ.get("EQUITIES_YAHOO_PERMISSION_REF", "").strip()
    ):
        feeds["yahoo"] = Yahoo()
    return feeds


def load_cooldowns(root, feeds, now):
    path = root / "state/equity_market_cooldowns.json"
    times = read_json(path, {}) or {}
    for provider, feed in feeds.items():
        retry_after = times.get(provider, 0)
        if retry_after > now.timestamp():
            feed.blocked = "provider pacing cooldown"
            feed.retry_after = retry_after
    return path, times


def save_cooldowns(path, feeds, times):
    now = datetime.now(UTC).timestamp()
    changed = False
    for provider, feed in feeds.items():
        if feed.retry_after > max(times.get(provider, 0), now):
            times[provider] = feed.retry_after
            changed = True
    if changed:
        atomic_write_json(
            {key: value for key, value in times.items() if value > now}, path
        )
