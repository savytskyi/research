"""Supervise the read-only snapshot started by the private dashboard."""

import os
import signal
import sys

from backend.common.paths import CHECKOUT, ROOT
from backend.common.process_group import exit_on_term, run_job_process
from backend.markets.options import sync_history

TIMEOUT_SECONDS = 1800


def main():
    signal.signal(signal.SIGTERM, exit_on_term)
    result = run_job_process(
        [sys.executable, "-m", "scripts.sync_options", "--job", "snapshot"],
        cwd=CHECKOUT,
        timeout=TIMEOUT_SECONDS,
        env={**os.environ, sync_history.TRIGGER_ENV: "manual"},
    )
    if result.timed_out or result.launch_error:
        detail = (
            result.launch_error
            or f"Manual options snapshot exceeded {TIMEOUT_SECONDS // 60} minutes"
        )
        sync_history.append(
            ROOT,
            dict(
                trigger="manual",
                status="timeout" if result.timed_out else "error",
                error=detail,
            ),
        )
        print(detail, file=sys.stderr, flush=True)
    return result.code


if __name__ == "__main__":
    sys.exit(main())
