"""Market Structure & Spread Intelligence: calculations, roll handling, units and missing-data reporting.

Synthetic contract settlements are test fixtures only (written to temporary roots); nothing here touches dashboard data.
"""

from datetime import date, datetime, timedelta, timezone
import random
import json
from pathlib import Path
import tempfile
import unittest

from backend.analytics.market_structure import analysis, api, stats
from backend.markets.pricing.contracts import (
    MONTH_CODES,
    prepare_dashboard,
    retain,
    validate_snapshot,
)

CFG = api.load_config(Path(__file__).resolve().parents[1])
UNITS = dict(CL="USD/barrel", HO="USD/gallon", RB="USD/gallon", BZ="USD/barrel")


def code(product, month):
    y, m = int(month[:4]), int(month[5:])
    return f"{product}{MONTH_CODES[m - 1]}{y % 100:02d}"


def months(first, count):
    y, m = int(first[:4]), int(first[5:])
    out = []
    for _ in range(count):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def settlement(trading_date, curves):
    """curves: {product: (first delivery month, [prices], expiry day of month in the prior month)}."""
    at = f"{trading_date}T18:30:00+00:00"
    rows, fronts = [], {}
    for product, (first, prices, expiry_day) in curves.items():
        fronts[product] = first
        for month, price in zip(months(first, len(prices)), prices):
            y, m = int(month[:4]), int(month[5:])
            py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
            rows.append(
                dict(
                    product=product,
                    exchange="NYMEX",
                    contract_id=code(product, month),
                    delivery_month=month,
                    expiration_date=f"{py:04d}-{pm:02d}-{expiry_day:02d}",
                    identity_source="test fixture",
                    unit=UNITS[product],
                    price=price,
                    price_at=at,
                )
            )
    return dict(
        source="ibkr",
        observed_at=at,
        trading_date=trading_date,
        price_type="settlement",
        price_field="settlement",
        settlement_status="final",
        delay_seconds=0,
        front_months=fronts,
        contracts=rows,
        indicators=[],
    )


def configure(root):
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config/contract_prices.json").write_text(
        json.dumps(
            dict(
                primary_source="ibkr",
                max_quote_skew_seconds=60,
                sources=[
                    dict(
                        id="ibkr",
                        type="ibkr",
                        enabled=True,
                        license_reference="test only",
                        display_permitted=True,
                        storage_permitted=True,
                        derived_permitted=True,
                        products={},
                    )
                ],
            )
        )
    )
    (root / "config/market_structure.json").write_text(json.dumps(CFG))


def retain_all(root, snapshots):
    now = datetime(2026, 12, 31, tzinfo=timezone.utc)
    for s in snapshots:
        validate_snapshot(s, "ibkr", now)
        retain(root, "ibkr", s)


def weekdays(start, end):
    d, out = date.fromisoformat(start), []
    while d <= date.fromisoformat(end):
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def roll_fixture():
    """CL across the CLX26 expiry (2026-10-20): CLX26 front until then, CLZ26 after. HO is present; RB/BZ are not."""
    snaps = []
    for i, d in enumerate(weekdays("2026-10-05", "2026-10-23")):
        if d <= "2026-10-20":
            cl = (
                "2026-11",
                [
                    80 + i * 0.1,
                    79 + i * 0.1,
                    78.5 + i * 0.1,
                    78 + i * 0.1,
                    77.6 + i * 0.1,
                    77.2 + i * 0.1,
                    76.9,
                ],
                20,
            )
        else:
            cl = (
                "2026-12",
                [
                    79 + i * 0.1 + 0.3,
                    78.5 + i * 0.1,
                    78 + i * 0.1,
                    77.6 + i * 0.1,
                    77.2 + i * 0.1,
                    76.9,
                    76.6,
                ],
                20,
            )
        ho = ("2026-11", [2.5, 2.45, 2.42], 28)
        snaps.append(settlement(d, dict(CL=cl, HO=ho)))
    return snaps


