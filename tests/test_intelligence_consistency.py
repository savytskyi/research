"""Consistency of user-facing numbers and declared methodology across the intelligence engines."""

from pathlib import Path
import json
import re
import unittest

from backend.analytics.inventory_intel import analysis as inventory
from backend.analytics.market_signals import classify
from backend.analytics.market_signals import config as signal_config
from backend.analytics.market_signals.engine import _fmt
from backend.analytics.supply_demand import analysis as supply_demand

ROOT = Path(__file__).resolve().parents[1]
SCIENTIFIC = re.compile(r"\d(?:\.\d+)?e[-+]\d+", re.I)


class NumberFormattingTests(unittest.TestCase):
    def test_fmt_number_never_uses_scientific_notation(self):
        cases = {
            -31870.4: "-31,870",
            11620.0: "11,620",
            2.5: "2.50",
            0.5: "0.5",
            0.0042: "0.0042",
            -0.000123: "-0.000123",
            1e-9: "0",
            0.0: "0",
            123456.7: "123,457",
        }
        for value, text in cases.items():
            self.assertEqual(classify.fmt_number(value), text, value)
            self.assertNotRegex(classify.fmt_number(value), SCIENTIFIC)
        self.assertEqual(classify.fmt_number(11620.0, signed=True), "+11,620")
        self.assertEqual(classify.fmt_number(1e-9, signed=True), "0")
        self.assertEqual(_fmt(0.00001234, "kb"), "0.000012 kb")  # at most 6 decimals

    def test_inventory_rationale_quotes_the_deviation_plainly(self):
        cfg = signal_config.load(ROOT)
        record = dict(
            previous=dict(available=True, change=-32435.0),
            seasonal_change=dict(available=True, z=-2.0, deviation=-31870.4),
            change_distribution=dict(available=True, robust_z=2.5),
            level_distribution=dict(available=False),
            seasonal_level=dict(available=False),
        )
        result = classify.direction(
            record,
            cfg.profiles["inventory"],
            dict(unit="kb", product="crude"),
            "crude_oil",
            cfg.scoring,
        )
        self.assertEqual(result["direction"], "bullish")
        self.assertIn("(deviation -31,870 kb)", result["rationale"])
        self.assertNotRegex(result["rationale"], SCIENTIFIC)


class MethodologyTests(unittest.TestCase):
    def test_inventory_tightness_declares_editorial_weights(self):
        cfg = json.loads((ROOT / "config/inventory_intel.json").read_text())
        m = inventory.methodology(cfg["thresholds"])
        self.assertEqual(
            (m["id"], m["layer"], m["calibration"]),
            ("inventory_tightness", "interpretation", "editorial"),
        )
        self.assertEqual(m["weights"]["metrics"], inventory.TIGHTNESS_WEIGHTS)
        self.assertEqual(m["weights"]["signals"], inventory.SIGNAL_WEIGHTS)
        self.assertIn("not fitted to prices", m["note"])
        self.assertTrue(
            all(
                m[k]
                for k in ("scope", "horizon", "window", "thresholds", "documentation")
            )
        )

    def test_supply_demand_declares_editorial_thresholds_and_direction_vs_state(self):
        cfg = json.loads((ROOT / "config/supply_demand.json").read_text())
        m = supply_demand.methodology(cfg["thresholds"])
        self.assertEqual(
            (m["id"], m["calibration"]), ("sd_balance_direction", "editorial")
        )
        self.assertIn(
            f"{cfg['thresholds']['direction_min_kbd']} kb/d", m["thresholds"][0]
        )
        self.assertIn("can legitimately differ", m["note"])


if __name__ == "__main__":
    unittest.main()
