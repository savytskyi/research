"""Forward curve M+0..M+36 (pricing/forward_curve.py) and the curve-depth extension of the futures history job
(pricing/futures_history.py curve_months). IBKR is never contacted."""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from backend.markets.options.models import FutureContract
from backend.markets.options.duck import OneShot
from backend.markets.options.store import OptionsStore

SPEC = dict(
    symbol="CL",
    exchange="NYMEX",
    currency="USD",
    trading_class="CL",
    multiplier=1000,
    months=3,
)
# Fetched the day after each session unless a test says otherwise.
NEXT_DAY = object()


def future(con_id, month, last):
    codes = "FGHJKMNQUVXZ"
    local = f"CL{codes[int(month[4:]) - 1]}{month[3]}"
    return FutureContract(
        con_id=con_id,
        symbol="CL",
        local_symbol=local,
        exchange="NYMEX",
        currency="USD",
        contract_month=month,
        last_trade_date=last,
        multiplier=1000.0,
        trading_class="CL",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    )


# Out of order on purpose: ordering must come from the delivery month, not from conId or insertion.
CONTRACTS = [
    future(14, "202702", "20270120"),
    future(10, "202610", "20260922"),
    future(12, "202612", "20261120"),
    future(11, "202611", "20261020"),
    future(13, "202701", "20261218"),
    future(15, "202703", "20270222"),
]


class CurveFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")
        self.store.upsert_futures(CONTRACTS, "2026-09-01T00:00:00+00:00")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def bar(self, con_id, session, close, fetched=NEXT_DAY, revisions=0, volume=None):
        from backend.markets.pricing.futures_history import identity

        f = next(c for c in CONTRACTS if c.con_id == con_id)
        ident = identity(f, "CL")
        if fetched is NEXT_DAY:
            fetched = (
                date.fromisoformat(session) + timedelta(days=1)
            ).isoformat() + "T00:30:00+00:00"
        with OneShot(self.store, "ibkr"):
            OneShot(self.store, "ibkr").execute(
                "INSERT INTO futures_daily_bars(con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                "contract_id, delivery_month, expiration_date, close, first_fetched_at, fetched_at, revisions) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    con_id,
                    session,
                    "TRADES",
                    0,
                    "CL",
                    ident["local_symbol"],
                    ident["contract_id"],
                    ident["delivery_month"],
                    ident["expiration_date"],
                    close,
                    fetched,
                    fetched,
                    revisions,
                ),
            )
            if volume is not None:
                OneShot(self.store, "ibkr").execute(
                    "UPDATE futures_daily_bars SET volume = ? WHERE con_id = ? AND session_date = ?",
                    (volume, con_id, session),
                )

    def known(self):
        from backend.markets.pricing.futures_history import known_identities

        return known_identities(OneShot(self.store, "ibkr"), "CL", SPEC)

    def bars(self):
        from backend.markets.pricing.forward_curve import load_bars
        from backend.markets.pricing.futures_history import HistorySettings

        return load_bars(OneShot(self.store, "ibkr"), "CL", HistorySettings())

    def curve(self, session, depth=4, **kw):
        from backend.markets.pricing.forward_curve import session_curve

        return session_curve(self.known(), self.bars(), session, depth, **kw)


class OrderingAndExpiryTests(CurveFixture):
    def test_contracts_are_ordered_by_delivery_month(self):
        for con_id, price in ((11, 80.0), (12, 79.0), (13, 78.0), (14, 77.0)):
            self.bar(con_id, "2026-10-14", price)
        points = self.curve("2026-10-14")["points"]
        self.assertEqual(
            [p["contract_id"] for p in points], ["CLX26", "CLZ26", "CLF27", "CLG27"]
        )
        self.assertEqual([p["label"] for p in points], ["M+0", "M+1", "M+2", "M+3"])
        self.assertEqual([p["price"] for p in points], [80.0, 79.0, 78.0, 77.0])

    def test_front_is_m0_through_its_last_trade_day_then_rolls(self):
        for session in ("2026-10-20", "2026-10-21"):
            for con_id in (11, 12, 13, 14, 15):
                self.bar(con_id, session, 70.0 + con_id)
        on_expiry = self.curve("2026-10-20")
        self.assertEqual(
            on_expiry["points"][0]["contract_id"], "CLX26"
        )  # last trade day 2026-10-20
        self.assertEqual(on_expiry["points"][0]["days_to_expiry"], 0)
        after = self.curve("2026-10-21")
        self.assertEqual(after["points"][0]["contract_id"], "CLZ26")
        self.assertEqual(after["points"][0]["days_to_expiry"], 30)
        self.assertAlmostEqual(
            after["points"][0]["months_to_expiry"], 30 / (365.25 / 12), places=3
        )
        self.assertTrue(
            after["front_proven"]
        )  # CLX26 is known and expired before 10-21

    def test_unproven_front_is_flagged(self):
        self.bar(10, "2026-09-21", 70.0)  # CLV26 is the earliest known contract
        curve = self.curve("2026-09-21")
        self.assertFalse(curve["front_proven"])
        self.assertIn("M+0 unproven", curve["front_note"])

    def test_month_back_clamps_to_month_end(self):
        from backend.markets.pricing.forward_curve import month_back, target_for

        self.assertEqual(month_back(date(2026, 3, 31)), date(2026, 2, 28))
        self.assertEqual(month_back(date(2026, 1, 15)), date(2025, 12, 15))
        self.assertEqual(target_for("2026-11-11", "week"), "2026-11-04")
        self.assertEqual(target_for("2026-11-11", "month"), "2026-10-11")


