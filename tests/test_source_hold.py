import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.common.source_hold import MAX_HOLD, clear_hold, read_hold, set_hold

NOW = datetime(2026, 11, 15, 5, 0, tzinfo=timezone.utc)


class SourceHoldTests(unittest.TestCase):
    def test_set_read_expire_clear(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertIsNone(read_hold(temp, "opec", NOW))
            set_hold(
                temp,
                "opec",
                NOW + timedelta(hours=6),
                kind="access_restricted",
                reason="HTTP 403",
                now=NOW,
            )
            hold = read_hold(temp, "opec", NOW + timedelta(hours=1))
            self.assertEqual(
                (hold["kind"], hold["until"]),
                ("access_restricted", "2026-11-15T11:00:00+00:00"),
            )
            self.assertIsNone(read_hold(temp, "opec", NOW + timedelta(hours=6)))
            clear_hold(temp, "opec")
            self.assertFalse(Path(temp, "state/source_holds/opec.json").exists())
            clear_hold(temp, "opec")  # idempotent

    def test_hold_is_capped_and_kind_is_validated(self):
        with tempfile.TemporaryDirectory() as temp:
            hold = set_hold(
                temp,
                "census_trade",
                NOW + timedelta(days=60),
                kind="access_restricted",
                reason="x",
                now=NOW,
            )
            self.assertEqual(
                hold["until"], (NOW + MAX_HOLD).isoformat(timespec="seconds")
            )
            # A hand-edited file cannot extend past set_at + MAX_HOLD either.
            path = Path(temp, "state/source_holds/census_trade.json")
            path.write_text(
                path.read_text().replace(hold["until"], "2030-01-01T00:00:00+00:00")
            )
            self.assertIsNone(
                read_hold(temp, "census_trade", NOW + MAX_HOLD + timedelta(seconds=1))
            )
            with self.assertRaises(ValueError):
                set_hold(temp, "x", NOW, kind="generic_error", reason="", now=NOW)
            with self.assertRaises(ValueError):
                set_hold(
                    temp,
                    "x",
                    "not-a-timestamp",
                    kind="access_restricted",
                    reason="",
                    now=NOW,
                )
            path.write_text("{not json")
            self.assertIsNone(read_hold(temp, "census_trade", NOW))


if __name__ == "__main__":
    unittest.main()
