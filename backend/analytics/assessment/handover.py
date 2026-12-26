"""Handing over the memory-heavy slot promptly, also from the middle of a slow read.

``YieldPoint.check`` runs between histories. On a machine short of memory one batched read, and afterwards the teardown
of a process with gigabytes of swapped memory, can take minutes each while a publication waits. A thread
therefore ends the process once somebody has waited for ``grace`` seconds. That is safe wherever it happens: caches are
replaced atomically, an open database transaction is rolled back, and only results since the last flush are repeated.
"""

import atexit
import os
import sys
import threading
import time
from pathlib import Path

from backend.analytics.assessment.results import YieldPoint
from backend.common.heavy_slot import TURN_ENV, YIELDED

GRACE_SECONDS = 30
# With everything reused a run has nothing new to save, yet reading it back can take 20 minutes on a busy disk. So many
# turns may end without new results; after them the run completes, however often somebody waits.
FREE_TURNS = 4
PROGRESS_FILES = (
    "state/oil_market_audit_cache/index.json.gz",
    "state/oil_market_result_cache/series/index.json.gz",
    "state/oil_market_result_cache/slices/index.json.gz",
)


def end(code):
    """End the process without freeing its memory first. Exit handlers still run."""
    atexit._run_exitfuncs()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def leave():
    """End the process as yielded. It may be in the middle of anything, so no exit handler runs."""
    print("ASSESSMENT yielded: progress saved, continues later", flush=True)
    os._exit(YIELDED)


class Handover(YieldPoint):
    """A YieldPoint with a thread that enforces it until ``finish``. After ``FREE_TURNS`` a turn that has saved nothing
    new is left alone, so the run always completes."""

    def __init__(self, root, *, grace=GRACE_SECONDS, poll=2, leave=leave, **options):
        super().__init__(**options)
        self.files = [Path(root) / name for name in PROGRESS_FILES]
        self.before = self._versions()
        self.grace, self.leave = grace, leave
        self.free = int(os.environ.get(TURN_ENV) or 1) <= FREE_TURNS
        self.finished = threading.Event()
        self.thread = threading.Thread(target=self._watch, args=(poll,), daemon=True)
        self.thread.start()

    def _versions(self):
        """The caches are only rewritten when their content changed."""
        return [f.stat().st_mtime_ns if f.exists() else None for f in self.files]

    def _watch(self, poll):
        waiting_since = None
        while not self.finished.wait(poll):
            now = time.perf_counter()
            if now - self.started < self.after or not self.waiting():
                waiting_since = None
                continue
            waiting_since = now if waiting_since is None else waiting_since
            if now - waiting_since >= self.grace and (
                self.free or self._versions() != self.before
            ):
                self.leave()
                return

    def finish(self):
        """The remaining work is short and saves nothing to continue from: let it complete."""
        self.finished.set()
        self.thread.join()
