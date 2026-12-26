"""Daily bounded UN Comtrade history backfill.

Disabled unless COMTRADE_DAILY_BUDGET is set, so deploying the job never starts a backfill by itself. It runs the
same resumable, idempotent comtrade/sync.py scheduler as the weekly energy run (priority reporters first, committed
partitions never fetched again). COMTRADE_DAILY_BUDGET is this job's allowance per UTC day, shared by its scheduled and
manual runs; every request of every run on the same UTC day also counts against the shared 'comtrade' daily stop
(450 of the key's 500 calls), so this job and the weekly run together never exceed it. Collection only: the weekly
run validates, normalizes and publishes.
"""

import os

from backend.common.app_settings import load_environment
from backend.common.common import ROOT
from backend.common.file_lock import locked
from backend.common.quota import Quota, daily_budget
from backend.collectors.comtrade.client import Client
from backend.collectors.comtrade.sync import sync

# The step may run for an hour (orchestration/tiers.py). Partitions are committed one by one, so stopping earlier only
# leaves the rest for the next run; being killed at the limit would report a working backfill as failed.
STOP_AFTER_SECONDS = 50 * 60


def main(root=ROOT, *, client=None):
    load_environment(root)
    budget = os.getenv("COMTRADE_DAILY_BUDGET", "").strip()
    if not budget:
        print(
            "COMTRADE DAILY: disabled; set COMTRADE_DAILY_BUDGET (requests per run) to enable the daily backfill"
        )
        return 0
    if not budget.isdigit() or int(budget) < 1:
        raise SystemExit("COMTRADE_DAILY_BUDGET must be a positive integer")
    key = os.getenv("COMTRADE_API_KEY", "")
    if not key and client is None:
        raise SystemExit(
            "COMTRADE DAILY: COMTRADE_API_KEY is required for the history backfill"
        )
    with (
        locked(root, "comtrade"),
        daily_budget(
            root, "comtrade_daily", int(budget), Quota(root, "comtrade")
        ) as left,
    ):
        if not left:
            print(
                f"COMTRADE DAILY: today's {budget} requests are used; resumes tomorrow (UTC)"
            )
            return 0
        sync(
            root,
            client=client or Client(root, key, budget=left),
            stop_after=STOP_AFTER_SECONDS,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
