"""Release-aware scheduler: refresh each source when its publisher releases new data.

Every tick (30 s) evaluates config/data_sources.json with orchestration/source_status.py.
Sources whose release has passed without the data arriving, interval sources that are
due, and sources requested from the /data-sources page are grouped by tier and run as
one focused tier run each (``sync_<tier>.py --only ... --stage ... --scope ...``), so
the usual locks, status file, provider health report and run summary apply unchanged.

Each tier is one execution lane: one run at a time. A source with ``"lane"`` in its config
(the CL options snapshot: ``options``) runs in its own lane beside its tier
(``sync_fast.py --lane=options --only=...``, lock sync_fast_options), so a long collector or
stage of the tier (energy/sync.py, assessment/prepare.py) cannot make it miss its window.
A due source whose lane is busy records ``blocked_by`` (scheduler congestion) until it starts.
A source with ``"busy_lane"`` (the 15-minute IBKR futures curves: ``market_data``) normally runs in its tier
with its stages; while the tier is busy (a long historical run) it runs its IBKR jobs alone in that lane
instead, without stages (the busy tier run ends with them), so a live capture never waits behind a backfill.
Weekly releases use the ``releases`` lane the same way (``release_beside``).

If a run finds no new data the source is retried with back-off (the publisher may be
late or its service may have failed), more slowly once overdue, until it arrives or
the next release cycle starts. A run refused because a cron/manual run holds the tier
lock is retried after a few minutes without counting as an attempt.

Runs are started in their own session: stopping the scheduler (or the web server that
started it) does not kill a collector half way; the next scheduler instance adopts it.

Run one scheduler per data directory. To have the web server start it, set
SR_SCHEDULER=1 in .env and restart the server. Otherwise, run it separately
from the source checkout with its virtual environment active.

    python -m scripts.sync_scheduler              # run until stopped
    python -m scripts.sync_scheduler --once       # one tick, then exit (cron-friendly)
    python -m scripts.sync_scheduler --dry-run    # log what would run, run nothing

Nightly storage maintenance (maintenance/daily.py: storage report, signal ledger,
storage GC) runs once a day after MAINTENANCE_AT local time, one run at a time.

State: state/scheduler.json; per-run output: logs/scheduler/; requests from the page:
state/scheduler_requests/<source id>.json.
"""

from copy import deepcopy
from datetime import datetime, time as clock_time, timedelta, timezone
from pathlib import Path
import os
import re
from queue import Full, Queue
import signal
import subprocess
import sys
from threading import Event, Thread
import time

from backend.analytics.assessment.fundamentals_publish import (
    STAGES as FUNDAMENTALS_STAGES,
)
from backend.common import obs
from backend.common.file_lock import LOCK_BUSY, try_lock
from backend.analytics.assessment import work_queue as assessment_queue
from backend.markets.options.availability import CLOSED
from backend.orchestration import source_status
from backend.orchestration import schedule as schedule_rules
from backend.orchestration.run_status import DEFER_HEALTH_ENV
from backend.orchestration.source_status import (
    iso,
    parse_time,
    read_json,
    utc_now,
    write_json,
)
from backend.orchestration.tiers import LANE_STAGES, LANES, MODEL_STEPS, STAGES
from backend.common.data_providers import held
from backend.common.paths import ROOT
from backend.common.paths import CHECKOUT

BUSY_RETRY = timedelta(minutes=5)
TICK_SECONDS = 30
IDLE_SAVE_INTERVAL = timedelta(seconds=60)
REPORT_IDLE_SECONDS = 300
OBSERVATION_RETRY_GRACE = timedelta(minutes=2)
# The API falls back after three minutes without revalidation.
FUNDAMENTALS_IDLE_SECONDS = 120
HISTORY_DRAIN_SECONDS = 5
MONITOR_EVERY_TICKS = 10  # system sample + schedule snapshot every 5 min
COVERAGE_EVERY_TICKS = 60  # dataset/checkpoint coverage every 30 min
RUN_HISTORY = 100
LOG_FILES_KEPT = 200
RUNNABLE = ("due", "awaiting", "failed", "overdue")
MAINTENANCE_AT = clock_time(3, 30)  # local time
BACKUP_CHECK_SECONDS = 300
# Rebuilding the provider report takes minutes; during a long run once per this interval is enough. It is always
# rebuilt when the run ends.
HEALTH_MID_RUN_INTERVAL = timedelta(minutes=15)


def planned_ibkr_skip(steps, records):
    """The broker window prevented collection, with no incomplete or failed steps."""
    skipped = False
    for step in steps:
        record = records.get(step, {})
        if record.get("status") == "ok":
            continue
        if record.get("status") != "skipped" or record.get("reason") != CLOSED:
            return False
        skipped = True
    return skipped


def record_job_history(root, lane, tier, run, code, now, results):
    """Append the finished run to system.sqlite job_history (storage.system). Advisory: never breaks scheduling."""
    try:
        from backend.storage import for_root, system

        outcomes = set(results.values())
        if code == LOCK_BUSY:
            status = "busy"
        elif code not in (0, None) or "failed" in outcomes:
            status = "failed"
        elif outcomes and outcomes <= {"skipped", "planned_offline"}:
            status = "skipped"
        elif code == 0 or (
            outcomes and outcomes <= {"ok", "skipped", "planned_offline"}
        ):
            # An adopted process has no exit code. Use its recorded results.
            status = "success"
        else:
            status = "unknown"
        system.record_job(
            for_root(root),
            lane,
            status,
            run["started_at"],
            iso(now),
            tier=tier,
            exit_code=code,
            detail={
                "sources": run["sources"],
                "results": results,
                "log": run.get("log"),
            },
        )
    except Exception as exc:  # noqa: BLE001 - job history must not stop the scheduler
        print(
            f"{iso(now)} job history not recorded: {type(exc).__name__}: {exc}",
            flush=True,
        )


