"""API weekly inventory changes entered by hand: parsing, signs, units, schedule, cross-checks, EIA comparison (offline)."""

from datetime import date, datetime, timezone
import json
from pathlib import Path
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from backend.collectors.api_weekly import service
from backend.storage.path_io import data_exists, data_stamp, read_data_rows
from backend.collectors.api_weekly.cli import read_csv
from backend.collectors.api_weekly.parse import (
    ParseError,
    agree,
    parse_change,
    parse_week,
)
from backend.analytics.events import api as events_api
from backend.analytics.events.release_calendar import weekly_release
from backend.analytics.events.store import EventError, EventStore, load_config
from backend.orchestration import schedule as rules

ROOT = Path(__file__).resolve().parents[1]
CONFIG = load_config(ROOT)
API = CONFIG["types"]["api_weekly"]
UTC = timezone.utc

# API's published "Schedule of Releases" for 2026 (updated 2025-10-29) and 2027 (updated 2026-11-10):
# week ending -> publication date, every row of both PDFs.
PUBLISHED = {
    "2025-12-26": "2025-12-30",
    "2026-01-02": "2026-01-06",
    "2026-01-09": "2026-01-13",
    "2026-01-16": "2026-01-21",
    "2026-01-23": "2026-01-27",
    "2026-01-30": "2026-02-03",
    "2026-02-06": "2026-02-10",
    "2026-02-13": "2026-02-18",
    "2026-02-20": "2026-02-24",
    "2026-02-27": "2026-03-03",
    "2026-03-06": "2026-03-10",
    "2026-03-13": "2026-03-17",
    "2026-03-20": "2026-03-24",
    "2026-03-27": "2026-03-31",
    "2026-04-03": "2026-04-07",
    "2026-04-10": "2026-04-14",
    "2026-04-17": "2026-04-21",
    "2026-04-24": "2026-04-28",
    "2026-05-01": "2026-05-05",
    "2026-05-08": "2026-05-12",
    "2026-05-15": "2026-05-19",
    "2026-05-22": "2026-05-27",
    "2026-05-29": "2026-06-02",
    "2026-06-05": "2026-06-09",
    "2026-06-12": "2026-06-16",
    "2026-06-19": "2026-06-23",
    "2026-06-26": "2026-06-30",
    "2026-07-03": "2026-07-07",
    "2026-07-10": "2026-07-14",
    "2026-07-17": "2026-07-21",
    "2026-07-24": "2026-07-28",
    "2026-07-31": "2026-08-04",
    "2026-08-07": "2026-08-11",
    "2026-08-14": "2026-08-18",
    "2026-08-21": "2026-08-25",
    "2026-08-28": "2026-09-01",
    "2026-09-04": "2026-09-09",
    "2026-09-11": "2026-09-15",
    "2026-09-18": "2026-09-22",
    "2026-09-25": "2026-09-29",
    "2026-10-02": "2026-10-06",
    "2026-10-09": "2026-10-14",
    "2026-10-16": "2026-10-20",
    "2026-10-23": "2026-10-27",
    "2026-10-30": "2026-11-03",
    "2026-11-06": "2026-11-10",
    "2026-11-13": "2026-11-17",
    "2026-11-20": "2026-11-24",
    "2026-11-27": "2026-12-01",
    "2026-12-04": "2026-12-08",
    "2026-12-11": "2026-12-15",
    "2026-12-18": "2026-12-22",
    "2026-12-25": "2026-12-29",
    "2027-01-01": "2027-01-05",
    "2027-01-08": "2027-01-12",
    "2027-01-15": "2027-01-20",
    "2027-01-22": "2027-01-26",
    "2027-01-29": "2027-02-02",
    "2027-02-05": "2027-02-09",
    "2027-02-12": "2027-02-17",
    "2027-02-19": "2027-02-23",
    "2027-02-26": "2027-03-02",
    "2027-03-05": "2027-03-09",
    "2027-03-12": "2027-03-16",
    "2027-03-19": "2027-03-23",
    "2027-03-26": "2027-03-30",
    "2027-04-02": "2027-04-06",
    "2027-04-09": "2027-04-13",
    "2027-04-16": "2027-04-20",
    "2027-04-23": "2027-04-27",
    "2027-04-30": "2027-05-04",
    "2027-05-07": "2027-05-11",
    "2027-05-14": "2027-05-18",
    "2027-05-21": "2027-05-25",
    "2027-05-28": "2027-06-02",
    "2027-06-04": "2027-06-08",
    "2027-06-11": "2027-06-15",
    "2027-06-18": "2027-06-22",
    "2027-06-25": "2027-06-29",
    "2027-07-02": "2027-07-07",
    "2027-07-09": "2027-07-13",
    "2027-07-16": "2027-07-20",
    "2027-07-23": "2027-07-27",
    "2027-07-30": "2027-08-03",
    "2027-08-06": "2027-08-10",
    "2027-08-13": "2027-08-17",
    "2027-08-20": "2027-08-24",
    "2027-08-27": "2027-08-31",
    "2027-09-03": "2027-09-08",
    "2027-09-10": "2027-09-14",
    "2027-09-17": "2027-09-21",
    "2027-09-24": "2027-09-28",
    "2027-10-01": "2027-10-05",
    "2027-10-08": "2027-10-13",
    "2027-10-15": "2027-10-19",
    "2027-10-22": "2027-10-26",
    "2027-10-29": "2027-11-02",
    "2027-11-05": "2027-11-09",
    "2027-11-12": "2027-11-16",
    "2027-11-19": "2027-11-23",
    "2027-11-26": "2027-11-30",
    "2027-12-03": "2027-12-07",
    "2027-12-10": "2027-12-14",
    "2027-12-17": "2027-12-21",
    "2027-12-24": "2027-12-28",
    "2027-12-31": "2028-01-04",
}