class StatsTests(unittest.TestCase):
    def test_previous_change_flags_roll_and_gap(self):
        pts = [
            dict(date="2026-10-19", value=1.0, legs=["CLX26", "CLZ26"]),
            dict(date="2026-10-21", value=1.4, legs=["CLZ26", "CLF27"]),
        ]
        change = stats.previous_change(pts, 5)
        self.assertAlmostEqual(change["value"], 0.4)
        self.assertTrue(change["roll"])
        gap = stats.previous_change(
            [dict(date="2026-10-01", value=1.0), dict(date="2026-10-21", value=1.4)], 5
        )
        self.assertIsNone(gap["value"])
        self.assertIn("20 days", gap["reason"])

    def test_weekly_change_uses_nearest_prior_observation_within_tolerance(self):
        pts = [
            dict(date="2026-10-14", value=1.0),
            dict(date="2026-10-16", value=1.2),
            dict(date="2026-10-23", value=2.0),
        ]
        change = stats.calendar_change(pts, 7, 4)
        self.assertEqual(change["baseline_date"], "2026-10-16")
        self.assertAlmostEqual(change["value"], 0.8)
        missing = stats.calendar_change(
            [dict(date="2026-10-01", value=1.0), dict(date="2026-10-23", value=2.0)],
            7,
            4,
        )
        self.assertIsNone(missing["value"])

    def test_missing_values_are_skipped_not_filled(self):
        pts = [
            dict(date="2026-10-14", value=1.0),
            dict(date="2026-10-15", value=None),
            dict(date="2026-10-16", value=1.5),
        ]
        self.assertEqual(stats.previous_change(pts, 5)["baseline_date"], "2026-10-14")
        self.assertEqual(stats.window(pts, "2026-10-16", 1), [1.0, 1.5])

    def test_percentile_midpoint_and_minimum(self):
        self.assertEqual(stats.percentile(3, [1, 2, 3, 4], 4), 62.5)
        self.assertIsNone(stats.percentile(3, [1, 2, 3], 4))

    def test_trend_directions(self):
        rising = [
            dict(date=d, value=i * 0.1)
            for i, d in enumerate(weekdays("2026-09-01", "2026-09-28"))
        ]
        self.assertEqual(stats.trend(rising, 20, 10, 40, 2)["direction"], "rising")
        flat = [
            dict(date=d, value=(-1) ** i)
            for i, d in enumerate(weekdays("2026-09-01", "2026-09-28"))
        ]
        self.assertEqual(stats.trend(flat, 20, 10, 40, 2)["direction"], "flat")
        self.assertEqual(
            stats.trend(rising[:5], 20, 10, 40, 2)["direction"], "insufficient"
        )

    def test_a_driftless_spread_is_rarely_called_a_trend(self):
        dates = weekdays("2026-09-01", "2026-09-28")
        rng = random.Random(1)
        called = 0
        for _ in range(500):
            level, points = 0.0, []
            for d in dates:
                level += rng.gauss(0, 1)
                points.append(dict(date=d, value=level))
            called += stats.trend(points, 20, 10, 40, 2)["direction"] != "flat"
        self.assertLess(called / 500, 0.10)

    def test_a_roll_jump_is_not_a_trend_change(self):
        dates = weekdays("2026-09-01", "2026-09-28")
        points = [
            dict(
                date=d,
                value=(-1) ** i + (50 if i >= 12 else 0),
                legs=["A", "B"] if i < 12 else ["B", "C"],
            )
            for i, d in enumerate(dates)
        ]
        got = stats.trend(points, 20, 10, 40, 2)
        self.assertEqual((got["direction"], got["rolls"]), ("flat", 1))
        self.assertLess(abs(got["slope"]), 0.5)

    def test_seasonal_deviation_and_rank_correlation(self):
        pts = []
        for year in range(2018, 2026):
            for week in range(52):
                d = date(year, 1, 5) + timedelta(weeks=week)
                pts.append(
                    dict(date=d.isoformat(), value=100 + week + (year - 2018) * 2)
                )
        dev = stats.seasonal_deviation(pts, 5, 3, 3)
        self.assertTrue(dev)
        # Each year is 2 higher than the last: the 5-year average lags the latest year by 6 at every week.
        self.assertAlmostEqual(dev[-1]["value"], 6.0)
        self.assertAlmostEqual(stats.spearman([1, 2, 3, 4], [10, 20, 30, 40]), 1.0)
        self.assertAlmostEqual(stats.spearman([1, 2, 3, 4], [4, 3, 2, 1]), -1.0)

    def test_matched_uses_latest_spread_on_or_before_the_inventory_date(self):
        fund = [dict(date="2026-10-16", value=1.0), dict(date="2026-10-23", value=2.0)]
        spread = [
            dict(date="2026-10-15", value=0.5),
            dict(date="2026-10-16", value=0.6),
            dict(date="2026-10-26", value=0.9),
        ]
        self.assertEqual(stats.matched(fund, spread, 4), [("2026-10-16", 1.0, 0.6)])

    def test_same_season_window(self):
        pts = [dict(date=f"{y}-10-20", value=float(y)) for y in range(2015, 2026)] + [
            dict(date="2025-04-20", value=0.0)
        ]
        self.assertEqual(
            stats.same_season(pts, "2026-10-20", 5, 15),
            [2022.0, 2023.0, 2024.0, 2025.0],
        )


