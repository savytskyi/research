"""Run an ephemeral Strategy Finder scan from a JSON preset."""

import argparse
from dataclasses import asdict, is_dataclass
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import signal
import sys
from threading import Event

from backend.common.redaction import redact_sensitive_text
from backend.storage.locks import LockTimeout

from ..margin import FXRate, MarginConfig, MarginFilter
from ..margin_scan import ShortOptionConfig, scan_short_options
from .config import VolatilityRegime, strategy_rules
from .research import new_research_scanner
from .scan import InstrumentSelection, ScanConfig


def parse_margin(payload):
    if not isinstance(payload, dict):
        raise ValueError("Margin settings must be an object")
    values = dict(payload)
    if "brokers" in values:
        if not isinstance(values["brokers"], list):
            raise ValueError("Select brokers with a list of IDs")
        values["brokers"] = tuple(values["brokers"])
    if "filters" in values:
        filters = dict(values["filters"])
        for name in ("max_initial_capital", "min_return_on_margin"):
            if filters.get(name) is not None:
                filters[name] = Decimal(str(filters[name]))
        values["filters"] = MarginFilter(**filters)
    if "fx_rates" in values:
        values["fx_rates"] = tuple(
            FXRate(**{**row, "rate": Decimal(str(row["rate"]))})
            for row in values["fx_rates"]
        )
    return MarginConfig(**values)


def parse_preset(payload, *, short_options=False):
    if not isinstance(payload, dict) or not isinstance(
        payload.get("instruments"), list
    ):
        raise ValueError("A preset requires a list of instruments")
    values = dict(payload)
    instruments = []
    for instrument in values["instruments"]:
        if isinstance(instrument, str):
            instruments.append(InstrumentSelection(instrument))
            continue
        if not isinstance(instrument, dict):
            raise ValueError("Each instrument must have a catalog key")
        row = dict(instrument)
        for key in ("min_strike", "max_strike"):
            if row.get(key) is not None:
                row[key] = Decimal(str(row[key]))
        if "series" in row:
            if not isinstance(row["series"], list):
                raise ValueError("Series must be a list of listing identities")
            row["series"] = frozenset(row["series"])
        if row.get("next_earnings"):
            row["next_earnings"] = date.fromisoformat(row["next_earnings"])
        instruments.append(InstrumentSelection(**row))
    values["instruments"] = tuple(instruments)
    for key in ("strategies", "fallback"):
        if key in values and not isinstance(values[key], list):
            raise ValueError(f"{key} must be a list")
    if "margin" in values:
        values["margin"] = parse_margin(values["margin"])
    if short_options:
        if "target_delta" in values:
            values["target_delta"] = Decimal(str(values["target_delta"]))
        if values.get("expiration") is not None:
            values["expiration"] = date.fromisoformat(values["expiration"])
        if "rights" in values:
            if not isinstance(values["rights"], list):
                raise ValueError("Select option rights with a list")
            values["rights"] = tuple(values["rights"])
        return ShortOptionConfig(**values)
    overrides_by_mode = values.get("overrides", {})
    if not isinstance(overrides_by_mode, dict) or not all(
        isinstance(item, dict) for item in overrides_by_mode.values()
    ):
        raise ValueError("Overrides must map strategy IDs to settings")
    regime = VolatilityRegime(values.get("volatility_regime", "mid_iv"))
    values["overrides"] = {
        key: strategy_rules(key, regime=regime, **overrides)
        for key, overrides in overrides_by_mode.items()
    }
    return ScanConfig(**values)


def serialize(value):
    return json.dumps(
        value, default=lambda obj: asdict(obj) if is_dataclass(obj) else str(obj)
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "preset", type=Path, help="Local JSON file with instruments and settings"
    )
    parser.add_argument(
        "--progress", action="store_true", help="Write progress events to stderr"
    )
    parser.add_argument(
        "--short-options",
        action="store_true",
        help="Run standalone short-option margin comparison",
    )
    args = parser.parse_args()
    cancelled = Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: cancelled.set())
    try:
        config = parse_preset(
            json.loads(args.preset.read_text()), short_options=args.short_options
        )
        scanner = new_research_scanner()

        def run(config, **options):
            if args.short_options:
                return scan_short_options(scanner, config, **options)
            return scanner.scan(config, **options)

        result = run(
            config,
            cancelled=cancelled.is_set,
            on_progress=(
                lambda event: print(serialize(event), file=sys.stderr, flush=True)
            )
            if args.progress
            else None,
        )
    except (
        ValueError,
        TypeError,
        KeyError,
        ArithmeticError,
        OSError,
        LockTimeout,
    ) as error:
        print(
            serialize({"status": "error", "error": redact_sensitive_text(str(error))}),
            file=sys.stderr,
        )
        return 2
    print(serialize(result))
    return 130 if result.status == "cancelled" else 0


if __name__ == "__main__":
    sys.exit(main())
