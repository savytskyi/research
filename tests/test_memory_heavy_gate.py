"""Memory-heavy steps (multi-GB Python peaks) never run concurrently across tiers (2026-12-07 swap storms)."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.common.heavy_slot import HEAVY_QUEUE_ENV, collector_waiting
from backend.orchestration import run_locks


class MemoryHeavyGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.dict(
            os.environ,
            {
                "SR_SYNC_STATUS_PATH": str(Path(self.tmp.name) / "sync_status.json"),
                "SR_MEMORY_HEAVY_STEPS": "1",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_second_heavy_step_waits_for_the_first(self):
        order = []

        def heavy(name, script, hold):
            with run_locks.memory_heavy_slot(name, script):
                order.append(("start", name))
                time.sleep(hold)
                order.append(("end", name))

        first = threading.Thread(target=heavy, args=("a", "energy/sync.py", 0.6))
        first.start()
        time.sleep(0.1)
        second = threading.Thread(target=heavy, args=("b", "assessment/prepare.py", 0))
        second.start()
        first.join()
        second.join()
        self.assertEqual(
            order, [("start", "a"), ("end", "a"), ("start", "b"), ("end", "b")]
        )

    def test_provider_health_report_waits_for_the_slot(self):
        from backend.orchestration import health

        (Path(self.tmp.name) / "sync_status.json").write_text("{}")
        busy = {"SR_MEMORY_HEAVY_WAIT_SECONDS": "0"}
        with (
            run_locks.memory_heavy_slot("energy", "energy/sync.py"),
            patch.dict(os.environ, busy),
            patch.object(health, "write_provider_health") as write,
        ):
            self.assertEqual(1, health.main())
        write.assert_not_called()
        with patch.object(health, "write_provider_health") as write:
            self.assertEqual(0, health.main())
        write.assert_called_once()

    def test_waiting_collector_goes_before_earlier_publication_and_background_step(
        self,
    ):
        order = []

        def heavy(script):
            with run_locks.memory_heavy_slot(script, script):
                order.append(script)

        scripts = ["assessment/prepare.py", "energy/sync.py", "eia/petroleum.py"]
        threads = [threading.Thread(target=heavy, args=(s,)) for s in scripts]
        queue = str(run_locks.slot_queue(0))
        with patch.dict(os.environ, {HEAVY_QUEUE_ENV: queue}):
            with run_locks.memory_heavy_slot("validate", "pipeline/01_validate.py"):
                for thread in threads:
                    self.assertFalse(collector_waiting())
                    thread.start()
                    time.sleep(0.2)
                self.assertTrue(collector_waiting())
            for thread in threads:
                thread.join()
        self.assertEqual(order, scripts[::-1])

    def test_ordinary_steps_are_not_gated(self):
        with run_locks.memory_heavy_slot("energy", "energy/sync.py"):
            started = time.monotonic()
            with run_locks.memory_heavy_slot("eia", "eia/90_sync_all_eia.py") as waited:
                self.assertEqual(waited, 0.0)
            self.assertLess(time.monotonic() - started, 0.5)

    def test_gate_can_be_disabled(self):
        with patch.dict(os.environ, {"SR_MEMORY_HEAVY_STEPS": "0"}):
            with run_locks.memory_heavy_slot("a", "energy/sync.py"):
                with run_locks.memory_heavy_slot(
                    "b", "pipeline/01_validate.py"
                ) as waited:
                    self.assertEqual(waited, 0.0)
