"""Event reactions: contract selection, expiry, sessions/time zones, bar maths, cache/pacing, studies (offline)."""

from datetime import date, datetime, time, timedelta, timezone
import json
import unittest

from backend.analytics.events.reactions import load_config, study
from backend.analytics.events.reactions.bars import BarCache, Pacer, iso
from backend.analytics.events.reactions.compute import (
    BAR,
    event_reactions,
    price_at,
    synchronized,
    timing_ratio,
    INSTRUMENTS,
)
from backend.analytics.events.reactions.contracts import (
    SelectionError,
    select_legs,
    tradable,
)
from backend.analytics.events.reactions.history import classify, fetch, plan
from backend.analytics.events.reactions.sessions import (
    NEW_YORK,
    first_settlement_after,
    is_holiday_session,
    next_session,
    settlement_at,
    trading_session,
    wall,
)
from backend.analytics.events.reactions.store import compute_all, write
from backend.analytics.events.reactions.study import (
    StudyError,
    correlation,
    parse_conditions,
    reaction_value,
    percentile,
    run_study,
    summarize,
)
from backend.analytics.events.store import EventStore, load_config as events_config
from backend.markets.options.models import FutureContract

UTC = timezone.utc
CFG = load_config()
PRODUCTS = CFG["products"]
PARAMS = dict(CFG["reaction"], settlement_clock=time(14, 30), settle_delay_minutes=30)
CODES = "FGHJKMNQUVXZ"


def ny(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=NEW_YORK).astimezone(UTC)


def future(product, delivery, last_trade, con_id=None, clock="14:30:00"):
    """A listed future; delivery 'YYYYMM', last_trade 'YYYYMMDD' (NYMEX time zone)."""
    code = CODES[int(delivery[4:]) - 1]
    return FutureContract(
        con_id=con_id or hash((product, delivery)) % 10_000_000,
        symbol=product,
        local_symbol=f"{product}{code}{delivery[3]}",
        exchange="NYMEX",
        currency="USD",
        contract_month=delivery,
        last_trade_date=last_trade,
        multiplier=1000.0,
        trading_class=product,
        last_trade_time=clock,
        time_zone="America/New_York",
    )


def catalog():
    cl = [
        future("CL", "202610", "20260922"),
        future("CL", "202611", "20261020"),
        future("CL", "202612", "20261117"),
        future("CL", "202701", "20261217"),
        future("CL", "202702", "20270115"),
    ]
    ho = [
        future("HO", "202610", "20260930", clock="14:30:00"),
        future("HO", "202611", "20261030"),
        future("HO", "202612", "20261130"),
        future("HO", "202701", "20261231"),
    ]
    rb = [
        future("RB", d, e)
        for d, e in (
            ("202610", "20260930"),
            ("202611", "20261030"),
            ("202612", "20261130"),
            ("202701", "20261231"),
        )
    ]
    return {"CL": cl, "HO": ho, "RB": rb}


def bars(start, closes, volumes=None, skip=()):
    """1-minute bars from ``start`` (UTC); indices in ``skip`` are missing minutes."""
    return [
        (start + BAR * i, c, (volumes or {}).get(i, 100.0))
        for i, c in enumerate(closes)
        if i not in skip
    ]


class Sessions(unittest.TestCase):
    def test_release_time_is_dst_aware(self):
        self.assertEqual(
            ny(2026, 10, 14, 10, 30), datetime(2026, 10, 14, 14, 30, tzinfo=UTC)
        )  # EDT
        self.assertEqual(
            ny(2026, 11, 4, 10, 30), datetime(2026, 11, 4, 15, 30, tzinfo=UTC)
        )  # EST
        self.assertEqual(
            wall(date(2026, 3, 11), time(10, 30)),
            datetime(2026, 3, 11, 14, 30, tzinfo=UTC),
        )  # after Mar 8 change
        self.assertEqual(
            settlement_at(date(2026, 1, 7)), datetime(2026, 1, 7, 19, 30, tzinfo=UTC)
        )

    def test_naive_times_are_refused(self):
        with self.assertRaises(ValueError):
            trading_session(datetime(2026, 10, 14, 14, 30))

    def test_globex_rollover_weekends_and_holidays(self):
        self.assertEqual(trading_session(ny(2026, 10, 14, 10, 30)), date(2026, 10, 14))
        self.assertEqual(
            trading_session(ny(2026, 10, 14, 18, 5)), date(2026, 10, 15)
        )  # evening open -> next date
        self.assertEqual(
            trading_session(ny(2026, 10, 11, 18, 30)), date(2026, 10, 12)
        )  # Sunday evening -> Monday
        # MLK Day 2026-01-19: abbreviated session, trades count toward Tuesday.
        self.assertTrue(is_holiday_session(ny(2026, 1, 19, 10, 30)))
        self.assertEqual(trading_session(ny(2026, 1, 19, 10, 30)), date(2026, 1, 20))

    def test_settlement_after_event(self):
        self.assertEqual(
            first_settlement_after(ny(2026, 10, 14, 10, 30)), date(2026, 10, 14)
        )
        # An event after the 14:30 settlement (API 16:30) first settles the next session.
        self.assertEqual(
            first_settlement_after(ny(2026, 10, 13, 16, 30)), date(2026, 10, 14)
        )
        self.assertEqual(
            first_settlement_after(ny(2026, 10, 16, 16, 30)), date(2026, 10, 19)
        )  # Friday -> Monday
        # Next-day settlement skips Thanksgiving and Good Friday.
        self.assertEqual(next_session(date(2025, 11, 26)), date(2025, 11, 28))
        self.assertEqual(next_session(date(2026, 4, 2)), date(2026, 4, 6))


