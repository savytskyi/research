"""Read-only, on-demand option-chain collection for research."""

import argparse
from dataclasses import asdict, is_dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path

from backend.common.paths import ROOT
from backend.markets.options.chain_collection import ChainFilter, QUOTE_FIELDS
from backend.markets.options.domain import OptionQuote, Underlying
from backend.markets.options.research_chain import new_scan


def encode(value):
    if is_dataclass(value):
        if isinstance(value, OptionQuote):
            return {**asdict(value), "missing_fields": sorted(value.missing_fields)}
        return {key: getattr(value, key) for key in value.__dataclass_fields__}
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, frozenset):
        return sorted(value)
    raise TypeError(f"Cannot encode {type(value).__name__}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("stock", "etf", "index", "future", "crypto"))
    parser.add_argument(
        "instrument", help="Catalog ID or exact PRODUCT:YYYYMM futures delivery"
    )
    parser.add_argument("first_expiry", type=date.fromisoformat)
    parser.add_argument("last_expiry", type=date.fromisoformat)
    parser.add_argument("--provider", choices=("ibkr", "saxo"), required=True)
    parser.add_argument(
        "--fallback", choices=("ibkr", "saxo"), action="append", default=[]
    )
    parser.add_argument("--min-strike", type=Decimal)
    parser.add_argument("--max-strike", type=Decimal)
    parser.add_argument("--right", action="append", choices=("C", "P"))
    parser.add_argument("--series", action="append", default=[])
    parser.add_argument("--listings-only", action="store_true")
    parser.add_argument(
        "--require-field", action="append", choices=sorted(QUOTE_FIELDS), default=[]
    )
    parser.add_argument(
        "--max-quote-age", type=int, help="Maximum age of a provider tick in seconds"
    )
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--config", type=Path)
    parser.add_argument(
        "--summary", action="store_true", help="Print counts and status without quotes"
    )
    args = parser.parse_args(argv)
    try:
        underlying = Underlying(args.kind, args.instrument)
        filters = ChainFilter(
            args.first_expiry,
            args.last_expiry,
            args.min_strike,
            args.max_strike,
            frozenset(args.right or ("C", "P")),
            frozenset(args.series),
        )
        scan = new_scan(
            ROOT,
            config_path=args.config,
            timeout_seconds=args.timeout,
            provider_names=(args.provider, *args.fallback),
        )
        result = scan.collect(
            underlying,
            filters,
            provider=args.provider,
            fallback=args.fallback,
            include_quotes=not args.listings_only,
            required_fields=frozenset(args.require_field),
            max_quote_age=timedelta(seconds=args.max_quote_age)
            if args.max_quote_age is not None
            else None,
        )
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    chain = result.chain
    output = dict(status=result.status, attempts=result.attempts)
    if args.summary:
        output.update(
            contracts=len(chain.contracts) if chain else 0,
            quotes=len(chain.quotes) if chain else 0,
        )
    else:
        output.update(chain=chain, mappings=result.mappings)
    print(json.dumps(output, default=encode))
    return {"ok": 0, "empty": 0, "partial": 2}.get(result.status, 1)


if __name__ == "__main__":
    raise SystemExit(main())