class MissingMaturityTests(CurveFixture):
    def test_known_contract_without_bar_stays_a_null_point(self):
        self.bar(11, "2026-10-14", 80.0)
        self.bar(13, "2026-10-14", 78.0)  # CLZ26 has no bar on this session
        self.bar(12, "2026-10-13", 79.5)
        points = self.curve("2026-10-14")["points"]
        self.assertEqual(points[1]["contract_id"], "CLZ26")
        self.assertIsNone(
            points[1]["price"]
        )  # not filled from 10-13 or from neighbours
        self.assertIn("no bar for CLZ6 on 2026-10-14", points[1]["reason"])

    def test_missing_delivery_month_stops_the_curve(self):
        OneShot(self.store, "ibkr").execute(
            "DELETE FROM futures_contracts WHERE con_id = 13"
        )  # CLF27 never discovered
        for con_id in (11, 12, 14):
            self.bar(con_id, "2026-10-14", 80.0)
        curve = self.curve("2026-10-14")
        self.assertEqual(
            [p["contract_id"] for p in curve["points"]], ["CLX26", "CLZ26"]
        )
        self.assertIn("the curve stops at M+1", curve["end_reason"])

    def test_curve_ends_at_known_contracts_and_at_depth(self):
        for con_id in (11, 12, 13, 14, 15):
            self.bar(con_id, "2026-10-14", 80.0)
        shallow = self.curve("2026-10-14", depth=3)
        self.assertEqual(len(shallow["points"]), 3)
        self.assertEqual(
            shallow["end_reason"], "collection depth: 3 listed months (M+0..M+2)"
        )
        deep = self.curve("2026-10-14", depth=37)
        self.assertEqual(
            len(deep["points"]), 5
        )  # nothing beyond the known CLH27 is invented
        self.assertIn("only 5 listed months", deep["end_reason"])

    def test_history_start_and_pending_collection_reasons(self):
        self.bar(11, "2026-10-13", 80.0)
        self.bar(11, "2026-10-14", 80.5)
        self.bar(12, "2026-10-13", 79.0)  # CLZ26 not yet fetched for the newest session
        self.bar(13, "2026-10-15", 78.0)  # CLF27 history starts later
        curve = self.curve(
            "2026-10-14",
            newest="2026-10-14",
            first_bars={11: "2026-10-13", 12: "2026-10-13", 13: "2026-10-15"},
        )
        reasons = [p["reason"] for p in curve["points"]]
        self.assertIn("not collected yet", reasons[1])
        self.assertEqual(reasons[2], "stored IBKR history for CLF7 starts 2026-10-15")
        self.assertEqual(reasons[3], "no bars stored for CLG7 yet")


class SnapshotTests(CurveFixture):
    def test_captured_versus_backfilled(self):
        self.bar(11, "2026-10-16", 80.0)  # Friday, fetched Saturday
        self.bar(
            12, "2026-10-16", 79.0, fetched="2026-10-20T07:00:00+00:00"
        )  # Tuesday after Monday's session: captured
        self.bar(
            13, "2026-10-16", 78.0, fetched="2026-10-29T08:00:00+00:00"
        )  # 1 Y backfill weeks later
        curve = self.curve("2026-10-16", depth=3)
        self.assertEqual(
            [p["capture"] for p in curve["points"]],
            ["captured", "captured", "backfilled"],
        )
        self.assertEqual(
            (curve["kind"], curve["captured"], curve["backfilled"]), ("mixed", 2, 1)
        )
        self.assertEqual(curve["points"][2]["fetched_at"], "2026-10-29T08:00:00+00:00")

    def test_settlement_cross_check(self):
        self.bar(11, "2026-10-14", 80.0)
        self.bar(12, "2026-10-14", 79.0)
        settlements = {
            ("2026-10-14", "CLX26"): dict(
                price=80.0, quality="settlement", captured_at="2026-10-15T01:00:00Z"
            ),
            ("2026-10-14", "CLZ26"): dict(
                price=79.5, quality="derived_settlement", captured_at=None
            ),
        }
        curve = self.curve("2026-10-14", depth=2, settlements=settlements)
        self.assertEqual(curve["points"][0]["settlement"], 80.0)
        self.assertEqual(curve["points"][1]["settlement_quality"], "derived_settlement")
        self.assertEqual(curve["settlement_check"], dict(compared=2, matched=1))
        self.assertEqual(
            curve["points"][1]["price"], 79.0
        )  # the bar is plotted; the settlement is never swapped in

    def build(self, depth=4):
        from backend.markets.pricing.forward_curve import build_product
        from backend.markets.pricing.futures_history import HistorySettings

        return build_product(
            OneShot(self.store, "ibkr"), "CL", SPEC, HistorySettings(), depth, {}
        )

    def test_comparisons_use_their_own_sessions_and_never_substitute(self):
        # Latest Wed 11-11; 1W target Wed 11-04 has no bars; Mon 11-02 is within 4 days. 1M target 10-11 (Sunday):
        # nothing stored between 10-07 and 10-11, so 1M is unavailable rather than borrowed from another date.
        for con_id, price in ((12, 60.0), (13, 59.0), (14, 58.0)):
            self.bar(con_id, "2026-11-11", price)
            self.bar(con_id, "2026-11-02", price + 5)
            self.bar(con_id, "2026-10-06", price + 9)
        self.bar(11, "2026-10-06", 70.0)
        product = self.build()
        curves = {c["key"]: c for c in product["curves"]}
        self.assertEqual(curves["latest"]["session"], "2026-11-11")
        self.assertEqual(
            (curves["week"]["target"], curves["week"]["session"]),
            ("2026-11-04", "2026-11-02"),
        )
        self.assertEqual(
            [p["price"] for p in curves["week"]["points"][:3]], [65.0, 64.0, 63.0]
        )
        self.assertFalse(curves["month"]["available"])
        self.assertEqual(curves["month"]["points"], [])
        self.assertIn("nothing is substituted", curves["month"]["reason"])
        self.assertNotIn("month", product["changes"])

    def test_roll_between_comparison_sessions(self):
        for con_id, price in ((11, 70.0), (12, 69.0), (13, 68.0), (14, 67.0)):
            self.bar(con_id, "2026-10-14", price)
        for con_id, price in ((12, 72.0), (13, 70.5), (14, 69.5), (15, 69.0)):
            self.bar(con_id, "2026-10-21", price)
        product = self.build()
        self.assertEqual(
            product["rolls"]["week"],
            dict(rolled=True, from_contract="CLX26", to_contract="CLZ26"),
        )
        rows = {r["contract_id"]: r for r in product["changes"]["week"]["rows"]}
        # Same contract, not same tenor: CLZ26 was M+1 a week ago and is M+0 now.
        self.assertEqual(
            (
                rows["CLZ26"]["tenor"],
                rows["CLZ26"]["baseline_tenor"],
                rows["CLZ26"]["change"],
            ),
            (0, 1, 3.0),
        )
        self.assertIsNone(rows["CLH27"]["change"])  # no bar for CLH27 a week ago
        latest = next(c for c in product["curves"] if c["key"] == "latest")
        spreads = {s["id"]: s["value"] for s in latest["metrics"]["spreads"]}
        self.assertEqual(spreads["m0_m1"], 1.5)
        self.assertEqual(spreads["m0_m3"], 3.0)
        self.assertIsNone(spreads["m0_m6"])
        self.assertEqual(latest["metrics"]["shape"], "backwardation")

    def test_shape_metrics(self):
        from backend.markets.pricing.forward_curve import metrics

        pts = [
            dict(tenor=i, contract_id=f"C{i}", price=p)
            for i, p in enumerate([70.0, 71.0, 71.5, 71.0, 70.0])
        ]
        m = metrics(pts)
        self.assertEqual(m["shape"], "mixed")
        self.assertEqual(m["front_regime"], "contango")
        self.assertEqual(m["pairs"], dict(backwardation=2, contango=2, flat=0, total=4))
        self.assertEqual(
            m["flip"], dict(tenor=2, near="C2", far="C3", to="backwardation")
        )
        self.assertEqual(
            m["front_to_back"], dict(far="C4", tenor=4, value=0.0, per_month=0.0)
        )

    def test_build_publishes_from_a_read_only_database(self):
        from backend.markets.pricing.forward_curve import build

        for con_id, price in ((12, 60.0), (13, 59.0), (14, 58.0)):
            self.bar(con_id, "2026-11-11", price)
        source = dict(
            id="ibkr", products=dict(CL=SPEC), history=dict(curve_months=dict(CL=37))
        )
        path = self.root / "o.sqlite3"
        with (
            patch("backend.markets.options.store.default_path", return_value=path),
            patch(
                "backend.markets.pricing.ibkr_futures.ibkr_source",
                return_value=(source, True),
            ),
        ):
            payload = build(self.root, now=datetime(2026, 11, 12, tzinfo=timezone.utc))
        cl = payload["products"]["CL"]
        self.assertEqual(
            (cl["depth"], cl["max_tenor"], cl["latest_session"]), (37, 36, "2026-11-11")
        )
        json.dumps(payload, allow_nan=False)
        with (
            patch(
                "backend.markets.options.store.default_path",
                return_value=self.root / "missing.sqlite3",
            ),
            patch(
                "backend.markets.pricing.ibkr_futures.ibkr_source",
                return_value=(source, True),
            ),
        ):
            self.assertEqual(
                build(self.root)["reason"], "No IBKR futures source or options database"
            )
        self.assertFalse((self.root / "missing.sqlite3").exists())


