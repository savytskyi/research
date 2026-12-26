"""How a long background step gives up the machine's memory-heavy slot (orchestration/run_locks.py)."""

import os

from backend.common.file_lock import lock_held_elsewhere

# Exit code of a step that saved its progress and stopped early; the runner starts it again in a later turn.
YIELDED = 76
HEAVY_QUEUE_ENV = "SR_MEMORY_HEAVY_QUEUE"
# 1 for the first start of a step, 2 after its first yield, and so on.
TURN_ENV = "SR_BACKGROUND_TURN"


def collector_waiting():
    """True while a collector or publication waits for the slot this process runs in."""
    queues = os.environ.get(HEAVY_QUEUE_ENV, "").split(os.pathsep)
    return any(lock_held_elsewhere(path) for path in queues if path)
