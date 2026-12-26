"""Options execution lane (docs/collectors.md): a long or failing fast-tier run cannot make a CL options snapshot slot
(08:00 / 10:45 / 13:30 New York) miss its start. Simulated clocks, fake processes and fake gateways; nothing waits on
real time, contacts IBKR or starts a collector.

Reconstructs 2026-11-11: gulf_disruptions held the fast tier 14:34-15:41 UTC, the next fast run waited for and then
timed out in assessment/prepare.py until 16:46, and the 10:45 slot (15:45-16:30 UTC) never started."""

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.common.file_lock import LOCK_BUSY
from backend.common.common import ROOT
from backend.markets.options import market_data_lock, pipeline
from backend.markets.options.store import OptionsStore
from backend.orchestration import (
    run_locks,
    runner,
    scheduler as scheduler_module,
    source_status,
)
from backend.orchestration.scheduler import Scheduler
from backend.orchestration.tiers import FAST, LANES, focus, lane_tier
from tests.test_options import FakeGateway, config as options_config
from tests.test_options import ClosedGateway
from backend.markets.options.duck import OneShot  # noqa: E402

UTC = timezone.utc
OPTIONS_SOURCE = next(
    source
    for source in json.loads((ROOT / "config/data_sources.json").read_text())["sources"]
    if source["id"] == "options"
)
LANE_JOBS = OPTIONS_SOURCE["jobs"]
# The fast-tier source that held the lane on 2026-11-11: energy collection, signals and the assessment.
GULF_SOURCE = {
    "id": "gulf_disruptions",
    "name": "Gulf",
    "tier": "fast",
    "release": "every 6 h",
    "jobs": ["energy:Gulf disruptions"],
    "stages": ["energy/sync.py", "market_signals/sync.py", "assessment/prepare.py"],
    "catalog": [],
    "providers": [],
    "schedule": {"kind": "interval", "hours": 6},
}
NGA_SOURCE = {
    "id": "nga",
    "name": "NGA",
    "tier": "fast",
    "release": "any",
    "jobs": ["fast:nga"],
    "stages": [],
    "catalog": [],
    "providers": [],
    "schedule": {"kind": "interval", "hours": 3},
}
SNAPSHOT_STEP = "sync_options.py --job snapshot --if-due"
SETTLEMENT_STEP = "sync_options.py --job settlements"
CATALOG_STEP = "sync_options.py --job catalog --symbol MCL --if-due"
ES_STEP = "sync_options.py --job snapshot --symbol ES --if-due"
LANE_STEPS = (SNAPSHOT_STEP, ES_STEP, SETTLEMENT_STEP, CATALOG_STEP)
# 2026-11-11 (Wednesday, EST = UTC-5): slots 13:00, 15:45 and 18:30 UTC; windows end 13:45, 16:30, 19:10.
SLOT_0800, SLOT_1045, SLOT_1330 = (
    datetime(2026, 11, 11, h, m, tzinfo=UTC) for h, m in ((13, 0), (15, 45), (18, 30))
)


def at(text):
    return datetime.fromisoformat(text).astimezone(UTC)


class Process:
    """A launched run: alive until ``code`` is set."""

    def __init__(self, command, pid):
        self.command, self.pid, self.code = command, pid, None

    def poll(self):
        return self.code


class LaneSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("config", "state"):
            (self.root / name).mkdir()
        (self.root / "config/data_sources.json").write_text(
            json.dumps(
                {
                    "defaults": {
                        "retry": {"backoff_minutes": [15], "overdue_after_hours": 24}
                    },
                    "sources": [GULF_SOURCE, NGA_SOURCE, OPTIONS_SOURCE],
                }
            )
        )
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {"last_success": {"fast/collect_nga.py": "2026-11-11T14:30:00+00:00"}}
            )
        )
        self.snapshot_success(
            SLOT_0800 + timedelta(minutes=5)
        )  # the 08:00 slot was collected
        self.processes = []
        self.now = at("2026-11-11T14:34:57+00:00")
        source_status._cache.clear()
        silence = patch("builtins.print")
        silence.start()
        self.addCleanup(silence.stop)

    def snapshot_success(self, started):
        (self.root / "state/options_pipeline_CL.json").write_text(
            json.dumps(
                {"last_success": {"status": "ok", "started_at": started.isoformat()}}
            )
        )

    def scheduler(self, pid=None):
        def launcher(command, log_path):
            process = Process(command, pid or 900000 + len(self.processes))
            self.processes.append(process)
            return process

        return Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=launcher,
            maintenance=False,
        )

    def lane_process(self, lane):
        if lane == "fast":
            return next(
                p
                for p in reversed(self.processes)
                if not any(a.startswith("--lane=") for a in p.command)
            )
        return next(
            p for p in reversed(self.processes) if f"--lane={lane}" in p.command
        )

    def tick_until(self, scheduler, end, step=timedelta(seconds=30)):
        launches = []
        while self.now < end:
            self.now += step
            due = scheduler.tick()
            launches += [
                (self.now, lane, [s["id"] for s in sources])
                for lane, sources in due.items()
            ]
        return launches

    def test_90_minute_fast_run_does_not_block_the_options_slot(self):
        scheduler = self.scheduler()
        self.assertEqual(
            sorted(scheduler.tick()), ["fast"]
        )  # gulf_disruptions (+ nga) start at 14:34:57
        launches = self.tick_until(scheduler, SLOT_1045 + timedelta(seconds=1))
        self.assertEqual(launches[-1][1:], ("options", ["options"]))
        self.assertLessEqual(
            launches[-1][0] - SLOT_1045, timedelta(seconds=30)
        )  # within one tick of the slot
        options = self.lane_process("options").command
        self.assertEqual(
            options[1:],
            [
                "-m",
                "scripts.sync_fast",
                "--lane=options",
                *(f"--only={job}" for job in LANE_JOBS),
            ],
        )
        self.assertEqual(set(scheduler.state["active"]), {"fast", "options"})
        self.assertEqual(scheduler.state["active"]["options"]["tier"], "fast")
        memory = scheduler.state["sources"]["options"]
        self.assertEqual(
            (memory["slot"], memory["lane"], memory["delayed_by"]),
            (SLOT_1045.isoformat(), "options", None),
        )
        self.assertLessEqual(memory["start_delay_seconds"], 30)
        # The fast run is still going 90 minutes after it started; the snapshot ran and finished meanwhile.
        self.tick_until(scheduler, at("2026-11-11T16:04:57+00:00"))
        self.assertIn("fast", scheduler.state["active"])
        self.assertIsNone(self.processes[0].code)

    def test_options_lane_ignores_a_busy_fast_lane_and_vice_versa(self):
        scheduler = self.scheduler()
        self.now = SLOT_1045
        self.assertEqual(
            sorted(scheduler.tick()), ["fast", "options"]
        )  # both due: two runs, two lanes
        fast = self.lane_process("fast")
        self.assertFalse(
            any(arg.startswith("--lane") or "options:" in arg for arg in fast.command)
        )
        self.assertNotIn("--only=options:snapshot", fast.command)

    def test_a_running_snapshot_is_never_started_twice_and_congestion_is_recorded(self):
        scheduler = self.scheduler()
        self.now = SLOT_1045
        scheduler.tick()
        launches = self.tick_until(
            scheduler, SLOT_1330 + timedelta(minutes=5)
        )  # lane run hangs past the next slot
        self.assertFalse([l for l in launches if l[1] == "options"])
        memory = scheduler.state["sources"]["options"]
        self.assertTrue(
            memory["blocked_by"].startswith(
                "options lane busy: options running since 2026-11-11T15:45"
            )
        )
        # Recorded once per slot: first for the 10:45 retry (16:00), then again when the 13:30 slot opened.
        self.assertEqual(
            (memory["blocked_since"], memory["blocked_cycle"]),
            (SLOT_1330.isoformat(), SLOT_1330.isoformat()),
        )
        # It ends: the 13:30 slot starts on the next tick and says what delayed it.
        self.lane_process("options").code = 0
        self.now += timedelta(seconds=30)
        self.assertIn("options", scheduler.tick())
        memory = scheduler.state["sources"]["options"]
        self.assertEqual(memory["slot"], SLOT_1330.isoformat())
        self.assertTrue(memory["delayed_by"].startswith("options lane busy"))
        self.assertGreaterEqual(memory["start_delay_seconds"], 330)

    def test_restart_adopts_the_running_lane_instead_of_starting_a_duplicate(self):
        first = self.scheduler()
        self.now = SLOT_1045
        first.tick()
        # A live pid: the options run outlives the scheduler.
        run = first.state["active"]["options"]
        run["pid"] = os.getpid()
        first.save(self.now, stopped=True)

        # Real runs lead their own session; model what ps reports for this one.
        def identity(pid):
            if pid != run["pid"]:
                return None
            return SLOT_1045, pid, "Ss", "py " + " ".join(run["command"])

        second = self.scheduler()
        self.now += timedelta(minutes=2)
        with patch.object(scheduler_module, "process_identity", identity):
            self.assertNotIn("options", second.tick())
        self.assertIn("options", second.state["active"])
        # The snapshot is published before the runner commits the whole lane result.
        captured = SLOT_1045 + timedelta(seconds=20)
        self.snapshot_success(captured)
        self.lane_result(run, LANE_STEPS, exit_code=0)
        with patch.object(scheduler_module, "pid_alive", return_value=False):
            launches = self.tick_until(second, SLOT_1045 + timedelta(minutes=44))
        self.assertFalse([l for l in launches if l[1] == "options"])
        self.assertNotIn("options", second.state["active"])
        self.assertEqual(second.state["runs"][-1]["exit"], 0)
        self.assert_options_status("ok", "current", True, captured, LANE_STEPS)

    def lane_result(self, run, completed_steps, *, exit_code):
        details = {
            step: {
                "status": "ok",
                "started_at": run["started_at"],
                "finished_at": self.now.isoformat(),
            }
            for step in completed_steps
        }
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {
                    "last_success": {step: self.now.isoformat() for step in details},
                    "step_details": details,
                    "focused_runs": {
                        "fast_options": {
                            "pid": run["pid"],
                            "started_at": run["started_at"],
                            "finished_at": self.now.isoformat(),
                            "exit": exit_code,
                            "step_details": details,
                        }
                    },
                }
            )
        )

    def assert_options_status(self, result, state, received, captured, completed_steps):
        report = json.loads((self.root / "reports/source_status.json").read_text())
        options = next(s for s in report["sources"] if s["id"] == "options")
        self.assertEqual(options["scheduler"]["last_result"], result)
        self.assertEqual(options["schedule"]["state"], state)
        self.assertIs(options["schedule"]["received"], received)
        self.assertEqual(at(options["latest_observation"]), captured)
        self.assertFalse(options["running"])
        self.assertEqual(
            {job["job"]: job["status"] for job in options["jobs"]},
            {step: "ok" if step in completed_steps else None for step in LANE_STEPS},
        )

    def restart_after_interruption(self, completed_steps, *, captured=None):
        self.now = SLOT_1045
        first = self.scheduler()
        self.assertIn("options", first.tick())
        run = first.state["active"]["options"]
        self.now += timedelta(minutes=2)
        if captured is not None:
            self.snapshot_success(captured)
        if completed_steps:
            self.lane_result(run, completed_steps, exit_code=None)
        second = self.scheduler()
        with patch.object(scheduler_module, "pid_alive", return_value=False):
            self.assertNotIn("options", second.tick())
        self.assertEqual(second.state["runs"][-1]["lane"], "options")
        self.assertIsNone(second.state["runs"][-1]["exit"])
        self.assertIn(
            "before completing all steps" if completed_steps else "exited None",
            second.state["sources"]["options"]["detail"],
        )
        return second

    def test_restart_recovers_unfinished_settlement_and_catalog_after_snapshot(self):
        captured = SLOT_1045 + timedelta(seconds=20)
        second = self.restart_after_interruption((SNAPSHOT_STEP,), captured=captured)
        self.assert_options_status("failed", "failed", True, captured, (SNAPSHOT_STEP,))

        self.now = SLOT_1045 + timedelta(minutes=15)
        self.assertIn("options", second.tick())
        self.assertEqual(
            self.lane_process("options").command[3:],
            ["--lane=options", *(f"--only={job}" for job in LANE_JOBS)],
        )
        run = second.state["active"]["options"]
        self.now += timedelta(minutes=1)
        self.lane_result(run, LANE_STEPS, exit_code=0)
        self.lane_process("options").code = 0
        self.assertNotIn("options", second.tick())
        self.assert_options_status("ok", "current", True, captured, LANE_STEPS)
        self.now = SLOT_1045 + timedelta(minutes=30)
        self.assertNotIn("options", second.tick())

    def test_restart_recovers_a_published_snapshot_with_no_tier_result(self):
        captured = SLOT_1045 + timedelta(seconds=20)
        second = self.restart_after_interruption((), captured=captured)
        self.assert_options_status("failed", "failed", True, captured, ())
        self.now = SLOT_1045 + timedelta(minutes=15)
        self.assertIn("options", second.tick())

    def test_recovery_remains_due_if_broker_preflight_skips_the_retry(self):
        captured = SLOT_1045 + timedelta(seconds=20)
        second = self.restart_after_interruption((SNAPSHOT_STEP,), captured=captured)
        self.now = SLOT_1045 + timedelta(minutes=15)
        self.assertIn("options", second.tick())

        reason = "IBKR TWS/Gateway not reachable"
        finished = (self.now + timedelta(seconds=10)).isoformat()
        details = {
            step: {"status": "skipped", "reason": reason, "finished_at": finished}
            for step in LANE_STEPS
        }
        (self.root / "state/sync_status.json").write_text(
            json.dumps({"step_details": details})
        )
        self.lane_process("options").code = 0
        self.now += timedelta(seconds=10)
        self.assertNotIn("options", second.tick())

        report = json.loads((self.root / "reports/source_status.json").read_text())
        options = next(s for s in report["sources"] if s["id"] == "options")
        self.assertEqual(options["scheduler"]["last_result"], "skipped")
        self.assertEqual(options["scheduler"]["detail"], reason)
        self.assertIs(options["schedule"]["received"], True)
        self.assertEqual(options["schedule"]["state"], "failed")
        self.now = SLOT_1045 + timedelta(minutes=30)
        self.assertIn("options", second.tick())

    def test_restart_retries_snapshot_when_the_interrupted_run_did_not_commit(self):
        second = self.restart_after_interruption(())
        self.assert_options_status(
            "failed", "failed", False, SLOT_0800 + timedelta(minutes=5), ()
        )

        self.now = SLOT_1045 + timedelta(minutes=15)
        self.assertIn("options", second.tick())
        self.assertIn("--only=options:snapshot", self.lane_process("options").command)
        self.assertEqual(second.state["sources"]["options"]["attempts"], 2)

    def test_failed_lane_run_retries_in_its_window_and_never_blocks_the_next_slot(self):
        scheduler = self.scheduler()
        self.now = SLOT_1045
        scheduler.tick()
        details = {
            SNAPSHOT_STEP: {
                "status": "failed",
                "started_at": SLOT_1045.isoformat(),
                "reason": "exit 1: boom",
            }
        }
        (self.root / "state/sync_status.json").write_text(
            json.dumps({"step_details": details})
        )
        self.lane_process("options").code = 1
        launches = self.tick_until(scheduler, at("2026-11-11T16:31:00+00:00"))
        retries = [moment for moment, lane, _ in launches if lane == "options"]
        self.assertEqual(
            scheduler.state["sources"]["options"]["last_result"], "running"
        )
        self.assertEqual(
            retries, [SLOT_1045 + timedelta(minutes=15)]
        )  # back-off 15 min; this run hangs till 16:31
        self.lane_process("options").code = 1
        launches = self.tick_until(scheduler, SLOT_1330 + timedelta(seconds=30))
        report = json.loads((self.root / "reports/source_status.json").read_text())
        options = next(s for s in report["sources"] if s["id"] == "options")
        self.assertEqual(
            [l[0] for l in launches if l[1] == "options"], [SLOT_1330]
        )  # window passed: missed, no replay
        self.assertEqual(
            scheduler.state["sources"]["options"]["attempts"], 1
        )  # new slot, new count
        self.assertEqual(options["schedule"]["cycle"], SLOT_1330.isoformat())

    def test_missed_window_is_reported_and_not_replayed(self):
        scheduler = self.scheduler()
        self.now = SLOT_1045 + timedelta(
            minutes=46
        )  # 16:31: the scheduler was down for the whole window
        self.assertNotIn("options", scheduler.tick())
        report = json.loads((self.root / "reports/source_status.json").read_text())
        decision = next(s for s in report["sources"] if s["id"] == "options")[
            "schedule"
        ]
        self.assertEqual(
            (decision["state"], decision["next_attempt_at"]),
            ("missed", SLOT_1330.isoformat()),
        )

    def test_tws_unreachable_is_skipped_with_its_reason_and_retries_are_bounded(self):
        scheduler = self.scheduler()
        self.now = SLOT_1045 - timedelta(seconds=10)
        reason = "IBKR TWS/Gateway not reachable at tws.example:7496 (TimeoutError: no answer in 3 s)"
        launches = []
        while self.now < SLOT_1045 + timedelta(minutes=50):
            self.now += timedelta(seconds=30)
            due = scheduler.tick()
            if "options" in due:
                launches.append(self.now)
                (self.root / "state/sync_status.json").write_text(
                    json.dumps(
                        {
                            "step_details": {
                                step: {
                                    "status": "skipped",
                                    "started_at": None,
                                    "reason": reason,
                                }
                                for step in LANE_STEPS
                            }
                        }
                    )
                )
                self.lane_process("options").code = 0
        memory = scheduler.state["sources"]["options"]
        self.assertEqual((memory["last_result"], memory["detail"]), ("skipped", reason))
        self.assertEqual(
            [moment - SLOT_1045 for moment in launches],
            [
                timedelta(seconds=20),
                timedelta(minutes=15, seconds=20),
                timedelta(minutes=30, seconds=20),
            ],
        )
        report = json.loads((self.root / "reports/source_status.json").read_text())
        self.assertEqual(
            next(s for s in report["sources"] if s["id"] == "options")["schedule"][
                "state"
            ],
            "missed",
        )

    def test_cme_holiday_has_no_slot(self):
        scheduler = self.scheduler()
        self.now = at("2026-11-26T12:00:00+00:00")  # Thanksgiving
        launches = self.tick_until(
            scheduler, at("2026-11-26T20:00:00+00:00"), step=timedelta(minutes=5)
        )
        self.assertFalse([l for l in launches if l[1] == "options"])
        report = json.loads((self.root / "reports/source_status.json").read_text())
        decision = next(s for s in report["sources"] if s["id"] == "options")[
            "schedule"
        ]
        self.assertEqual(
            decision["next_release"], at("2026-11-27T13:00:00+00:00").isoformat()
        )

    def test_no_attempt_starts_after_the_last_window_closes_before_tws_shutdown(self):
        scheduler = self.scheduler()
        self.snapshot_success(SLOT_1045 + timedelta(minutes=1))
        self.now = at(
            "2026-11-11T19:10:00+00:00"
        )  # 14:10 New York: latest_start, TWS host off at 14:30
        launches = self.tick_until(
            scheduler, at("2026-11-12T12:55:00+00:00"), step=timedelta(minutes=5)
        )
        self.assertFalse([l for l in launches if l[1] == "options"])

    def test_market_data_lane_starts_while_fast_tier_is_blocked_on_assessment(self):
        """Reconstructs Nov 13: ibkr_futures_history due while fast tier holds its lock running assessment."""
        history_source = {
            "id": "ibkr_futures_history",
            "name": "CL bars",
            "tier": "fast",
            "lane": "market_data",
            "jobs": ["options:futures-history"],
            "stages": [],
            "catalog": [],
            "providers": [],
            "schedule": {"kind": "interval", "hours": 0.25},
        }
        # Rebuild config with the market_data source added.
        config = json.loads((self.root / "config/data_sources.json").read_text())
        config["sources"].append(history_source)
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        source_status._cache.clear()
        scheduler = self.scheduler()
        # Seed a recent success so ibkr_futures_history is not immediately due.
        scheduler.state["sources"]["ibkr_futures_history"] = {
            "cycle": "interval",
            "attempts": 0,
            "last_result": "ok",
            "last_attempt_at": self.now.isoformat(),
        }
        # Fast tier starts (gulf_disruptions is due and has a long assessment stage).
        self.assertEqual(sorted(scheduler.tick()), ["fast"])
        self.assertIn("fast", scheduler.state["active"])
        # 15 min later: ibkr_futures_history becomes due while the fast tier is still running.
        self.now += timedelta(minutes=15, seconds=1)
        due = scheduler.tick()
        self.assertIn(
            "market_data", due
        )  # starts in its own lane despite the busy fast tier
        self.assertNotIn("fast", due)  # fast tier still running; not duplicated
        self.assertEqual(set(scheduler.state["active"]), {"fast", "market_data"})
        cmd = self.lane_process("market_data").command
        self.assertIn("--lane=market_data", cmd)
        self.assertIn("--only=options:futures-history", cmd)

    def test_unrelated_fast_sources_still_run_as_one_fast_run(self):
        scheduler = self.scheduler()
        due = scheduler.tick()
        self.assertEqual(sorted(s["id"] for s in due["fast"]), ["gulf_disruptions"])
        command = self.lane_process("fast").command
        self.assertEqual(command[1:3], ["-m", "scripts.sync_fast"])
        self.assertIn("--stage=assessment/prepare.py", command)
        self.processes[-1].code = 0
        self.now += timedelta(hours=3, minutes=1)
        self.assertEqual(sorted(s["id"] for s in scheduler.tick()["fast"]), ["nga"])

    def test_runs_written_before_lanes_are_still_reaped(self):
        scheduler = self.scheduler()
        scheduler.state["active"]["slow"] = dict(
            pid=2**22 + 54321, sources=["nga"], started_at=self.now.isoformat()
        )
        scheduler.reap(self.now)
        self.assertEqual(scheduler.state["runs"][-1]["tier"], "slow")
        self.assertNotIn("slow", scheduler.state["active"])