def utc(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class ParseTests(unittest.TestCase):
    def test_signs_build_positive_draw_negative(self):
        self.assertEqual(parse_change("+7.0m"), (7.0, 0.1))
        self.assertEqual(parse_change("-5.267M"), (-5.267, 0.001))
        self.assertEqual(parse_change("draw 1.2m")[0], -1.2)
        self.assertEqual(parse_change("build of 0.5 million")[0], 0.5)
        self.assertEqual(
            parse_change("draw -1.2m")[0], -1.2
        )  # consistent word and sign
        self.assertEqual(parse_change("−0.3m")[0], -0.3)  # typographic minus
        self.assertEqual(parse_change("0m")[0], 0.0)
        with self.assertRaisesRegex(ParseError, "word says draw"):
            parse_change("draw +1.2m")
        with self.assertRaisesRegex(ParseError, "unknown word"):
            parse_change("surge 1.2m")

    def test_units_convert_to_million_barrels(self):
        self.assertEqual(parse_change("237k"), (0.237, 0.001))
        self.assertEqual(parse_change("-270 kb")[0], -0.27)
        self.assertEqual(parse_change("4 thousand barrels"), (0.004, 0.001))
        self.assertEqual(parse_change("237,000 bbl"), (0.237, 0.001))
        self.assertEqual(parse_change("-5267", "thousand barrels"), (-5.267, 0.001))
        self.assertEqual(parse_change(-5.267, "million barrels"), (-5.267, 0.001))
        self.assertEqual(
            parse_change("1.5m", "thousand barrels")[0], 1.5
        )  # an explicit suffix wins over the column

    def test_bad_units_are_refused_not_guessed(self):
        with self.assertRaisesRegex(ParseError, "no units"):
            parse_change(
                "-5267"
            )  # API prints thousand barrels, media millions: never guess
        with self.assertRaisesRegex(ParseError, "no units"):
            parse_change(1.5)
        with self.assertRaisesRegex(ParseError, "ambiguous"):
            parse_change("1.2 mbbl")
        with self.assertRaisesRegex(ParseError, "ambiguous"):
            parse_change("-1200", "MBBL")
        with self.assertRaisesRegex(ParseError, "thousand barrels"):
            parse_change("-5267m")  # thousand barrels typed as millions
        with self.assertRaisesRegex(ParseError, "separator"):
            parse_change("12,34m")
        for empty in (None, "", "  ", True):
            with self.assertRaises(ParseError):
                parse_change(empty, "million barrels")

    def test_agreement_uses_the_coarser_precision(self):
        self.assertTrue(
            agree(parse_change("7.0m"), parse_change("6963k"))
        )  # 0.037 <= 0.05
        self.assertFalse(
            agree(parse_change("7.0m"), parse_change("6940k"))
        )  # 0.06 > 0.05
        self.assertTrue(agree(parse_change("-5.267m"), parse_change("-5,267k")))
        self.assertTrue(
            agree(parse_change("-5.27m"), parse_change("-5.267m"))
        )  # 0.003 <= half of 0.01
        self.assertFalse(
            agree(parse_change("-5.267m"), parse_change("-5.261m"))
        )  # both to 0.001

    def test_week_must_be_a_friday(self):
        self.assertEqual(parse_week("2026-11-06"), date(2026, 11, 6))
        with self.assertRaisesRegex(ParseError, "Tuesday"):
            parse_week("2026-11-10")
        with self.assertRaises(ParseError):
            parse_week("6 Nov")


class ScheduleTests(unittest.TestCase):
    def test_every_published_2026_2027_date_and_the_rule_agree(self):
        rule_only = dict(API["release"])
        for week, published in PUBLISHED.items():
            reference = date.fromisoformat(week)
            with self.subTest(week=week):
                for overrides in (API.get("schedule_overrides"), None):
                    scheduled, _ = weekly_release(reference, rule_only, overrides)
                    local = scheduled.astimezone(
                        rules._zone(dict(timezone="America/New_York"))
                    )
                    self.assertEqual(local.date().isoformat(), published)
                    self.assertEqual((local.hour, local.minute), (16, 30))

    def test_holiday_weeks_are_overrides_and_wednesday(self):
        delayed = {
            w: p for w, p in PUBLISHED.items() if date.fromisoformat(p).weekday() == 2
        }
        self.assertEqual(set(delayed), set(API["schedule_overrides"]))
        scheduled, basis = weekly_release(
            date(2026, 1, 16), API["release"], API["schedule_overrides"]
        )
        self.assertEqual(
            (scheduled, basis), (utc("2026-01-21T21:30:00Z"), "override")
        )  # MLK Day, EST
        scheduled, basis = weekly_release(date(2026, 9, 4), API["release"], None)
        self.assertEqual(
            (scheduled, basis), (utc("2026-09-09T20:30:00Z"), "holiday_rule")
        )  # Labor Day, EDT

    def test_daylight_saving_is_per_date(self):
        self.assertEqual(
            weekly_release(date(2026, 10, 23), API["release"])[0],
            utc("2026-10-27T20:30:00Z"),
        )  # EDT
        self.assertEqual(
            weekly_release(date(2026, 11, 6), API["release"])[0],
            utc("2026-11-10T21:30:00Z"),
        )  # EST

    def test_scheduler_rule_matches_the_event_calendar(self):
        source = next(
            s
            for s in json.loads((ROOT / "config/data_sources.json").read_text())[
                "sources"
            ]
            if s["id"] == "api_weekly"
        )
        for week in PUBLISHED:
            expected = weekly_release(
                date.fromisoformat(week), API["release"], API["schedule_overrides"]
            )[0]
            with self.subTest(week=week):
                self.assertIn(expected, rules.instants(source["schedule"], expected))


class Fixture(unittest.TestCase):
    NOW = utc("2026-11-13T12:00:00Z")

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.config = json.loads(json.dumps(CONFIG))
        self.store = EventStore(":memory:", self.config)
        self.addCleanup(self.store.close)
        # Never read the real Hermes database from tests.
        patcher = mock.patch.dict(
            os.environ, {"API_WEEKLY_NEWS_DB": str(self.root / "no_hermes.sqlite")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(
        self, week, values, source="Example trade publication", now=None, **fields
    ):
        entry = dict(week_ending=week, values=values, source=source, **fields)
        entry.setdefault("retrieved_at", "2026-11-10T22:10:00Z")
        return service.record(self.store, [entry], now or self.NOW, "cli")

    def week(self, body, week):
        return {
            m["metric"]: m
            for m in next(w for w in body["weeks"] if w["reference_period"] == week)[
                "metrics"
            ]
        }

    def overview(self, now=None):
        return service.overview(self.store, now or self.NOW, 52)


class RecordTests(Fixture):
    def test_missing_fields_are_skipped_never_zero(self):
        self.record("2026-11-06", {"crude": "+7.0m", "gasoline": "", "cushing": None})
        metrics = self.week(self.overview(), "2026-11-06")
        self.assertEqual(metrics["crude_inventories"]["status"], "unverified")
        self.assertEqual(metrics["gasoline_inventories"]["status"], "missing")
        self.assertIsNone(metrics["gasoline_inventories"]["value"])
        with self.assertRaisesRegex(EventError, "no values"):
            self.record("2026-11-06", {"crude": ""})
        with self.assertRaisesRegex(EventError, "source is required"):
            self.record("2026-11-06", {"crude": "1m"}, source=" ")

    def test_batch_is_all_or_nothing(self):
        with self.assertRaisesRegex(EventError, "entry 2"):
            service.record(
                self.store,
                [
                    dict(
                        week_ending="2026-11-06",
                        values={"crude": "7.0m"},
                        source="A",
                        retrieved_at="2026-11-10T22:00:00Z",
                    ),
                    dict(
                        week_ending="2026-11-06",
                        values={"crude": "7.0"},
                        source="B",
                        retrieved_at="2026-11-10T22:00:00Z",
                    ),
                ],
                self.NOW,
                "csv",
            )
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM api_observations").fetchone()[
                0
            ],
            0,
        )

    def test_duplicate_release_is_not_stored_twice(self):
        first = self.record("2026-11-06", {"crude": "7.0m"})
        again = self.record("2026-11-06", {"crude": "+7.0 million"})
        self.assertEqual(first["results"][0]["outcome"], "added")
        self.assertEqual(again["results"][0]["outcome"], "duplicate")
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM api_observations").fetchone()[
                0
            ],
            1,
        )

    def test_same_source_revision_is_kept(self):
        self.record("2026-11-06", {"gasoline": "13k"})
        result = self.record(
            "2026-11-06", {"gasoline": "0.4m"}, note="editor corrected"
        )
        self.assertEqual(result["results"][0]["outcome"], "revision")
        gasoline = self.week(self.overview(), "2026-11-06")["gasoline_inventories"]
        self.assertEqual((gasoline["value"], gasoline["revised"]), (0.4, True))
        self.assertEqual(
            [o["state"] for o in gasoline["observations"]], ["current", "superseded"]
        )

    def test_conflicting_sources_are_flagged_and_no_value_chosen(self):
        self.record("2026-11-06", {"distillate": "1.5m"})
        self.record("2026-11-06", {"distillate": "1.6m"}, source="Example calendar")
        distillate = self.week(self.overview(), "2026-11-06")["distillate_inventories"]
        self.assertEqual(distillate["status"], "conflict")
        self.assertIsNone(distillate["value"])
        self.assertEqual(
            sorted(o["value"] for o in distillate["observations"]), [1.5, 1.6]
        )
        report = service.sync(self.store, self.root, self.NOW)
        self.assertTrue(
            any(
                a.get("metric") == "distillate_inventories" for a in report["anomalies"]
            )
        )
        # Resolving: reject the wrong entry; it stays visible as rejected.
        wrong = next(o["id"] for o in distillate["observations"] if o["value"] == 1.6)
        service.reject(self.store, wrong, "misread", self.NOW)
        distillate = self.week(self.overview(), "2026-11-06")["distillate_inventories"]
        self.assertEqual(
            (distillate["status"], distillate["value"]), ("unverified", 1.5)
        )
        self.assertEqual(
            [o["state"] for o in distillate["observations"]], ["current", "rejected"]
        )
        with self.assertRaisesRegex(EventError, "already rejected"):
            service.reject(self.store, wrong, "again", self.NOW)

    def test_rounded_and_exact_figures_verify_each_other(self):
        self.record("2026-11-06", {"crude": "7.0m"})
        self.record("2026-11-06", {"crude": "6963k"}, source="Example licensed report")
        crude = self.week(self.overview(), "2026-11-06")["crude_inventories"]
        self.assertEqual(
            (crude["status"], crude["value"], crude["precision"]),
            ("verified", 6.963, 0.001),
        )

    def test_primary_source_alone_verifies(self):
        self.record(
            "2026-11-06",
            {"cushing": "237k"},
            source="Example licensed report",
            source_kind="primary",
        )
        self.assertEqual(
            self.week(self.overview(), "2026-11-06")["cushing_inventories"]["status"],
            "verified",
        )

    def test_next_week_placeholder_is_refused(self):
        # A calendar can list the coming week with a value carried forward from the previous release.
        with self.assertRaisesRegex(
            EventError, "scheduled for release at 2026-11-17T21:30:00Z"
        ):
            self.record(
                "2026-11-13", {"crude": "7.0m"}, retrieved_at="2026-11-13T11:00:00Z"
            )

    def test_holiday_delay_moves_the_earliest_valid_entry(self):
        now = utc("2026-01-22T12:00:00Z")
        with self.assertRaisesRegex(EventError, "2026-01-21T21:30:00Z"):
            self.record(
                "2026-01-16",
                {"crude": "1m"},
                now=now,
                retrieved_at="2026-01-20T22:00:00Z",
            )  # Tuesday after MLK Day
        self.record(
            "2026-01-16", {"crude": "1m"}, now=now, retrieved_at="2026-01-21T21:45:00Z"
        )

    def test_timestamps_need_offsets_and_cannot_be_in_the_future(self):
        with self.assertRaisesRegex(EventError, "UTC offset"):
            self.record(
                "2026-11-06", {"crude": "1m"}, retrieved_at="2026-11-10T22:00:00"
            )
        with self.assertRaisesRegex(EventError, "future"):
            self.record(
                "2026-11-06", {"crude": "1m"}, retrieved_at="2026-11-14T00:00:00Z"
            )
        with self.assertRaisesRegex(EventError, "http"):
            self.record("2026-11-06", {"crude": "1m"}, source_url="javascript:alert(1)")