def current_records(details, steps, sid, required_stages, started, code):
    """The records of ``steps`` that belong to the run started at ``started``."""
    current = {
        step: details[step]
        for step in steps
        if step in details
        and (
            parse_time(details[step].get("started_at"))
            or parse_time(details[step].get("finished_at"))
            or (
                started
                if code is not None
                else datetime.min.replace(tzinfo=timezone.utc)
            )
        )
        >= started
    }
    shared = current.get("energy/sync.py", {})
    if (
        "energy/sync.py" in required_stages
        and shared.get("status") == "failed"
        and (shared.get("outcomes") or {}).get(sid, [None])[0] == "ok"
    ):
        # Another source failed in the shared publication; this one's datasets were published.
        current["energy/sync.py"] = dict(shared, status="ok")
    return current


def own_energy_failures(jobs, failed):
    """The failures of an energy-only source, from its own rows of the shared run."""
    # energy/sync.py exits 1 when *any* of its sources fails (2026-11: the UK stock workbook and
    # Eurostat's new 'XK' reporter failed BTS and Gulf disruption runs too, so they were retried for
    # nothing), and a whole-run timeout hit sources that had already finished. Judge an energy-only
    # source by its own rows from this run; without complete evidence the failure or timeout stands.
    recorded = failed[0].get("outcomes") or {}
    outcomes = [recorded.get(job.split(":", 1)[1]) for job in jobs]
    if not all(outcomes):
        return failed
    own = [detail for outcome, detail in outcomes if outcome == "failed"]
    return [dict(failed[0], status="failed", reason=own[0])] if own else []


def pid_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def process_identity(pid):
    """Return start time, group and command for a live process, or None if inspection fails."""
    try:
        row = subprocess.check_output(
            [
                "/bin/ps",
                "-ww",
                "-p",
                str(pid),
                "-o",
                "lstart=",
                "-o",
                "pgid=",
                "-o",
                "state=",
                "-o",
                "command=",
            ],
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
            text=True,
            timeout=1,
            stderr=subprocess.DEVNULL,
        ).strip()
        started = datetime.strptime(row[:24], "%a %b %d %H:%M:%S %Y").replace(
            tzinfo=timezone.utc
        )
        group, state, command = row[24:].split(maxsplit=2)
        return started, int(group), state, command
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def adopted_alive(run, command):
    pid = run.get("pid")
    if not pid_alive(pid):
        return False
    identity = process_identity(pid)
    if identity is None:
        # A process can exit between kill(0) and ps. If inspection is unavailable,
        # preserve the lane while its PID still exists.
        return pid_alive(pid)
    started, group, state, actual = identity
    if state.startswith("Z") or group != pid:
        return False
    if recorded := parse_time(run.get("process_started_at")):
        if started != recorded:
            return False
    elif (launched := parse_time(run.get("started_at"))) and started < launched:
        return False
    return bool(command) and actual.endswith(" " + " ".join(command))


