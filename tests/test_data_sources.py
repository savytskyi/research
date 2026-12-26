import json
import shutil
import tempfile
import unittest

import pytest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.storage import path_io
from backend.common.common import ROOT
from backend.common.source_hold import set_hold
from backend.orchestration import runner, schedule, source_status
from backend.orchestration.scheduler import Scheduler
from backend.orchestration.source_status import evaluate, load_sources
from backend.orchestration.tiers import FROZEN, STAGES, TIERS, focus, focus_jobs
import backend.storage as storage
from tests.storage_seed import seed_text

UTC = timezone.utc


def at(text):
    return datetime.fromisoformat(text).astimezone(UTC)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.sources = load_sources(ROOT)

    def test_every_source_is_runnable_by_its_tier(self):
        ids = [source["id"] for source in self.sources]
        self.assertEqual(len(ids), len(set(ids)))
        for source in self.sources:
            with self.subTest(source=source["id"]):
                tier = TIERS[source["tier"]]
                focus(
                    tier, source["jobs"], source["stages"], source["catalog"]
                )  # raises for unknown names
                self.assertIn(
                    source["schedule"]["kind"],
                    ("weekly", "daily", "monthly", "windows", "interval", "none"),
                )
                self.assertTrue(source.get("release"))
                probe = source.get("probe", {})
                if (
                    probe.get("kind") == "csv"
                ):  # a stored dataset (DuckDB): no directory exists in a fresh checkout
                    self.assertTrue(
                        path_io.is_dataset_path(ROOT / probe["path"]), probe["path"]
                    )
                elif probe.get("kind") == "json":
                    self.assertTrue(
                        probe["path"].startswith(("state/", "data/", "reports/")),
                        probe["path"],
                    )

    def test_every_tier_job_belongs_to_a_source(self):
        """A job no source lists would never be run by the scheduler."""
        listed = {
            (source["tier"], job)
            for source in self.sources
            for job in source["jobs"] + source["stages"]
        }
        for name, tier in TIERS.items():
            ibkr_steps = {job for job in focus_jobs(tier) if job.startswith("options:")}
            for job in focus_jobs(tier):
                if job.startswith("options:") and (name, "options") in listed:
                    continue  # one IBKR step; the options source runs them all
                if job == "options" and all(
                    (name, step) in listed for step in ibkr_steps
                ):
                    continue  # every IBKR step is run by some source (the options lane runs four of them)
                self.assertIn(
                    (name, job), listed, f"{job} ({name}) is in no data source"
                )
        frozen = {
            job.split(":", 1)[-1]
            for source in self.sources
            if source.get("frozen") and source["id"] not in {"baker_hughes", "opec"}
            for job in source["jobs"] + source["stages"]
        }
        self.assertEqual(frozen, set(FROZEN))

    def test_declared_collectors_resolve_through_focused_runs(self):
        from importlib.util import find_spec

        from backend.common.collector_config import read_config
        from backend.orchestration.tiers import sources_for_run
        from backend.common.job_module import job_module

        config = read_config(ROOT)
        sources = {source["id"]: source for source in self.sources}
        self.assertEqual(len(sources), len(self.sources))
        for job, spec in config["collectors"].items():
            owner = sources[spec["source"]]
            group, script = job.split(":", 1)
            selector = script if group == "step" else job
            with self.subTest(job=job):
                self.assertEqual(owner["jobs"].count(selector), 1)
                bound_sources = sorted(
                    source["id"]
                    for source in self.sources
                    if selector in source["jobs"]
                )
                focused = focus(TIERS[owner["tier"]], jobs=[selector])
                self.assertEqual(sources_for_run(ROOT, focused), bound_sources)
                entry_points = (
                    [script] if group == "step" else [spec["collect"], spec["validate"]]
                )
                for entry_point in entry_points:
                    self.assertIsNotNone(
                        find_spec(job_module(entry_point)), entry_point
                    )

    def test_options_windows_match_the_options_pipeline(self):
        from backend.markets.options.pipeline import schedule_settings

        settings = schedule_settings(
            json.loads((ROOT / "config/options.json").read_text())
        )
        rule = next(
            source["schedule"] for source in self.sources if source["id"] == "options"
        )
        # A window with its own time zone (15:45 Europe/Ljubljana) carries it as a third element in the scheduler rule.
        self.assertEqual(
            [list(w) for w in rule["windows"]],
            [
                [w["start"], w["end"], *([w["timezone"]] if w.get("timezone") else [])]
                for w in settings["windows"]
            ],
        )
        self.assertEqual(rule["timezone"], settings["timezone"])
        self.assertEqual(tuple(rule["weekdays"]), settings["weekdays"])

    def test_stage_names_are_known(self):
        for source in self.sources:
            for stage in source["stages"]:
                self.assertIn(stage, STAGES)


class ScheduleTests(unittest.TestCase):
    EIA = {
        "kind": "weekly",
        "weekday": 2,
        "time": "10:30",
        "timezone": "America/New_York",
        "holiday_delay": True,
        "holiday_time": "11:00",
    }

    def test_weekly_release_and_holiday_delay(self):
        # Ordinary week: Wednesday 2026-10-07 10:30 EDT.
        self.assertEqual(
            schedule.previous_release(self.EIA, at("2026-10-09T00:00:00+00:00")),
            at("2026-10-07T10:30:00-04:00"),
        )
        # Columbus Day (Monday 2026-10-12) moves it to Thursday 11:00.
        self.assertEqual(
            schedule.next_release(self.EIA, at("2026-10-13T00:00:00+00:00")),
            at("2026-10-15T11:00:00-04:00"),
        )
        cot = {
            "kind": "weekly",
            "weekday": 4,
            "time": "15:30",
            "timezone": "America/New_York",
            "holiday_delay": True,
        }
        self.assertEqual(
            schedule.next_release(cot, at("2026-10-13T00:00:00+00:00")),
            at("2026-10-19T15:30:00-04:00"),
        )

    def test_monthly_clamps_weekends_and_skips_months(self):
        rule = {
            "kind": "monthly",
            "day": 20,
            "time": "10:00",
            "timezone": "Asia/Shanghai",
            "skip_months": [2],
        }
        # 2026-06-20 is a Saturday: the release moves to Monday 22nd.
        self.assertEqual(
            schedule.next_release(rule, at("2026-06-01T00:00:00+00:00")),
            at("2026-06-22T10:00:00+08:00"),
        )
        self.assertEqual(
            schedule.next_release(rule, at("2027-01-21T00:00:00+00:00")),
            at("2027-03-22T10:00:00+08:00"),
        )

    def test_windows(self):
        rule = {
            "kind": "windows",
            "timezone": "America/New_York",
            "weekdays": [0, 1, 2, 3, 4],
            "windows": [["07:15", "08:30"], ["11:30", "13:00"]],
        }
        start = schedule.previous_release(rule, at("2026-10-16T12:00:00-04:00"))
        self.assertEqual(start, at("2026-10-16T11:30:00-04:00"))
        self.assertEqual(
            schedule.window_end(rule, start), at("2026-10-16T13:00:00-04:00")
        )
        # Friday afternoon -> Monday morning.
        self.assertEqual(
            schedule.next_release(rule, at("2026-10-16T14:00:00-04:00")),
            at("2026-10-19T07:15:00-04:00"),
        )


