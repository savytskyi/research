"""Resolve a reviewed CSV of US stock and ETF symbols to a candidate catalog."""

import argparse
import csv
import json
import logging
from pathlib import Path
import sys
import time

from backend.markets.options.models import GatewayError
from backend.common.common import atomic_write_json, read_json
from backend.common.testguard import under_test
from backend.markets.options.standard_equity import (
    IBKR_PRIMARY,
    occ_root,
    primary_venue,
)
from backend.storage import for_root
from backend.storage.locks import flock, try_flock

from .catalog import LOCAL_LISTINGS, ROOT, load_catalog
from .providers import Unavailable
from .feeds import configured_feeds

EXCHANGES = {
    "NASDAQ": "XNAS",
    "NYSE": "XNYS",
    "ARCA": "ARCX",
    "AMEX": "XASE",
    "BATS": "BATS",
}


def listing_from_match(match, symbol):
    venue = primary_venue(match["primary_exchange"], IBKR_PRIMARY)
    key = str(match["con_id"])
    if (
        not occ_root(symbol)
        or occ_root(match["symbol"]) != occ_root(symbol)
        or venue is None
        or not key.isdecimal()
        or int(key) <= 0
        or match["currency"] != "USD"
        or match["stock_type"] not in ("COMMON", "ETF")
        or not match["long_name"]
    ):
        raise ValueError(f"{symbol} needs listing review")
    return dict(
        id=f"ibkr-{key}",
        symbol=match["symbol"],
        name=match["long_name"],
        kind="etf" if match["stock_type"] == "ETF" else "stock",
        venue=venue,
        currency="USD",
        timezone="America/New_York",
        references={"ibkr": {"value": key, "exchange": "SMART"}},
    )


def register_listing(root, symbol, *, con_id=None, primary_exchange=None):
    """Resolve and persist one broker-verified US listing for interactive use."""
    symbol = symbol.strip().upper()
    if not occ_root(symbol):
        raise ValueError("Enter a supported US equity or ETF ticker")
    catalog_path = root / "config/equities.json"
    storage = for_root(root)
    broker_lock = try_flock(
        storage.settings.lock_dir / "equity_sync.lock", exclusive=True
    )
    if broker_lock is None:
        raise Unavailable("The equity collector is using IBKR. Try again shortly.")
    try:
        feed = configured_feeds(root, ("ibkr",), {}, interactive=True).get("ibkr")
        if feed is None:
            raise Unavailable("IBKR equity history is unavailable")
        try:
            feed.request(("equity_listing", symbol))
            spec = dict(symbol=symbol.replace(".", " ").replace("-", " "))
            if primary_exchange:
                spec["primary_exchange"] = primary_exchange
            if con_id is not None:
                spec["con_id"] = con_id
            match = feed.gateway.stock(spec)
            entry = listing_from_match(match, symbol)
            if primary_exchange and entry["venue"] != EXCHANGES[primary_exchange]:
                raise ValueError(f"{symbol} did not match {primary_exchange}")
        finally:
            feed.gateway.close()
    finally:
        broker_lock.release()

    path = root / LOCAL_LISTINGS
    lock = flock(path.with_suffix(".lock"), exclusive=True, timeout=3)
    try:
        catalog = load_catalog(catalog_path)
        con_id = entry["references"]["ibkr"]["value"]
        for item in catalog.values():
            if (ref := item.references.get("ibkr")) and ref.value == con_id:
                return catalog, item
            if item.symbol == entry["symbol"]:
                raise ValueError(f"{symbol} conflicts with an existing listing")
        atomic_write_json(
            [*read_json(path, []), dict(entry, collection_opt_in=True)], path
        )
        catalog = load_catalog(catalog_path)
        return catalog, catalog[entry["id"]]
    finally:
        lock.release()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "input", type=Path, help="CSV with symbol and primary_exchange columns"
    )
    args = parser.parse_args(argv)
    if under_test():
        parser.error("live catalog discovery is disabled in offline tests")
    logging.getLogger("ib_async").setLevel(logging.CRITICAL)
    catalog_path = ROOT / "config/equities.json"
    catalog = json.loads(catalog_path.read_text())
    bindings = {
        ref.value: item
        for item in load_catalog(catalog_path).values()
        if (ref := item.references.get("ibkr"))
    }
    with args.input.open(newline="") as source:
        reader = csv.DictReader(source)
        if not {"symbol", "primary_exchange"}.issubset(reader.fieldnames or ()):
            parser.error("CSV requires symbol and primary_exchange columns")
        queries = dict.fromkeys(
            (row["symbol"].strip().upper(), row["primary_exchange"].strip().upper())
            for row in reader
        )
    if any(not symbol or exchange not in EXCHANGES for symbol, exchange in queries):
        parser.error("invalid ticker or unsupported primary exchange")
    feed = configured_feeds(ROOT, ("ibkr",)).get("ibkr")
    if feed is None:
        parser.error("EQUITIES_IBKR_CLIENT_ID must be configured")
    failed = False
    try:
        feed.gateway.ensure_connected()
        for symbol, exchange in queries:
            try:
                match = feed.gateway.stock(
                    dict(symbol=symbol, primary_exchange=exchange)
                )
            except GatewayError:
                print(f"{symbol} {exchange} could not be resolved", file=sys.stderr)
                failed = True
                continue
            finally:
                time.sleep(1)
            try:
                entry = listing_from_match(match, symbol)
                if match["primary_exchange"] != exchange:
                    raise ValueError(f"{symbol} needs listing review")
            except ValueError as error:
                print(str(error), file=sys.stderr)
                failed = True
                continue
            key = entry["references"]["ibkr"]["value"]
            if key not in bindings:
                catalog["instruments"].append(entry)
                bindings[key] = True
        print(json.dumps(catalog, indent=2))
    finally:
        feed.gateway.close()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