class SyncTests(Fixture):
    def eia(self, week, values, released="2026-11-12T16:00:00Z"):
        cfg = self.store.type_config("eia_wpsr")
        scheduled, basis = weekly_release(
            date.fromisoformat(week), cfg["release"], cfg.get("schedule_overrides")
        )
        eid = self.store.ensure_event("eia_wpsr", week, scheduled, basis, self.NOW)
        self.store.attach_release(
            eid,
            {m: dict(actual=v) for m, v in values.items()},
            self.NOW,
            first_seen_at=released,
        )

    def test_only_verified_values_reach_the_event_database(self):
        self.record("2026-11-06", {"crude": "7.0m", "gasoline": "13k"})
        self.record(
            "2026-11-06",
            {"crude": "7.0m"},
            source="Example calendar",
            released_at="2026-11-10T21:30:00Z",
        )
        report = service.sync(self.store, self.root, self.NOW)
        self.assertEqual(report["attached"], 1)
        event = self.store.event("api_weekly:2026-11-06")
        self.assertEqual(event["status"], "released")
        # Read 40 min after the 16:30 ET release: confirmed by the schedule.
        self.assertEqual(
            (event["released_at"], event["released_basis"]),
            ("2026-11-10T21:30:00Z", "schedule_confirmed"),
        )
        metrics = {m["metric"]: m for m in self.store.metrics(event["id"])}
        self.assertEqual(metrics["crude_inventories"]["actual"], 7.0)
        self.assertIsNone(
            metrics["gasoline_inventories"]["actual"]
        )  # unverified stays out
        rows = {r["metric"]: r for r in read_data_rows(self.root / service.EXPORT)}
        self.assertEqual(rows["crude_inventories"]["status"], "verified")
        self.assertEqual(rows["gasoline_inventories"]["status"], "unverified")
        self.assertEqual(float(rows["gasoline_inventories"]["value"]), 0.013)

    def test_late_entry_uses_the_source_stated_release_time(self):
        later = utc("2026-11-20T12:00:00Z")
        self.record(
            "2026-11-06",
            {"crude": "7.0m"},
            source_kind="primary",
            source="Example licensed report",
            now=later,
            retrieved_at="2026-11-19T10:00:00Z",
            released_at="2026-11-10T21:30:00Z",
        )
        service.sync(self.store, self.root, later)
        event = self.store.event("api_weekly:2026-11-06")
        self.assertEqual(
            (event["released_at"], event["released_basis"]),
            ("2026-11-10T21:30:00Z", "source_stated"),
        )

    def test_verified_revision_is_logged_and_first_print_frozen(self):
        self.record(
            "2026-11-06",
            {"crude": "7.0m"},
            source="Example licensed report",
            source_kind="primary",
        )
        service.sync(self.store, self.root, self.NOW)
        self.record(
            "2026-11-06",
            {"crude": "6.9m"},
            source="Example licensed report",
            source_kind="primary",
        )
        report = service.sync(self.store, self.root, self.NOW)
        self.assertEqual(
            report["revisions"],
            [
                dict(
                    event_id="api_weekly:2026-11-06",
                    metric="crude_inventories",
                    old=7.0,
                    new=6.9,
                )
            ],
        )
        crude = next(
            m
            for m in self.store.metrics("api_weekly:2026-11-06")
            if m["metric"] == "crude_inventories"
        )
        self.assertEqual((crude["actual"], crude["actual_latest"]), (7.0, 6.9))

    def test_api_vs_eia_comparison(self):
        self.record(
            "2026-11-06",
            {"crude": "7.0m", "cushing": "237k", "gasoline": "-0.5m"},
            source="Example licensed report",
            source_kind="primary",
        )
        self.eia(
            "2026-11-06",
            {
                "crude_inventories": 5.316,
                "cushing_inventories": -0.2,
                "gasoline_inventories": -0.5,
            },
        )
        service.sync(self.store, self.root, self.NOW)
        body = self.overview()
        metrics = self.week(body, "2026-11-06")
        self.assertAlmostEqual(metrics["crude_inventories"]["difference"], -1.684)
        self.assertTrue(metrics["crude_inventories"]["direction_match"])
        self.assertFalse(metrics["cushing_inventories"]["direction_match"])
        self.assertIsNone(
            metrics["distillate_inventories"]["difference"]
        )  # no API figure: nothing compared
        summary = {s["metric"]: s for s in body["summary"]}
        self.assertEqual(
            (
                summary["crude_inventories"]["n"],
                summary["crude_inventories"]["direction_matches"],
            ),
            (1, 1),
        )
        self.assertIsNone(summary["crude_inventories"]["correlation"])  # needs 8 weeks
        self.assertEqual(summary["distillate_inventories"]["n"], 0)

    def test_eia_pending_shows_no_difference(self):
        self.record("2026-11-06", {"crude": "7.0m"})
        metrics = self.week(self.overview(utc("2026-11-11T12:00:00Z")), "2026-11-06")
        self.assertIsNone(metrics["crude_inventories"]["eia_actual"])
        self.assertIsNone(metrics["crude_inventories"]["difference"])

    def test_consensus_before_release_feeds_the_surprise(self):
        before = utc("2026-11-16T12:00:00Z")
        result = self.record(
            "2026-11-13",
            {"crude": "-1.0m"},
            kind="consensus",
            source="Example survey",
            now=before,
            retrieved_at="2026-11-16T11:00:00Z",
        )
        self.assertEqual(
            result["consensus"],
            [dict(metric="crude_inventories", outcome="pre_release")],
        )
        after = utc("2026-11-17T22:00:00Z")
        self.record(
            "2026-11-13",
            {"crude": "2.5m"},
            source="Example licensed report",
            source_kind="primary",
            now=after,
            retrieved_at="2026-11-17T21:40:00Z",
        )
        service.sync(self.store, self.root, after)
        crude = self.week(self.overview(after), "2026-11-13")["crude_inventories"]
        self.assertEqual(
            (crude["expected"], crude["expected_quality"], crude["surprise"]),
            (-1.0, "pre_release", 3.5),
        )
        late = self.record(
            "2026-11-13",
            {"crude": "-0.5m"},
            kind="consensus",
            source="Other poll",
            now=after,
            retrieved_at="2026-11-17T21:50:00Z",
        )
        self.assertEqual(late["consensus"][0]["outcome"], "stored_only")

    def test_calendar_placeholders(self):
        report = service.sync(self.store, self.root, self.NOW)
        self.assertIn("api_weekly:2026-11-13", report["upcoming"])
        # A week nobody entered disappears once the next release passed; a week with data stays.
        self.record("2026-11-06", {"crude": "7.0m"})
        later = utc("2026-11-26T12:00:00Z")
        service.sync(self.store, self.root, later)
        ids = {
            r[0]
            for r in self.store.db.execute(
                "SELECT id FROM events WHERE event_type='api_weekly'"
            )
        }
        self.assertIn("api_weekly:2026-11-06", ids)
        self.assertNotIn("api_weekly:2026-11-13", ids)
        self.assertIn("api_weekly:2026-11-20", ids)

    def test_events_api_routes(self):
        db = self.root / "events.sqlite3"
        live_export = ROOT / service.EXPORT
        before = data_stamp(live_export)
        body = events_api.run(
            "api_observe",
            dict(
                week_ending="2026-11-06",
                values={"crude": "7.0m"},
                source="Example calendar",
                retrieved_at="2026-11-10T22:00:00Z",
            ),
            db_path=db,
            now=self.NOW,
            config=self.config,
        )
        self.assertEqual(body["results"][0]["outcome"], "added")
        with self.assertRaisesRegex(EventError, "unknown field"):
            events_api.run(
                "api_observe",
                dict(
                    week_ending="2026-11-06",
                    values={"crude": "1m"},
                    source="x",
                    kind="actual",
                    primary=True,
                ),
                db_path=db,
                now=self.NOW,
                config=self.config,
            )
        overview = events_api.run(
            "api_weekly", {"limit": 4}, db_path=db, now=self.NOW, config=self.config
        )
        self.assertEqual(overview["collection"]["automated"], False)
        # A test or scratch database writes its freshness export next to itself, never into the checkout's data/.
        self.assertTrue(data_exists(self.root / service.EXPORT))
        self.assertEqual(data_stamp(live_export), before)


