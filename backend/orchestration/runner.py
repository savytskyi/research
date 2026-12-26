"""Run one synchronization tier: timed steps, isolated failures, merged status.

Each step is an existing script run as a subprocess (as sync_all.py always did),
so a crash, hang or timeout in one collector cannot stop unrelated collectors.
Per step the runner records start/end time, duration, status, rows written
(from the collector run log, table run_log in system.sqlite, which collectors append to) and a failure reason taken
from the step's own output. state/sync_status.json keeps its historical shape;
the results of other tiers are retained so the dashboard reflects the latest
outcome of every step, whichever tier ran it.
"""

import itertools
import json
import os
import re
import signal
import sys
import threading
import time
from datetime import datetime, timezone

from backend.analytics.assessment import work_queue as assessment_queue
from backend.collectors.monitoring import registry as fast_registry
from backend.common import obs
from backend.common.common import utc_now
from backend.common.file_lock import LOCK_BUSY
from backend.common.heavy_slot import HEAVY_QUEUE_ENV, TURN_ENV, YIELDED
from backend.common.job_module import job_command
from backend.common.paths import CHECKOUT, ROOT
from backend.common.process_group import (
    JobInterrupted,
    exit_on_term,
    subprocess_run_is_mocked,
)
from backend.common.redaction import redact_sensitive_text as redact
from backend.markets.energy import sync_report
from backend.markets.energy.registry import SOURCE_PIPELINES as ENERGY_PIPELINES
from backend.markets.energy.registry import pipeline_timeout_seconds
from backend.markets.options.availability import CLOSED, availability_status
from backend.orchestration import step_execution
from backend.orchestration.ibkr_preflight import (
    ibkr_reachable,
    record_snapshot_skip,
)
from backend.orchestration.isolation import ensure_run_isolated as check_run_isolated
from backend.orchestration.run_locks import (
    BACKGROUND_SCRIPTS,
    MemoryHeavySlotTimeout,
    flock,
    flock_all,
    lock_dir,
    memory_heavy_slot,
    slot_queue,
    stage_lock,
)
from backend.orchestration.run_report import (
    print_normalization,
    print_summary,
    rows_text,
)
from backend.orchestration.step_execution import (
    StepRecord,
    children_max_rss_mb,
    execute,
    human,
    step_outcome,
)
from backend.orchestration.tiers import (
    CAVEATS,
    CURRENT_SNAPSHOT,
    ENERGY,
    EXCLUDE_SLOW,
    FROZEN,
    LANES,
    MODEL_STEPS,
    SLOW_ENERGY_SCOPE,
    STAGES,
    TIERS,
    VALIDATION_INPUTS_PENDING,
    VALIDATION_NON_MODEL_FAILURE,
    VALIDATION_STEP,
    Step,
    Tier,
    focus,
    focus_jobs,
    focused_options,
    job_name,
    lane_tier,
    options_job,
    sources_for_run,
    PETROLEUM_PREPARE,
    TRADE_MIRROR,
)

from .run_status import (
    publish_provider_health,
    record_step,
    write_finished,
    write_progress,
    write_started,
)
from .step_run_log import (
    RunLogCursor,
)

PY = sys.executable
OBS_BOOT = (
    CHECKOUT / "backend/common/obs_boot"
)  # sitecustomize: HTTP request instrumentation in every step process


# assessment/prepare.py in runs the scheduler launches becomes a pending request (analytics/assessment/work_queue.py); the
# scheduler runs it in its own lane when due, so no tier waits 17-45 minutes for it (docs/collectors.md "Assessment lane").
ASSESSMENT_STEP = assessment_queue.STEP


CATALOG_WRITING_SCRIPTS = frozenset(
    {
        "eia/gas_weekly.py",
        "macro_market/sync_publisher_vintages.py",
    }
)


def tier_writes_energy_catalog(tier):
    """True when this tier run can write rows to the energy catalog's sync_runs table."""
    return (
        ENERGY in tier.stages
        or bool(tier.energy_sources)
        or any(step.script in CATALOG_WRITING_SCRIPTS for step in tier.collection)
    )