# Futures Curve Change ---------------------------------------------------------------------------------------
class CurveChangeTests(CurveFixture):
    def build(self, depth=4):
        from backend.markets.pricing.forward_curve import build_product
        from backend.markets.pricing.futures_history import HistorySettings

        return build_product(
            OneShot(self.store, "ibkr"), "CL", SPEC, HistorySettings(), depth, {}
        )

    def test_one_day_is_exactly_the_previous_cme_session(self):
        # Latest Mon 2026-10-19: the previous CME session is Fri 10-16. A bar on Thu 10-15 is never used for 1D.
        for con_id, price in ((11, 70.0), (12, 69.0)):
            self.bar(con_id, "2026-10-19", price)
            self.bar(con_id, "2026-10-15", price - 3)
        product = self.build(depth=2)
        day = next(c for c in product["curves"] if c["key"] == "day")
        self.assertEqual(day["target"], "2026-10-16")
        self.assertFalse(day["available"])
        self.assertIn("previous CME session 2026-10-16", day["reason"])
        self.assertNotIn("day", product["changes"])
        for con_id, price in ((11, 71.0), (12, 69.5)):
            self.bar(con_id, "2026-10-16", price)
        product = self.build(depth=2)
        rows = product["changes"]["day"]["rows"]
        self.assertEqual(product["changes"]["day"]["session"], "2026-10-16")
        self.assertEqual(
            [(r["contract_id"], r["latest"], r["baseline"], r["change"]) for r in rows],
            [("CLX26", 70.0, 71.0, -1.0), ("CLZ26", 69.0, 69.5, -0.5)],
        )
        self.assertAlmostEqual(rows[0]["pct_change"], -1 / 71 * 100, places=3)

    def test_same_contract_across_a_roll_and_expired_contracts_are_listed(self):
        for con_id, price in ((11, 70.0), (12, 69.0), (13, 68.0), (14, 67.0)):
            self.bar(con_id, "2026-10-14", price)
        for con_id, price in ((12, 72.0), (13, 70.5), (14, 69.5), (15, 69.0)):
            self.bar(con_id, "2026-10-21", price)
        change = self.build()["changes"]["week"]
        rows = change["rows"]
        # M+0 now is CLZ26 compared with CLZ26's own close a week ago (when it was M+1), not with expired CLX26.
        self.assertEqual(
            (
                rows[0]["contract_id"],
                rows[0]["baseline"],
                rows[0]["baseline_tenor"],
                rows[0]["change"],
            ),
            ("CLZ26", 69.0, 1, 3.0),
        )
        self.assertEqual([r["tenor"] for r in rows], [0, 1, 2, 3])
        self.assertEqual(
            change["expired"],
            [
                dict(
                    contract_id="CLX26",
                    local_symbol="CLX6",
                    expiration_date="2026-10-20",
                    baseline=70.0,
                    baseline_tenor=0,
                )
            ],
        )
        self.assertEqual(
            (rows[3]["contract_id"], rows[3]["status"], rows[3]["change"]),
            ("CLH27", "history_starts_later", None),
        )
        self.assertIn("starts 2026-10-21, after 2026-10-14", rows[3]["reason"])
        self.assertEqual((change["compared"], change["listed"]), (3, 4))

    def test_baseline_bar_is_read_beyond_the_baseline_curves_depth(self):
        # Depth 2: a week ago the curve was CLX26, CLZ26; CLF27 (M+2 then) still has its own stored bar that session.
        for con_id, price in ((11, 70.0), (12, 69.0), (13, 68.0)):
            self.bar(con_id, "2026-10-14", price)
        for con_id, price in ((12, 72.0), (13, 70.5)):
            self.bar(con_id, "2026-10-21", price)
        product = self.build(depth=2)
        week = next(c for c in product["curves"] if c["key"] == "week")
        self.assertEqual([p["contract_id"] for p in week["points"]], ["CLX26", "CLZ26"])
        rows = product["changes"]["week"]["rows"]
        self.assertEqual(
            (
                rows[1]["contract_id"],
                rows[1]["baseline"],
                rows[1]["baseline_tenor"],
                rows[1]["change"],
            ),
            ("CLF27", 68.0, 2, 2.5),
        )

    def test_missing_bars_on_either_side_have_no_change_and_a_status(self):
        for con_id, price in ((11, 70.0), (12, 69.0), (13, 68.0)):
            self.bar(con_id, "2026-10-07", price)
        self.bar(
            11, "2026-10-06", 71.0
        )  # CLZ26/CLF27 stored before, so 10-14 gaps are not "history starts later"
        self.bar(12, "2026-10-06", 70.0)
        self.bar(13, "2026-10-06", 69.0)
        self.bar(11, "2026-10-14", 72.0)
        self.bar(13, "2026-10-14", 70.0)  # CLZ26 has no latest bar
        self.bar(
            14, "2026-10-14", 69.0
        )  # CLG27: no bar on 10-07 and history starts later
        rows = {r["contract_id"]: r for r in self.build()["changes"]["week"]["rows"]}
        self.assertEqual(rows["CLX26"]["status"], "ok")
        self.assertEqual(
            (rows["CLZ26"]["status"], rows["CLZ26"]["change"], rows["CLZ26"]["latest"]),
            ("no_latest_bar", None, None),
        )
        self.assertEqual(
            rows["CLZ26"]["baseline"], 69.0
        )  # the historical side is still shown
        self.assertEqual(rows["CLG27"]["status"], "history_starts_later")
        OneShot(self.store, "ibkr").execute(
            "DELETE FROM futures_daily_bars WHERE con_id = 13 AND session_date = '2026-10-07'"
        )
        rows = {r["contract_id"]: r for r in self.build()["changes"]["week"]["rows"]}
        self.assertEqual(
            (rows["CLF27"]["status"], rows["CLF27"]["reason"]),
            ("no_baseline_bar", "CLF27 has no bar on 2026-10-07"),
        )

    def test_observation_timestamps_and_capture_on_both_sides(self):
        self.bar(
            11, "2026-10-07", 70.0, fetched="2026-10-29T08:00:00+00:00"
        )  # backfilled weeks later
        self.bar(11, "2026-10-14", 72.0)
        row = self.build(depth=1)["changes"]["week"]["rows"][0]
        self.assertEqual(
            (row["latest_session"], row["latest_fetched_at"], row["latest_capture"]),
            ("2026-10-14", "2026-10-15T00:30:00+00:00", "captured"),
        )
        self.assertEqual(
            (
                row["baseline_session"],
                row["baseline_fetched_at"],
                row["baseline_capture"],
            ),
            ("2026-10-07", "2026-10-29T08:00:00+00:00", "backfilled"),
        )

    def test_change_rows_carry_volume_and_settlement_of_both_sides(self):
        # A zero-volume close is kept as a price on both the curve and the change; only its volume says no trade.
        self.bar(11, "2026-10-07", 70.0, volume=1200)
        self.bar(12, "2026-10-07", 69.0, volume=0)
        self.bar(11, "2026-10-14", 72.0, volume=0)
        self.bar(12, "2026-10-14", 69.5, volume=35)
        product = build_product_with(
            self,
            {
                ("2026-10-07", "CLX26"): dict(
                    price=70.0, quality="settlement", captured_at=None
                )
            },
        )
        latest = next(c for c in product["curves"] if c["key"] == "latest")
        self.assertEqual(
            [(p["price"], p["volume"]) for p in latest["points"]],
            [(72.0, 0), (69.5, 35)],
        )
        rows = product["changes"]["week"]["rows"]
        self.assertEqual(
            [(r["latest_volume"], r["baseline_volume"], r["change"]) for r in rows],
            [(0, 1200, 2.0), (35, 0, 0.5)],
        )
        self.assertEqual(
            (
                rows[0]["baseline_settlement"],
                rows[0]["latest_settlement"],
                rows[1]["baseline_settlement"],
            ),
            (70.0, None, None),
        )

    def test_rises_and_falls_in_one_window_keep_their_sign_per_contract(self):
        # The front sold off while the back rallied (a twist): each bar keeps its own sign, none is clipped to zero.
        for con_id, price in ((11, 70.0), (12, 69.0), (13, 68.0), (14, 67.0)):
            self.bar(con_id, "2026-10-07", price)
        for con_id, price in ((11, 68.5), (12, 68.75), (13, 68.0), (14, 67.4)):
            self.bar(con_id, "2026-10-14", price)
        rows = self.build()["changes"]["week"]["rows"]
        self.assertEqual(
            [(r["contract_id"], r["change"], r["status"]) for r in rows],
            [
                ("CLX26", -1.5, "ok"),
                ("CLZ26", -0.25, "ok"),
                ("CLF27", 0.0, "ok"),
                ("CLG27", 0.4, "ok"),
            ],
        )

    def test_other_price_basis_is_never_mixed_into_a_change(self):
        # Only TRADES / full-session bars (the collector's basis) are compared. A MIDPOINT or RTH-only bar for the same
        # contract and comparison session is ignored, so the change is a gap rather than a mixed-basis difference.
        self.bar(11, "2026-10-07", 70.0)
        self.bar(11, "2026-10-14", 72.0)
        self.bar(
            12, "2026-10-06", 68.0
        )  # CLZ26 history starts before 10-07, so its 10-07 gap is a missing bar
        self.bar(12, "2026-10-14", 69.0)
        with OneShot(self.store, "ibkr"):
            for what, rth in (("MIDPOINT", 0), ("TRADES", 1)):
                OneShot(self.store, "ibkr").execute(
                    "INSERT INTO futures_daily_bars(con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                    "contract_id, delivery_month, expiration_date, close, first_fetched_at, fetched_at, revisions) "
                    "VALUES (12, '2026-10-07', ?, ?, 'CL', 'CLZ6', 'CLZ26', '2026-12', '2026-11-20', 66.0, "
                    "'2026-10-08T00:30:00+00:00', '2026-10-08T00:30:00+00:00', 0)",
                    (what, rth),
                )
        rows = {
            r["contract_id"]: r for r in self.build(depth=2)["changes"]["week"]["rows"]
        }
        self.assertEqual(rows["CLX26"]["change"], 2.0)
        self.assertEqual(
            (
                rows["CLZ26"]["status"],
                rows["CLZ26"]["baseline"],
                rows["CLZ26"]["change"],
            ),
            ("no_baseline_bar", None, None),
        )

    def test_the_session_still_trading_is_never_stored_so_latest_is_a_completed_close(
        self,
    ):
        # A bar IBKR returns for the current CME session is an intraday print, not a settlement: store_bars skips it,
        # so the latest curve (and every change) uses the newest completed session.
        from backend.markets.pricing.futures_history import (
            HistorySettings,
            identity,
            store_bars,
        )

        f = next(c for c in CONTRACTS if c.con_id == 11)
        bars = [
            dict(start="2026-10-13", close=71.0),
            dict(start="2026-10-14", close=72.0),
            dict(start="2026-10-15", close=99.0),
        ]  # 10-15 still trading
        with self.store.write("ibkr") as con:
            store_bars(
                con,
                identity(f, "CL"),
                bars,
                HistorySettings(),
                "2026-10-15",
                None,
                "2026-10-15T15:00:00+00:00",
            )
        self.bar(11, "2026-10-07", 70.0)
        product = self.build(depth=1)
        self.assertEqual(product["latest_session"], "2026-10-14")
        row = product["changes"]["week"]["rows"][0]
        self.assertEqual(
            (row["latest"], row["latest_session"], row["baseline"], row["change"]),
            (72.0, "2026-10-14", 70.0, 2.0),
        )