class CsvImportTests(Fixture):
    def write(self, text):
        path = self.root / "figures.csv"
        path.write_text(text)
        return path

    def test_rows_group_into_entries(self):
        path = self.write(
            "week_ending,metric,value,units,source,source_url,retrieved_at\n"
            "2026-11-06,crude,-6963,thousand barrels,Example licensed report,,2026-11-10T21:45:00Z\n"
            "2026-11-06,cushing,237,thousand barrels,Example licensed report,,2026-11-10T21:45:00Z\n"
            ",,,,,,\n"
            "2026-11-06,crude,-7.0m,,Example calendar,https://example.com/calendar,2026-11-10T22:00:00Z\n"
        )
        entries = read_csv(path)
        self.assertEqual(len(entries), 2)
        result = service.record(self.store, entries, self.NOW, "csv")
        self.assertEqual(len(result["results"]), 3)
        crude = self.week(self.overview(), "2026-11-06")["crude_inventories"]
        self.assertEqual((crude["status"], crude["value"]), ("verified", -6.963))

    def test_bad_files_are_refused_whole(self):
        with self.assertRaisesRegex(EventError, "missing \\['source'\\]"):
            read_csv(self.write("week_ending,metric,value\n2026-11-06,crude,1m\n"))
        with self.assertRaisesRegex(EventError, "unknown \\[.extra.\\]"):
            read_csv(self.write("week_ending,metric,value,source,extra\n"))
        with self.assertRaisesRegex(EventError, "line 3: empty value"):
            read_csv(
                self.write(
                    "week_ending,metric,value,source\n2026-11-06,crude,1m,A\n2026-11-06,gasoline,,A\n"
                )
            )
        with self.assertRaisesRegex(EventError, "repeated"):
            read_csv(
                self.write(
                    "week_ending,metric,value,source\n2026-11-06,crude,1m,A\n2026-11-06,crude,2m,A\n"
                )
            )


