"""Options snapshot schedule (every ~3 h, 08:00 / 10:45 / 13:30 New York, weekdays), per-window time zones in the pipeline
and the scheduler, and the sync history behind Options Flow -> Data & Sync (options/sync_history.py)."""

from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from backend.markets.options import pipeline, sync_history
from backend.markets.options.store import OptionsStore
from backend.orchestration import schedule

ROOT = Path(__file__).resolve().parents[1]


def production_settings():
    return pipeline.schedule_settings(
        json.loads((ROOT / "config/options.json").read_text())
    )


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


class ProductionScheduleTests(unittest.TestCase):
    """Production cadence (config/options.json pipeline.cadence): every ~3 h across 08:00-13:30 New York."""

    def test_windows_are_0800_1045_1330_new_york(self):
        windows = production_settings()["windows"]
        self.assertEqual(
            [(w["name"], w["start"], w["end"]) for w in windows],
            [
                ("morning", "08:00", "08:45"),
                ("intraday_1045", "10:45", "11:30"),
                ("post_settlement", "13:30", "14:10"),
            ],
        )
        self.assertFalse(
            any("timezone" in w for w in windows)
        )  # exchange time all year: DST changes move the local time

    def test_morning_is_0800_new_york_and_1400_ljubljana_most_of_the_year(self):
        s = production_settings()
        # Thu 5 Nov 2026, EST (UTC-5): 08:00 New York = 13:00 UTC = 14:00 CET
        self.assertIsNone(pipeline.current_window(s, utc(2026, 11, 5, 12, 59)))
        name, start, end = pipeline.current_window(s, utc(2026, 11, 5, 13, 0))
        self.assertEqual(
            (name, start, end),
            ("morning", utc(2026, 11, 5, 13, 0), utc(2026, 11, 5, 13, 45)),
        )
        # Wed 16 Jun 2027, EDT (UTC-4): 08:00 New York = 12:00 UTC = 14:00 CEST
        self.assertEqual(
            pipeline.current_window(s, utc(2027, 6, 16, 12, 0))[0], "morning"
        )
        self.assertEqual(
            pipeline.current_window(s, utc(2026, 11, 5, 15, 45))[0], "intraday_1045"
        )

    def test_post_settlement_is_1330_new_york(self):
        s = production_settings()
        self.assertIsNone(pipeline.current_window(s, utc(2026, 11, 5, 18, 29)))
        self.assertEqual(
            pipeline.current_window(s, utc(2026, 11, 5, 18, 30))[0], "post_settlement"
        )  # 13:30 EST = 19:30 CET
        self.assertEqual(
            pipeline.current_window(s, utc(2026, 10, 14, 17, 30))[0], "post_settlement"
        )  # 13:30 EDT
        self.assertIsNone(
            pipeline.current_window(s, utc(2026, 11, 5, 19, 10))
        )  # 14:10 EST: last start before TWS goes off
        self.assertIsNone(
            pipeline.current_window(s, utc(2026, 11, 7, 14, 50))
        )  # Saturday
        self.assertIsNone(
            pipeline.current_window(s, utc(2026, 11, 8, 19, 30))
        )  # Sunday
        self.assertIsNone(
            pipeline.current_window(s, utc(2026, 11, 26, 18, 30))
        )  # Thanksgiving

    def test_last_completed_window(self):
        s = production_settings()
        self.assertEqual(
            pipeline.last_completed_window(s, utc(2026, 11, 5, 17, 0))["name"],
            "intraday_1045",
        )
        sat = pipeline.last_completed_window(s, utc(2026, 11, 7, 10, 0))
        self.assertEqual(
            (sat["name"], sat["start"]), ("post_settlement", "2026-11-06T18:30:00.000Z")
        )

    def test_scheduler_rule_matches_the_pipeline(self):
        rules = json.loads((ROOT / "config/data_sources.json").read_text())
        rule = next(x for x in rules["sources"] if x["id"] == "options")["schedule"]
        self.assertEqual(
            [list(w) for w in rule["windows"]],
            [[w["start"], w["end"]] for w in production_settings()["windows"]],
        )
        self.assertEqual(rule["timezone"], production_settings()["timezone"])
        now = utc(2026, 11, 5, 10, 0)
        self.assertEqual(schedule.next_release(rule, now), utc(2026, 11, 5, 13, 0))
        self.assertEqual(
            schedule.next_release(rule, utc(2026, 11, 5, 13, 30)),
            utc(2026, 11, 5, 15, 45),
        )
        self.assertEqual(
            schedule.next_release(rule, utc(2026, 11, 5, 16, 0)),
            utc(2026, 11, 5, 18, 30),
        )
        self.assertEqual(
            schedule.previous_release(rule, utc(2026, 11, 7, 10, 0)),
            utc(2026, 11, 6, 18, 30),
        )
        self.assertEqual(
            schedule.next_release(rule, utc(2026, 11, 6, 20, 0)),
            utc(2026, 11, 9, 13, 0),
        )  # Fri -> Mon
        self.assertEqual(
            schedule.window_end(rule, utc(2026, 11, 5, 13, 0)), utc(2026, 11, 5, 13, 45)
        )
        self.assertEqual(
            schedule.window_end(rule, utc(2026, 11, 5, 18, 30)),
            utc(2026, 11, 5, 19, 10),
        )
        # Thanksgiving: no window, so no expected snapshot (Wed 13:30 ET -> Fri 08:00 ET)
        self.assertEqual(
            schedule.next_release(rule, utc(2026, 11, 25, 19, 0)),
            utc(2026, 11, 27, 13, 0),
        )
        self.assertIn("08:00-08:45", schedule.describe(rule))
        self.assertIn("13:30-14:10", schedule.describe(rule))

    def test_two_element_windows_keep_the_rule_timezone(self):
        rule = dict(
            kind="windows",
            timezone="America/New_York",
            weekdays=[0, 1, 2, 3, 4],
            windows=[["07:15", "08:30"]],
        )
        self.assertEqual(
            schedule.next_release(rule, utc(2026, 11, 5, 10, 0)),
            utc(2026, 11, 5, 12, 15),
        )


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_read_newest_first(self):
        sync_history.append(
            self.root,
            dict(trigger="scheduled", status="skipped", error="TWS unreachable"),
        )
        sync_history.append(self.root, dict(trigger="manual", status="ok", run_id=7))
        with (self.root / sync_history.HISTORY).open("a") as handle:
            handle.write("not json\n")
        attempts = sync_history.read_attempts(self.root)
        self.assertEqual([a["status"] for a in attempts], ["ok", "skipped"])
        self.assertTrue(all("at" in a for a in attempts))

    def test_running_marker_ignores_dead_processes(self):
        self.assertIsNone(sync_history.running(self.root))
        sync_history.mark_running(self.root, "manual")
        self.assertEqual(sync_history.running(self.root)["pid"], os.getpid())
        (self.root / sync_history.RUNNING).write_text(
            json.dumps(dict(pid=2**22 + 12345, trigger="manual", started_at="x"))
        )
        self.assertIsNone(sync_history.running(self.root))
        sync_history.clear_running(self.root)
        self.assertFalse((self.root / sync_history.RUNNING).exists())

    def test_coverage_groups_runs_by_trading_day(self):
        db = self.root / "o.sqlite3"  # a legacy path: names the store root <root>/o/
        store = OptionsStore(db)
        today = datetime.now(timezone.utc).date().isoformat()
        with store.write() as con:
            for status, started in [("ok", "T14:45:00Z"), ("failed", "T19:45:00Z")]:
                con.execute(
                    "INSERT INTO option_snapshot_runs (symbol, exchange, started_at, trading_date, status) "
                    "VALUES ('CL', 'NYMEX', ?, ?, ?)",
                    (today + started, today, status),
                )
        days = sync_history.coverage(db)
        self.assertEqual([d["date"] for d in days], [today])
        self.assertEqual([r["status"] for r in days[0]["runs"]], ["ok", "failed"])
        self.assertEqual(
            days[0]["usable"], 0
        )  # a run without stored observations is not usable

    def test_status_payload(self):
        (self.root / "config").mkdir()
        (self.root / "config/options.json").write_text(
            (ROOT / "config/options.json").read_text()
        )
        with mock.patch.dict(
            os.environ, {"OPTIONS_DB": str(self.root / "missing.sqlite3")}
        ):
            data = sync_history.status(self.root)
        self.assertEqual(data["local_timezone"], "Europe/Ljubljana")
        self.assertEqual(data["coverage"], [])
        self.assertTrue(data["schedule"]["upcoming"])
        self.assertEqual(
            {w["timezone"] for w in data["schedule"]["windows"]}, {"America/New_York"}
        )