class ChangeCalculationTests(unittest.TestCase):
    @staticmethod
    def rows(changes, latest=None):
        """Change rows with Latest = 60 − 0.5 × tenor (or ``latest``) and baseline = latest − change."""
        out = []
        for tenor, change in enumerate(changes):
            now = (latest or [60 - 0.5 * t for t in range(len(changes))])[tenor]
            then = None if change is None else round(now - change, 6)
            out.append(
                dict(
                    tenor=tenor,
                    contract_id=f"C{tenor}",
                    latest=now,
                    baseline=then,
                    change=change,
                    reason=None
                    if change is not None
                    else f"C{tenor} has no bar on 2026-11-05",
                )
            )
        return out

    def test_percentage_change_needs_a_positive_baseline(self):
        from backend.markets.pricing.forward_curve import _pct

        self.assertEqual(_pct(-2.0, 80.0), -2.5)
        self.assertIsNone(
            _pct(5.0, -37.63)
        )  # April 2020: no meaningful percentage of a negative price
        self.assertIsNone(_pct(1.0, 0.0))
        self.assertIsNone(_pct(-18.27 - 37.63, 18.27))
        self.assertIsNone(_pct(-18.27, 18.27))
        self.assertIsNone(_pct(None, 80.0))

    def test_spread_change_is_near_change_minus_far_change(self):
        from backend.markets.pricing.forward_curve import spread_changes

        rows = self.rows([-3.0, -2.0, None, -1.0])
        spreads = spread_changes(rows)
        self.assertEqual(
            [s["label"] for s in spreads], ["M+0/M+1", "M+1/M+2", "M+2/M+3"]
        )
        self.assertEqual(
            (
                spreads[0]["near"],
                spreads[0]["far"],
                spreads[0]["latest"],
                spreads[0]["change"],
            ),
            ("C0", "C1", 0.5, -1.0),
        )
        self.assertAlmostEqual(spreads[0]["baseline"], 1.5)
        self.assertIsNone(spreads[1]["change"])
        self.assertEqual(spreads[1]["reason"], "C2: C2 has no bar on 2026-11-05")
        self.assertIsNone(spreads[2]["change"])

    def test_parallel_shift_moves_outrights_but_not_spreads(self):
        from backend.markets.pricing.forward_curve import (
            concentration,
            front_to_back_change,
            spread_changes,
        )

        rows = self.rows([-2.0] * 30)
        self.assertTrue(all(s["change"] == 0 for s in spread_changes(rows)))
        self.assertEqual(front_to_back_change(rows)["change"], 0)
        c = concentration(rows)
        self.assertEqual((c["pattern"], c["missing"]), ("parallel", []))
        self.assertEqual([s["n"] for s in c["segments"]], [6, 12, 12])

    def test_front_led_selloff_flattens_backwardation(self):
        from backend.markets.pricing.forward_curve import (
            concentration,
            front_to_back_change,
        )

        changes = [
            round(min(-5.0 + 0.2 * t, -0.5), 6) for t in range(37)
        ]  # -5 at M+0, fading to -0.5 from M+23
        rows = self.rows(changes)
        c = concentration(rows)
        self.assertEqual((c["pattern"], c["leader"]), ("front", "front"))
        f = front_to_back_change(rows)
        self.assertEqual(
            (f["near"], f["far"], f["tenor"], f["change"]), ("C0", "C36", 36, -4.5)
        )
        self.assertAlmostEqual(f["latest"] - f["baseline"], f["change"])

    def test_back_led_twist_flat_and_insufficient(self):
        from backend.markets.pricing.forward_curve import concentration

        back = concentration(self.rows([-0.2] * 6 + [-0.4] * 12 + [-2.0] * 19))
        self.assertEqual(back["pattern"], "back")
        twist = concentration(self.rows([-1.0] * 6 + [0.5] * 12 + [1.0] * 19))
        self.assertEqual((twist["pattern"], twist["leader"]), ("twist", "front"))
        self.assertEqual(concentration(self.rows([0.01] * 37))["pattern"], "flat")
        only_front = concentration(self.rows([-1.0] * 6))
        self.assertEqual(
            (only_front["pattern"], only_front["missing"]),
            ("insufficient", ["middle", "back"]),
        )
        # Today's production depth (M+0..M+11): the back is missing and reported as such, never estimated.
        twelve = concentration(self.rows([-1.0] * 6 + [-0.2] * 6))
        self.assertEqual((twelve["pattern"], twelve["missing"]), ("front", ["back"]))
        self.assertEqual(
            twelve["segments"][2],
            dict(
                key="back",
                label="Back",
                first_tenor=18,
                last_tenor=36,
                listed=0,
                n=0,
                mean=None,
                min=None,
                max=None,
            ),
        )

    def test_missing_maturities_are_excluded_from_segment_means(self):
        from backend.markets.pricing.forward_curve import concentration

        c = concentration(self.rows([-1.0, None, -3.0, None, None, None] + [-1.0] * 12))
        front = c["segments"][0]
        self.assertEqual(
            (front["listed"], front["n"], front["mean"], front["min"], front["max"]),
            (6, 2, -2.0, -3.0, -1.0),
        )

    def test_concentration_does_not_label_opposite_sign_moves_parallel(self):
        from backend.markets.pricing.forward_curve import concentration

        # Front moves +0.06 (>= FLAT_CHANGE); middle and back move -0.049 (opposite sign, < FLAT_CHANGE).
        c = concentration(self.rows([0.06] * 6 + [-0.049] * 12 + [-0.049] * 19))
        self.assertNotEqual(c["pattern"], "parallel")
        self.assertEqual((c["pattern"], c["leader"]), ("front", "front"))