class ReportedAndStatisticsTests(Fixture):
    eia = SyncTests.eia

    def test_single_source_is_reported_counted_and_conflicts_excluded(self):
        self.record(
            "2026-11-06", {"crude": "7.0m", "distillate": "1.5m"}
        )  # one secondary source
        self.record(
            "2026-11-06", {"distillate": "-1.6m"}, source="Example calendar"
        )  # conflicts with the other report
        self.eia(
            "2026-11-06", {"crude_inventories": 3.725, "distillate_inventories": 3.913}
        )
        service.sync(self.store, self.root, self.NOW)
        body = self.overview()
        metrics = self.week(body, "2026-11-06")
        self.assertEqual(
            (
                metrics["crude_inventories"]["status"],
                metrics["crude_inventories"]["value"],
            ),
            ("unverified", 7.0),
        )
        summary = {s["metric"]: s for s in body["summary"]}
        crude, distillate = (
            summary["crude_inventories"],
            summary["distillate_inventories"],
        )
        self.assertEqual(
            (
                crude["n"],
                crude["n_verified"],
                crude["n_reported"],
                crude["n_conflict_excluded"],
            ),
            (1, 0, 1, 0),
        )
        self.assertEqual((distillate["n"], distillate["n_conflict_excluded"]), (0, 1))
        self.assertIsNone(distillate["mean_abs_difference"])
        # Reported values stay out of the event database (Event Studies use verified values only).
        api = {m["metric"]: m for m in self.store.metrics("api_weekly:2026-11-06")}
        self.assertIsNone(api["crude_inventories"]["actual"])