class ContractSelection(unittest.TestCase):
    def test_front_and_second_at_event(self):
        legs = select_legs(catalog(), PRODUCTS, ny(2026, 10, 14, 10, 30))
        self.assertEqual(
            (legs["m1"]["contract_id"], legs["m2"]["contract_id"]), ("CLX26", "CLZ26")
        )
        self.assertEqual(legs["m1"]["local_symbol"], "CLX6")

    def test_expiry_day_switches_at_last_trade_moment_not_midnight(self):
        before = select_legs(
            catalog(), PRODUCTS, ny(2026, 10, 20, 10, 30)
        )  # CLX6 last trading day, before 14:30
        after = select_legs(catalog(), PRODUCTS, ny(2026, 10, 20, 14, 31))
        self.assertEqual(before["m1"]["contract_id"], "CLX26")
        self.assertEqual(after["m1"]["contract_id"], "CLZ26")
        self.assertEqual(after["m2"]["contract_id"], "CLF27")

    def test_expired_contracts_without_ibkr_time_expire_at_configured_new_york_time(
        self,
    ):
        # IBKR omits lastTradeTime for expired futures; midnight would keep CLX6 front after its 14:30 expiry.
        cat = catalog()
        cat["CL"] = [
            future("CL", f.contract_month, f.last_trade_date, clock="")
            for f in cat["CL"]
        ]
        self.assertEqual(
            select_legs(cat, PRODUCTS, ny(2026, 10, 20, 14, 29))["m1"]["contract_id"],
            "CLX26",
        )
        self.assertEqual(
            select_legs(cat, PRODUCTS, ny(2026, 10, 20, 16, 30))["m1"]["contract_id"],
            "CLZ26",
        )
        self.assertEqual(
            select_legs(cat, PRODUCTS, ny(2026, 10, 14, 10, 30))["m1"]["expires_at"],
            "2026-10-20T18:30:00Z",
        )

    def test_cracks_use_same_delivery_month_not_product_front(self):
        # After CLX6 expires (Oct 21) HO front is still HOX6 (expires Oct 30); the crack must use HOZ6 with CLZ6.
        legs = select_legs(catalog(), PRODUCTS, ny(2026, 10, 28, 10, 30))
        self.assertEqual(legs["m1"]["contract_id"], "CLZ26")
        self.assertEqual(legs["ho"]["contract_id"], "HOZ26")
        self.assertEqual(legs["rb"]["contract_id"], "RBZ26")
        self.assertEqual(
            tradable(catalog()["HO"], PRODUCTS["HO"], ny(2026, 10, 28, 10, 30))[
                0
            ].local_symbol,
            "HOX6",
        )

    def test_missing_front_contract_is_refused_not_promoted(self):
        incomplete = catalog()
        incomplete["CL"] = [f for f in incomplete["CL"] if f.contract_month != "202611"]
        with self.assertRaises(SelectionError) as raised:
            select_legs(incomplete, PRODUCTS, ny(2026, 10, 14, 10, 30))
        self.assertEqual(raised.exception.reason, "catalog_gap")

    def test_missing_second_month_is_refused(self):
        gap = catalog()
        gap["CL"] = [f for f in gap["CL"] if f.contract_month != "202612"]
        with self.assertRaises(SelectionError):
            select_legs(gap, PRODUCTS, ny(2026, 10, 14, 10, 30))

    def test_missing_crack_leg_is_absent_and_reported(self):
        cat = catalog()
        cat["RB"] = []
        legs = select_legs(cat, PRODUCTS, ny(2026, 10, 14, 10, 30))
        self.assertNotIn("rb", legs)
        records = {
            r["instrument"]: r
            for r in event_reactions(
                legs, {}, {}, ny(2026, 10, 14, 10, 30), ny(2026, 10, 20, 0), PARAMS
            )
        }
        self.assertEqual(records["rb_crack"]["status"], "no_contracts")


