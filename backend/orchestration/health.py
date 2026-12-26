"""Rebuild reports/provider_health.json from state/sync_status.json.

The scheduler's focused runs defer this report (it takes minutes); the scheduler runs
this module once after them so the /data-sources page and provider probes see new data.

    python -m backend.orchestration.health
"""

import json

from backend.common.paths import ROOT
from backend.orchestration.run_locks import (
    PROVIDER_HEALTH,
    MemoryHeavySlotTimeout,
    memory_heavy_slot,
    sync_status_path,
)
from backend.orchestration.run_status import write_provider_health


def main():
    try:
        return rebuild()
    except MemoryHeavySlotTimeout as error:
        print(error)  # The scheduler keeps the report pending and tries again.
        return 1


def rebuild():
    with memory_heavy_slot("provider_health", PROVIDER_HEALTH):
        # Read after the wait, so the report covers every run that finished meanwhile.
        try:
            status = json.loads(sync_status_path().read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            print(f"No readable sync status: {error}")
            return 1
        write_provider_health(ROOT, status)
    print("Provider health report rebuilt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
