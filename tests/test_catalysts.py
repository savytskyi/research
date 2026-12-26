"""Events & Catalysts: schedules and time zones, event-aligned price windows, evidence-based importance,
release tracking and the Telegram notifier (offline)."""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from backend.analytics.events.catalysts import notify, schedule
from backend.analytics.events.catalysts.calendar import Context, calendar
from backend.analytics.events.catalysts.detail import (
    deviation_level,
    detail,
    recent_releases,
)
from backend.analytics.events.catalysts.importance import tier
from backend.analytics.events.catalysts.prices import (
    Sessions,
    cl_last_trade,
    mann_whitney_z,
)
from backend.analytics.events.release_calendar import is_holiday
from backend.analytics.events.store import EventError
from tests.test_events import Fixture, fridays

ROOT = Path(__file__).resolve().parents[1]
CATALYSTS = json.loads((ROOT / "config/catalysts.json").read_text())
TYPES = CATALYSTS["types"]
UTC = timezone.utc


def business_days(start, end):
    day, out = start, set()
    while day <= end:
        if day.weekday() < 5 and not is_holiday(day):
            out.add(day)
        day += timedelta(days=1)
    return out


def cl_rows(prices, source="eia_continuous"):
    """{date: row} from {iso date: (m1, m2[, m3])} for a continuous series."""
    rows = {}
    for day, values in prices.items():
        m1, m2, *rest = values
        rows[date.fromisoformat(day)] = dict(
            m1=m1,
            m2=m2,
            m3=rest[0] if rest else None,
            m1_id=None,
            m2_id=None,
            prices={},
            source=source,
        )
    return rows


class ExpiryRuleTest(unittest.TestCase):
    def test_cl_last_trade_matches_exchange_calendar(self):
        days = business_days(date(2026, 1, 1), date(2027, 3, 31))
        # 25 Oct 2026 is a Sunday: 4 business days before -> Tue 20 Oct (CLX6). 25 Nov is a Wednesday -> Fri 20 Nov (CLZ6).
        self.assertEqual(cl_last_trade(2026, 10, days), date(2026, 10, 20))
        self.assertEqual(cl_last_trade(2026, 11, days), date(2026, 11, 20))
        # 25 Dec is a holiday -> Mon 21 Dec (CLF7 in the IBKR catalog).
        self.assertEqual(cl_last_trade(2026, 12, days), date(2026, 12, 21))