class Maths(unittest.TestCase):
    T0 = ny(2026, 10, 14, 10, 30)

    def legs(self):
        return select_legs(catalog(), PRODUCTS, self.T0)

    def series(self, closes, skip=(), volumes=None):
        # Bars from T0-40 so ref (10:29 bar) is index 39 and the 10:30 bar is index 40.
        return bars(self.T0 - BAR * 40, closes, volumes, skip)

    def react(self, intraday, daily=None, now=None, instruments=None):
        return {
            r["instrument"]: r
            for r in event_reactions(
                self.legs(),
                intraday,
                daily or {},
                self.T0,
                now or ny(2026, 10, 20, 0),
                PARAMS,
                instruments,
            )
        }

    def test_reference_and_horizons_use_bar_end_times(self):
        closes = [70.0 + 0.01 * i for i in range(140)]  # bar i closes at 70 + 0.01 i
        legs = self.legs()
        r = self.react(
            {legs["m1"]["con_id"]: self.series(closes)}, instruments=["cl_m1"]
        )["cl_m1"]
        self.assertEqual(r["status"], "ok")
        self.assertAlmostEqual(r["ref_price"], 70.39)  # 10:29 bar, ends 10:30
        self.assertEqual(r["ref_at"], self.T0)
        points = {p["point"]: p for p in r["points"]}
        self.assertAlmostEqual(points["t+1"]["price"], 70.40)  # 10:30 bar, ends 10:31
        self.assertAlmostEqual(points["t+5"]["change"], 0.05)
        self.assertAlmostEqual(points["t+60"]["change"], 0.60)
        self.assertAlmostEqual(points["t-30"]["change"], -0.30)
        self.assertAlmostEqual(points["t+5"]["pct"], 100 * 0.05 / 70.39, places=6)
        self.assertEqual(points["t+15"]["observed_at"], self.T0 + BAR * 15)

    def test_signed_prices_preserve_dollar_reaction_and_skip_percentage(self):
        for price in (-37.63, 0.0):
            with self.subTest(price=price):
                legs = self.legs()
                r = self.react(
                    {legs["m1"]["con_id"]: self.series([18.27] * 40 + [price] * 100)},
                    instruments=["cl_m1"],
                )["cl_m1"]
                r["points"] = {p["point"]: p for p in r["points"]}
                point = r["points"]["t+1"]
                self.assertAlmostEqual(point["change"], price - 18.27)
                self.assertIsNone(point["pct"])
                # Stored reactions from older runs may still carry a percentage.
                point["pct"] = -300
                value, rejected = reaction_value(r, "t+1", "pct")
                self.assertIsNone(value)
                self.assertEqual(rejected["status"], "non_positive_price")
                self.assertAlmostEqual(
                    reaction_value(r, "t+1", "change")[0], price - 18.27
                )

    def test_missing_bars_fall_back_within_staleness_only(self):
        closes = [70.0 + 0.01 * i for i in range(140)]
        legs = self.legs()
        # The 10:29 bar is missing: the 10:28 close (one minute stale) is the reference.
        r = self.react(
            {legs["m1"]["con_id"]: self.series(closes, skip={39})},
            instruments=["cl_m1"],
        )["cl_m1"]
        self.assertAlmostEqual(r["ref_price"], 70.38)
        # Six minutes without trades before T0: no reference at all.
        r = self.react(
            {legs["m1"]["con_id"]: self.series(closes, skip=set(range(34, 40)))},
            instruments=["cl_m1"],
        )["cl_m1"]
        self.assertEqual(r["status"], "no_reference")
        # The T+5 bar is missing: the T+4 bar is used, flagged one minute stale.
        r = self.react(
            {legs["m1"]["con_id"]: self.series(closes, skip={44})},
            instruments=["cl_m1"],
        )["cl_m1"]
        p5 = next(p for p in r["points"] if p["point"] == "t+5")
        self.assertAlmostEqual(p5["price"], 70.43)
        self.assertEqual(p5["stale_minutes"], 1.0)

    def test_post_release_points_never_use_pre_release_trades(self):
        times = [self.T0 - BAR * k for k in range(10, 0, -1)]
        self.assertEqual(
            price_at(times, [1.0] * 10, self.T0 + BAR, 5, not_before=self.T0)[3],
            "missing",
        )
        self.assertEqual(price_at(times, [1.0] * 10, self.T0, 5)[0], 1.0)

    def test_spreads_only_use_minutes_where_every_leg_traded(self):
        legs = self.legs()
        m1 = self.series([70.0 + 0.01 * i for i in range(140)])
        m2 = self.series(
            [69.5 + 0.01 * i for i in range(140)], skip={39, 44}
        )  # M2 silent in 10:29 and 10:34
        intraday = {legs["m1"]["con_id"]: m1, legs["m2"]["con_id"]: m2}
        times, prices, _ = synchronized(INSTRUMENTS["cl_m1_m2"], legs, intraday)
        self.assertNotIn(self.T0 - BAR, times)
        self.assertTrue(all(abs(p - 0.5) < 1e-9 for p in prices))
        r = self.react(intraday, instruments=["cl_m1_m2"])["cl_m1_m2"]
        # Reference falls back to the 10:28 minute, when both legs traded: never M1@10:29 - M2@10:28.
        self.assertEqual(r["ref_at"], self.T0 - BAR)
        p5 = next(p for p in r["points"] if p["point"] == "t+5")
        self.assertEqual(p5["observed_at"], self.T0 + BAR * 4)
        self.assertAlmostEqual(p5["change"], 0.0)

    def test_cracks_are_42_times_product_minus_crude(self):
        legs = self.legs()
        intraday = {
            legs["m1"]["con_id"]: self.series([70.0] * 140),
            legs["ho"]["con_id"]: self.series([2.5] * 40 + [2.6] * 100),
        }
        r = self.react(intraday, instruments=["ho_crack"])["ho_crack"]
        self.assertAlmostEqual(r["ref_price"], 42 * 2.5 - 70)
        self.assertAlmostEqual(
            next(p for p in r["points"] if p["point"] == "t+1")["change"], 42 * 0.1
        )
        self.assertIsNone(
            next(p for p in r["points"] if p["point"] == "t+1")["pct"]
        )  # no % for spreads

    def test_settlements_from_daily_bars_with_intraday_fallback(self):
        legs = self.legs()
        m1 = self.series([70.0] * 300)  # through 15:20 ET
        daily = {
            legs["m1"]["con_id"]: {date(2026, 10, 14): 71.0, date(2026, 10, 15): 72.5}
        }
        r = self.react({legs["m1"]["con_id"]: m1}, daily, instruments=["cl_m1"])[
            "cl_m1"
        ]
        points = {p["point"]: p for p in r["points"]}
        self.assertEqual(
            (points["settle"]["source"], points["settle"]["change"]), ("daily_bar", 1.0)
        )
        self.assertEqual(
            (points["next_settle"]["source"], points["next_settle"]["change"]),
            ("daily_bar", 2.5),
        )
        self.assertEqual(points["next_settle"]["session"], date(2026, 10, 15))
        r = self.react({legs["m1"]["con_id"]: m1}, {}, instruments=["cl_m1"])["cl_m1"]
        points = {p["point"]: p for p in r["points"]}
        self.assertEqual(points["settle"]["source"], "bar_close")  # 14:29 bar close
        self.assertEqual(points["next_settle"]["status"], "missing")  # needs daily bars

    def test_expiring_front_has_no_next_day_settlement(self):
        t0 = ny(2026, 10, 20, 10, 30)  # CLX6 last trading day
        legs = select_legs(catalog(), PRODUCTS, t0)
        con = legs["m1"]["con_id"]
        intraday = {con: bars(t0 - BAR * 40, [70.0] * 300)}
        daily = {con: {date(2026, 10, 20): 70.5}}
        r = {
            x["instrument"]: x
            for x in event_reactions(
                legs, intraday, daily, t0, ny(2026, 10, 25, 0), PARAMS, ["cl_m1"]
            )
        }["cl_m1"]
        points = {p["point"]: p for p in r["points"]}
        self.assertEqual(points["settle"]["status"], "ok")
        self.assertEqual(points["next_settle"]["status"], "expired")
        self.assertAlmostEqual(r["front_days_to_expiry"], 4 / 24, places=4)

    def test_pending_horizons_are_not_computed_early(self):
        legs = self.legs()
        r = self.react(
            {legs["m1"]["con_id"]: self.series([70.0] * 60)},
            now=self.T0 + BAR * 10,
            instruments=["cl_m1"],
        )["cl_m1"]
        points = {p["point"]: p for p in r["points"]}
        self.assertEqual(points["t+5"]["status"], "ok")
        self.assertEqual(points["t+15"]["status"], "pending")
        self.assertEqual(points["settle"]["status"], "pending")

    def test_timing_ratio_detects_release_burst(self):
        start = self.T0 - BAR * 40
        quiet = bars(start, [70.0] * 60)
        burst = bars(start, [70.0] * 60, volumes={40: 2000.0, 41: 1500.0})
        times = [t for t, _, _ in burst]
        self.assertGreater(
            timing_ratio(times, [v for _, _, v in burst], self.T0, 2), 10
        )
        self.assertEqual(
            timing_ratio(
                [t for t, _, _ in quiet], [v for _, _, v in quiet], self.T0, 2
            ),
            1.0,
        )


