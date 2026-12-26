"""Listed-futures freshness around CME Globex closures (pricing/contracts.py market_closed_window / freshness and the
request-time re-judging in market_structure/analysis.py).

A live quote that was current when the market closed is labelled 'closed' (the session's last quote, never 'current')
until a fresh quote or that session's final settlement is due; after that, and for any quote that went stale while the
market traded, it is 'stale'. Settlements keep the calendar-day rule. Fixtures are synthetic dicts; nothing here reads
dashboard data. Times: November 2026 is EST (UTC-5); March 2027 is EDT (UTC-4).
"""

from datetime import date, datetime, timezone
import json
from pathlib import Path
import unittest

from backend.analytics.market_structure import analysis
from backend.markets.pricing import ibkr_futures
from backend.markets.pricing.contracts import (
    coverage_note,
    dashboard_freshness,
    freshness,
    market_closed_window,
)

CFG = json.loads(
    (Path(__file__).resolve().parents[1] / "config/market_structure.json").read_text()
)
STALE_AFTER = (
    15 * 60 + 300
)  # production: open cadence 15 min + 5 min (pricing/contracts.py live_stale_after)
CLOSED_INTERVAL = 180  # production: closed-market cadence (config/contract_prices.json)


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def live(observed, delay=0):
    return dict(
        price_type="live",
        observed_at=observed.isoformat().replace("+00:00", "Z"),
        trading_date=ibkr_futures.session_date(observed),
        delay_seconds=delay,
    )


def settled(trading_date):
    return dict(
        price_type="settlement",
        trading_date=trading_date,
        observed_at=f"{trading_date}T19:30:00Z",
        delay_seconds=0,
    )


def judge(snapshot, now):
    return freshness(
        snapshot,
        now,
        STALE_AFTER,
        market_closed_window(snapshot, STALE_AFTER, CLOSED_INTERVAL),
    )


FRIDAY_CLOSE_QUOTE = live(
    utc(2026, 11, 6, 21, 50)
)  # Fri 16:50 New York, ten minutes before the weekend close
FRIDAY_EARLY_QUOTE = live(
    utc(2026, 11, 6, 19, 26, 39)
)  # Fri 14:26 New York: the collector host stopped (production)


class WindowTests(unittest.TestCase):
    def test_friday_close_window_ends_when_the_settlement_is_collectible(self):
        self.assertEqual(FRIDAY_CLOSE_QUOTE["trading_date"], "2026-11-06")
        window = market_closed_window(FRIDAY_CLOSE_QUOTE, STALE_AFTER, CLOSED_INTERVAL)
        # Closed 17:00 Fri, reopens 18:00 Sun; Friday's close field is attributable from 18:00 Fri, plus 3 h + 5 min.
        self.assertEqual(
            window,
            dict(
                closedAt="2026-11-06T22:00:00Z",
                reopensAt="2026-11-08T23:00:00Z",
                until="2026-11-07T02:05:00Z",
            ),
        )

    def test_daily_break_window_ends_at_the_reopen_allowance(self):
        window = market_closed_window(
            live(utc(2026, 11, 4, 21, 50)), STALE_AFTER, CLOSED_INTERVAL
        )  # Wed 16:50
        self.assertEqual(
            window,
            dict(
                closedAt="2026-11-04T22:00:00Z",
                reopensAt="2026-11-04T23:00:00Z",
                until="2026-11-04T23:20:00Z",
            ),
        )

    def test_no_window_when_the_quote_went_stale_while_the_market_traded(self):
        self.assertIsNone(
            market_closed_window(FRIDAY_EARLY_QUOTE, STALE_AFTER, CLOSED_INTERVAL)
        )
        self.assertIsNone(
            market_closed_window(
                live(utc(2026, 11, 4, 15)), STALE_AFTER, CLOSED_INTERVAL
            )
        )  # Wed 10:00
        self.assertIsNone(
            market_closed_window(settled("2026-11-06"), STALE_AFTER, CLOSED_INTERVAL)
        )

    def test_declared_delay_extends_the_reach_to_the_close(self):
        quote = live(
            utc(2026, 11, 6, 21, 30), delay=600
        )  # Fri 16:30, ten-minute delayed feed: current until 17:00
        self.assertEqual(
            market_closed_window(quote, STALE_AFTER, CLOSED_INTERVAL)["closedAt"],
            "2026-11-06T22:00:00Z",
        )
        self.assertIsNone(
            market_closed_window(
                live(utc(2026, 11, 6, 21, 30)), STALE_AFTER, CLOSED_INTERVAL
            )
        )


