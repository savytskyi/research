"""Pending assessment work is coalesced, survives restarts and is always processed (analytics/assessment/work_queue.py).

Simulated clocks and fake processes: nothing waits on real time or starts a collector or assessment."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.analytics.assessment import work_queue as queue
from backend.orchestration import source_status
from backend.orchestration.scheduler import Scheduler
from backend.orchestration.tiers import FAST, LANES, focus, lane_tier

UTC = timezone.utc
T0 = datetime(2026, 11, 16, 12, 0, tzinfo=UTC)
PRIORITY = {"eia_weekly", "opec", "cftc_cot", "ice_cot"}


def src(sid, *, stages=("assessment/prepare.py",), priority=False, hours=6):
    source = {
        "id": sid,
        "name": sid,
        "tier": "fast",
        "release": "x",
        "jobs": [f"fast:{sid}"],
        "stages": list(stages),
        "catalog": [],
        "providers": [],
        "schedule": {"kind": "interval", "hours": hours},
    }
    if priority:
        source["assessment_priority"] = True
    return source


class Process:
    def __init__(self, command, pid):
        self.command, self.pid, self.code = command, pid, None

    def poll(self):
        return self.code


def _request_many(root, tier, count):
    """One tier's runs recording requests (a separate process, as the scheduler launches them)."""
    import os

    os.environ.pop("SR_SYNC_STATUS_PATH", None)
    os.environ.pop("SR_ASSESSMENT_PENDING_PATH", None)
    for i in range(count):
        queue.request(Path(root), sources=[f"{tier}_{i}"], run=tier)


class QueueUnitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict("os.environ", {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        import os

        os.environ.pop("SR_SYNC_STATUS_PATH", None)
        os.environ.pop("SR_ASSESSMENT_PENDING_PATH", None)

    def succeed(self, start, minutes=30):
        started = queue.started(self.root, run="fast_assessment", now=start)
        return queue.finished(
            self.root, started, "ok", now=start + timedelta(minutes=minutes)
        )

    def test_requirement_scenario_updates_inside_the_window_are_processed_without_another_update(
        self,
    ):
        """Assessment at T0; EIA-like ordinary data at T0+10 and Gulf data at T0+20; no update after the window."""
        self.succeed(
            T0 - timedelta(minutes=30), minutes=30
        )  # finished at T0, started T0-30
        queue.request(
            self.root,
            sources=["noaa_weather"],
            run="fast",
            now=T0 + timedelta(minutes=10),
        )
        queue.request(
            self.root,
            sources=["gulf_disruptions"],
            run="fast",
            now=T0 + timedelta(minutes=20),
        )
        state = queue.read(self.root)
        due = queue.due_at(state, PRIORITY, T0 + timedelta(minutes=21))
        self.assertEqual(
            due, T0 - timedelta(minutes=30) + queue.ORDINARY_GAP
        )  # start-to-start window, then due
        self.assertLessEqual(due - (T0 + timedelta(minutes=10)), queue.ORDINARY_GAP)
        # The next assessment starts when due and clears both requests: they were made before it started.
        state = self.succeed(due)
        self.assertEqual(state["requests"], [])
        self.assertIsNone(queue.due_at(state, PRIORITY, due + timedelta(hours=5)))

    def test_tiers_requesting_concurrently_lose_no_request(self):
        """Fast, daily, slow and a manual run record requests at the same time from separate processes, while an
        assessment that started before all of them succeeds: every request survives (file lock + atomic replace)."""
        import multiprocessing

        started = queue.started(
            self.root,
            run="fast_assessment",
            now=datetime.now(UTC) - timedelta(seconds=5),
        )
        context = multiprocessing.get_context("spawn")
        tiers = ("fast", "daily", "slow", "manual")
        workers = [
            context.Process(target=_request_many, args=(str(self.root), tier, 25))
            for tier in tiers
        ]
        for worker in workers:
            worker.start()
        queue.finished(
            self.root, started, "ok"
        )  # races the writers; clears only requests made before it started
        for worker in workers:
            worker.join(60)
            self.assertEqual(worker.exitcode, 0)
        state = queue.read(self.root)
        recorded = {s for r in state["requests"] for s in r["sources"]}
        self.assertEqual(recorded, {f"{tier}_{i}" for tier in tiers for i in range(25)})
        self.assertEqual(state["last_success"]["started_at"], queue._iso(started))

    def test_priority_release_bypasses_the_ordinary_window(self):
        self.succeed(T0)
        queue.request(
            self.root,
            sources=["eia_weekly"],
            run="fast",
            now=T0 + timedelta(minutes=40),
        )
        due = queue.due_at(queue.read(self.root), PRIORITY, T0 + timedelta(minutes=41))
        self.assertEqual(due, T0 + timedelta(minutes=40))

    def test_inputs_changing_during_an_assessment_stay_pending(self):
        queue.request(
            self.root,
            sources=["gulf_disruptions"],
            run="fast",
            now=T0 - timedelta(minutes=5),
        )
        started = queue.started(self.root, run="fast_assessment", now=T0)
        self.assertIsNone(
            queue.due_at(queue.read(self.root), PRIORITY, T0 + timedelta(minutes=1))
        )  # one is running
        queue.request(
            self.root,
            sources=["eia_weekly"],
            run="fast",
            now=T0 + timedelta(minutes=10),
        )
        state = queue.finished(self.root, started, "ok", now=T0 + timedelta(minutes=40))
        self.assertEqual([r["sources"] for r in state["requests"]], [["eia_weekly"]])
        self.assertEqual(
            queue.due_at(state, PRIORITY, T0 + timedelta(minutes=41)),
            T0 + timedelta(minutes=10),
        )

    def test_request_in_the_same_second_after_the_start_is_kept(self):
        started = queue.started(
            self.root, run="x", now=T0 + timedelta(microseconds=100)
        )
        queue.request(
            self.root, sources=["nga"], run="fast", now=T0 + timedelta(microseconds=900)
        )
        state = queue.finished(self.root, started, "ok", now=T0 + timedelta(minutes=20))
        self.assertEqual(len(state["requests"]), 1)

    def test_failure_and_timeout_clear_nothing_and_retry_later(self):
        queue.request(
            self.root,
            sources=["gulf_disruptions"],
            run="fast",
            now=T0 - timedelta(minutes=1),
        )
        for status in ("failed", "timeout"):
            started = queue.started(self.root, run="fast_assessment", now=T0)
            state = queue.finished(
                self.root, started, status, now=T0 + timedelta(minutes=45)
            )
            self.assertEqual(len(state["requests"]), 1)
            self.assertEqual(
                queue.due_at(state, PRIORITY, T0 + timedelta(minutes=46)),
                max(
                    T0 + queue.ORDINARY_GAP,
                    T0 + timedelta(minutes=45) + queue.FAILURE_RETRY,
                ),
            )

    def test_attempt_that_died_while_running_does_not_block_forever(self):
        queue.request(
            self.root, sources=["nga"], run="fast", now=T0 - timedelta(minutes=1)
        )
        queue.started(
            self.root, run="fast_assessment", now=T0
        )  # process killed: finished() never called
        state = queue.read(self.root)
        self.assertIsNone(queue.due_at(state, PRIORITY, T0 + timedelta(minutes=59)))
        self.assertIsNotNone(queue.due_at(state, PRIORITY, T0 + timedelta(hours=3)))

    def test_many_requests_are_bounded_and_never_dropped(self):
        for minute in range(queue.MAX_REQUESTS + 50):
            queue.request(
                self.root,
                sources=[f"s{minute % 7}"],
                run="fast",
                now=T0 + timedelta(minutes=minute),
            )
        state = queue.read(self.root)
        self.assertEqual(len(state["requests"]), queue.MAX_REQUESTS)
        self.assertEqual(
            min(r["at"] for r in state["requests"]), queue._iso(T0)
        )  # oldest age kept for the due time
        self.assertEqual(
            sorted({s for r in state["requests"] for s in r["sources"]}),
            [f"s{i}" for i in range(7)],
        )
        # A run started before the newest request leaves the merged entries that contain later requests.
        started = T0 + timedelta(minutes=100)
        queue.started(self.root, run="x", now=started)
        state = queue.finished(
            self.root, started, "ok", now=started + timedelta(minutes=30)
        )
        self.assertTrue(state["requests"])
        self.assertTrue(
            all(queue._time(r["last_at"]) > started for r in state["requests"])
        )

    def test_unreadable_or_foreign_file_reads_as_empty(self):
        (self.root / "state").mkdir()
        (self.root / queue.PENDING).write_text("{broken")
        self.assertEqual(queue.read(self.root)["requests"], [])
        (self.root / queue.PENDING).write_text(
            json.dumps({"schema": 99, "requests": [{"at": "x"}]})
        )
        self.assertEqual(queue.read(self.root)["requests"], [])


class AssessmentLaneSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("config", "state"):
            (self.root / name).mkdir()
        self.sources = [
            src("gulf_disruptions", stages=("energy/sync.py", "assessment/prepare.py")),
            src("eia_weekly", priority=True, hours=24 * 7),
            src("nga", hours=3),
        ]
        (self.root / "config/data_sources.json").write_text(
            json.dumps(
                {
                    "defaults": {
                        "retry": {"backoff_minutes": [15], "overdue_after_hours": 24}
                    },
                    "sources": self.sources,
                }
            )
        )
        self.processes = []
        self.now = T0
        source_status._cache.clear()
        for target in (
            patch("builtins.print"),
            patch("backend.recovery.track.reconcile_sources"),
        ):
            target.start()
            self.addCleanup(target.stop)
        import os

        for key in ("SR_SYNC_STATUS_PATH", "SR_ASSESSMENT_PENDING_PATH"):
            env = patch.dict("os.environ", {})
            env.start()
            self.addCleanup(env.stop)
            os.environ.pop(key, None)

    def scheduler(self):
        def launcher(command, log_path):
            process = Process(command, 990000 + len(self.processes))
            self.processes.append(process)
            return process

        scheduler = Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=launcher,
            maintenance=False,
        )
        # Every source just succeeded: only the assessment queue can start anything in these tests.
        for source in self.sources:
            scheduler.state["sources"][source["id"]] = {
                "cycle": "interval",
                "attempts": 0,
                "last_result": "ok",
                "last_attempt_at": self.now.isoformat(),
            }
        return scheduler

    def lane_runs(self):
        return [p for p in self.processes if "--lane=assessment" in p.command]

    def finish_lane(self, scheduler, status="ok", minutes=40):
        """The lane run did its work: record it as the runner would, then let the process exit."""
        process = self.lane_runs()[-1]
        started = queue.started(
            self.root, run="fast_assessment", now=self.now - timedelta(minutes=minutes)
        )
        queue.finished(self.root, started, status, now=self.now)
        process.code = 0 if status == "ok" else 1
        return started

    def test_pending_ordinary_work_starts_one_lane_run_when_due_without_further_updates(
        self,
    ):
        queue.started(self.root, run="fast", now=T0 - timedelta(minutes=30))
        queue.finished(self.root, T0 - timedelta(minutes=30), "ok", now=T0)
        queue.request(
            self.root, sources=["nga"], run="fast", now=T0 + timedelta(minutes=10)
        )
        queue.request(
            self.root,
            sources=["gulf_disruptions"],
            run="fast",
            now=T0 + timedelta(minutes=20),
        )
        scheduler = self.scheduler()
        launched_at = None
        while self.now < T0 + timedelta(hours=3) and launched_at is None:
            self.now += timedelta(seconds=30)
            scheduler.tick()
            if self.lane_runs():
                launched_at = self.now
        self.assertIsNotNone(launched_at, "pending work never started")
        self.assertLessEqual(
            launched_at - (T0 - timedelta(minutes=30) + queue.ORDINARY_GAP),
            timedelta(seconds=30),
        )
        command = self.lane_runs()[0].command
        self.assertEqual(
            command[1:],
            [
                "-m",
                "scripts.sync_fast",
                "--lane=assessment",
                "--stage=assessment/prepare.py",
            ],
        )
        # The command is a valid lane run.
        lane_tier(focus(FAST, [], ["assessment/prepare.py"]), "assessment")
        self.assertEqual(LANES["assessment"], "fast")
        # While it runs, further requests and ticks never start a duplicate.
        queue.request(
            self.root,
            sources=["eia_weekly"],
            run="fast",
            now=self.now + timedelta(minutes=1),
        )
        for _ in range(60):
            self.now += timedelta(seconds=30)
            scheduler.tick()
        self.assertEqual(len(self.lane_runs()), 1)
        # It succeeds; the request made during it (priority) starts the next run at once.
        self.finish_lane(scheduler, minutes=30)
        self.now += timedelta(seconds=30)
        scheduler.tick()
        self.assertEqual(len(self.lane_runs()), 2)
        self.lane_runs()[-1].code = 0
        started = queue.started(self.root, run="fast_assessment", now=self.now)
        queue.finished(self.root, started, "ok", now=self.now + timedelta(minutes=30))
        self.now += timedelta(minutes=31)
        scheduler.tick()
        self.assertEqual(scheduler.state["assessment"]["pending"], 0)
        for _ in range(400):  # nothing pending: no more runs
            self.now += timedelta(seconds=30)
            scheduler.tick()
        self.assertEqual(len(self.lane_runs()), 2)

    def test_restart_keeps_pending_work_and_adopts_the_running_lane(self):
        queue.request(
            self.root,
            sources=["gulf_disruptions"],
            run="fast",
            now=T0 - timedelta(minutes=5),
        )
        first = self.scheduler()
        self.now += timedelta(seconds=30)
        first.tick()
        self.assertEqual(len(self.lane_runs()), 1)
        first.save(self.now, stopped=True)
        # New scheduler instance (restart) while the lane process still runs: adopted, no duplicate.
        second = Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=lambda c, l: self.fail("duplicate launch"),
            maintenance=False,
        )
        with patch("backend.orchestration.scheduler.pid_alive", return_value=True):
            for _ in range(20):
                self.now += timedelta(seconds=30)
                second.tick()
        self.assertIn("assessment", second.state["active"])
        # The run died without success: the work stays pending and is retried by the new instance.
        queue.started(
            self.root, run="fast_assessment", now=self.now - timedelta(minutes=45)
        )
        queue.finished(
            self.root, self.now - timedelta(minutes=45), "timeout", now=self.now
        )
        launched = []
        third = Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=lambda c, l: launched.append(c) or Process(c, 1),
            maintenance=False,
        )
        with patch("backend.orchestration.scheduler.pid_alive", return_value=False):
            for _ in range(2 * 120):
                self.now += timedelta(seconds=30)
                third.tick()
                if launched:
                    break
        self.assertEqual(len(launched), 1)
        self.assertGreaterEqual(third.state["assessment"]["pending"], 1)

    def test_dry_run_never_launches_the_lane(self):
        queue.request(self.root, sources=["eia_weekly"], run="fast", now=T0)
        scheduler = self.scheduler()
        scheduler.dry_run = True
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertEqual(self.lane_runs(), [])

    def test_scheduler_launched_runs_carry_the_defer_flag(self):
        captured = {}
        with patch(
            "subprocess.Popen",
            side_effect=lambda *a, **k: captured.update(k) or Process(a[0], 1),
        ):
            Scheduler(self.root, python="py")._popen(
                ["py", "x"], self.root / "logs/x.log"
            )
        self.assertEqual(captured["env"][queue.DEFER_ENV], "1")


if __name__ == "__main__":
    unittest.main()