class UnitsTests(unittest.TestCase):
    def test_lot_values_respect_contract_sizes(self):
        spreads = {s["id"]: s for s in CFG["spreads"]}
        cl = analysis.lot_value(spreads["cl1_cl2"], 1.95, CFG["contracts"])
        self.assertAlmostEqual(cl["usd"], 1950)
        self.assertAlmostEqual(cl["mcl_usd"], 195)
        self.assertAlmostEqual(
            analysis.lot_value(spreads["ho1_ho2"], 0.05, CFG["contracts"])["usd"], 2100
        )
        self.assertAlmostEqual(
            analysis.lot_value(spreads["ho_crack"], 30, CFG["contracts"])["usd"], 30000
        )
        self.assertIsNone(analysis.lot_value(spreads["crack321"], 30, CFG["contracts"]))

    def test_every_spread_reference_resolves_to_a_configured_basis_kind(self):
        for spread in CFG["spreads"]:
            for item in spread["bases"]:
                self.assertIn(item["basis"], api.BASES)
                self.assertIn(
                    item["ref"].partition(":")[0], ("contract", "series", "derived")
                )
                if item["basis"] == "listed":
                    self.assertTrue(item["products"])


class ListedSpreadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        configure(self.root)
        retain_all(self.root, roll_fixture())
        self.dashboard = prepare_dashboard(
            self.root, datetime(2026, 10, 23, 20, tzinfo=timezone.utc)
        )

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, spread_id):
        spread = next(s for s in CFG["spreads"] if s["id"] == spread_id)
        item = next(i for i in spread["bases"] if i["basis"] == "listed")
        series = analysis.load_series(None, self.dashboard, spread, item)
        return analysis.spread_stats(
            spread, series, None, self.dashboard, CFG, date(2026, 10, 23)
        )

    def test_rank_spread_change_across_a_roll_is_flagged_and_same_contracts_change_is_roll_safe(
        self,
    ):
        row = self.row("cl1_cl2")
        self.assertEqual(row["current"]["legs"], ["CLZ26", "CLF27"])
        weekly = row["changes"]["weekly"]
        self.assertEqual(weekly["baseline_date"], "2026-10-16")
        self.assertTrue(weekly["roll"])
        same = row["changes"]["weekly_same_contracts"]
        self.assertEqual(same["legs"], ["CLZ26", "CLF27"])
        # 2026-10-16 (i=9): CLZ26 79.9, CLF27 79.4; 2026-10-23 (i=14): 80.7 − 79.9.
        self.assertAlmostEqual(same["value"], (80.7 - 79.9) - (79.9 - 79.4))
        self.assertAlmostEqual(row["current"]["value"], 0.8)

    def test_heating_oil_crack_is_42_times_gallons_minus_crude(self):
        row = self.row("ho_crack")
        self.assertAlmostEqual(row["current"]["value"], 42 * 2.5 - 80.7)

    def test_absent_product_is_reported_not_filled(self):
        row = self.row("rb_crack")
        self.assertFalse(row.get("current"))
        self.assertIn(
            "No RB curve retained", row["reason"]
        )  # coverage state: not_collected
        self.assertEqual(row["freshness"]["status"], "unavailable")

    def test_short_listed_history_has_no_own_percentile(self):
        row = self.row("cl1_cl2")
        self.assertIsNone(row["percentiles"]["1y"]["value"])
        self.assertIsNone(row["best_percentile"])

    def test_curve_view_keeps_actual_contracts_and_reports_the_roll(self):
        curve = analysis.curve_view(
            self.dashboard, CFG, datetime(2026, 10, 23, 20, tzinfo=timezone.utc)
        )
        cl = next(p for p in curve["products"] if p["product"] == "CL")
        self.assertEqual(cl["contracts"][0]["contract_id"], "CLZ26")
        self.assertEqual(
            cl["rolls"],
            [dict(date="2026-10-21", from_contract="CLX26", to_contract="CLZ26")],
        )
        tenor = cl["tenor_changes"][0]
        self.assertFalse(tenor["roll"])  # 10-22 → 10-23 both CLZ26
        self.assertEqual(cl["contracts"][0]["changes"]["1D"]["baseline"], "2026-10-22")
        self.assertFalse(
            next(p for p in curve["products"] if p["product"] == "RB")["available"]
        )


