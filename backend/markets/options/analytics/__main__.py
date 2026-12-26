"""JSON from the analytics layer, e.g.:

python -m backend.markets.options.analytics term
python -m backend.markets.options.analytics strikes --future CLX6 --expiry 20261014
python -m backend.markets.options.analytics movers --future CLX6 --expiry 20261014 --metric oi --side calls
python -m backend.markets.options.analytics history --future CLX6 --expiry 20261014 --strike 95 --right C
python -m backend.markets.options.analytics heatmap --future CLX6 --expiry 20261014 --metric gross_gamma_exposure
python -m backend.markets.options.analytics gamma --ranks 1 2 --no-strikes
python -m backend.markets.options.analytics gamma-history --level future --rank 1 --start 2026-10-01
python -m backend.markets.options.analytics gamma-price-profile --ranks 1 --grid abs --range 20 --step 0.5
python -m backend.markets.options.analytics gamma-compare --rank 1 --custom 2026-10-01
python -m backend.markets.options.analytics gamma-contributions --top 4
python -m backend.markets.options.analytics gamma-term
python -m backend.markets.options.analytics gamma-series --future CLZ6          # contract view
python -m backend.markets.options.analytics gamma-series --rank 1               # rolling front, with roll markers
python -m backend.markets.options.analytics gamma-flip --rank 1
python -m backend.markets.options.analytics gamma-walls --future CLZ6
python -m backend.markets.options.analytics gamma-heatmap --future CLZ6 --metrics gross_gamma_exposure gross_gamma_exposure_change
python -m backend.markets.options.analytics gamma-attribution --rank 1 --base previous
python -m backend.markets.options.analytics gamma-snapshot-heatmap-cache --start 2026-10-01   # fill the multi-day heatmap cache
"""

import argparse
import json

from ..rates import rate_provider
from ..store import default_path
from .service import (
    HEATMAP_METRICS,
    RANKINGS,
    SIDES,
    AnalyticsSettings,
    OptionsAnalytics,
)
from ..config import read_config
from backend.common.paths import ROOT

