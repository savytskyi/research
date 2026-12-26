import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.collectors.asian_oil.adapter import load
from backend.collectors.asian_oil.parsers import nbs, ppac_scanned_demand, japan
from backend.collectors.asian_oil.providers import (
    paj,
    knoc,
    discover_paj,
    discover_knoc,
)
from backend.collectors.asian_oil.prepare import (
    indicators,
    coverage,
    comparisons,
    prepare,
)
from backend.collectors.asian_oil.sync import sync, sha, VERSION, locked
from backend.collectors.asian_oil.sources import NBS
from backend.collectors.asian_oil.validate import validate_payload, validate


def weekly():
    return b"""<h1>- ALL Japan -</h1>Current Week 27/Sep/2026 - 03/Oct
    <table><tr><td>Crude Input(KL)</td><td>200</td><td>100</td><td>100%</td></tr>
    <tr><td>Util. Rate against BPSD</td><td>84.2%</td><td>86.5%</td><td>-2.3%</td></tr>
    <tr><td>Util. Rate against BPCD</td><td>75.9%</td><td>77.9%</td><td>-2%</td></tr>
    <tr><td>Crude Oil</td><td>10,000</td><td>11,000</td><td>-9%</td></tr>
    <tr><td>Gasoline</td><td>kl</td><td>n.a.</td><td>n.a.</td><td>n.a.</td></tr></table>"""


def lineage(rows, source, url):
    for r in rows:
        r.update(source_url=url, raw_sha256="a" * 64)
    return dict(schema_version=1, source=source, records=rows)