class ReferencePercentileTests(unittest.TestCase):
    def test_reference_percentile_is_labelled_cross_basis(self):
        spread = next(s for s in CFG["spreads"] if s["id"] == "cl1_cl2")
        current = analysis.Series(
            spread,
            "listed",
            "contract:cl1_cl2",
            points=[dict(date="2026-10-22", value=1.9, legs=["A", "B"])],
            current=dict(
                date="2026-10-22",
                value=1.9,
                legs=["A", "B"],
                price_type="settlement",
                observed_at="2026-10-22T18:30:00Z",
            ),
        )
        ref_points = [
            dict(date=d, value=(i % 100) / 50 - 1)
            for i, d in enumerate(weekdays("2019-04-01", "2024-04-05"))
        ]
        reference = analysis.Series(
            spread,
            "archival",
            "series:wti_m1_m2",
            points=ref_points,
            meta=dict(name="WTI M1−M2"),
            current=dict(
                date="2024-04-05",
                value=0.0,
                legs=None,
                price_type="archival",
                observed_at=None,
            ),
        )
        row = analysis.spread_stats(
            spread, current, reference, None, CFG, date(2026, 10, 26)
        )
        self.assertEqual(row["reference_percentile"]["window"], "5y to 2024-04-05")
        self.assertEqual(row["reference_percentile"]["value"], 100.0)
        self.assertTrue(row["best_percentile"]["cross_basis"])


class MatrixTests(unittest.TestCase):
    def reading(self, sign, decisive=True, freshness="current", period="2026-10-16"):
        return dict(
            sign=sign,
            decisive=decisive,
            freshness=freshness,
            period=period,
            date=period,
            text="",
            cross_basis=False,
        )

    def test_agreement_sign_logic(self):
        # Low stocks (−1), high spread (+1), expected inverse (−1): agree.
        self.assertGreater(-1 * 1 * -1, 0)
        rules = CFG["comparison_rules"]
        label, score, _ = analysis.strength(
            self.reading(-1),
            self.reading(1),
            dict(available=True, support="supportive", rho=-0.7, n=900),
            rules,
            date(2026, 10, 26),
        )
        self.assertEqual((label, score), ("strong", 3))
        label, score, reasons = analysis.strength(
            self.reading(-1, freshness="stale"),
            self.reading(1, period="2026-08-01"),
            dict(available=False),
            rules,
            date(2026, 10, 26),
        )
        self.assertEqual(label, "weak")
        self.assertIn("fundamental input is stale (−1)", reasons)

    def test_comparisons_report_unavailable_inputs(self):
        rows = {s["id"]: [] for s in CFG["spreads"]}
        out = analysis.comparisons(CFG, rows, {}, None, None, None, date(2026, 10, 26))
        self.assertTrue(
            all(
                r["agreement"] == "unavailable" and r["strength"] == "insufficient"
                for r in out
            )
        )
        self.assertEqual(analysis.matrix_summary(out)["overall"], "insufficient")

    def test_structure_reading_requires_current_listed_spread(self):
        row = dict(basis="spot", current=dict(value=1.0, date="2026-10-20"))
        self.assertEqual(
            analysis.structure_reading(row, None, {}, {}, CFG)["reading"], "unknown"
        )
        stale = dict(
            basis="listed",
            current=dict(value=1.0, date="2026-10-01"),
            freshness=dict(status="stale"),
        )
        self.assertEqual(
            analysis.structure_reading(stale, None, {}, {}, CFG)["reading"], "unknown"
        )
        live = dict(
            basis="listed",
            current=dict(value=1.0, date="2026-10-22", observed_at=None),
            freshness=dict(status="current"),
            best_percentile=None,
        )
        self.assertEqual(
            analysis.structure_reading(
                live,
                None,
                dict(move=1, state="strengthening backwardation"),
                dict(state="normal"),
                CFG,
            )["reading"],
            "bullish",
        )
        contango = dict(
            live, current=dict(value=-0.5, date="2026-10-22", observed_at=None)
        )
        self.assertEqual(
            analysis.structure_reading(
                contango,
                None,
                dict(move=0, state="stable contango"),
                dict(state="loose front"),
                CFG,
            )["reading"],
            "bearish",
        )