def source(**overrides):
    base = dict(
        id="eia_weekly",
        tier="fast",
        jobs=["eia/90_sync_all_eia.py"],
        stages=[],
        catalog=[],
        schedule=ScheduleTests.EIA,
        expect={"max_age_days": 7},
        retry={
            "backoff_minutes": [5, 10],
            "overdue_after_hours": 30,
            "overdue_retry_hours": 12,
        },
    )
    return {**base, **overrides}


class AnalysisStepTests(unittest.TestCase):
    def test_a_failed_shared_stage_is_reported_though_no_source_owns_it(self):
        from backend.orchestration.source_status import analysis_steps

        stage = "petroleum_trade/sync.py --prepare-only"
        trade = source(id="trade", tier="slow", jobs=["x.py"], stages=[stage, "x.py"])
        frozen = source(id="old", tier="slow", jobs=[], stages=[stage], frozen="done")
        record = dict(
            status="timeout",
            finished_at="2026-12-23T21:36:29+00:00",
            reason="timed out after 2h00m00s",
        )
        status = dict(
            step_details={stage: record},
            last_success={stage: "2026-12-23T09:23:27+00:00"},
        )
        [row] = analysis_steps([trade, frozen], status)
        self.assertEqual((row["step"], row["status"]), (stage, "timeout"))
        self.assertEqual(row["sources"], ["trade"])
        status["last_success"][stage] = "2026-12-24T09:00:00+00:00"
        [row] = analysis_steps([trade, frozen], status)
        self.assertEqual((row["status"], row["reason"]), ("ok", None))

    def test_every_shared_stage_is_listed(self):
        from backend.orchestration.source_status import analysis_steps

        listed = {row["step"] for row in analysis_steps(load_sources(ROOT), {})}
        for stage in ("assessment/prepare.py", "trade_mirror/build.py"):
            self.assertIn(stage, listed)
        self.assertIn("events/sync.py --collections-only", listed)


class EvaluateTests(unittest.TestCase):
    RELEASE = at("2026-10-21T10:30:00-04:00")

    def test_received_when_the_expected_week_is_present(self):
        result = evaluate(
            source(),
            self.RELEASE + timedelta(minutes=20),
            latest="2026-10-16",
            last_success=None,
        )
        self.assertEqual(result["state"], "current")
        self.assertEqual(result["expected_from"], "2026-10-14")
        self.assertTrue(result["received"])

    def test_api_weekly_missing_bulletin_requires_manual_entry_even_after_events_sync(
        self,
    ):
        api = next(s for s in load_sources(ROOT) if s["id"] == "api_weekly")
        now = at("2026-12-10T10:00:00-05:00")
        jobs = source_status.job_summary(
            api, {"last_success": {"events/sync.py": now.isoformat()}}, {}
        )
        self.assertIsNone(jobs["last_success"])
        for last_observation, expected_state in (
            (None, "awaiting_entry"),
            ("2026-11-27", "awaiting_entry"),
            ("2026-12-04", "current"),
        ):
            with self.subTest(latest=last_observation):
                result = evaluate(api, now, latest=last_observation, last_success=now)
                self.assertEqual(result["state"], expected_state)
                self.assertEqual(result["received"], expected_state == "current")
                self.assertIsNone(result["next_attempt_at"])
                self.assertIsNotNone(result["next_release"])

    def test_missing_release_is_due_then_retried_with_backoff_then_overdue(self):
        now = self.RELEASE + timedelta(minutes=1)
        first = evaluate(source(), now, latest="2026-10-09", last_success=None)
        self.assertEqual(
            (first["state"], first["next_attempt_at"]), ("due", source_status.iso(now))
        )
        memory = dict(
            cycle=first["cycle"],
            attempts=1,
            last_attempt_at=source_status.iso(now),
            last_result="ok",
        )
        later = evaluate(
            source(),
            now + timedelta(minutes=3),
            latest="2026-10-09",
            last_success=now,
            memory=memory,
        )
        self.assertEqual(later["state"], "awaiting")
        self.assertEqual(
            later["next_attempt_at"], source_status.iso(now + timedelta(minutes=5))
        )
        memory["attempts"] = 4
        late = evaluate(
            source(),
            self.RELEASE + timedelta(hours=31),
            latest="2026-10-09",
            last_success=now,
            memory={
                **memory,
                "last_attempt_at": source_status.iso(
                    self.RELEASE + timedelta(hours=30)
                ),
            },
        )
        self.assertEqual(late["state"], "overdue")
        self.assertEqual(
            late["next_attempt_at"],
            source_status.iso(self.RELEASE + timedelta(hours=42)),
        )

    def test_lock_busy_hold_and_failed_state(self):
        now = self.RELEASE + timedelta(minutes=1)
        cycle = source_status.iso(self.RELEASE)
        held = evaluate(
            source(),
            now,
            latest="2026-10-09",
            last_success=None,
            memory=dict(
                cycle=cycle,
                attempts=0,
                hold_until=source_status.iso(now + timedelta(minutes=5)),
            ),
        )
        self.assertEqual(
            held["next_attempt_at"], source_status.iso(now + timedelta(minutes=5))
        )
        failed = evaluate(
            source(),
            now,
            latest="2026-10-09",
            last_success=None,
            memory=dict(
                cycle=cycle,
                attempts=1,
                last_attempt_at=source_status.iso(now),
                last_result="failed",
            ),
        )
        self.assertEqual(failed["state"], "failed")

    def test_collector_hold_delays_retries_past_the_next_release_but_keeps_the_failure(
        self,
    ):
        daily = source(
            schedule={"kind": "daily", "time": "13:00", "timezone": "UTC"}, expect=None
        )
        now = at("2026-11-15T05:00:00+00:00")
        cycle = source_status.iso(at("2026-11-14T13:00:00+00:00"))
        memory = dict(
            cycle=cycle,
            attempts=6,
            last_attempt_at=source_status.iso(now),
            last_result="failed",
        )
        hold = dict(
            until="2026-11-20T13:53:45+00:00",
            kind="access_restricted",
            reason="HTTP 403 since 2026-10-30",
            set_at="2026-11-15T05:00:00+00:00",
        )
        plain = evaluate(daily, now, latest=None, last_success=None, memory=memory)
        self.assertEqual(
            plain["next_attempt_at"], source_status.iso(now + timedelta(minutes=10))
        )
        held = evaluate(
            daily, now, latest=None, last_success=None, memory=memory, hold=hold
        )
        self.assertEqual(held["next_attempt_at"], "2026-11-20T13:53:45+00:00")
        self.assertEqual(held["state"], "failed")  # the failure stays visible
        self.assertEqual(held["hold"]["kind"], "access_restricted")
        jobs = {"failure": {"at": "2026-11-15T08:00:00+00:00"}, "last_success": None}
        data = {"missing_credentials": [], "records": 0}
        self.assertEqual(
            source_status.health_state(daily, held, data, None, jobs, False),
            "access_restricted",
        )
        self.assertEqual(
            source_status.health_state(
                daily, {**held, "hold": None}, data, None, jobs, False
            ),
            "failed",
        )
        # A hold applies only after a failed/skipped attempt: a successful run is never delayed by a stale file.
        ok = evaluate(
            daily,
            now,
            latest=None,
            last_success=None,
            memory={**memory, "last_result": "ok"},
            hold=hold,
        )
        self.assertIsNone(ok["hold"])
        self.assertNotEqual(ok["next_attempt_at"], hold["until"])
        interval = source(schedule={"kind": "interval", "hours": 3}, expect=None)
        nga = evaluate(
            interval,
            now,
            latest=None,
            last_success=now - timedelta(days=17),
            memory=dict(
                cycle="interval",
                attempts=2,
                last_attempt_at=source_status.iso(now),
                last_result="failed",
            ),
            hold=dict(hold, until="2026-11-15T11:00:00+00:00", kind="upstream_outage"),
        )
        self.assertEqual(
            (nga["state"], nga["next_attempt_at"]),
            ("failed", "2026-11-15T11:00:00+00:00"),
        )

    def test_without_expectation_a_successful_run_after_the_release_counts(self):
        daily = source(
            schedule={"kind": "daily", "time": "06:00", "timezone": "UTC"}, expect=None
        )
        now = at("2026-10-17T09:00:00+00:00")
        self.assertEqual(
            evaluate(
                daily, now, latest=None, last_success=at("2026-10-17T06:20:00+00:00")
            )["state"],
            "current",
        )
        self.assertEqual(
            evaluate(
                daily, now, latest=None, last_success=at("2026-10-16T06:20:00+00:00")
            )["state"],
            "due",
        )

    def test_a_successful_run_does_not_replace_a_missing_observation(self):
        weekly = source(
            schedule={"kind": "daily", "time": "06:00", "timezone": "UTC"},
            expect={"max_age_days": 3},
        )
        decision = evaluate(
            weekly,
            at("2026-10-17T09:00:00+00:00"),
            latest=None,
            last_success=at("2026-10-17T06:20:00+00:00"),
        )
        self.assertFalse(decision["received"])
        self.assertNotEqual(decision["state"], "current")

    def test_a_failed_probe_keeps_the_last_known_observation(self):
        with patch.object(source_status, "probe", side_effect=OSError("busy")):
            latest, basis, _, _ = source_status._observe(
                ROOT,
                source(probe={"kind": "json", "path": "x.json"}),
                {},
                {"latest_observation": "2026-10-09"},
                at("2026-10-17T09:00:00+00:00"),
                True,
            )
        self.assertEqual(latest, "2026-10-09")
        self.assertIn("probe failed", basis)

    def test_interval_and_windows_and_frozen(self):
        interval = source(schedule={"kind": "interval", "hours": 3}, expect=None)
        now = at("2026-10-17T12:00:00+00:00")
        self.assertEqual(
            evaluate(interval, now, latest=None, last_success=now - timedelta(hours=1))[
                "state"
            ],
            "current",
        )
        self.assertEqual(
            evaluate(interval, now, latest=None, last_success=now - timedelta(hours=4))[
                "state"
            ],
            "due",
        )
        windows = source(
            schedule={
                "kind": "windows",
                "timezone": "America/New_York",
                "weekdays": [0, 1, 2, 3, 4],
                "windows": [["07:15", "08:30"]],
            },
            expect={"since_release": True},
        )
        friday = at("2026-10-16T09:00:00-04:00")
        self.assertEqual(
            evaluate(
                windows, friday, latest="2026-10-16T11:20:00+00:00", last_success=None
            )["state"],
            "current",
        )
        self.assertEqual(
            evaluate(
                windows, friday, latest="2026-10-15T11:20:00+00:00", last_success=None
            )["state"],
            "missed",
        )
        self.assertEqual(
            evaluate(source(frozen=True), now, latest=None, last_success=None)["state"],
            "frozen",
        )