# Collector: curve-only months -------------------------------------------------------------------------------
NOW = datetime(
    2026, 10, 29, 22, 30, tzinfo=timezone.utc
)  # after the 18:00 New York rollover: 10-29 completed
LISTED = [
    future(12, "202612", "20261120"),
    future(13, "202701", "20261218"),
    future(14, "202702", "20270120"),
    future(15, "202703", "20270222"),
    future(16, "202704", "20270322"),
    future(17, "202705", "20270420"),
]


class Gateway:
    def __init__(self):
        self.requests, self.account_mode = [], "live"

    def connect(self):
        pass

    def close(self):
        pass

    def listed_futures(self, spec, include_expired=True):
        return LISTED

    def historical_bars(self, con_id, end, duration, bar_size, what, timeout=90):
        self.requests.append((con_id, duration))
        return [
            dict(
                start="2026-10-29",
                open=1,
                high=1,
                low=1,
                close=60.0 - con_id / 10,
                volume=1,
                wap=None,
                trades=None,
            )
        ], []


class Pacer:
    def wait(self):
        pass

    def violation(self):
        pass


class CurveDepthCollectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def collect(self, history, now=NOW):
        from backend.markets.pricing.futures_history import collect

        source = dict(
            products=dict(CL=dict(SPEC, months=2)),
            history=dict(initial_duration="1 Y", **history),
        )
        gateway = Gateway()
        return collect(
            gateway, self.store, source, self.root, clock=lambda: now, pacer=Pacer()
        ), gateway

    def test_curve_months_beyond_core_with_own_budget(self):
        summary, gateway = self.collect(
            dict(curve_months=dict(CL=5), curve_requests_per_run=2)
        )
        self.assertEqual(
            summary["status"], "ok"
        )  # a curve contract left for later does not make the run partial
        self.assertEqual([c for c, _ in gateway.requests[:2]], [12, 13])  # core first
        self.assertEqual(len(gateway.requests), 4)
        self.assertEqual(summary["curve_deferred"], 1)
        cl = summary["products"]["CL"]
        self.assertEqual(cl["contracts"], ["CLZ6", "CLF7"])
        self.assertEqual(cl["curve_contracts"], ["CLG7", "CLH7", "CLJ7"])
        self.assertEqual(
            OneShot(self.store, "ibkr")
            .execute("SELECT COUNT(*) FROM futures_contracts")
            .fetchone()[0],
            5,
        )
        self.assertEqual(
            [c for c, _ in gateway.requests[2:]], [14, 15]
        )  # CLJ7 (16) deferred
        # Next run: core contracts as usual; of the curve contracts only the one still missing 10-29 is requested.
        summary, gateway = self.collect(
            dict(curve_months=dict(CL=5), curve_requests_per_run=2),
            now=NOW + timedelta(hours=1),
        )
        self.assertEqual(sorted(c for c, _ in gateway.requests), [12, 13, 16])
        self.assertEqual(
            dict(gateway.requests)[16], "1 Y"
        )  # its first request is the initial backfill
        self.assertEqual(
            (summary["products"]["CL"]["curve_current"], summary.get("curve_deferred")),
            (2, None),
        )

    def test_without_curve_months_nothing_changes(self):
        summary, gateway = self.collect({})
        self.assertEqual(sorted(c for c, _ in gateway.requests), [12, 13])
        self.assertNotIn("curve_contracts", summary["products"]["CL"])

    def test_total_cap_still_applies_and_defers_curve_contracts_only(self):
        summary, gateway = self.collect(
            dict(
                curve_months=dict(CL=6),
                curve_requests_per_run=10,
                max_requests_per_run=3,
            )
        )
        self.assertEqual(len(gateway.requests), 3)
        self.assertEqual(
            (summary["status"], summary.get("deferred"), summary["curve_deferred"]),
            ("ok", None, 3),
        )


