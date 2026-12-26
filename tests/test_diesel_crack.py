"""Diesel crack section: unit conversion, benchmark matching, contract rolls, crack calculation and statistics."""

from datetime import date, timedelta
import json
import math
import unittest

import pandas as pd

from backend.markets.pricing import diesel_crack as dc


def row(product, month, price, at="2026-11-12T19:30:00Z", quality="settlement"):
    code = "FGHJKMNQUVXZ"[int(month[5:]) - 1]
    return dict(
        product=product,
        contract_id=f"{product}{code}{month[2:4]}",
        delivery_month=month,
        price=price,
        price_at=at,
        quality=quality,
        unit="USD/gallon" if product in ("HO", "RB") else "USD/barrel",
    )


def snapshot(day, rows, price_type="settlement"):
    return dict(
        trading_date=day,
        observed_at=f"{day}T22:00:00Z",
        price_type=price_type,
        delay_seconds=0,
        contracts=rows,
    )


def daily(values, start="2020-01-01"):
    index = pd.bdate_range(start, periods=len(values))
    return pd.Series(values, index=index, dtype=float)


class UnitConversionTests(unittest.TestCase):
    def test_gallon_to_barrel_and_barrel_unchanged(self):
        self.assertEqual(dc.to_usd_per_barrel(2.5, "USD/gallon"), 105.0)
        self.assertEqual(dc.to_usd_per_barrel(81.50, "USD/barrel"), 81.50)
        self.assertIsNone(dc.to_usd_per_barrel(None, "USD/gallon"))

    def test_unknown_unit_is_rejected_not_guessed(self):
        for unit in ("USD/tonne", "cents/gallon", "$/GAL"):
            with self.assertRaises(ValueError):
                dc.to_usd_per_barrel(1.0, unit)

    def test_contract_code_to_delivery_month(self):
        self.assertEqual(dc.delivery_month_from_code("HOF27"), "2027-01")
        self.assertEqual(dc.delivery_month_from_code("BZZ26"), "2026-12")
        with self.assertRaises(ValueError):
            dc.delivery_month_from_code("HOA27")


class CrackCalculationTests(unittest.TestCase):
    def test_crack_is_42_times_product_minus_crude(self):
        # Synthetic spot-price legs in different units.
        self.assertAlmostEqual(dc.crack(3.425, 81.50), 3.425 * 42 - 81.50)
        self.assertAlmostEqual(dc.crack(3.425, 81.50), 62.35)

    def test_negative_crude_and_missing_legs(self):
        self.assertAlmostEqual(dc.crack(1.0, -37.63), 79.63)
        self.assertIsNone(dc.crack(None, 80))
        self.assertIsNone(dc.crack(2.0, None))

    def test_spot_points_join_same_date_only_without_filling(self):
        diesel = pd.Series(
            [3.0, 3.1, 3.2],
            index=pd.to_datetime(["2026-11-02", "2026-11-03", "2026-11-04"]),
        )
        brent = pd.Series(
            [90.0, 91.0], index=pd.to_datetime(["2026-11-02", "2026-11-04"])
        )
        points = dc.spot_points(diesel, brent, "NYH", "RBRTE")
        self.assertEqual([p["date"] for p in points], ["2026-11-02", "2026-11-04"])
        self.assertAlmostEqual(points[1]["value"], 3.2 * 42 - 91.0)
        self.assertEqual(points[1]["product"]["priceBbl"], 3.2 * 42)
        self.assertEqual(points[1]["crude"]["code"], "RBRTE")