class RegressionTests(unittest.TestCase):
    def test_failed_interval_source_backs_off_instead_of_rerunning_every_tick(self):
        interval = source(schedule={"kind": "interval", "hours": 3}, expect=None)
        now = at("2026-10-17T12:00:00+00:00")
        memory = dict(
            cycle="interval",
            attempts=1,
            last_attempt_at=source_status.iso(now),
            last_result="failed",
        )
        result = evaluate(
            interval,
            now + timedelta(seconds=30),
            latest=None,
            last_success=now - timedelta(hours=10),
            memory=memory,
        )
        self.assertEqual(result["state"], "failed")
        self.assertEqual(
            result["next_attempt_at"], source_status.iso(now + timedelta(minutes=5))
        )

    def test_energy_sources_are_judged_by_their_own_provider(self):
        status = {
            "step_details": {
                "energy/sync.py": {
                    "status": "failed",
                    "finished_at": "2026-10-17T10:00:00+00:00",
                    "reason": "exit 1: ENTSOG gas day",
                }
            }
        }
        providers = {
            "GIE": {
                "current_status": "successful_upstream_collection",
                "last_successful_upstream_fetch": "2026-10-17T09:59:00+00:00",
            },
            "ENTSOG": {
                "current_status": "failed",
                "error_reason": "gas day",
                "last_successful_upstream_fetch": "2026-10-16T09:00:00+00:00",
            },
        }
        gie = source_status.job_summary({"jobs": ["energy:GIE"]}, status, providers)
        entsog = source_status.job_summary(
            {"jobs": ["energy:ENTSOG"]}, status, providers
        )
        self.assertIsNone(gie["failure"])
        self.assertEqual(entsog["failure"]["reason"], "gas day")

    def test_stage_only_sources_use_their_stage(self):
        self.assertEqual(
            source_status.source_jobs(
                {"jobs": [], "stages": ["asof/63_sync_vintages.py"]}
            ),
            ["asof/63_sync_vintages.py"],
        )