class FakeGateway:
    def __init__(self, answers):
        self.answers, self.calls = answers, []
        self.account_mode = "live"

    def historical_bars(self, con_id, end, duration, bar_size, what):
        self.calls.append((con_id, bar_size, end))
        answer = (
            self.answers.pop(0)
            if self.answers
            else ([], [{"code": 162, "message": "HMDS query returned no data"}])
        )
        return answer

    def is_connected(self):
        return True


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class CacheAndPacing(unittest.TestCase):
    def test_pacer_limits_window_and_spacing(self):
        clock = Clock()
        pacer = Pacer(
            max_requests=3,
            window_seconds=600,
            min_interval_seconds=3,
            clock=clock,
            sleep=clock.sleep,
        )
        stamps = []
        for _ in range(5):
            pacer.wait()
            stamps.append(clock.now)
        self.assertEqual(stamps[:3], [0.0, 3.0, 6.0])
        self.assertEqual(
            stamps[3], 600.0
        )  # fourth waits for the first to leave the window
        self.assertEqual(stamps[4], 603.0)

    def test_classification(self):
        self.assertEqual(classify([{"close": 1}], [])[0], "ok")
        self.assertEqual(
            classify(
                [],
                [
                    {
                        "code": 162,
                        "message": "Historical Market Data Service error message:HMDS query returned no data",
                    }
                ],
            )[0],
            "empty",
        )
        self.assertEqual(
            classify(
                [],
                [{"code": 162, "message": "Historical data request pacing violation"}],
            )[0],
            "pacing",
        )
        self.assertEqual(
            classify([], [{"code": 10090, "message": "not subscribed"}])[0],
            "not_entitled",
        )
        self.assertEqual(classify([], [])[0], "error")  # timeout: not cached

    def test_fetch_caches_and_retries_pacing(self):
        cache = BarCache(":memory:")
        clock = Clock()
        pacer = Pacer(
            max_requests=50,
            min_interval_seconds=0,
            violation_backoff_seconds=60,
            clock=clock,
            sleep=clock.sleep,
        )
        bar = dict(start="2026-10-14T14:29:00Z", close=70.0, volume=10.0)
        gateway = FakeGateway(
            [
                ([], [{"code": 162, "message": "pacing violation"}]),
                ([bar], []),
                ([], []),
            ]
        )
        end = ny(2026, 10, 14, 17)
        requests = [
            dict(
                con_id=1,
                bar_size="1 min",
                what="TRADES",
                session="2026-10-14",
                end=end,
                duration="1 D",
                label="a",
            ),
            dict(
                con_id=2,
                bar_size="1 min",
                what="TRADES",
                session="2026-10-14",
                end=end,
                duration="1 D",
                label="b",
            ),
        ]
        summary = fetch(gateway, cache, requests, pacer, attempts=2)
        self.assertEqual((summary["ok"], summary["pacing_violations"]), (1, 1))
        self.assertEqual(clock.now, 60.0)
        self.assertTrue(cache.is_cached(1, "1 min", "TRADES", "2026-10-14"))
        self.assertFalse(
            cache.is_cached(2, "1 min", "TRADES", "2026-10-14")
        )  # timed out twice: retried next run
        self.assertEqual(
            cache.intraday(
                1, "1 min", "TRADES", ny(2026, 10, 14, 0), ny(2026, 10, 15, 0)
            )[0][1],
            70.0,
        )

    def test_plan_skips_cached_keys_and_unfinished_sessions(self):
        cache = BarCache(":memory:")
        cat = catalog()
        for product, futures in cat.items():
            cache.upsert_contracts(product, futures, ny(2026, 10, 1, 0))
        events = [
            dict(
                id="eia_wpsr:2026-10-09",
                released_at=iso(ny(2026, 10, 14, 10, 30)),
                scheduled_at=None,
            ),
            dict(
                id="eia_wpsr:2026-10-16",
                released_at=iso(ny(2026, 10, 21, 10, 30)),
                scheduled_at=None,
            ),
        ]
        now = ny(2026, 10, 21, 12, 0)
        requests, skipped = plan(events, cache.catalog(), CFG, cache, now)
        self.assertEqual(
            skipped, [("eia_wpsr:2026-10-16", "event session not finished")]
        )
        intraday = [r for r in requests if r["bar_size"] == "1 min"]
        self.assertEqual(
            len(intraday), 4
        )  # CL M1, CL M2, HO, RB of the same delivery month
        self.assertTrue(all(r["end"] == ny(2026, 10, 14, 17) for r in intraday))
        daily = [r for r in requests if r["bar_size"] == "1 day"]
        self.assertEqual({r["session"] for r in daily}, {"through:2026-10-15"})
        for r in requests:
            cache.record(r["con_id"], r["bar_size"], r["what"], r["session"], "ok", [])
        again, _ = plan(events, cache.catalog(), CFG, cache, now)
        self.assertEqual(again, [])

    def test_daily_bars_wait_for_the_session_to_close(self):
        cache = BarCache(":memory:")
        for product, futures in catalog().items():
            cache.upsert_contracts(product, futures, ny(2026, 10, 1, 0))
        events = [
            dict(
                id="eia_wpsr:2026-10-09",
                released_at=iso(ny(2026, 10, 14, 10, 30)),
                scheduled_at=None,
            )
        ]
        # 15:10 on the next day: settled at 14:30, but the session trades until 17:00, so the daily bar is not final.
        requests, _ = plan(
            events, cache.catalog(), CFG, cache, ny(2026, 10, 15, 15, 10)
        )
        self.assertEqual(
            {r["session"] for r in requests if r["bar_size"] == "1 day"},
            {"through:2026-10-14"},
        )
        requests, _ = plan(
            events, cache.catalog(), CFG, cache, ny(2026, 10, 15, 17, 45)
        )
        self.assertEqual(
            {r["session"] for r in requests if r["bar_size"] == "1 day"},
            {"through:2026-10-15"},
        )