class WindowTest(unittest.TestCase):
    def sessions(self):
        prices = {
            "2026-10-26": (80.0, 79.0),
            "2026-10-27": (81.0, 79.5),
            "2026-10-28": (82.0, 80.0),
            "2026-10-29": (83.0, 81.5),
            "2026-10-30": (84.0, 82.0),
            "2026-11-02": (85.0, 83.5),
            "2026-11-03": (86.0, 84.0),
            "2026-11-04": (87.0, 85.5),
        }
        ovx = {date.fromisoformat(d): 40.0 + i for i, d in enumerate(prices)}
        return Sessions(cl_rows(prices), ovx)

    def test_morning_release_is_measured_over_its_own_session(self):
        s = self.sessions()
        reaction = s.reaction(
            datetime(2026, 10, 28, 14, 30, tzinfo=UTC)
        )  # Wed 10:30 EDT
        self.assertEqual(reaction["cl_window"], ["2026-10-27", "2026-10-28"])
        self.assertEqual(reaction["cl"], 1.0)
        self.assertAlmostEqual(reaction["spread"], 0.5)  # (82-80) - (81-79.5)
        self.assertEqual(reaction["ovx_window"], ["2026-10-27", "2026-10-28"])

    def test_after_settlement_release_moves_to_next_session_across_the_weekend(self):
        s = self.sessions()
        # Friday 15:30 EDT (COT) is after the 14:30 settlement: Friday -> Monday.
        self.assertEqual(
            s.reaction(datetime(2026, 10, 30, 19, 30, tzinfo=UTC))["cl_window"],
            ["2026-10-30", "2026-11-02"],
        )

    def test_settlement_instant_follows_new_york_daylight_saving(self):
        s = self.sessions()
        # US DST ends 1 Nov 2026: 14:30 ET is 18:30Z before and 19:30Z after.
        self.assertEqual(
            s.cl_instants[s.cl_dates.index(date(2026, 10, 30))],
            datetime(2026, 10, 30, 18, 30, tzinfo=UTC),
        )
        self.assertEqual(
            s.cl_instants[s.cl_dates.index(date(2026, 11, 3))],
            datetime(2026, 11, 3, 19, 30, tzinfo=UTC),
        )
        # 19:00Z on 3 Nov is 14:00 EST: still inside the 3 Nov session.
        self.assertEqual(
            s.reaction(datetime(2026, 11, 3, 19, 0, tzinfo=UTC))["cl_window"],
            ["2026-11-02", "2026-11-03"],
        )

    def test_statuses_for_missing_windows(self):
        s = self.sessions()
        self.assertEqual(
            s.reaction(datetime(2026, 10, 1, tzinfo=UTC))["cl_status"], "before_history"
        )
        self.assertEqual(
            s.reaction(datetime(2026, 11, 5, 15, tzinfo=UTC))["cl_status"], "pending"
        )
        gap = Sessions(
            cl_rows({"2024-04-05": (86.0, 85.0), "2026-10-09": (91.0, 90.0)}), {}
        )
        self.assertEqual(
            gap.reaction(datetime(2025, 6, 4, 14, 30, tzinfo=UTC))["cl_status"],
            "no_prices",
        )

    def test_continuous_roll_uses_the_new_front_month_on_both_sides(self):
        days = sorted(business_days(date(2026, 10, 14), date(2026, 10, 27)))
        prices = {
            d.isoformat(): (90.0 + i, 89.0 + i, 88.0 + i) for i, d in enumerate(days)
        }
        prices["2026-10-21"] = (95.0, 94.0, 93.0)  # first CLZ6 session as M1
        s = Sessions(cl_rows(prices), {})
        self.assertIn(date(2026, 10, 20), s.expiries)
        reaction = s.reaction(datetime(2026, 10, 21, 14, 30, tzinfo=UTC))
        prev = prices["2026-10-20"]
        self.assertEqual(reaction["basis"], "eia_continuous_roll")
        self.assertAlmostEqual(
            reaction["cl"], 95.0 - prev[1]
        )  # yesterday's M2 is today's M1
        self.assertAlmostEqual(reaction["spread"], (95.0 - 94.0) - (prev[1] - prev[2]))

    def test_contract_rows_use_the_event_session_contracts_and_never_fill_a_missing_settlement(
        self,
    ):
        rows = {
            date(2026, 10, 20): dict(
                m1=None,
                m2=92.0,
                m1_id="CLX26",
                m2_id="CLZ26",
                prices={"CLZ26": 92.0, "CLF27": 91.0},
                source="ibkr_contracts",
            ),
            date(2026, 10, 21): dict(
                m1=91.5,
                m2=90.8,
                m1_id="CLZ26",
                m2_id="CLF27",
                prices={"CLZ26": 91.5, "CLF27": 90.8},
                source="ibkr_contracts",
            ),
            date(2026, 10, 22): dict(
                m1=None,
                m2=91.0,
                m1_id="CLZ26",
                m2_id="CLF27",
                prices={"CLF27": 91.0},
                source="ibkr_contracts",
            ),
        }
        s = Sessions(rows, {})
        ok = s.reaction(datetime(2026, 10, 21, 14, 30, tzinfo=UTC))
        self.assertEqual(
            (ok["contract"], ok["cl"], ok["cl_status"]), ("CLZ26", -0.5, "ok")
        )
        self.assertAlmostEqual(ok["spread"], (91.5 - 90.8) - (92.0 - 91.0))
        self.assertEqual(
            s.reaction(datetime(2026, 10, 22, 14, 30, tzinfo=UTC))["cl_status"],
            "missing_settlement",
        )