class EiaSpotPricingTests(unittest.TestCase):
    """The pricing source (pricing/sync.py, EIA RWTC spot) is judged by the spot file alone (2026-11-12 audit:
    IBKR settlements advanced the combined Pricing provider date and EIA spot went uncollected from Nov 4)."""

    def setUp(self):
        self.source = next(s for s in load_sources(ROOT) if s["id"] == "pricing")
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def spot_through(self, *periods):
        path = self.root / "data/clean/eia/pricing_wti_spot.csv"
        rows = "".join(
            f'{p},RWTC,"Cushing, OK WTI Spot Price FOB (Dollars per Barrel)",{v},$/BBL,2026-11-04T19:23:21+00:00\n'
            for p, v in periods
        )
        seed_text(
            path, "period,series,series-description,value,units,first_seen_at\n" + rows
        )

    def decide(self, now, providers):
        latest, basis = source_status.probe(self.root, self.source, providers)
        return (
            latest,
            basis,
            evaluate(self.source, at(now), latest=latest, last_success=None),
        )

    def test_ibkr_settlements_do_not_count_as_the_eia_release(self):
        self.spot_through(
            ("2026-11-02", 100.06), ("2026-11-03", 99.64), ("2026-11-04", "")
        )
        # The combined provider date carries IBKR futures settlements up to the day before.
        providers = {"Pricing": {"latest_observation": "2026-11-11"}}
        latest, basis, result = self.decide("2026-11-12T11:30:00-05:00", providers)
        self.assertEqual(
            (latest, basis), ("2026-11-03", "data/clean/eia/pricing_wti_spot.csv")
        )
        self.assertFalse(result["received"])
        self.assertEqual(result["state"], "due")
        # Once EIA's file reaches the release week, the source is current whatever IBKR reports.
        self.spot_through(("2026-11-03", 99.64), ("2026-11-10", 95.0))
        _, _, result = self.decide("2026-11-12T11:30:00-05:00", {})
        self.assertTrue(result["received"])

    def test_portwatch_is_judged_by_the_ports_dataset(self):
        """2026-11-17: ports failed (data through 11-06) while chokepoints reached 11-15; the combined provider date
        marked PortWatch current and the scheduler stopped retrying until the next weekly release."""
        portwatch = next(s for s in load_sources(ROOT) if s["id"] == "portwatch")
        path = self.root / "data/clean/portwatch_global/current.json"
        path.parent.mkdir(parents=True)
        dates = {
            "ports": {"last_date": "2026-11-06"},
            "chokepoints": {"last_date": "2026-11-15"},
        }
        path.write_text(json.dumps({"dataset_dates": dates}))
        providers = {"portwatch_global": {"latest_observation": "2026-11-15"}}
        latest, _ = source_status.probe(self.root, portwatch, providers)
        self.assertEqual(latest, "2026-11-06")
        result = evaluate(
            portwatch, at("2026-11-17T18:30:00+00:00"), latest=latest, last_success=None
        )
        self.assertFalse(result["received"])
        self.assertEqual(result["state"], "due")

    def test_veterans_day_moves_the_release_to_thursday(self):
        self.spot_through(("2026-11-03", 99.64))
        # Wednesday 2026-11-11 is a federal holiday: no new cycle, the Nov 4 release (through Nov 3) is current.
        _, _, holiday = self.decide("2026-11-11T15:00:00-05:00", {})
        self.assertEqual(
            holiday["cycle"], source_status.iso(at("2026-11-04T10:30:00-05:00"))
        )
        self.assertEqual(
            (holiday["state"], holiday["next_release"]),
            ("current", source_status.iso(at("2026-11-12T11:00:00-05:00"))),
        )
        # Thursday 11:00 ET: the shifted release is due until data through the week (Mon/Tue) arrives.
        _, _, due = self.decide("2026-11-12T11:00:00-05:00", {})
        self.assertEqual((due["state"], due["expected_from"]), ("due", "2026-11-09"))
        # An ordinary week releases on Wednesday 10:30 ET again.
        self.spot_through(("2026-11-10", 95.0))
        _, _, nxt = self.decide("2026-11-18T10:30:00-05:00", {})
        self.assertEqual(
            (nxt["cycle"], nxt["state"]),
            (source_status.iso(at("2026-11-18T10:30:00-05:00")), "due"),
        )
        self.spot_through(("2026-11-17", 96.0))
        self.assertTrue(self.decide("2026-11-18T10:30:00-05:00", {})[2]["received"])


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "config").mkdir()
        (self.root / "state").mkdir()
        csv_dir = self.root / "data/clean/eia"
        csv_dir.mkdir(parents=True)
        self.csv = csv_dir / "stocks.csv"
        seed_text(self.csv, "period,value\n2026-10-09,1\n")
        config = {
            "defaults": {
                "retry": {
                    "backoff_minutes": [15],
                    "overdue_after_hours": 24,
                    "overdue_retry_hours": 12,
                }
            },
            "sources": [
                {
                    "id": "eia_weekly",
                    "name": "EIA",
                    "tier": "fast",
                    "release": "Wed",
                    "jobs": ["eia/90_sync_all_eia.py"],
                    "stages": ["events/sync.py", "energy/sync.py"],
                    "catalog": ["EIA"],
                    "providers": [],
                    "schedule": ScheduleTests.EIA,
                    "probe": {
                        "kind": "csv",
                        "path": "data/clean/eia/stocks.csv",
                        "column": "period",
                    },
                    "expect": {"max_age_days": 7},
                },
                {
                    "id": "nga",
                    "name": "NGA",
                    "tier": "fast",
                    "release": "any",
                    "jobs": ["fast:nga"],
                    "stages": [],
                    "catalog": [],
                    "providers": [],
                    "schedule": {"kind": "interval", "hours": 3},
                },
                {
                    "id": "pricing",
                    "name": "Pricing",
                    "tier": "fast",
                    "release": "daily",
                    "jobs": ["pricing/sync.py"],
                    "stages": ["sync_options.py --job publish"],
                    "catalog": [],
                    "providers": [],
                    "schedule": {
                        "kind": "daily",
                        "time": "18:30",
                        "timezone": "America/New_York",
                    },
                },
            ],
        }
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        (self.root / "state/sync_status.json").write_text(
            json.dumps(
                {
                    "last_success": {
                        "fast/collect_nga.py": "2026-10-21T14:00:00+00:00",
                        "pricing/sync.py": "2026-10-21T00:00:00+00:00",
                    }
                }
            )
        )
        self.now = at("2026-10-21T14:35:00+00:00")  # 5 minutes after the EIA release
        self.launched = []
        source_status._cache.clear()
        silence = patch("builtins.print")
        silence.start()
        self.addCleanup(silence.stop)

    def scheduler(self):
        def launcher(command, log_path):
            self.launched.append(command)
            return SimpleNamespace(pid=999999, poll=lambda: self.exit)

        self.exit = None
        return Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=launcher,
            maintenance=False,
        )

    def test_due_sources_run_as_one_focused_tier_run_and_retry_until_data_arrives(self):
        scheduler = self.scheduler()
        due = scheduler.tick()
        self.assertEqual([s["id"] for s in due["fast"]], ["eia_weekly"])
        self.assertEqual(
            self.launched[0][1:],
            [
                "-m",
                "scripts.sync_fast",
                "--only=eia/90_sync_all_eia.py",
                "--stage=events/sync.py",
                "--stage=energy/sync.py",
                "--scope=EIA",
            ],
        )
        self.assertIn("fast", scheduler.state["active"])
        report = json.loads((self.root / "reports/source_status.json").read_text())
        self.assertEqual(report["sources"][0]["health"], "running")

        # The run finishes without the new week: retry after the back-off, not before.
        self.exit = 0
        self.now += timedelta(minutes=5)
        self.assertEqual(scheduler.tick(), {})
        self.assertEqual(scheduler.state["sources"]["eia_weekly"]["last_result"], "ok")
        report = json.loads((self.root / "reports/source_status.json").read_text())
        self.assertEqual(report["sources"][0]["schedule"]["state"], "awaiting")
        # A report that started during the finish second may predate the final write.
        source_status.write(self.root, self.now + timedelta(seconds=1), scheduler.state)
        self.now += timedelta(minutes=11)
        self.assertEqual([s["id"] for s in scheduler.tick()["fast"]], ["eia_weekly"])
        self.assertEqual(scheduler.state["sources"]["eia_weekly"]["attempts"], 2)

        # The data arrives: nothing more to do this cycle.
        self.now += timedelta(minutes=1)
        seed_text(self.csv, "period,value\n2026-10-09,1\n2026-10-16,2\n")
        self.assertEqual(scheduler.tick(), {})
        report = json.loads((self.root / "reports/source_status.json").read_text())
        self.assertEqual(report["sources"][0]["schedule"]["state"], "current")

    def test_busy_tier_is_not_an_attempt_and_requests_force_a_run(self):
        scheduler = self.scheduler()
        scheduler.tick()
        self.exit = 75
        self.now += timedelta(minutes=1)
        self.assertEqual(scheduler.tick(), {})
        memory = scheduler.state["sources"]["eia_weekly"]
        self.assertEqual((memory["last_result"], memory["attempts"]), ("busy", 0))
        self.now += timedelta(minutes=5)
        self.assertEqual([s["id"] for s in scheduler.tick()["fast"]], ["eia_weekly"])

        self.exit = 0
        self.now += timedelta(minutes=1)
        scheduler.tick()
        requests = self.root / "state/scheduler_requests"
        requests.mkdir()
        (requests / "pricing.json").write_text("{}")
        (requests / "removed_source.json").write_text("{}")
        self.now += timedelta(minutes=1)
        self.assertEqual([s["id"] for s in scheduler.tick()["fast"]], ["pricing"])
        request = requests / "pricing.json"
        self.assertEqual(list(requests.iterdir()), [request])
        self.assertEqual(scheduler.state["active"]["fast"]["requested"], ["pricing"])
        # A refusal after a restart must retain the manual request and respect
        # the busy hold, even for an otherwise current source.
        self.exit = 75
        self.now += timedelta(minutes=1)
        self.assertEqual(scheduler.tick(), {})
        self.assertTrue(request.exists())
        self.now += timedelta(minutes=4)
        self.assertEqual(scheduler.tick(), {})
        self.now += timedelta(minutes=1)
        self.assertIn("pricing", [source["id"] for source in scheduler.tick()["fast"]])
        self.exit = 0
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertFalse(request.exists())

    def test_request_survives_launch_failure_dry_run_and_replacement(self):
        requests = self.root / "state/scheduler_requests"
        requests.mkdir()
        request = requests / "pricing.json"
        request.write_text("{}")
        scheduler = self.scheduler()
        scheduler.dry_run = True
        scheduler.tick()
        self.assertTrue(request.exists())

        scheduler = self.scheduler()
        launch = scheduler.launcher
        scheduler.launcher = lambda *_: (_ for _ in ()).throw(OSError("launch failed"))
        scheduler.tick()
        self.assertTrue(request.exists())
        scheduler.launcher = launch
        self.now += timedelta(minutes=5)
        self.assertIn("pricing", [source["id"] for source in scheduler.tick()["fast"]])
        replacement = request.with_suffix(".tmp")
        replacement.write_text('{"requested_at": "new"}')
        replacement.replace(request)
        self.exit = 0
        self.now += timedelta(minutes=1)
        self.assertIn("pricing", [source["id"] for source in scheduler.tick()["fast"]])
        self.assertTrue(request.exists())

    def test_stale_report_cannot_trigger_retry_or_hide_due_release(self):
        config_path = self.root / "config/data_sources.json"
        config = json.loads(config_path.read_text())
        config["sources"][0]["probe"]["path"] = "stocks.csv"
        config_path.write_text(json.dumps(config))
        self.csv = self.root / "stocks.csv"
        seed_text(self.csv, "period,value\n2026-10-09,1\n")
        scheduler = self.scheduler()
        scheduler.tick()
        self.exit = 0
        self.now += timedelta(minutes=16)
        seed_text(self.csv, "period,value\n2026-10-09,1\n2026-10-16,2\n")
        # No worker has refreshed the report since the collector started.
        self.assertEqual(scheduler.tick(), {})
        seed_text(self.csv, "period,value\n2026-10-09,1\n")
        self.now += timedelta(minutes=1)
        self.assertEqual(
            [source["id"] for source in scheduler.tick()["fast"]], ["eia_weekly"]
        )

    def test_database_probe_stays_off_tick_and_retry_wait_is_bounded(self):
        scheduler = self.scheduler()
        scheduler.tick()
        self.exit = 0
        self.now += timedelta(minutes=16)
        with (
            patch.object(source_status, "is_dataset_path", return_value=True),
            patch.object(source_status, "write"),
            patch.object(
                source_status,
                "csv_latest",
                side_effect=AssertionError("inline database probe"),
            ) as probe,
        ):
            scheduler.report_dirty = False
            self.assertEqual(scheduler.tick(), {})
            self.assertTrue(scheduler.report_dirty)
            probe.assert_not_called()
            self.now += timedelta(minutes=2)
            self.assertEqual(
                [s["id"] for s in scheduler.tick()["fast"]], ["eia_weekly"]
            )
            probe.assert_not_called()

    def test_a_run_whose_steps_all_skipped_is_not_a_success(self):
        scheduler = self.scheduler()
        scheduler.tick()
        reason = "IBKR TWS/Gateway not reachable at tws.example:7496 (TimeoutError)"
        status = json.loads((self.root / "state/sync_status.json").read_text())
        status["step_details"] = {
            "eia/90_sync_all_eia.py": {
                "status": "skipped",
                "started_at": None,
                "reason": reason,
            },
            "events/sync.py": {
                "status": "skipped",
                "started_at": None,
                "reason": reason,
            },
            "energy/sync.py": {
                "status": "skipped",
                "started_at": None,
                "reason": reason,
            },
        }
        (self.root / "state/sync_status.json").write_text(json.dumps(status))
        self.exit = 0
        self.now += timedelta(minutes=1)
        self.assertEqual(scheduler.tick(), {})
        memory = scheduler.state["sources"]["eia_weekly"]
        self.assertEqual((memory["last_result"], memory["detail"]), ("skipped", reason))
        report = json.loads((self.root / "reports/source_status.json").read_text())
        self.assertEqual(report["sources"][0]["schedule"]["state"], "failed")
        # Still retried after the back-off.
        self.now += timedelta(minutes=15)
        self.assertEqual([s["id"] for s in scheduler.tick()["fast"]], ["eia_weekly"])

    def outcomes(self, started, *names):
        """What the runner adds to a failed energy/sync.py record."""
        found = {
            name: source_status.energy_source_outcome(self.root, name, started)
            for name in names
        }
        return {name: list(outcome) for name, outcome in found.items() if outcome}

    def test_finished_source_is_settled_while_its_run_continues(self):
        scheduler = self.scheduler()
        self.assertIn("fast", scheduler.tick())
        run = scheduler.state["active"]["fast"]
        self.assertIn("eia_weekly", run["sources"])
        seed_text(self.csv, "period,value\n2026-10-16,1\n")
        path = self.root / "state/sync_status.json"

        def record(pid):
            status = json.loads(path.read_text())
            finished = source_status.iso(self.now)
            step = "eia/90_sync_all_eia.py"
            status.setdefault("last_success", {})[step] = finished
            status["step_details"] = {
                step: dict(
                    status="ok", started_at=finished, finished_at=finished, pid=pid
                )
            }
            path.write_text(json.dumps(status))

        def row():
            report = source_status.build(
                self.root, self.now, scheduler.state, include_freshness=False
            )
            return next(r for r in report["sources"] if r["id"] == "eia_weekly")

        self.now += timedelta(minutes=1)
        record(run["pid"] + 1)  # the same step of another run proves nothing here
        scheduler.tick()
        self.assertTrue(row()["running"])
        self.now += timedelta(minutes=1)
        record(run["pid"])
        scheduler.tick()
        self.assertIn("fast", scheduler.state["active"])
        self.assertEqual(scheduler.state["sources"]["eia_weekly"]["last_result"], "ok")
        self.assertEqual((row()["running"], row()["health"]), (False, "current"))

    def test_expired_hold_explains_the_source_until_its_next_attempt(self):
        scheduler = self.scheduler()
        attempted = source_status.iso(self.now)
        scheduler.state["sources"]["pricing"] = dict(
            cycle="2026-10-20T22:30:00+00:00",
            attempts=1,
            last_attempt_at=attempted,
            last_result="failed",
        )
        set_hold(
            self.root,
            "pricing",
            self.now + timedelta(hours=1),
            kind="manual_import",
            reason="Download the workbook in a browser",
            now=self.now,
        )

        def health(now):
            rows = source_status.build(
                self.root, now, scheduler.state, include_freshness=False
            )["sources"]
            return next(r["health"] for r in rows if r["id"] == "pricing")

        later = self.now + timedelta(hours=3)
        self.assertEqual(health(later), "manual_import")
        scheduler.state["sources"]["pricing"]["last_attempt_at"] = source_status.iso(
            self.now + timedelta(hours=2)
        )
        self.assertNotEqual(health(later), "manual_import")

    def test_shared_energy_step_failure_is_judged_per_energy_source(self):
        """energy/sync.py exits 1 when any of its sources fails; a source whose own rows succeeded is not retried."""
        config = json.loads((self.root / "config/data_sources.json").read_text())
        for sid, name in (("bts", "BTS"), ("desnz", "DESNZ")):
            config["sources"].append(
                {
                    "id": sid,
                    "name": name,
                    "tier": "daily",
                    "release": "daily",
                    "jobs": [f"energy:{name}"],
                    "stages": ["energy/sync.py"],
                    "catalog": [name],
                    "providers": [],
                    "schedule": {"kind": "daily", "time": "06:00", "timezone": "UTC"},
                }
            )
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        scheduler = self.scheduler()
        due = scheduler.tick()
        self.assertEqual(sorted(s["id"] for s in due["daily"]), ["bts", "desnz"])
        started = scheduler.state["active"]["daily"]["started_at"]
        # energy/sync.py records its runs in sync_runs of the energy catalog (fundamentals.duckdb).
        with storage.for_root(self.root).write(
            storage.for_root(self.root).route("energy.catalog")
        ) as db:
            db.executemany(
                "INSERT INTO sync_runs(id,source,dataset,started_at,status,detail) "
                "VALUES (nextval('sync_runs_id_seq'),?,?,?,?,?)",
                [
                    (
                        "BTS",
                        "collection",
                        "2026-10-01T00:00:00+00:00",
                        "error",
                        "an old failure, before this run",
                    ),
                    (
                        "BTS",
                        "collection",
                        started,
                        "ok",
                        "Bounded source pipeline completed",
                    ),
                    ("BTS", "bts_monthly", started, "ok", None),
                    (
                        "DESNZ",
                        "collection",
                        started,
                        "error",
                        "UK monthly stock schema changed",
                    ),
                ],
            )
        status = json.loads((self.root / "state/sync_status.json").read_text())
        status["step_details"] = {
            "energy/sync.py": {
                "status": "failed",
                "started_at": started,
                "reason": "exit 1: Published 71392 energy series; 1 failures",
                "outcomes": self.outcomes(started, "BTS", "DESNZ"),
            }
        }
        (self.root / "state/sync_status.json").write_text(json.dumps(status))
        self.exit = 1
        self.now += timedelta(
            minutes=5
        )  # inside the 15 min back-off: nothing relaunches in this tick
        scheduler.tick()
        self.assertEqual(scheduler.state["sources"]["bts"]["last_result"], "ok")
        self.assertEqual(
            (
                scheduler.state["sources"]["desnz"]["last_result"],
                scheduler.state["sources"]["desnz"]["detail"],
            ),
            ("failed", "UK monthly stock schema changed"),
        )

    def test_shared_publication_failure_spares_sources_whose_datasets_were_published(
        self,
    ):
        config = json.loads((self.root / "config/data_sources.json").read_text())
        for sid, pattern in (("gas", "gas_*"), ("power", "power_*"), ("oil", "oil_*")):
            config["sources"].append(
                source(
                    id=sid,
                    name=sid,
                    release="daily",
                    tier="daily",
                    jobs=[f"eia/{sid}.py"],
                    stages=["energy/sync.py"],
                    required_stages=["energy/sync.py"],
                    catalog=["EIA"],
                    catalog_datasets=pattern,
                    providers=[],
                    schedule={"kind": "daily", "time": "06:00", "timezone": "UTC"},
                    expect={},
                )
            )
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        scheduler = self.scheduler()
        scheduler.tick()
        started = scheduler.state["active"]["daily"]["started_at"]
        store = storage.for_root(self.root)
        with store.write(store.route("energy.catalog")) as db:
            db.executemany(
                "INSERT INTO sync_runs(id,source,dataset,started_at,status) "
                "VALUES (nextval('sync_runs_id_seq'),'EIA',?,?,?)",
                [
                    ("gas_exports", started, "ok"),
                    ("gas_production", started, "ok"),
                    ("power_hourly", started, "ok"),
                    ("power_daily", started, "error"),
                    ("oil_stocks", "2026-10-01T00:00:00+00:00", "ok"),
                ],
            )
        with patch.object(runner, "ROOT", self.root):
            outcomes = runner.energy_outcomes([], started)
        self.assertEqual(outcomes, {"gas": ["ok", ""]})
        ok = {"status": "ok", "started_at": started}
        status = json.loads((self.root / "state/sync_status.json").read_text())
        status["step_details"] = {
            **{f"eia/{sid}.py": ok for sid in ("gas", "power", "oil")},
            "energy/sync.py": dict(ok, status="failed", outcomes=outcomes),
        }
        (self.root / "state/sync_status.json").write_text(json.dumps(status))
        self.exit = 1
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertEqual(
            [
                scheduler.state["sources"][sid]["last_result"]
                for sid in ("gas", "power", "oil")
            ],
            ["ok", "failed", "failed"],
        )

    def test_whole_run_timeout_keeps_completed_energy_sources_and_only_those(self):
        """energy/sync.py timed out: a source whose collection and every ingest finished is ok; one killed mid-ingest
        or never reached stays a timeout."""
        config = json.loads((self.root / "config/data_sources.json").read_text())
        for sid, name in (
            ("bts", "BTS"),
            ("gulf", "Gulf disruptions"),
            ("desnz", "DESNZ"),
        ):
            config["sources"].append(
                {
                    "id": sid,
                    "name": name,
                    "tier": "daily",
                    "release": "daily",
                    "jobs": [f"energy:{name}"],
                    "stages": ["energy/sync.py"],
                    "catalog": [name],
                    "providers": [],
                    "schedule": {"kind": "daily", "time": "06:00", "timezone": "UTC"},
                }
            )
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        scheduler = self.scheduler()
        scheduler.tick()
        started = scheduler.state["active"]["daily"]["started_at"]
        # energy/sync.py records its runs in sync_runs of the energy catalog (fundamentals.duckdb).
        with storage.for_root(self.root).write(
            storage.for_root(self.root).route("energy.catalog")
        ) as db:
            db.executemany(
                "INSERT INTO sync_runs(id,source,dataset,started_at,status,detail) "
                "VALUES (nextval('sync_runs_id_seq'),?,?,?,?,?)",
                [
                    (
                        "BTS",
                        "collection",
                        started,
                        "ok",
                        "Bounded source pipeline completed",
                    ),
                    ("BTS", "bts_monthly", started, "ok", None),
                    (
                        "Gulf disruptions",
                        "collection",
                        started,
                        "ok",
                        "Bounded source pipeline completed",
                    ),
                    ("Gulf disruptions", "gulf_disruptions", started, "running", None),
                ],
            )  # killed mid-ingest
        status = json.loads((self.root / "state/sync_status.json").read_text())
        status["step_details"] = {
            "energy/sync.py": {
                "status": "timeout",
                "started_at": started,
                "reason": "timed out after 2h00m00s",
                "outcomes": self.outcomes(started, "BTS", "Gulf disruptions", "DESNZ"),
            }
        }
        (self.root / "state/sync_status.json").write_text(json.dumps(status))
        self.exit = 1
        self.now += timedelta(minutes=5)
        scheduler.tick()
        memory = scheduler.state["sources"]
        self.assertEqual(memory["bts"]["last_result"], "ok")
        self.assertEqual(
            (memory["gulf"]["last_result"], memory["gulf"]["detail"]),
            ("failed", "timed out after 2h00m00s"),
        )
        self.assertEqual(
            (memory["desnz"]["last_result"], memory["desnz"]["detail"]),
            ("failed", "timed out after 2h00m00s"),
        )

    def test_skipped_interval_source_backs_off(self):
        interval = source(schedule={"kind": "interval", "hours": 3}, expect=None)
        now = at("2026-10-17T12:00:00+00:00")
        memory = dict(
            cycle="interval",
            attempts=1,
            last_attempt_at=source_status.iso(now),
            last_result="skipped",
        )
        result = evaluate(
            interval,
            now + timedelta(seconds=30),
            latest=None,
            last_success=now - timedelta(hours=10),
            memory=memory,
        )
        self.assertEqual(result["state"], "failed")
        self.assertEqual(
            result["next_attempt_at"], source_status.iso(now + timedelta(minutes=5))
        )

    def test_retry_in_progress_keeps_the_failure_visible(self):
        self.exit = None
        scheduler = self.scheduler()
        scheduler.tick()

        def health():
            path = self.root / "reports/source_status.json"
            return json.loads(path.read_text())["sources"][0]["health"]

        self.assertEqual(health(), "running")
        self.exit = 1
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertEqual(health(), "failed")
        self.exit = None
        self.now += timedelta(hours=2)
        scheduler.tick()
        self.assertIn("fast", scheduler.state["active"])
        self.assertEqual(health(), "failed")

    def test_unmounted_data_drive_pauses_launches(self):
        drive = self.root / "drive"
        data = self.root / "data"
        if data.exists():
            data.rename(self.root / "data.original")
        data.symlink_to(drive)
        scheduler = self.scheduler()
        scheduler.tick()
        self.assertEqual(self.launched, [])
        self.assertEqual(scheduler.state["storage_unavailable"], str(drive))
        if (self.root / "data.original").exists():
            (self.root / "data.original").rename(drive)
        else:
            drive.mkdir()
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertEqual(len(self.launched), 1)
        self.assertIsNone(scheduler.state["storage_unavailable"])

    def test_energy_source_without_catalog_datasets_resolves_from_its_collection(self):
        started = source_status.iso(self.now)
        db = storage.for_root(self.root)
        with db.write(db.route("energy.catalog")) as con:
            con.execute(
                "INSERT INTO sync_runs(id,source,dataset,started_at,status,detail) "
                "VALUES (nextval('sync_runs_id_seq'),'Gulf disruptions','collection',?,'partial','')",
                [started],
            )
        self.assertEqual(
            source_status.energy_source_outcome(self.root, "Gulf disruptions", started),
            ("ok", ""),
        )

    def test_energy_source_outcome_reads_datasets_filed_under_its_providers(self):
        config = json.loads((self.root / "config/data_sources.json").read_text())
        config["sources"].append(
            source(id="gie", jobs=["energy:GIE"], providers=["GIE AGSI", "GIE ALSI"])
        )
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        started = source_status.iso(self.now)
        db = storage.for_root(self.root)

        def record(name, dataset, status):
            with db.write(db.route("energy.catalog")) as con:
                con.execute(
                    "INSERT INTO sync_runs(id,source,dataset,started_at,status,detail) "
                    "VALUES (nextval('sync_runs_id_seq'),?,?,?,?,'reason')",
                    [name, dataset, started, status],
                )

        def outcome():
            return source_status.energy_source_outcome(self.root, "GIE", started)

        record("GIE", "collection", "partial")
        record("GIE AGSI", "a", "ok")
        self.assertEqual(outcome(), ("ok", ""))
        record("GIE ALSI", "b", "running")
        self.assertIsNone(outcome())
        record("GIE ALSI", "c", "error")
        self.assertEqual(outcome(), ("failed", "reason"))

    def test_dry_run_launches_nothing(self):
        scheduler = self.scheduler()
        scheduler.dry_run = True
        scheduler.tick()
        self.assertEqual(self.launched, [])
        self.assertEqual(scheduler.state["active"], {})
        self.assertTrue(scheduler.state["runs"][-1]["dry_run"])


