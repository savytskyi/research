"""Read, backfill, and import shared historical volatility on a Research host."""

import argparse
from dataclasses import asdict, is_dataclass
from datetime import UTC, date, datetime
from functools import partial
import json
from pathlib import Path

from backend.common.data_providers import require
from backend.common.paths import ROOT
from backend.common.testguard import under_test
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.providers import Unavailable, Window
from backend.markets.equities.store import EquityStore
from backend.markets.options.domain import Underlying
from backend.storage import for_root

from . import collection, import_legacy
from .history import VolatilityHistory
from .scheduled import collector
from .service import (
    HistoricalVolatility,
    LOOKBACKS,
    equity_closes,
    term_structure,
    window_start,
)
from .sessions import DAY, Sessions
from .universe import Target, universe


def encode(value):
    return asdict(value) if is_dataclass(value) else str(value)


def show(root, storage, catalog, targets, key, lookback, now):
    target = targets.get(key)
    kind, separator, identifier = key.partition(":")
    if not separator or not identifier:
        raise ValueError("An instrument must be in kind:id format")
    underlying = Underlying(kind, identifier)
    if target is None:
        item = catalog.get(identifier)
        policy = "24/7" if kind == "crypto" else "XNYS" if kind != "future" else "CMES"
        target = Target(
            underlying,
            Sessions(policy, "UTC" if kind == "crypto" else "America/New_York"),
            (),
            item if item and item.option_underlying == underlying else None,
        )
    equities = EquityStore(storage)
    service = HistoricalVolatility(storage, equities, catalog)
    expected = target.sessions.latest(now)
    closes = (
        equity_closes(equities, target.item, expected - 120 * DAY, expected, now)
        if (target.item and target.underlying.kind != "index")
        else {}
    )
    first = window_start(expected, LOOKBACKS[lookback])
    series = service.series(underlying)
    summaries, points = [], []
    for item in series:
        summaries.append(
            service.analytics(
                item,
                target.sessions,
                as_of=now,
                lookback=lookback,
                closes=closes.get("closes"),
            )
        )
        points.extend(
            service.volatility_history(item, start=expected, end=expected, as_of=now)
        )
    return dict(
        instrument=underlying,
        lookback=lookback,
        requested_from=first,
        summaries=summaries,
        price_source=closes.get("price_source"),
        term_structure=term_structure(points, session=expected, as_of=now),
    )


def backfill_equity(root, store, feed, target, start, end, now):
    from backend.markets.equities import volatility as equity

    if feed is None:
        raise Unavailable("IBKR equity history is unavailable")
    item = target.item
    ref = item.references["ibkr"]
    through = min(end + DAY, start + 366 * DAY)
    days = set()
    while start < through:
        window = Window(start, through)
        bars = feed.history(item, ref, window, now, what=equity.IV_DATA)
        selected = {
            bar.start_at.date(): bar
            for bar in bars
            if start <= bar.start_at.date() < through
            and target.sessions.bounds(bar.start_at.date())
        }
        equity.write_iv(store, item, selected.values(), now)
        days.update(selected)
        start = through
        through = min(end + DAY, start + 366 * DAY)
    if days:
        equity.publish(root, store, load_catalog(root / "config/equities.json"))
    return dict(observations=len(days), through=max(days, default=None))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    view = sub.add_parser("show")
    view.add_argument("instrument")
    view.add_argument("--lookback", default="1Y", choices=LOOKBACKS)
    replay = sub.add_parser("backfill")
    replay.add_argument("instrument")
    replay.add_argument("--from", type=date.fromisoformat, dest="start", required=True)
    replay.add_argument("--through", type=date.fromisoformat, required=True)
    migrate = sub.add_parser("import-legacy")
    migrate.add_argument("--scanner", type=Path)
    migrate.add_argument("--cboe-cache", type=Path)
    migrate.add_argument("--boris", type=Path)
    migrate.add_argument(
        "--boris-map",
        type=Path,
        help="Reviewed symbol or symbol:record_id to [kind, stable instrument id] mappings",
    )
    migrate.add_argument("--boris-constant-30d", action="store_true")
    migrate.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if under_test():
        parser.error(
            "Use an isolated fixture invocation of the individual functions in tests"
        )
    catalog = load_catalog(ROOT / "config/equities.json")
    now, storage = datetime.now(UTC), for_root(ROOT)
    if args.command == "import-legacy":
        readers = []
        if args.scanner:
            require("ibkr", ROOT)
            config = json.loads(
                (ROOT / "config/historical_volatility.json").read_text()
            )
            readers.append(
                partial(
                    import_legacy.scanner,
                    args.scanner,
                    catalog,
                    now,
                    set(config["legacy_etfs"]),
                )
            )
        if args.cboe_cache:
            require("cboe", ROOT)
            readers.append(partial(import_legacy.cboe, args.cboe_cache, now))
        if args.boris:
            require("ibkr", ROOT)
            mappings = json.loads(args.boris_map.read_text()) if args.boris_map else {}
            readers.append(
                partial(
                    import_legacy.boris,
                    args.boris,
                    {key: Underlying(*value) for key, value in mappings.items()},
                    now,
                    constant_30d=args.boris_constant_30d,
                )
            )
        if not readers:
            parser.error("Select at least one source archive")
        result = import_legacy.run(
            VolatilityHistory(storage), readers, dry_run=args.dry_run
        )
    else:
        targets = universe(ROOT, catalog, selection="available")
        if args.command == "show":
            result = show(
                ROOT, storage, catalog, targets, args.instrument, args.lookback, now
            )
        else:
            target = targets.get(args.instrument)
            if (
                target is None
                or not args.start <= args.through <= target.sessions.latest(now)
            ):
                parser.error(
                    "Select a configured instrument and a valid range through its last eligible session"
                )
            with collector(ROOT, storage, now) as context:
                if context is None:
                    print(
                        "Historical volatility deferred while the equity collector holds its lock"
                    )
                    return 75
                history, feeds, sources = context
                if target.sources == ("ibkr_daily",):
                    result = backfill_equity(
                        ROOT,
                        EquityStore(storage),
                        feeds.get("ibkr"),
                        target,
                        args.start,
                        args.through,
                        now,
                    )
                else:
                    result = collection.collect_daily(
                        history, target, sources, args.start, args.through, now
                    )
    print(json.dumps(result, default=encode, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