class SessionScenarioTests(unittest.TestCase):
    def test_normal_weekday_trading_hours(self):
        quote = live(utc(2026, 11, 4, 15))  # Wed 10:00 New York
        self.assertEqual(judge(quote, utc(2026, 11, 4, 15, 19)), "current")
        self.assertEqual(
            judge(quote, utc(2026, 11, 4, 15, 21)), "stale"
        )  # market open, no newer quote
        self.assertEqual(judge(settled("2026-11-03"), utc(2026, 11, 4, 15)), "current")

    def test_daily_break_then_reopen(self):
        quote = live(utc(2026, 11, 4, 21, 50))
        self.assertEqual(
            judge(quote, utc(2026, 11, 4, 22, 5)), "current"
        )  # 17:05, within the live allowance
        self.assertEqual(
            judge(quote, utc(2026, 11, 4, 22, 30)), "closed"
        )  # 17:30 daily break
        self.assertEqual(
            judge(quote, utc(2026, 11, 4, 23, 19)), "closed"
        )  # 18:19, reopened, new quote not yet due
        self.assertEqual(
            judge(quote, utc(2026, 11, 4, 23, 21)), "stale"
        )  # 18:21, trading again without a new quote

    def test_friday_after_the_close(self):
        self.assertEqual(
            judge(FRIDAY_CLOSE_QUOTE, utc(2026, 11, 6, 22, 30)), "closed"
        )  # 17:30
        self.assertEqual(
            judge(FRIDAY_CLOSE_QUOTE, utc(2026, 11, 7, 2, 4)), "closed"
        )  # 21:04
        self.assertEqual(
            judge(FRIDAY_CLOSE_QUOTE, utc(2026, 11, 7, 2, 6)), "stale"
        )  # 21:06: settlement missed
        self.assertEqual(
            judge(FRIDAY_EARLY_QUOTE, utc(2026, 11, 6, 22, 30)), "stale"
        )  # collector stopped at 14:26

    def test_saturday_and_sunday(self):
        for now in (
            utc(2026, 11, 7, 17),
            utc(2026, 11, 8, 15, 23),
        ):  # Sat noon, Sun 10:23 (the reported case)
            self.assertEqual(
                judge(settled("2026-11-06"), now), "current"
            )  # Friday's final settlement retained
            self.assertEqual(
                judge(FRIDAY_CLOSE_QUOTE, now), "stale"
            )  # settlement collectible but not collected
            self.assertEqual(judge(FRIDAY_EARLY_QUOTE, now), "stale")
        self.assertNotEqual(
            judge(FRIDAY_EARLY_QUOTE, utc(2026, 11, 8, 15, 23)), "current"
        )  # never relabelled live

    def test_monday_before_the_open(self):
        sunday_before_reopen, monday_morning = (
            utc(2026, 11, 8, 22, 30),
            utc(2026, 11, 9, 13),
        )  # Sun 17:30, Mon 08:00
        for now in (sunday_before_reopen, monday_morning):
            self.assertEqual(judge(settled("2026-11-06"), now), "current")
            self.assertEqual(judge(FRIDAY_CLOSE_QUOTE, now), "stale")
        self.assertEqual(
            judge(live(utc(2026, 11, 9, 12, 55)), monday_morning), "current"
        )  # Globex trades from Sun 18:00

    def test_genuinely_missed_sessions(self):
        thursday_quote = live(
            utc(2026, 11, 5, 21, 50)
        )  # Thu 16:50: Friday's whole session missing
        self.assertEqual(judge(thursday_quote, utc(2026, 11, 7, 17)), "stale")
        self.assertEqual(
            judge(settled("2026-11-04"), utc(2026, 11, 12, 19, 30)), "stale"
        )  # Fifth following settlement session
        self.assertEqual(
            judge(settled("2026-11-04"), utc(2026, 11, 8, 15)), "current"
        )  # 4 days: existing rule kept

    def test_thanksgiving_halt_counts_toward_the_next_session(self):
        quote = live(
            utc(2026, 11, 26, 18, 20)
        )  # Thanksgiving 13:20 New York; abbreviated, halts 13:30
        self.assertEqual(quote["trading_date"], "2026-11-27")
        self.assertEqual(
            market_closed_window(quote, STALE_AFTER, CLOSED_INTERVAL),
            dict(
                closedAt="2026-11-26T18:30:00Z",
                reopensAt="2026-11-26T23:00:00Z",
                until="2026-11-26T23:20:00Z",
            ),
        )
        self.assertEqual(judge(quote, utc(2026, 11, 26, 20)), "closed")  # 15:00, halted
        self.assertEqual(
            judge(quote, utc(2026, 11, 26, 23, 30)), "stale"
        )  # 18:30, trading again

    def test_christmas_full_closure(self):
        quote = live(
            utc(2026, 12, 24, 21, 50)
        )  # Thu 16:50; Christmas Friday closed all day
        window = market_closed_window(quote, STALE_AFTER, CLOSED_INTERVAL)
        self.assertEqual(
            window,
            dict(
                closedAt="2026-12-24T22:00:00Z",
                reopensAt="2026-12-27T23:00:00Z",
                until="2026-12-25T02:05:00Z",
            ),
        )
        self.assertEqual(judge(quote, utc(2026, 12, 25, 1)), "closed")
        self.assertEqual(judge(quote, utc(2026, 12, 25, 15)), "stale")
        self.assertEqual(
            judge(settled("2026-12-24"), utc(2026, 12, 28, 13)), "current"
        )  # Mon: Thu settlement, 4 days

    def test_good_friday_long_weekend(self):
        quote = live(utc(2027, 3, 25, 20, 50))  # Thu 16:50 EDT before Good Friday
        window = market_closed_window(quote, STALE_AFTER, CLOSED_INTERVAL)
        self.assertEqual(
            (window["closedAt"], window["reopensAt"]),
            ("2027-03-25T21:00:00Z", "2027-03-28T22:00:00Z"),
        )
        self.assertEqual(judge(settled("2027-03-25"), utc(2027, 3, 29, 12)), "current")


