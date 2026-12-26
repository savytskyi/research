"""Scheduled options slot states (options/slot_status.py): a slot is never missed or failed while its window is open,
completed only by a usable full-chain run started inside it, and failures name their cause (TWS vs line contention).

2026-11-11 (Wednesday, EST): slots 08:00 / 10:45 / 13:30 New York = 13:00-13:45, 15:45-16:30, 18:30-19:10 UTC. On
that day the 10:45 slot had no attempt at all (fast-tier contention, before the options lane): it stays 'missed'."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from backend.common.common import ROOT
from backend.markets.options import sync_history
from backend.markets.options.slot_status import classify, failure_kind
from backend.markets.options.duck import OneShot
from backend.markets.options.store import OptionsStore

UTC = timezone.utc
MORNING = dict(
    name="morning", start="2026-11-11T13:00:00.000Z", end="2026-11-11T13:45:00.000Z"
)
MIDDAY = dict(
    name="intraday_1045",
    start="2026-11-11T15:45:00.000Z",
    end="2026-11-11T16:30:00.000Z",
)


def at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class SlotStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "o.sqlite3"
        self.store = OptionsStore(path)
        self.db = OneShot(self.store)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_row(
        self,
        run_id,
        started,
        status,
        finished=None,
        requested=10308,
        qualified=10308,
        config="{}",
    ):
        self.db.execute(
            "INSERT INTO option_snapshot_runs (id, symbol, exchange, started_at, finished_at, trading_date, "
            "status, config, contracts_qualified, contracts_requested, complete_count, partial_count, "
            "failed_count) VALUES (?, 'CL', 'NYMEX', ?, ?, '2026-11-11', ?, ?, ?, ?, 5974, 4334, 0)",
            (run_id, started, finished, status, config, qualified, requested),
        )

    def state(self, window, now, attempts=(), running=None):
        return classify(self.db, "CL", window, at(now), attempts, running)

    def test_slot_follows_the_clock_without_any_run(self):
        self.assertEqual(
            self.state(MIDDAY, "2026-11-11T15:00:00Z")["status"], "upcoming"
        )
        self.assertEqual(
            self.state(MIDDAY, "2026-11-11T15:45:00Z")["status"], "open"
        )  # window just opened
        self.assertEqual(
            self.state(MIDDAY, "2026-11-11T16:29:59Z")["status"], "open"
        )  # never missed while open
        self.assertEqual(
            self.state(MIDDAY, "2026-11-11T16:30:00Z")["status"], "missed"
        )  # closed, no attempt

    def test_completed_by_a_full_chain_run_started_inside_the_window(self):
        self.run_row(38, "2026-11-11T13:05:19.256Z", "ok", "2026-11-11T13:25:12.011Z")
        attempts = [
            dict(
                at="2026-11-11T13:25:42+00:00",
                trigger="scheduled",
                status="ok",
                run_id=38,
                started_at="2026-11-11T13:05:19.256Z",
                window="morning",
            )
        ]
        slot = self.state(
            MORNING, "2026-11-11T13:30:00Z", attempts
        )  # completed before the window closes
        self.assertEqual(
            (slot["status"], slot["run_id"], slot["trigger"]),
            ("completed", 38, "scheduled"),
        )
        self.assertEqual(slot["start_delay_seconds"], 319)
        self.assertEqual((slot["complete"], slot["contracts"]), (5974, 10308))
        self.assertEqual(slot["finished_at"], "2026-11-11T13:25:12.011Z")

    def test_runs_outside_the_window_or_narrowed_do_not_qualify(self):
        self.run_row(
            37, "2026-11-11T12:37:57.781Z", "ok", "2026-11-11T12:58:10.758Z"
        )  # manual, before the window
        self.run_row(
            40,
            "2026-11-11T13:10:00.000Z",
            "ok",
            "2026-11-11T13:12:00.000Z",
            requested=100,
        )  # --limit debug run
        self.assertEqual(
            self.state(MORNING, "2026-11-11T13:50:00Z")["status"], "failed"
        )  # attempted, not a full chain

    def test_running_while_open_and_after_the_window_closes(self):
        self.run_row(42, "2026-11-11T15:46:00.000Z", "running")
        self.assertEqual(
            self.state(MIDDAY, "2026-11-11T16:00:00Z")["status"], "running"
        )
        late = self.state(
            MIDDAY, "2026-11-11T16:40:00Z"
        )  # started in the window, still collecting after it closed
        self.assertEqual((late["status"], late["run_id"]), ("running", 42))

    def test_running_marker_before_the_run_row_exists(self):
        marker = dict(
            pid=1, trigger="scheduled", started_at="2026-11-11T15:45:20+00:00"
        )  # waiting for IBKR lines
        self.assertEqual(
            self.state(MIDDAY, "2026-11-11T15:50:00Z", running=marker)["status"],
            "running",
        )
        # a marker from another slot says nothing about this one
        self.assertEqual(
            self.state(MORNING, "2026-11-11T15:50:00Z", running=marker)["status"],
            "missed",
        )

    def test_failed_only_after_close_and_with_its_cause(self):
        tws = dict(
            at="2026-11-11T15:46:10+00:00",
            trigger="scheduled",
            status="error",
            error="ConnectionError: Socket disconnect",
        )
        open_ = self.state(MIDDAY, "2026-11-11T15:50:00Z", [tws])
        self.assertEqual(open_["status"], "open")  # retries may still fill the slot
        self.assertEqual([a["kind"] for a in open_["attempts"]], ["tws"])
        closed = self.state(MIDDAY, "2026-11-11T16:31:00Z", [tws])
        self.assertEqual(
            (closed["status"], closed["attempts"][0]["kind"]), ("failed", "tws")
        )

    def test_failure_kinds_separate_tws_from_contention(self):
        self.assertEqual(
            failure_kind(dict(status="skipped")), "tws"
        )  # scheduler preflight: TWS unreachable
        self.assertEqual(
            failure_kind(
                dict(
                    status="failed",
                    blocked_by="CL futures (pid 9)",
                    error="IBKR market-data lines still held by x after 2700 s (window closed)",
                )
            ),
            "lines_busy",
        )
        self.assertEqual(
            failure_kind(
                dict(status="failed", error="validation: near-money quote share 0.40")
            ),
            "collection",
        )

    def test_lines_busy_attempt_logged_just_after_the_window_counts(self):
        busy = dict(
            at="2026-11-11T16:30:04+00:00",
            trigger="scheduled",
            status="failed",
            run_id=None,
            started_at="2026-11-11T15:45:30.000Z",
            blocked_by="CL futures",
            error="IBKR market-data lines still held",
        )
        slot = self.state(MIDDAY, "2026-11-11T16:31:00Z", [busy])
        self.assertEqual(
            (slot["status"], slot["attempts"][0]["kind"]), ("failed", "lines_busy")
        )

    def test_failed_run_then_completed_retry_is_completed(self):
        self.run_row(
            40, "2026-11-11T13:01:00.000Z", "failed", "2026-11-11T13:05:00.000Z"
        )
        self.run_row(
            41, "2026-11-11T13:07:00.000Z", "partial", "2026-11-11T13:27:00.000Z"
        )
        slot = self.state(MORNING, "2026-11-11T14:00:00Z")
        self.assertEqual(
            (slot["status"], slot["run_id"], slot["run_status"]),
            ("completed", 41, "partial"),
        )


class SyncStatusSlotsTests(unittest.TestCase):
    """/api/options/sync-status lists the last two exchange dates' slots, none before the cadence's 'since'."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        config = json.loads((ROOT / "config/options.json").read_text())
        config["pipeline"]["cadence"].update(
            enabled=True, interval_hours=3, since="2026-11-11"
        )
        (self.root / "config/options.json").write_text(json.dumps(config))
        self.db_path = self.root / "o.sqlite3"
        OptionsStore(self.db_path).close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_historical_miss_is_kept_and_today_is_not_judged_early(self):
        con = OneShot(OptionsStore(self.db_path))
        for run_id, started in (
            (38, "2026-11-11T13:05:19.256Z"),
            (39, "2026-11-11T18:30:29.173Z"),
        ):
            con.execute(
                "INSERT INTO option_snapshot_runs (id, symbol, exchange, started_at, finished_at, trading_date, "
                "status, contracts_requested, contracts_qualified) VALUES (?, 'CL', 'NYMEX', ?, ?, '2026-11-11', "
                "'ok', 10308, 10308)",
                (run_id, started, started),
            )
        now = at(
            "2026-11-12T15:50:00Z"
        )  # Thursday 10:50 New York: the 10:45 window is open
        slots = sync_history.slots(self.root, self.db_path, [], None, now=now)
        got = [(s["date"], s["name"], s["status"]) for s in slots]
        self.assertEqual(
            got,
            [
                ("2026-11-12", "post_settlement", "upcoming"),
                ("2026-11-12", "intraday_1045", "open"),
                ("2026-11-12", "morning", "missed"),
                ("2026-11-11", "post_settlement", "completed"),
                ("2026-11-11", "intraday_1045", "missed"),
                ("2026-11-11", "morning", "completed"),
            ],
        )

    def test_dates_before_the_cadence_are_not_listed(self):
        slots = sync_history.slots(
            self.root, self.db_path, [], None, now=at("2026-11-11T12:00:00Z")
        )
        self.assertEqual({s["date"] for s in slots}, {"2026-11-11"})

    def test_status_payload_carries_slots(self):
        with mock.patch.dict(os.environ, {"OPTIONS_DB": str(self.db_path)}):
            data = sync_history.status(self.root)
        self.assertIn("slots", data)
        now = datetime.now(UTC)
        for s in data[
            "slots"
        ]:  # whatever today is: nothing is missed or failed before its window has closed
            if s["status"] in ("missed", "failed"):
                self.assertLessEqual(at(s["end"]), now + timedelta(seconds=5))


if __name__ == "__main__":
    unittest.main()