class LaneTierTests(unittest.TestCase):
    def test_preflight_skip_does_not_reopen_a_completed_window(self):
        captured = SLOT_1045 + timedelta(seconds=20)
        due = source_status.evaluate(
            OPTIONS_SOURCE,
            SLOT_1045 + timedelta(minutes=16),
            latest=captured.isoformat(),
            last_success=SLOT_1045 + timedelta(minutes=2),
            memory={
                "cycle": SLOT_1045.isoformat(),
                "last_result": "skipped",
                "last_attempt_at": (SLOT_1045 + timedelta(minutes=15)).isoformat(),
                "attempts": 2,
            },
        )
        self.assertIs(due["received"], True)
        self.assertEqual(due["state"], "current")
        self.assertEqual(due["next_attempt_at"], SLOT_1330.isoformat())

    def test_lane_accepts_only_ibkr_steps(self):
        tier = lane_tier(focus(FAST, LANE_JOBS), "options")
        self.assertEqual(
            (tier.run_name, tier.lane, tier.name), ("fast_options", "options", "fast")
        )
        self.assertEqual(tier.options[0].key, SNAPSHOT_STEP)
        self.assertEqual(FAST.run_name, "fast")
        for jobs, stages in (
            (["options:snapshot", "fast:nga"], []),
            (["options:snapshot"], ["assessment/prepare.py"]),
            (["eia/90_sync_all_eia.py"], []),
        ):
            with self.subTest(jobs=jobs, stages=stages), self.assertRaises(ValueError):
                lane_tier(focus(FAST, jobs, stages), "options")
        with self.assertRaises(ValueError):
            lane_tier(FAST, "options")  # not focused
        existing = ("options", "market_data", "assessment")
        self.assertEqual(
            {name: LANES[name] for name in existing}, dict.fromkeys(existing, "fast")
        )
        # The assessment lane runs assessment/prepare.py alone: no IBKR step, collector or other stage.
        lane_tier(focus(FAST, [], ["assessment/prepare.py"]), "assessment")
        for jobs, stages in (
            (["options:futures-history"], ["assessment/prepare.py"]),
            (["fast:nga"], ["assessment/prepare.py"]),
            ([], ["assessment/prepare.py", "market_signals/sync.py"]),
            ([], ["market_signals/sync.py"]),
        ):
            with self.assertRaises(ValueError):
                lane_tier(focus(FAST, jobs, stages), "assessment")
        with self.assertRaises(ValueError):
            lane_tier(focus(FAST, [], ["assessment/prepare.py"]), "market_data")

    def test_production_options_source_is_in_the_lane(self):
        source = next(
            s for s in source_status.load_sources(ROOT) if s["id"] == "options"
        )
        self.assertEqual(source["lane"], "options")
        lane_tier(
            focus(FAST, source["jobs"], source["stages"], source["catalog"]), "options"
        )  # raises if not allowed

    def test_market_data_sources_are_in_their_lane_and_have_no_stages(self):
        sources = {s["id"]: s for s in source_status.load_sources(ROOT)}
        for sid in ("ibkr_futures_history", "ibkr_equities"):
            self.assertEqual(sources[sid]["lane"], "market_data", f"{sid} lane")
            self.assertEqual(
                sources[sid]["stages"], [], f"{sid} stages must be empty for the lane"
            )
            # Must be valid lane runs (pure IBKR options steps, no collection or stages).
            lane_tier(
                focus(
                    FAST,
                    sources[sid]["jobs"],
                    sources[sid]["stages"],
                    sources[sid]["catalog"],
                ),
                "market_data",
            )


