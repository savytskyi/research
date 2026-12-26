"""Event database: release matching, revisions, units, surprises and the consensus lock (offline)."""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import pytest

from backend.analytics.events import api, eia_wpsr, stats
from backend.analytics.events.release_calendar import is_holiday, weekly_release
from backend.analytics.events.store import EventError, EventStore, load_config
from backend.analytics.events.units import convert, parse_expectation
from backend.storage.path_io import atomic_write_bytes, read_data_bytes, remove_data

ROOT = Path(__file__).resolve().parents[1]
CONFIG = load_config(ROOT)
WPSR = CONFIG["types"]["eia_wpsr"]
UTC = timezone.utc


def ny(day, hour, minute=0):
    """UTC instant for New York wall time (EDT before Nov 1 2026, EST after)."""
    offset = 4 if date(2026, 3, 8) <= day < date(2026, 11, 1) else 5
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC) + timedelta(
        hours=offset
    )


class Fixture:
    """A temporary repository root with clean EIA tables and a fresh event database."""

    LEVELS = {  # source units; one value per week ending, oldest first
        "us_commercial_crude_stocks_weekly": 420000,
        "cushing_crude_stocks_weekly": 22000,
        "us_gasoline_stocks_weekly": 220000,
        "us_distillate_stocks_weekly": 115000,
        "us_refinery_utilization_weekly": 90.0,
        "us_crude_production_weekly": 13500,
        "us_crude_imports_weekly": 6200,
        "us_crude_exports_weekly": 4000,
        "us_gasoline_product_supplied_weekly": 8800,
        "us_distillate_product_supplied_weekly": 3700,
        "us_jetfuel_product_supplied_weekly": 1700,
    }

    def __init__(self, config=None):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        self.config = json.loads(json.dumps(config or CONFIG))
        self.config["types"]["eia_wpsr"]["backfill_since"] = "2026-01-01"
        (self.root / "config/events.json").write_text(json.dumps(self.config))
        self.tables = {name: {} for name in self.LEVELS}
        self.db = self.root / "events.sqlite3"

    def close(self):
        shutil.rmtree(self.root)

    def set(self, dataset, period, value, first_seen=None):
        self.tables[dataset][period] = (value, first_seen or "")

    def write(self):
        units = {m["dataset"]: m["source_unit"] for m in WPSR["metrics"]}
        for dataset, rows in self.tables.items():
            path = self.root / "data/clean/eia" / f"{dataset}.csv"
            path.parent.mkdir(parents=True, exist_ok=True)
            lines = [
                "period,series,series-description,value,units,first_seen_at,revision_first_seen_at"
            ]
            lines += [
                f'{p},X,"desc",{v},{units[dataset]},{s},{s}'
                for p, (v, s) in sorted(rows.items())
            ]
            atomic_write_bytes(path, ("\n".join(lines) + "\n").encode())

    def seed(self, weeks, *, first_seen=None):
        """Weeks of plausible data for every dataset; level rises by step each week."""
        for dataset, base in self.LEVELS.items():
            for i, week in enumerate(weeks):
                self.set(
                    dataset, week, base + i * (1000 if base > 10000 else 1), first_seen
                )
        self.write()

    def store(self):
        return EventStore(self.db, self.config)

    def sync(self, now):
        store = self.store()
        try:
            return eia_wpsr.sync(store, self.root, now)
        finally:
            store.close()

    def api(self, action, params, now):
        return api.run(action, params, db_path=self.db, now=now, config=self.config)


def fridays(start, count):
    first = date.fromisoformat(start)
    return [(first + timedelta(weeks=i)).isoformat() for i in range(count)]