COMMANDS = (
    "snapshots",
    "chain",
    "strikes",
    "smile",
    "movers",
    "history",
    "heatmap",
    "term",
    "gamma",
    "gamma-history",
    "gamma-price-profile",
    "gamma-compare",
    "gamma-contributions",
    "gamma-term",
    "gamma-series",
    "gamma-flip",
    "gamma-walls",
    "gamma-heatmap",
    "gamma-attribution",
    "gamma-snapshot-heatmap-cache",
)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="python -m backend.markets.options.analytics",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--db", default=str(default_path(ROOT)))
    parser.add_argument("--symbol", default="CL")
    parser.add_argument("--future", help="futures local symbol (CLZ6) or conId")
    parser.add_argument("--expiry", help="option expiry YYYYMMDD")
    parser.add_argument("--trading-class")
    parser.add_argument(
        "--as-of",
        help="ISO timestamp: treat the latest snapshot at/before it as current",
    )
    parser.add_argument(
        "--preset",
        default="current",
        help="current | prior | previous | 1w | 1m | YYYY-MM-DD | ISO time",
    )
    parser.add_argument("--metric")
    parser.add_argument("--side", default="combined", choices=SIDES)
    parser.add_argument(
        "--against", default="previous", choices=("prior", "previous", "1w", "1m")
    )
    parser.add_argument("--limit", type=int, default=10)
    parser.add_argument("--strike", type=float)
    parser.add_argument("--right", choices=("C", "P"))
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--granularity", default="daily", choices=("daily", "snapshot"))
    parser.add_argument("--scope", default="monthly", choices=("monthly", "all"))
    gamma = parser.add_argument_group("gamma / gamma-history")
    gamma.add_argument(
        "--run-id", type=int, help="snapshot run (default: latest at/before --as-of)"
    )
    gamma.add_argument("--futures", nargs="+", help="futures local symbols or conIds")
    gamma.add_argument(
        "--ranks",
        nargs="+",
        type=int,
        help="contract ranks at the snapshot (1 = front)",
    )
    gamma.add_argument("--expiries", nargs="+", help="option expiries YYYYMMDD")
    gamma.add_argument("--trading-classes", nargs="+")
    gamma.add_argument("--scenarios", nargs="+", help="dealer scenarios (default: all)")
    gamma.add_argument(
        "--run-scope",
        default="full",
        choices=("full", "any"),
        help="full = full-chain runs only; any also accepts narrowed runs",
    )
    gamma.add_argument("--no-strikes", action="store_true", help="omit strike profiles")
    gamma.add_argument(
        "--contracts", action="store_true", help="include per-option measures"
    )
    gamma.add_argument(
        "--level", default="future", choices=("total", "future", "expiry")
    )
    gamma.add_argument("--rank", type=int, help="gamma-history: rolling contract rank")
    hist = parser.add_argument_group("gamma history / price profile")
    hist.add_argument(
        "--grid",
        choices=("pct", "abs"),
        help="price-profile grid: percent or price-unit shifts",
    )
    hist.add_argument(
        "--range", type=float, help="price-profile half range (percent or price units)"
    )
    hist.add_argument(
        "--step", type=float, help="price-profile step (percent or price units)"
    )
    hist.add_argument(
        "--no-points", action="store_true", help="price-profile: omit the curve points"
    )
    hist.add_argument(
        "--custom", help="gamma-compare: extra comparison date YYYY-MM-DD or ISO time"
    )
    hist.add_argument(
        "--top",
        type=int,
        help="gamma-contributions: keep the N largest futures, rest = others",
    )
    hist.add_argument(
        "--granularity-gamma", default="daily", choices=("daily", "snapshot")
    )
    hist.add_argument(
        "--metrics", nargs="+", help="gamma-heatmap layers (default: all)"
    )
    hist.add_argument(
        "--base",
        default="previous",
        help="gamma-attribution base: previous | 1w | 1m | YYYY-MM-DD | ISO time",
    )
    args = parser.parse_args(argv)

    config = read_config()
    analytics = OptionsAnalytics.open(
        args.db,
        AnalyticsSettings.from_config(config, args.symbol),
        rates=rate_provider(config["volatility"]["rates"], ROOT),
    )
    level = "expiry" if args.expiry else args.level
    common = dict(scope=args.run_scope)
    if args.command == "gamma-price-profile":
        result = analytics.gamma_price_profile(
            args.symbol,
            run_id=args.run_id,
            as_of=args.as_of,
            futures=args.futures,
            ranks=args.ranks,
            expiries=args.expiries,
            trading_classes=args.trading_classes,
            grid=args.grid,
            range_=args.range,
            step=args.step,
            include_points=not args.no_points,
            **common,
        )
    elif args.command == "gamma-compare":
        result = analytics.gamma_compare(
            args.symbol,
            level=level,
            future=args.future,
            rank=args.rank,
            expiry=args.expiry,
            trading_class=args.trading_class,
            custom=args.custom,
            as_of=args.as_of,
            run_id=args.run_id,
            with_strikes=not args.no_strikes,
            **common,
        )
    elif args.command == "gamma-contributions":
        result = analytics.gamma_contributions(
            args.symbol, run_id=args.run_id, as_of=args.as_of, top=args.top, **common
        )
    elif args.command == "gamma-term":
        result = analytics.gamma_term_structure(
            args.symbol, run_id=args.run_id, as_of=args.as_of, **common
        )
    elif args.command in ("gamma-series", "gamma-flip", "gamma-walls"):
        method = {
            "gamma-series": analytics.gamma_series,
            "gamma-flip": analytics.gamma_flip_history,
            "gamma-walls": analytics.gamma_wall_history,
        }[args.command]
        result = method(
            args.symbol,
            future=args.future,
            rank=args.rank,
            start=args.start,
            end=args.end,
            granularity=args.granularity_gamma,
            **common,
        )
    elif args.command == "gamma-heatmap":
        if not args.future:
            parser.error("--future is required")
        result = analytics.gamma_heatmap(
            args.symbol,
            future=args.future,
            expiry=args.expiry,
            trading_class=args.trading_class,
            metrics=args.metrics,
            start=args.start,
            end=args.end,
            granularity=args.granularity_gamma,
            **common,
        )
    elif args.command == "gamma-attribution":
        result = analytics.gamma_attribution(
            args.symbol,
            level=level,
            future=args.future,
            rank=args.rank,
            expiry=args.expiry,
            trading_class=args.trading_class,
            against=args.base,
            as_of=args.as_of,
            run_id=args.run_id,
            **common,
        )
    elif args.command == "gamma-snapshot-heatmap-cache":
        from . import gamma_store, gamma_snapshot_heatmap

        runs = [
            r
            for r in gamma_store.snapshot_runs(
                analytics.db, args.symbol, start=args.start, end=args.end
            )
            if gamma_store.in_scope(r, args.run_scope)
        ]
        cached = gamma_snapshot_heatmap.ensure_cached(
            analytics.db, args.symbol, runs, analytics.gamma_settings()
        )
        result = dict(
            runs=len(runs), cache={str(k): v for k, v in sorted(cached.items())}
        )
    elif args.command == "term":
        result = analytics.term_structure(
            args.symbol, as_of=args.as_of, scope=args.scope
        )
    elif args.command == "gamma":
        result = analytics.gamma_profile(
            args.symbol,
            run_id=args.run_id,
            as_of=args.as_of,
            scope=args.run_scope,
            futures=args.futures,
            ranks=args.ranks,
            expiries=args.expiries,
            trading_classes=args.trading_classes,
            scenarios=args.scenarios,
            with_strikes=not args.no_strikes,
            with_contracts=args.contracts,
        )
    elif args.command == "gamma-history":
        result = analytics.gamma_history(
            args.symbol,
            level=args.level,
            future=args.future,
            rank=args.rank,
            expiry=args.expiry,
            trading_class=args.trading_class,
            start=args.start,
            end=args.end,
            scope=args.run_scope,
        )
    else:
        if not (args.future and args.expiry):
            parser.error("--future and --expiry are required")
        ref = analytics.expiry(args.future, args.expiry, args.trading_class)
        if args.command == "snapshots":
            result = analytics.snapshots(ref, args.as_of)
        elif args.command == "chain":
            result = analytics.chain(ref, args.as_of)
        elif args.command == "strikes":
            result = analytics.strikes(ref, args.as_of)
        elif args.command == "smile":
            result = analytics.smile(ref, args.preset, args.as_of)
        elif args.command == "movers":
            if args.metric not in RANKINGS:
                parser.error(f"--metric must be one of {', '.join(RANKINGS)}")
            result = analytics.movers(
                ref,
                args.metric,
                args.side,
                against=args.against,
                limit=args.limit,
                as_of=args.as_of,
            )
        elif args.command == "history":
            if args.strike is None or not args.right:
                parser.error("--strike and --right are required")
            result = analytics.strike_history(
                ref, args.strike, args.right, start=args.start, end=args.end
            )
        else:
            if args.metric not in HEATMAP_METRICS:
                parser.error(f"--metric must be one of {', '.join(HEATMAP_METRICS)}")
            result = analytics.heatmap(
                ref,
                args.metric,
                args.side,
                start=args.start,
                end=args.end,
                granularity=args.granularity,
            )
    analytics.close()  # release the read connection (the process exit would too)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
