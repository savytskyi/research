"""Synthetic schema cases; not proof of successful live EU source collection."""

import unittest
from backend.analytics.tanker_activity.sanctions import parse_eu

HTML = b"""<html><p>02014R0833 Regulation No 833/2014 Article 3s</p><p>ANNEX XLI</p><p>See ANNEX XLII</p>
<table><tr><td>9270555</td></tr></table><p>ANNEX XLII</p>
<table><tr><td>No.</td><td>Name of vessel</td><td>IMO number</td><td>Date of listing</td></tr>
<tr><td>1.</td><td>SYNTHETIC</td><td>9628025</td><td>1.1.2026</td></tr></table></html>"""


class EUVesselsTests(unittest.TestCase):
    def test_exact_annex_and_column_only(self):
        entries = parse_eu(HTML)
        self.assertEqual(["9628025"], [e["imo"] for e in entries])
        self.assertEqual("833/2014:XLII:1.", entries[0]["reference_id"])

    def test_missing_annex_challenge_invalid_identifier(self):
        for content in (
            b"<html>Verify you are human</html>",
            HTML.replace(b"ANNEX XLII</p>", b"ANNEX XLI</p>"),
            HTML.replace(b"9628025", b"9628026"),
            HTML.replace(b"IMO number", b"Identifier"),
            HTML.replace(b"ANNEX XLII</p>", b"ANNEX XLII</p><p>ANNEX XLIII</p>"),
        ):
            with self.assertRaises(ValueError):
                parse_eu(content)

    def test_partial_table_and_duplicate_rejected(self):
        with self.assertRaises(ValueError):
            parse_eu(HTML.replace(b"<td>1.1.2026</td>", b""))
        row = b"<tr><td>2.</td><td>ALIAS</td><td>9628025</td><td>1.1.2026</td></tr>"
        with self.assertRaises(ValueError):
            parse_eu(HTML.replace(b"</table></html>", row + b"</table></html>"))


if __name__ == "__main__":
    unittest.main()
