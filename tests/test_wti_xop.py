"""WTI futures vs XOP ETF: period-return calculations (pricing/wti_xop.py) and the XOP collector
(pricing/equity_history.py)."""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from backend.markets.options.models import GatewayError
from backend.markets.pricing import equity_history as eh
from backend.markets.pricing import wti_xop as wx


def weekdays(start, end, skip=()):
    out, d = [], date.fromisoformat(start)
    while d <= date.fromisoformat(end):
        if d.weekday() < 5 and d.isoformat() not in skip:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def level_series(levels):
    days, returns = wx.returns_from_levels(levels)
    return dict(days=days, returns=returns)


# Synthetic daily closes over two Friday sessions.
WTI_WEEK = [
    ("2026-10-30", 100.0),
    ("2026-11-02", 98.3),
    ("2026-11-03", 96.7),
    ("2026-11-04", 91.2),
    ("2026-11-05", 89.9),
    ("2026-11-06", 88.0),
]
XOP_WEEK = [
    ("2026-10-30", 200.0),
    ("2026-11-02", 190.2),
    ("2026-11-03", 188.4),
    ("2026-11-04", 181.3),
    ("2026-11-05", 176.5),
    ("2026-11-06", 170.0),
]


class PeriodMathTests(unittest.TestCase):
    def test_anchor_days_and_calendar_months_clamp_to_month_end(self):
        self.assertEqual(wx.anchor("2026-11-06", "days", 7), "2026-10-30")
        self.assertEqual(wx.anchor("2026-03-31", "months", 1), "2026-02-28")
        self.assertEqual(wx.anchor("2028-03-31", "months", 1), "2028-02-29")
        self.assertEqual(wx.anchor("2026-01-15", "months", 3), "2025-10-15")
        self.assertEqual(wx.anchor("2026-11-09", "months", 12), "2025-11-09")

    def test_window_chains_returns_from_the_last_session_on_or_before_the_anchor(self):
        s = level_series(
            [("2026-01-02", 100.0), ("2026-01-05", 110.0), ("2026-01-06", 99.0)]
        )
        w = wx.window(
            s["days"], s["returns"], "2026-01-04", "2026-01-06"
        )  # Sunday anchor -> Friday start
        self.assertEqual(
            (w["start"], w["end"], w["sessions"]), ("2026-01-02", "2026-01-06", 2)
        )
        self.assertAlmostEqual(w["value"], -0.01)
        self.assertEqual(
            [d for d, _ in w["points"]], ["2026-01-02", "2026-01-05", "2026-01-06"]
        )
        self.assertAlmostEqual(w["points"][1][1], 0.10)

    def test_a_missing_return_inside_the_window_makes_it_unavailable_not_filled(self):
        days = ["2026-01-02", "2026-01-05", "2026-01-06"]
        w = wx.window(days, [None, 0.01, None], "2026-01-02", "2026-01-06")
        self.assertNotIn("value", w)
        self.assertIn("2026-01-06", w["reason"])

    def test_history_shorter_than_the_period_is_unavailable_beyond_a_small_lag(self):
        s = level_series([("2026-01-05", 100.0), ("2026-01-06", 101.0)])
        self.assertIn(
            "history starts",
            wx.window(s["days"], s["returns"], "2025-12-01", "2026-01-06")["reason"],
        )
        w = wx.window(
            s["days"], s["returns"], "2026-01-02", "2026-01-06"
        )  # 3 days before the first session: allowed
        self.assertAlmostEqual(w["value"], 0.01)

    def test_one_week_of_closes_gives_the_chained_returns(self):
        r = wx.compare(
            level_series(WTI_WEEK), level_series(XOP_WEEK), periods=(("1W", "days", 7),)
        )
        p = r["periods"][0]
        self.assertEqual(
            (r["end"], p["anchor"], p["wti"]["start"], p["xop"]["start"]),
            ("2026-11-06", "2026-10-30", "2026-10-30", "2026-10-30"),
        )
        self.assertEqual(round(p["wti"]["return_pct"], 1), -12.0)
        self.assertEqual(round(p["xop"]["return_pct"], 1), -15.0)
        self.assertAlmostEqual(
            p["relative_pp"], (170.0 / 200.0 - 88.0 / 100.0) * 100, places=3
        )
        self.assertEqual(p["reading"], "Both fell; XOP underperformed WTI by 3.0 pp.")
        self.assertEqual(p["points"][0], dict(date="2026-10-30", wti=0.0, xop=0.0))

    def test_common_end_is_the_earlier_latest_session(self):
        xop = level_series(XOP_WEEK + [("2026-11-09", 172.4)])
        r = wx.compare(level_series(WTI_WEEK), xop, periods=(("1W", "days", 7),))
        self.assertEqual(r["end"], "2026-11-06")
        self.assertEqual(r["periods"][0]["xop"]["end"], "2026-11-06")

    def test_calendars_differ_each_series_uses_its_own_sessions_and_nothing_is_filled(
        self,
    ):
        # Juneteenth 2026-06-19: NYSE closed, CME session present.
        cl_days = weekdays("2026-06-10", "2026-06-26")
        xop_days = weekdays("2026-06-10", "2026-06-26", skip=("2026-06-19",))
        wti = level_series([(d, 100 + i) for i, d in enumerate(cl_days)])
        xop = level_series([(d, 50 + i) for i, d in enumerate(xop_days)])
        p = wx.compare(wti, xop, end="2026-06-26", periods=(("1W", "days", 7),))[
            "periods"
        ][0]
        self.assertEqual(
            (p["anchor"], p["wti"]["start"], p["xop"]["start"]),
            ("2026-06-19", "2026-06-19", "2026-06-18"),
        )
        row = next(r for r in p["points"] if r["date"] == "2026-06-19")
        self.assertIsNone(row["xop"])
        self.assertEqual(row["wti"], 0.0)

    def test_readings_are_descriptive_and_never_a_recommendation(self):
        cases = [
            (-0.128, -0.147),
            (0.05, 0.08),
            (-0.02, 0.01),
            (0.02, -0.01),
            (0.0, 0.0),
            (0.1, 0.1003),
        ]
        texts = [wx.describe(a, b) for a, b in cases]
        self.assertEqual(texts[0], "Both fell; XOP underperformed WTI by 1.9 pp.")
        self.assertEqual(texts[1], "Both rose; XOP outperformed WTI by 3.0 pp.")
        self.assertEqual(
            texts[2], "WTI fell while XOP did not; XOP outperformed WTI by 3.0 pp."
        )
        self.assertEqual(texts[5], "Both rose; XOP moved in line with WTI.")
        for text in texts:
            for word in (
                "buy",
                "sell",
                "cheap",
                "undervalued",
                "opportunity",
                "signal",
            ):
                self.assertNotIn(word, text.lower())