# BZ (Brent) instrument: same code path as CL, independent products -------------------------------------------
BZ_SPEC = dict(
    symbol="BZ",
    exchange="NYMEX",
    currency="USD",
    trading_class="BZ",
    multiplier=1000,
    months=6,
)

BZ_CONTRACTS = [
    FutureContract(
        con_id=20,
        symbol="BZ",
        local_symbol="BZF7",
        exchange="NYMEX",
        currency="USD",
        contract_month="202701",
        last_trade_date="20261130",
        multiplier=1000.0,
        trading_class="BZ",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    ),
    FutureContract(
        con_id=21,
        symbol="BZ",
        local_symbol="BZG7",
        exchange="NYMEX",
        currency="USD",
        contract_month="202702",
        last_trade_date="20261230",
        multiplier=1000.0,
        trading_class="BZ",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    ),
    FutureContract(
        con_id=22,
        symbol="BZ",
        local_symbol="BZH7",
        exchange="NYMEX",
        currency="USD",
        contract_month="202703",
        last_trade_date="20270129",
        multiplier=1000.0,
        trading_class="BZ",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    ),
    FutureContract(
        con_id=23,
        symbol="BZ",
        local_symbol="BZJ7",
        exchange="NYMEX",
        currency="USD",
        contract_month="202704",
        last_trade_date="20270226",
        multiplier=1000.0,
        trading_class="BZ",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    ),
    FutureContract(
        con_id=24,
        symbol="BZ",
        local_symbol="BZK7",
        exchange="NYMEX",
        currency="USD",
        contract_month="202705",
        last_trade_date="20270331",
        multiplier=1000.0,
        trading_class="BZ",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    ),
    FutureContract(
        con_id=25,
        symbol="BZ",
        local_symbol="BZM7",
        exchange="NYMEX",
        currency="USD",
        contract_month="202706",
        last_trade_date="20270430",
        multiplier=1000.0,
        trading_class="BZ",
        last_trade_time="14:30",
        time_zone="US/Eastern",
    ),
]


class BzCurveFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")
        self.store.upsert_futures(BZ_CONTRACTS, "2026-11-01T00:00:00+00:00")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def bar(self, con_id, session, close, fetched=NEXT_DAY):
        from backend.markets.pricing.futures_history import identity

        f = next(c for c in BZ_CONTRACTS if c.con_id == con_id)
        ident = identity(f, "BZ")
        if fetched is NEXT_DAY:
            fetched = (
                date.fromisoformat(session) + timedelta(days=1)
            ).isoformat() + "T00:30:00+00:00"
        with OneShot(self.store, "ibkr"):
            OneShot(self.store, "ibkr").execute(
                "INSERT INTO futures_daily_bars(con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                "contract_id, delivery_month, expiration_date, close, first_fetched_at, fetched_at, revisions) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    con_id,
                    session,
                    "TRADES",
                    0,
                    "BZ",
                    ident["local_symbol"],
                    ident["contract_id"],
                    ident["delivery_month"],
                    ident["expiration_date"],
                    close,
                    fetched,
                    fetched,
                    0,
                ),
            )

    def build(self, depth=7):
        from backend.markets.pricing.forward_curve import build_product
        from backend.markets.pricing.futures_history import HistorySettings

        return build_product(
            OneShot(self.store, "ibkr"), "BZ", BZ_SPEC, HistorySettings(), depth, {}
        )


class BzOrderingAndDepthTests(BzCurveFixture):
    def test_bz_contracts_are_ordered_by_delivery_month(self):
        for con_id, price in ((20, 76.0), (21, 75.5), (22, 75.0), (23, 74.5)):
            self.bar(con_id, "2026-11-12", price)
        product = self.build(depth=4)
        latest = next(c for c in product["curves"] if c["key"] == "latest")
        # contract_code('BZ', '202701') = 'BZF27' (2-digit year, same convention as 'CLX26').
        self.assertEqual(
            [p["contract_id"] for p in latest["points"]],
            ["BZF27", "BZG27", "BZH27", "BZJ27"],
        )
        self.assertEqual(
            [p["label"] for p in latest["points"]], ["M+0", "M+1", "M+2", "M+3"]
        )
        self.assertEqual(
            [p["price"] for p in latest["points"]], [76.0, 75.5, 75.0, 74.5]
        )

    def test_bz_shallow_depth_reported_with_max_tenor(self):
        """BZ configured for 7 months (depth=7) even when only 6 contracts exist: max_tenor = depth - 1 = 6."""
        for con_id, price in enumerate([76.0, 75.5, 75.0, 74.5, 74.0, 73.5], start=20):
            self.bar(con_id, "2026-11-12", price)
        product = self.build(depth=7)
        self.assertEqual(product["max_tenor"], 6)
        self.assertEqual(product["depth"], 7)
        latest = next(c for c in product["curves"] if c["key"] == "latest")
        self.assertEqual(
            len(latest["points"]), 6
        )  # only 6 contracts known; never invented beyond the table
        self.assertIn("only 6 listed months", latest["end_reason"])
        self.assertTrue(product["available"])

    def test_bz_missing_contract_stops_the_curve(self):
        """A gap in delivery months stops BZ the same way it stops CL."""
        OneShot(self.store, "ibkr").execute(
            "DELETE FROM futures_contracts WHERE con_id = 22"
        )  # BZH7 never discovered
        for con_id, price in ((20, 76.0), (21, 75.5), (23, 74.5)):
            self.bar(con_id, "2026-11-12", price)
        product = self.build(depth=6)
        latest = next(c for c in product["curves"] if c["key"] == "latest")
        self.assertEqual(
            [p["contract_id"] for p in latest["points"]], ["BZF27", "BZG27"]
        )
        self.assertIn("the curve stops at M+1", latest["end_reason"])

    def test_bz_historical_snapshot_selection_uses_same_tolerance(self):
        """1W target uses the newest session on or before target, within 4 days. 1M uses same rule."""
        for con_id in (20, 21, 22):
            self.bar(con_id, "2026-11-12", 76.0)  # latest
            self.bar(
                con_id, "2026-11-04", 75.0
            )  # within 4 days of 1W target 2026-11-05
        product = self.build(depth=3)
        week = next(c for c in product["curves"] if c["key"] == "week")
        self.assertEqual(week["target"], "2026-11-05")
        self.assertEqual(
            week["session"], "2026-11-04"
        )  # nearest available session before target
        self.assertEqual([p["price"] for p in week["points"]], [75.0, 75.0, 75.0])

    def test_bz_roll_flagged_between_comparison_sessions(self):
        """When the front contract rolls between today and the comparison session, it is flagged.

        BZF7 (con_id 20) expires 2026-11-30. Use sessions 2026-11-25 (BZF7 = M+0) and 2026-12-02
        (BZF7 expired; BZG7 = M+0) so there is a confirmed roll in the 1W comparison.
        """
        # 2026-12-02: BZF7 expired (11-30), BZG7 is M+0.
        self.bar(21, "2026-12-02", 76.5)  # BZG7: M+0 now
        # 2026-11-25: BZF7 is M+0 (not yet expired), BZG7 is M+1.
        self.bar(20, "2026-11-25", 77.0)  # BZF7: M+0 then
        self.bar(21, "2026-11-25", 75.5)  # BZG7: M+1 then
        product = self.build(depth=3)
        # front_now=BZG27, front_then=BZF27; front_to_back roll: from BZF27 to BZG27.
        self.assertEqual(
            product["rolls"]["week"],
            dict(rolled=True, from_contract="BZF27", to_contract="BZG27"),
        )
        rows = {r["contract_id"]: r for r in product["changes"]["week"]["rows"]}
        # BZG27: M+0 now, M+1 on 2026-11-25; same-contract comparison yields change = 76.5 − 75.5 = +1.0.
        self.assertEqual(
            (
                rows["BZG27"]["tenor"],
                rows["BZG27"]["baseline_tenor"],
                rows["BZG27"]["change"],
            ),
            (0, 1, 1.0),
        )