class UnitsTest(unittest.TestCase):
    def test_source_unit_conversion(self):
        self.assertAlmostEqual(convert(-1800, "MBBL", "million barrels"), -1.8)
        self.assertEqual(convert(13450, "MBBL/D", "kb/d"), 13450)
        self.assertEqual(convert(91.2, "%", "percentage points"), 91.2)
        self.assertIsNone(convert(None, "MBBL", "million barrels"))
        with self.assertRaises(ValueError):
            convert(1, "MBBL", "kb/d")

    def test_consensus_entry_parsing(self):
        mb = "million barrels"
        self.assertEqual(parse_expectation("-1.8m", mb), -1.8)
        self.assertEqual(parse_expectation("+0.4M", mb), 0.4)
        self.assertEqual(parse_expectation("-700k", mb), -0.7)
        self.assertEqual(parse_expectation("-1,800k", mb), -1.8)
        self.assertEqual(
            parse_expectation("−0.7", mb), -0.7
        )  # typographic minus from a pasted poll
        self.assertEqual(parse_expectation(-0.7, mb), -0.7)
        self.assertEqual(parse_expectation("13.45m", "kb/d"), 13450)
        self.assertEqual(parse_expectation("13450", "kb/d"), 13450)
        self.assertEqual(parse_expectation("+0.5pp", "percentage points"), 0.5)
        self.assertIsNone(parse_expectation("", mb))
        self.assertIsNone(parse_expectation(None, mb))
        for bad, units in (
            ("abc", mb),
            ("1.2x", mb),
            ("0.5m", "percentage points"),
            ("1,80k", mb),
            (float("nan"), mb),
            (True, mb),
        ):
            with self.assertRaises(ValueError, msg=bad):
                parse_expectation(bad, units)


class SurpriseTest(unittest.TestCase):
    def test_absolute_and_percentage(self):
        self.assertEqual(
            stats.surprise(-3.2, -1.8, "change"), (-1.4, None)
        )  # % of a change is meaningless
        value, pct = stats.surprise(13600, 13500, "level")
        self.assertEqual(value, 100)
        self.assertAlmostEqual(pct, 0.740741, places=5)
        self.assertEqual(
            stats.surprise(1.0, None, "level"), (None, None)
        )  # no consensus -> no surprise
        self.assertEqual(stats.surprise(5, 0, "level"), (5, None))

    def test_standardized_surprise_needs_history(self):
        self.assertEqual(stats.surprise_stats(1.0, [0.5, -0.5], 8), (None, None, 2))
        prior = [1, -1, 2, -2, 1, -1, 2, -2]
        z, percentile, n = stats.surprise_stats(3.0, prior, 8)
        self.assertEqual(n, 8)
        self.assertAlmostEqual(
            z, 3.0 / 1.6903085, places=5
        )  # surprise / sample std, not demeaned
        self.assertEqual(percentile, 100.0)
        self.assertEqual(
            stats.surprise_stats(-1.0, prior, 8)[1], 50.0
        )  # |surprise| rank
        self.assertEqual(
            stats.surprise_stats(1.0, [1.0] * 8, 8)[0], None
        )  # zero spread

    def test_move_is_demeaned(self):
        z, percentile, n = stats.move_stats(12.0, [10, 10, 12, 8, 10], 5)
        self.assertAlmostEqual(z, 2 / 1.4142136, places=5)
        self.assertEqual((percentile, n), (100.0, 5))
        self.assertEqual(
            stats.move_stats(10.0, [10, 10, 12, 8, 10], 5)[:2], (0.0, 80.0)
        )


class CalendarTest(unittest.TestCase):
    release = WPSR["release"]

    def test_regular_wednesday_follows_daylight_saving(self):
        self.assertEqual(
            weekly_release(date(2026, 9, 25), self.release),
            (ny(date(2026, 9, 30), 10, 30), "rule"),
        )
        self.assertEqual(
            weekly_release(date(2026, 12, 4), self.release)[0],
            datetime(2026, 12, 9, 15, 30, tzinfo=UTC),
        )

    def test_federal_holiday_delays_to_thursday_11(self):
        self.assertTrue(is_holiday(date(2026, 10, 12)))  # Columbus Day
        self.assertEqual(
            weekly_release(date(2026, 10, 9), self.release),
            (ny(date(2026, 10, 15), 11), "holiday_rule"),
        )
        # New Year's Day on a Wednesday (2025).
        self.assertEqual(
            weekly_release(date(2024, 12, 27), self.release)[0],
            datetime(2025, 1, 2, 16, 0, tzinfo=UTC),
        )
        # Thanksgiving Thursday does not move a Wednesday release.
        self.assertEqual(weekly_release(date(2026, 11, 20), self.release)[1], "rule")
        # Saturday New Year's Day (2022) is observed Friday December 31, 2021.
        self.assertTrue(is_holiday(date(2021, 12, 31)))

    def test_override(self):
        moved = weekly_release(
            date(2026, 10, 9), self.release, {"2026-10-09": "2026-10-14T10:30:00-04:00"}
        )
        self.assertEqual(
            moved, (datetime(2026, 10, 14, 14, 30, tzinfo=UTC), "override")
        )
        with self.assertRaises(ValueError):
            weekly_release(
                date(2026, 10, 9), self.release, {"2026-10-09": "2026-10-14T10:30:00"}
            )