class AsianExtensionsTests(unittest.TestCase):
    def test_validation_waits_for_committed_collector_generation(self):
        import threading

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = lineage(
                paj(weekly()),
                "PAJ",
                "https://stats.paj.gr.jp/en/pub/current_en_n2.html",
            )
            content = json.dumps(payload).encode()
            path = root / "data/clean/asian_oil/paj.json"
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
            state = {
                "sources": {"paj": {"clean_sha256": sha(content), "documents": {}}}
            }
            statepath = root / "state/asian_oil.json"
            statepath.parent.mkdir(parents=True)
            statepath.write_text(json.dumps(state))
            started = threading.Event()
            finished = threading.Event()
            result = []

            def check():
                started.set()
                try:
                    result.extend(validate(root))
                finally:
                    finished.set()

            with locked(root):
                path.write_bytes(b"writer has not committed yet")
                thread = threading.Thread(target=check)
                thread.start()
                self.assertTrue(started.wait(60))
                self.assertFalse(finished.wait(0.03))
                path.write_bytes(content)
            thread.join()
            self.assertTrue(finished.is_set())
            self.assertEqual(result, [])

    def test_meti_transitional_codes_exclude_fiscal_and_annual_rows(self):
        from openpyxl import Workbook

        w = Workbook()
        w.remove(w.active)
        for name in ("(1)", "(3)", "(4)", "(5)", "(6)", "(7)", "(8)", "(9)"):
            sh = w.create_sheet(name)
            for _ in range(8):
                sh.append([None] * 19)
            sh.cell(4, 3, "Year,Quarter and Month")
            columns = (
                {3: "生産", 4: "輸入", 6: "精製業者", 12: "在庫合計"}
                if name == "(1)"
                else {3: "生産", 4: "輸入", 5: "国内向販売", 6: "輸出", 7: "在庫合計"}
            )
            for col, label in columns.items():
                sh.cell(4, col + 1, label)
                sh.cell(8, col + 1, "kl")
            sh.append([2020000000, None, "C.Y.2020", 999, 999, 999, 999, 999])
            sh.append([2020100000, None, "F.Y.2020", 999, 999, 999, 999, 999])
            sh.append(
                [
                    2020001212,
                    None,
                    "Dec.2020",
                    10,
                    20,
                    30,
                    40,
                    50,
                    None,
                    None,
                    None,
                    None,
                    60,
                ]
            )
        buf = io.BytesIO()
        w.save(buf)
        rows = japan(buf.getvalue())
        self.assertEqual(len(rows), 39)
        self.assertEqual({r["period"] for r in rows}, {"2020-12"})
        self.assertEqual(
            next(r["value"] for r in rows if r["metric"] == "throughput"), 40
        )
        w["(1)"].cell(11, 1, 2020001111)
        buf = io.BytesIO()
        w.save(buf)
        with self.assertRaisesRegex(ValueError, "time code"):
            japan(buf.getvalue())

    def test_paj_weekly_scopes_missing_stocks_and_percentage_points(self):
        rows = paj(weekly())
        payload = lineage(
            rows, "PAJ", "https://stats.paj.gr.jp/en/pub/current_en_n2.html"
        )
        self.assertTrue(validate_payload(payload))
        self.assertEqual({r["period"] for r in rows}, {"2026-09-26", "2026-10-03"})
        self.assertEqual(
            {r["scope"] for r in rows if r["metric"] == "utilization"},
            {"paj:operable_bpsd", "paj:designed_bpcd"},
        )
        self.assertTrue(
            all(r["value"] is None for r in rows if r["product"] == "gasoline")
        )
        utilization = [r for r in rows if r["scope"] == "paj:operable_bpsd"]
        result = indicators(utilization, "utilization", "weekly")[-1]
        self.assertAlmostEqual(result["utilization_change_pp"], -2.3)
        self.assertIsNone(result["mom_pct"])
        self.assertEqual(coverage(utilization[::-1], "weekly")["missing_periods"], 0)
        series = list(load(json.dumps(payload).encode()))
        self.assertTrue(all(s.frequency == "weekly" for s, _ in series))
        self.assertTrue(all(s.metadata["personal_use_only"] for s, _ in series))
        with self.assertRaises(ValueError):
            paj(weekly().replace(b"03/Oct", b"04/Oct"))
        with self.assertRaises(ValueError):
            paj(b"<html>Please accept terms</html>")

    def test_knoc_annual_units_missing_values_and_calendar_gaps(self):
        data = "년,휘발유,등유,경유,납사,항공유,LPG,합계\n2023,10,2,30,4,5,6,100\n2025,12,,36,4,5,6,120\n".encode(
            "cp949"
        )
        rows = knoc(data)
        payload = lineage(
            rows,
            "KNOC",
            "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=test",
        )
        self.assertTrue(validate_payload(payload))
        self.assertEqual(rows[0]["original_unit"], "천Bbl")
        self.assertEqual(rows[0]["unit"], "kb")
        self.assertEqual(rows[0]["period_start"], "2023-01-01")
        gasoline = [r for r in rows if r["product"] == "gasoline"]
        self.assertEqual(coverage(gasoline, "annual")["missing_periods"], 1)
        self.assertIsNone(indicators(gasoline, "consumption", "annual")[-1]["yoy"])
        self.assertTrue(
            all(s.frequency == "annual" for s, _ in load(json.dumps(payload).encode()))
        )
        monthly = dict(
            product="gasoline",
            metric="consumption",
            country="JP",
            frequency="monthly",
            points=[],
        )
        annual = dict(
            product="gasoline",
            metric="consumption",
            country="KR",
            frequency="annual",
            points=[],
        )
        self.assertEqual(comparisons([monthly, annual]), [])

    def test_discovery_rejects_unlicensed_or_terms_pages(self):
        self.assertEqual(
            len(
                discover_paj(
                    b'<a href="htmls/20261003_en_n2.html">Japan</a>',
                    "https://stats.paj.gr.jp/en/pub/index",
                )
            ),
            1,
        )
        with self.assertRaises(ValueError):
            discover_paj(b"<html>Agree</html>", "https://stats.paj.gr.jp/")
        html = (
            '<p>이용허락범위 제한 없음</p><script type="application/ld+json">'
            + json.dumps(
                {
                    "distribution": [
                        {
                            "contentUrl": "https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=1"
                        }
                    ]
                }
            )
            + "</script>"
        )
        self.assertEqual(discover_knoc(html.encode(), "")[0]["kind"], "knoc")
        with self.assertRaises(ValueError):
            discover_knoc(html.replace("제한 없음", "제한 있음").encode(), "")

    def test_nbs_imports_are_separate_from_processing_and_cumulative(self):
        html = b"""<title>Energy Production in August 2025</title><p>In August, crude oil production was 18 million tons. The import of crude oil stood at 50 million tons. From January to August, crude oil imports reached 300 million tons.</p><p>In August, the processing volume of crude oil was 59 million tons.</p>"""
        rows = nbs(html)
        self.assertEqual(
            [(r["metric"], r["value"]) for r in rows],
            [("production", 18), ("throughput", 59), ("imports", 50)],
        )
        ambiguous = html.replace(
            b"processing volume of crude oil", b"crude oil processing capacity"
        )
        rows = nbs(ambiguous)
        self.assertEqual({r["metric"] for r in rows}, {"production", "imports"})
        self.assertIn("capacity", rows[0]["omitted_metrics"][0])

    def test_weekly_seasonality_requires_five_iso_weeks(self):
        from datetime import date

        points = [
            dict(period=date.fromisocalendar(y, 20, 6).isoformat(), value=y - 2019)
            for y in range(2020, 2026)
        ]
        result = indicators(points, "stocks", "weekly")[-1]
        self.assertEqual(result["seasonal_average"], 3)
        self.assertEqual(result["seasonal_deviation"], 3)
        self.assertIsNone(
            indicators(points[1:], "stocks", "weekly")[-1]["seasonal_deviation"]
        )

    def test_native_frequencies_prepare_and_store(self):
        from backend.markets.energy.store import Store

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = {"sources": {}}
            rows = paj(weekly())
            payload = lineage(
                rows, "PAJ", "https://stats.paj.gr.jp/en/pub/current_en_n2.html"
            )
            content = json.dumps(payload).encode()
            path = root / "data/clean/asian_oil/paj.json"
            path.parent.mkdir(parents=True)
            path.write_bytes(content)
            state["sources"]["paj"] = {"clean_sha256": sha(content), "status": "ok"}
            result = prepare(root, state)
            self.assertEqual(result["combined_periods"], [])
            self.assertTrue(all(s["frequency"] == "weekly" for s in result["series"]))
            store = Store(root)
            try:
                self.assertTrue(store.ingest("PAJ", "test", load, path))
            finally:
                store.close()

    def test_cached_parser_upgrade_preserves_retrieval_time(self):
        url = NBS + "202509/t20250916_1.html"
        index = f'<script>var countPage = 1;</script><a href="{url}" title="Energy Production in August 2025">Report</a>'.encode()
        report = b"<title>Energy Production in August 2025</title><p>In August, crude oil production was 18 million tons.</p><p>In August, the processing volume of crude oil was 59 million tons.</p>"

        class HTTP:
            def get(self, u, headers=None):
                if u != NBS:
                    raise AssertionError("Cached upgrade must not download report")
                return index, 200, {}

        with tempfile.TemporaryDirectory() as folder:

            class Initial:
                def get(self, u, headers=None):
                    return (index if u == NBS else report), 200, {}

            root = Path(folder)
            sync(root, only=["nbs"], http=Initial())
            statepath = root / "state/asian_oil.json"
            state = json.loads(statepath.read_text())
            doc = next(iter(state["sources"]["nbs"]["documents"].values()))
            doc["parser_version"] = VERSION - 1
            doc["captured_at"] = "2025-09-17T00:00:00+00:00"
            doc.update(
                checked_day="2025-09-17", audit_month="2025-09", etag="original-etag"
            )
            state["sources"]["nbs"]["audit_month"] = "2025-09"
            statepath.write_text(json.dumps(state))
            self.assertEqual(sync(root, only=["nbs"], http=HTTP()), [])
            payload = json.loads((root / "data/clean/asian_oil/nbs.json").read_text())
            self.assertTrue(
                all(
                    r["retrieved_at"] == "2025-09-17T00:00:00+00:00"
                    for r in payload["records"]
                )
            )
            source = json.loads(statepath.read_text())["sources"]["nbs"]
            document = next(iter(source["documents"].values()))
            self.assertEqual(document["checked_day"], "2025-09-17")
            self.assertEqual(document["etag"], "original-etag")
            self.assertEqual(source["audit_month"], "2025-09")

    def test_nbs_energy_release_scrolled_off_first_index_page_is_not_a_layout_change(
        self,
    ):
        url = NBS + "202509/t20250916_1.html"
        index = f'<script>var countPage = 1;</script><a href="{url}" title="Energy Production in August 2025">Report</a>'.encode()
        later = f'<script>var countPage = 1;</script><a href="{NBS}202510/t20251020_2.html" title="Consumer Price Index in September 2025">CPI</a>'.encode()
        report = b"<title>Energy Production in August 2025</title><p>In August, crude oil production was 18 million tons.</p><p>In August, the processing volume of crude oil was 59 million tons.</p>"
        with tempfile.TemporaryDirectory() as folder:

            class Initial:
                def get(self, u, headers=None):
                    return (index if u == NBS else report), 200, {}

            class Later:
                requested = []

                def get(self, u, headers=None):
                    self.requested.append(u)
                    return (later if u == NBS else report), 200, {}

            root = Path(folder)
            self.assertEqual(sync(root, only=["nbs"], http=Initial()), [])
            statepath = root / "state/asian_oil.json"
            state = json.loads(statepath.read_text())
            next(iter(state["sources"]["nbs"]["documents"].values()))["checked_day"] = (
                "2025-09-17"
            )
            statepath.write_text(json.dumps(state))
            later_http = Later()
            self.assertEqual(sync(root, only=["nbs"], http=later_http), [])
            source = json.loads(statepath.read_text())["sources"]["nbs"]
            self.assertNotEqual(source["status"], "error")
            # The newest known energy release stays in the daily revision check.
            self.assertIn(url, later_http.requested)

            # A page with no release links at all is still a changed layout.
            class Broken:
                def get(self, u, headers=None):
                    return (
                        b"<script>var countPage = 1;</script><p>Maintenance</p>",
                        200,
                        {},
                    )

            self.assertEqual(sync(root, only=["nbs"], http=Broken()), ["nbs"])
            self.assertIn(
                "NBS release index changed",
                json.loads(statepath.read_text())["sources"]["nbs"]["detail"],
            )

    def test_tls_context_trusts_certifi_roots_and_host_bundle(self):
        import certifi, ssl
        from backend.collectors.asian_oil.sync import tls_context

        loaded = []
        real = ssl.create_default_context

        def spy(*a, **k):
            context = real(*a, **k)
            loaded.append(k.get("cafile"))
            return context

        with (
            tempfile.TemporaryDirectory() as folder,
            patch("backend.collectors.asian_oil.sync.ssl.create_default_context", spy),
        ):
            bundle = Path(folder) / "cert.pem"
            bundle.write_text(Path(certifi.where()).read_text())
            context = tls_context(str(bundle))
            self.assertEqual(loaded, [certifi.where()])
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertTrue(
                tls_context(str(Path(folder) / "missing.pem")).check_hostname
            )

    def test_scanned_table_reconciles_and_rejects_low_confidence(self):
        labels = [
            "LPG",
            "SKO",
            "HSD",
            "MS*",
            "Naphtha",
            "ATF",
            "Bitumen",
            "FO/LSHS",
            "Lubes+Greases",
            "LDO",
            "Pet.Coke",
            "Others*",
            "Total",
        ]
        words = [
            dict(
                text="POL CONSUMPTION REPORT-March 2026 Quantity in TMT",
                confidence=1,
                x=0.1,
                y=0.95,
                width=0.8,
                height=0.01,
            ),
            dict(text="2026", confidence=1, x=0.4, y=0.9, width=0.05, height=0.01),
        ]
        for i, label in enumerate(labels):
            words.extend(
                [
                    dict(
                        text=label,
                        confidence=1,
                        x=0.1,
                        y=0.8 - i * 0.03,
                        width=0.15,
                        height=0.01,
                    ),
                    dict(
                        text=str(12 if label == "Total" else 1),
                        confidence=1,
                        x=0.4,
                        y=0.8 - i * 0.03,
                        width=0.05,
                        height=0.01,
                    ),
                ]
            )
        # Inject the optional OCR module without requiring macOS on test hosts.
        import types

        module = types.ModuleType("backend.collectors.asian_oil.ocr")
        module.pages_ocr = lambda *_: [(9, words)]
        with patch.dict("sys.modules", {"backend.collectors.asian_oil.ocr": module}):
            self.assertEqual(len(ppac_scanned_demand(b"pdf")), 13)
            words[-1]["text"] = "100"
            with self.assertRaisesRegex(ValueError, "reconcile"):
                ppac_scanned_demand(b"pdf")
            words[-1]["text"] = "12"
            words[-1]["confidence"] = 0.5
            with self.assertRaisesRegex(ValueError, "confidence"):
                ppac_scanned_demand(b"pdf")


if __name__ == "__main__":
    unittest.main()