if __name__ == "__main__":
    unittest.main()


class SchedulerHealthTests(SchedulerTests):
    def test_provider_health_is_rebuilt_once_after_runs_with_providers(self):
        config = json.loads((self.root / "config/data_sources.json").read_text())
        config["sources"][0]["providers"] = ["EIA"]
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        scheduler = self.scheduler()
        scheduler.tick()
        self.exit = 0
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertEqual(self.launched[-1][1:], ["-m", "backend.orchestration.health"])
        self.assertFalse(scheduler.state["health"]["pending"])
        self.now += timedelta(minutes=1)
        scheduler.tick()
        self.assertEqual(
            sum(
                command[1:] == ["-m", "backend.orchestration.health"]
                for command in self.launched
            ),
            1,
        )

    def test_frozen_requests_are_dropped_and_dry_runs_do_not_persist_state(self):
        config = json.loads((self.root / "config/data_sources.json").read_text())
        config["sources"][1]["frozen"] = True
        (self.root / "config/data_sources.json").write_text(json.dumps(config))
        requests = self.root / "state/scheduler_requests"
        requests.mkdir()
        (requests / "nga.json").write_text("{}")
        scheduler = self.scheduler()
        scheduler.dry_run = True
        scheduler.tick()
        self.assertEqual(list(requests.iterdir()), [])
        self.assertFalse((self.root / "state/scheduler.json").exists())

    def test_a_launch_error_marks_the_sources_failed(self):
        scheduler = Scheduler(
            self.root,
            python="py",
            clock=lambda: self.now,
            launcher=lambda *_: (_ for _ in ()).throw(OSError("no python")),
        )
        scheduler.tick()
        self.assertEqual(
            scheduler.state["sources"]["eia_weekly"]["last_result"], "failed"
        )
        self.assertEqual(scheduler.state["active"], {})