class LaneRunnerTests(unittest.TestCase):
    """The lane's lock is its own: a fast run (or a shared assessment stage) holding its locks cannot stop it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.status = Path(self.temp.name) / "sync_status.json"
        self.calls = []
        for target in (
            patch("builtins.print"),
            patch("sys.stdout", new_callable=io.StringIO),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch(
                "backend.orchestration.runner.ibkr_reachable", return_value=(True, "")
            ),
            patch("backend.orchestration.runner.record_snapshot_skip"),
            patch.dict("os.environ", {"SR_SYNC_STATUS_PATH": str(self.status)}),
        ):
            target.start()
            self.addCleanup(target.stop)
        self.tier = lane_tier(focus(FAST, LANE_JOBS), "options")

    def subprocess_run(self, args, cwd, **kwargs):
        self.calls.append(" ".join([kwargs["env"]["SR_STEP"].split()[0], *args[3:]]))
        return SimpleNamespace(returncode=0)

    def run_lane(self):
        with patch("subprocess.run", side_effect=self.subprocess_run):
            return runner.run_tier(self.tier)

    def test_lane_runs_while_fast_tier_and_assessment_stage_are_locked(self):
        with (
            run_locks.flock("sync_fast") as fast,
            run_locks.flock("sync_stage_assessment_prepare_py") as stage,
        ):
            self.assertTrue(fast and stage)
            self.assertEqual(self.run_lane(), 0)
            self.assertTrue(run_locks.lock_held("sync_fast"))
        self.assertEqual(
            self.calls,
            list(LANE_STEPS),
        )
        status = json.loads(self.status.read_text())
        self.assertEqual(status["step_details"][SNAPSHOT_STEP]["tier"], "fast")
        self.assertIn("fast_options", status["focused_runs"])
        self.assertEqual(status["running"], {})
        progress = json.loads(
            (self.status.parent / "sync_progress_fast_options.json").read_text()
        )
        self.assertTrue(progress["finished_at"])

    def test_second_lane_run_is_refused(self):
        with run_locks.flock("sync_fast_options"):
            self.assertEqual(self.run_lane(), LOCK_BUSY)
        self.assertEqual(self.calls, [])

    def test_lane_run_shows_as_running_beside_the_fast_tier(self):
        seen = {}

        def record(args, cwd, **kwargs):
            seen.update(json.loads(self.status.read_text())["running"])
            return SimpleNamespace(returncode=0)

        with run_locks.flock("sync_fast"):
            previous = {"running": {"fast": "2026-11-11T14:34:57+00:00"}}
            self.status.write_text(json.dumps(previous))
            with patch("subprocess.run", side_effect=record):
                runner.run_tier(self.tier)
            self.assertEqual(
                json.loads(self.status.read_text())["running"],
                {"fast": "2026-11-11T14:34:57+00:00"},
            )
        self.assertEqual(set(seen), {"fast", "fast_options"})


class MarketDataLockTests(unittest.TestCase):
    """Snapshot (<= 90 lines) and futures curves (<= 40) never stream together: the account has 100 lines."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.t = [0.0]

    def sleep(self, seconds):
        self.t[0] += seconds

    def clock(self):
        return self.t[0]

    def held_by_other(self, job="futures curves"):
        """Hold the lines through a separate open file (another process, as far as flock is concerned)."""
        path = self.root / market_data_lock.LOCK
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a+")
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.write(
            json.dumps(dict(job=job, pid=4242, since="2026-11-11T15:45:00+00:00"))
        )
        handle.flush()
        self.addCleanup(handle.close)
        return handle

    def test_waits_then_reports_the_holder(self):
        self.held_by_other()
        with market_data_lock.hold(
            self.root, "CL options snapshot", 360, sleep=self.sleep, clock=self.clock
        ) as lines:
            self.assertFalse(lines.acquired)
            self.assertEqual(lines.waited_seconds, 360)
            self.assertEqual(
                lines.describe(),
                "futures curves (pid 4242, since 2026-11-11T15:45:00+00:00)",
            )

    def test_released_lines_are_taken_and_the_holder_cleared(self):
        handle = self.held_by_other()

        def release_after_a_minute(seconds):
            self.sleep(seconds)
            if self.t[0] >= 60:
                fcntl.flock(handle, fcntl.LOCK_UN)

        with market_data_lock.hold(
            self.root,
            "CL options snapshot",
            360,
            sleep=release_after_a_minute,
            clock=self.clock,
        ) as lines:
            self.assertTrue(lines.acquired)
            self.assertEqual(lines.waited_seconds, 60)
            holder = json.loads((self.root / market_data_lock.LOCK).read_text())
            self.assertEqual(
                (holder["job"], holder["pid"]), ("CL options snapshot", os.getpid())
            )
            # A futures run now defers at once instead of exceeding the line limit.
            with market_data_lock.hold(self.root, "futures curves") as other:
                self.assertFalse(other.acquired)
                self.assertEqual(other.holder["job"], "CL options snapshot")
        self.assertEqual((self.root / market_data_lock.LOCK).read_text(), "")

    def test_futures_job_defers_while_a_snapshot_streams(self):
        shutil.copytree(
            ROOT / "config",
            self.root / "config",
            ignore=shutil.ignore_patterns("*.local*"),
        )
        self.held_by_other("CL options snapshot")
        import scripts.sync_options as sync_options

        args = Namespace(if_due=False, dry_run=False, no_prepare=True)

        def never(**kwargs):
            raise AssertionError("IBKR must not be contacted while the lines are taken")

        out = sync_options.run_futures(
            args, {"ibkr": {"client_id": 61}}, "FUTURES", None, never, self.root
        )
        self.assertEqual(out["status"], "not_due")
        self.assertIn(
            "deferred: IBKR market-data lines in use by CL options snapshot",
            out["reason"],
        )


