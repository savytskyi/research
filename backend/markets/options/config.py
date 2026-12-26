"""IBKR options configuration: config/options.json with host-local overrides, and the client ids in use.

Every IBKR job connects with its own client id; the scheduled jobs and the web server read the
same configuration through this module.
"""

import json
import os
from pathlib import Path

from backend.common.paths import ROOT
from backend.markets.ibkr_specs import option_underlying_request
from backend.markets.instruments import FUTURES

TWS_CHECK_CLIENT_ID = 70


def underlying_settings(product, settings):
    """Expand registered terms and accept explicit fields from older configs."""
    spec = FUTURES.get(product)
    if not spec:
        return dict(settings)
    defaults = {
        **option_underlying_request(product),
        "price_unit": spec.quote_unit,
        "session_rollover_hour_et": spec.rollover_hour_et,
    }
    if spec.options:
        monthly = spec.options.monthly_class
        defaults["monthly_option_class"] = monthly
        if settings.get("monthly_only"):
            defaults["option_trading_classes"] = [monthly]
        settings = {
            **settings,
            "exercise_styles": {
                **{
                    series: spec.options.exercise_style_of(series).title()
                    for series in sorted(spec.options.series)
                },
                **settings.get("exercise_styles", {}),
            },
        }
    return {**defaults, **settings}


def read_config(root=ROOT, path=None):
    config = json.loads(Path(path or Path(root) / "config/options.json").read_text())
    if "underlyings" in config:
        config["underlyings"] = {
            product: underlying_settings(product, settings)
            for product, settings in config["underlyings"].items()
        }
    return config


def load_config(root=ROOT, path=None):
    config = read_config(root, path)
    try:
        from backend.common.app_settings import load_environment

        load_environment(root)
    except ImportError:
        pass
    ibkr = config["ibkr"]
    for env, key, cast in (
        ("IBKR_HOST", "host", str),
        ("IBKR_PORT", "port", int),
        ("IBKR_CLIENT_ID", "client_id", int),
        ("IBKR_REQUIRE_LIVE_ACCOUNT", "require_live_account", env_flag),
        ("IBKR_READONLY", "readonly", env_flag),
    ):  # =0 makes every connection refuse (fail closed)
        if os.environ.get(env):
            ibkr[key] = cast(os.environ[env])
    return config


def env_flag(value):
    return str(value).strip().lower() not in ("0", "false", "no", "off")


def equity_client_id_peers(config, source, root):
    """Client ids of every other IBKR job, to keep the equity-history id unique."""
    try:
        reactions = (
            json.loads((Path(root) / "config/event_reactions.json").read_text())
            .get("ibkr", {})
            .get("client_id")
        )
    except (OSError, ValueError):
        reactions = None
    return {
        "options (ibkr)": config["ibkr"].get("client_id"),
        "portfolio": (config.get("portfolio") or {}).get("client_id"),
        "futures": source.get("client_id"),
        "futures-history": (source.get("history") or {}).get("client_id"),
        "settlements": (
            (config.get("volatility") or {}).get("settlement_backfill") or {}
        ).get("client_id"),
        "catalog": (config.get("catalog") or {}).get("client_id"),
        "event reactions": reactions,
        "tws-check": TWS_CHECK_CLIENT_ID,
    }