class RollAdjustedWtiTests(unittest.TestCase):
    """CL through the CLX26 expiry (last trade 2026-10-20) with the research roll rule: hold CLX26 until 5 sessions before
    its last trade day, then CLZ26. Flat contracts in backwardation: the held-contract return is zero, while the CL1
    level falls by the M1/M2 gap when CLX26 expires."""

    def setUp(self):
        from backend.markets.pricing.clprices_ibkr import (
            IbkrContinuousCL,
            sessions,
        )

        days = sessions("2026-10-01", "2026-11-06")
        closes = {
            "2026-11": {d: 100.0 for d in days if d <= "2026-10-20"},
            "2026-12": {d: 95.0 for d in days},
            "2027-01": {d: 94.0 for d in days},
            "2027-02": {d: 93.0 for d in days},
        }
        contracts = {
            "2026-11": ("CLX6", "2026-10-20"),
            "2026-12": ("CLZ6", "2026-11-20"),
            "2027-01": ("CLF7", "2026-12-21"),
            "2027-02": ("CLG7", "2027-01-20"),
        }
        cl = IbkrContinuousCL(closes, days, contracts)
        self.wti = dict(
            days=cl.days,
            returns=cl.returns,
            contract=cl.contract,
            prices=cl.prices,
            rank1=dict(cl.ranks[1]),
        )

    def test_roll_adds_no_return_but_the_unadjusted_cl1_change_shows_the_gap(self):
        xop = level_series([(d, 100.0) for d in self.wti["days"]])
        p = wx.compare(self.wti, xop, end="2026-10-30", periods=(("1M", "months", 1),))[
            "periods"
        ][0]
        w = p["wti"]
        self.assertEqual(
            w["start"], "2026-10-01"
        )  # first stored session, 1 day after the 09-30 anchor (within the lag)
        self.assertAlmostEqual(w["return_pct"], 0.0)
        self.assertEqual((w["contract_start"], w["contract_end"]), ("CLX26", "CLZ26"))
        self.assertEqual(len(w["rolls"]), 1)
        self.assertEqual(
            (w["rolls"][0]["from"], w["rolls"][0]["to"]), ("CLX26", "CLZ26")
        )
        self.assertLess(
            w["rolls"][0]["date"], "2026-10-20"
        )  # rolled before expiry, not on it
        self.assertAlmostEqual(w["unadjusted_return_pct"], -5.0)
        self.assertAlmostEqual(p["relative_pp"], 0.0)


