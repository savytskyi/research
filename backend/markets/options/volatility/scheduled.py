"""Historical volatility stage of the existing Research scheduler."""

from contextlib import contextmanager
from datetime import UTC, datetime
import json
import subprocess
import sys
from time import monotonic

import requests

from backend.common.common import atomic_write_json
from backend.common.paths import ROOT
from backend.common.testguard import under_test
from backend.markets.crypto.deribit import Deribit
from backend.markets.equities.catalog import load_catalog
from backend.markets.equities.store import EquityStore
from backend.markets.equities.sync import (
    configured_feeds,
    load_cooldowns,
    save_cooldowns,
)
from backend.storage import for_root
from backend.storage.locks import try_flock

from . import collection
from .history import VolatilityHistory
from .universe import universe


@contextmanager
def collector(root, storage, now):
    lock = try_flock(storage.settings.lock_dir / "equity_sync.lock", exclusive=True)
    if lock is None:
        yield None
        return
    try:
        feeds = configured_feeds(root, ("ibkr", "yahoo"), {})
        path, cooldowns = load_cooldowns(root, feeds, now)
        with requests.Session() as session:
            history = VolatilityHistory(storage)
            try:
                yield (
                    history,
                    feeds,
                    collection.adapters(root, history, feeds, Deribit(session)),
                )
            finally:
                save_cooldowns(path, feeds, cooldowns)
                if "ibkr" in feeds:
                    feeds["ibkr"].gateway.close()
    finally:
        lock.release()


# Leave time for the sync runner to reap the stage before its six-minute timeout.
STAGE_WORK_SECONDS = 300


def publish_charts():
    from backend.markets.equities.volatility import publish

    storage = for_root(ROOT)
    catalog = load_catalog(ROOT / "config/equities.json")
    return (
        0 if publish(ROOT, EquityStore(storage), catalog, configured_only=True) else 75
    )


def refresh_charts(root, report, deadline):
    remaining = deadline - monotonic()
    if remaining <= 0 or report["storage_busy"] or not report["chart_refresh_pending"]:
        return
    started = monotonic()
    try:
        job = subprocess.run(
            [sys.executable, "-m", __spec__.name, "--publish-charts"],
            timeout=remaining,
        )
        published = job.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        published = False
    if published:
        report["chart_refresh_pending"] = False
        atomic_write_json(collection.json_ready(report), root / collection.STATE)
    print(
        f"Equity IV chart publication {'completed' if published else 'deferred'} "
        f"after {monotonic() - started:.2f} seconds",
        flush=True,
    )


def main():
    if under_test():
        raise RuntimeError(
            "Scheduled volatility needs an isolated root and fake providers in tests"
        )
    deadline = monotonic() + STAGE_WORK_SECONDS
    storage, now = for_root(ROOT), datetime.now(UTC)
    targets = universe(ROOT, load_catalog(ROOT / "config/equities.json"), now=now)
    with collector(ROOT, storage, now) as context:
        if context is None:
            print(
                "Historical volatility deferred while the equity collector holds its lock"
            )
            print(json.dumps({"deferrals": {"equity_sync.lock": 1}}), flush=True)
            return 0
        history, feeds, sources = context
        report = collection.run(
            ROOT, history, EquityStore(storage), targets, feeds, sources, now
        )
    print(
        f"Historical volatility {report['status']}: {len(report['stale'])}/{len(targets)} instruments missing the expected session"
    )
    print(json.dumps(report["collection"]), flush=True)
    refresh_charts(ROOT, report, deadline)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--publish-charts"] and not under_test():
        raise SystemExit(publish_charts())
    raise SystemExit(main())