class Studies(unittest.TestCase):
    def setUp(self):
        self.store = EventStore(":memory:", events_config())
        self.cfg = load_config()

    def tearDown(self):
        self.store.close()

    def add(self, week, crude, gasoline, cl5, spread5=0.01, z=None, surprise=None):
        reference = date(2025, 1, 3) + timedelta(weeks=week)
        released = ny(
            reference.year, reference.month, reference.day, 10, 30
        ) + timedelta(days=5)
        eid = self.store.ensure_event(
            "eia_wpsr", reference.isoformat(), released, "rule", released
        )
        self.store.attach_release(
            eid,
            {
                "crude_inventories": {"actual": crude, "level": 420 + crude},
                "gasoline_inventories": {"actual": gasoline},
            },
            released + timedelta(hours=1),
            first_seen_at=iso(released + BAR),
            quality="first_release",
        )
        if surprise is not None:
            self.store.db.execute(
                "UPDATE event_metrics SET surprise_abs=?, surprise_z=? WHERE event_id=? AND metric='crude_inventories'",
                (surprise, z, eid),
            )
        for name, change, ref in (("cl_m1", cl5, 70.0), ("cl_m1_m2", spread5, 0.4)):
            points = [
                dict(
                    point="ref",
                    offset_minutes=0,
                    target_at=released,
                    price=ref,
                    observed_at=released,
                    change=0.0,
                    pct=0.0 if name == "cl_m1" else None,
                    stale_minutes=0,
                    source="bar_close",
                    status="ok",
                ),
                dict(
                    point="t+5",
                    offset_minutes=5,
                    target_at=released + BAR * 5,
                    price=ref + change,
                    observed_at=released + BAR * 5,
                    change=change,
                    pct=100 * change / ref if name == "cl_m1" else None,
                    stale_minutes=0,
                    source="bar_close",
                    status="ok",
                ),
            ]
            write(
                self.store.db,
                eid,
                released,
                "released_at",
                dict(
                    instrument=name,
                    status="ok",
                    legs=[{"local_symbol": "CLG5"}],
                    ref_price=ref,
                    ref_at=released,
                    timing_ratio=5.0,
                    front_days_to_expiry=10.0,
                    points=points,
                    session_date=released.date(),
                ),
                released,
            )
        return eid

    def test_statistics_and_percentiles(self):
        self.assertEqual(percentile([1, 2, 3, 4], 50), 2.5)
        self.assertEqual(percentile([1, 2, 3, 4], 25), 1.75)
        s = summarize([1, -1, 2, 3, 0, 5], dict(min_sample=5, warn_sample=20))
        self.assertEqual(
            (s["n"], s["sample"], s["median"], s["zero"]), (6, "small", 1.5, 1)
        )
        self.assertAlmostEqual(s["win_rate"], 4 / 6 * 100, places=5)
        self.assertNotIn(
            "median", summarize([1, 2], dict(min_sample=5, warn_sample=20))
        )
        self.assertEqual(correlation([(1, 2), (2, 4), (3, 6)])[:2], (1.0, 2.0))

    def test_conditions_resolve_aliases_and_validate(self):
        resolve = lambda name: self.store.metric_config("eia_wpsr", name)  # noqa: E731
        parsed = parse_conditions("crude.actual<=-5; gasoline.actual>0", resolve)
        self.assertEqual(
            [c[:4] for c in parsed],
            [
                ("crude_inventories", "actual", "<=", -5.0),
                ("gasoline_inventories", "actual", ">", 0.0),
            ],
        )
        for bad in (
            "crude<=-5",
            "crude.price<1",
            "nonsense.actual<1",
            "crude.actual<=x",
        ):
            with self.assertRaises(Exception):
                parse_conditions(bad, resolve)

    def test_crude_draw_with_gasoline_build(self):
        for week in range(12):
            draw = week % 2 == 0
            self.add(
                week,
                crude=-6.0 if draw else 2.0,
                gasoline=1.0 if week % 4 == 0 else -1.0,
                cl5=0.3 if draw else -0.2,
            )
        result = run_study(
            self.store,
            dict(conditions="crude.actual<=-5;gasoline.actual>0", horizon="t+5"),
            self.cfg,
        )
        self.assertEqual(result["matched"], 3)
        self.assertNotIn("median", result["summary"])  # 3 < min_sample: withheld
        self.assertTrue(any("below the minimum" in w for w in result["warnings"]))
        self.assertEqual(len(result["events"]), 3)
        draws = run_study(
            self.store, dict(conditions="crude.actual<=-5", horizon="t+5"), self.cfg
        )
        self.assertEqual(
            (
                draws["matched"],
                draws["summary"]["median"],
                draws["summary"]["win_rate"],
            ),
            (6, 0.3, 100.0),
        )
        self.assertTrue(any("Small sample" in w for w in draws["warnings"]))
        self.assertEqual(draws["baseline"]["n"], 12)
        path = {x["point"]: x for x in draws["path"]}
        self.assertEqual((path["t+5"]["n"], path["t+5"]["median"]), (6, 0.3))
        self.assertEqual((path["t+60"]["n"], path["t+60"]["median"]), (0, None))
        small = {
            x["point"]: x
            for x in run_study(
                self.store,
                dict(conditions="crude.actual<=-5;gasoline.actual>0"),
                self.cfg,
            )["path"]
        }
        self.assertEqual(
            (small["t+5"]["n"], small["t+5"]["median"]), (3, None)
        )  # withheld below min_sample
        grid = {(g["instrument"], g["horizon"]): g for g in draws["grid"]}
        self.assertEqual(grid[("cl_m1_m2", "t+5")]["n"], 6)

    def test_grid_pairs_markets_at_each_horizon_and_keeps_zero_changes(self):
        for week in range(7):
            self.add(week, -1, 0, cl5=week / 10, spread5=0.0)
        self.store.db.execute(
            "DELETE FROM event_reaction_points WHERE point='t+5' AND instrument='cl_m1' "
            "AND event_id='eia_wpsr:2025-01-03'"
        )
        self.store.db.execute(
            "DELETE FROM event_reaction_points WHERE point='t+5' AND instrument='cl_m1_m2' "
            "AND event_id='eia_wpsr:2025-02-14'"
        )
        result = run_study(self.store, dict(horizon="t+5"), self.cfg)
        grid = {(g["instrument"], g["horizon"]): g for g in result["grid"]}
        spread = grid[("cl_m1_m2", "t+5")]
        self.assertEqual(spread["n"], 6)
        self.assertEqual(
            (spread["paired"]["market"]["n"], spread["paired"]["market"]["median"]),
            (5, 0.0),
        )
        self.assertEqual(
            (
                spread["paired"]["reference"]["n"],
                spread["paired"]["reference"]["median"],
            ),
            (5, 0.3),
        )
        self.assertEqual(grid[("cl_m1_m2", "t+15")]["paired"]["market"]["n"], 0)

    def test_surprise_filters_need_consensus_and_z(self):
        for week in range(8):
            self.add(
                week,
                crude=-1.0,
                gasoline=0.0,
                cl5=0.1 * week,
                z=-1.5 if week < 6 else 0.5,
                surprise=-2.0 if week < 6 else 0.4,
            )
        self.add(9, crude=-1.0, gasoline=0.0, cl5=1.0)  # no consensus
        result = run_study(
            self.store, dict(metric="crude", z_bucket="le_-1", horizon="t+5"), self.cfg
        )
        self.assertEqual(result["matched"], 6)
        self.assertEqual(result["excluded"].get("no_surprise_z"), 1)
        self.assertTrue(any("no recorded consensus" in w for w in result["warnings"]))
        negative = run_study(
            self.store,
            dict(metric="crude", surprise="negative", surprise_min=1.0),
            self.cfg,
        )
        self.assertEqual(negative["matched"], 6)
        with self.assertRaises(StudyError):
            run_study(self.store, dict(z_bucket="le_-1"), self.cfg)  # no metric
        with self.assertRaises(StudyError):
            run_study(self.store, dict(instrument="cl_m1_m2", measure="pct"), self.cfg)
        with self.assertRaises(StudyError):
            run_study(self.store, dict(bogus=1), self.cfg)

    def test_curve_regime_filter(self):
        self.add(0, -1, 0, 0.1)
        self.add(1, -1, 0, 0.2)
        self.store.db.execute(
            "UPDATE event_reactions SET ref_price=-0.3 WHERE instrument='cl_m1_m2' AND event_id='eia_wpsr:2025-01-10'"
        )
        result = run_study(self.store, dict(curve="contango"), self.cfg)
        self.assertEqual(
            [e["event_id"] for e in result["events"]], ["eia_wpsr:2025-01-10"]
        )

    def test_a_week_released_on_another_day_has_no_reaction(self):
        """EIA published the week to 2025-12-19 on December 29, not on the scheduled day."""
        late, usual = self.add(50, 1.0, 0.0, 0.5), self.add(49, 1.0, 0.0, 0.5)
        self.store.db.execute("UPDATE events SET released_at=NULL")
        events = study.load(self.store, "eia_wpsr")
        self.assertEqual(events[late]["release_date"], "2025-12-29")
        self.assertEqual(events[late]["reactions"], {})
        self.assertTrue(events[usual]["reactions"])


