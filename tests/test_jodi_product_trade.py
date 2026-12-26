from pathlib import Path
import sys
import unittest

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "jodi"))
from backend.collectors.jodi import product_trade


def frame(rows):
    columns = [
        "REF_AREA",
        "TIME_PERIOD",
        "ENERGY_PRODUCT",
        "FLOW_BREAKDOWN",
        "UNIT_MEASURE",
        "OBS_VALUE",
        "ASSESSMENT_CODE",
        "SOURCE_YEAR_FILE",
    ]
    return pd.DataFrame(rows, columns=columns)


def every_pair(value="1"):
    return [
        ["US", "2026-08", p, f, "KBD", value, 1, 2026]
        for p in product_trade.PRODUCTS
        for f in product_trade.FLOWS
    ]


class ProductTradeExtractTests(unittest.TestCase):
    def test_keeps_kbd_trade_rows_and_leaves_dashes_missing(self):
        rows = every_pair() + [
            ["FR", "2026-08", "TOTPRODS", "TOTIMPSB", "KBD", "-", 3, 2026],
            ["FR", "2026-08", "TOTPRODS", "TOTIMPSB", "KBBL", "31", 1, 2026],
            ["FR", "2026-08", "TOTPRODS", "TOTDEMO", "KBD", "5", 1, 2026],
            ["FR", "2026-08", "TOTPRODS", "TOTEXPSB", "KBD", "0", 1, 2026],
        ]
        out = product_trade.select(frame(rows))
        self.assertEqual(set(out["UNIT_MEASURE"]), {"KBD"})
        self.assertEqual(set(out["FLOW_BREAKDOWN"]), {"TOTIMPSB", "TOTEXPSB"})
        fr = out[out["REF_AREA"] == "FR"].set_index("FLOW_BREAKDOWN")["OBS_VALUE"]
        self.assertTrue(pd.isna(fr["TOTIMPSB"]))
        self.assertEqual(fr["TOTEXPSB"], 0)
        self.assertEqual(len(out), len(every_pair()) + 2)

    def test_fails_when_a_product_flow_pair_is_absent(self):
        rows = [
            r for r in every_pair() if not (r[2] == "JETKERO" and r[3] == "TOTEXPSB")
        ]
        with self.assertRaises(SystemExit):
            product_trade.select(frame(rows))


if __name__ == "__main__":
    unittest.main()