class SchedulerMaintenanceTests(SchedulerTests):
    def maintenance_scheduler(self):
        scheduler = self.scheduler()
        scheduler.maintenance = True
        return scheduler

    def maintenance_runs(self):
        return [
            c for c in self.launched if c[1:3] == ["-m", "scripts.maintenance.daily"]
        ]

    def test_runs_once_per_local_day_after_0330_and_one_at_a_time(self):
        from backend.orchestration import scheduler as module

        local = at("2026-10-21T14:35:00+00:00").astimezone()
        self.now = local.replace(hour=3, minute=0).astimezone(timezone.utc)
        scheduler = self.maintenance_scheduler()
        scheduler.tick()
        self.assertEqual(self.maintenance_runs(), [])
        self.now = local.replace(hour=3, minute=31).astimezone(timezone.utc)
        scheduler.tick()
        scheduler.tick()
        self.assertEqual(len(self.maintenance_runs()), 1)
        self.exit = 0
        self.now = local.replace(hour=23, minute=0).astimezone(timezone.utc)
        scheduler.tick()
        self.assertEqual(len(self.maintenance_runs()), 1)
        self.assertEqual(scheduler.state["maintenance"]["exit"], 0)
        self.now = (
            local.replace(hour=3, minute=31) + module.timedelta(days=1)
        ).astimezone(timezone.utc)
        scheduler.tick()
        self.assertEqual(len(self.maintenance_runs()), 2)

    def test_run_date_survives_restart(self):
        local = at("2026-10-21T14:35:00+00:00").astimezone()
        self.now = local.replace(hour=4).astimezone(timezone.utc)
        self.maintenance_scheduler().tick()
        self.exit = 0
        restarted = self.maintenance_scheduler()
        restarted.tick()
        self.assertEqual(len(self.maintenance_runs()), 1)