class ImportanceTest(unittest.TestCase):
    def test_mann_whitney_direction(self):
        self.assertGreater(mann_whitney_z([5, 6, 7, 8, 9], [1, 2, 3, 4, 5, 2, 1]), 2)
        self.assertAlmostEqual(mann_whitney_z([1, 2, 3], [1, 2, 3]), 0)
        self.assertIsNone(mann_whitney_z([1], [1, 2]))

    def test_tier_rule(self):
        settings = CATALYSTS["importance"]
        cfg = {"declared_importance": "high_impact"}

        def inst(ratio, z, n=100):
            return dict(label="CL", n_event=n, ratio=ratio, z=z)

        self.assertEqual(
            tier(cfg, {"cl_pct": inst(1.3, 2.5)}, settings, 100)["level"], "high_impact"
        )
        self.assertEqual(
            tier(cfg, {"cl_pct": inst(1.3, 1.6)}, settings, 100)["level"], "notable"
        )
        self.assertEqual(
            tier(cfg, {"cl_pct": inst(1.3, 1.0), "ovx": inst(1.0, 0.1)}, settings, 100)[
                "level"
            ],
            "routine",
        )
        declared = tier(cfg, {"cl_pct": inst(2.0, 5.0, n=5)}, settings, 5)
        self.assertEqual(
            (declared["level"], declared["basis"]), ("high_impact", "declared")
        )
        self.assertIn("only 5 releases", declared["reason"])

    def test_deviation_levels(self):
        cfg = CATALYSTS["deviation"]
        self.assertIsNone(deviation_level([None, 1.9], cfg))
        self.assertEqual(deviation_level([-2.1, None], cfg), "notable")
        self.assertEqual(deviation_level([0.5, -3.2], cfg), "high")