class BenchmarkMatchingTests(unittest.TestCase):
    def test_same_month_picks_earliest_month_priced_in_both(self):
        # HO front is December; Brent December has expired, so January is the first common month (HO2 vs BZ1).
        ho = [
            row("HO", "2026-12", 4.29),
            row("HO", "2027-01", 4.19),
            row("HO", "2027-02", 4.10),
        ]
        bz = [row("BZ", "2027-01", 95.82), row("BZ", "2027-02", 93.53)]
        p, c, reason = dc.match_legs(ho, bz, "same_month")
        self.assertIsNone(reason)
        self.assertEqual((p["contract_id"], c["contract_id"]), ("HOF27", "BZF27"))

    def test_same_month_skips_unpriced_months_rather_than_mixing(self):
        ho = [row("HO", "2027-01", None), row("HO", "2027-02", 4.10)]
        bz = [row("BZ", "2027-01", 95.0), row("BZ", "2027-02", 93.0)]
        p, c, _ = dc.match_legs(ho, bz, "same_month")
        self.assertEqual(
            (p["delivery_month"], c["delivery_month"]), ("2027-02", "2027-02")
        )
        p, c, reason = dc.match_legs(
            [row("HO", "2027-03", 4.0)], [row("BZ", "2027-01", 95.0)], "same_month"
        )
        self.assertIsNone(p)
        self.assertEqual(reason, "No delivery month priced in both contracts")

    def test_front_rule_uses_rank_one_and_never_promotes_rank_two(self):
        ho = [row("HO", "2027-01", 4.19), row("HO", "2026-12", 4.29)]  # unsorted input
        bz = [row("BZ", "2027-01", 95.82)]
        p, c, reason = dc.match_legs(ho, bz, "front")
        self.assertIsNone(reason)
        self.assertEqual(
            (p["delivery_month"], c["delivery_month"]), ("2026-12", "2027-01")
        )
        # Front slot of a contract that expired at the end of the session stays unpriced.
        p, c, reason = dc.match_legs(
            [row("HO", "2026-12", None), row("HO", "2027-01", 4.19)], bz, "front"
        )
        self.assertEqual(reason, "Front contract unpriced")

    def test_unknown_rule_raises(self):
        with self.assertRaises(ValueError):
            dc.match_legs([], [], "nearest")


class SettlementAndRollTests(unittest.TestCase):
    def setUp(self):
        self.snapshots = [
            snapshot(
                "2026-10-29",
                [
                    row("HO", "2026-11", 4.60),
                    row("HO", "2026-12", 4.50),
                    row("HO", "2027-01", 4.40),
                    row("BZ", "2026-12", 110.0),
                    row("BZ", "2027-01", 108.0),
                ],
            ),
            # BZ December expired Oct 30: the matched month rolls from December to January.
            snapshot(
                "2026-11-02",
                [
                    row("HO", "2026-12", 4.30),
                    row("HO", "2027-01", 4.20),
                    row("BZ", "2027-01", 96.0),
                    row("BZ", "2027-02", 94.0),
                ],
            ),
            snapshot(
                "2026-11-03",
                [
                    row("HO", "2026-12", 4.31),
                    row("HO", "2027-01", 4.21),
                    row("BZ", "2027-01", 96.5),
                    row("BZ", "2027-02", 94.0),
                ],
            ),
            snapshot(
                "2026-11-03",
                [row("HO", "2026-12", 9.99), row("BZ", "2027-01", 1.0)],
                price_type="live",
            ),
        ]

    def test_same_month_series_rolls_with_flag_and_ignores_live_quotes(self):
        points = dc.settlement_points(self.snapshots, "HO", "BZ", "same_month")
        self.assertEqual(
            [p["date"] for p in points], ["2026-10-29", "2026-11-02", "2026-11-03"]
        )
        self.assertEqual(
            [p["product"]["code"] for p in points], ["HOZ26", "HOF27", "HOF27"]
        )
        self.assertEqual(
            [p["crude"]["code"] for p in points], ["BZZ26", "BZF27", "BZF27"]
        )
        self.assertEqual([p["roll"] for p in points], [False, True, False])
        self.assertTrue(all(p["sameMonth"] for p in points))
        self.assertAlmostEqual(points[-1]["value"], 4.21 * 42 - 96.5)

    def test_front_series_records_mixed_delivery_months(self):
        points = dc.settlement_points(self.snapshots, "HO", "BZ", "front")
        self.assertEqual(points[1]["product"]["deliveryMonth"], "2026-12")
        self.assertEqual(points[1]["crude"]["deliveryMonth"], "2027-01")
        self.assertFalse(points[1]["sameMonth"])

    def test_unsynchronized_legs_are_rejected(self):
        snaps = [
            snapshot(
                "2026-11-03",
                [
                    row("HO", "2027-01", 4.2, at="2026-11-03T19:30:00Z"),
                    row("BZ", "2027-01", 96.0, at="2026-11-03T21:00:00Z"),
                ],
            )
        ]
        point = dc.settlement_points(snaps, "HO", "BZ", "same_month")[0]
        self.assertIsNone(point["value"])
        self.assertIn("synchronization", point["reason"])

    def test_change_across_roll_is_flagged(self):
        points = dc.settlement_points(self.snapshots, "HO", "BZ", "same_month")
        result = dc.change(points, points[-1], date(2026, 10, 30), "1W")
        self.assertEqual(result["baselineDate"], "2026-10-29")
        self.assertTrue(result["roll"])
        self.assertIn("roll", result["reason"])

    def test_bar_points_use_proven_sessions_of_both_products_only(self):
        def span(rows):
            return dict(
                rows=[dict(session_date=d, contracts=c, prices=p) for d, c, p in rows]
            )

        ho = span(
            [
                ("2026-11-02", ["HOZ26", "HOF27"], [4.3, 4.2]),
                ("2026-11-03", ["HOZ26", "HOF27"], None),
                ("2026-11-04", ["HOZ26", "HOF27"], [4.32, 4.22]),
            ]
        )
        bz = span(
            [
                ("2026-11-02", ["BZF27", "BZG27"], [96.0, 94.0]),
                ("2026-11-03", ["BZF27", "BZG27"], [96.2, 94.1]),
                ("2026-11-04", ["BZF27", "BZG27"], [96.4, 94.2]),
            ]
        )
        points = dc.bar_points(ho, bz, "same_month")
        self.assertEqual([p["date"] for p in points], ["2026-11-02", "2026-11-04"])
        self.assertEqual(points[0]["product"]["code"], "HOF27")
        self.assertAlmostEqual(points[1]["value"], 4.22 * 42 - 96.4)