def energy_outcomes(sources, since):
    """Each source's own result: energy/sync.py exits 1 when any one of its sources fails.

    Read here, not by the scheduler: opening the catalog can take minutes while it replays its log."""
    from backend.orchestration.source_status import (
        energy_source_outcome,
        load_sources,
        published_outcome,
    )

    found = {name: energy_source_outcome(ROOT, name, since) for name in sources}
    for source in load_sources(ROOT):
        if "energy/sync.py" in source.get("required_stages", ()):
            found[source["id"]] = published_outcome(ROOT, source, since)
    return {name: list(outcome) for name, outcome in found.items() if outcome}


class TierRun:
    def __init__(
        self, tier: Tier, *, include_frozen=False, skip_options=False, extra_args=None
    ):
        self.tier = tier
        self.include_frozen = include_frozen
        self.skip_options = skip_options
        self.extra_args = extra_args or {}  # script -> extra CLI args (backfill flags)
        self.records: dict[str, StepRecord] = {}
        self.providers = {}
        self.reporting_warnings = []
        self.skipped_model_steps = []
        self.model_built = False
        self.started_at = None
        self.previous = {}
        self.plan: list[str] = []
        self.current = None  # (key, started_at, timeout) of the step running now
        self.run_id = (
            os.environ.get("SR_RUN_ID")
            or f"{tier.run_name}-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{os.getpid()}"
        )

    # ------------------------------------------------------------------ steps
    def run(
        self,
        step: Step,
        timeout=None,
        args=(),
        env=None,
        kind="collector",
        pending_codes=(),
        outcomes=None,
    ):
        # Run-specific args (backfill flags, failed-step lists) are not part of the key.
        key = step.key
        timeout = timeout or step.timeout
        started, clock = utc_now(), time.monotonic()
        banner = "#" * 90 if kind == "collector" else "-" * 90
        print(
            f"\n{banner}\nRUN {key}   [{self.tier.name}] start {started}  timeout {human(timeout)}\n{banner}",
            flush=True,
        )
        self.current = (key, started, timeout)
        write_progress(self)
        cursor = RunLogCursor(ROOT, self.run_id, key)
        command = job_command(PY, step.script, *step.args, *args)
        obs.event(
            "sync.step.start",
            run_id=self.run_id,
            tier=self.tier.name,
            step=key,
            kind_of_step=kind,
            timeout_s=timeout,
        )
        child_env = {
            **os.environ,
            "PYTHONUNBUFFERED": "1",
            "SR_RUN_ID": self.run_id,
            "SR_TIER": self.tier.name,
            "SR_STEP": key,
            **(env or {}),
        }
        child_env["PYTHONPATH"] = os.pathsep.join(
            p
            for p in (str(OBS_BOOT), str(CHECKOUT), os.environ.get("PYTHONPATH", ""))
            if p
        )
        from backend.orchestration.source_status import disabled_collection_jobs

        disabled = kind != "stage" and key in disabled_collection_jobs(ROOT)
        interruption = None
        try:
            if disabled:
                code, timed_out, tail = 21, False, []
            else:
                code, timed_out, tail = self.execute_step(
                    step, command, timeout, child_env
                )
        except MemoryHeavySlotTimeout as error:
            code, timed_out, tail = 1, False, [str(error)]
        except (JobInterrupted, KeyboardInterrupt) as error:
            interruption = error
            code = error.code if isinstance(error, JobInterrupted) else 130
            timed_out, tail = False, []
        status, reason = step_outcome(
            code,
            timed_out,
            tail,
            timeout,
            step.script,
            kind,
            pending_codes,
            disabled=disabled,
            interrupted=interruption is not None,
        )
        record = StepRecord(
            key,
            self.tier.name,
            status,
            started,
            utc_now(),
            round(time.monotonic() - clock, 1),
            code,
            cursor.collect() if interruption is None else None,
            reason,
        )
        record.pid = os.getpid()
        if outcomes and status in ("failed", "timeout") and interruption is None:
            record.outcomes = outcomes(started)
        self.records[key] = record
        self.current = None
        write_progress(self)
        record_step(self, key)
        fields = dict(
            run_id=self.run_id,
            tier=self.tier.name,
            step=key,
            kind_of_step=kind,
            status=status,
            exit_code=code,
            duration_s=record.duration_seconds,
            rows=record.rows,
            reason=reason or None,
            children_max_rss_mb=children_max_rss_mb(),
        )
        if status in ("failed", "timeout"):
            obs.event(
                "sync.step.end",
                level="error",
                output_tail=redact("".join(tail[-40:])),
                **fields,
            )
        else:
            obs.event(
                "sync.step.end",
                level="warning" if status == "skipped" else "info",
                **fields,
            )
        print(
            f"END {key}   {status.upper()} in {human(record.duration_seconds)}{rows_text(record.rows)}"
            + (f"   {reason}" if reason else ""),
            flush=True,
        )
        if interruption is not None:
            raise interruption
        return code

    def execute_step(self, step, command, timeout, env):
        """Run the step in its memory slot. A background step that yields resumes in a later turn. It yields only after
        saving progress, so ``timeout`` limits one turn: it stops a hung step, not one that often made way."""
        env = {
            **env,
            HEAVY_QUEUE_ENV: os.pathsep.join(str(slot_queue(n)) for n in range(2)),
        }
        for turn in itertools.count(1):
            env[TURN_ENV] = str(turn)
            with memory_heavy_slot(step.key, step.script, self.run_id, self.tier.name):
                code, timed_out, tail = execute(command, timeout, env)
            if code != YIELDED or step.key not in BACKGROUND_SCRIPTS:
                return code, timed_out, tail
            print(f"YIELD {step.key}: a collector needs the memory slot", flush=True)

    def guard(self, phase):
        try:
            phase()
        except (
            Exception
        ) as exc:  # orchestration bug or unreadable state, not a collector failure
            key = "orchestration:" + getattr(phase, "__name__", "phase")
            self.records[key] = StepRecord(
                key,
                self.tier.name,
                "failed",
                exit=1,
                reason=redact(f"{type(exc).__name__}: {exc}")[:400],
            )
            print(
                f"ORCHESTRATION ERROR in {key}: {self.records[key].reason}", flush=True
            )

    def skip(self, key, reason):
        self.records[key] = StepRecord(key, self.tier.name, "skipped", reason=reason)
        write_progress(self)
        print(f"SKIP {key}: {reason}", flush=True)

    def failures(self):
        return [
            (key, r.exit if r.exit is not None else 1)
            for key, r in self.records.items()
            if r.status in ("failed", "timeout")
        ]

    def carried_failures(self, previous=None):
        """Failures from earlier runs (any tier) of steps this run did not attempt.

        Tiers overlap: pass the status read at finish time, and drop a step whose latest
        recorded exit is 0, so a run that started before another tier's success cannot
        resurrect the stale failure."""
        previous = self.previous if previous is None else previous
        return [
            (item["step"], item["exit"])
            for item in previous.get("failed", [])
            if item["step"] not in self.records
            and job_name(item["step"]) not in FROZEN
            and item["step"] in known_steps()
            and previous.get("steps", {}).get(item["step"]) != 0
        ]

    # ------------------------------------------------------------------ stages
    def run_options(self):
        if not self.tier.options:
            return
        if self.skip_options:
            for step in self.tier.options:
                self.skip(step.key, "--skip-options")
            return
        reachable, detail = ibkr_reachable(ROOT)
        if not reachable and detail.startswith("IBKR TWS/Gateway not reachable"):
            record_snapshot_skip(ROOT, self.tier.options, detail)
        for step in self.tier.options:
            if not reachable:
                self.skip(step.key, detail)
                continue
            if availability_status(ROOT).get("expected_offline"):
                self.skip(step.key, CLOSED)
                continue
            code = self.run(step)
            if (
                code
                and options_job(step) == "snapshot"
                and self.records[step.key].status == "timeout"
            ):
                from backend.markets.options.sync_notifications import notify_failure

                notify_failure(ROOT, self.records[step.key].reason, trigger="scheduled")

    def run_collection(self):
        for step in self.tier.collection:
            if not self.include_frozen and step.script in FROZEN:
                self.skip(step.key, "frozen: " + FROZEN[step.script])
                continue
            if step.script == "crypto/sync_history.py" and not self.tier.focused:
                self.skip(
                    step.key,
                    "publisher history runs in the separate crypto_history lane",
                )
                continue
            # A manual source run and the tier's own run never collect the same source together.
            with stage_lock(step):
                self.run(step, args=self.extra_args.get(step.script, ()))

    def run_model(self):
        if not self.tier.model:
            return
        # Model inputs that failed in this run or are still failing from another
        # tier's run: the model is rebuilt from their last good files and says so.
        collection = {
            step.script
            for tier in TIERS.values()
            for step in tier.collection
            if step.model_input
        }
        failed_inputs = [
            key
            for key, _ in self.failures() + self.carried_failures()
            if key in collection
        ]
        with flock("sync_model", lease=True):
            validation_code = self.run(
                VALIDATION_STEP,
                kind="stage",
                pending_codes=(VALIDATION_INPUTS_PENDING,),
            )
            model_env = {
                "SR_SYNC_FAILED_STEPS": json.dumps(failed_inputs),
                "SR_SYNC_STARTED_AT": self.started_at,
            }
            if validation_code not in (0, VALIDATION_NON_MODEL_FAILURE):
                self.skipped_model_steps = [step.key for step in self.tier.model_steps]
            else:
                for index, step in enumerate(self.tier.model_steps):
                    if self.run(step, env=model_env, kind="stage") != 0:
                        self.skipped_model_steps = [
                            s.key for s in self.tier.model_steps[index + 1 :]
                        ]
                        break
        reason = (
            "pending: model inputs not collected yet"
            if validation_code == VALIDATION_INPUTS_PENDING
            else "an upstream validation/model requirement failed"
        )
        for key in self.skipped_model_steps:
            self.skip(key, reason)
        self.model_built = not self.skipped_model_steps and all(
            self.records.get(step.key) and self.records[step.key].status == "ok"
            for step in self.tier.model_steps
        )

    def run_fast_sources(self):
        names = (
            [s.source for s in fast_registry.SOURCE_PIPELINES]
            if self.tier.complete
            else self.tier.fast_sources
        )
        wanted = [name for name in names if self.include_frozen or name not in FROZEN]
        for name in names:
            if name not in wanted:
                self.skip(f"fast:{name}", "frozen: " + FROZEN[name])
        if not wanted:
            return

        by_source = {source.source: source for source in fast_registry.SOURCE_PIPELINES}
        collection_steps = {source.collect for source in by_source.values()}

        def run_fast(script, timeout):
            kind = "fast_collect" if script in collection_steps else "stage"
            return self.run(Step(script, timeout), kind=kind)

        fast_registry.run_fast_pipeline(
            run_fast, provider_results=self.providers, root=ROOT, sources=set(wanted)
        )
        for name, outcome in self.providers.items():
            # Preflight refusals (opt-in, permissions) never reached run_step.
            collect = by_source[name].collect if name in by_source else f"fast:{name}"
            if collect not in self.records:
                status = "failed" if outcome["state"] == "failed" else "skipped"
                self.records[collect] = StepRecord(
                    collect,
                    self.tier.name,
                    status,
                    exit=1 if status == "failed" else None,
                    reason=f"{outcome['state'].replace('_', ' ')}: {outcome['reason']}",
                )

    def energy_scope(self):
        scope = self.tier.energy_scope
        if scope is None:
            return None
        if scope == EXCLUDE_SLOW:
            try:
                from backend.markets.energy.adapters import datasets

                return sorted(
                    {d.source for d in datasets(ROOT)} - set(SLOW_ENERGY_SCOPE)
                )
            except Exception as exc:
                self.reporting_warnings.append(
                    "Energy scope unavailable, normalizing every source: " + redact(exc)
                )
                print(self.reporting_warnings[-1])
                return None
        return list(scope)

    def run_energy(self):
        args = [
            arg
            for key, _ in self.failures() + self.carried_failures()
            for arg in ("--failed-step", key)
        ]
        args += ["--sync-started-at", self.started_at]
        candidates = (
            [pipeline.source for pipeline in ENERGY_PIPELINES]
            if self.tier.complete
            else self.tier.energy_sources
        )
        frozen = {source for source in candidates if f"energy:{source}" in FROZEN}
        selected = [
            source
            for source in candidates
            if self.include_frozen or source not in frozen
        ]
        collect = (
            None
            if self.tier.complete and len(selected) == len(candidates)
            else set(selected)
        )
        if collect is not None:
            args += [arg for source in selected for arg in ("--collect-source", source)]
            if not collect:
                args.append("--no-collect")
        scope = self.energy_scope()
        if self.tier.focused:
            # Never fall back to collecting or normalizing everything for a few sources.
            scope = scope or list(self.tier.energy_sources)
            if not scope:
                self.skip(
                    ENERGY, "focused run: no energy source to collect or normalize"
                )
                return
        if scope is not None:
            args += [arg for source in scope for arg in ("--scope-source", source)]
        self.run(
            STAGES[ENERGY],
            timeout=pipeline_timeout_seconds(collect),
            args=args,
            kind="stage",
            outcomes=lambda since: energy_outcomes(selected, since),
        )

    def run_stages(self):
        for name in self.tier.stages:
            if name == ENERGY:
                self.run_energy()
                continue
            step = STAGES[name]
            if name == CURRENT_SNAPSHOT:
                with flock("sync_model", lease=True):
                    failures = [
                        key for key, _ in self.failures() + self.carried_failures()
                    ]
                    self.run(
                        step,
                        kind="stage",
                        env={"SR_SYNC_FAILED_STEPS": json.dumps(failures)},
                    )
                continue
            if name in FROZEN and not self.include_frozen:
                self.skip(step.key, "frozen: " + FROZEN[name])
                continue
            if name == ASSESSMENT_STEP:
                self.run_assessment(step)
                continue
            if name == TRADE_MIRROR:
                petroleum = self.records.get(PETROLEUM_PREPARE)
                if petroleum and petroleum.status != "ok":
                    self.skip(step.key, "petroleum index preparation did not complete")
                    continue
            # Tiers may overlap in time; serialize each shared offline stage.
            with stage_lock(step):
                if name == "equities/options_scheduled.py" and availability_status(
                    ROOT
                ).get("expected_offline"):
                    self.skip(step.key, CLOSED)
                    continue
                self.run(step, kind="stage")

    def run_assessment(self, step):
        if (
            os.environ.get(assessment_queue.DEFER_ENV) == "1"
            and self.tier.lane != assessment_queue.LANE
        ):
            # Requested after this run's collectors and earlier stages committed their data (assessment is the last
            # stage of every tier), so the assessment that clears this request has read them.
            state = assessment_queue.request(
                ROOT,
                sources=sources_for_run(ROOT, self.tier),
                run=self.tier.run_name,
            )
            since = min(r["at"] for r in state["requests"])
            self.skip(
                step.key,
                f"queued for the assessment lane ({len(state['requests'])} pending since {since[:19]}Z)",
            )
            return
        with stage_lock(step):
            started = assessment_queue.started(ROOT, run=self.tier.run_name)
            status = "failed"
            try:
                # This lane already holds a heavy-stage slot. Read more histories per lease
                # to amortize the repeated catalog lookups on multi-reporter trade history.
                batch = os.environ.get("SR_ENERGY_HISTORY_BATCH", "1000")
                self.run(step, kind="stage", env={"SR_ENERGY_HISTORY_BATCH": batch})
                status = self.records[step.key].status
            finally:
                # Only a successful run clears requests, and only those made before it started.
                assessment_queue.finished(ROOT, started, status)

    # ------------------------------------------------------------------ progress
    def planned_steps(self):
        """Step keys this run expects to attempt, in run order (preflight refusals may drop some)."""
        tier = self.tier
        plan = [step.key for step in (*tier.options, *tier.collection)]
        if tier.model:
            plan += [VALIDATION_STEP.key, *(step.key for step in tier.model_steps)]
        names = (
            [s.source for s in fast_registry.SOURCE_PIPELINES]
            if tier.complete
            else tier.fast_sources
        )
        by_source = {source.source: source for source in fast_registry.SOURCE_PIPELINES}
        for name in names:
            if name in by_source and (self.include_frozen or name not in FROZEN):
                plan += [by_source[name].collect, by_source[name].validate]
        plan += [step for step, _ in fast_registry.SOURCE_CHECKS] + list(
            fast_registry.DERIVED_STEPS
        )
        plan += [STAGES[name].key for name in tier.stages]
        return list(dict.fromkeys(plan))