def request_version(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return [stat.st_dev, stat.st_ino, stat.st_mtime_ns]


class Scheduler:
    def __init__(
        self,
        root=ROOT,
        *,
        dry_run=False,
        python=None,
        clock=utc_now,
        launcher=None,
        maintenance=True,
    ):
        self.root = Path(root)
        self.dry_run = dry_run
        self.python = python or sys.executable
        self.clock = clock
        self.launcher = launcher or self._popen
        self.processes = {}  # tier -> Popen started by this instance
        self.state = read_json(self.root / source_status.SCHEDULER_STATE, {}) or {}
        self.state.setdefault("sources", {})
        self.state.setdefault("runs", [])
        self.state.setdefault("active", {})
        self.state.setdefault("health", {})
        self.state.setdefault("served_requests", {})
        self.request_queue_errors = {}
        self.health_process = None
        self.maintenance = maintenance
        self.state.setdefault("maintenance", {})
        self.maintenance_process = None
        self.backup_process = None
        self.backup_checked = float("-inf")
        self.last_saved_state = None
        self.last_saved_at = None
        self.monitor_process = None
        self.report_process = None
        self.report_started = float("-inf")
        self.report_dirty = True
        self.sync_status_seen = None
        self.planned_offline = set()
        self.fundamentals_processes = {}
        self.fundamentals_dirty = set(FUNDAMENTALS_STAGES)
        self.fundamentals_cursor = 0
        self.history_queue = None
        self.history_drained = Event()
        self.ticks = 0

    # ------------------------------------------------------------------ paths
    @property
    def requests_dir(self):
        return self.root / "state" / "scheduler_requests"

    @property
    def log_dir(self):
        return self.root / "logs" / "scheduler"

    # ------------------------------------------------------------------ requests
    def pending_requests(self):
        """Source ids requested from the page ('Sync now')."""
        self.request_queue_errors.clear()
        try:
            entries = list(self.requests_dir.iterdir())
        except FileNotFoundError:
            return {}
        except OSError as error:
            self.request_queue_errors["directory"] = error.strerror or str(error)
            return {}

        paths = {path for path in entries if path.name.endswith(".json")}
        if not self.dry_run:
            for claim in entries:
                if not claim.name.endswith(".ack"):
                    continue
                path = claim.with_suffix(".json")
                try:
                    self.finish_request_removal(
                        claim, self.state["served_requests"].get(claim.stem)
                    )
                except OSError as error:
                    self.request_queue_errors[path.name] = (
                        f"acknowledgement: {error.strerror or error}"
                    )
                    # Keep this source's claim intact until recovery succeeds.
                    paths.discard(path)
                else:
                    paths.add(path)  # Recovery may have restored this request.

        requests = {}
        for path in paths:
            try:
                if (version := request_version(path)) is not None:
                    requests[path.stem] = version
            except OSError as error:
                self.request_queue_errors[path.name] = (
                    f"read: {error.strerror or error}"
                )
        return requests

    def remove_request(self, sid, version):
        path = self.requests_dir / f"{sid}.json"
        claim = path.with_suffix(".ack")
        try:
            if request_version(path) != version or request_version(claim) is not None:
                return
            try:
                path.rename(claim)
            except FileNotFoundError:
                return
            self.finish_request_removal(claim, version)
        except OSError as error:
            self.request_queue_errors[path.name] = (
                f"acknowledgement: {error.strerror or error}"
            )

    def finish_request_removal(self, claim, acknowledged):
        # A writer can replace the request between stat and rename. Restore a
        # newer request unless an even newer one is already at the target.
        if request_version(claim) != acknowledged:
            try:
                os.link(claim, claim.with_suffix(".json"))
            except FileExistsError:
                pass
        claim.unlink(missing_ok=True)

    def process_started(self, process):
        identity = (
            process_identity(process.pid) if self.launcher == self._popen else None
        )
        return iso(identity[0]) if identity is not None else None

    # ------------------------------------------------------------------ runs
    def command(self, tier, sources, lane=None):
        args = [f"--lane={lane}"] if lane and lane != tier else []
        for flag, key in (
            ("--only", "jobs"),
            ("--stage", "stages"),
            ("--scope", "catalog"),
        ):
            values = dict.fromkeys(
                value for source in sources for value in source.get(key, [])
            )
            # --flag=value: stage names such as 'sync_options.py --job publish' contain flags.
            args += [f"{flag}={value}" for value in values]
        return [self.python, "-m", f"scripts.sync_{tier}", *args]

    def _popen(self, command, log_path, *, detached=True):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log:
            return subprocess.Popen(
                command,
                cwd=CHECKOUT,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=detached,
                env={
                    **os.environ,
                    "PYTHONUNBUFFERED": "1",
                    DEFER_HEALTH_ENV: "1",
                    # Their assessment stage becomes a pending request (refresh_assessment).
                    assessment_queue.DEFER_ENV: "1",
                },
            )

    def launch(self, tier, sources, decisions, now, forced=None, lane=None):
        lane = lane or tier
        command = self.command(tier, sources, lane)
        ids = [source["id"] for source in sources]
        stamp = now.strftime("%Y%m%dT%H%M%SZ")
        log_path = self.log_dir / f"{stamp}_{lane}.log"
        print(
            f"{iso(now)} RUN {lane}: {', '.join(ids)}"
            + (" (requested)" if forced else "")
            + ("  [dry run]" if self.dry_run else ""),
            flush=True,
        )
        print("    " + " ".join(command[1:]), flush=True)
        previous_attempts = {}
        for source in sources:
            decision = decisions[source["id"]]
            cycle = (
                "interval"
                if source["schedule"]["kind"] == "interval"
                else decision["cycle"]
            )
            previous = source_status.attempt_memory(
                source, self.state["sources"].get(source["id"], {})
            )
            if (
                source_status.requires_ibkr(source)
                or previous.get("last_result") == "failed"
            ):
                previous_attempts[source["id"]] = previous
            attempts = (
                previous.get("attempts", 0) if previous.get("cycle") == cycle else 0
            )
            memory = self.state["sources"][source["id"]] = dict(
                cycle=cycle,
                attempts=attempts + 1,
                last_attempt_at=iso(now),
                last_result="dry_run" if self.dry_run else "running",
                hold_until=None,
                lane=lane,
                previous_result=previous.get("last_result"),
                log=str(log_path.relative_to(self.root)),
            )
            if source["schedule"]["kind"] == "windows" and decision.get("cycle"):
                # Slot accounting (options snapshots): when the slot opened, how late this attempt starts, and why.
                memory.update(
                    slot=decision["cycle"],
                    start_delay_seconds=round(
                        (now - parse_time(decision["cycle"])).total_seconds()
                    ),
                    delayed_by=previous.get("blocked_by")
                    if previous.get("blocked_cycle") == decision["cycle"]
                    else None,
                )
        if self.dry_run:
            self.state["runs"].append(
                dict(
                    tier=tier,
                    lane=lane,
                    sources=ids,
                    started_at=iso(now),
                    finished_at=iso(now),
                    exit=None,
                    dry_run=True,
                    command=command[1:],
                )
            )
            return
        try:
            process = self.launcher(command, log_path)
        except OSError as error:
            print(f"{iso(now)} could not start {lane}: {error}", flush=True)
            for sid in ids:
                self.state["sources"][sid].update(
                    last_result="failed",
                    detail=f"could not start: {error}",
                    hold_until=iso(now + BUSY_RETRY)
                    if forced and sid in forced
                    else None,
                )
            return
        run = self.track_run(lane, tier, process, command, log_path, now, ids, forced)
        if previous_attempts:
            run["previous_attempts"] = previous_attempts

    def track_run(
        self, lane, tier, process, command, log_path, now, sources, requested=None
    ):
        self.processes[lane] = process
        run = self.state["active"][lane] = dict(
            tier=tier,
            pid=process.pid,
            sources=sources,
            started_at=iso(now),
            log=str(log_path.relative_to(self.root)),
            command=command[1:],
            requested=sorted(requested or ()),
            request_versions=requested or {},
            process_started_at=self.process_started(process),
        )
        return run

    def reap(self, now):
        # Keyed by lane: a tier name, or a lane such as 'options' (runs written before lanes carry no 'tier').
        completed = False
        for lane, run in list(self.state["active"].items()):
            process = self.processes.get(lane)
            if process is not None:
                code = process.poll()
                if code is None:
                    continue
            elif adopted_alive(run, run.get("command")):
                continue  # started by an earlier scheduler instance; still running
            else:
                code = None  # adopted run; outcome comes from the status file
            self.finish(run.get("tier", lane), run, code, now, lane)
            self.processes.pop(lane, None)
            del self.state["active"][lane]
            completed = True
        return completed

    def finish(self, tier, run, code, now, lane=None):
        lane = lane or tier
        status = read_json(self.root / source_status.SYNC_STATUS, {}) or {}
        details = status.get("step_details", {})
        started = parse_time(run["started_at"])
        run_name = tier if lane == tier else f"{tier}_{lane}"
        focused = (status.get("focused_runs") or {}).get(run_name, {})
        if (
            run.get("pid") is not None
            and focused.get("pid") == run["pid"]
            and parse_time(focused.get("started_at")) is not None
            and parse_time(focused["started_at"]) >= started
        ):
            details = focused["step_details"]
            # After a restart only the tier's committed result distinguishes a
            # completed failed attempt from a child that exited mid-run.
            if code is None and focused.get("exit") in (0, 1):
                code = focused["exit"]
        sources = {
            source["id"]: source for source in source_status.load_sources(self.root)
        }
        print(
            f"{iso(now)} END {lane}: exit {code} ({', '.join(run['sources'])})",
            flush=True,
        )
        deferred = set()
        for sid in run["sources"]:
            if sid not in run.get("settled", ()):
                self.settle_source(
                    sid, run, lane, code, now, details, sources, deferred
                )
        if code != LOCK_BUSY and any(
            sources.get(sid, {}).get("providers") for sid in run["sources"]
        ):
            self.state["health"]["pending"] = (
                True  # the page and provider probes need the new data
            )
        self.state["runs"].append(
            dict(
                tier=tier,
                lane=lane,
                sources=run["sources"],
                started_at=run["started_at"],
                finished_at=iso(now),
                exit=code,
                log=run.get("log"),
                command=run.get("command"),
                requested=run.get("requested", []),
            )
        )
        self.state["runs"] = self.state["runs"][-RUN_HISTORY:]
        results = {
            sid: "planned_offline"
            if sid in deferred
            else self.state["sources"].get(sid, {}).get("last_result")
            for sid in run["sources"]
        }
        args = (self.root, lane, tier, run, code, now, results)
        if self.launcher != self._popen:
            record_job_history(*args)
        else:
            if self.history_queue is None:
                self.history_queue = Queue(RUN_HISTORY)
                Thread(target=self.write_job_history, daemon=True).start()
            try:
                self.history_queue.put_nowait(args)
            except Full:
                print(
                    f"{iso(now)} Job history queue is full; run is in scheduler.json",
                    flush=True,
                )

    @staticmethod
    def source_steps(source, tier):
        """(collection steps, every step whose result decides the source's attempt)."""
        # energy:<source> jobs share the energy/sync.py step: its record holds each source's own result.
        collection = [
            step
            for job in source_status.source_jobs(source)
            for step in (
                ["energy/sync.py"]
                if job.startswith("energy:")
                else source_status.job_steps(job, tier, include_validation=True)
            )
        ]
        return collection, list(
            dict.fromkeys([*collection, *source.get("required_stages", ())])
        )

    def release_beside(self, lane, config):
        """What to run for a release while its tier is busy, or None to wait for the tier.

        A source the busy run has already polled is only collected again: that run publishes the result, provided
        neither its model nor any of the source's stages has started. Any other source gets its complete run."""
        run = self.state["active"][lane]
        if config["id"] not in run["sources"]:
            return config
        progress = (
            read_json(self.root / "state" / f"sync_progress_{lane}.json", {}) or {}
        )
        steps = {step["step"]: step["status"] for step in progress.get("steps", ())}
        stages = [STAGES[name].key for name in config["stages"]]
        model = [step.key for step in MODEL_STEPS if step.key in steps]
        if (
            config["id"] in run.get("settled", ())
            and progress.get("pid") == run.get("pid")
            and all(steps.get(key) == "pending" for key in (*stages, *model))
        ):
            return {**config, "stages": [], "catalog": []}
        return None

    def settle_finished_sources(self, now):
        """Record sources whose steps are done although their run continues with other work.

        A tier run can last hours; its first sources must not show as running, or keep an older failure, until
        its last stage ends."""
        path = self.root / source_status.SYNC_STATUS
        try:
            changed_at = path.stat().st_mtime_ns
        except OSError:
            return
        if changed_at == self.sync_status_seen:
            return
        self.sync_status_seen = changed_at
        self.report_dirty = True  # also covers runs started by hand
        details = (read_json(path, {}) or {}).get("step_details", {})
        sources = {
            source["id"]: source for source in source_status.load_sources(self.root)
        }
        for lane, run in self.state["active"].items():
            tier = run.get("tier", lane)
            own = {
                step: record
                for step, record in details.items()
                if record.get("pid") == run.get("pid")
                and record.get("status") in ("ok", "failed", "timeout")
                and (parse_time(record.get("started_at")) or now)
                >= parse_time(run["started_at"])
            }
            for sid in run["sources"]:
                if sid in run.get("settled", ()):
                    continue
                _, steps = self.source_steps(sources.get(sid, {}), tier)
                if not steps or not all(step in own for step in steps):
                    continue
                self.settle_source(sid, run, lane, 0, now, own, sources, set())
                run.setdefault("settled", []).append(sid)
                rebuilt = parse_time(self.state["health"].get("finished_at"))
                if sources[sid].get("providers") and (
                    rebuilt is None or now - rebuilt >= HEALTH_MID_RUN_INTERVAL
                ):
                    self.state["health"]["pending"] = True

    def settle_source(self, sid, run, lane, code, now, details, sources, deferred):
        """Judge one source of a run by its own steps and record the attempt's result."""
        tier = run.get("tier", lane)
        started = parse_time(run["started_at"])
        interrupted = code is None or code < 0 or code in (130, 143)
        request_versions = run.get("request_versions", {})
        memory = self.state["sources"].setdefault(sid, {})
        # A fallback lane can collect again while a long tier run is still
        # finishing its stages. The older run must not replace the newer attempt.
        if memory.get("lane") not in (None, lane) or (
            memory.get("last_attempt_at")
            and memory["last_attempt_at"] != run["started_at"]
        ):
            return
        if code == LOCK_BUSY:
            # Another run holds the tier: not an attempt; try again shortly.
            previous = run.get("previous_attempts", {}).get(sid, {})
            hold_until = iso(now + BUSY_RETRY)
            if previous.get("last_result") == "failed":
                self.state["sources"][sid] = {**previous, "hold_until": hold_until}
            else:
                memory.update(
                    attempts=max(memory.get("attempts", 1) - 1, 0),
                    last_result="busy",
                    hold_until=hold_until,
                )
            return
        source = sources.get(sid, {})
        jobs = source_status.source_jobs(source)
        required_stages = source.get("required_stages", ())
        collection_steps, steps = self.source_steps(source, tier)
        current = current_records(details, steps, sid, required_stages, started, code)
        records = list(current.values())
        failed = [
            record
            for record in records
            if record.get("status") in ("failed", "timeout")
        ]
        if (
            failed
            and jobs
            and not required_stages
            and all(job.startswith("energy:") for job in jobs)
        ):
            failed = own_energy_failures(jobs, failed)
        skipped = [record for record in records if record.get("status") == "skipped"]
        if failed:
            memory.update(
                last_result="failed", detail=failed[0].get("reason", "")[:300]
            )
        elif source_status.requires_ibkr(source) and planned_ibkr_skip(
            collection_steps, current
        ):
            # A child can reach preflight after the scheduler's window closed.
            # Restore the actual last attempt and leave manual requests queued.
            # Older runs did not persist the previous attempt separately.
            previous = run.get("previous_attempts", {}).get(sid)
            if previous:
                self.state["sources"][sid] = previous
            else:
                self.state["sources"].pop(sid, None)
            deferred.add(sid)
            return
        elif records and len(skipped) == len(records):
            # Nothing of this source ran (e.g. TWS/Gateway unreachable): not a success, keep the reason.
            memory.update(
                last_result="skipped", detail=skipped[0].get("reason", "")[:300]
            )
        elif required_stages and not all(
            current.get(stage, {}).get("status") == "ok" for stage in required_stages
        ):
            memory.update(
                last_result="failed", detail="Required stage did not complete"
            )
        elif (records and len(records) == len(steps)) or (
            code == 0
            and not required_stages
            and not any(job.startswith("fast:") for job in jobs)
        ):
            memory.update(last_result="ok", detail="")
        else:
            detail = (
                f"sync_{tier}.py exited {code} before completing all steps"
                if records
                else f"sync_{tier}.py exited {code}"
            )
            memory.update(last_result="failed", detail=detail)
        memory["finished_at"] = iso(now)
        if memory["last_result"] == "ok" and memory.get("cycle") == "interval":
            memory["attempts"] = 0
        if sid in request_versions:
            if interrupted and memory["last_result"] == "failed":
                memory["hold_until"] = iso(now + BUSY_RETRY)
            else:
                self.state.setdefault("served_requests", {})[sid] = request_versions[
                    sid
                ]

    def write_job_history(self):
        # The SQLite journal shares storage admission with collectors. Waiting here must never delay a tick.
        while True:
            args = self.history_queue.get()
            if args is None:
                self.history_drained.set()
                return
            record_job_history(*args)

    def refresh_report(self):
        """Refresh display-only freshness in a child so a database stall cannot delay collectors."""
        if self.dry_run or self.launcher != self._popen:
            return
        clock = time.monotonic()
        code = self.report_process.poll() if self.report_process is not None else None
        if self.report_process is not None and code is None:
            if clock - self.report_started > 480:
                print("Source status report timed out", flush=True)
                self.report_process.kill()
            return
        if (
            not self.report_dirty
            and code == 0
            and clock - self.report_started < REPORT_IDLE_SECONDS
        ):
            return
        try:
            self.report_process = subprocess.Popen(
                [
                    self.python,
                    "-m",
                    "backend.orchestration.source_status",
                    "--reconcile",
                ],
                cwd=CHECKOUT,
                stdin=subprocess.DEVNULL,
            )
            self.report_started = clock
            self.report_dirty = False
        except OSError as error:
            print(f"Could not start source status report: {error}", flush=True)

    def refresh_fundamentals(self):
        """Check at most one publication at a time so heavy DuckDB reads do not stampede heavy_slots=1."""
        if self.dry_run or self.launcher != self._popen:
            return
        clock = time.monotonic()
        busy = False
        for stage in FUNDAMENTALS_STAGES:
            active = self.fundamentals_processes.get(stage)
            if active is None:
                continue
            process, started = active
            if process.poll() is None:
                if clock - started > 120:
                    print(f"{stage} publication timed out", flush=True)
                    process.kill()
                busy = True
        if busy:
            return
        count = len(FUNDAMENTALS_STAGES)
        for offset in range(count):
            idx = (self.fundamentals_cursor + offset) % count
            stage = FUNDAMENTALS_STAGES[idx]
            active = self.fundamentals_processes.get(stage)
            if active is not None:
                process, started = active
                code = process.poll()
                if (
                    code == 0
                    and stage not in self.fundamentals_dirty
                    and clock - started < FUNDAMENTALS_IDLE_SECONDS
                ):
                    continue
            try:
                process = self._popen(
                    [
                        self.python,
                        "-m",
                        "backend.analytics.assessment.fundamentals_publish",
                        stage,
                    ],
                    self.log_dir / "fundamentals.log",
                    detached=False,
                )
                self.fundamentals_processes[stage] = (process, clock)
                self.fundamentals_dirty.discard(stage)
                self.fundamentals_cursor = (idx + 1) % count
            except OSError as error:
                print(f"Could not start {stage} publication: {error}", flush=True)
            return

    def refresh_health(self, now):
        """One provider health rebuild at a time, after runs deferred it (orchestration/health.py)."""
        health = self.state["health"]
        if health.get("pid"):
            process = self.health_process
            code = process.poll() if process is not None else None
            if (code is None and process is not None) or (
                process is None
                and adopted_alive(health, ["-m", "backend.orchestration.health"])
            ):
                return
            self.health_process = None
            health.update(pid=None, finished_at=iso(now), exit=code)
            self.report_dirty = True
            if code not in (0, None):
                health["pending"] = True
        if not health.get("pending") or self.dry_run:
            return
        try:
            self.health_process = self.launcher(
                [self.python, "-m", "backend.orchestration.health"],
                self.log_dir / "health.log",
            )
        except OSError as error:
            print(
                f"{iso(now)} could not rebuild the provider health report: {error}",
                flush=True,
            )
            return
        health.update(
            pending=False,
            pid=self.health_process.pid,
            started_at=iso(now),
            process_started_at=self.process_started(self.health_process),
        )

    def refresh_assessment(self, now, configs):
        """Start one assessment in its own lane when pending requests are due (analytics/assessment/work_queue.py).

        Runs this scheduler launches only request assessment; this is the one place that runs it for them, one at a
        time (lane lock + the shared stage lock against manual tier runs), and pending requests survive restarts."""
        priority = {
            sid for sid, config in configs.items() if config.get("assessment_priority")
        }
        pending = assessment_queue.read(self.root)
        self.state["assessment"] = assessment_queue.summary(pending, priority, now)
        lane = assessment_queue.LANE
        if lane in self.state["active"] or self.dry_run:
            return None
        due = assessment_queue.due_at(pending, priority, now)
        if due is None or due > now:
            return None
        command = [
            self.python,
            "-m",
            "scripts.sync_fast",
            f"--lane={lane}",
            f"--stage={assessment_queue.STEP}",
        ]
        log_path = self.log_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}_{lane}.log"
        summary = self.state["assessment"]
        print(
            f"{iso(now)} RUN {lane}: {summary['pending']} pending since {summary['pending_since']} "
            f"({', '.join(summary['sources']) or 'manual'})",
            flush=True,
        )
        try:
            process = self.launcher(command, log_path)
        except OSError as error:
            print(f"{iso(now)} could not start {lane}: {error}", flush=True)
            return None
        run = self.track_run(lane, "fast", process, command, log_path, now, [])
        run.update(pending=summary["pending"], pending_since=summary["pending_since"])
        return lane

    def refresh_maintenance(self, now):
        """Start maintenance/daily.py once per local day, after MAINTENANCE_AT."""
        state = self.state["maintenance"]
        if state.get("pid"):
            process = self.maintenance_process
            code = process.poll() if process is not None else None
            if (code is None and process is not None) or (
                process is None
                and adopted_alive(state, ["-m", "scripts.maintenance.daily"])
            ):
                return
            self.maintenance_process = None
            state.update(pid=None, finished_at=iso(now), exit=code)
            print(f"{iso(now)} maintenance finished (exit {code})", flush=True)
        local = now.astimezone()
        today = local.date().isoformat()
        if (
            not self.maintenance
            or self.dry_run
            or state.get("last_run_date") == today
            or local.time() < MAINTENANCE_AT
        ):
            return
        log_path = self.log_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}_maintenance.log"
        try:
            self.maintenance_process = self.launcher(
                [self.python, "-m", "scripts.maintenance.daily"], log_path
            )
        except OSError as error:
            print(f"{iso(now)} could not start maintenance: {error}", flush=True)
            return
        state.update(
            pid=self.maintenance_process.pid,
            started_at=iso(now),
            process_started_at=self.process_started(self.maintenance_process),
            last_run_date=today,
            exit=None,
            log=str(log_path.relative_to(self.root)),
        )
        print(
            f"{iso(now)} RUN maintenance (pid {self.maintenance_process.pid})",
            flush=True,
        )

    def refresh_backup(self, now):
        """Start the backups that are due (Settings > Storage & Recovery). Off unless the user scheduled them."""
        if self.dry_run or not self.maintenance:
            return
        if self.backup_process is not None:
            if self.backup_process.poll() is None:
                return
            print(
                f"{iso(now)} backup finished (exit {self.backup_process.returncode})",
                flush=True,
            )
            self.backup_process = None
        if time.monotonic() - self.backup_checked < BACKUP_CHECK_SECONDS:
            return
        self.backup_checked = time.monotonic()
        from backend.portability import jobs

        try:
            if not jobs.due(self.root, now):
                return
            log_path = self.log_dir / f"{now.strftime('%Y%m%dT%H%M%SZ')}_backup.log"
            self.backup_process = self.launcher(
                [self.python, "-m", "backend.portability", "scheduled"], log_path
            )
        except (OSError, ValueError) as error:
            print(f"{iso(now)} could not start the backup: {error}", flush=True)
            return
        print(f"{iso(now)} RUN backup (pid {self.backup_process.pid})", flush=True)

    # ------------------------------------------------------------------ loop
    def storage_ready(self, now):
        """False while ``data`` points at a drive that is not mounted (after a reboot it can take minutes).

        Launching then would fail every due source and spend its retries on a local fault."""
        data = self.root / "data"
        missing = os.readlink(data) if data.is_symlink() and not data.exists() else None
        if missing != self.state.get("storage_unavailable"):
            print(
                f"{iso(now)} "
                + (
                    f"Data storage unavailable: {missing}; collection paused"
                    if missing
                    else "Data storage available; collection resumed"
                ),
                flush=True,
            )
            self.state["storage_unavailable"] = missing
        return missing is None

    def tick(self):
        now = self.clock()
        completed = self.reap(now)
        self.settle_finished_sources(now)
        if held(self.root):
            # A restored installation collects nothing until its storage was validated.
            self.save(now)
            return
        if not self.storage_ready(now):
            self.save(now)
            return
        self.refresh_health(now)
        self.refresh_backup(now)
        pause_file = self.root / "state" / "scheduler_paused_sources.txt"
        try:
            paused = set(pause_file.read_text().split())
        except FileNotFoundError:
            paused = set()
        if sorted(paused) != self.state.get("paused_sources"):
            self.report_dirty = True
        self.state["paused_sources"] = sorted(paused)
        if "maintenance" not in paused:
            self.refresh_maintenance(now)
        requests = self.pending_requests()
        served = self.state["served_requests"]
        active_before = set(self.state["active"])
        report = source_status.build(
            self.root, now, self.state, include_freshness=False
        )
        settings_error = report["scheduler"]["provider_settings_error"]
        if settings_error != self.state.get("provider_settings_error"):
            self.state["provider_settings_error"] = settings_error
            self.report_dirty = True
            print(
                f"{iso(now)} {settings_error or 'Provider settings restored'}",
                flush=True,
            )
        self.ticks += 1
        if self.ticks % MONITOR_EVERY_TICKS == 1:
            self.log_schedule(report)
            self.start_monitor(coverage=self.ticks % COVERAGE_EVERY_TICKS == 1)
        configs = {
            source["id"]: source for source in source_status.load_sources(self.root)
        }
        decisions = {source["id"]: source["schedule"] for source in report["sources"]}
        planned_offline = {
            sid
            for sid, decision in decisions.items()
            if decision["state"] == "planned_offline"
        }
        if planned_offline != self.planned_offline:
            self.report_dirty = True
            self.planned_offline = planned_offline
        due, forced, tiers = self.select_due(
            report, configs, requests, planned_offline | paused, now
        )
        for lane, sources in due.items():
            self.launch(
                tiers[lane], sources, decisions, now, forced.get(lane), lane=lane
            )
            if lane in self.state["active"]:
                self.save(self.clock())
        try:
            self.refresh_assessment(now, configs)
        except (
            Exception
        ) as error:  # never stop the source runs above; pending requests stay on disk
            print(
                f"{iso(now)} assessment queue error {type(error).__name__}: {error}",
                flush=True,
            )
        # Discard requests that cannot be scheduled.
        self.save(self.clock())
        for sid, version in requests.items():
            if (
                (not self.dry_run and served.get(sid) == version)
                or sid not in configs
                or configs[sid].get("frozen")
                or configs[sid].get("manual_entry")
                or (not settings_error and decisions[sid]["state"] == "disabled")
            ):
                self.remove_request(sid, version)
        self.report_request_queue_errors()
        if completed or due or set(self.state["active"]) != active_before:
            self.report_dirty = True
        if completed:
            self.fundamentals_dirty.update(FUNDAMENTALS_STAGES)
        self.refresh_report()
        self.refresh_fundamentals()
        if not self.dry_run and self.launcher != self._popen:
            # Test launchers do not start a report worker.
            from backend.recovery.track import reconcile_sources

            reconcile_sources(self.root, report, now)
        return due

    def select_due(self, report, configs, requests, held_back, now):
        """What to launch now: {lane: source configs}, {lane: requested versions} and {lane: tier}."""
        served = self.state["served_requests"]
        due, forced, tiers = {}, {}, {}
        for item in report["sources"]:
            sid, decision = item["id"], item["schedule"]
            if (
                item["frozen"]
                or item.get("collection_disabled")
                or item.get("manual_entry")
                or sid in held_back
            ):
                continue
            config = configs[sid]
            fallback = config.get("busy_lane")
            previous = self.state["sources"].get(sid) or {}
            lane, config = self.lane_for(item, config, previous, now)
            requested = sid in requests and requests[sid] != served.get(sid)
            if requested and (hold := parse_time(previous.get("hold_until"))):
                requested = now >= hold
            ready = (
                decision["state"] in RUNNABLE
                and decision["next_attempt_at"]
                and parse_time(decision["next_attempt_at"]) <= now
            )
            if ready and decision.get("refresh_observation"):
                self.report_dirty = True
                # A successful run may already have the new observation. Give
                # reconciliation a bounded chance to verify it before retrying.
                deadline = (
                    parse_time(decision["next_attempt_at"]) + OBSERVATION_RETRY_GRACE
                )
                if next_release := parse_time(decision["next_release"]):
                    deadline = min(deadline, next_release)
                ready = now >= deadline
            memory = self.state["sources"].get(sid)
            # If the primary tier finished first, don't launch the same source
            # back in that tier while its fallback is still collecting.
            if fallback and sid in self.state["active"].get(fallback, {}).get(
                "sources", ()
            ):
                lane = fallback
            if lane in self.state["active"]:
                if requested or ready:
                    self.record_blocked(sid, lane, decision["cycle"], now)
                continue
            if (
                memory is not None
                and memory.get("blocked_by")
                and not (requested or ready)
            ):
                memory.update(blocked_by=None, blocked_since=None, blocked_cycle=None)
            if requested or ready:
                due.setdefault(lane, []).append(config)
                tiers[lane] = item["tier"]
                if requested:
                    forced.setdefault(lane, {})[sid] = requests[sid]
        return due, forced, tiers

    def lane_for(self, item, config, previous, now):
        """The lane and config this source runs with: its own, or its ``busy_lane`` while its own is occupied."""
        lane = config.get("lane") or item["tier"]
        fallback = config.get("busy_lane")
        if (
            lane not in self.state["active"]
            or not fallback
            or fallback in self.state["active"]
            or LANES.get(fallback) != item["tier"]
            or fallback in LANE_STAGES
        ):
            return lane, config
        # Not before its own attempt in the busy run is due again (next interval or aligned slot, at least half an
        # interval later): the job's --if-due would answer not_due and the wasted attempt would cost a slot.
        recent = (
            previous.get("last_result") == "running"
            and config["schedule"].get("kind") == "interval"
            and parse_time(previous.get("last_attempt_at"))
            and now
            < max(
                schedule_rules.interval_next(
                    config["schedule"], parse_time(previous["last_attempt_at"])
                ),
                parse_time(previous["last_attempt_at"])
                + timedelta(hours=config["schedule"]["hours"]) / 2,
            )
        )
        if recent:
            return lane, config
        if fallback != "releases":
            # Live capture whose tier is busy: only its IBKR jobs, in the lane (lane_tier refuses stages).
            return fallback, {**config, "stages": [], "catalog": []}
        if release := self.release_beside(lane, config):
            return fallback, release
        return lane, config

    def record_blocked(self, sid, lane, cycle, now):
        """Scheduler congestion: due, but its lane is still running an earlier run (once per cycle)."""
        memory = self.state["sources"].get(sid)
        if memory is None or memory.get("blocked_cycle") == cycle:
            return
        run = self.state["active"][lane]
        memory.update(
            blocked_by=f"{lane} lane busy: {', '.join(run.get('sources', []))} "
            f"running since {run.get('started_at')}",
            blocked_since=iso(now),
            blocked_cycle=cycle,
        )

    def report_request_queue_errors(self):
        previous = self.state.get("request_queue_errors", {})
        if self.request_queue_errors == previous:
            return
        errors = {
            path: error
            for path, error in self.request_queue_errors.items()
            if previous.get(path) != error
        }
        if errors:
            obs.event(
                "scheduler.request_queue.failed",
                stream="system",
                level="warning",
                errors=errors,
            )
        self.state["request_queue_errors"] = self.request_queue_errors.copy()
        self.report_dirty = True
        self.save(self.clock())

    def save(self, now, stopped=False):
        if (
            not stopped
            and self.last_saved_at is not None
            and timedelta(0) <= now - self.last_saved_at < IDLE_SAVE_INTERVAL
            and self.state == self.last_saved_state
        ):
            return
        self.state.update(
            pid=os.getpid(),
            dry_run=self.dry_run,
            heartbeat_at=None if stopped else iso(now),
            stopped_at=iso(now) if stopped else None,
        )
        self.state.setdefault("started_at", iso(now))
        if (
            not self.dry_run
        ):  # a dry run must not delay real runs with attempts it never made
            write_json(self.root / source_status.SCHEDULER_STATE, self.state)
        if self.dry_run or self.launcher != self._popen:
            source_status.write(self.root, now, self.state)
        self.last_saved_state = deepcopy(self.state)
        self.last_saved_at = now

    def log_schedule(self, report):
        """One structured event with every source's last success, failures and next scheduled attempt."""
        try:
            sources = {}
            for item in report["sources"]:
                decision = item.get("schedule") or {}
                memory = item.get("scheduler") or {}
                failure = item.get("last_failure") or {}
                sources[item["id"]] = {
                    k: v
                    for k, v in dict(
                        tier=item.get("tier"),
                        state=decision.get("state"),
                        health=item.get("health"),
                        frozen=item.get("frozen") or None,
                        running=item.get("running") or None,
                        last_success_at=item.get("last_success"),
                        last_attempt_at=memory.get("last_attempt_at"),
                        last_result=memory.get("last_result"),
                        next_attempt_at=decision.get("next_attempt_at"),
                        latest_observation=item.get("latest_observation"),
                        last_failure=failure.get("reason")
                        if isinstance(failure, dict)
                        else None,
                        blocked_by=memory.get("blocked_by"),
                    ).items()
                    if v is not None
                }
            obs.event(
                "scheduler.schedule",
                stream="system",
                active=sorted(self.state.get("active", {})),
                sources=sources,
            )
        except Exception as error:
            obs.error("scheduler.schedule.failed", error)

    def start_monitor(self, coverage=False):
        """System sample in a child process (storage/monitor.py); never two at once, never blocks the tick."""
        if (
            self.dry_run or self.launcher != self._popen
        ):  # tests inject a launcher: no real child processes
            return
        if self.monitor_process is not None and self.monitor_process.poll() is None:
            return
        try:
            command = [self.python, "-m", "backend.storage", "monitor"] + (
                ["--coverage"] if coverage else []
            )
            self.monitor_process = subprocess.Popen(
                command,
                cwd=CHECKOUT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={**os.environ, "SR_STEP": "monitor"},
            )
        except Exception as error:
            obs.error("scheduler.monitor.failed", error)

    def prune_logs(self):
        protected = {
            run.get("log")
            for run in (*self.state["active"].values(), self.state["maintenance"])
        }
        try:
            logs = sorted(
                path
                for path in self.log_dir.glob("*.log")
                if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_.+\.log", path.name)
            )
            for path in logs[:-LOG_FILES_KEPT]:
                if str(path.relative_to(self.root)) not in protected:
                    path.unlink(missing_ok=True)
        except OSError as error:
            print(f"Could not prune scheduler logs: {error}", flush=True)

    def drain_history(self):
        if self.history_queue is None:
            return
        deadline = time.monotonic() + HISTORY_DRAIN_SECONDS
        try:
            self.history_queue.put(None, timeout=HISTORY_DRAIN_SECONDS)
        except Full:
            pass
        if not self.history_drained.wait(max(0, deadline - time.monotonic())):
            print(
                "Job history drain timed out; completed runs are in scheduler.json",
                flush=True,
            )

    def stop_auxiliary_workers(self):
        # Collection, health and maintenance children have persisted ownership.
        # These workers are transient and would otherwise overlap the replacement.
        workers = [
            process
            for process in (
                self.monitor_process,
                self.report_process,
                *(process for process, _ in self.fundamentals_processes.values()),
            )
            if process is not None and process.poll() is None
        ]
        for process in workers:
            process.terminate()
        deadline = time.monotonic() + 2
        for process in workers:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def run_forever(self, interval=TICK_SECONDS):
        stop = False

        def request_stop(*_):
            nonlocal stop
            stop = True

        previous = {
            signum: signal.signal(signum, request_stop)
            for signum in (signal.SIGTERM, signal.SIGINT)
        }
        self.state["started_at"] = iso(self.clock())
        print(
            f"Scheduler started (pid {os.getpid()}, tick {interval}s)"
            + (" [dry run]" if self.dry_run else ""),
            flush=True,
        )
        ticks = 0
        try:
            while not stop:
                try:
                    self.tick()
                except Exception as error:  # noqa: BLE001 - keep scheduling after a failed tick
                    print(
                        f"{iso(self.clock())} TICK ERROR {type(error).__name__}: {error}",
                        flush=True,
                    )
                ticks += 1
                if not stop and ticks % 120 == 1 and not self.dry_run:
                    self.prune_logs()
                    try:
                        obs.prune()
                    except OSError as error:
                        print(f"Could not prune structured logs: {error}", flush=True)
                # Recompute after each sleep to avoid compounding delays under load.
                deadline = time.monotonic() + interval
                while not stop:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.5, remaining))
        finally:
            try:
                self.save(self.clock(), stopped=True)
            finally:
                try:
                    self.stop_auxiliary_workers()
                    self.drain_history()
                finally:
                    for signum, handler in previous.items():
                        signal.signal(signum, handler)
        print(
            "Scheduler stopped; running syncs continue and are adopted by the next scheduler.",
            flush=True,
        )


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    parser.add_argument(
        "--dry-run", action="store_true", help="log what would run without running it"
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=TICK_SECONDS,
        help="seconds between ticks (default 30)",
    )
    args = parser.parse_args(argv)
    lock_path = ROOT / "state" / "scheduler.lock"
    with try_lock(lock_path, blocking=False) as acquired:
        if not acquired:
            print("Another scheduler is running (state/scheduler.lock); exiting.")
            return LOCK_BUSY
        scheduler = Scheduler(dry_run=args.dry_run)
        if args.once:
            scheduler.tick()
            scheduler.drain_history()
            return 0
        scheduler.run_forever(args.interval)
    return 0