class ApiTests(unittest.TestCase):
    def test_overview_on_a_root_without_fundamentals_reports_gaps(self):
        from backend.markets.pricing.build import prepare

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            retain_all(root, roll_fixture())
            prepare(root, {}, as_of=date(2026, 10, 23))
            data = api.handle(
                "overview",
                {},
                root=root,
                now=datetime(2026, 10, 23, 20, tzinfo=timezone.utc),
            )
            cl = next(s for s in data["spreads"] if s["id"] == "cl1_cl2")
            self.assertEqual(cl["primary"], "listed")
            spot = next(s for s in data["spreads"] if s["id"] == "brent_wti")
            self.assertTrue(all(not r.get("current") for r in spot["rows"]))
            self.assertTrue(any(g["id"] == "listed:history" for g in data["gaps"]))
            self.assertTrue(
                data["problems"]
            )  # inventory / catalog unavailable in a bare root
            detail = api.handle(
                "spread",
                dict(id="cl1_cl2", basis="listed"),
                root=root,
                now=datetime(2026, 10, 23, 20, tzinfo=timezone.utc),
            )
            self.assertEqual(detail["basis"], "listed")
            self.assertTrue(detail["history"])
            with self.assertRaises(api.ApiError):
                api.handle("spread", dict(id="nope"), root=root)
            with self.assertRaises(api.ApiError):
                api.handle("overview", dict(window="5"), root=root)

    def test_calendar_endpoint_lists_every_bar_spread_and_never_fills(self):
        from backend.markets.pricing.build import prepare

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            configure(root)
            retain_all(root, roll_fixture())
            prepare(
                root, {}, as_of=date(2026, 10, 23)
            )  # no options DB: every bar series is published as unavailable
            data = api.handle("calendar", {}, root=root)
            self.assertEqual(
                [(s["product"], s["ranks"]) for s in data["series"]],
                [("CL", 2), ("CL", 6), ("CL", 12), ("BZ", 2), ("BZ", 6), ("BZ", 12)],
            )
            self.assertEqual(
                [s["id"] for s in data["series"]][:3],
                [
                    "contract_cl1_cl2_bars",
                    "contract_cl1_cl6_bars",
                    "contract_cl1_cl12_bars",
                ],
            )
            for s in data["series"]:
                self.assertEqual(
                    (s["points"], s["firstDate"], s["sessions"]), ([], None, 0)
                )
                self.assertIn("options database", s["reason"])
            self.assertEqual(data["basis"], "historical_bar")
            self.assertIn("not exchange settlements", data["note"])
            gap = next(
                g
                for g in api.handle(
                    "overview",
                    {},
                    root=root,
                    now=datetime(2026, 10, 23, 20, tzinfo=timezone.utc),
                )["gaps"]
                if g["id"] == "listed:history"
            )
            self.assertIn(
                "Not available yet from bars: CL1 − CL2, CL1 − CL6, CL1 − CL12, BZ1 − BZ2",
                gap["reason"],
            )

    def test_coverage_gaps_report_bar_history_spans(self):
        bars = [
            dict(formula="CL1 − CL12", firstDate="2024-11-22", sessions=493),
            dict(formula="BZ1 − BZ12", firstDate=None),
        ]
        gaps = {
            g["id"]: g
            for g in analysis.coverage_gaps(
                dict(spreads=[]), {}, dict(sessions=20, products=[]), bars
            )
        }
        reason = gaps["listed:history"]["reason"]
        self.assertIn("20 retained settlement sessions", reason)
        self.assertIn("CL1 − CL12 from 2024-11-22 (493 sessions)", reason)
        self.assertIn("not settlements", reason)
        self.assertIn("Not available yet from bars: BZ1 − BZ12", reason)
        cl12 = next(s for s in CFG["spreads"] if s["id"] == "cl1_cl12")
        self.assertNotIn(
            "has not produced a twelve-month curve", cl12["gap"]
        )  # outdated: CL is collected twelve months deep


if __name__ == "__main__":
    unittest.main()