def settled(decision, *, reason=None, details=None, providers=()):
    jobs = {"failure": reason and {"reason": reason}, "last_success": None}
    data = {"missing_credentials": [], "records": 5, "providers": list(providers)}
    return source_status.settled_health(
        source(), decision, data, "2026-12-11", jobs, details, None
    )


def test_health_separates_provider_restriction_and_application_problems():
    ok, failed = {"state": "current"}, {"state": "failed"}
    restricted = {"current_status": "permission_required"}
    assert settled(ok) == "current"
    assert settled(ok, details={"status": "partial"}) == "partial"
    assert settled(ok, providers=[restricted]) == "access_restricted"
    assert settled(ok, providers=[restricted, {"current_status": "ok"}]) == "current"
    assert settled({**failed, "restriction": "manual_import"}) == "manual_import"
    assert settled(failed, reason="exit 1: HTTP 503 at bea.gov") == (
        "provider_unavailable"
    )
    assert settled(failed, reason="GIE API returned an error response") == (
        "provider_unavailable"
    )
    read_timeout = "HTTPSConnectionPool(host='nal.gov', port=443): Read timed out."
    for reason in (read_timeout, '"reason": "HTTP 429"', "429 Client Error: for url"):
        assert settled(failed, reason=reason) == "provider_unavailable"
    assert settled(failed, reason="timed out after 30m00s") == "failed"
    assert settled(failed, reason="exit 1: KeyError: 'released'") == "failed"
    assert settled(failed, reason="exit 1: HTTP 403 Forbidden") == "failed"


