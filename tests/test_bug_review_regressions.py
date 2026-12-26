"""Focused regression tests for confirmed engineering bugs across runner, risk_intel, and storage ingest."""

import os
from pathlib import Path
import sys
import tempfile
import time
from datetime import UTC, datetime
import unittest
from unittest.mock import patch

from backend.common import process_group
from backend.analytics.risk_intel import book as risk_book, scenarios as risk_scenarios
from backend.orchestration import step_execution


class RunnerProcessGroupTimeoutTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX process groups only")
    def test_execute_kills_grandchild_process_group_on_timeout(self):
        import duckdb

        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "grandchild.pid"
            db_path = Path(tmp) / "held.duckdb"
            grandchild = (
                "import duckdb, os, pathlib, signal, time\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                f"con = duckdb.connect({str(db_path)!r}, config={{'threads': '1'}})\n"
                "con.execute('CREATE TABLE saved AS SELECT 42 AS value')\n"
                f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
                "time.sleep(30)\n"
            )
            script = (
                "import subprocess, sys\n"
                f"subprocess.Popen([sys.executable, '-c', {grandchild!r}]).wait()\n"
            )
            popen = process_group.subprocess.Popen

            def start_ready(*args, **kwargs):
                proc = popen(*args, **kwargs)
                deadline = time.monotonic() + 30
                while proc.poll() is None and time.monotonic() < deadline:
                    if pid_file.exists():
                        return proc
                    time.sleep(0.05)
                process_group._terminate_process_group(proc)
                self.fail("Grandchild did not acquire the database lock")

            # Start the real timeout after the fixture owns the lock and ignores SIGTERM.
            with patch.object(
                process_group.subprocess, "Popen", side_effect=start_ready
            ):
                code, timed_out, _ = step_execution.execute(
                    [sys.executable, "-c", script], timeout=3, env=dict(os.environ)
                )
            self.assertEqual(code, 124)
            self.assertTrue(timed_out)
            grandchild_pid = int(pid_file.read_text())
            # Containers can leave a killed grandchild as a zombie until PID 1
            # reaps it. A zombie cannot run or hold the DuckDB file lock.
            for _ in range(40):
                try:
                    os.kill(grandchild_pid, 0)
                    if sys.platform == "linux":
                        stat = Path(f"/proc/{grandchild_pid}/stat").read_text()
                        if stat.rsplit(")", 1)[1].split()[0] == "Z":
                            break
                except (ProcessLookupError, FileNotFoundError):
                    break
                time.sleep(0.05)
            else:
                self.fail(f"Grandchild PID {grandchild_pid} survived step timeout")
            with duckdb.connect(str(db_path), config={"threads": "1"}) as con:
                self.assertEqual(
                    con.execute("SELECT value FROM saved").fetchone(), (42,)
                )
                con.execute("INSERT INTO saved VALUES (43)")


