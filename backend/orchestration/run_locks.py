"""Locks of synchronization runs: tiers, shared stages, status files and the machine-wide memory-heavy slot."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import time

from backend.analytics.assessment.work_queue import STEP as ASSESSMENT_STEP
from backend.common import obs
from backend.common.common import utc_now
from backend.common.file_lock import lock_held_elsewhere, try_lock
from backend.common.paths import ROOT
from backend.orchestration.step_execution import human
from backend.orchestration.tiers import (
    ALL,
    ENERGY,
    PETROLEUM_PREPARE,
    VALIDATION_STEP,
)


def sync_status_path() -> Path:
    return Path(
        os.environ.get("SR_SYNC_STATUS_PATH") or ROOT / "state" / "sync_status.json"
    )


def lock_dir() -> Path:
    return sync_status_path().parent


def sync_progress_path(tier_name: str) -> Path:
    """Live per-step progress of one running tier, read by the dashboard (/api/sync-progress)."""
    return lock_dir() / f"sync_progress_{tier_name}.json"


def flock(name, blocking=True, lease=False):
    """Advisory lock next to the status file. ``lease``: the steps started under it hold it too."""
    return try_lock(lock_dir() / f"{name}.lock", blocking=blocking, lease=lease)


def stage_lock(step):
    """Serialize a shared offline stage across tiers and lanes."""
    return flock("sync_stage_" + re.sub(r"\W+", "_", step.key), lease=True)


@contextmanager
def flock_all(names):
    """Non-blocking: all of the locks, or none of them (yields False)."""
    with ExitStack() as locks:
        yield all(
            locks.enter_context(flock(name, blocking=False, lease=True))
            for name in names
        )


def lock_held(name):
    with flock(name, blocking=False) as acquired:
        return not acquired


def tier_running(name):
    locks = ALL.locks if name == ALL.name else (name,)
    return any(lock_held("sync_" + lock) for lock in locks)


# The scheduler starts this report outside the tiers (health.py). It peaks at 2.4 GB.
PROVIDER_HEALTH = "orchestration/health.py"


# Steps whose Python process peaks above ~1.2 GB RSS (children_max_rss_mb in logs/structured/events-20261207.jsonl:
# energy/sync.py 4.9 GB, pipeline/01_validate.py 4.4 GB, jodi secondary 4.3 GB / primary 3.0 GB, cftc 1.8 GB,
# eia/petroleum.py and steo/sync.py 1.3 GB; 22-25 December 2026: gas weekly 2.9 GB, publisher vintages 2.5 GB,
# russian seaborne and FIRMS 1.9 GB). On the 16 GB host (~6.5 GB wired, other applications resident) two or
# three of them at once, in different tiers, drove 4,000-7,500 swap-ins/s and made every database open take seconds.
# Assessment preparation also reads thousands of catalog histories. Under memory pressure a batch can
# hold a fundamentals reader lock long enough to make catalog publication time out.
# Machine-wide, at most SR_MEMORY_HEAVY_STEPS (default 1; 0 = no gate) of them run at once; the others wait their
# turn (logged). DuckDB's own budget (storage/config.py) is separate and still applies inside each of them.
MEMORY_HEAVY_SCRIPTS = frozenset(
    {
        "energy/sync.py",
        "pipeline/01_validate.py",
        "jodi/01_sync_primary.py",
        "jodi/02_sync_secondary.py",
        "cftc/40_sync_disaggregated.py",
        "eia/gas_weekly.py",
        "eia/petroleum.py",
        "fast/collect_firms.py",
        "macro_market/sync_publisher_vintages.py",
        "russian_seaborne/sync.py",
        "steo/sync.py",
        ASSESSMENT_STEP,
        PETROLEUM_PREPARE,
        PROVIDER_HEALTH,
    }
)


MEMORY_HEAVY_MAX_WAIT = 3 * 3600


# Rebuilds from data already collected. They hold the slot for up to 1.5 hours. Trade preparation also hands it
# over between reporters.
BACKGROUND_SCRIPTS = frozenset({ASSESSMENT_STEP, PETROLEUM_PREPARE})


# Publications of the collected data: up to about an hour, against a few minutes for most collectors.
PUBLICATION_SCRIPTS = frozenset({ENERGY, VALIDATION_STEP.key, PROVIDER_HEALTH})


SLOT_POLL_SECONDS = 1.0


def slot_rank(step_key, script):
    """Order for the memory-heavy slot: 0 collectors, 1 publications, 2 background rebuilds."""
    names = {step_key, script}
    if names & BACKGROUND_SCRIPTS:
        return 2
    return 1 if names & PUBLICATION_SCRIPTS else 0


def slot_queue(rank):
    """Locked (shared) by every step of this rank that waits for the memory-heavy slot."""
    return lock_dir() / f"memory_heavy.waiting.{rank}.lock"


@contextmanager
def _heavy_slot_turn(slots, rank, wait_limit):
    """Take the slot once no step of a lower rank number waits for it."""
    from backend.storage.locks import LockTimeout, flock as wait_flock

    deadline = time.monotonic() + wait_limit
    announced = wait_flock(slot_queue(rank), False, 5)
    try:
        while True:
            if not any(lock_held_elsewhere(slot_queue(n)) for n in range(rank)):
                turn = slots.acquire(0)
                try:
                    turn.__enter__()
                    break
                except LockTimeout:
                    pass
            if time.monotonic() >= deadline:
                raise LockTimeout("timed out waiting for the memory-heavy slot")
            time.sleep(SLOT_POLL_SECONDS)
    finally:
        announced.release()
    try:
        yield
    finally:
        turn.__exit__(None, None, None)


class MemoryHeavySlotTimeout(RuntimeError):
    """The collector could not be admitted within its wait budget."""


@contextmanager
def memory_heavy_slot(step_key, script, run_id=None, tier=None):
    """Hold one machine-wide memory-heavy slot while ``script`` runs (no-op for other scripts)."""
    count = int(os.environ.get("SR_MEMORY_HEAVY_STEPS", "1") or 1)
    if count <= 0 or MEMORY_HEAVY_SCRIPTS.isdisjoint((script, step_key)):
        yield 0.0
        return
    from backend.storage.locks import LockTimeout, Slots

    directory = lock_dir()
    directory.mkdir(parents=True, exist_ok=True)
    slots = Slots(directory, "memory_heavy", count, lease=True)
    holder = directory / "memory_heavy_holder.json"
    started = time.monotonic()
    if slots.in_use() >= count:
        try:
            current = json.loads(holder.read_text())
        except (OSError, ValueError):
            current = {}
        print(
            f"WAIT {step_key}: memory-heavy step slot busy ({current.get('step', 'another step')} since "
            f"{current.get('since', '?')}); waiting",
            flush=True,
        )
    wait_limit = max(
        0.0,
        float(os.environ.get("SR_MEMORY_HEAVY_WAIT_SECONDS") or MEMORY_HEAVY_MAX_WAIT),
    )
    try:
        cm = _heavy_slot_turn(slots, slot_rank(step_key, script), wait_limit)
        cm.__enter__()
    except LockTimeout:
        obs.event(
            "sync.step.memory_wait",
            level="warning",
            run_id=run_id,
            tier=tier,
            step=step_key,
            wait_s=round(time.monotonic() - started, 1),
            outcome="timed_out",
        )
        raise MemoryHeavySlotTimeout(
            f"Memory-heavy collector slot did not become available within {human(wait_limit)}"
        ) from None
    waited = time.monotonic() - started
    try:
        try:
            holder.write_text(
                json.dumps(
                    dict(step=step_key, tier=tier, pid=os.getpid(), since=utc_now())
                )
            )
        except OSError:
            pass
        if waited >= 1:
            obs.event(
                "sync.step.memory_wait",
                run_id=run_id,
                tier=tier,
                step=step_key,
                wait_s=round(waited, 1),
                outcome="acquired",
            )
        yield waited
    finally:
        cm.__exit__(None, None, None)
