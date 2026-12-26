"""15-min front-month intraday bars (pricing/futures_intraday.py). IBKR is never contacted."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from backend.markets.options.models import FutureContract
from backend.markets.options.store import OptionsStore
from backend.markets.options.duck import OneShot  # noqa: E402
from backend.storage import migrations

CL = dict(
    symbol="CL",
    exchange="NYMEX",
    currency="USD",
    trading_class="CL",
    multiplier=1000,
    months=12,
)
BZ = dict(
    symbol="BZ",
    exchange="NYMEX",
    currency="USD",
    trading_class="BZ",
    multiplier=1000,
    months=6,
)
SOURCE = dict(
    products=dict(CL=CL, BZ=BZ),
    intraday=dict(client_id=69, products=["CL", "BZ"], bar_size="15 mins"),
)


def fut(
    con_id,
    symbol,
    month,
    last,
    last_time="14:30",
    multiplier=1000.0,
    trading_class=None,
):
    codes = "FGHJKMNQUVXZ"
    return FutureContract(
        con_id=con_id,
        symbol=symbol,
        local_symbol=f"{symbol}{codes[int(month[4:]) - 1]}{month[3]}",
        exchange="NYMEX",
        currency="USD",
        contract_month=month,
        last_trade_date=last,
        multiplier=multiplier,
        trading_class=trading_class or symbol,
        last_trade_time=last_time,
        time_zone="US/Eastern",
    )


# IBKR's real formats: last_trade_date YYYYMMDD, listed out of order, plus an expired contract and an MCL-sized one.
LISTED = {
    "CL": [
        fut(13, "CL", "202701", "20261218"),
        fut(11, "CL", "202611", "20261020"),
        fut(12, "CL", "202612", "20261120"),
        fut(14, "CL", "202702", "20270120"),
        fut(15, "CL", "202612", "20261119", multiplier=100.0, trading_class="MCL"),
        fut(30, "CL", "202912", "20291119"),
    ],
    "BZ": [
        fut(21, "BZ", "202701", "20261130", last_time="16:30"),
        fut(22, "BZ", "202702", "20261230", last_time="16:30"),
    ],
}
MON = datetime(
    2026, 11, 16, 15, 7, tzinfo=timezone.utc
)  # Monday 10:07 New York, Globex open


def bars(start, count, base=60.0):
    at = datetime.fromisoformat(start)
    return [
        dict(
            start=(at + timedelta(minutes=15 * i)).isoformat(),
            open=base,
            high=base + 1,
            low=base - 1,
            close=base + i / 100,
            volume=10.0,
            wap=None,
            trades=5,
        )
        for i in range(count)
    ]


class Gateway:
    def __init__(self, answer=None):
        self.requests, self.account_mode, self.answer = [], "live", answer

    def connect(self):
        pass

    def close(self):
        pass

    def listed_futures(self, spec, include_expired=True):
        return LISTED[spec["symbol"]]

    def historical_bars(
        self, con_id, end, duration, bar_size, what, timeout=90, use_rth=False
    ):
        self.requests.append((con_id, end, duration, bar_size))
        if self.answer:
            return self.answer(con_id, end, duration)
        return bars(
            "2026-11-16T14:00:00+00:00", 6
        ), []  # 14:00..15:15; 15:00 and 15:15 still forming at 15:07


class Pacer:
    waits = 0

    def wait(self):
        Pacer.waits += 1

    def violation(self):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def collect(self, now=MON, gateway=None, **kw):
        from backend.markets.pricing.futures_intraday import collect

        gateway = gateway or Gateway()
        return collect(
            gateway,
            self.store,
            SOURCE,
            self.root,
            clock=lambda: now,
            pacer=Pacer(),
            **kw,
        ), gateway

    def rows(self, product="CL"):
        return (
            OneShot(self.store, "ibkr")
            .execute(
                "SELECT con_id, bar_time, contract_id, expiration_date, close FROM "
                "futures_intraday_bars WHERE product=? ORDER BY bar_time",
                (product,),
            )
            .fetchall()
        )


class SelectionTests(Base):
    def test_front_contracts_follow_the_roll_rule_not_the_deepest_months(self):
        from backend.markets.pricing.futures_intraday import front_contracts, keep_from

        fronts = front_contracts(LISTED["CL"], CL, keep_from(MON), MON)
        # Window starts 2026-11-08 00:00 NY: CLZ6 is front (CLX6 expired 10-20), CLF7 only after 11-20 14:30 ET.
        self.assertEqual([f.local_symbol for f, _, _ in fronts], ["CLZ6"])
        later = datetime(2026, 11, 23, 15, 0, tzinfo=timezone.utc)
        fronts = front_contracts(LISTED["CL"], CL, keep_from(later), later)
        self.assertEqual([f.local_symbol for f, _, _ in fronts], ["CLZ6", "CLF7"])
        self.assertEqual(
            fronts[1][1], fronts[0][2]
        )  # CLF7 is front from CLZ6's last-trade moment
        self.assertEqual(
            fronts[0][2].isoformat(), "2026-11-20T19:30:00+00:00"
        )  # 14:30 New York

    def test_other_contract_size_is_never_the_front(self):
        from backend.markets.pricing.futures_intraday import front_contracts, keep_from

        self.assertNotIn(
            15,
            [
                f.con_id
                for f, _, _ in front_contracts(LISTED["CL"], CL, keep_from(MON), MON)
            ],
        )

    def test_keep_from_covers_last_week_on_every_day(self):
        from backend.markets.pricing.futures_intraday import keep_from

        for day in range(16, 23):  # Mon 11-16 .. Sun 11-22
            now = datetime(2026, 11, day, 23, 0, tzinfo=timezone.utc)
            # Last week's first session opens Sunday 11-08 18:00 New York (23:00 UTC).
            self.assertLessEqual(
                keep_from(now), datetime(2026, 11, 8, 23, 0, tzinfo=timezone.utc), now
            )


class CollectionTests(Base):
    def test_first_run_stores_completed_bars_with_real_identities(self):
        summary, gateway = self.collect()
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(
            [r[0] for r in gateway.requests], [12, 21]
        )  # CLZ6, BZF7: one request each
        self.assertEqual(
            gateway.requests[0][2], "9 D"
        )  # back to keep_from (Sunday 2026-11-08 00:00 New York)
        rows = self.rows()
        self.assertEqual(
            len(rows), 4
        )  # 15:00 and 15:15 bars were still forming at 15:07
        self.assertEqual(
            (rows[0]["contract_id"], rows[0]["expiration_date"]),
            ("CLZ26", "2026-11-20"),
        )
        self.assertEqual(rows[-1]["bar_time"], "2026-11-16T14:45:00+00:00")
        self.assertEqual(self.rows("BZ")[0]["expiration_date"], "2026-11-30")
        state = json.loads((self.root / "state/futures_intraday.json").read_text())
        self.assertEqual(state["data_through"], "2026-11-16T15:00:00+00:00")
        self.assertEqual(state["last_ok_at"], state["last_at"])

    def test_next_run_is_incremental_and_revises_changed_bars(self):
        self.collect()
        later = MON + timedelta(minutes=15)

        def answer(con_id, end, duration):
            out = bars("2026-11-16T14:00:00+00:00", 7)
            out[3]["close"] = 99.0  # IBKR corrected the 14:45 bar
            return out, []

        summary, gateway = self.collect(now=later, gateway=Gateway(answer))
        self.assertEqual([r[2] for r in gateway.requests], ["1 D", "1 D"])
        self.assertEqual(
            (summary["bars_inserted"], summary["bars_revised"]), (2, 2)
        )  # 15:00 per product (15:15 forming)

    def test_expired_front_is_requested_up_to_its_last_trade_then_never_again(self):
        now = datetime(2026, 11, 23, 15, 7, tzinfo=timezone.utc)

        def answer(con_id, end, duration):
            if con_id == 12:
                return bars("2026-11-20T18:30:00+00:00", 4), []  # through 19:15-19:30
            return bars("2026-11-23T14:00:00+00:00", 2), []

        summary, gateway = self.collect(now=now, gateway=Gateway(answer))
        cl = [r for r in gateway.requests if r[0] in (12, 13)]
        self.assertEqual(
            cl[0][:2], (12, "20261120-19:30:00")
        )  # ends at CLZ6's last trade moment
        self.assertEqual(cl[1][:2], (13, ""))
        _, gateway = self.collect(
            now=now + timedelta(minutes=15), gateway=Gateway(answer)
        )
        self.assertNotIn(12, [r[0] for r in gateway.requests])

    def test_bars_after_the_last_trade_moment_are_dropped(self):
        from backend.markets.pricing.futures_intraday import completed

        until = datetime(
            2026, 10, 20, 18, 30, tzinfo=timezone.utc
        )  # CLX6: 14:30 New York
        got = completed(
            bars("2026-10-20T18:00:00+00:00", 6),
            datetime(2026, 10, 21, tzinfo=timezone.utc),
            datetime(2026, 10, 1, tzinfo=timezone.utc),
            until,
        )
        self.assertEqual(
            [b["start"] for b in got],
            ["2026-10-20T18:00:00+00:00", "2026-10-20T18:15:00+00:00"],
        )

    def test_bars_older_than_the_window_are_kept_as_history(self):
        db = OneShot(self.store, "ibkr")
        with db:
            for t in ("2026-10-30T15:00:00+00:00", "2026-11-08T23:00:00+00:00"):
                db.execute(
                    "INSERT INTO futures_intraday_bars(con_id, bar_time, bar_size, what_to_show, product, local_symbol, "
                    "contract_id, delivery_month, expiration_date, close, fetched_at) VALUES "
                    "(12, ?, '15 mins', 'TRADES', 'CL', 'CLZ6', 'CLZ26', '2026-12', '2026-11-20', 60, 'x')",
                    (t,),
                )
        summary, _ = self.collect()
        self.assertEqual(summary["status"], "ok")
        self.assertNotIn("pruned", summary)
        kept = [r["bar_time"] for r in self.rows()]
        self.assertIn(
            "2026-10-30T15:00:00+00:00", kept
        )  # before keep_from: history, never deleted
        self.assertIn("2026-11-08T23:00:00+00:00", kept)

    def test_pacing_violation_stops_the_run_and_keeps_old_bars(self):
        self.collect()
        before = len(self.rows())
        answer = lambda *a: (
            [],
            [
                dict(
                    code=162,
                    message="Historical Market Data Service error message:pacing violation",
                )
            ],
        )  # noqa: E731
        summary, gateway = self.collect(
            now=MON + timedelta(minutes=20), gateway=Gateway(answer)
        )
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(len(gateway.requests), 1)
        self.assertEqual(len(self.rows()), before)
        state = json.loads((self.root / "state/futures_intraday.json").read_text())
        self.assertEqual(state["status"], "partial")
        self.assertNotEqual(state["last_ok_at"], state["last_at"])

    def test_not_entitled_product_does_not_block_the_other(self):
        answer = lambda con_id, *a: (
            ([], [dict(code=354, message="Requested market data is not subscribed")])  # noqa: E731
            if con_id == 21
            else (bars("2026-11-16T14:00:00+00:00", 2), [])
        )
        summary, _ = self.collect(gateway=Gateway(answer))
        self.assertEqual(summary["products"]["BZ"]["status"], "not_entitled")
        self.assertEqual(summary["products"]["CL"]["status"], "ok")
        self.assertEqual(summary["status"], "partial")


class DueTests(Base):
    def test_due_rules(self):
        summary, _ = self.collect(if_due=True)
        self.assertEqual(summary["status"], "ok")
        summary, gateway = self.collect(now=MON + timedelta(minutes=5), if_due=True)
        self.assertEqual(summary["status"], "not_due")
        self.assertEqual(gateway.requests, [])
        summary, _ = self.collect(now=MON + timedelta(minutes=15), if_due=True)
        self.assertEqual(summary["status"], "ok")

    def test_weekend_fetches_the_close_once_then_waits_for_the_open(self):
        fri = datetime(
            2026, 11, 20, 21, 50, tzinfo=timezone.utc
        )  # 16:50 New York, open
        self.collect(now=fri, if_due=True)
        after_close = datetime(2026, 11, 20, 22, 10, tzinfo=timezone.utc)
        self.assertEqual(
            self.collect(now=after_close, if_due=True)[0]["status"], "ok"
        )  # final bars once
        sat = datetime(2026, 11, 21, 15, 0, tzinfo=timezone.utc)
        summary, gateway = self.collect(now=sat, if_due=True)
        self.assertEqual((summary["status"], gateway.requests), ("not_due", []))
        sunday_open = datetime(2026, 11, 22, 23, 20, tzinfo=timezone.utc)
        self.assertEqual(self.collect(now=sunday_open, if_due=True)[0]["status"], "ok")

    def test_yields_to_the_options_lane_without_contacting_ibkr(self):
        summary, gateway = self.collect(
            if_due=True, yield_to=lambda: "options lane running (snapshot)"
        )
        self.assertEqual(summary["status"], "not_due")
        self.assertIn("options lane", summary["reason"])
        self.assertEqual(gateway.requests, [])
        self.assertEqual(self.collect(if_due=True)[0]["status"], "ok")  # next tick runs


class SchemaTests(unittest.TestCase):
    def test_intraday_tables_live_in_ibkr_duckdb_and_reopen_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            initial = OptionsStore(Path(tmp) / "o.sqlite3")
            with initial.read("ibkr") as db:
                before = [
                    tuple(row)
                    for row in db.execute(
                        "SELECT * FROM _schema_migrations ORDER BY component, version"
                    )
                ]
            initial.close()
            store = OptionsStore(Path(tmp) / "o.sqlite3")
            with store.read("ibkr") as db:
                tables = {
                    r[0]
                    for r in db.execute(
                        "SELECT table_name FROM information_schema.tables"
                    )
                }
                after = [
                    tuple(row)
                    for row in db.execute(
                        "SELECT * FROM _schema_migrations ORDER BY component, version"
                    )
                ]
            with store.read() as db:
                options_tables = {
                    r[0]
                    for r in db.execute(
                        "SELECT table_name FROM information_schema.tables"
                    )
                }
            self.assertTrue(
                {"futures_intraday_runs", "futures_intraday_bars"} <= tables
            )
            self.assertFalse(
                {"futures_intraday_runs", "futures_intraday_bars"} & options_tables
            )
            self.assertEqual(before, after)
            self.assertEqual(
                [(r[0], r[1], r[2], r[3]) for r in after],
                [
                    (s.component, s.version, s.name, s.checksum)
                    for s in migrations.steps_for("ibkr", "duckdb")
                ],
            )
            store.close()


if __name__ == "__main__":
    unittest.main()
