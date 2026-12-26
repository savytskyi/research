"""Nightly storage maintenance, started by the scheduler once a day after 03:30 local time
(orchestration/scheduler.py:refresh_maintenance; state in state/scheduler.json "maintenance").

1. storage report and growth forecast        maintenance/storage_report.py
2. signal ledger catch-up                    assessment/ledger.py
3. reference-aware collection report         maintenance/storage_gc.py   (REPORT-ONLY, every class)
4. data integrity report                     backend.storage integrity --publish
5. futures quote snapshot check              markets/pricing/snapshot_integrity.py

Energy objects are no longer deleted here (2026-12-08). The step 'storage_gc_energy' deleted unreferenced
data/energy/objects files daily (operator-approved 2026-11-04) while every publication rewrote them. The catalog is now
published as generations in fundamentals.duckdb (energy/generation.py) and no object is written any more; the remaining
objects are the former publication and the inputs of saved assessments. They are reported (class energy_objects) and
removing them is a separate operator decision.

The nightly report no longer includes class energy_objects (2026-12-08): finding their references read every file
under data/, state/ and reports/ on the USB HDD (hours of I/O each night) for files nothing writes any more. An
operator can still run `maintenance/storage_gc.py --class energy_objects` (report only).

Each step runs in its own process so one failure never skips the others. The combined
result is written to reports/storage/maintenance_latest.json, with each step's CPU time, peak
child RSS and block I/O (getrusage of the finished step and the workers it waited for).

GC workers: 2 (was 4 until 2026-11-16). The scan is read-bound on the shared disk; on the 16 GB
host it overlapped assessment runs and swapping. The worker count only changes how token scans
are spread over processes, never which files are scanned or kept (tests/test_storage_maintenance.py).
"""

import resource
import subprocess
import sys
import time
from datetime import datetime, timezone
from backend.common.common import atomic_write_json
from backend.common.file_lock import LOCK_BUSY, state_lock
from backend.common.paths import CHECKOUT, ROOT
from backend.common.process_group import owned_process

STEP_TIMEOUT_SECONDS = 3600

GC_WORKERS = "2"
STEPS = [
    ("storage_report", ["-m", "scripts.maintenance.storage_report"]),
    ("ledger", ["-m", "backend.analytics.assessment.ledger"]),
    ("data_integrity", ["-m", "backend.storage", "integrity", "--publish"]),
    ("futures_snapshots", ["-m", "backend.markets.pricing.snapshot_integrity"]),
    (
        "storage_gc_report",
        [
            "-m",
            "scripts.maintenance.storage_gc",
            "--workers",
            GC_WORKERS,
            "--class",
            "legacy_assessment",
            "--class",
            "cas_orphans",
            "--class",
            "history_cache",
        ],
    ),
]


def usage(before, after):
    """CPU seconds and block operations of one finished step (cumulative child counters, so the
    delta); peak RSS is the largest single child so far (getrusage cannot reset it), on macOS in bytes."""
    return dict(
        user_cpu_seconds=round(after.ru_utime - before.ru_utime, 1),
        system_cpu_seconds=round(after.ru_stime - before.ru_stime, 1),
        block_inputs=after.ru_inblock - before.ru_inblock,
        block_outputs=after.ru_oublock - before.ru_oublock,
        max_child_rss=after.ru_maxrss * (1 if sys.platform == "darwin" else 1024),
    )


def main():
    # A scheduler killed before it saved this run would start it again.
    with state_lock("maintenance", blocking=False, lease=True) as acquired:
        if not acquired:
            print("Maintenance is already running")
            return LOCK_BUSY
        return run_steps()


def run_steps():
    results = {}
    for name, args in STEPS:
        started = time.time()
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        try:
            with owned_process(
                [sys.executable, *args],
                cwd=CHECKOUT,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ) as proc:
                stdout, stderr = proc.communicate(timeout=STEP_TIMEOUT_SECONDS)
            exit_code = proc.returncode
        except subprocess.TimeoutExpired as exc:
            exit_code = 124
            stdout = (
                (exc.stdout or "")
                if isinstance(exc.stdout, str)
                else (exc.stdout or b"").decode(errors="replace")
            )
            stderr = (
                (exc.stderr or "")
                if isinstance(exc.stderr, str)
                else (exc.stderr or b"").decode(errors="replace")
            ) + f"\nStep timed out after {STEP_TIMEOUT_SECONDS}s"
        results[name] = dict(
            exit=exit_code,
            seconds=round(time.time() - started),
            resources=usage(before, resource.getrusage(resource.RUSAGE_CHILDREN)),
            tail=(stdout + stderr)[-2000:],
        )
        print(
            f"[{datetime.now(timezone.utc).isoformat(timespec='seconds')}] {name}: exit {exit_code} in {results[name]['seconds']}s",
            flush=True,
        )
        print(stdout[-4000:], stderr[-4000:], sep="\n", flush=True)
    summary = dict(
        finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        steps=results,
        ok=all(r["exit"] == 0 for r in results.values()),
    )
    out = ROOT / "reports/storage"
    atomic_write_json(summary, out / "maintenance_latest.json")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