class SnapshotJobLoggingTests(unittest.TestCase):
    """sync_options.py --job snapshot records each attempt with its trigger; not_due calls are not attempts."""

    def setUp(self):
        from tests.test_options import config

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cfg = config()
        cfg["pipeline"]["collect_retries"] = 0
        (self.root / "config").mkdir()
        (self.root / "config/options.json").write_text(json.dumps(cfg))
        self.notify = self.enterContext(
            mock.patch("backend.markets.options.sync_notifications.notify_failure")
        )

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, args, env):
        import scripts.sync_options as sync_options
        from tests.test_options import ClosedGateway

        with mock.patch.dict(os.environ, env), redirect_stdout(io.StringIO()):
            return sync_options.main(
                ["--job", "snapshot", "--db", str(self.root / "o.sqlite3"), *args],
                root=self.root,
                gateway_factory=lambda settings: ClosedGateway(),
            )

    def test_manual_attempt_is_logged_with_its_outcome(self):
        self.assertEqual(self.run_main([], {sync_history.TRIGGER_ENV: "manual"}), 1)
        [attempt] = sync_history.read_attempts(self.root)
        self.assertEqual((attempt["trigger"], attempt["status"]), ("manual", "failed"))
        self.assertTrue(attempt["error"])
        self.assertIsNone(sync_history.running(self.root))
        self.notify.assert_called_once_with(
            self.root, attempt["error"], trigger="manual", window=None
        )

    def test_not_due_is_not_logged(self):
        with mock.patch.object(pipeline, "current_window", return_value=None):
            self.assertEqual(
                self.run_main(["--if-due"], {sync_history.TRIGGER_ENV: ""}), 0
            )
        self.assertEqual(sync_history.read_attempts(self.root), [])
        self.notify.assert_not_called()

    def test_partial_snapshot_alerts_only_when_no_observations_were_collected(self):
        for as_of in (None, "2026-11-25T13:19:13Z"):
            with self.subTest(as_of=as_of):
                self.notify.reset_mock()
                recovered = self.enterContext(
                    mock.patch(
                        "backend.markets.options.sync_notifications.notify_recovered"
                    )
                )
                summary = dict(
                    symbol="CL", status="partial", window="morning", as_of=as_of
                )
                with mock.patch(
                    "scripts.sync_options.run_pipeline", return_value=summary
                ):
                    self.assertEqual(
                        self.run_main(
                            ["--if-due"], {sync_history.TRIGGER_ENV: "scheduled"}
                        ),
                        0,
                    )
                if as_of:
                    self.notify.assert_not_called()
                    recovered.assert_called_once_with(self.root, summary)
                else:
                    self.notify.assert_called_once_with(
                        self.root,
                        "No options observations were collected.",
                        trigger="scheduled",
                        window="morning",
                    )

    def test_cli_trigger_by_default(self):
        env = {k: v for k, v in os.environ.items() if k != sync_history.TRIGGER_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            self.run_main([], {})
        self.assertEqual(sync_history.read_attempts(self.root)[0]["trigger"], "cli")


class AlertTests(unittest.TestCase):
    """A failure alert stays open until a snapshot succeeds, which sends one recovery message with the collected share."""

    def setUp(self):
        from backend.markets.options import sync_notifications

        self.alerts = sync_notifications
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sent = []
        self.enterContext(
            mock.patch.object(
                sync_notifications,
                "_send",
                side_effect=lambda root, message: self.sent.append(message) or True,
            )
        )

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def summary():
        return dict(
            symbol="CL",
            status="ok",
            run_id=29,
            window="intraday_1045",
            as_of="2026-12-14T16:25:23Z",
            stages=dict(
                collection=dict(
                    contracts_requested=9092,
                    complete_count=5256,
                    partial_count=3836,
                    failed_count=0,
                    validation=dict(data_share=1.0),
                )
            ),
        )

    def test_dropped_connection_says_it_retries_instead_of_restart(self):
        self.alerts.notify_failure(
            self.root, "ConnectionError: Socket disconnect", trigger="scheduled"
        )
        [message] = self.sent
        self.assertIn("connection dropped mid-run", message)
        self.assertNotIn("restart", message)

    def test_unreachable_tws_still_asks_for_a_restart(self):
        self.alerts.notify_failure(
            self.root,
            "IBKR TWS/Gateway not reachable at tws.example:7496 (OSError)",
            trigger="scheduled",
        )
        self.assertIn("restart it if needed", self.sent[0])

    def test_success_without_an_open_alert_sends_nothing(self):
        self.alerts.notify_recovered(self.root, self.summary())
        self.assertEqual(self.sent, [])

    def test_recovery_reports_the_collected_share_once(self):
        for _ in range(2):
            self.alerts.notify_failure(
                self.root, "ConnectionError: Socket disconnect", trigger="scheduled"
            )
        self.alerts.notify_recovered(self.root, self.summary())
        self.alerts.notify_recovered(self.root, self.summary())
        self.assertEqual(len(self.sent), 3)
        recovery = self.sent[2]
        self.assertIn("recovered (intraday_1045)", recovery)
        self.assertIn(
            "CL snapshot run 29: data for 100% of 9092 contracts "
            "(58% complete, 42% partial (some fields missing), 0% no data).",
            recovery,
        )
        self.assertIn("2 failed attempts since", recovery)
        self.assertIn("ConnectionError: Socket disconnect", recovery)

    def test_unsent_alert_is_not_remembered(self):
        self.alerts._send.side_effect = lambda root, message: False
        self.alerts.notify_failure(self.root, "boom", trigger="scheduled")
        self.assertFalse((self.root / self.alerts.OPEN_ALERT).exists())

    def test_persisted_alert_redacts_failure_credentials(self):
        self.alerts.notify_failure(
            self.root, "request failed: ?token=fixture-secret", trigger="scheduled"
        )
        state = (self.root / self.alerts.OPEN_ALERT).read_text()
        self.assertIn("token=***", state)
        self.assertNotIn("fixture-secret", state)


class SchedulerSkipTests(unittest.TestCase):
    def test_unreachable_tws_inside_a_window_is_logged_once_per_run(self):
        from backend.orchestration.ibkr_preflight import record_snapshot_skip
        from backend.orchestration.tiers import TIERS

        steps = TIERS["fast"].options
        notify = self.enterContext(
            mock.patch("backend.markets.options.sync_notifications.notify_failure")
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/options.json").write_text(
                (ROOT / "config/options.json").read_text()
            )
            with mock.patch.object(
                pipeline,
                "current_window",
                return_value=("local_afternoon", None, None),
            ):
                record_snapshot_skip(
                    root,
                    steps,
                    "IBKR TWS/Gateway not reachable at tws.example:7496 (OSError)",
                )
                record_snapshot_skip(
                    root, [s for s in steps if "snapshot" not in " ".join(s.args)], "x"
                )  # futures only
            with mock.patch.object(pipeline, "current_window", return_value=None):
                record_snapshot_skip(root, steps, "outside a window")
            attempts = sync_history.read_attempts(root)
        self.assertEqual(
            [(a["status"], a["window"]) for a in attempts],
            [("skipped", "local_afternoon")],
        )
        notify.assert_called_once_with(
            root, attempts[0]["error"], trigger="scheduled", window="local_afternoon"
        )


if __name__ == "__main__":
    unittest.main()