class RestrictedLicenceTests(Fixture):
    def test_shared_event_routes_never_return_api_figures(self):
        db = self.root / "events.sqlite3"
        run = lambda action, raw: events_api.run(
            action, raw, db_path=db, now=self.NOW, config=self.config
        )  # noqa: E731
        run(
            "api_observe",
            dict(
                week_ending="2026-11-06",
                values={"crude": "7.0m"},
                source="Example licensed report",
                source_kind="primary",
                retrieved_at="2026-11-10T22:00:00Z",
            ),
        )
        self.assertEqual(
            run("api_weekly", {})["weeks"][0]["metrics"][0]["status"], "verified"
        )  # private route works
        self.assertNotIn(
            "api_weekly", [t["event_type"] for t in run("types", {})["types"]]
        )
        self.assertFalse(
            [
                e
                for e in run("historical", {"limit": 100})["events"]
                if e["event_type"] == "api_weekly"
            ]
        )
        self.assertFalse(
            [
                e
                for e in run("upcoming", {"limit": 100})["events"]
                if e["event_type"] == "api_weekly"
            ]
        )
        for action, raw in [
            ("historical", {"type": "api_weekly"}),
            ("upcoming", {"type": "api_weekly"}),
            ("event", {"id": "api_weekly:2026-11-06"}),
            ("reactions", {"id": "api_weekly:2026-11-06"}),
            ("expect", {"id": "api_weekly:2026-11-13", "values": {"crude": "-1m"}}),
            ("study_options", {"type": "api_weekly"}),
            ("study", {"type": "api_weekly"}),
        ]:
            with self.assertRaises(EventError, msg=action) as caught:
                run(action, raw)
            self.assertEqual(caught.exception.status, 403, action)

    def test_config_marks_api_restricted(self):
        self.assertEqual(API.get("licence"), "restricted")