class MatchingTest(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.close()

    def test_gas_schedule_uses_published_exceptions_and_regular_thursdays(self):
        gas = CONFIG["types"]["eia_wngsr"]
        self.assertEqual(
            eia_wpsr.schedule(gas, date(2026, 11, 20)),
            (ny(date(2026, 11, 25), 12), "override"),
        )
        self.assertEqual(
            eia_wpsr.schedule(gas, date(2026, 9, 4)),
            (ny(date(2026, 9, 10), 10, 30), "rule"),
        )
        self.assertEqual(parse_expectation("−70 Bcf", "Bcf"), -70)

    def test_reference_must_be_friday(self):
        self.assertEqual(eia_wpsr.match_reference("2026-10-02"), date(2026, 10, 2))
        with self.assertRaises(ValueError):
            eia_wpsr.match_reference("2026-10-01")
        with self.assertRaises(ValueError):
            eia_wpsr.match_reference("nan")

    def test_change_basis_and_gaps(self):
        crude = next(m for m in WPSR["metrics"] if m["metric"] == "crude_inventories")
        rows = [
            ("2026-09-04", "420000", ""),
            ("2026-09-11", "418200", ""),
            ("2026-09-25", "419000", "x"),
            ("2026-10-02", "", ""),
        ]
        records = eia_wpsr.weekly_records(rows, crude)
        self.assertIsNone(records[0]["value"])
        self.assertAlmostEqual(records[1]["value"], -1.8)
        self.assertAlmostEqual(records[1]["level"], 418.2)
        self.assertIsNone(
            records[2]["value"]
        )  # two-week gap: no multi-week "weekly change"
        self.assertIsNone(records[3]["level"])  # missing value is not zero
        exports = next(m for m in WPSR["metrics"] if m["metric"] == "crude_exports")
        self.assertEqual(eia_wpsr.weekly_records(rows[:2], exports)[1]["prior"], 420000)

    def test_weekly_change_is_available_only_after_both_revision_receipts(self):
        crude = next(m for m in WPSR["metrics"] if m["metric"] == "crude_inventories")
        first, later = "2026-10-07T15:00:00+00:00", "2026-10-07T21:00:00+00:00"
        before = ("2026-09-25", "420000", "2026-09-30T15:00:00+00:00")

        def available(prior_seen, own_seen):
            rows = [(*before, prior_seen), ("2026-10-02", "419000", first, own_seen)]
            return eia_wpsr.weekly_records(rows, crude)[-1]["available_at"]

        self.assertEqual(available(before[2], first), datetime.fromisoformat(first))
        self.assertEqual(available(first, first), datetime.fromisoformat(first))
        self.assertIsNone(available("", first))
        self.assertIsNone(available(before[2], ""))
        for revision in (available(before[2], later), available(later, first)):
            self.assertGreater(revision, datetime.fromisoformat(first))
            self.assertEqual(revision, datetime.fromisoformat(later))

    def test_backfill_creates_released_and_upcoming_events(self):
        self.fx.seed(fridays("2026-01-02", 40))  # through 2026-10-02
        self.fx.set("us_crude_production_weekly", "2026-10-01", 13000)  # not a Friday
        self.fx.write()
        report = self.fx.sync(datetime(2026, 10, 13, 12, tzinfo=UTC))
        self.assertEqual(report["attached"], 40)
        self.assertEqual(report["anomalies"][0]["period"], "2026-10-01")
        self.assertEqual(
            report["upcoming"][:2], ["eia_wpsr:2026-10-09", "eia_wpsr:2026-10-16"]
        )
        latest = self.fx.api(
            "event", {"id": "eia_wpsr:2026-10-02"}, datetime(2026, 10, 13, tzinfo=UTC)
        )
        crude = latest["metrics"][0]
        self.assertEqual(
            (crude["metric"], crude["units"], crude["basis"]),
            ("crude_inventories", "million barrels", "change"),
        )
        self.assertAlmostEqual(crude["actual"], 1.0)
        self.assertEqual(
            crude["actual_quality"], "current_vintage"
        )  # the backfill had no timely capture receipt
        older = self.fx.api(
            "event", {"id": "eia_wpsr:2026-09-25"}, datetime(2026, 10, 13, tzinfo=UTC)
        )["metrics"][0]
        self.assertEqual(older["actual_quality"], "current_vintage")
        self.assertIsNone(
            older["previous"]
        )  # original first print unknown for backfilled history
        self.assertAlmostEqual(older["revised_previous"], 1.0)
        self.assertIsNone(older["expected"])
        self.assertIsNone(older["surprise_abs"])
        self.assertIsNotNone(older["move_history_n"])
        again = self.fx.sync(datetime(2026, 10, 13, 13, tzinfo=UTC))
        self.assertEqual((again["attached"], again["revisions"]), (0, []))

    def test_missing_dataset_leaves_metric_null(self):
        self.fx.seed(fridays("2026-01-02", 10))
        remove_data(
            self.fx.root / "data/clean/eia/us_jetfuel_product_supplied_weekly.csv"
        )
        report = self.fx.sync(datetime(2026, 3, 20, tzinfo=UTC))
        self.assertEqual(report["errors"][0]["metric"], "jet_supplied")
        body = self.fx.api(
            "event", {"id": "eia_wpsr:2026-03-06"}, datetime(2026, 3, 20, tzinfo=UTC)
        )
        jet = next(m for m in body["metrics"] if m["metric"] == "jet_supplied")
        self.assertEqual(body["status"], "released")
        self.assertIsNone(jet["actual"])

    def test_unexpected_units_are_rejected(self):
        self.fx.seed(fridays("2026-01-02", 3))
        path = self.fx.root / "data/clean/eia/cushing_crude_stocks_weekly.csv"
        atomic_write_bytes(
            path, read_data_bytes(path).decode().replace(",MBBL,", ",MBBL/D,").encode()
        )
        report = self.fx.sync(datetime(2026, 1, 20, tzinfo=UTC))
        self.assertIn("units", report["errors"][0]["error"])


class WorkflowTest(unittest.TestCase):
    """Enter consensus before the release, sync the official data, surprises appear; nothing is overwritten."""

    def setUp(self):
        self.fx = Fixture()
        self.weeks = fridays("2026-01-02", 39)  # through 2026-09-25
        self.fx.seed(self.weeks, first_seen="2026-09-30T15:05:00+00:00")
        self.fx.sync(datetime(2026, 10, 1, tzinfo=UTC))
        self.eid = "eia_wpsr:2026-10-02"
        self.before = datetime(2026, 10, 6, 20, tzinfo=UTC)
        self.release = datetime(2026, 10, 7, 14, 30, tzinfo=UTC)

    def tearDown(self):
        self.fx.close()

    def release_week(
        self, crude, gasoline, distillate, seen="2026-10-07T14:41:00+00:00", revise=None
    ):
        last = {d: rows[self.weeks[-1]][0] for d, rows in self.fx.tables.items()}
        for dataset, value in last.items():
            self.fx.set(dataset, "2026-10-02", value, seen)
        self.fx.set(
            "us_commercial_crude_stocks_weekly",
            "2026-10-02",
            last["us_commercial_crude_stocks_weekly"] + crude,
            seen,
        )
        self.fx.set(
            "us_gasoline_stocks_weekly",
            "2026-10-02",
            last["us_gasoline_stocks_weekly"] + gasoline,
            seen,
        )
        self.fx.set(
            "us_distillate_stocks_weekly",
            "2026-10-02",
            last["us_distillate_stocks_weekly"] + distillate,
            seen,
        )
        for dataset, period, value in revise or ():
            self.fx.set(dataset, period, value, self.fx.tables[dataset][period][1])
        self.fx.write()
        return self.fx.sync(self.release + timedelta(minutes=15))

    def test_consensus_then_release_then_frozen(self):
        upcoming = self.fx.api("upcoming", {"type": "eia_wpsr"}, self.before)["events"][
            0
        ]
        self.assertEqual(
            (upcoming["id"], upcoming["display_status"], upcoming["consensus_entered"]),
            (self.eid, "upcoming", 0),
        )
        body = self.fx.api(
            "expect",
            {
                "id": self.eid,
                "values": {
                    "crude": "-1.8m",
                    "gasoline": "+0.4m",
                    "distillate": "-0.7m",
                },
                "source": "Example survey",
            },
            self.before,
        )
        self.assertEqual(body["consensus_entered"], 3)
        # Revised before the release: the log keeps both, the latest pre-release entry is effective.
        self.fx.api(
            "expect",
            {"id": self.eid, "values": {"crude": "-2.0m"}},
            self.before + timedelta(hours=1),
        )
        self.assertEqual(
            self.fx.api("upcoming", {}, self.release - timedelta(minutes=1))["events"][
                0
            ]["display_status"],
            "upcoming",
        )
        self.assertEqual(
            self.fx.api("upcoming", {}, self.release + timedelta(minutes=1))["events"][
                0
            ]["display_status"],
            "awaiting",
        )

        report = self.release_week(crude=-3186, gasoline=382, distillate=-42)
        self.assertEqual(report["attached"], 1)
        body = self.fx.api("event", {"id": self.eid}, self.release + timedelta(hours=1))
        self.assertEqual(
            (body["status"], body["released_at"], body["released_basis"]),
            ("released", "2026-10-07T14:30:00Z", "schedule_confirmed"),
        )
        m = {x["metric"]: x for x in body["metrics"]}
        self.assertEqual(m["crude_inventories"]["expected"], -2.0)
        self.assertAlmostEqual(m["crude_inventories"]["actual"], -3.186)
        self.assertAlmostEqual(m["crude_inventories"]["surprise_abs"], -1.186)
        self.assertIsNone(m["crude_inventories"]["surprise_pct"])
        self.assertEqual(m["crude_inventories"]["surprise_history_n"], 0)
        self.assertIsNone(m["crude_inventories"]["surprise_z"])
        self.assertAlmostEqual(m["gasoline_inventories"]["surprise_abs"], -0.018)
        self.assertAlmostEqual(m["distillate_inventories"]["surprise_abs"], 0.658)
        self.assertIsNone(
            m["cushing_inventories"]["expected"]
        )  # never entered: unavailable, not zero
        self.assertIsNone(m["cushing_inventories"]["surprise_abs"])
        self.assertEqual(
            [
                e["value"]
                for e in body["expectation_log"]
                if e["metric"] == "crude_inventories"
            ],
            [-1.8, -2.0],
        )

        with self.assertRaises(EventError) as locked:
            self.fx.api(
                "expect",
                {"id": self.eid, "values": {"crude": "-3.1m"}},
                self.release + timedelta(hours=1),
            )
        self.assertEqual(locked.exception.status, 409)
        with self.assertRaises(EventError) as overwrite:
            self.fx.api(
                "expect",
                {"id": self.eid, "values": {"crude": "-3.1m"}, "backfill": True},
                self.release + timedelta(hours=1),
            )
        self.assertEqual(overwrite.exception.status, 409)
        # Backfill may fill a consensus that was never entered, and is labelled as such.
        body = self.fx.api(
            "expect",
            {"id": self.eid, "values": {"cushing": "+0.1m"}, "backfill": True},
            self.release + timedelta(hours=2),
        )
        cushing = next(
            x for x in body["metrics"] if x["metric"] == "cushing_inventories"
        )
        self.assertEqual(
            (cushing["expected"], cushing["expected_quality"]), (0.1, "backfilled")
        )
        # A later sync never touches the frozen expectation.
        self.fx.sync(self.release + timedelta(days=1))
        crude = self.fx.api(
            "event", {"id": self.eid}, self.release + timedelta(days=1)
        )["metrics"][0]
        self.assertEqual(crude["expected"], -2.0)

    def test_expectation_locks_at_scheduled_time_even_without_data(self):
        with self.assertRaises(EventError) as locked:
            self.fx.api(
                "expect", {"id": self.eid, "values": {"crude": "-1m"}}, self.release
            )
        self.assertEqual(locked.exception.status, 409)
        with self.assertRaises(EventError) as early:
            self.fx.api(
                "expect",
                {"id": self.eid, "values": {"crude": "-1m"}, "backfill": True},
                self.before,
            )
        self.assertEqual(early.exception.status, 400)
        with self.assertRaises(EventError) as bad:
            self.fx.api(
                "expect", {"id": self.eid, "values": {"crude": "lots"}}, self.before
            )
        self.assertEqual(bad.exception.status, 400)
        with self.assertRaises(EventError) as unknown:
            self.fx.api(
                "expect", {"id": self.eid, "values": {"naphtha": "1"}}, self.before
            )
        self.assertEqual(unknown.exception.status, 400)

    def test_revisions_keep_original_previous(self):
        # 2026-09-25 was attached live (newest when synced): its first print is known.
        first = self.fx.api("event", {"id": "eia_wpsr:2026-09-25"}, self.before)[
            "metrics"
        ][0]
        self.assertEqual(first["actual_quality"], "first_release")
        self.assertAlmostEqual(first["actual"], 1.0)
        # The next release revises the 2026-09-25 crude level by +500 kbbl.
        prior_level = self.fx.tables["us_commercial_crude_stocks_weekly"]["2026-09-25"][
            0
        ]
        report = self.release_week(
            crude=-3000,
            gasoline=0,
            distillate=0,
            revise=[
                ("us_commercial_crude_stocks_weekly", "2026-09-25", prior_level + 500)
            ],
        )
        self.assertEqual(
            report["revisions"],
            [
                dict(
                    event_id="eia_wpsr:2026-09-25",
                    metric="crude_inventories",
                    old=1.0,
                    new=1.5,
                )
            ],
        )
        body = self.fx.api("event", {"id": self.eid}, self.release + timedelta(hours=1))
        crude = body["metrics"][0]
        self.assertAlmostEqual(crude["previous"], 1.0)  # as originally reported
        self.assertAlmostEqual(
            crude["revised_previous"], 1.5
        )  # as shown in this release
        self.assertAlmostEqual(crude["previous_revision"], 0.5)
        self.assertAlmostEqual(
            crude["actual"], -3.5
        )  # change from the revised prior level
        old = self.fx.api(
            "event", {"id": "eia_wpsr:2026-09-25"}, self.release + timedelta(hours=1)
        )
        self.assertAlmostEqual(old["metrics"][0]["actual"], 1.0)  # frozen first print
        self.assertAlmostEqual(
            old["metrics"][0]["actual_latest"], 1.5
        )  # latest vintage
        self.assertEqual(old["revisions"][0]["field"], "actual")
        # Re-syncing the same vintage logs nothing new.
        self.assertEqual(
            self.fx.sync(self.release + timedelta(days=1))["revisions"], []
        )

    def test_late_or_early_collection_does_not_invent_a_release_time(self):
        self.release_week(
            crude=0, gasoline=0, distillate=0, seen="2026-10-07T12:00:00+00:00"
        )
        body = self.fx.api("event", {"id": self.eid}, self.release + timedelta(hours=1))
        self.assertEqual(
            (body["released_at"], body["released_basis"]),
            (None, "seen_before_schedule"),
        )

    def test_consensus_entered_after_the_data_existed_is_excluded(self):
        # The calendar said 14:30 but EIA published (and we collected) at 12:00: the 13:00 entry saw the data.
        self.fx.api(
            "expect",
            {"id": self.eid, "values": {"crude": "-1.8m"}},
            datetime(2026, 10, 7, 10, tzinfo=UTC),
        )
        self.fx.api(
            "expect",
            {"id": self.eid, "values": {"crude": "-3.0m", "gasoline": "+1m"}},
            datetime(2026, 10, 7, 13, tzinfo=UTC),
        )
        self.release_week(
            crude=-3186, gasoline=0, distillate=0, seen="2026-10-07T12:00:00+00:00"
        )
        body = self.fx.api("event", {"id": self.eid}, self.release + timedelta(hours=1))
        m = {x["metric"]: x for x in body["metrics"]}
        self.assertEqual(m["crude_inventories"]["expected"], -1.8)
        self.assertEqual(
            m["crude_inventories"]["expected_entered_at"], "2026-10-07T10:00:00Z"
        )
        self.assertAlmostEqual(m["crude_inventories"]["surprise_abs"], -1.386)
        self.assertIsNone(
            m["gasoline_inventories"]["expected"]
        )  # only a late entry existed
        self.assertIsNone(m["gasoline_inventories"]["surprise_abs"])
        excluded = {
            (r["metric"], r["old_value"], r["new_value"])
            for r in body["revisions"]
            if r["field"] == "expected_excluded"
        }
        self.assertEqual(
            excluded,
            {("crude_inventories", -3.0, -1.8), ("gasoline_inventories", 1.0, None)},
        )
        self.assertEqual(len(body["expectation_log"]), 3)  # the log keeps everything

    def test_override_corrects_a_released_event(self):
        self.release_week(
            crude=0, gasoline=0, distillate=0, seen="2026-10-07T12:05:00+00:00"
        )
        self.assertEqual(
            self.fx.api("event", {"id": self.eid}, self.release)["released_basis"],
            "seen_before_schedule",
        )
        self.fx.config["types"]["eia_wpsr"]["schedule_overrides"] = {
            "2026-10-02": "2026-10-07T08:00:00-04:00"
        }
        self.fx.sync(self.release + timedelta(days=1))
        body = self.fx.api("event", {"id": self.eid}, self.release + timedelta(days=1))
        self.assertEqual(
            (
                body["scheduled_at"],
                body["schedule_basis"],
                body["released_at"],
                body["released_basis"],
            ),
            (
                "2026-10-07T12:00:00Z",
                "override",
                "2026-10-07T12:00:00Z",
                "schedule_confirmed",
            ),
        )


# CPU-bound (~35-95 s alone at load average 90): beyond the default 120 s under a loaded parallel run.
@pytest.mark.timeout(300)
class StandardizedSurpriseHistoryTest(unittest.TestCase):
    def test_z_uses_only_earlier_events(self):
        fx = Fixture()
        try:
            weeks = fridays("2026-01-02", 14)
            fx.seed(weeks[:1])
            fx.sync(datetime(2026, 1, 3, tzinfo=UTC))
            surprises = [1, -1, 2, -2, 1, -1, 2, -2, 3, 0.5, -0.5, 1, 4]
            for i, week in enumerate(weeks[1:]):
                eid = f"eia_wpsr:{week}"
                scheduled = weekly_release(date.fromisoformat(week), WPSR["release"])[0]
                # actual change is +1.0 (seed step); enter expected so that actual - expected = surprise
                fx.api(
                    "expect",
                    {"id": eid, "values": {"crude": str(1.0 - surprises[i])}},
                    scheduled - timedelta(days=1),
                )
                for dataset, base in Fixture.LEVELS.items():
                    fx.set(
                        dataset, week, base + (i + 1) * (1000 if base > 10000 else 1)
                    )
                fx.write()
                fx.sync(scheduled + timedelta(minutes=20))
            rows = fx.api(
                "historical",
                {"type": "eia_wpsr", "metric": "crude", "limit": 20},
                datetime(2026, 4, 30, tzinfo=UTC),
            )["rows"]
            by_week = {r["reference_period"]: r for r in rows}
            ninth = by_week[weeks[8]]  # 8th surprise: only 7 earlier
            self.assertEqual(
                (ninth["surprise_history_n"], ninth["surprise_z"]), (7, None)
            )
            tenth = by_week[weeks[9]]  # 9th surprise (3.0) vs the 8 before it
            self.assertEqual(tenth["surprise_history_n"], 8)
            self.assertAlmostEqual(tenth["surprise_z"], 3.0 / 1.6903085, places=4)
            self.assertEqual(tenth["surprise_percentile"], 100.0)
            self.assertEqual(rows[0]["reference_period"], weeks[-1])  # newest first
        finally:
            fx.close()


class ApiTest(unittest.TestCase):
    def test_validation(self):
        fx = Fixture()
        try:
            fx.seed(fridays("2026-01-02", 3))
            fx.sync(datetime(2026, 1, 20, tzinfo=UTC))
            now = datetime(2026, 1, 20, tzinfo=UTC)
            for action, params, status in (
                ("nope", {}, 404),
                ("historical", {"limit": "0"}, 400),
                ("historical", {"type": "cpi_typo"}, 404),
                ("event", {}, 400),
                ("event", {"id": "eia_wpsr:1999-01-01"}, 404),
                ("historical", {"metric": "crude"}, 400),
                ("expect", {"id": "eia_wpsr:2026-01-23", "values": []}, 400),
            ):
                with self.assertRaises(EventError, msg=action) as error:
                    fx.api(action, params, now)
                self.assertEqual(error.exception.status, status, (action, params))
            types = {t["event_type"]: t for t in fx.api("types", {}, now)["types"]}
            self.assertTrue(types["eia_wpsr"]["active"])
            self.assertFalse(types["fomc"]["active"])  # declared for later, same schema
            overdue = fx.api("upcoming", {}, datetime(2026, 2, 20, tzinfo=UTC))[
                "events"
            ][0]
            self.assertEqual(overdue["display_status"], "overdue")
        finally:
            fx.close()


if __name__ == "__main__":
    unittest.main()