class DashboardTests(unittest.TestCase):
    def dashboard(self, latest, prepared_status="current"):
        return dict(
            status=prepared_status,
            latest=latest,
            liveStaleAfterSeconds=STALE_AFTER,
            marketClosed=market_closed_window(latest, STALE_AFTER, CLOSED_INTERVAL),
        )

    def test_published_status_is_rejudged_at_request_time(self):
        board = self.dashboard(FRIDAY_CLOSE_QUOTE)
        self.assertEqual(
            dashboard_freshness(board, utc(2026, 11, 6, 21, 55)), "current"
        )
        self.assertEqual(dashboard_freshness(board, utc(2026, 11, 6, 23)), "closed")
        self.assertEqual(dashboard_freshness(board, utc(2026, 11, 8, 15)), "stale")
        self.assertEqual(
            dashboard_freshness(dict(board, marketClosed=None), utc(2026, 11, 6, 23)),
            "stale",
        )  # pre-change file
        self.assertEqual(dashboard_freshness(None, utc(2026, 11, 8)), "unavailable")

    def test_coverage_note(self):
        window = market_closed_window(FRIDAY_CLOSE_QUOTE, STALE_AFTER, CLOSED_INTERVAL)
        self.assertEqual(
            coverage_note("CL", FRIDAY_CLOSE_QUOTE, "closed", window)["state"], "closed"
        )
        self.assertIn(
            "not a live price",
            coverage_note("CL", FRIDAY_CLOSE_QUOTE, "closed", window)["reason"],
        )
        self.assertEqual(
            coverage_note("CL", FRIDAY_CLOSE_QUOTE, "stale")["reason"],
            "Latest CL curve is from 2026-11-06 (live); no newer observation was retained",
        )
        self.assertIsNone(coverage_note("CL", FRIDAY_CLOSE_QUOTE, "current"))


