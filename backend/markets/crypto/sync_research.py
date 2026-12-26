"""Scheduled/manual entry point for Crypto research publishers."""

import argparse
import logging


from backend.markets.crypto.research_store import DYDX_MARKETS
from backend.markets.crypto.research_sync import collect_research


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--section",
        action="append",
        choices=("network", "stablecoins", "defi", "perps", "assets"),
    )
    parser.add_argument(
        "--full", action="store_true", help="Request the full available publisher range"
    )
    parser.add_argument(
        "--market",
        action="append",
        choices=DYDX_MARKETS,
        help="Collect only the selected dYdX market (repeat for multiple markets)",
    )
    args = parser.parse_args(argv)
    if args.market and args.section and set(args.section) != {"perps"}:
        parser.error("--market requires the perps section")
    sections = args.section or (("perps",) if args.market else None)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    report = collect_research(
        full=args.full,
        **({"sections": sections} if sections else {}),
        **({"perps_markets": args.market} if args.market else {}),
    )
    print(report)
    return 0 if report["status"] in {"ok", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
