"""Integrated scheduler scenarios (docs/collectors.md): lanes, the assessment queue and release rules together, on simulated
clocks and fake processes. Nothing waits on real time, contacts IBKR or starts a collector."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pytest

from backend.common.common import ROOT, atomic_write_json
from backend.common import data_providers
from backend.common.file_lock import LOCK_BUSY
from backend.common.source_hold import set_hold
from backend.analytics.assessment import work_queue as queue
from backend.markets.options.availability import CLOSED, FILE as AVAILABILITY_FILE
from backend.orchestration import schedule, source_status
from backend.orchestration.scheduler import BUSY_RETRY, Scheduler
from backend.orchestration.tiers import FAST, MODEL_STEPS, STAGES, focus, lane_tier
from tests.storage_seed import seed_text

UTC = timezone.utc


def at(text):
    return datetime.fromisoformat(text).astimezone(UTC)


class Process:
    def __init__(self, command, pid):
        self.command, self.pid, self.code = command, pid, None

    def poll(self):
        return self.code


def production_source(sid):
    return next(s for s in source_status.load_sources(ROOT) if s["id"] == sid)


class CombinedCotHolidayTests(unittest.TestCase):
    def test_combined_cot_follows_the_cftc_holiday_rule(self):
        combined, futures = (
            production_source("cftc_cot_combined")["schedule"],
            production_source("cftc_cot")["schedule"],
        )
        self.assertEqual(combined, futures)  # same publication, same rule
        # Thanksgiving 2026-11-26: Friday's release moves to Monday 2026-11-30 15:30 New York.
        self.assertEqual(
            schedule.next_release(combined, at("2026-11-25T12:00:00+00:00")),
            at("2026-11-30T15:30:00-05:00"),
        )
        # An ordinary week: Friday 15:30 New York.
        self.assertEqual(
            schedule.next_release(combined, at("2026-12-01T12:00:00+00:00")),
            at("2026-12-04T15:30:00-05:00"),
        )
        # Veterans Day (Wed 2026-11-11) delayed that week's release to Monday 2026-11-16.
        self.assertEqual(
            schedule.previous_release(combined, at("2026-11-15T12:00:00+00:00")),
            at("2026-11-06T15:30:00-05:00"),
        )


class LaneScenario(unittest.TestCase):
    SOURCES = (
        "options",
        "ibkr_futures_history",
        "ibkr_equities",
        "gulf_disruptions",
        "nga",
    )

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("config", "state"):
            (self.root / name).mkdir()
        sources = [production_source(sid) for sid in self.SOURCES]
        defaults = json.loads((ROOT / "config/data_sources.json").read_text())[
            "defaults"
        ]
        (self.root / "config/data_sources.json").write_text(
            json.dumps({"defaults": defaults, "sources": sources})
        )
        self.processes = []
        source_status._cache.clear()
        for target in (
            patch("builtins.print"),
            patch("backend.recovery.track.reconcile_sources"),
        ):
            target.start()
            self.addCleanup(target.stop)
        env = patch.dict("os.environ", {})
        env.start()
        self.addCleanup(env.stop)
        for key in ("SR_SYNC_STATUS_PATH", "SR_ASSESSMENT_PENDING_PATH"):
            os.environ.pop(key, None)

    def scheduler(self, now):
        self.now = now

        def launcher(command, log_path):
            process = Process(command, 800000 + len(self.processes))
            self.processes.append(process)
            return process

        return Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=launcher,
            maintenance=False,
        )

    def test_monitoring_validation_failure_uses_its_own_run_results(self):
        scheduler = self.scheduler(at("2026-12-08T07:10:00-05:00"))
        started = self.now.isoformat()
        run = dict(pid=123, tier="fast", sources=["nga"], started_at=started)
        collect = dict(status="ok", started_at=started)
        validate = dict(status="failed", started_at=started, reason="Invalid payload")
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {
                    "step_details": {
                        "fast/collect_nga.py": collect,
                        "fast/validate_nga.py": collect,
                    },
                    "focused_runs": {
                        "fast": {
                            "pid": 123,
                            "started_at": started,
                            "step_details": {
                                "fast/collect_nga.py": collect,
                                "fast/validate_nga.py": validate,
                            },
                        }
                    },
                }
            )
        )

        scheduler.finish("fast", run, 1, self.now + timedelta(seconds=30))

        self.assertEqual(scheduler.state["sources"]["nga"]["last_result"], "failed")
        self.assertEqual(scheduler.state["sources"]["nga"]["detail"], "Invalid payload")

    def test_adopted_completed_failure_acknowledges_the_attempt(self):
        scheduler = self.scheduler(at("2026-12-08T07:10:00-05:00"))
        started = self.now.isoformat()
        version = [1, 2, 3]
        run = dict(
            pid=123,
            tier="fast",
            sources=["nga"],
            started_at=started,
            request_versions={"nga": version},
        )
        failed = dict(
            status="failed", started_at=started, reason="Publisher unavailable"
        )
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {
                    "focused_runs": {
                        "fast": {
                            "pid": 123,
                            "started_at": started,
                            "exit": 1,
                            "step_details": {"fast/collect_nga.py": failed},
                        }
                    }
                }
            )
        )

        scheduler.finish("fast", run, None, self.now + timedelta(seconds=30))

        self.assertEqual(scheduler.state["sources"]["nga"]["last_result"], "failed")
        self.assertEqual(scheduler.state["served_requests"]["nga"], version)
        self.assertEqual(scheduler.state["runs"][-1]["exit"], 1)

    def market_data_process(self):
        return next(
            p for p in reversed(self.processes) if "--lane=market_data" in p.command
        )

    def lanes(self, scheduler):
        return set(scheduler.state["active"])


class LaneScenarioTests(LaneScenario):
    def test_disabled_provider_discards_manual_request_without_launching(self):
        requests = self.root / "state/scheduler_requests"
        requests.mkdir()
        request = requests / "ibkr_futures_history.json"
        request.write_text('{"id": "ibkr_futures_history"}')
        with patch.dict("os.environ", {"DATA_SOURCE_IBKR_ENABLED": "false"}):
            self.scheduler(at("2026-12-10T10:00:00+00:00")).tick()
        self.assertFalse(request.exists())
        self.assertFalse(
            any("ibkr_futures_history" in " ".join(p.command) for p in self.processes)
        )

    def test_paused_source_keeps_requests_and_resumes_without_restart(self):
        pause_file = self.root / "state/scheduler_paused_sources.txt"
        pause_file.write_text("ibkr_futures_history\nmaintenance\n")
        scheduler = self.scheduler(at("2026-11-16T08:00:00-05:00"))
        scheduler.requests_dir.mkdir()
        request = scheduler.requests_dir / "ibkr_futures_history.json"
        request.write_text("{}")
        due = scheduler.tick()
        started = {source["id"] for sources in due.values() for source in sources}
        self.assertIn("options", started)
        self.assertNotIn("ibkr_futures_history", started)
        self.assertTrue(request.exists())

        pause_file.unlink()
        for process in self.processes:
            process.code = 0
        self.now += timedelta(seconds=30)
        due = scheduler.tick()
        started = {source["id"] for sources in due.values() for source in sources}
        self.assertIn("ibkr_futures_history", started)
        self.assertTrue(request.exists())
        for process in self.processes:
            process.code = 0
        self.now += timedelta(seconds=30)
        scheduler.tick()
        self.assertFalse(request.exists())

    def test_slow_fast_run_market_data_and_options_lanes_run_side_by_side_without_duplicates(
        self,
    ):
        # Monday 2026-11-16, 07:50 New York: a 2-hour fast run (Gulf + NGA) starts; the 08:00 slot and the 15-minute
        # history jobs must start beside it, each exactly once per due time.
        scheduler = self.scheduler(at("2026-11-16T07:50:00-05:00"))
        scheduler.tick()
        self.assertIn("fast", self.lanes(scheduler))
        starts = []
        end = at("2026-11-16T09:50:00-05:00")
        while self.now < end:
            self.now += timedelta(seconds=30)
            due = scheduler.tick()
            starts += [(self.now, lane) for lane in due]
            for process in (
                self.processes
            ):  # lane runs finish within a few minutes; the fast run keeps going
                if "--lane=market_data" in process.command and process.code is None:
                    process.code = 0
        options = [t for t, lane in starts if lane == "options"]
        self.assertTrue(
            options
            and options[0] - at("2026-11-16T08:00:00-05:00") <= timedelta(seconds=30),
            options,
        )
        self.assertEqual(
            len(options), 1
        )  # one run while it is still active: never a duplicate
        market = [t for t, lane in starts if lane == "market_data"]
        self.assertGreaterEqual(
            len(market), 4
        )  # every 15 min while the fast tier is blocked
        self.assertNotIn(
            "fast", [lane for _, lane in starts]
        )  # the 2-hour run is never duplicated
        self.assertIn("fast", self.lanes(scheduler))

    def configure_ibkr_hours(self):
        (self.root / AVAILABILITY_FILE).write_text(
            json.dumps(
                dict(
                    timezone="Europe/Ljubljana",
                    start="06:00",
                    end="20:00",
                    weekdays=[0, 1, 2, 3, 4],
                )
            )
        )

    def test_cold_start_with_corrupt_settings_keeps_heartbeat_and_preserves_queue(self):
        sid = "nga"
        settings = self.root / data_providers.SETTINGS
        settings.write_text('{"nga":')
        scheduler = self.scheduler(at("2026-12-08T07:10:00-05:00"))
        scheduler.requests_dir.mkdir()
        request = scheduler.requests_dir / f"{sid}.json"
        request.write_text("{}")

        def persisted_scheduler():
            return json.loads((self.root / source_status.SCHEDULER_STATE).read_text())

        for _ in range(2):
            self.assertEqual(scheduler.tick(), {})
            self.assertEqual(self.processes, [])
            self.assertTrue(request.exists())
            state = persisted_scheduler()
            self.assertEqual(at(state["heartbeat_at"]), self.now)
            self.assertEqual(
                state["provider_settings_error"], data_providers.SETTINGS_ERROR
            )
            report = json.loads((self.root / source_status.REPORT).read_text())
            self.assertTrue(report["scheduler"]["running"])
            self.assertEqual(
                report["scheduler"]["provider_settings_error"],
                data_providers.SETTINGS_ERROR,
            )
            self.assertEqual(self.source_row(sid)["schedule"]["state"], "disabled")
            self.now += timedelta(minutes=1)
        self.assertIn(
            "fast/collect_nga.py", source_status.disabled_collection_jobs(self.root)
        )

        # Restoring a complete valid snapshot resumes scheduling without a restart.
        atomic_write_json({"nga": True, "ibkr": False}, settings)
        self.assertNotIn(
            "fast/collect_nga.py", source_status.disabled_collection_jobs(self.root)
        )
        scheduler.tick()
        state = persisted_scheduler()
        self.assertEqual(at(state["heartbeat_at"]), self.now)
        self.assertIsNone(state["provider_settings_error"])
        report = json.loads((self.root / source_status.REPORT).read_text())
        self.assertIsNone(report["scheduler"]["provider_settings_error"])
        self.assertIn(sid, state["active"]["fast"]["sources"])
        self.assertEqual(self.source_row("options")["schedule"]["state"], "disabled")

    def source_row(self, sid):
        report = source_status.build(self.root, self.now, include_freshness=False)
        return next(row for row in report["sources"] if row["id"] == sid)

    def test_ibkr_closures_defer_attempts_and_manual_requests_across_restart(self):
        self.configure_ibkr_hours()
        sid = "ibkr_futures_history"
        # Include the overnight boundary and both European DST transitions.
        for closed, reopening in (
            ("2026-12-17T19:00:00+00:00", "2026-12-18T05:00:00+00:00"),
            ("2026-03-27T19:00:00+00:00", "2026-03-30T04:00:00+00:00"),
            ("2026-10-23T18:00:00+00:00", "2026-10-26T05:00:00+00:00"),
        ):
            with self.subTest(closed=closed):
                (self.root / source_status.SCHEDULER_STATE).unlink(missing_ok=True)
                scheduler = self.scheduler(at(closed))
                scheduler.requests_dir.mkdir(exist_ok=True)
                request = scheduler.requests_dir / f"{sid}.json"
                request.write_text("{}")
                for now in (at(closed), at(reopening) - timedelta(seconds=30)):
                    self.now = now
                    due = scheduler.tick()
                    self.assertNotIn("market_data", due)
                    self.assertNotIn("options", due)
                    self.assertNotIn(sid, scheduler.state["sources"])
                    self.assertTrue(request.exists())
                    row = self.source_row(sid)
                    self.assertEqual(row["health"], "planned_offline")
                    self.assertEqual(row["schedule"]["next_attempt_at"], reopening)
                    self.assertIsNone(row["last_failure"])
                if closed.startswith("2026-12"):
                    self.assertIn("fast", scheduler.state["active"])
                scheduler = self.scheduler(at(reopening))
                self.assertIn("market_data", scheduler.tick())
                self.assertEqual(scheduler.state["sources"][sid]["attempts"], 1)
                self.assertIn(
                    sid, scheduler.state["active"]["market_data"]["requested"]
                )
                self.assertNotIn("options", scheduler.state["active"])

    def test_opening_respects_genuine_backoff_but_discards_legacy_closure_backoff(self):
        self.configure_ibkr_hours()
        reopening = at("2026-12-17T05:00:00+00:00")
        scheduler = self.scheduler(reopening)
        failure = dict(
            cycle="interval",
            attempts=6,
            last_result="skipped",
            detail="IBKR TWS/Gateway not reachable",
            last_attempt_at=(reopening - timedelta(minutes=15)).isoformat(),
        )
        scheduler.state["sources"].update(
            ibkr_equities=failure,
            ibkr_futures_history={**failure, "detail": CLOSED},
        )
        scheduler.save(self.now)
        scheduler = self.scheduler(reopening)
        row = self.source_row("ibkr_equities")
        self.assertEqual(row["health"], "failed")
        self.assertGreater(at(row["schedule"]["next_attempt_at"]), reopening)
        self.assertEqual(
            self.source_row("ibkr_futures_history")["schedule"]["state"], "due"
        )
        due = scheduler.tick()
        self.assertEqual(
            [source["id"] for source in due["market_data"]], ["ibkr_futures_history"]
        )
        self.assertEqual(
            scheduler.state["sources"]["ibkr_futures_history"]["attempts"], 1
        )
        self.assertEqual(scheduler.state["sources"]["ibkr_equities"], failure)

    def test_preflight_closure_restores_previous_attempt_after_adoption(self):
        self.configure_ibkr_hours()
        sid = "ibkr_futures_history"
        scheduler = self.scheduler(at("2026-12-17T18:59:30+00:00"))
        previous = dict(
            cycle="interval",
            attempts=2,
            last_result="failed",
            detail="TWS timed out",
            last_attempt_at="2026-12-17T16:00:00+00:00",
        )
        scheduler.state["sources"][sid] = previous
        scheduler.requests_dir.mkdir()
        request = scheduler.requests_dir / f"{sid}.json"
        request.write_text("{}")
        scheduler.tick()
        run = scheduler.state["active"]["market_data"]
        self.assertEqual(scheduler.state["sources"][sid]["attempts"], 3)
        closed = at("2026-12-17T19:00:00+00:00")
        steps = {
            "sync_options.py --job futures-history --if-due": dict(
                status="skipped",
                reason=CLOSED,
                finished_at=closed.isoformat(),
            ),
            "sync_options.py --job equity-history --if-due": dict(
                status="failed",
                reason="IBKR request timed out",
                started_at=run["started_at"],
            ),
        }
        source_status.write_json(
            self.root / source_status.SYNC_STATUS,
            {
                "focused_runs": {
                    "fast_market_data": dict(
                        pid=run["pid"],
                        started_at=run["started_at"],
                        exit=1,
                        step_details=steps,
                    )
                }
            },
        )
        scheduler = self.scheduler(closed)
        scheduler.tick()
        self.assertEqual(scheduler.state["sources"][sid], previous)
        self.assertTrue(request.exists())
        self.assertEqual(
            scheduler.state["sources"]["ibkr_equities"]["last_result"], "failed"
        )
        self.assertEqual(scheduler.state["sources"]["ibkr_equities"]["attempts"], 1)
        self.now = at("2026-12-18T05:00:00+00:00")
        self.assertIn("market_data", scheduler.tick())
        self.assertEqual(scheduler.state["sources"][sid]["attempts"], 3)

    def test_tws_disconnect_is_skipped_then_collected_on_reconnect(self):
        status = self.root / "state/sync_status.json"
        scheduler = self.scheduler(at("2026-11-16T03:00:00-05:00"))
        scheduler.tick()
        run = scheduler.state["active"]["market_data"]
        reason = "IBKR TWS/Gateway not reachable at tws.example:7496 (ConnectionRefusedError)"
        steps = {
            key: {"status": "skipped", "started_at": None, "reason": reason}
            for key in (
                "sync_options.py --job futures-history --if-due",
                "sync_options.py --job equity-history --if-due",
            )
        }
        status.write_text(json.dumps({"step_details": steps}))
        self.market_data_process().code = 0
        self.now += timedelta(seconds=30)
        scheduler.tick()
        memory = scheduler.state["sources"]["ibkr_futures_history"]
        self.assertEqual(
            memory["last_result"], "skipped"
        )  # not 'ok': nothing was collected
        # TWS is back: the next attempt after the back-off collects and records ok.
        started = None
        for _ in range(240):
            self.now += timedelta(seconds=30)
            due = scheduler.tick()
            if "market_data" in due:
                started = scheduler.state["active"]["market_data"]["started_at"]
                break
        self.assertIsNotNone(started, "no retry after TWS reconnected")
        steps = {
            key: {"status": "ok", "started_at": started, "reason": ""} for key in steps
        }
        status.write_text(json.dumps({"step_details": steps}))
        self.market_data_process().code = 0
        self.now += timedelta(seconds=30)
        scheduler.tick()
        self.assertEqual(
            scheduler.state["sources"]["ibkr_futures_history"]["last_result"], "ok"
        )

    def test_fast_runs_queue_assessment_and_the_lane_runs_it_beside_the_other_lanes(
        self,
    ):
        queue.request(
            self.root,
            sources=["gulf_disruptions"],
            run="fast",
            now=at("2026-11-16T07:40:00-05:00"),
        )
        scheduler = self.scheduler(at("2026-11-16T07:50:00-05:00"))
        scheduler.tick()
        self.assertIn(
            "assessment", self.lanes(scheduler)
        )  # nothing ran before: due at once
        for _ in range(40):
            self.now += timedelta(seconds=30)
            scheduler.tick()
        self.assertTrue({"fast", "options", "assessment"} <= self.lanes(scheduler))
        self.assertEqual(
            sum("--lane=assessment" in p.command for p in self.processes), 1
        )


class ReleaseLaneTests(LaneScenario):
    SOURCES = ("eia_weekly", "eia_gas_weekly", "nga")
    JOB = "eia/90_sync_all_eia.py"

    def busy_run(self, scheduler):
        """The Wednesday release was polled before EIA posted it; the run now waits to publish."""
        seed_text(
            self.root / production_source("eia_weekly")["probe"]["path"],
            "period,value\n2026-12-11,1\n",
        )
        self.paused = self.root / "state/scheduler_paused_sources.txt"
        self.paused.write_text("eia_gas_weekly\nnga\n")
        scheduler.tick()
        run = scheduler.state["active"]["fast"]
        self.assertEqual(run["sources"], ["eia_weekly"])
        self.now += timedelta(minutes=1)
        finished = self.now.isoformat()
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {
                    "last_success": {self.JOB: finished},
                    "step_details": {
                        self.JOB: dict(
                            status="ok",
                            started_at=finished,
                            finished_at=finished,
                            pid=run["pid"],
                        )
                    },
                }
            )
        )
        return run

    def run_for(self, scheduler, minutes):
        for _ in range(minutes):
            scheduler.tick()
            self.now += timedelta(minutes=1)

    def progress(self, run, **started):
        stages = [
            STAGES[name].key for name in production_source("eia_weekly")["stages"]
        ]
        steps = [step.key for step in MODEL_STEPS] + stages
        (self.root / "state/sync_progress_fast.json").write_text(
            json.dumps(
                {
                    "pid": run["pid"],
                    "steps": [
                        {"step": key, "status": started.get("status", "pending")}
                        for key in steps
                    ],
                }
            )
        )

    def test_release_is_polled_again_while_its_run_waits_to_publish(self):
        scheduler = self.scheduler(at("2026-12-23T10:30:10-05:00"))
        run = self.busy_run(scheduler)
        self.progress(run)
        self.run_for(scheduler, minutes=10)
        command = scheduler.state["active"]["releases"]["command"]
        self.assertIn("--lane=releases", command)
        self.assertIn(f"--only={self.JOB}", command)
        self.assertFalse([a for a in command if a.startswith(("--stage", "--scope"))])
        self.processes[-1].code = 0
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertNotIn("releases", scheduler.state["active"])
        self.run_for(scheduler, minutes=20)
        self.assertIn("releases", scheduler.state["active"])  # polls continue
        self.assertEqual(scheduler.state["active"]["fast"]["pid"], run["pid"])

    def test_release_waits_once_its_run_has_started_publishing(self):
        scheduler = self.scheduler(at("2026-12-23T10:30:10-05:00"))
        self.progress(self.busy_run(scheduler), status="ok")
        self.run_for(scheduler, minutes=10)
        self.assertNotIn("releases", scheduler.state["active"])
        self.assertIn(
            "fast lane busy", scheduler.state["sources"]["eia_weekly"]["blocked_by"]
        )

    def test_another_release_gets_its_complete_run_beside_a_busy_tier(self):
        scheduler = self.scheduler(at("2026-12-23T10:30:10-05:00"))
        self.busy_run(scheduler)
        self.paused.write_text("nga\n")
        scheduler.tick()
        command = scheduler.state["active"]["releases"]["command"]
        self.assertIn("--only=eia/gas_weekly.py", command)
        self.assertIn("--stage=events/sync.py", command)

    def test_release_lane_builds_the_model_only_with_stages(self):
        collect = focus(FAST, [self.JOB])
        self.assertFalse(lane_tier(collect, "releases").model)
        full = focus(FAST, [self.JOB], ["energy/sync.py"])
        self.assertTrue(lane_tier(full, "releases").model)
        with self.assertRaises(ValueError):
            lane_tier(focus(FAST, ["options:futures"]), "releases")


class LiveFuturesBusyLaneTests(LaneScenario):
    """2026-12-08 clean resync: the fast tier's initial run (energy/sync.py up to 5h30) held ibkr_futures, so the
    15-minute live curve captures, which cannot be taken later, waited behind it."""

    SOURCES = ("ibkr_futures", "ibkr_futures_history", "gulf_disruptions", "nga")

    def test_live_curves_run_every_15_minutes_in_the_market_data_lane_while_the_fast_tier_is_busy(
        self,
    ):
        scheduler = self.scheduler(at("2026-12-08T07:10:00-05:00"))
        scheduler.tick()
        fast = scheduler.state["active"]["fast"]
        self.assertIn(
            "ibkr_futures", fast["sources"]
        )  # idle tier: the normal run, with its stages
        self.assertIn("--stage=market_signals/sync.py", fast["command"])
        curves = []
        end = at("2026-12-08T09:10:00-05:00")
        while self.now < end:
            self.now += timedelta(seconds=30)
            due = scheduler.tick()
            if "market_data" in due:
                run = scheduler.state["active"]["market_data"]
                if "ibkr_futures" in run["sources"]:
                    curves.append(self.now)
                    self.assertIn("--only=options:futures", run["command"])
                    self.assertFalse(
                        [
                            a
                            for a in run["command"]
                            if a.startswith(("--stage", "--scope"))
                        ],
                        run["command"],
                    )
            for (
                process
            ) in self.processes:  # lane runs take a minute; the fast run keeps going
                if "--lane=market_data" in process.command and process.code is None:
                    process.code = 0
        self.assertIn(
            "fast", self.lanes(scheduler)
        )  # the long run is still going and was never duplicated
        self.assertGreaterEqual(
            len(curves), 8, curves
        )  # every 15 minutes for two hours
        # Not while the fast run's own curve attempt is too young (the job would answer not_due) ...
        self.assertGreaterEqual(
            curves[0] - at("2026-12-08T07:10:00-05:00"),
            timedelta(minutes=7, seconds=30),
            curves,
        )
        # ... and then on the clock slots :00/:15/:30/:45 (aligned interval): no accumulating drift.
        for start in curves[1:]:
            self.assertLessEqual(start.minute % 15 * 60 + start.second, 60, curves)
        gaps = [b - a for a, b in zip(curves, curves[1:])]
        self.assertLessEqual(max(gaps), timedelta(minutes=16), gaps)
        self.assertFalse(scheduler.state["sources"]["ibkr_futures"].get("blocked_by"))

    def test_idle_tier_keeps_the_normal_run_with_stages(self):
        scheduler = self.scheduler(at("2026-12-08T07:10:00-05:00"))
        scheduler.tick()
        for process in self.processes:
            process.code = 0
        self.now += timedelta(seconds=30)
        scheduler.tick()  # reap
        self.now = at("2026-12-08T07:26:00-05:00")
        due = scheduler.tick()
        self.assertIn("fast", due)
        self.assertIn("ibkr_futures", scheduler.state["active"]["fast"]["sources"])
        self.assertNotIn(
            "ibkr_futures",
            scheduler.state["active"].get("market_data", {}).get("sources", []),
        )

    def test_adopted_crash_does_not_reuse_an_old_preflight_skip(self):
        scheduler = self.scheduler(at("2026-11-16T03:00:00-05:00"))
        scheduler.tick()
        run = scheduler.state["active"]["market_data"]
        stale = dict(
            status="skipped", started_at=None, finished_at="2026-11-15T12:00:00Z"
        )
        detail = {"sync_options.py --job futures-history --if-due": stale}
        (self.root / "state/sync_status.json").write_text(
            json.dumps({"step_details": detail})
        )
        scheduler.finish(
            "fast", run, None, self.now + timedelta(seconds=30), "market_data"
        )
        self.assertEqual(
            scheduler.state["sources"]["ibkr_futures_history"]["last_result"], "failed"
        )

    def test_nonzero_exit_marks_partial_multistep_source_failed(self):
        scheduler = self.scheduler(at("2026-12-08T07:10:00-05:00"))
        # Configure a multi-step source whose first step succeeded before the tier process crashed.
        cfg_path = self.root / "config/data_sources.json"
        cfg = json.loads(cfg_path.read_text())
        cfg["sources"].append(
            dict(
                id="two_step",
                tier="fast",
                jobs=["step_one", "step_two"],
                schedule=dict(kind="interval", minutes=60),
            )
        )
        cfg_path.write_text(json.dumps(cfg))
        source_status._cache.clear()
        started = at("2026-12-08T07:10:00-05:00").isoformat()
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {
                    "step_details": {
                        "step_one": {"status": "ok", "started_at": started},
                    }
                }
            )
        )
        run = dict(
            tier="fast",
            sources=["two_step"],
            started_at=started,
            command=["py", "-m", "backend.orchestration.runner", "fast"],
        )
        scheduler.finish("fast", run, 1, self.now + timedelta(seconds=10))
        self.assertEqual(
            scheduler.state["sources"]["two_step"]["last_result"], "failed"
        )
        self.assertIn(
            "before completing all steps",
            scheduler.state["sources"]["two_step"]["detail"],
        )


if __name__ == "__main__":
    unittest.main()


def test_publication_stages_recover_independently(tmp_path, monkeypatch):
    from backend.analytics.assessment.fundamentals_publish import STAGES
    from backend.orchestration import scheduler as scheduler_module

    clock = 200
    processes = {}
    launched = []

    class Publication:
        code = None

        def poll(self):
            return self.code

        def kill(self):
            self.code = -9

    def launch(self, command, log, *, detached):
        stage = command[-1]
        process = Publication()
        processes.setdefault(stage, []).append(process)
        launched.append(stage)
        return process

    monkeypatch.setattr(scheduler_module.time, "monotonic", lambda: clock)
    monkeypatch.setattr(Scheduler, "_popen", launch)
    scheduler = Scheduler(tmp_path)

    # Bounded to one active stage at a time so heavy DuckDB reads do not stampede.
    scheduler.refresh_fundamentals()
    assert launched == [STAGES[0]]
    clock += 10
    scheduler.refresh_fundamentals()
    assert launched == [STAGES[0]]

    # Complete oil and gas; inventory-intel starts and hangs past 120s.
    processes[STAGES[0]][-1].code = 0
    scheduler.refresh_fundamentals()
    assert launched[-1] == "gas"
    processes["gas"][-1].code = 0
    scheduler.refresh_fundamentals()
    assert launched[-1] == "inventory-intel"

    clock += 121
    scheduler.refresh_fundamentals()
    assert processes["inventory-intel"][0].code == -9

    # Subsequent ticks advance round-robin to remaining stages and retry killed/failed stages.
    clock += 15
    scheduler.refresh_fundamentals()
    assert launched[-1] == "supply-demand"
    processes["supply-demand"][-1].code = 0
    scheduler.refresh_fundamentals()
    assert launched[-1] == "market-structure"
    processes["market-structure"][-1].code = 1

    # Round-robin continues past oil/gas (now past idle window) and reaches inventory-intel.
    for expected in ("oil", "gas"):
        scheduler.refresh_fundamentals()
        assert launched[-1] == expected
        processes[expected][-1].code = 0

    scheduler.refresh_fundamentals()
    assert launched[-1] == "inventory-intel"
    assert len(processes["inventory-intel"]) == 2
    assert processes["inventory-intel"][-1].poll() is None

    # Healthy supply-demand (started 0s ago) is skipped; failed market-structure is retried immediately.
    processes["inventory-intel"][-1].code = 0
    scheduler.refresh_fundamentals()
    assert launched[-1] == "market-structure"
    assert len(processes["market-structure"]) == 2


def test_status_report_refresh_queues_changes_while_worker_is_busy(
    tmp_path, monkeypatch
):
    from backend.orchestration import scheduler as module

    clock = 0
    workers = []

    class Worker:
        code = None

        def poll(self):
            return self.code

    def launch(*args, **kwargs):
        worker = Worker()
        workers.append(worker)
        return worker

    monkeypatch.setattr(module.time, "monotonic", lambda: clock)
    monkeypatch.setattr(module.subprocess, "Popen", launch)
    scheduler = Scheduler(tmp_path)
    scheduler.refresh_report()
    clock += 30
    scheduler.report_dirty = True
    scheduler.refresh_report()
    assert len(workers) == 1
    workers[-1].code = 0
    scheduler.refresh_report()
    assert len(workers) == 2
    workers[-1].code = 0
    clock += module.REPORT_IDLE_SECONDS - 1
    scheduler.refresh_report()
    assert len(workers) == 2
    clock += 1
    scheduler.refresh_report()
    assert len(workers) == 3


def test_request_replaced_during_acknowledgment_is_recovered(tmp_path, monkeypatch):
    from pathlib import Path

    scheduler = Scheduler(tmp_path)
    scheduler.requests_dir.mkdir(parents=True)
    target = scheduler.requests_dir / "pricing.json"
    target.write_text("{}")
    served = scheduler.pending_requests()["pricing"]
    scheduler.state["served_requests"]["pricing"] = served
    scheduler.save(source_status.utc_now())
    replacement = target.with_suffix(".tmp")
    replacement.write_text('{"requested_at": "new"}')
    rename = Path.rename

    def replace_before_claim(path, claim):
        replacement.replace(target)
        rename(path, claim)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", replace_before_claim)
        # Simulate interruption after the rename and before recovery.
        patch.setattr(scheduler, "finish_request_removal", lambda *_: None)
        scheduler.remove_request("pricing", served)
    restarted = Scheduler(tmp_path)
    assert restarted.pending_requests()["pricing"] != served
    assert target.read_text() == '{"requested_at": "new"}'
    assert not target.with_suffix(".ack").exists()


def test_failed_acknowledgement_keeps_claim_and_other_requests_progress(
    tmp_path, monkeypatch
):
    now = at("2026-12-10T10:00:00+00:00")
    (tmp_path / "config").mkdir()
    (tmp_path / "config/data_sources.json").write_text(
        json.dumps(
            {
                "sources": [
                    dict(
                        id=sid,
                        name=sid,
                        tier="fast",
                        schedule=dict(kind="interval", hours=1),
                    )
                    for sid in ("pricing", "nga")
                ]
            }
        )
    )
    processes = []

    def launch(command, _):
        process = Process(command, 800000 + len(processes))
        processes.append(process)
        return process

    def scheduler():
        return Scheduler(
            tmp_path, clock=lambda: now, launcher=launch, maintenance=False
        )

    monkeypatch.setattr("backend.recovery.track.reconcile_sources", lambda *_: None)
    events = []

    def record_event(kind, **fields):
        if kind == "scheduler.request_queue.failed":
            events.append(fields["errors"])

    monkeypatch.setattr("backend.orchestration.scheduler.obs.event", record_event)
    first = scheduler()
    first.requests_dir.mkdir(parents=True)
    for sid in ("pricing", "nga"):
        first.state["sources"][sid] = dict(
            last_result="ok", last_attempt_at=now.isoformat()
        )
    pricing = first.requests_dir / "pricing.json"
    pricing.write_text("{}")
    claim = pricing.with_suffix(".ack")
    first.tick()
    assert first.state["active"]["fast"]["requested"] == ["pricing"]

    unlink = Path.unlink

    def blocked_unlink(path, *args, **kwargs):
        if path == claim:
            raise PermissionError("cannot remove pricing claim")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as blocked:
        blocked.setattr(Path, "unlink", blocked_unlink)
        processes[-1].code = 0
        now += timedelta(seconds=30)
        retired = first.requests_dir / "retired.json"
        retired.write_text("{}")
        assert first.tick() == {}
        assert claim.exists()
        assert not pricing.exists()
        assert not retired.exists()

        unrelated = first.requests_dir / "nga.json"
        unrelated.write_text("{}")
        now += timedelta(seconds=30)
        first.tick()
        assert first.state["active"]["fast"]["requested"] == ["nga"]
        processes[-1].code = 0
        now += timedelta(seconds=30)
        assert first.tick() == {}
        assert not unrelated.exists()
        assert claim.exists()
        errors = {"pricing.json": "acknowledgement: cannot remove pricing claim"}
        assert first.state["request_queue_errors"] == errors
        report = source_status.read_json(tmp_path / source_status.REPORT)
        assert report["scheduler"]["request_queue_errors"] == errors

        restarted = scheduler()
        now += timedelta(seconds=30)
        assert restarted.tick() == {}
        assert claim.exists()
        assert events == [errors]

    now += timedelta(seconds=30)
    assert restarted.tick() == {}
    assert not claim.exists()
    assert not pricing.exists()
    assert len(processes) == 2
    assert restarted.state["request_queue_errors"] == {}


def test_unreadable_request_directory_is_reported_separately(tmp_path):
    scheduler = Scheduler(tmp_path, dry_run=True)
    queue = scheduler.requests_dir
    queue.parent.mkdir()
    assert scheduler.pending_requests() == {}
    assert scheduler.request_queue_errors == {}

    queue.write_text("not a directory")
    assert scheduler.pending_requests() == {}
    assert set(scheduler.request_queue_errors) == {"directory"}


def test_process_birth_from_utc_ps_is_independent_of_host_timezone(monkeypatch):
    from backend.orchestration import scheduler as module

    def ps(*args, env, **kwargs):
        assert env["TZ"] == "UTC"
        return "Mon Dec 14 05:45:26 2026     12345 Ss   python -m scripts.sync_fast"

    monkeypatch.setattr(module.subprocess, "check_output", ps)
    # Some CPython builds, such as the macOS interpreters uv and mise install, lack tzset.
    tzset = getattr(module.time, "tzset", lambda: None)
    try:
        with monkeypatch.context() as patch:
            patch.setenv("TZ", "Europe/Ljubljana")
            tzset()
            born, pgid, _, _ = module.process_identity(12345)
    finally:
        tzset()
    assert born == at("2026-12-14T05:45:26+00:00")
    assert pgid == 12345


@pytest.mark.parametrize("sid", ["portwatch", "gie"])
def test_failed_subfeed_retried_with_current_publication(tmp_path, monkeypatch, sid):
    source = production_source(sid)
    config = tmp_path / "config"
    config.mkdir()
    (config / "data_sources.json").write_text(json.dumps({"sources": [source]}))
    (tmp_path / "state").mkdir()
    monkeypatch.delenv("SR_SYNC_STATUS_PATH", raising=False)
    monkeypatch.setenv("DATA_SOURCE_PORTWATCH_ENABLED", "true")
    monkeypatch.setattr("backend.recovery.track.reconcile_sources", lambda *_: None)
    monkeypatch.setattr(
        "backend.orchestration.scheduler.adopted_alive", lambda *_: False
    )
    now = at("2026-12-15T19:00:00+00:00")
    processes = []

    def launch(command, _):
        process = Process(command, 800000 + len(processes))
        processes.append(process)
        return process

    def scheduler():
        return Scheduler(
            tmp_path, clock=lambda: now, launcher=launch, maintenance=False
        )

    def publish(path, payload):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload))

    first = scheduler()
    assert "daily" in first.tick()
    run = first.state["active"]["daily"]
    started = run["started_at"]
    success = {"status": "ok", "started_at": started}
    failure = dict(success, status="failed", reason="One subfeed failed")
    if sid == "portwatch":
        publish(
            source["probe"]["path"],
            {
                "dataset_dates": {
                    "ports": {"last_date": "2026-12-13"},
                    "chokepoints": {"last_date": "2026-12-13"},
                },
                "datasets": {"disruptions": {"status": "failed"}},
            },
        )
        failed_steps = {
            "fast/collect_portwatch_global.py": failure,
            "fast/collect_portwatch.py": success,
            "fast/validate_portwatch.py": success,
        }
    else:
        publish(
            source_status.PROVIDER_HEALTH,
            {
                "providers": [
                    {
                        "provider": "GIE AGSI",
                        "latest_observation": "2026-12-14",
                        "current_status": "ok",
                        "record_count": 1,
                    },
                    {
                        "provider": "GIE ALSI",
                        "current_status": "failed",
                        "record_count": 0,
                    },
                ]
            },
        )
        failed_steps = {
            "energy/sync.py": dict(
                failure, outcomes={"GIE": ["failed", "One subfeed failed"]}
            )
        }

    publish(
        source_status.SYNC_STATUS,
        {
            "focused_runs": {
                "daily": {
                    "pid": run["pid"],
                    "started_at": started,
                    "exit": 1,
                    "step_details": failed_steps,
                }
            }
        },
    )
    # Restart with the attempt still marked active. Reap its persisted outcome.
    now += timedelta(minutes=1)
    resumed = scheduler()
    assert "daily" not in resumed.tick()
    assert resumed.state["sources"][sid]["last_result"] == "failed"
    assert resumed.state["runs"][-1]["exit"] == 1

    def decision():
        return source_status.build(
            tmp_path, now, resumed.state, include_freshness=False
        )["sources"][0]["schedule"]

    backoff = at(started) + timedelta(minutes=source["retry"]["backoff_minutes"][0])
    assert decision()["received"] is True
    assert decision()["next_attempt_at"] == backoff.isoformat()
    hold_end = backoff + timedelta(minutes=10)
    set_hold(
        tmp_path, sid, hold_end, kind="upstream_outage", reason="Test hold", now=now
    )
    now = backoff
    assert "daily" not in resumed.tick()
    assert decision()["next_attempt_at"] == hold_end.isoformat()

    now = hold_end
    assert "daily" in resumed.tick()
    assert "daily" not in resumed.tick()  # one active attempt in this lane
    busy_run = resumed.state["active"]["daily"]
    resumed.processes["daily"].code = LOCK_BUSY
    assert "daily" not in resumed.tick()
    assert resumed.state["sources"][sid]["last_result"] == "failed"
    assert resumed.state["sources"][sid]["attempts"] == 1

    now += BUSY_RETRY
    assert "daily" in resumed.tick()
    retry = resumed.state["active"]["daily"]
    assert retry["pid"] != busy_run["pid"]
    steps = [
        step
        for job in source["jobs"]
        for step in (
            ["energy/sync.py"]
            if job.startswith("energy:")
            else source_status.job_steps(job, "daily", include_validation=True)
        )
    ]
    publish(
        source_status.SYNC_STATUS,
        {
            "step_details": {
                step: {"status": "ok", "started_at": retry["started_at"]}
                for step in steps
            }
        },
    )
    resumed.processes["daily"].code = 0
    now += timedelta(minutes=1)
    assert "daily" not in resumed.tick()
    assert resumed.state["sources"][sid]["last_result"] == "ok"
    assert decision()["state"] == "current"