class StatisticsTests(unittest.TestCase):
    def test_changes_decompose_into_product_and_crude(self):
        diesel = daily([3.0] * 30 + [3.5])
        brent = daily([90.0] * 30 + [95.0])
        points = dc.spot_points(diesel, brent, "NYH", "RBRTE")
        summary = dc.summarize(points)
        week = summary["changes"][0]
        self.assertAlmostEqual(week["value"], 0.5 * 42 - 5)
        self.assertAlmostEqual(week["product"] - week["crude"], week["value"])
        self.assertFalse(week["roll"])

    def test_change_needs_a_baseline_within_tolerance(self):
        diesel = pd.Series(
            [3.0, 3.2], index=pd.to_datetime(["2026-10-01", "2026-11-11"])
        )
        brent = pd.Series(
            [90.0, 92.0], index=pd.to_datetime(["2026-10-01", "2026-11-11"])
        )
        summary = dc.summarize(dc.spot_points(diesel, brent, "NYH", "RBRTE"))
        self.assertTrue(all(c["value"] is None for c in summary["changes"]))

    def test_month_back_clamps_month_end(self):
        self.assertEqual(dc.month_back(date(2026, 3, 31)), date(2026, 2, 28))
        self.assertEqual(dc.month_back(date(2026, 1, 15)), date(2025, 12, 15))

    def test_five_year_statistics_require_252_observations_and_exclude_older_data(self):
        values = list(range(300))
        points = dc.spot_points(
            daily([v / 42 + 2 for v in values]), daily([84.0] * 300), "P", "C"
        )
        summary = dc.summarize(points)
        cracks = [p["value"] for p in points]
        self.assertAlmostEqual(summary["median5y"], float(pd.Series(cracks).median()))
        self.assertAlmostEqual(
            summary["percentile5y"],
            float(pd.Series(cracks).rank(pct=True).iloc[-1] * 100),
        )
        self.assertAlmostEqual(summary["deviation5y"], cracks[-1] - summary["median5y"])
        short = dc.summarize(points[:100])
        self.assertNotIn("median5y", short)
        self.assertIn("252 required", short["reason5y"])
        # Observations older than 1,826 days do not enter the window.
        old = [
            dict(
                p,
                date=(date.fromisoformat(p["date"]) - timedelta(days=4000)).isoformat(),
            )
            for p in points[:50]
        ]
        self.assertEqual(dc.summarize(old + points)["sampleCount5y"], 300)

    def test_percentile_ties_use_average_rank(self):
        self.assertAlmostEqual(dc.percentile_rank(2, [1, 2, 2, 3]), 62.5)

    def test_seasonal_range_uses_five_prior_complete_years(self):
        index = pd.date_range("2019-01-01", "2026-11-11", freq="B")
        diesel = pd.Series(
            [(3 + (d.year - 2019)) for d in index], index=index, dtype=float
        )
        brent = pd.Series(0.0, index=index)
        result = dc.seasonal(dc.spot_points(diesel, brent, "P", "C"))
        self.assertEqual(result["years"], [2021, 2022, 2023, 2024, 2025])
        week = result["rows"][9]
        self.assertAlmostEqual(week["min"], 5 * 42)
        self.assertAlmostEqual(week["max"], 9 * 42)
        self.assertAlmostEqual(week["median"], 7 * 42)
        self.assertAlmostEqual(week["current"], 10 * 42)
        self.assertEqual(result["position"]["band"], "above")
        self.assertEqual(dc.week_of_year(date(2024, 12, 31)), 52)

    def test_seasonal_needs_three_years(self):
        points = dc.spot_points(
            daily([3.0] * 400, "2025-01-01"),
            daily([80.0] * 400, "2025-01-01"),
            "P",
            "C",
        )
        self.assertIn("3 required", dc.seasonal(points)["reason"])