def known_steps():
    """Every step key some tier can run; stale status entries outside it are dropped."""
    keys = {
        step.key
        for tier in TIERS.values()
        for step in (*tier.collection, *tier.options)
    }
    keys |= {
        step.key
        for tier in TIERS.values()
        for step in focused_options(tier, {"options"}, ())
    }
    keys |= {
        VALIDATION_STEP.key,
        *(step.key for step in MODEL_STEPS),
        *(step.key for step in STAGES.values()),
    }
    keys |= {
        script
        for source in fast_registry.SOURCE_PIPELINES
        for script in (source.collect, source.validate)
    }
    return keys


def ensure_run_isolated(tier, *, skip_options=False, browser=False):
    check_run_isolated(
        tier,
        root=ROOT,
        execute=execute,
        run_job_process=step_execution.run_job_process,
        subprocess_run_mocked=subprocess_run_is_mocked(),
        ibkr_reachable=ibkr_reachable,
        record_snapshot_skip=record_snapshot_skip,
        skip_options=skip_options,
        browser=browser,
    )


def run_tier(
    tier: Tier, *, include_frozen=False, skip_options=False, extra_args=None
) -> int:
    """Run a tier and return its process exit code (0 ok, 1 failures, 75 already running)."""
    ensure_run_isolated(
        tier, skip_options=skip_options
    )  # under a test: before any lock, status write or job
    run = TierRun(
        tier,
        include_frozen=include_frozen,
        skip_options=skip_options,
        extra_args=extra_args,
    )
    with flock_all(
        ["sync_" + name for name in (tier.locks or (tier.run_name,))]
    ) as acquired:
        if not acquired:
            print(
                f"Another synchronization holding the {tier.run_name} tier is running "
                f"(locks in {lock_dir()}); exiting without changes."
            )
            return LOCK_BUSY
        clock = time.monotonic()
        run.started_at = utc_now()
        try:
            write_started(run)
            obs.event(
                "sync.run.start",
                run_id=run.run_id,
                tier=tier.name,
                description=tier.description,
            )
            before = None
            if tier_writes_energy_catalog(tier):
                try:
                    before = sync_report.watermark(ROOT)
                except Exception as exc:  # catalog unreadable (any engine error): report, never fail the run
                    before = None  # No valid watermark: do not misreport lifetime totals as this run's delta.
                    run.reporting_warnings.append(
                        "Observation counts unavailable: " + redact(exc)
                    )
                    print(run.reporting_warnings[-1])
            print(f"SYNC {tier.name}: {tier.description}\nstarted {run.started_at}")
            # Attempt every job so one unavailable source does not hide the status of the others.
            # An orchestration error in one phase is recorded and the next phase still runs.
            for phase in (
                run.run_options,
                run.run_collection,
                run.run_model,
                # Independent stage: a fast-source outage cannot gate model outputs and vice versa.
                run.run_fast_sources,
                run.run_stages,
            ):
                run.guard(phase)
            run.guard(lambda: print_normalization(run, ROOT, before))
            publish_provider_health(run, ROOT, write_finished(run))
        except (JobInterrupted, KeyboardInterrupt) as error:
            try:
                write_finished(run, interrupted=True)
            except Exception as status_error:
                print(
                    f"Cancelled run status not written: {redact(status_error)}",
                    flush=True,
                )
            code = error.code if isinstance(error, JobInterrupted) else 130
            obs.event(
                "sync.run.end",
                run_id=run.run_id,
                tier=tier.name,
                status="cancelled",
                exit_code=code,
            )
            return code
        groups = print_summary(run, ROOT, time.monotonic() - clock)
        statuses = {}
        for record in run.records.values():
            statuses[record.status] = statuses.get(record.status, 0) + 1
        obs.event(
            "sync.run.end",
            level="error" if groups["failed"] else "info",
            run_id=run.run_id,
            tier=tier.name,
            duration_s=round(time.monotonic() - clock, 1),
            steps=statuses,
            failed=[
                k for k, r in run.records.items() if r.status in ("failed", "timeout")
            ],
        )
        return 1 if groups["failed"] else 0


