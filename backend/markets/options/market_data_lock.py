"""The account's IBKR market-data lines, shared by the jobs that stream quotes.

TWS allows 100 simultaneous market-data lines. The options snapshot streams up to 90 (``collection``
``max_market_data_lines`` minus ``reserved_lines``), the futures curve job up to 40: together they exceed the limit and
IBKR answers error 101 for the excess tickers. The scheduler runs the options snapshot in its own lane, beside the fast
tier's 15-minute futures job (docs/collectors.md), so both hold this lock while they stream quotes:

  options snapshot   waits for the lock (a futures run takes 1-3 minutes), bounded by its window end
  futures curves     never waits: while a snapshot streams it defers ('not_due'); its next 15-minute run collects
  equity options     scheduled captures wait up to 2 minutes (they start on the same quarter hour as the curves)
  volatility futures waits up to 90 seconds once per run, then defers its remaining targets to the next check
  research scans     wait up to 3 minutes for the lines, and for a running options snapshot, within the scan deadline

The lock file (state/ibkr_market_data.lock) holds a JSON line naming the holder, so a waiter can say what blocked it.
The OS releases an flock when its process exits, so a killed holder cannot leave the lines locked.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import time

LOCK = "state/ibkr_market_data.lock"
DEFAULT_WAIT_SECONDS = 360  # longer than the futures job's 5-minute step timeout


@dataclass
class Hold:
    acquired: bool
    waited_seconds: float = 0.0
    holder: dict | None = (
        None  # who held the lines when this process could not get them
    )

    def describe(self):
        h = self.holder or {}
        who = h.get("job") or "another IBKR job"
        return f"{who} (pid {h.get('pid', '?')}, since {h.get('since', '?')})"


def _holder(handle):
    try:
        handle.seek(0)
        return json.loads(handle.read() or "null")
    except (OSError, ValueError):
        return None


@contextmanager
def hold(
    root,
    job,
    wait_seconds=0.0,
    poll_seconds=1.0,
    sleep=time.sleep,
    clock=time.monotonic,
):
    """Yield a Hold; ``acquired`` False when the lines stayed busy for ``wait_seconds`` (0 = do not wait)."""
    path = Path(root) / LOCK
    path.parent.mkdir(parents=True, exist_ok=True)
    started = clock()
    with path.open("a+") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                waited = clock() - started
                if waited >= wait_seconds:
                    yield Hold(False, round(waited, 1), _holder(handle))
                    return
                sleep(min(poll_seconds, max(wait_seconds - waited, 0.01)))
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(
                json.dumps(
                    dict(
                        job=job,
                        pid=os.getpid(),
                        since=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    )
                )
            )
            handle.flush()
            yield Hold(True, round(clock() - started, 1))
        finally:
            try:
                handle.seek(0)
                handle.truncate()
            except OSError:
                pass
            fcntl.flock(handle, fcntl.LOCK_UN)
