"""Normally runs via sync_all.py. --full rechecks all discovered official tables."""

import argparse
import logging
from backend.collectors.gacc._sync import sync

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    try:
        sync(full=args.full)
    except Exception as exc:
        logging.error("China Customs / GACC: %s", exc)
        raise SystemExit(1)
