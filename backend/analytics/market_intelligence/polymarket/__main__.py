"""python -m backend.analytics.market_intelligence.polymarket — collect relevant Polymarket markets once."""

import argparse
import json

from ..store import Store
from .client import Client
from .collector import run
from backend.common.paths import ROOT

from backend.common.data_providers import enabled


def main():
    if not enabled("polymarket"):
        return 21
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--recent-days",
        type=int,
        default=30,
        help="include markets resolved within N days (default 30)",
    )
    parser.add_argument(
        "--max-history",
        type=int,
        default=600,
        help="max /prices-history requests per run (default 600; a new market costs 2)",
    )
    parser.add_argument(
        "--min-interval",
        type=float,
        default=0.35,
        help="seconds between HTTP requests (default 0.35)",
    )
    parser.add_argument(
        "--classify",
        action="store_true",
        help="optional AI classification of new candidates (Anthropic API, metered)",
    )
    parser.add_argument(
        "--db",
        help="legacy Market Intelligence DB path; only selects the application root "
        "(<root>/data/market_intelligence/...); data lives in <root>/data/db/polymarket.duckdb",
    )
    args = parser.parse_args()
    store = Store(ROOT, args.db)
    try:
        summary = run(
            store,
            Client(min_interval=args.min_interval),
            recent_days=args.recent_days,
            max_history=args.max_history,
            classify=args.classify,
        )
    finally:
        store.close()
    summary["errors"] = summary["errors"][:20]
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
