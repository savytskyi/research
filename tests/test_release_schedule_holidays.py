"""Holiday-delayed releases in lib/release_schedule.py come from the configured publisher rules
(config/data_sources.json via orchestration/schedule.py), the calendar the scheduler and freshness line use."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.common.release_schedule import release_status  # noqa: E402
from backend.orchestration import schedule as rules, source_status  # noqa: E402


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


class HolidayReleaseTest(unittest.TestCase):
    def test_veterans_day_cot_is_expected_monday(self):
        status = release_status("cftc_cot", "2026-11-03", at("2026-11-13T21:00"))
        self.assertEqual(status["next_observation"], "2026-11-10")
        self.assertEqual(status["expected_at"], "2026-11-16T20:30:00+00:00")
        self.assertEqual(status["basis"], "calendar")
        self.assertEqual(
            status["state"], "current"
        )  # the plain Friday rule said 'awaiting'

    def test_veterans_day_does_not_delay_ice_brent(self):
        # ICE Futures Europe published the 10 Nov 2026 report on Friday 13 Nov (ICE CoT notes: Friday 18:30
        # London); only the CFTC report moved to Monday 16 Nov.
        status = release_status("ice_cot", "2026-11-03", at("2026-11-13T21:00"))
        self.assertEqual(status["next_observation"], "2026-11-10")
        self.assertEqual(status["expected_at"], "2026-11-13T18:30:00+00:00")
        self.assertEqual(status["basis"], "calendar")
        self.assertEqual(status["state"], "awaiting")
        self.assertEqual(
            release_status("ice_cot", "2026-11-03", at("2026-11-13T18:29"))["state"],
            "current",
        )
        sources = {source["id"]: source for source in source_status.load_sources(ROOT)}
        rule = sources["ice_cot"]["schedule"]
        self.assertFalse(rule.get("holiday_delay"))
        self.assertEqual(
            rules.next_release(rule, at("2026-11-12T00:00")), at("2026-11-13T18:30")
        )
        self.assertEqual(
            rules.next_release(sources["cftc_cot"]["schedule"], at("2026-11-12T00:00")),
            at("2026-11-16T20:30"),
        )

    def test_each_cot_leg_has_its_own_next_report_on_14_nov_2026(self):
        now = at("2026-11-14T12:00")
        brent = release_status(
            "ice_cot", "2026-11-10", now
        )  # ICE Brent: Nov 10 published Fri 13 Nov
        self.assertEqual(
            (brent["next_observation"], brent["expected_at"], brent["state"]),
            ("2026-11-17", "2026-11-20T18:30:00+00:00", "current"),
        )
        wti = release_status(
            "cftc_cot", "2026-11-03", now
        )  # CFTC WTI: Nov 10 pending until Mon 16 Nov
        self.assertEqual(
            (wti["next_observation"], wti["expected_at"], wti["state"]),
            ("2026-11-10", "2026-11-16T20:30:00+00:00", "current"),
        )
        self.assertEqual(
            release_status("cftc_cot", "2026-11-03", at("2026-11-16T20:31"))["state"],
            "awaiting",
        )

    def test_ice_release_follows_london_daylight_saving(self):
        self.assertEqual(
            release_status("ice_cot", "2026-09-29", at("2026-10-01"))["expected_at"],
            "2026-10-09T17:30:00+00:00",
        )
        self.assertEqual(
            release_status("ice_cot", "2026-12-01", at("2026-12-01"))["expected_at"],
            "2026-12-11T18:30:00+00:00",
        )

    def test_veterans_day_wpsr_is_expected_thursday_1100_et(self):
        status = release_status("eia_wpsr", "2026-10-30", at("2026-11-12T12:00"))
        self.assertEqual(status["expected_at"], "2026-11-12T16:00:00+00:00")
        self.assertEqual(status["state"], "current")
        # The grace period moves with the release: not overdue at the plain rule's Thursday 13:00 ET deadline.
        self.assertEqual(
            release_status("eia_wpsr", "2026-10-30", at("2026-11-12T18:10"))["state"],
            "awaiting",
        )

    def test_gas_storage_uses_reference_week_holiday_override(self):
        status = release_status("eia_wngsr", "2026-11-13", at("2026-11-25T18:00"))
        self.assertEqual(status["next_observation"], "2026-11-20")
        self.assertEqual(status["expected_at"], "2026-11-25T17:00:00+00:00")
        self.assertEqual(status["state"], "awaiting")
        self.assertEqual(status["basis"], "calendar")

    def test_gas_storage_is_due_thursday_not_with_the_wednesday_wpsr(self):
        # Week ending Fri 27 Nov 2026 -> week ending 4 Dec released Thu 10 Dec 10:30 ET (15:30 UTC).
        self.assertEqual(
            release_status("eia_wngsr", "2026-11-27", at("2026-12-10T09:00"))["state"],
            "current",
        )
        status = release_status("eia_wngsr", "2026-11-27", at("2026-12-10T15:30"))
        self.assertEqual(
            (
                status["next_observation"],
                status["expected_at"],
                status["state"],
                status["basis"],
            ),
            ("2026-12-04", "2026-12-10T15:30:00+00:00", "awaiting", "rule"),
        )
        self.assertEqual(
            release_status("eia_wngsr", "2026-11-27", at("2026-12-11T18:00"))["state"],
            "overdue",
        )
        # The same date on the petroleum calendar was due the day before.
        self.assertEqual(
            release_status("eia_wpsr", "2026-11-27", at("2026-12-10T09:00"))["state"],
            "awaiting",
        )

    def test_gas_collection_follows_publisher_exceptions(self):
        gas = next(
            source
            for source in source_status.load_sources(ROOT)
            if source["id"] == "eia_gas_weekly"
        )
        self.assertEqual(
            rules.next_release(gas["schedule"], at("2026-11-12T00:00")),
            at("2026-11-13T15:30"),
        )
        self.assertEqual(
            rules.next_release(gas["schedule"], at("2026-11-24T00:00")),
            at("2026-11-25T17:00"),
        )
        self.assertEqual(
            rules.next_release(gas["schedule"], at("2026-12-09T00:00")),
            at("2026-12-10T15:30"),
        )

    def test_juneteenth_friday_moves_cot_to_monday_and_the_next_week_is_unaffected(
        self,
    ):
        self.assertEqual(
            release_status("cftc_cot", "2026-06-09", at("2026-06-01"))["expected_at"],
            "2026-06-22T19:30:00+00:00",
        )
        self.assertEqual(
            release_status("cftc_cot", "2026-06-16", at("2026-06-01"))["expected_at"],
            "2026-06-26T19:30:00+00:00",
        )

    def test_ordinary_weeks_are_unchanged(self):
        status = release_status("cftc_cot", "2026-09-29", at("2026-10-09T19:30"))
        self.assertEqual(status["expected_at"], "2026-10-09T19:30:00+00:00")
        self.assertEqual(status["state"], "awaiting")

    def test_matches_the_scheduler_calendar_for_every_week_of_2026(self):
        sources = {source["id"]: source for source in source_status.load_sources(ROOT)}
        for schedule, source, first in (
            ("cftc_cot", "cftc_cot", date(2026, 1, 6)),
            ("eia_wpsr", "eia_weekly", date(2026, 1, 2)),
            ("ice_cot", "ice_cot", date(2026, 1, 6)),
        ):
            for week in range(51):
                observation = first + timedelta(days=7 * week)
                expected = datetime.fromisoformat(
                    release_status(schedule, observation, at("2026-01-01T00:00"))[
                        "expected_at"
                    ]
                )
                scheduled = rules.next_release(
                    sources[source]["schedule"], expected - timedelta(seconds=1)
                )
                self.assertEqual(expected, scheduled, (schedule, observation))

    def test_without_the_config_the_plain_rule_is_used_and_labelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "none.json"
            status = release_status(
                "cftc_cot", "2026-11-03", at("2026-11-13T21:00"), config=missing
            )
            self.assertEqual(status["expected_at"], "2026-11-13T20:30:00+00:00")
            self.assertEqual(status["basis"], "rule")
            config = Path(tmp) / "data_sources.json"
            config.write_text(
                json.dumps(
                    {
                        "sources": [
                            {
                                "id": "cftc_cot",
                                "schedule": {
                                    "kind": "weekly",
                                    "weekday": 4,
                                    "time": "15:30",
                                    "timezone": "America/New_York",
                                    "holiday_delay": True,
                                },
                            }
                        ]
                    }
                )
            )
            self.assertEqual(
                release_status(
                    "cftc_cot", "2026-11-03", at("2026-11-13T21:00"), config=config
                )["expected_at"],
                "2026-11-16T20:30:00+00:00",
            )

    def test_approximate_schedules_keep_their_rule(self):
        self.assertEqual(
            release_status("mysteel_weekly", "2026-11-05", at("2026-11-12T00:00"))[
                "basis"
            ],
            "rule",
        )


if __name__ == "__main__":
    unittest.main()