class MarketStructureTests(unittest.TestCase):
    """Market Structure judges a listed live quote at request time, not by the dashboard's preparation-time status."""

    spread = next(s for s in CFG["spreads"] if s["id"] == "cl1_cl2")

    def series(self, latest, prepared_status="current"):
        board = dict(
            status=prepared_status,
            latest=latest,
            liveStaleAfterSeconds=STALE_AFTER,
            marketClosed=market_closed_window(latest, STALE_AFTER, CLOSED_INTERVAL),
        )
        current = dict(
            date=latest["trading_date"],
            value=1.24,
            legs=["CLZ26", "CLF27"],
            price_type="live",
            observed_at=latest["observed_at"],
            dashboard_status=prepared_status,
            dashboard=board,
        )
        return analysis.Series(
            self.spread,
            "listed",
            "contract:cl1_cl2",
            points=[dict(current, live=True)],
            current=current,
        )

    def status(self, latest, now, prepared_status="current"):
        return analysis.freshness(
            self.series(latest, prepared_status), now.date(), CFG, now
        )

    def test_production_case_old_live_quote_is_stale_not_current(self):
        # Prepared Friday 14:26 while the quote was live; read on Sunday.
        row = self.status(FRIDAY_EARLY_QUOTE, utc(2026, 11, 8, 15, 23))
        self.assertEqual((row["status"], row["age_days"]), ("stale", 2))
        # Without a request time the preparation-time status is used (unchanged behaviour for other callers).
        self.assertEqual(
            analysis.freshness(self.series(FRIDAY_EARLY_QUOTE), date(2026, 11, 8), CFG)[
                "status"
            ],
            "current",
        )

    def test_closed_status_explains_itself_and_still_reads_the_curve(self):
        row = self.status(FRIDAY_CLOSE_QUOTE, utc(2026, 11, 6, 22, 30))
        self.assertEqual(row["status"], "closed")
        self.assertIn("not a live price", row["rule"])
        self.assertIn("2026-11-07T02:05:00Z", row["rule"])
        self.assertEqual(
            self.status(FRIDAY_CLOSE_QUOTE, utc(2026, 11, 6, 21, 55))["status"],
            "current",
        )
        self.assertEqual(
            self.status(FRIDAY_CLOSE_QUOTE, utc(2026, 11, 7, 17))["status"], "stale"
        )
        # The session's last quote still reads the curve (as 'current' did before the close); a stale one does not.
        reading = dict(
            basis="listed",
            current=dict(value=1.0, date="2026-11-06", observed_at=None),
            freshness=dict(status="closed"),
            best_percentile=None,
        )
        args = (
            None,
            dict(move=1, state="strengthening backwardation"),
            dict(state="normal"),
            CFG,
        )
        self.assertEqual(
            analysis.structure_reading(reading, *args)["reading"], "bullish"
        )
        stale = dict(reading, freshness=dict(status="stale"))
        self.assertEqual(analysis.structure_reading(stale, *args)["reading"], "unknown")


if __name__ == "__main__":
    unittest.main()