class MultiInstrumentBuildTests(unittest.TestCase):
    """CL and BZ build independently; neither product's data contaminates the other."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(self.root / "o.sqlite3")
        # Insert CL contracts (using the top-level fixture set, con_ids 10-15)
        self.store.upsert_futures(CONTRACTS, "2026-09-01T00:00:00+00:00")
        self.store.upsert_futures(BZ_CONTRACTS, "2026-11-01T00:00:00+00:00")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _insert(
        self,
        con_id,
        product,
        session,
        price,
        local,
        contract_id,
        delivery_month,
        expiration_date,
    ):
        with OneShot(self.store, "ibkr"):
            fetched = (
                date.fromisoformat(session) + timedelta(days=1)
            ).isoformat() + "T00:30:00+00:00"
            OneShot(self.store, "ibkr").execute(
                "INSERT INTO futures_daily_bars(con_id, session_date, what_to_show, use_rth, product, local_symbol, "
                "contract_id, delivery_month, expiration_date, close, first_fetched_at, fetched_at, revisions) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    con_id,
                    session,
                    "TRADES",
                    0,
                    product,
                    local,
                    contract_id,
                    delivery_month,
                    expiration_date,
                    price,
                    fetched,
                    fetched,
                    0,
                ),
            )

    def test_cl_and_bz_produce_independent_products(self):
        from backend.markets.pricing.forward_curve import build_product
        from backend.markets.pricing.futures_history import HistorySettings, identity

        # CL session 2026-10-14; BZ session 2026-11-12; they should not affect each other.
        for f, price in zip(
            [c for c in CONTRACTS if c.con_id in (11, 12, 13)], (80.0, 79.0, 78.0)
        ):
            ident = identity(f, "CL")
            self._insert(
                f.con_id,
                "CL",
                "2026-10-14",
                price,
                ident["local_symbol"],
                ident["contract_id"],
                ident["delivery_month"],
                ident["expiration_date"],
            )
        for f, price in zip(
            [c for c in BZ_CONTRACTS if c.con_id in (20, 21, 22)], (76.0, 75.5, 75.0)
        ):
            ident = identity(f, "BZ")
            self._insert(
                f.con_id,
                "BZ",
                "2026-11-12",
                price,
                ident["local_symbol"],
                ident["contract_id"],
                ident["delivery_month"],
                ident["expiration_date"],
            )
        # depth=3 to match exactly the 3 bars inserted for each product.
        cl = build_product(
            OneShot(self.store, "ibkr"), "CL", SPEC, HistorySettings(), 3, {}
        )
        bz = build_product(
            OneShot(self.store, "ibkr"), "BZ", BZ_SPEC, HistorySettings(), 3, {}
        )
        self.assertEqual(cl["product"], "CL")
        self.assertEqual(bz["product"], "BZ")
        self.assertTrue(cl["available"])
        self.assertTrue(bz["available"])
        cl_latest = next(c for c in cl["curves"] if c["key"] == "latest")
        bz_latest = next(c for c in bz["curves"] if c["key"] == "latest")
        # CL session 2026-10-14; BZ session 2026-11-12: they don't share bars.
        self.assertEqual(cl_latest["session"], "2026-10-14")
        self.assertEqual(bz_latest["session"], "2026-11-12")
        self.assertEqual(
            [p["contract_id"] for p in cl_latest["points"]], ["CLX26", "CLZ26", "CLF27"]
        )
        # contract_code('BZ', '202701') = 'BZF27' (2-digit year convention)
        self.assertEqual(
            [p["contract_id"] for p in bz_latest["points"]], ["BZF27", "BZG27", "BZH27"]
        )

    def test_bz_unavailable_does_not_block_cl(self):
        """When BZ has no bars, it returns available=false but CL still builds."""
        from backend.markets.pricing.forward_curve import build_product
        from backend.markets.pricing.futures_history import HistorySettings, identity

        for f, price in zip(
            [c for c in CONTRACTS if c.con_id in (11, 12)], (80.0, 79.0)
        ):
            ident = identity(f, "CL")
            self._insert(
                f.con_id,
                "CL",
                "2026-10-14",
                price,
                ident["local_symbol"],
                ident["contract_id"],
                ident["delivery_month"],
                ident["expiration_date"],
            )
        # No BZ bars inserted.
        cl = build_product(
            OneShot(self.store, "ibkr"), "CL", SPEC, HistorySettings(), 4, {}
        )
        bz = build_product(
            OneShot(self.store, "ibkr"), "BZ", BZ_SPEC, HistorySettings(), 7, {}
        )
        self.assertTrue(cl["available"])
        self.assertFalse(bz["available"])
        self.assertIn("No BZ daily bars", bz["reason"])

    def test_build_includes_both_products_in_payload(self):
        """Full build() payload contains products.CL and products.BZ."""
        from backend.markets.pricing.futures_history import identity

        for f, price in zip(
            [c for c in CONTRACTS if c.con_id in (11, 12)], (80.0, 79.0)
        ):
            ident = identity(f, "CL")
            self._insert(
                f.con_id,
                "CL",
                "2026-10-14",
                price,
                ident["local_symbol"],
                ident["contract_id"],
                ident["delivery_month"],
                ident["expiration_date"],
            )
        for f, price in zip(
            [c for c in BZ_CONTRACTS if c.con_id in (20, 21)], (76.0, 75.5)
        ):
            ident = identity(f, "BZ")
            self._insert(
                f.con_id,
                "BZ",
                "2026-11-12",
                price,
                ident["local_symbol"],
                ident["contract_id"],
                ident["delivery_month"],
                ident["expiration_date"],
            )
        from backend.markets.pricing.forward_curve import build

        source = dict(
            id="ibkr",
            products=dict(CL=SPEC, BZ=BZ_SPEC),
            history=dict(curve_months=dict(CL=37, BZ=37)),
        )
        path = self.root / "o.sqlite3"
        with (
            patch("backend.markets.options.store.default_path", return_value=path),
            patch(
                "backend.markets.pricing.ibkr_futures.ibkr_source",
                return_value=(source, True),
            ),
        ):
            payload = build(self.root, now=datetime(2026, 11, 13, tzinfo=timezone.utc))
        self.assertIn("CL", payload["products"])
        self.assertIn("BZ", payload["products"])
        self.assertTrue(payload["products"]["CL"]["available"])
        self.assertTrue(payload["products"]["BZ"]["available"])
        # Payload is JSON-serialisable (no NaN etc.)
        json.dumps(payload, allow_nan=False)


if __name__ == "__main__":
    unittest.main()


def build_product_with(case, settlements, depth=2):
    from backend.markets.pricing.forward_curve import build_product
    from backend.markets.pricing.futures_history import HistorySettings

    return build_product(
        OneShot(case.store, "ibkr"), "CL", SPEC, HistorySettings(), depth, settlements
    )