class EndToEnd(unittest.TestCase):
    def test_compute_all_from_cache_then_study(self):
        store = EventStore(":memory:", events_config())
        cache = BarCache(":memory:")
        cfg = json.loads(json.dumps(CFG))
        cat = catalog()
        for product, futures in cat.items():
            cache.upsert_contracts(product, futures, ny(2026, 9, 1, 0))
        t0 = ny(2026, 10, 14, 10, 30)
        eid = store.ensure_event("eia_wpsr", "2026-10-09", t0, "rule", t0)
        store.attach_release(
            eid,
            {"crude_inventories": {"actual": -5.5}},
            t0 + BAR,
            first_seen_at=iso(t0 + BAR),
        )
        legs = select_legs(cache.catalog(), PRODUCTS, t0)
        for role, base in (("m1", 70.0), ("m2", 69.6), ("ho", 2.4), ("rb", 2.0)):
            rows = [
                dict(
                    start=iso(t0 + BAR * (i - 40)),
                    close=base + (0.01 * (i - 39) if i >= 40 else 0),
                    volume=100.0,
                )
                for i in range(300)
            ]
            cache.record(
                legs[role]["con_id"], "1 min", "TRADES", "2026-10-14", "ok", rows
            )
        counts = compute_all(store.db, cache, cfg, ny(2026, 10, 20, 0))
        self.assertEqual(counts, {"ok": 5})
        result = run_study(
            store, dict(conditions="crude.actual<=-5", horizon="t+5"), cfg
        )
        self.assertEqual(result["matched"], 1)
        self.assertAlmostEqual(result["events"][0]["value"], 0.05)
        self.assertEqual(result["events"][0]["legs"], ["CLX6"])
        spread = run_study(store, dict(instrument="cl_m1_m2", horizon="t+5"), cfg)
        self.assertAlmostEqual(spread["events"][0]["value"], 0.0)
        store.close()
        cache.close()


if __name__ == "__main__":
    unittest.main()


def test_pre_release_drift_uses_start_price_for_stored_and_macro_reactions():
    from backend.analytics.events.reactions.macro import record
    from backend.analytics.events.reactions.study import reaction_value

    prices = {"ref": 100.0, "t-30": 80.0, "t-5": 0.0}
    event = {"released_at": "2026-03-10T12:30:00Z", "reactions": {}}
    record(event, "market", prices)
    reaction = event["reactions"]["market"]
    for row in (
        reaction,
        dict(
            reaction,
            points={
                "t-30": {"status": "ok", "price": 80.0, "change": -20.0, "pct": -20.0}
            },
        ),
    ):
        assert reaction_value(row, "pre_30", "pct")[0] == 25.0
        assert reaction_value(row, "pre_30", "change")[0] == 20.0
    assert reaction_value(reaction, "t-30", "pct")[0] == -20.0
    assert reaction_value(reaction, "pre_5", "pct")[0] is None
