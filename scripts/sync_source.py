"""Collect one or more sources now, beside the scheduled runs, and update their status.

    python -m scripts.sync_source eia_gas_weekly eia_petroleum

Runs the same collector, stages and checks as the scheduler, in its own lane, so a busy tier does not delay it.
A collector that is already running is waited for. The status report is rebuilt before the command returns.
Exit codes: 0 every source collected, 1 a step failed, 75 another manual run of the tier is active.
"""

import argparse
from collections import defaultdict
from dataclasses import replace
import os

from backend.analytics.assessment import work_queue as assessment_queue
from backend.common.paths import ROOT
from backend.orchestration import source_status
from backend.orchestration.runner import run_tier
from backend.orchestration.tiers import TIERS, focus

LANE = "manual"


def manual_tier(name, sources):
    """The tier's part that refreshes ``sources``, in the manual lane."""

    def selected(key):
        return [value for source in sources for value in source.get(key, ())]

    tier = focus(TIERS[name], selected("jobs"), selected("stages"), selected("catalog"))
    return replace(tier, lane=LANE)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("sources", nargs="+", metavar="SOURCE")
    args = parser.parse_args(argv)
    known = {source["id"]: source for source in source_status.load_sources(ROOT)}
    tiers = defaultdict(list)
    for sid in dict.fromkeys(args.sources):
        source = known.get(sid)
        if source is None:
            parser.error(f"unknown source {sid}")
        if source.get("manual_entry") or source.get("frozen"):
            parser.error(f"{sid} is not collected automatically")
        if source_status.requires_ibkr(source) or source.get("lane"):
            parser.error(
                f"{sid} runs in its own lane: use Sync on the Data Sources page"
            )
        tiers[source["tier"]].append(source)
    # The assessment is rebuilt by the scheduler's own lane, not once per manual run.
    os.environ[assessment_queue.DEFER_ENV] = "1"
    codes = [run_tier(manual_tier(name, chosen)) for name, chosen in tiers.items()]
    report = source_status.write(ROOT)
    for row in report["sources"]:
        if row["id"] in args.sources:
            print(f"{row['id']}: {row['health']}, latest {row['latest_observation']}")
    return max(codes)


if __name__ == "__main__":
    raise SystemExit(main())
