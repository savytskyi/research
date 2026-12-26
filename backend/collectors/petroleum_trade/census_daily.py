"""Daily bounded US Census customs backfill.

Disabled unless CENSUS_DAILY_BUDGET is set, so deploying the job never starts a backfill by itself. It runs the same
Census-only sync as `petroleum_trade/sync.py --census-only`: incremental partitions, release probes, negative cache
and the consecutive-failure stop. CENSUS_DAILY_BUDGET is this job's allowance per UTC day, shared by its scheduled and
manual runs; every Census request of every run on the same UTC day also counts against the shared 'census' daily
counter (census_quota) and the 400/day petroleum_trade ledger, so this job and the weekly petroleum_trade run cannot
together exceed either. Collection only: the weekly run's --prepare-only stage publishes what is stored here.
"""

import os

from backend.common.app_settings import load_environment
from backend.common.common import ROOT
from backend.common.file_lock import locked
from backend.common.quota import daily_budget
from backend.collectors.petroleum_trade.sync import census_block, census_quota, sync
from backend.common.source_hold import clear_hold, set_hold

SOURCE_ID = "census_trade"  # config/data_sources.json


def hold_while_blocked(root, now=None):
    """Mirror a confirmed Census access block as a scheduler hold (lib/source_hold.py), or clear it."""
    from datetime import datetime, timezone

    now = now or datetime.now(timezone.utc)
    block = census_block(root, now)
    if block:
        set_hold(
            root,
            SOURCE_ID,
            block["blocked_until"],
            kind="access_restricted",
            now=now,
            reason=f"{block['reason']}; since {block['blocked_since']}",
        )
    else:
        clear_hold(root, SOURCE_ID)
    return block


def main(root=ROOT):
    load_environment(root)
    budget = os.getenv("CENSUS_DAILY_BUDGET", "").strip()
    if not budget:
        print(
            "CENSUS DAILY: disabled; set CENSUS_DAILY_BUDGET (requests per run) to enable the daily backfill"
        )
        return 0
    if not budget.isdigit() or int(budget) < 1:
        raise SystemExit("CENSUS_DAILY_BUDGET must be a positive integer")
    block = hold_while_blocked(root)
    if block:
        # Checked before the petroleum_trade lock: a paused source must not wait up to 2 h behind the weekly run.
        print(
            f"CENSUS DAILY: BLOCKED; 0 requests; {block['reason']} since {block['blocked_since']}; "
            f"paused until {block['blocked_until']}; stored history retained"
        )
        return 1
    with (
        locked(root, "petroleum_trade"),
        daily_budget(root, "census_daily", int(budget), census_quota(root)) as left,
    ):
        if not left:
            print(
                f"CENSUS DAILY: today's {budget} requests are used; resumes tomorrow (UTC)"
            )
            return 0
        code = int(
            sync(root, budget=left, sources=("Census",), national=False, publish=False)
        )
    hold_while_blocked(root)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