class ScheduleTest(unittest.TestCase):
    def test_rule_items_follow_dst_and_mark_holiday_weeks_tentative(self):
        now = datetime(2026, 10, 26, 12, tzinfo=UTC)
        items = schedule.rule_items(
            TYPES["cftc_cot"],
            "cftc_cot",
            date(2026, 10, 20),
            now,
            now + timedelta(days=21),
        )
        by_ref = {i["reference_period"]: i for i in items}
        self.assertEqual(
            by_ref["2026-10-27"]["at"], "2026-10-30T19:30:00Z"
        )  # Fri 15:30 EDT
        self.assertEqual(
            by_ref["2026-11-03"]["at"], "2026-11-06T20:30:00Z"
        )  # Fri 15:30 EST after 1 Nov
        self.assertEqual(by_ref["2026-10-27"]["confirmation"], "rule")
        self.assertEqual(
            by_ref["2026-11-10"]["confirmation"], "tentative"
        )  # Veterans Day, Wed 11 Nov
        self.assertIn("2026-11-11", by_ref["2026-11-10"]["schedule_note"])

    def test_overdue_rule_release_when_data_never_arrives(self):
        now = datetime(2026, 11, 3, 12, tzinfo=UTC)
        items = schedule.rule_items(
            TYPES["baker_hughes"],
            "baker_hughes",
            date(2026, 10, 23),
            now,
            now + timedelta(days=7),
        )
        self.assertEqual(items[0]["reference_period"], "2026-10-30")
        self.assertEqual(items[0]["status"], "overdue")

    def test_monthly_estimate_is_a_window_not_a_time(self):
        history = [
            (f"2026-{m:02d}", date(2026, m, d))
            for m, d in ((1, 13), (2, 10), (3, 10), (4, 7), (5, 12), (6, 9))
        ]
        estimate = schedule.monthly_estimate(history, "2026-06")
        self.assertEqual(estimate["vintage"], "2026-07")
        self.assertEqual(estimate["window"], (date(2026, 7, 7), date(2026, 7, 13)))
        index = {
            "latest": "2026-06",
            "vintages": [{"vintage": v, "released": d.isoformat()} for v, d in history],
        }
        items = schedule.monthly_items(
            TYPES["eia_steo"],
            "eia_steo",
            index,
            datetime(2026, 7, 1, tzinfo=UTC),
            datetime(2026, 7, 20, tzinfo=UTC),
            {},
        )
        self.assertEqual(len(items), 1)  # the following month is outside the horizon
        self.assertEqual(
            (items[0]["confirmation"], items[0]["at"], items[0]["time_known"]),
            ("estimated", None, False),
        )
        late = schedule.monthly_items(
            TYPES["eia_steo"],
            "eia_steo",
            index,
            datetime(2026, 7, 20, tzinfo=UTC),
            datetime(2026, 8, 20, tzinfo=UTC),
            {},
        )
        self.assertEqual(late[0]["status"], "overdue")
        self.assertTrue(late[0]["notes"])
        self.assertIsNone(schedule.monthly_estimate(history[:2], "2026-02"))

    def test_manual_entries_never_invent_and_convert_publisher_time_zones(self):
        manual = schedule.manual_entries(
            TYPES,
            [
                {
                    "type": "opec_meeting",
                    "reference": "2026-11-30",
                    "at": "2026-11-30T13:00",
                    "status": "confirmed",
                    "source_url": "https://www.opec.org/x",
                },
                {
                    "type": "opec_meeting",
                    "reference": "2026-06-01",
                    "at": "2026-06-01T13:00",
                    "status": "tentative",
                },
                {"type": "iea_omr", "date": "2026-11-13", "status": "tentative"},
            ],
        )
        self.assertEqual(
            manual[("opec_meeting", "2026-11-30")]["at"], "2026-11-30T12:00:00Z"
        )  # Vienna CET
        self.assertEqual(
            manual[("opec_meeting", "2026-06-01")]["at"], "2026-06-01T11:00:00Z"
        )  # Vienna CEST
        self.assertEqual(manual[("iea_omr", "2026-11-13")]["date"], "2026-11-13")
        self.assertFalse(manual[("iea_omr", "2026-11-13")]["time_known"])
        with self.assertRaises(schedule.ManualError):
            schedule.manual_entries(
                TYPES,
                [{"type": "opec_meeting", "date": "2026-12-01", "status": "confirmed"}],
            )  # no source URL
        with self.assertRaises(schedule.ManualError):
            schedule.manual_entries(
                TYPES, [{"type": "opec_meeting", "status": "tentative"}]
            )  # no date at all
        past = schedule.manual_items(
            manual,
            datetime(2026, 12, 2, tzinfo=UTC),
            datetime(2027, 1, 1, tzinfo=UTC),
            {"opec_meeting"},
        )
        self.assertEqual(
            [i["status"] for i in past], ["past"]
        )  # outcome not collected: never 'released'

    def test_exchange_expiry_uses_the_cme_rule_not_ibkr_wall_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            # The IBKR contract catalog in backend.markets.options.duckdb (formerly data/options/options.sqlite3).
            import backend.storage as storage

            with storage.for_root(tmp).write("options") as db:
                # 28 Oct 2026 falls in the week when Europe is already on winter time but New York is not.
                db.execute(
                    "INSERT INTO futures_contracts (con_id, symbol, local_symbol, exchange, currency, trading_class, "
                    "contract_month, last_trade_date, first_seen_at, last_seen_at) VALUES "
                    "(1, 'CL', 'CLX6', 'NYMEX', 'USD', 'CL', '202611', '20261028', '2026-10-20T00:00:00Z', '2026-10-20T00:00:00Z')"
                )
                db.execute(
                    "INSERT INTO option_expiries (underlying_con_id, trading_class, expiry, exchange, first_seen_at, last_seen_at) "
                    "VALUES (1, 'LO', '20261027', 'NYMEX', '2026-10-20T00:00:00Z', '2026-10-20T00:00:00Z')"
                )
            now = datetime(2026, 10, 26, tzinfo=UTC)
            items, problem = schedule.exchange_items(
                tmp, TYPES, now, now + timedelta(days=10)
            )
        self.assertIsNone(problem)
        by_type = {i["type"]: i for i in items}
        self.assertEqual(
            by_type["cl_expiry"]["at"], "2026-10-28T18:30:00Z"
        )  # 14:30 EDT, not 20:30 CET -> 19:30Z
        self.assertEqual(by_type["lo_expiry"]["at"], "2026-10-27T18:30:00Z")
        self.assertEqual(by_type["cl_expiry"]["confirmation"], "confirmed")