class LanePipelineTests(unittest.TestCase):
    """sync_options.py --job snapshot --if-due under the production cadence (08:00 / 10:45 / 13:30 ET)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(":memory:")
        self.addCleanup(self.store.close)
        self.config = options_config()
        production = json.loads((ROOT / "config/options.json").read_text())["pipeline"]
        self.config["pipeline"] = dict(
            self.config.get("pipeline", {}), cadence=production["cadence"]
        )
        self.t = [0.0]

    def sleep(self, seconds):
        self.t[0] += seconds

    def run_job(self, factory, now):
        return pipeline.run_pipeline(
            lambda **kw: factory(),
            self.store,
            self.config,
            "CL",
            root=self.root,
            if_due=True,
            now=now,
            sleep=self.sleep,
            rate_refresh=lambda name: None,
            lock_clock=lambda: self.t[0],
        )

    def test_windows_are_the_production_slots(self):
        settings = pipeline.schedule_settings(self.config)
        self.assertEqual(
            [(w["start"], w["end"]) for w in settings["windows"]],
            [("08:00", "08:45"), ("10:45", "11:30"), ("13:30", "14:10")],
        )

    def test_wait_for_busy_lines_stops_at_the_window_end(self):
        MarketDataLockTests.held_by_other(
            SimpleNamespace(root=self.root, addCleanup=self.addCleanup)
        )

        def never():
            raise AssertionError("IBKR must not be contacted")

        now = at(
            "2026-11-11T19:08:00+00:00"
        )  # 14:08 New York, two minutes before latest_start
        out = self.run_job(never, now)
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["market_data_wait_seconds"], 120)
        self.assertIn(
            "IBKR market-data lines still held by futures curves", out["error"]
        )
        self.assertIn("(window closed)", out["error"])
        self.assertEqual(out["scheduled_at"], "2026-11-11T18:30:00.000Z")
        state = json.loads((self.root / "state/options_pipeline_CL.json").read_text())
        self.assertEqual(
            state["last_attempt"]["blocked_by"],
            "futures curves (pid 4242, since 2026-11-11T15:45:00+00:00)",
        )
        self.assertIsNone(state["last_success"])
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM option_snapshot_runs")
            .fetchone()[0],
            0,
        )

    def test_failed_collection_leaves_no_usable_snapshot_so_the_window_is_retried(self):
        now = SLOT_1045 + timedelta(minutes=1)
        out = self.run_job(ClosedGateway, now)
        self.assertEqual(out["status"], "failed")
        settings = pipeline.schedule_settings(self.config)
        window = pipeline.current_window(settings, now)
        self.assertIsNone(
            pipeline.window_snapshot(OneShot(self.store), "CL", window[1], window[2])
        )
        retry = self.run_job(FakeGateway, now + timedelta(minutes=15))
        self.assertIn(retry["status"], ("ok", "partial"))
        again = self.run_job(
            lambda: self.fail("a collected window is not collected twice"),
            now + timedelta(minutes=30),
        )
        self.assertEqual(again["status"], "not_due")

    def test_committed_snapshot_recovers_missing_status_without_accessing_gateway(self):
        previous = self.run_job(FakeGateway, SLOT_0800)
        self.assertIn(previous["status"], ("ok", "partial"))
        state_path = self.root / "state/options_pipeline_CL.json"
        previous_state = state_path.read_text()

        # The collector committed its snapshot before the pipeline could publish status.
        with patch.object(pipeline, "_finish", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_job(FakeGateway, SLOT_1045)
        self.assertEqual(state_path.read_text(), previous_state)
        window = pipeline.current_window(
            pipeline.schedule_settings(self.config), SLOT_1045
        )
        committed = pipeline.window_snapshot(
            OneShot(self.store), "CL", window[1], window[2]
        )
        self.assertIsNotNone(committed)
        later_attempt = {
            "status": "failed",
            "started_at": pipeline.iso(SLOT_1045 + timedelta(minutes=10)),
        }
        state = json.loads(previous_state)
        state["last_attempt"] = later_attempt
        state_path.write_text(json.dumps(state))

        result = self.run_job(
            lambda: self.fail(
                "a committed snapshot must not request broker data again"
            ),
            SLOT_1045 + timedelta(minutes=15),
        )
        self.assertEqual(result["status"], "not_due")
        state = json.loads(state_path.read_text())
        self.assertEqual(state["last_attempt"], later_attempt)
        recovered = state["last_success"]
        self.assertEqual(recovered["run_id"], committed["id"])
        self.assertEqual(at(recovered["started_at"]), SLOT_1045)
        self.assertEqual(recovered["finished_at"], committed["finished_at"])
        self.assertEqual(recovered["status"], committed["status"])

    def test_interrupted_in_progress_snapshot_is_captured_on_retry(self):
        interrupted = self.store.start_run(
            "CL", "NYMEX", pipeline.iso(SLOT_1045), "2026-11-11", {}, "live", 1
        )
        window = pipeline.current_window(
            pipeline.schedule_settings(self.config), SLOT_1045
        )
        self.assertIsNone(
            pipeline.window_snapshot(OneShot(self.store), "CL", window[1], window[2])
        )
        retry = self.run_job(FakeGateway, SLOT_1045 + timedelta(minutes=15))
        self.assertIn(retry["status"], ("ok", "partial"))
        self.assertNotEqual(retry["run_id"], interrupted)
        self.assertEqual(
            pipeline.window_snapshot(OneShot(self.store), "CL", window[1], window[2])[
                "id"
            ],
            retry["run_id"],
        )

    def test_history_entry_carries_slot_timing(self):
        from backend.markets.options import sync_history

        out = self.run_job(FakeGateway, SLOT_1045 + timedelta(seconds=40))
        entry = sync_history.summary_entry(out, "scheduled")
        self.assertEqual(
            (
                entry["scheduled_at"],
                entry["start_delay_seconds"],
                entry["market_data_wait_seconds"],
            ),
            ("2026-11-11T15:45:00.000Z", 40, 0.0),
        )


class ConcurrencyTests(unittest.TestCase):
    """The lane's snapshot writes beside other writers of the same options database (caches, imports): a second
    writer waits for the first (storage lock) instead of failing, and readers see only committed rows."""

    def test_writers_wait_for_each_other_instead_of_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "options.sqlite3"
            writer, other = OptionsStore(path), OptionsStore(path)
            try:
                with writer.write() as db:
                    db.execute("CREATE TABLE probe (n INTEGER)")
                started, release = threading.Event(), threading.Event()

                def long_transaction():
                    with writer.write(priority="bulk") as db:
                        db.execute("INSERT INTO probe VALUES (1)")
                        started.set()
                        release.wait(5)
                        time.sleep(0.3)

                thread = threading.Thread(target=long_transaction)
                thread.start()
                started.wait()
                release.set()
                with other.write(
                    priority="urgent"
                ) as db:  # waits for the bulk transaction, then commits
                    db.execute("INSERT INTO probe VALUES (2)")
                thread.join()
                self.assertEqual(
                    sorted(
                        r[0] for r in OneShot(writer).execute("SELECT n FROM probe")
                    ),
                    [1, 2],
                )
            finally:
                writer.close()
                other.close()


if __name__ == "__main__":
    unittest.main()


import scripts.sync_options as sync_options  # noqa: E402


class BoundedPricingPublishTests(unittest.TestCase):
    """The futures job's republish of /pricing cannot turn a committed capture into a job timeout (2026-12-07)."""

    def test_overrunning_republish_is_deferred_not_fatal(self):
        import subprocess
        from unittest.mock import patch

        root = sync_options.ROOT
        with patch(
            "subprocess.run", side_effect=subprocess.TimeoutExpired("pricing", 1)
        ):
            out = sync_options._bounded_pricing_publish(root, seconds=1)
        self.assertIn("publish_deferred", out)
        self.assertNotIn("publish_error", out)

    def test_failed_republish_is_reported(self):
        import subprocess
        from unittest.mock import patch

        root = sync_options.ROOT
        failed = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="Traceback\nLockTimeout: busy"
        )
        with patch("subprocess.run", return_value=failed):
            out = sync_options._bounded_pricing_publish(root, seconds=1)
        self.assertEqual(
            out["publish_error"], "pricing republish exit 1: LockTimeout: busy"
        )


def test_private_broker_window_tracks_ljubljana_through_us_dst_mismatch(tmp_path):
    from datetime import UTC, datetime

    from backend.markets.options.availability import FILE, availability_status

    path = tmp_path / FILE
    path.parent.mkdir()
    path.write_text(
        '{"timezone":"Europe/Ljubljana","start":"06:00","end":"20:00","weekdays":[0,1,2,3,4]}'
    )
    before = availability_status(tmp_path, datetime(2026, 12, 14, 4, 59, tzinfo=UTC))
    assert before["expected_offline"]
    assert before["available_from"] == "2026-12-14T05:00:00+00:00"
    during = availability_status(tmp_path, datetime(2026, 10, 26, 17, 59, tzinfo=UTC))
    assert not during["expected_offline"]
    assert during["available_until"] == "2026-10-26T19:00:00+00:00"
    friday_close = availability_status(tmp_path, datetime(2026, 12, 18, 19, tzinfo=UTC))
    assert friday_close["expected_offline"]
    assert friday_close["available_from"] == "2026-12-21T05:00:00+00:00"