@pytest.mark.parametrize(
    ("sid", "path"),
    [
        ("us_macro", "state/us_macro_summary.json"),
        ("gulf_disruptions", "state/gulf_sync.json"),
    ],
)
def test_incomplete_collection_reads_as_partial_coverage(tmp_path, sid, path):
    configured = next(row for row in load_sources(ROOT) if row["id"] == sid)
    (tmp_path / "state").mkdir()
    (tmp_path / path).write_text(json.dumps({"status": "partial"}))
    data = source_status.data_summary(configured, {})
    details = source_status.source_summary(tmp_path, configured, data)
    assert settled({"state": "current"}, details=details) == "partial"


def test_later_success_outside_the_attempt_settles_an_interval_source():
    interval = source(schedule={"kind": "interval", "hours": 24}, expect=None)
    now = at("2026-12-23T10:00:00+00:00")
    memory = dict(
        cycle="interval",
        attempts=4,
        last_attempt_at="2026-12-23T06:00:00+00:00",
        finished_at="2026-12-23T06:30:00+00:00",
        last_result="failed",
    )

    def state(success):
        return evaluate(
            interval, now, latest=None, last_success=at(success), memory=memory
        )

    assert state("2026-12-22T06:00:00+00:00")["state"] == "failed"
    recovered = state("2026-12-23T09:00:00+00:00")
    assert recovered["state"] == "current"
    assert recovered["next_attempt_at"] == "2026-12-24T09:00:00+00:00"


@pytest.mark.parametrize(
    "sid, now, latest, state",
    [
        ("eia_wpsr_original", "2026-12-23T15:00", "2026-12-11", "current"),
        ("eia_wpsr_original", "2026-12-23T16:00", "2026-12-11", "manual_import"),
        ("eia_company_imports", "2026-12-23T16:00", "2026-09", "current"),
        ("eia_company_imports", "2027-01-04T16:00", "2026-09", "manual_import"),
        ("eia_company_imports", "2027-01-04T16:00", "2026-10", "current"),
    ],
)
def test_imported_editions_ask_for_the_next_file_after_its_release(
    sid, now, latest, state
):
    spec = next(s for s in load_sources(ROOT) if s["id"] == sid)
    assert not spec["jobs"]
    decision = evaluate(spec, at(now + ":00+00:00"), latest=latest, last_success=None)
    assert decision["state"] == state
    assert decision["next_attempt_at"] is None


def test_portwatch_freshness_uses_both_daily_feeds(tmp_path):
    source = next(s for s in load_sources(ROOT) if s["id"] == "portwatch")
    path = tmp_path / source["probe"]["path"]
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "dataset_dates": {
                    "ports": {"last_date": "2026-12-11"},
                    "chokepoints": {"last_date": "2026-12-06"},
                }
            }
        )
    )
    assert source_status.probe(tmp_path, source, {})[0] == "2026-12-06"


def test_equity_capacity_deferral_requires_evidence_from_the_failed_run():
    source = {"id": "equity_market"}
    step = "equities/scheduled.py"
    jobs = {
        "jobs": [{"job": step, "started_at": "2026-12-17T06:46:19+00:00"}],
        "failure": {"step": step, "at": "2026-12-17T06:46:45+00:00"},
    }
    details = {
        "status": "capacity_deferred",
        "checked_at": "2026-12-17T06:46:45.213013+00:00",
    }
    data = {"missing_credentials": [], "records": 100}
    assert (
        source_status.health_state(
            source, {"state": "failed"}, data, None, jobs, False, details=details
        )
        == "capacity_deferred"
    )
    details["checked_at"] = "2026-12-17T05:30:00+00:00"
    assert (
        source_status.health_state(
            source, {"state": "failed"}, data, None, jobs, False, details=details
        )
        == "failed"
    )