# Collector ----------------------------------------------------------------------------------------------------------
NOW = datetime(
    2026, 11, 10, 22, 0, tzinfo=timezone.utc
)  # Tue 17:00 New York: the 11-10 close is final
SOURCE = {
    "equity_history": {
        "client_id": 68,
        "symbols": {"XOP": {"primary_exchange": "ARCA", "name": "XOP ETF"}},
    }
}


def bar(day, close):
    return dict(
        start=day,
        open=close,
        high=close,
        low=close,
        close=close,
        volume=1000.0,
        wap=None,
        trades=None,
    )


class FakeGateway:
    account_mode = "live"

    def __init__(self, bars=None, errors=None, stock_error=None):
        self.bars, self.errors, self.stock_error = bars or [], errors or [], stock_error
        self.requests, self.closed = [], False

    def connect(self):
        pass

    def close(self):
        self.closed = True

    def stock(self, spec):
        if self.stock_error:
            raise GatewayError(self.stock_error)
        return dict(
            con_id=413951498,
            symbol=spec["symbol"],
            primary_exchange="ARCA",
            currency="USD",
            long_name="SPDR",
            stock_type="ETF",
            time_zone="US/Eastern",
        )

    def historical_bars(
        self, con_id, end, duration, bar_size, what, timeout=90, use_rth=False
    ):
        self.requests.append((con_id, end, duration, bar_size, what, use_rth))
        return self.bars, self.errors


class Pacer:
    def __init__(self):
        self.waits = self.violations = 0

    def wait(self):
        self.waits += 1

    def violation(self):
        self.violations += 1


class EquityHistoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def collect(self, gateway, now=NOW, **kw):
        return eh.collect(
            gateway, SOURCE, self.root, clock=lambda: now, pacer=Pacer(), **kw
        )

    def snapshot(self):
        return json.loads(
            (self.root / "data/clean/pricing/equities/ibkr/XOP.json").read_text()
        )

    def test_requests_adjusted_rth_history_with_an_open_end_and_stores_a_snapshot(self):
        gateway = FakeGateway(
            [
                bar("2026-11-06", 170.0),
                bar("2026-11-09", 172.4),
                bar("2026-11-10", 174.6),
            ]
        )
        summary = self.collect(gateway)
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(
            gateway.requests, [(413951498, "", "2 Y", "1 day", "ADJUSTED_LAST", True)]
        )
        snap = self.snapshot()
        self.assertEqual(
            (snap["first_session"], snap["last_session"], snap["sessions"]),
            ("2026-11-06", "2026-11-10", 3),
        )
        self.assertEqual(
            (snap["what_to_show"], snap["use_rth"], snap["con_id"]),
            ("ADJUSTED_LAST", True, 413951498),
        )
        state = json.loads((self.root / eh.STATE).read_text())
        self.assertEqual(
            (state["last_session"], state["expected_session"]),
            ("2026-11-10", "2026-11-10"),
        )
        self.assertTrue(gateway.closed)

    def test_todays_bar_is_dropped_until_after_the_close(self):
        bars = [bar("2026-11-09", 172.4), bar("2026-11-10", 175.0)]
        midday = datetime(2026, 11, 10, 17, 0, tzinfo=timezone.utc)  # 12:00 New York
        self.collect(FakeGateway(bars), now=midday)
        self.assertEqual(self.snapshot()["last_session"], "2026-11-09")
        self.collect(FakeGateway(bars), now=NOW)
        self.assertEqual(self.snapshot()["last_session"], "2026-11-10")

    def test_adjusted_revisions_are_counted_after_a_distribution(self):
        self.collect(
            FakeGateway([bar("2026-09-18", 190.61), bar("2026-09-21", 184.75)])
        )
        self.collect(
            FakeGateway([bar("2026-09-18", 189.85), bar("2026-09-21", 184.75)]),
            now=NOW + timedelta(days=1),
        )
        self.assertEqual(self.snapshot()["adjusted_revisions"], 1)

    def test_a_failed_or_older_answer_keeps_the_stored_snapshot(self):
        self.collect(FakeGateway([bar("2026-11-09", 172.4), bar("2026-11-10", 174.6)]))
        later = NOW + timedelta(days=1)
        summary = self.collect(
            FakeGateway([], [dict(code=162, message="HMDS query returned no data")]),
            now=later,
        )
        self.assertEqual(summary["status"], "failed")
        summary = self.collect(
            FakeGateway([bar("2026-11-06", 170.0)]), now=later + timedelta(hours=1)
        )
        self.assertEqual(summary["status"], "failed")
        self.assertIn("stored snapshot kept", summary["symbols"]["XOP"]["error"])
        self.assertEqual(self.snapshot()["last_session"], "2026-11-10")

    def test_not_entitled_and_lookup_failures_are_reported(self):
        summary = self.collect(
            FakeGateway(
                [], [dict(code=354, message="Requested market data is not subscribed")]
            )
        )
        self.assertEqual(
            (summary["status"], summary["error_kind"]), ("not_entitled", "entitlement")
        )
        summary = self.collect(
            FakeGateway(stock_error="XOP: expected one stock contract, IBKR listed 0"),
            now=NOW + timedelta(hours=1),
        )
        self.assertEqual(summary["status"], "failed")

    def test_due_after_each_weekday_close_and_after_failures(self):
        self.collect(FakeGateway([bar("2026-11-10", 174.6)]))
        self.assertEqual(
            self.collect(FakeGateway(), now=NOW + timedelta(minutes=10), if_due=True)[
                "status"
            ],
            "not_due",
        )
        # Wednesday 12:00 New York: the next close has not happened.
        self.assertEqual(
            self.collect(
                FakeGateway(),
                now=datetime(2026, 11, 11, 17, 0, tzinfo=timezone.utc),
                if_due=True,
            )["status"],
            "not_due",
        )
        # Wednesday 16:45 New York: the 11-11 close is final.
        gateway = FakeGateway([bar("2026-11-10", 174.6), bar("2026-11-11", 176.0)])
        self.assertEqual(
            self.collect(
                gateway,
                now=datetime(2026, 11, 11, 21, 45, tzinfo=timezone.utc),
                if_due=True,
            )["status"],
            "ok",
        )
        # Weekend: Friday's close was collected, nothing is due until Monday's close.
        state = json.loads((self.root / eh.STATE).read_text())
        state.update(
            started_at="2026-11-13T21:40:00+00:00",
            last_ok_started_at="2026-11-13T21:40:00+00:00",
            status="ok",
        )
        (self.root / eh.STATE).write_text(json.dumps(state))
        self.assertEqual(
            self.collect(
                FakeGateway(),
                now=datetime(2026, 11, 15, 12, 0, tzinfo=timezone.utc),
                if_due=True,
            )["status"],
            "not_due",
        )

    def test_a_failed_run_is_retried_after_the_retry_spacing(self):
        self.collect(
            FakeGateway([], [dict(code=162, message="HMDS query returned no data")])
        )
        self.assertEqual(
            self.collect(FakeGateway(), now=NOW + timedelta(minutes=10), if_due=True)[
                "status"
            ],
            "not_due",
        )
        gateway = FakeGateway([bar("2026-11-10", 174.6)])
        self.assertEqual(
            self.collect(gateway, now=NOW + timedelta(minutes=31), if_due=True)[
                "status"
            ],
            "ok",
        )

    def test_settings_refuse_extended_hours(self):
        with self.assertRaisesRegex(ValueError, "use_rth"):
            eh.EquitySettings.from_source(
                {"equity_history": {"client_id": 68, "use_rth": False}}
            )

    def test_settings_require_an_explicit_client_id(self):
        # No fallback to the options collector's id 61: a missing or invalid id is refused with a clear message.
        for bad in (
            {},
            {"client_id": None},
            {"client_id": 0},
            {"client_id": -1},
            {"client_id": "68"},
            {"client_id": True},
        ):
            with (
                self.subTest(bad=bad),
                self.assertRaisesRegex(
                    ValueError, "equity_history.client_id must be set"
                ),
            ):
                eh.EquitySettings.from_source(
                    {"equity_history": {"symbols": {"XOP": {}}, **bad}}
                )
        self.assertEqual(eh.EquitySettings.from_source(SOURCE).client_id, 68)

    def test_client_id_must_not_be_used_by_another_job(self):
        with self.assertRaisesRegex(ValueError, "already used by options \\(ibkr\\)"):
            eh.require_unique_client_id(61, {"options (ibkr)": 61, "futures": 63})
        eh.require_unique_client_id(
            68, {"options (ibkr)": 61, "futures": 63, "catalog": None}
        )

    def test_configured_client_id_is_unique_across_ibkr_jobs(self):
        import json
        import scripts.sync_options as sync_options
        from backend.markets.pricing.ibkr_futures import require_source

        root = Path(__file__).resolve().parents[1]
        source, _ = require_source(root)
        settings = eh.EquitySettings.from_source(source)
        peers = sync_options.equity_client_id_peers(
            json.loads((root / "config/options.json").read_text()), source, root
        )
        self.assertEqual(settings.client_id, 68)
        self.assertEqual(sorted(peers.values()), [61, 62, 63, 64, 65, 66, 67, 70])
        eh.require_unique_client_id(settings.client_id, peers)


class BuildTests(unittest.TestCase):
    def test_build_without_inputs_is_unavailable_with_a_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = wx.build(Path(tmp))
        self.assertFalse(data["available"])
        self.assertIn("WTI CL bars", data["reason"])
        self.assertEqual(data["xop"]["source"], "ibkr_equities")


if __name__ == "__main__":
    unittest.main()


def test_latest_signed_wti_session_is_reported_as_inapplicable():
    from backend.markets.pricing.wti_xop import compare

    days = ["2020-04-16", "2020-04-17", "2020-04-20"]
    wti = dict(days=days, returns=[None, 0.02, None], non_positive_days=[days[-1]])
    xop = dict(days=days, returns=[None, 0.01, 0.02])
    result = compare(wti, xop, periods=[("3d", "days", 3)])
    assert result["end"] == "2020-04-20"
    [period] = result["periods"]
    assert "strictly positive prices" in period["wti"]["reason"]
    assert period["relative_pp"] is None