def describe(tier, include_frozen=False):
    """--list output: what the tier would run, without running it."""
    print(f"{tier.name}: {tier.description}\n")
    sections = [
        (
            "Options (IBKR; skipped when TWS/Gateway is closed)",
            [s.key for s in tier.options],
        ),
        ("Collectors", [s.key for s in tier.collection]),
        (
            "Validation and model",
            [VALIDATION_STEP.key, *(s.key for s in tier.model_steps)]
            if tier.model
            else [],
        ),
        ("Monitoring collectors", [f"fast:{source}" for source in tier.fast_sources]),
        (
            "Energy catalog collectors",
            [f"energy:{source}" for source in tier.energy_sources],
        ),
        ("Offline stages", list(tier.stages)),
    ]
    for title, items in sections:
        if not items:
            continue
        print(title)
        for item in items:
            note = ""
            key = item.removeprefix("fast:")
            if key in FROZEN:
                note = (
                    "  [FROZEN, "
                    + ("included" if include_frozen else "not run; --include-frozen")
                    + "]"
                )
            elif key in CAVEATS:
                note = f"  [{re.split('[:;]', CAVEATS[key])[0]}]"
            print(f"  {item}{note}")
        print()


def cli(tier, argv=None, *, extra=None):
    """Shared command line of sync_fast.py, sync_daily.py, sync_slow.py and sync_all.py.

    ``extra(parser)`` adds script-specific options and returns a callable that maps
    parsed args to a return code (handled before syncing) or None.
    """
    import argparse

    parser = argparse.ArgumentParser(
        description=sys.modules["__main__"].__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--list", action="store_true", help="show what this tier runs, then exit"
    )
    parser.add_argument(
        "--include-frozen",
        action="store_true",
        help="also run frozen jobs (see docs/collectors.md); they stay excluded by default",
    )
    if tier.options:
        parser.add_argument(
            "--skip-options",
            action="store_true",
            help="do not run the IBKR options job",
        )
    if any(step.script == "asian_oil/sync.py" for step in tier.collection):
        parser.add_argument(
            "--asian-oil-full-backfill",
            action="store_true",
            help="Drain the accessible Asian oil archives; routine runs remain bounded",
        )
    if any(step.script == "eia/international.py" for step in tier.collection):
        parser.add_argument(
            "--eia-international-full-backfill",
            action="store_true",
            help="Reconcile the complete EIA International history, including older revisions",
        )
    jobs = ", ".join(sorted(focus_jobs(tier)))
    parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="JOB",
        help=f"run only these jobs of the tier (repeatable; the scheduler uses this): {jobs}",
    )
    parser.add_argument(
        "--stage",
        action="append",
        default=[],
        metavar="STAGE",
        help="with --only: offline stages to run afterwards (repeatable): "
        + ", ".join(tier.stages),
    )
    parser.add_argument(
        "--scope",
        action="append",
        default=[],
        metavar="SOURCE",
        help="with --only: energy catalog sources energy/sync.py normalizes (repeatable)",
    )
    lanes = sorted(lane for lane, owner in LANES.items() if owner == tier.name)
    if lanes:
        parser.add_argument(
            "--lane",
            choices=lanes,
            help="with --only: run in this execution lane (own lock, beside the tier's other runs); "
            "the scheduler uses it for time-sensitive IBKR jobs (docs/collectors.md)",
        )
    browser_steps = {"mysteel/90_sync_all_mysteel.py"}
    if any(step.script in browser_steps for step in tier.collection):
        parser.add_argument(
            "--no-browser",
            action="store_true",
            help="do not open Chrome for Mysteel/OPEC CAPTCHA verification at start",
        )
    handler = extra(parser) if extra else None
    args = parser.parse_args(argv)
    if args.only or args.stage or args.scope:
        try:
            tier = focus(tier, args.only, args.stage, args.scope)
        except ValueError as error:
            parser.error(str(error))
    if getattr(args, "lane", None):
        try:
            tier = lane_tier(tier, args.lane)
        except ValueError as error:
            parser.error(str(error))
    if args.list:
        describe(tier, args.include_frozen)
        return 0
    if handler:
        code = handler(args)
        if code is not None:
            return code
    # Interactive runs only: the person verifies in Chrome while earlier collectors run.
    browser_wanted = (
        any(step.script in browser_steps for step in tier.collection)
        and not args.no_browser
        and sys.stdin.isatty()
    )
    ensure_run_isolated(
        tier, skip_options=getattr(args, "skip_options", False), browser=browser_wanted
    )
    if browser_wanted:
        from backend.common import browser

        if browser.open_challenges():
            print(
                "Chrome opened for Mysteel. Leave the authorized session open while "
                "the sync continues.",
                flush=True,
            )
    extra_args = {}
    if getattr(args, "asian_oil_full_backfill", False):
        extra_args["asian_oil/sync.py"] = ("--full-backfill",)
    if getattr(args, "eia_international_full_backfill", False):
        extra_args["eia/international.py"] = ("--full",)
    previous_term = (
        signal.signal(signal.SIGTERM, exit_on_term)
        if threading.current_thread() is threading.main_thread()
        else None
    )
    try:
        return run_tier(
            tier,
            include_frozen=args.include_frozen,
            skip_options=getattr(args, "skip_options", False),
            extra_args=extra_args,
        )
    finally:
        if previous_term is not None:
            signal.signal(signal.SIGTERM, previous_term)
