"""Daily collection policies for the existing Research and legacy watchlists."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time
import json
from zoneinfo import ZoneInfo

from backend.common.common import atomic_write_json, read_json
from backend.storage.locks import flock
from backend.markets.equities.catalog import Instrument
from backend.markets.equities.volatility import eligible, enabled
from backend.markets.ibkr_specs import future_request
from backend.markets.instruments import FUTURES
from backend.markets.options.domain import Underlying

from .sessions import Sessions

OVERRIDES = "state/historical_volatility_config.json"

SOURCES = {
    "ibkr_daily",
    "ibkr_index",
    "yahoo_index",
    "deribit_index",
    "ibkr_future",
    "options_archive",
}


@dataclass(frozen=True)
class Target:
    underlying: Underlying
    sessions: Sessions
    sources: tuple[str, ...]
    item: Instrument | None = None
    spec: dict | None = None

    @property
    def tenor_days(self):
        return (self.spec or {}).get("tenor_days", 30)

    def publication_ceased(self, day):
        cessation = (self.spec or {}).get("publisher_cessation")
        return (
            cessation
            if cessation and day >= date.fromisoformat(cessation["effective_session"])
            else None
        )

    def retirement(self, now):
        return (self.spec or {}).get("publisher_cessation") and self.publication_ceased(
            now.astimezone(ZoneInfo(self.sessions.timezone)).date()
        )

    @property
    def key(self):
        return f"{self.underlying.kind}:{self.underlying.id}"


def universe(root, catalog, *, selection="active", local=None, now=None):
    now = now or datetime.now(UTC)
    config = json.loads((root / "config/historical_volatility.json").read_text())
    if local is None:
        local = read_json(root / OVERRIDES, {}) or {}
    config.update(local)
    watchlist = config.get("watchlist", {})
    included = set(watchlist.get("include", ())) if selection == "active" else set()
    benchmark_path = root / "config/equity_etfs.json"
    benchmark_symbols = (
        set(json.loads(benchmark_path.read_text()))
        if config["research_etfs"]
        else set()
    )
    symbols = benchmark_symbols | set(config["equity_symbols"])
    indices = set(config.get("equity_ids", []))
    curated = set(enabled(root))
    excluded = set(config["exclude"])
    targets = {
        f"{item.kind}:{item.id}": Target(
            item.option_underlying,
            Sessions("XNYS", timezone=item.timezone),
            ("ibkr_daily",),
            item,
        )
        for item in catalog.values()
        if eligible(item)
        and (
            selection == "available"
            or item.id in (curated | indices)
            or (not item.collection_opt_in and item.symbol in symbols)
            or f"{item.kind}:{item.id}" in included
        )
    }
    explicit = set()
    for item in config["instruments"]:
        underlying = Underlying(item["kind"], item["id"])
        if underlying.kind == "future" and (spec := FUTURES.get(underlying.id)):
            defaults = {
                **future_request(underlying.id),
                "calendar": spec.session_calendar,
            }
            if item.get("monthly_options") and spec.options:
                defaults["option_classes"] = [spec.options.monthly_class]
            item = {**defaults, **item}
        capture = item.get("capture")
        if capture and len(capture) != 2:
            raise ValueError(f"{underlying.id}: invalid capture window")
        key = f"{underlying.kind}:{underlying.id}"
        cessation = config.get("publication_cessations", {}).get(key)
        if cessation:
            item = {**item, "publisher_cessation": cessation}
        sessions = Sessions(
            item["calendar"],
            item.get("timezone", "America/New_York"),
            item.get("grace_minutes", 30),
            *(time.fromisoformat(value) for value in (capture or ())),
            publication_ends=date.fromisoformat(cessation["effective_session"])
            if cessation
            else None,
        )
        if capture and sessions.capture_start >= sessions.capture_end:
            raise ValueError(f"{underlying.id}: invalid capture window")
        sources = tuple(item["sources"])
        listing = catalog.get(item["id"])
        if (
            not sources
            or len(set(sources)) != len(sources)
            or not set(sources) <= SOURCES
        ):
            raise ValueError(f"{underlying.id}: invalid volatility sources")
        if "ibkr_daily" in sources and (
            sources != ("ibkr_daily",)
            or listing is None
            or listing.option_underlying != underlying
            or not eligible(listing)
        ):
            raise ValueError(
                f"{underlying.id}: native IBKR IV requires a mapped listing"
            )
        target = Target(underlying, sessions, sources, listing, item)
        if target.key in explicit:
            raise ValueError(f"Duplicate historical volatility instrument {target.key}")
        explicit.add(target.key)
        if (
            selection == "available"
            or item.get("enabled", True)
            or target.key in included
        ):
            targets[target.key] = target
    if selection == "available":
        return targets
    if selection == "active":
        excluded = (excluded - included) | set(watchlist.get("exclude", ()))
    return {
        key: target
        for key, target in targets.items()
        if key not in excluded and not target.retirement(now)
    }


def update_watchlist(root, catalog, action, key):
    """Apply a batch under one lock, preserving operator-defined source bindings."""
    path = root / OVERRIDES
    lock = flock(path.with_suffix(".lock"), exclusive=True, timeout=3)
    try:
        local = read_json(path, {}) or {}
        if action == "restore":
            local.pop("watchlist", None)
        else:
            keys = {key} if isinstance(key, str) or key is None else set(key)
            available = universe(root, catalog, selection="available", local=local)
            if keys - available.keys():
                raise ValueError("Instrument has no configured collection policy")
            now = datetime.now(UTC)
            if action == "add" and any(available[key].retirement(now) for key in keys):
                raise ValueError("Publication has ceased for the selected instrument")
            watchlist = local.get("watchlist", {})
            include = set(watchlist.get("include", ())) - keys
            exclude = set(watchlist.get("exclude", ())) - keys
            if action == "add":
                include.update(keys)
            if action == "remove":
                exclude.update(keys)
            local["watchlist"] = dict(include=sorted(include), exclude=sorted(exclude))
        atomic_write_json(local, path)
    finally:
        lock.release()
