"""Review regressions for durable scheduling and source metadata."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from backend.collectors.gie.adapter import number
from backend.collectors.gie.client import Client, GieError
from backend.collectors.gie.diagnostics import diagnostic
from backend.collectors.gie.sync import sync, refresh, gap_window, recover
from backend.common.common import atomic_write_json
from tests.test_gie import target, row


class GieReviewTests(unittest.TestCase):
    def client(self):
        client = Mock(key="test-placeholder")
        client.get.return_value = [
            {"country": "BE", "name": "Operator", "facilities": []}
        ]
        client.records.side_effect = lambda name, params, start, end: [
            dict(
                row(end),
                inventory={"lng": "10", "gwh": "67"},
                dtmi={"lng": "20", "gwh": "134"},
            )
        ]
        return client

    def state(self, root):
        return json.loads((root / "state/gie_sync.json").read_text())

    def test_gap_does_not_repeat_completed_dates(self):
        previous = {"covered_ranges": [["2024-01-10", "2024-02-10"]]}
        self.assertEqual(
            gap_window(previous, "2024-01-01", "2024-12-31"),
            ["2024-01-01", "2024-01-09"],
        )

    def test_recent_commit_preserves_failed_historical_window(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target("alsi")
            pending = {
                "window": ["2012-01-01", "2012-10-26"],
                "kind": "backfill",
                "full": False,
            }
            previous = {"failed_window": pending}
            client = self.client()
            item = refresh(
                root,
                client,
                ent,
                previous,
                "2024-01-01",
                window=["2024-01-01"] * 2,
                work_kind="recent",
            )
            self.assertEqual(item["pending_windows"]["backfill"], pending)

    def test_same_day_sync_can_retrieve_source_revision(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "backend.collectors.gie.sync.entities",
                side_effect=lambda name, listing: [target(name)],
            ),
        ):
            root = Path(directory)
            client = self.client()
            sync(root, budget=1, platform="alsi", client=client)
            state = self.state(root)
            state["scheduler"]["alsi_lane"] = "recent"
            atomic_write_json(state, root / "state/gie_sync.json")
            sync(root, budget=1, platform="alsi", client=client)
            self.assertEqual(
                client.records.call_args_list[-1].args[-2:],
                client.records.call_args_list[0].args[-2:],
            )

    def test_aggregate_refresh_is_reserved_despite_uncollected_facilities(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = self.client()
            sync(root, budget=1, platform="alsi", client=client)
            state = self.state(root)
            state["scheduler"]["alsi_lane"] = "recent"
            atomic_write_json(state, root / "state/gie_sync.json")
            sync(root, budget=2, platform="alsi", client=client)
            recent = [
                c
                for c in client.records.call_args_list[1:]
                if c.args[-2] > "2020-01-01"
            ]
            self.assertEqual(recent[0].args[1], {"type": "eu"})

    def test_standalone_process_reports_collection_failure(self):
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as directory:
            code = """