class PayloadTests(unittest.TestCase):
    def test_variants_are_kept_separate_and_serializable(self):
        prices = {
            "nyh_diesel": daily([4.2] * 5, "2026-11-05"),
            "brent_spot": daily([92.0] * 5, "2026-11-05"),
            "wti_spot": daily([89.0] * 5, "2026-11-05"),
        }
        contracts = dict(
            snapshots=[
                snapshot(
                    "2026-11-10",
                    [
                        row("HO", "2026-12", 4.29),
                        row("HO", "2027-01", 4.19),
                        row("BZ", "2027-01", 95.8),
                        row("CL", "2026-12", 88.7),
                    ],
                )
            ]
        )
        payload = dc.prepare(
            prices,
            contracts,
            date(2026, 11, 13),
            spans=None,
            span_reason="No database",
            codes={"nyh_diesel": "EER_EPD2DXL0_PF4_Y35NY_DPG", "brent_spot": "RBRTE"},
        )
        json.dumps(payload, allow_nan=False)
        by = {v["id"]: v for v in payload["variants"]}
        self.assertEqual(payload["primary"], "spot_brent")
        self.assertFalse(by["spot_brent"]["proxy"])
        self.assertEqual(by["spot_brent"]["timing"], "differently_timed")
        self.assertTrue(by["fut_brent_month"]["proxy"])
        self.assertEqual(by["fut_brent_month"]["points"][0]["legs"], ["HOF27", "BZF27"])
        self.assertEqual(by["fut_brent_front"]["points"][0]["legs"], ["HOZ26", "BZF27"])
        self.assertEqual(by["fut_wti_month"]["points"][0]["legs"], ["HOZ26", "CLZ26"])
        self.assertEqual(by["bar_brent_month"]["status"], "unavailable")
        self.assertEqual(by["bar_brent_month"]["reason"], "No database")
        self.assertEqual(
            by["spot_brent"]["summary"]["latest"]["product"]["code"],
            "EER_EPD2DXL0_PF4_Y35NY_DPG",
        )
        self.assertTrue(
            math.isclose(by["spot_brent"]["points"][-1]["value"], 4.2 * 42 - 92)
        )
        self.assertEqual(by["spot_brent"]["status"], "current")

    def test_stale_and_missing_spot(self):
        payload = dc.prepare(
            {"nyh_diesel": daily([4.0], "2026-10-01")}, {}, date(2026, 11, 13)
        )
        by = {v["id"]: v for v in payload["variants"]}
        self.assertEqual(by["spot_brent"]["status"], "unavailable")
        self.assertEqual(by["spot_brent"]["reason"], "EIA spot series missing")
        self.assertEqual(dc.status_of("2026-10-01", date(2026, 11, 13)), "stale")


class BarSpanReaderTests(unittest.TestCase):
    def test_missing_ibkr_database_is_no_data_and_never_created(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        source = dict(products=dict(HO={}, BZ={}))
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch(
                "backend.markets.pricing.ibkr_futures.ibkr_source",
                return_value=(source, True),
            ),
        ):
            spans, reason = dc.bar_spans(tmp)
            self.assertEqual(spans, {})
            self.assertIn("No IBKR HO/BZ source", reason)
            self.assertEqual(
                list(Path(tmp).iterdir()), []
            )  # read-only: no ibkr.duckdb, no lock files


if __name__ == "__main__":
    unittest.main()