class RiskIntelRegressionTests(unittest.TestCase):
    def test_vol_floored_uses_floored_base_iv(self):
        position = dict(
            id=1,
            label="CL C100",
            instrument_type="option",
            quantity=1.0,
            multiplier=1000.0,
            forward=100.0,
            strike=100.0,
            right="C",
            model=dict(years=0.25, iv=0.01, value=1.0),
        )
        # Base IV (0.01) is below floor (0.05), so pricing shocks from max(0.01, 0.05) = 0.05.
        # Adding +2 vol pts gives 0.07 >= 0.05 -> vol_floored must be False.
        res = risk_scenarios.revalue_position(
            position,
            dprice=0.0,
            dvol=2.0,
            days=0.0,
            discounting="premium_paid_upfront",
            rate=0.04,
            floor=0.05,
            bump=0.05,
        )
        self.assertIsNotNone(res)
        self.assertFalse(res["vol_floored"])
        # Subtracting 2 vol pts from 0.05 gives 0.03 < 0.05 -> vol_floored must be True.
        res_down = risk_scenarios.revalue_position(
            position,
            dprice=0.0,
            dvol=-2.0,
            days=0.0,
            discounting="premium_paid_upfront",
            rate=0.04,
            floor=0.05,
            bump=0.05,
        )
        self.assertIsNotNone(res_down)
        self.assertTrue(res_down["vol_floored"])

    def test_scenario_base_delta_excludes_failed_positions(self):
        good = dict(
            id=1,
            label="CL Future",
            instrument_type="FUTURE",
            quantity=1.0,
            multiplier=1000.0,
            forward=70.0,
            future_code="CLZ26",
            priced=True,
            expired=False,
            model=dict(
                years=0.5,
                exposure=dict(
                    barrel_delta=1000.0,
                    barrel_gamma=0.0,
                    cl_delta=1.0,
                    cl_gamma=0.0,
                    vega_usd=0.0,
                    theta_usd=0.0,
                ),
            ),
        )
        failing = dict(
            id=2,
            label="Bad Option",
            instrument_type="option",
            quantity=1.0,
            multiplier=1000.0,
            forward=70.0,
            strike=70.0,
            right="C",
            future_code="CLZ26",
            priced=True,
            expired=False,
            model=dict(
                years=0.5,
                iv=0.3,
                value=3.0,
                exposure=dict(
                    barrel_delta=500.0,
                    barrel_gamma=10.0,
                    cl_delta=0.5,
                    cl_gamma=0.01,
                    vega_usd=0.0,
                    theta_usd=0.0,
                ),
            ),
        )
        book = dict(
            cl_equivalent_barrels=1000.0,
            discounting="premium_paid_upfront",
            rate=dict(rate=0.04),
            vol_floor=0.05,
            positions=[good, failing],
        )
        original = risk_scenarios.revalue_position

        def flaky(p, *args, **kwargs):
            return None if p["id"] == 2 else original(p, *args, **kwargs)

        with patch.object(risk_scenarios, "revalue_position", side_effect=flaky):
            out = risk_scenarios.run(book, dprice=1.0, dvol=0.0, days=0.0)
        # Only the future (cl_delta=1.0 -> 1.0) was revalued; delta change must be 0.0, not -0.5.
        self.assertAlmostEqual(out["cl_delta_after"], 1.0)
        self.assertAlmostEqual(out["cl_delta_before"], 1.0)
        self.assertAlmostEqual(out["cl_delta_change"], 0.0)
        self.assertAlmostEqual(out["cl_gamma_before"], 0.0)
        self.assertEqual([e["id"] for e in out["coverage"]["excluded"]], [2])

    def test_iv_handles_naive_captured_at_timestamp(self):
        row = dict(option_expiry="20261117", strike=100.0, right="C")
        values = dict(price=4.0, price_source="mid", iv=0.35, iv_source="model")
        # Naive ISO timestamp without timezone suffix must not raise TypeError in expiry > at.
        data = dict(captured_at="2026-10-26T14:30:00")
        iv, source, note = risk_book._iv(
            row,
            values,
            data,
            forward_snapshot=100.0,
            expiry=datetime(2026, 11, 17, 19, 30, tzinfo=UTC),
            discounting="premium_paid_upfront",
            rate=0.04,
        )
        self.assertIsNotNone(iv)
        self.assertEqual(source, "black76_mid")
        self.assertIsNone(note)


class StorageIngestSingleValueNullConflictTests(unittest.TestCase):
    def test_single_value_column_null_vs_non_null_conflict_detected(self):
        import duckdb
        import pyarrow as pa

        from backend.storage import ingest

        con = duckdb.connect(":memory:")
        try:
            con.execute("CREATE TABLE kv (k BIGINT PRIMARY KEY, v DOUBLE)")
            batch = pa.table({"k": [1, 1], "v": [10.0, None]})
            with self.assertRaises(ValueError):
                ingest.upsert(con, "kv", batch, keys=["k"], strict=True)
            res = ingest.upsert(con, "kv", batch, keys=["k"], strict=False)
            self.assertEqual(res.conflicts, 1)
            # Identical NULL duplicates should not count as a conflict.
            same_nulls = pa.table(
                {"k": [2, 2], "v": pa.array([None, None], type=pa.float64())}
            )
            res2 = ingest.upsert(con, "kv", same_nulls, keys=["k"], strict=True)
            self.assertEqual(res2.conflicts, 0)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
