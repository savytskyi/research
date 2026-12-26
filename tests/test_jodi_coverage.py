"""Volume-weighted JODI coverage gate (backend/common/jodi_coverage.py)."""

import json
from pathlib import Path
import unittest

import pandas as pd
from backend.analytics.market_signals.stats import z_score_to_rarity
from backend.common.jodi_coverage import jodi_coverage, reported_rows
from backend.common.stats import midpoint_percentile


def panel(rows):
    return pd.DataFrame(
        rows, index=pd.period_range("2025-01", periods=len(rows), freq="M")
    )


class JodiCoverageTests(unittest.TestCase):
    def test_missing_large_producer_fails_although_count_passes(self):
        # 20 small reporters plus one 1400 kb/d producer that misses the last month.
        base = {f"C{i}": 50.0 for i in range(20)}
        months = [dict(base, LY=1400.0) for _ in range(12)] + [
            dict(base, LY=float("nan"))
        ]
        gate = jodi_coverage(panel(months), 0.9, 0.97)
        last = gate.iloc[-1]
        self.assertGreaterEqual(last["count_ratio"], 0.9)
        self.assertAlmostEqual(last["volume_ratio"], 1000 / 2400)
        self.assertFalse(last["complete"])
        self.assertTrue(gate.iloc[-2]["complete"])

    def test_missing_small_reporter_passes(self):
        base = {f"C{i}": 1000.0 for i in range(20)}
        months = [dict(base, XS=5.0) for _ in range(12)] + [dict(base, XS=float("nan"))]
        self.assertTrue(jodi_coverage(panel(months), 0.9, 0.97).iloc[-1]["complete"])

    def test_long_silent_producers_are_reported_not_hidden(self):
        months = [dict(A=100.0, RU=float(9000 + i)) for i in range(3)] + [
            dict(A=100.0, RU=float("nan"))
        ] * 13
        gate = jodi_coverage(panel(months), 0.9, 0.97)
        last = gate.iloc[-1]
        # Out of the 12-month reference, so the gate passes, but the gap is explicit.
        self.assertTrue(last["complete"])
        self.assertEqual(last["nonreporting_countries"], "RU")
        self.assertEqual(last["nonreporting_volume"], 9001.0)
        self.assertEqual(gate.iloc[5]["nonreporting_countries"], "")

    def test_first_time_reporter_counts_at_its_own_volume(self):
        months = [dict(A=100.0)] * 3 + [dict(A=100.0, NEW=50.0)]
        self.assertEqual(
            jodi_coverage(panel(months), 0.9, 0.97).iloc[-1]["volume_ratio"], 1.0
        )


def test_shared_calculation_vectors():
    vectors = json.loads(
        Path(__file__).with_name("calculation_vectors.json").read_text()
    )
    for example in vectors["midpoint"]:
        assert (
            midpoint_percentile(example["value"], example["sample"])
            == example["expected"]
        )
    for example in vectors["rarity"]:
        assert abs(z_score_to_rarity(example["z"]) - example["expected"]) < 1e-12
    jodi = vectors["jodi"]
    frame = pd.DataFrame(jodi["reports"], index=jodi["periods"])
    gate = jodi_coverage(frame, 0.9, 0.97)
    columns = [
        "reporting",
        "reference",
        "count_ratio",
        "volume_ratio",
        "complete",
        "nonreporting_volume",
        "nonreporting_countries",
    ]
    assert gate[columns].values.tolist() == jodi["expected"]


def test_last_finite_country_report_keeps_its_assessment():
    frame = pd.DataFrame(
        [
            ("2024-01", "AA", 10, 1),
            ("2024-01", "AA", 12, 3),
            ("2024-01", "AA", " ", 1),
            ("2024-01", "AA", float("inf"), 1),
            ("2024-01", "BB", 0, None),
            ("2024-13", "CC", 9, 1),
        ],
        columns=["TIME_PERIOD", "REF_AREA", "OBS_VALUE", "ASSESSMENT_CODE"],
    )
    actual = reported_rows(frame)
    assert actual["OBS_VALUE"].tolist() == [12, 0]
    assert actual.iloc[0]["ASSESSMENT_CODE"] == 3


if __name__ == "__main__":
    unittest.main()
