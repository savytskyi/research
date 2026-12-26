"""Curated listing identities and provider bindings. Tickers are searchable labels."""

from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from backend.common.common import read_json
from backend.common.paths import ROOT
from backend.markets.options.domain import Underlying

LOCAL_LISTINGS = "state/equity_listings.json"

PROVIDERS = ("ibkr", "fmp", "yahoo")


@dataclass(frozen=True)
class Reference:
    value: str
    exchange: str | None = None
    valid_from: date | None = None
    timezone: str | None = None


@dataclass(frozen=True)
class Instrument:
    id: str
    symbol: str
    name: str
    kind: str
    venue: str
    currency: str
    timezone: str
    references: dict[str, Reference]
    collection_opt_in: bool = False

    @property
    def option_underlying(self) -> Underlying:
        return Underlying(self.kind, self.id)


def load_catalog(path=ROOT / "config/equities.json"):
    instruments = {}
    assigned = set()
    path = Path(path)
    entries = json.loads(path.read_text())["instruments"]
    for member in load_universe(path.parent).values():
        if "listing" in member:
            entries.append(member["listing"])
    reviewed_ids = {entry["id"] for entry in entries}
    reviewed_refs = {
        ref["value"] for entry in entries if (ref := entry["references"].get("ibkr"))
    }
    reviewed_symbols = {entry["symbol"] for entry in entries}
    entries.extend(
        entry
        for entry in (read_json(path.parent.parent / LOCAL_LISTINGS, []) or [])
        if entry["id"] not in reviewed_ids
        and entry["symbol"] not in reviewed_symbols
        and entry["references"]["ibkr"]["value"] not in reviewed_refs
    )
    for entry in entries:
        refs = {
            provider: Reference(
                spec["value"],
                spec.get("exchange"),
                date.fromisoformat(spec["from"]) if spec.get("from") else None,
                spec.get("timezone"),
            )
            for provider, spec in entry["references"].items()
        }
        # Stable US tickers can also be requested through FMP without maintaining a duplicate catalog.
        if (
            entry["kind"] in ("stock", "etf")
            and entry["currency"] == "USD"
            and entry["venue"] in ("XNYS", "XNAS", "ARCX", "XASE", "BATS")
            and re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", entry["symbol"])
        ):
            refs.setdefault("fmp", Reference(entry["symbol"]))
        item = Instrument(
            **{k: v for k, v in entry.items() if k != "references"}, references=refs
        )
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", item.id)
            or item.id in instruments
        ):
            raise ValueError(f"Invalid or repeated instrument id: {item.id}")
        if item.kind not in ("stock", "etf", "index") or not all(
            (item.symbol, item.name, item.venue, item.currency)
        ):
            raise ValueError(f"Invalid listing metadata for {item.id}")
        ZoneInfo(item.timezone)
        for provider, ref in refs.items():
            if ref.timezone:
                ZoneInfo(ref.timezone)
            key = (provider, ref.value)
            if provider not in PROVIDERS or not ref.value.strip() or key in assigned:
                raise ValueError(
                    f"Invalid or repeated provider reference for {item.id}: {key}"
                )
            if provider in ("ibkr", "yahoo") and not ref.exchange:
                raise ValueError(f"{item.id}: {provider} requires an exchange binding")
            if provider == "ibkr" and (
                not ref.value.isdecimal() or int(ref.value) <= 0
            ):
                raise ValueError(f"{item.id}: IBKR requires a positive conId")
            assigned.add(key)
        instruments[item.id] = item
    return instruments


def load_universe(config_dir):
    path = config_dir / "equity_universe.json"
    return json.loads(path.read_text())["stocks"] if path.exists() else {}


def research_config(config_dir):
    path = config_dir / "equity_research.json"
    curated = json.loads(path.read_text()) if path.exists() else {}
    members = {
        key: {k: row[k] for k in ("cik", "sector")}
        for key, row in load_universe(config_dir).items()
        if row.get("cik")
    }
    return {**members, **curated}