class WpsrFixture(unittest.TestCase):
    """End to end on a temporary repository with clean EIA tables and an event database."""

    def setUp(self):
        self.fx = Fixture()
        weeks = fridays("2020-01-03", 355)  # through 2026-10-16
        self.fx.seed(weeks)
        # Varying weekly crude changes (a regular series has no spread to score against), then a big
        # draw in the newest week, captured first-hand.
        crude = self.fx.tables["us_commercial_crude_stocks_weekly"]
        level = 420000
        for i, week in enumerate(weeks[:-1]):
            level += 1000 * ((i * 7) % 5 - 2)
            crude[week] = (level, "")
        last = weeks[-1]
        previous = weeks[-2]
        previous_level = crude[previous][0]
        # The weekly change uses both levels, so both need verified receipt times.
        crude[previous] = (previous_level, "2026-10-15T15:15:00+00:00")
        crude[last] = (previous_level - 12000, "2026-10-21T14:45:00+00:00")
        self.fx.write()
        self.last = last
        self.cfg = json.loads(json.dumps(CATALYSTS))
        self.fx.sync(datetime(2026, 10, 21, 15, tzinfo=UTC))

    def tearDown(self):
        self.fx.close()

    def context(self, now):
        store = self.fx.store()
        self.addCleanup(store.close)
        return Context(store, now, self.fx.root, self.cfg)

    def test_calendar_lists_upcoming_wpsr_and_undated_irregular_events(self):
        ctx = self.context(datetime(2026, 10, 22, tzinfo=UTC))
        cal = calendar(ctx, 14)
        ids = [i["id"] for i in cal["items"]]
        self.assertIn("eia_wpsr:2026-10-23", ids)
        wpsr = next(i for i in cal["items"] if i["id"] == "eia_wpsr:2026-10-23")
        self.assertEqual(
            (wpsr["at"], wpsr["confirmation"], wpsr["status"]),
            ("2026-10-28T14:30:00Z", "rule", "upcoming"),
        )
        self.assertIn("importance", wpsr)
        undated = {i["type"] for i in cal["undated"]}
        self.assertTrue({"opec_meeting", "iea_omr"} <= undated)
        self.assertTrue(
            all(i["at"] is None and i["date"] is None for i in cal["undated"])
        )
        # Sources with no data in the fixture are reported, not invented.
        self.assertTrue(any(e["source"] == "exchange" for e in cal["errors"]))
        self.assertEqual(calendar(ctx, 14, "eia_wpsr")["undated"], [])

    def test_detail_tracks_release_and_flags_the_deviation_against_labelled_baselines(
        self,
    ):
        ctx = self.context(datetime(2026, 10, 22, tzinfo=UTC))
        body = detail(ctx, f"eia_wpsr:{self.last}")
        crude = next(m for m in body["metrics"] if m["metric"] == "crude_inventories")
        self.assertAlmostEqual(crude["actual"], -12.0)
        self.assertIsNone(crude["expected"])
        self.assertIn("not a consensus", crude["seasonal"]["label"])
        self.assertAlmostEqual(crude["vs_baseline"], -12.0 - crude["seasonal"]["mean"])
        self.assertEqual(crude["distribution"]["n"], 156)
        self.assertEqual(crude["chart"], "/eia/crude-stocks")
        self.assertEqual(crude["deviation"], "high")
        self.assertEqual(body["post_release"]["significance"], "high")
        self.assertEqual(body["tracking"]["expected_at"], "2026-10-21T14:30:00Z")
        self.assertEqual(body["tracking"]["released_basis"], "schedule_confirmed")
        self.assertIn("first_release", body["tracking"]["quality"])
        self.assertIn("No consensus", body["consensus"]["note"])
        self.assertIsNone(
            body["reaction"]["cl"]
        )  # no price tables in the fixture: nothing is filled in
        self.assertIn("caveat", body["implications"])
        self.assertEqual(
            body["previous_observation"]["reference_period"],
            (date.fromisoformat(self.last) - timedelta(days=7)).isoformat(),
        )

    def test_upcoming_detail_and_errors(self):
        ctx = self.context(datetime(2026, 10, 22, tzinfo=UTC))
        upcoming = detail(ctx, "eia_wpsr:2026-10-23")
        self.assertEqual(upcoming["event_status"], "upcoming")
        self.assertNotIn("post_release", upcoming)
        self.assertIsNone(upcoming["reaction"])
        for bad, status in (
            ("nope", 400),
            ("nope:1", 404),
            ("eia_wpsr:2001-01-05", 404),
        ):
            with self.assertRaises(EventError) as raised:
                detail(ctx, bad)
            self.assertEqual(raised.exception.status, status)

    def test_recent_releases_and_notifier_dedupe(self):
        ctx = self.context(datetime(2026, 10, 21, 16, tzinfo=UTC))
        releases = recent_releases(ctx, 3)["releases"]
        latest = next(r for r in releases if r["id"] == f"eia_wpsr:{self.last}")
        self.assertTrue(latest["first_hand"])
        self.assertEqual(latest["significance"], "high")
        messages, keys = notify.run(ctx, {"sent": {}})
        self.assertEqual(keys, [f"release:eia_wpsr:{self.last}"])
        self.assertTrue(messages[0].startswith("⚠ EIA WPSR"))
        self.assertIn("/catalysts/eia_wpsr:", messages[0])
        self.assertEqual(notify.run(ctx, {"sent": {keys[0]: "x"}}), ([], []))
        # Two days later the release is stale and is never replayed.
        stale = self.context(datetime(2026, 10, 24, tzinfo=UTC))
        self.assertEqual(notify.run(stale, {"sent": {}})[1], [])

    def test_notifier_main_primes_silently_then_prints_once(self):
        now = datetime(2026, 10, 21, 16, tzinfo=UTC)
        (self.fx.root / "config/catalysts.json").write_text(json.dumps(self.cfg))
        with mock.patch("sys.stdout") as out:
            notify.main(
                [], root=self.fx.root, now=now, db_path=self.fx.db
            )  # first run: prime, print nothing
        self.assertFalse(out.write.called)
        state = json.loads(
            (self.fx.root / "state/catalyst_notifications.json").read_text()
        )
        self.assertIn(f"release:eia_wpsr:{self.last}", state["sent"])
        (self.fx.root / "state/catalyst_notifications.json").write_text(
            json.dumps({"sent": {}})
        )
        with mock.patch("builtins.print") as printed:
            notify.main(["--dry-run"], root=self.fx.root, now=now, db_path=self.fx.db)
        self.assertTrue(printed.called)
        self.assertEqual(
            json.loads(
                (self.fx.root / "state/catalyst_notifications.json").read_text()
            ),
            {"sent": {}},
        )
        with mock.patch("builtins.print") as printed:
            notify.main([], root=self.fx.root, now=now, db_path=self.fx.db)
            notify.main([], root=self.fx.root, now=now, db_path=self.fx.db)
        self.assertEqual(sum("EIA WPSR" in str(c) for c in printed.call_args_list), 1)

    def test_split_respects_telegram_limit(self):
        chunks = notify.split(["a" * 3000, "b" * 3000, "c" * 5000])
        self.assertTrue(all(len(c) <= notify.TELEGRAM_LIMIT for c in chunks))
        self.assertEqual(len(chunks), 3)


if __name__ == "__main__":
    unittest.main()