import sys
from pathlib import Path
from functools import partial
from unittest.mock import Mock
import backend.collectors.gie.sync as module
from backend.collectors.gie.client import GieError
client = Mock(key='test-placeholder')
client.get.side_effect = GieError('Access denied', category='authentication', http_status=403)
module.sync = partial(module.sync, root=Path(sys.argv[1]), client=client)
raise SystemExit(module.main(['--budget', '1']))
"""
            result = subprocess.run(
                [sys.executable, "-c", code, directory],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            state = self.state(Path(directory))
            self.assertEqual(state["errors"][0]["category"], "authentication")

    def test_discovery_success_renews_unchanged_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = self.client()
            sync(root, budget=1, platform="alsi", client=client)
            listing = root / "data/raw/gie/alsi_listing.json"
            os.utime(listing, (1, 1))
            sync(root, budget=1, platform="alsi", client=client)
            self.assertGreater(listing.stat().st_mtime, time.time() - 60)
            count = client.get.call_count
            sync(root, budget=1, platform="alsi", client=client)
            self.assertEqual(client.get.call_count, count)

    def test_full_scope_and_other_platform_progress_survive(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "backend.collectors.gie.sync.entities",
                side_effect=lambda name, listing: [target(name)],
            ),
        ):
            root = Path(directory)
            client = self.client()
            sync(root, budget=2, client=client)
            sync(root, budget=1, platform="alsi", client=client, full=True)
            self.assertEqual(set(self.state(root)["progress"]), {"agsi", "alsi"})
            state = self.state(root)
            state["next_platform"] = "agsi"
            state["scheduler"]["agsi_lane"] = "backfill"
            atomic_write_json(state, root / "state/gie_sync.json")
            sync(root, budget=1, client=client)
            item = self.state(root)["files"][target("agsi")["id"]]
            self.assertNotIn("full_epoch", item)

    def test_failed_backfill_does_not_block_fresh_data(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "backend.collectors.gie.sync.entities",
                side_effect=lambda name, listing: [target(name)],
            ),
        ):
            root = Path(directory)
            client = self.client()
            sync(root, budget=1, platform="alsi", client=client)
            get_rows = client.records.side_effect

            def fetch(name, params, start, end):
                if start < "2020-01-01":
                    raise GieError("Malformed historical page")
                return get_rows(name, params, start, end)

            client.records.side_effect = fetch
            self.assertEqual(sync(root, budget=2, platform="alsi", client=client), 1)
            self.assertGreater(client.records.call_args.args[-2], "2020-01-01")
            item = self.state(root)["files"][target("alsi")["id"]]
            self.assertIn("backfill", item["pending_windows"])
            self.assertNotIn("recent", item["pending_windows"])

    def test_scheduler_interrupt_resumes_unfinished_window(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "backend.collectors.gie.sync.entities",
                side_effect=lambda name, listing: [target(name)],
            ),
        ):
            root = Path(directory)
            client = self.client()
            sync(root, budget=1, platform="alsi", full=True, client=client)
            client.records.side_effect = KeyboardInterrupt()
            with self.assertRaises(KeyboardInterrupt):
                sync(root, budget=1, platform="alsi", full=True, client=client)
            attempted = client.records.call_args.args[-2:]
            client.records.side_effect = self.client().records.side_effect
            sync(root, budget=1, platform="alsi", full=True, client=client)
            self.assertEqual(client.records.call_args.args[-2:], attempted)
            self.assertFalse(
                self.state(root)["files"][target("alsi")["id"]]["pending_windows"]
            )

    def test_missing_clean_snapshot_restored_from_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ent = target("alsi")
            previous = refresh(
                root, self.client(), ent, {}, "2024-01-01", window=["2024-01-01"] * 2
            )
            path = root / "data/clean/gie" / f"{ent['id']}.json"
            original = path.read_bytes()
            path.unlink()
            self.assertEqual(recover(root, ent, previous), previous)
            self.assertEqual(path.read_bytes(), original)

    def test_quoted_credentials_and_unbounded_cooldowns(self):
        error = GieError(
            "headers={\"x-key\": \"different-secret\", 'token': 'another-secret'}"
        )
        reason = diagnostic(error, "alsi")["reason"]
        self.assertNotIn("different-secret", reason)
        self.assertNotIn("another-secret", reason)
        for value in ("999999999", "inf"):
            session = Mock()
            session.get.return_value = Mock(
                status_code=429, headers={"Retry-After": value}
            )
            sleep = Mock()
            with self.assertRaises(GieError) as caught:
                Client("test-placeholder", session, sleep).get("alsi")
            self.assertEqual(caught.exception.category, "rate_limit")
            sleep.assert_not_called()
        self.assertIsNone(number(10**1000))

    def test_dynamic_progress_does_not_rewrite_immutable_history(self):
        from tests.gie_e2e_fixture import build
        from backend.markets.energy.store import Store
        from backend.markets.energy.publish import publish

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            before = build(root)
            state = self.state(root)
            state["progress"] = {"alsi": {"remaining_windows": 99}}
            atomic_write_json(state, root / "state/gie_sync.json")
            store = Store(root)
            try:
                after = publish(store)
            finally:
                store.close()
            self.assertEqual(
                [s["sha256"] for s in before["series"]],
                [s["sha256"] for s in after["series"]],
            )
            self.assertTrue(
                all(
                    s["gie_status"]["platform_progress"]["remaining_windows"] == 99
                    for s in after["series"]
                    if s["source"] == "GIE ALSI"
                )
            )


if __name__ == "__main__":
    unittest.main()
