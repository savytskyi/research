"""Private Options scan metadata and ephemeral NDJSON worker."""

from dataclasses import asdict, replace
from datetime import date
import json
import signal
import sys
from threading import Event

from backend.common.common import read_json
from backend.common.data_providers import environment
from backend.common.paths import ROOT
from backend.common.redaction import redact_sensitive_text
from backend.markets.equities.catalog import load_catalog
from backend.storage.locks import LockTimeout

from .margin_scan import ShortOptionConfig, scan_short_options
from .research_chain import collection_config
from .research_web import chain_catalog
from .saxo_auth import SaxoToken
from .scan_universe import scan_universes
from .strategies.__main__ import parse_preset, serialize
from .strategies.config import DEFAULT_MODES, MODES, VolatilityRegime, strategy_rules
from .strategies.research import new_research_scanner
from .volatility.service import LOOKBACKS


def metadata(root):
    catalog = load_catalog(root / "config/equities.json")
    collection = collection_config(root)
    instruments = [
        dict(row, key=f"{row['kind']}:{row['id']}")
        for row in chain_catalog(root, catalog)
    ]
    instrument_keys = {row["key"] for row in instruments}
    # Personal watchlists belong to the private runtime configuration.
    local = read_json(root / "config/options_scan_defaults.local.json", {}) or {}
    reviewed_ids = collection.get("ibkr", {}).get("equities", {})
    shipped = [row["key"] for row in instruments if row["id"] in reviewed_ids]
    default_keys = local.get("instruments", shipped)
    defaults = list(
        dict.fromkeys(key for key in default_keys if key in instrument_keys)
    )
    if not defaults:
        defaults = shipped or [row["key"] for row in instruments[:5]]

    brokers = []
    env = environment(root)
    if SaxoToken(root, env).configured():
        brokers.append("saxo")

    modes = []
    for key, mode in MODES.items():
        rules = asdict(mode.rules)
        regimes = {
            regime: {
                name: value
                for name, value in asdict(strategy_rules(key, regime=regime)).items()
                if value != rules[name]
            }
            for regime in VolatilityRegime
        }
        modes.append(
            dict(
                id=key,
                family=mode.family,
                diagnostic=mode.diagnostic,
                rules=rules,
                regimes=regimes,
            )
        )
    return dict(
        instruments=instruments,
        universes=scan_universes(root, instruments),
        futures=list(collection.get("ibkr", {}).get("futures", {})),
        exact_futures=[
            f"future:{row['underlying_id']}"
            for row in collection.get("saxo", {}).get("bindings", [])
            if row["kind"] == "future"
        ],
        providers=list(collection),
        brokers=brokers,
        modes=modes,
        defaults=dict(instruments=defaults, strategies=DEFAULT_MODES),
        lookbacks=list(LOOKBACKS),
    )


def emit(event, **payload):
    print(serialize({"type": event, **payload}), flush=True)


def safe_attempts(attempts, redact):
    return tuple(
        replace(attempt, issues=tuple(map(redact, attempt.issues)))
        for attempt in attempts
    )


def run():
    cancelled = Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: cancelled.set())
    env = environment(ROOT)
    secrets = [
        value
        for key, value in env.items()
        if value
        and len(value) >= 6
        and any(
            term in key for term in ("TOKEN", "PASSWORD", "ACCOUNT", "KEY", "SECRET")
        )
    ]

    def redact(value):
        return redact_sensitive_text(value, secrets)

    def publish(result):
        result = replace(result, attempts=safe_attempts(result.attempts, redact))
        if hasattr(result, "issues"):
            result = replace(result, issues=tuple(map(redact, result.issues)))
        emit("instrument", result=result)

    try:
        body = json.load(sys.stdin)
        if body.get("kind") not in ("strategy", "margin"):
            raise ValueError("Select a supported Options scan")
        short = body["kind"] == "margin"
        config = parse_preset(body.get("preset"), short_options=short)
        if len(config.instruments) > 2500 or config.timeout_seconds > 3600:
            raise ValueError("Scan limit is 2,500 instruments and 3,600 seconds")
        if any(len(instrument.key) > 120 for instrument in config.instruments):
            raise ValueError("Invalid instrument key")
        if config.margin and set(config.margin.brokers) - {"ibkr", "saxo"}:
            raise ValueError("Select supported margin brokers")
        if isinstance(config, ShortOptionConfig) and config.expiration:
            if abs((config.expiration - date.today()).days) > 3650:
                raise ValueError("Expiration must be within ten years")
        scanner = new_research_scanner()
        callbacks = dict(
            cancelled=cancelled.is_set,
            on_progress=lambda update: emit("progress", **asdict(update)),
            on_instrument=publish,
        )
        result = (
            scan_short_options(scanner, config, **callbacks)
            if short
            else scanner.scan(config, **callbacks)
        )
        emit("end", status=result.status)
    except (
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
        OSError,
        LockTimeout,
    ) as error:
        emit("error", error=redact(error))


if __name__ == "__main__":
    if sys.argv[1:] == ["metadata"]:
        print(json.dumps({"ok": True, "data": metadata(ROOT)}))
    else:
        run()