class NewsCandidateTests(Fixture):
    ARTICLES = [
        # (article_id, source, title, url, published_at, discovered_at)
        (
            "cc6d5f9be43a14",
            "Seeking Alpha Market Currents",
            "U.S. crude inventories gained 7M barrels last week, API says",
            "https://example.com/news/crude-build",
            "2026-11-11T02:57:17+00:00",
            "2026-11-11T03:09:30+00:00",
        ),
        (
            "799caa22a93300",
            "Seeking Alpha Market Currents",
            "U.S. crude stocks dropped 10.3M barrels last week, API says",
            "https://example.com/news/crude-draw",
            "2026-10-14T22:05:10+00:00",
            "2026-10-15T00:44:07+00:00",
        ),
        # OilPrice is excluded by the feed allowlist.
        (
            "10fbabeb037527",
            "OilPrice",
            "Trade group reports a weekly drop in crude stocks",
            "https://example.com/news/excluded-feed",
            "2026-11-10T21:59:23+00:00",
            "2026-11-10T22:07:21+00:00",
        ),
        (
            "aaaaaaaa000001",
            "Seeking Alpha Market Currents",
            "Pipeline operator refinances outstanding notes",
            "https://example.com/news/debt",
            "2026-11-09T21:09:24+00:00",
            "2026-11-09T22:00:00+00:00",
        ),
    ]

    def setUp(self):
        super().setUp()
        self.news = self.root / "reader.sqlite"
        db = sqlite3.connect(self.news)
        db.execute(
            "CREATE TABLE articles (article_id TEXT PRIMARY KEY, source TEXT, source_type TEXT, category TEXT, title TEXT, "
            "url TEXT, published_at TEXT, summary TEXT, evidence_weight REAL, discovered_at TEXT, last_seen_at TEXT, read_at TEXT)"
        )
        for a in self.ARTICLES:
            db.execute(
                "INSERT INTO articles (article_id, source, title, url, published_at, discovered_at) VALUES (?,?,?,?,?,?)",
                a,
            )
        db.commit()
        db.close()
        os.environ["API_WEEKLY_NEWS_DB"] = str(self.news)

    def test_candidates_carry_week_sign_units_link_and_time(self):
        news = self.overview()["news"]
        self.assertTrue(news["available"])
        self.assertEqual(news["pending"], 2)
        by_id = {c["article_id"][:6]: c for c in news["candidates"]}
        self.assertEqual(
            set(by_id), {"cc6d5f", "799caa"}
        )  # OilPrice and unrelated headlines are not read
        nine = by_id["cc6d5f"]
        self.assertEqual(
            (nine["week_ending"], nine["value"], nine["precision"], nine["raw"]),
            ("2026-11-06", 7.0, 1.0, "+7M"),
        )
        self.assertEqual(
            (nine["published_at"], nine["url"]),
            ("2026-11-11T02:57:17Z", "https://example.com/news/crude-build"),
        )
        self.assertEqual(
            by_id["799caa"]["week_ending"], "2026-10-09"
        )  # holiday week: Wednesday release
        self.assertEqual(by_id["799caa"]["value"], -10.3)
        # Nothing is recorded until a person approves.
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM api_observations").fetchone()[
                0
            ],
            0,
        )

    def test_approve_records_a_secondary_observation_once(self):
        item = service.news_review(self.store, "cc6d5f9b", "approve", self.NOW)
        row = dict(
            self.store.db.execute(
                "SELECT * FROM api_observations WHERE id=?", (item["observation_id"],)
            ).fetchone()
        )
        self.assertEqual(
            (row["entry_method"], row["source"], row["source_kind"], row["value"]),
            ("news_review", "Seeking Alpha", "secondary", 7.0),
        )
        self.assertEqual(
            (row["released_at"], row["retrieved_at"]),
            ("2026-11-11T02:57:17Z", "2026-11-11T03:09:30Z"),
        )
        self.assertIn("gained 7M barrels", row["note"])
        self.assertEqual(
            self.week(self.overview(), "2026-11-06")["crude_inventories"]["status"],
            "unverified",
        )
        with self.assertRaises(EventError) as caught:
            service.news_review(self.store, "cc6d5f9b", "approve", self.NOW)
        self.assertEqual(caught.exception.status, 409)

    def test_dismiss_records_nothing(self):
        item = service.news_review(
            self.store, "799caa22", "dismiss", self.NOW, reason="checked elsewhere"
        )
        self.assertEqual((item["review"], item["observation_id"]), ("dismissed", None))
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM api_observations").fetchone()[
                0
            ],
            0,
        )
        with self.assertRaises(EventError):
            service.news_review(
                self.store, "10fbabeb", "approve", self.NOW
            )  # excluded source: no such candidate

    def test_missing_hermes_database_does_not_break_the_panel(self):
        os.environ["API_WEEKLY_NEWS_DB"] = str(self.root / "missing.sqlite")
        news = self.overview()["news"]
        self.assertEqual((news["available"], news["candidates"]), (False, []))


if __name__ == "__main__":
    unittest.main()
