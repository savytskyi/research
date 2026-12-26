import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.collectors.asian_oil.parsers import (
    record,
    nbs,
    japan,
    ppac_demand_text,
    ppac_supply_text,
)
from backend.collectors.asian_oil.prepare import (
    indicators,
    prepare,
    comparisons,
    coverage,
)
from backend.collectors.asian_oil.sync import (
    sync,
    sha,
    document_valid,
    PublicRedirects,
    PublicHTTP,
)
from backend.collectors.asian_oil.sources import NBS
from backend.collectors.asian_oil.validate import validate_payload, validate
from backend.collectors.asian_oil.adapter import load


def release(month="August", year=2025, production=18):
    return (
        f"<title>Energy Production in {month} {year}</title>"
        f"<p>In {month}, crude oil production was {production} million tons, up 2.0% year on year.</p>"
        f"<p>In {month}, the processing volume of crude oil was 59 million tons.</p>"
        "<p>From January to August, crude oil production was 100 million tons.</p>"
    ).encode()


class AsianOilTests(unittest.TestCase):
    def test_null_coverage_ages_from_last_reported_value(self):
        points = [
            dict(period="2025-01", period_end="2025-01-31", value=0),
            dict(period="2025-03", period_end="2025-03-31", value=None),
        ]
        result = coverage(points)
        self.assertEqual(result["observations"], 1)
        self.assertEqual(result["missing_months"], 2)
        self.assertEqual(result["latest_reported_period"], "2025-01")
        self.assertIsNone(coverage(points[1:])["latest_age_days"])

    def test_malformed_snapshots_fail_with_validation_errors(self):
        for payload in ([], {"schema_version": 1, "records": [{}]}):
            with self.assertRaises(ValueError):
                validate_payload(payload)
        row = record(
            "NBS",
            "CN",
            "crude",
            "production",
            "2025-07",
            18,
            "million tons",
            "Official production",
        )
        row.update(source_url=NBS, raw_sha256="a" * 64)
        payload = dict(schema_version=1, source="NBS", records=[row])
        for field, value in [
            ("value", "18"),
            ("raw_sha256", "z" * 64),
            ("source_url", "https://other.example/report"),
        ]:
            with self.assertRaises(ValueError):
                validate_payload({**payload, "records": [{**row, field: value}]})

    def test_redirects_check_destination_before_following(self):
        from urllib.request import Request
        from urllib.robotparser import RobotFileParser

        rules = RobotFileParser()
        rules.parse(["User-agent: *", "Disallow: /private"])
        handler = PublicRedirects({"www.stats.gov.cn": rules})
        request = Request(NBS)
        for target in (
            "https://other.example/a",
            "http://www.stats.gov.cn/a",
            "https://www.stats.gov.cn/private/a",
        ):
            with self.assertRaises(PermissionError):
                handler.redirect_request(request, None, 302, "Found", {}, target)
        http = PublicHTTP()
        with patch.object(
            http, "_get", return_value=(b"<html>Robot challenge</html>", 200, {})
        ):
            with self.assertRaises(PermissionError):
                http.get(NBS)

    def test_truncated_download_is_rejected(self):
        from unittest.mock import MagicMock

        reply = MagicMock(url=NBS, status=200, headers={"Content-Length": "10"})
        reply.__enter__.return_value = reply
        reply.read.return_value = b"%PDF-"
        http = PublicHTTP()
        http.opener = MagicMock()
        http.opener.open.return_value = reply
        with self.assertRaisesRegex(ConnectionError, "5 of 10 bytes"):
            http._get(NBS, {})
        http.last_request = 0
        reply.read.return_value = b"%PDF-%%EOF"
        self.assertEqual(http._get(NBS, {})[0], b"%PDF-%%EOF")

    def test_truncated_pdf_is_not_reusable_evidence(self):
        from backend.collectors.asian_oil.sync import supported_container

        self.assertFalse(supported_container("ppac_demand", b"%PDF-1.7 cut"))
        self.assertTrue(supported_container("ppac_demand", b"%PDF-1.7 ok\n%%EOF\n"))

    def test_discovery_queue_survives_interrupted_document_request(self):
        url = NBS + "202509/t20250916_1.html"
        index = f'<script>var countPage = 1;</script><a href="{url}" title="Energy Production in August 2025">Report</a>'.encode()

        class HTTP:
            def get(self, u, headers=None):
                if u == NBS:
                    return index, 200, {}
                raise KeyboardInterrupt()

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(KeyboardInterrupt):
                sync(folder, only=["nbs"], http=HTTP())
            state = json.loads((Path(folder) / "state/asian_oil.json").read_text())
            self.assertEqual(state["sources"]["nbs"]["queue"][0]["url"], url)

    def test_small_budget_advances_history_before_daily_refresh(self):
        urls = [NBS + f"202509/t20250916_{i}.html" for i in range(3)]
        index = (
            "<script>var countPage = 1;</script>"
            + "".join(
                f'<a href="{u}" title="Energy Production in August 2025">Report</a>'
                for u in urls
            )
        ).encode()

        class HTTP:
            calls = []

            def get(self, u, headers=None):
                if u == NBS:
                    return index, 200, {}
                self.calls.append(u)
                return release(), 200, {}

        with tempfile.TemporaryDirectory() as folder:
            http = HTTP()
            sync(folder, only=["nbs"], budget=1, http=http)
            self.assertEqual(http.calls, [urls[-1]])

    def test_sync_all_registers_collection_and_validation_before_normalization(self):
        from backend.orchestration.tiers import DAILY

        steps = [step.script for step in DAILY.collection]
        self.assertLess(
            steps.index("asian_oil/sync.py"), steps.index("asian_oil/validate.py")
        )
        from backend.markets.energy.adapters import datasets

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "data/clean/asian_oil/ppac.json"
            path.parent.mkdir(parents=True)
            path.write_text("{}")
            registered = datasets(Path(folder), sources={"PPAC"})
            self.assertEqual(len(registered), 1)
            self.assertEqual(
                registered[0].dependencies,
                ("asian_oil/sync.py", "asian_oil/validate.py"),
            )

    def test_meti_empty_page_is_not_a_terminal_marker(self):
        from backend.collectors.asian_oil.sources import METI

        first = b'<span class="stat-paginate-last" data-page="3"></span>'
        report = {
            "url": "https://www.e-stat.go.jp/stat-search/file-download?statInfId=1&fileKind=0",
            "kind": "meti",
            "title": "History",
        }

        class HTTP:
            def get(self, u, headers=None):
                return (
                    (first if u == METI else b"<html>Temporary challenge</html>"),
                    200,
                    {},
                )

        with (
            tempfile.TemporaryDirectory() as folder,
            patch(
                "backend.collectors.asian_oil.sync.discover_meti",
                side_effect=lambda b: [report] if b == first else [],
            ),
        ):
            self.assertEqual(
                sync(folder, only=["meti"], pages=2, http=HTTP()), ["meti"]
            )
            state = json.loads((Path(folder) / "state/asian_oil.json").read_text())
            self.assertFalse(state["sources"]["meti"].get("discovery_complete", False))

    def test_partial_preparation_retains_provider_and_publishes_healthy_revision(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = {"sources": {}}

            def commit(name, source, country, value):
                row = record(
                    source,
                    country,
                    "crude",
                    "throughput",
                    "2025-07",
                    value,
                    "MMT" if source == "PPAC" else "million tons",
                    "Official refinery input",
                )
                row.update(
                    source_url=NBS if source == "NBS" else "https://ppac.gov.in/",
                    raw_sha256="a" * 64,
                )
                content = json.dumps(
                    dict(schema_version=1, source=source, records=[row])
                ).encode()
                path = root / f"data/clean/asian_oil/{name}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                state["sources"][name] = {"clean_sha256": sha(content), "status": "ok"}

            commit("ppac", "PPAC", "IN", 20)
            commit("nbs", "NBS", "CN", 50)
            prepare(root, state)
            (root / "data/clean/asian_oil/ppac.json").write_bytes(b"corrupt")
            commit("nbs", "NBS", "CN", 60)
            result = prepare(root, state)
            self.assertEqual(state["publication"]["status"], "partial")
            self.assertEqual(
                {s["source"]: s["points"][-1]["value"] for s in result["series"]},
                {"PPAC": 20000, "NBS": 60},
            )
            self.assertEqual(
                next(s for s in result["series"] if s["source"] == "PPAC")[
                    "poll_status"
                ],
                "error",
            )

    def test_nbs_monthly_excludes_cumulative_and_retains_published_growth(self):
        rows = nbs(release())
        self.assertEqual(
            [(r["metric"], r["value"]) for r in rows],
            [("production", 18), ("throughput", 59)],
        )
        self.assertEqual(rows[0]["published_yoy_pct"], 2)
        self.assertEqual(
            nbs(
                release().replace(
                    b"processing volume of crude oil", b"crude processing volume"
                )
            )[1]["value"],
            59,
        )
        with self.assertRaises(ValueError):
            nbs(
                release()
                + b"<p>In August, crude oil production was 20 million tons.</p>"
            )

    def test_combined_january_february_is_never_split(self):
        b = b"<title>Energy Production from January to February 2025</title><p>From January to February, crude oil production was 35 million tons.</p><p>From January to February, the processing volume of crude oil was 120 million tons.</p>"
        rows = nbs(b)
        self.assertEqual(rows[0]["period_start"], "2025-01-01")
        for r in rows:
            r.update(source_url=NBS, raw_sha256="a" * 64)
        payload = dict(schema_version=1, source="NBS", records=rows)
        self.assertTrue(validate_payload(payload))
        self.assertEqual(list(load(json.dumps(payload).encode())), [])

    def test_nbs_same_paragraph_never_substitutes_cumulative_or_monthly_growth(self):
        december = (
            b"<title>Energy Production in December 2024</title>"
            b"<p>The growth rate of crude petroleum oil production accelerated. In December, "
            b"17.90 million tons of crude petroleum oil were produced by industrial enterprises above the designated size, "
            b"up by 1.4 percent year on year. The import of crude petroleum oil stood at 47.84 million tons.</p>"
            b"<p>Crude petroleum oil production remained steady. In December, 59.35 million tons of crude petroleum oil "
            b"were processed by industrial enterprises above the designated size, up by 0.6 percent year on year. "
            b"In 2024, 708.43 million tons of crude petroleum oil were processed.</p>"
        )
        self.assertEqual(
            [(r["metric"], r["value"]) for r in nbs(december)],
            [("production", 17.9), ("throughput", 59.35), ("imports", 47.84)],
        )
        mixed = release().replace(
            b"crude oil production was 18 million tons, up 2.0% year on year.",
            b"crude oil production grew steadily. From January to August, crude oil production was 144 million tons.",
        )
        with self.assertRaisesRegex(ValueError, "production"):
            nbs(mixed)
        valid = release().replace(
            b"up 2.0% year on year.",
            b"up 2.0% year on year. From January to August, crude oil production was 144 million tons, up 5% year on year.",
        )
        self.assertEqual(nbs(valid)[0]["value"], 18)
        self.assertEqual(nbs(valid)[0]["published_yoy_pct"], 2)
        self.assertIsNone(
            nbs(release().replace(b"year on year", b"month on month"))[0][
                "published_yoy_pct"
            ]
        )
        yearly = release().replace(
            b"up 2.0% year on year", b"a year-on-year decrease of 2.0%"
        )
        self.assertEqual(nbs(yearly)[0]["published_yoy_pct"], -2)

    def test_monthly_and_combined_dates_require_full_calendar_intervals(self):
        row = record(
            "NBS",
            "CN",
            "crude",
            "production",
            "2025-02",
            18,
            "million tons",
            "Official production",
        )
        row.update(source_url=NBS, raw_sha256="a" * 64)
        payload = dict(schema_version=1, source="NBS", records=[row])
        self.assertTrue(validate_payload(payload))
        row["period_start"] = "2025-02-15"
        with self.assertRaises(ValueError):
            validate_payload(payload)
        row.update(period_start="2025-02-01", period_end="2025-02-27")
        with self.assertRaises(ValueError):
            validate_payload(payload)
        row.update(
            period_start="2024-01-01",
            period_end="2025-02-28",
            period_kind="jan_feb_combined",
        )
        with self.assertRaises(ValueError):
            validate_payload(payload)

    def test_ppac_units_rounding_and_missing_summary_fails(self):
        text = "August 2025. " + " ".join(
            f"{name} during August 2025 with a volume of {v} {unit}."
            for name, v, unit in [
                ("The consumption of petroleum products", 20, "MMT"),
                ("MS (Petrol) consumption", 3, "MMT"),
                ("HSD (Diesel) consumption", 7, "MMT"),
                ("ATF consumption", 800, "TMT"),
            ]
        )
        rows = ppac_demand_text(text)
        self.assertEqual(rows[0]["value"], 20000)
        self.assertEqual(rows[0]["original_value"], 20)
        self.assertEqual(rows[-1]["value"], 800)
        self.assertEqual(
            ppac_demand_text(text.replace("20 MMT", "19. 92 MMT"))[0]["value"], 19920
        )
        alternate = text.replace(
            "The consumption of petroleum products during August 2025 with a volume of 20 MMT",
            "In August 2025, India's petroleum product consumption reached 20 million metric tonnes (MMT)",
        )
        alternate = alternate.replace(
            "MS (Petrol) consumption during August 2025 with a volume of",
            "Petrol (MS) consumption for Aug 2025 was",
        )
        alternate = alternate.replace(
            "ATF consumption during August 2025 with a volume of",
            "ATF (Aviation Turbine Fuel) consumption for Aug 2025 was",
        )
        alternate = alternate.replace(
            "HSD (Diesel) consumption during August 2025",
            "HSD (Diesel) consumption during Aug ust 202 5",
        )
        self.assertEqual(len(ppac_demand_text(alternate)), 4)
        with self.assertRaises(ValueError):
            ppac_demand_text("August 2025. Cumulative consumption 200 MMT.")

    def test_supply_current_month_not_fiscal_year(self):
        text = "July 2025\nIndigenous crude oil and condensate production during July 2025 was 2.4 MMT\nTotal Crude oil processed during July 2025 was 20 MMT\n"
        for title, lines in [
            ("3 Import of Crude oil", "Crude Oil 17000 65000"),
            ("4 Import of Petroleum products", "MS/ Petrol 50 500"),
            ("5 Export of Petroleum products", "MS 100 1000"),
        ]:
            text += f"Table {title}\nThousand Metric Tonnes\nJuly 2025 April-July 2025\n{lines}\n"
        rows = ppac_supply_text(text)
        self.assertEqual(
            next(
                r["value"]
                for r in rows
                if r["product"] == "crude" and r["metric"] == "imports"
            ),
            17000,
        )
        self.assertEqual(
            next(r["value"] for r in rows if r["metric"] == "throughput"), 20000
        )
        partial = ppac_supply_text(
            text.replace("July 2025 April-July 2025", "July 2024 April-July 2025")
        )
        self.assertEqual({r["metric"] for r in partial}, {"production", "throughput"})
        self.assertEqual(len(partial[0]["omitted_metrics"]), 3)

    def test_ppac_april_single_column_and_conflicting_trade_dates(self):
        text = (
            "April 2025\nIndigenous crude oil and condensate production during April 2025 was 2.4 MMT\n"
            "Total Crude oil processed during April 2025 was 20 MMT\n"
        )
        for title, line in [
            ("3 Import of Crude oil", "Crude Oil 21231"),
            ("4 Import of Petroleum products", "MS/ Petrol 0.001"),
            ("5 Export of Petroleum products", "MS 1222"),
        ]:
            text += f"Table {title}\nThousand Metric Tonnes\nApril 2025 (P)\n{line}\n"
        rows = ppac_supply_text(text)
        self.assertEqual(
            next(r["value"] for r in rows if r["metric"] == "exports"), 1222
        )
        self.assertEqual(
            next(
                r["value"]
                for r in rows
                if r["product"] == "gasoline" and r["metric"] == "imports"
            ),
            0.001,
        )
        # A lone value in later months might be cumulative, so reject it.
        with self.assertRaises(ValueError):
            ppac_supply_text(text.replace("April", "May"))
        with self.assertRaises(ValueError):
            ppac_supply_text(
                text.replace(
                    "April 2025 (P)", "April 2025 (P) April to April FY 2025-26"
                )
            )
        conflicting = text.replace("April 2025 (P)\nMS 1222", "April 2024 (P)\nMS 1222")
        partial = ppac_supply_text(conflicting)
        self.assertFalse(any(r["metric"] == "exports" for r in partial))
        self.assertIn("month mismatch", partial[0]["omitted_metrics"][0])

    def test_ppac_historical_runs_use_current_month_not_cumulative(self):
        text = "March 2023\nTable-1; High Sulphur crude oil processed as percentage of total crude oil processed\nMarch April – March\n2021-22 2022-23 (P) 2021-22 2022-23 (P)\nQty. in MMT\nTotal crude processed 22.3 23.0 241.7 255.2\n"
        for title, line in [
            ("3 Import of Crude oil", "Crude Oil 20729 232561"),
            ("4 Import of Petroleum products", "MS/ Petrol 0.001 1069"),
            ("5 Export of Petroleum products", "MS 1200 14000"),
        ]:
            text += f"Table {title}\nThousand Metric Tonnes\nMarch 2023 April-March 2023\n{line}\n"
        rows = ppac_supply_text(text)
        self.assertEqual(
            next(r["original_value"] for r in rows if r["metric"] == "throughput"), 23
        )
        invalid = ppac_supply_text(
            text.replace(
                "2021-22 2022-23 (P) 2021-22 2022-23",
                "2022-23 2021-22 (P) 2021-22 2022-23",
            )
        )
        self.assertFalse(any(r["metric"] == "throughput" for r in invalid))

    def test_calendar_windows_and_five_year_seasonal_baseline(self):
        points = [
            dict(period="2024-01", value=10),
            dict(period="2024-03", value=15),
            dict(period="2025-01", value=12),
        ]
        result = indicators(points, "consumption")
        self.assertIsNone(result[1]["mom"])
        self.assertIsNone(result[1]["ma3"])
        self.assertEqual(result[-1]["yoy_pct"], 20)
        stocks = [
            dict(period=f"{year}-07", value=year - 2019) for year in range(2020, 2026)
        ]
        last = indicators(stocks, "stocks")[-1]
        self.assertEqual(last["seasonal_average"], 3)
        self.assertEqual(last["seasonal_deviation"], 3)
        self.assertIsNone(indicators(stocks[1:], "stocks")[-1]["seasonal_deviation"])

    def test_comparisons_require_common_period_and_keep_units_separate(self):
        def series(country, unit, months):
            return dict(
                id=country,
                country=country,
                source=country,
                scope=country,
                unit=unit,
                definition="Separate survey",
                product="crude",
                metric="throughput",
                points=indicators(
                    [dict(period=p, value=10) for p in months], "throughput"
                ),
            )

        rows = [
            series("IN", "kt", ["2025-01", "2025-02"]),
            series("JP", "m3 oil", ["2025-01", "2025-03"]),
        ]
        result = comparisons(rows)
        self.assertEqual(result[0]["period"], "2025-01")
        self.assertEqual([r["unit"] for r in result[0]["rows"]], ["kt", "m3 oil"])
        self.assertFalse(result[0]["complete_region"])
        self.assertEqual(
            comparisons([rows[0], series("JP", "m3 oil", ["2025-03"])]), []
        )

    def test_conditional_304_requires_good_raw_and_clean_documents(self):
        url = NBS + "202509/t20250916_1.html"
        index = f'<script>var countPage = 1;</script><a href="{url}" title="Energy Production in August 2025">Report</a>'.encode()

        class HTTP:
            cached = False
            headers = None

            def get(self, u, headers=None):
                if u == NBS:
                    return index, 200, {}
                self.headers = headers
                return (
                    (b"", 304, {}) if self.cached else (release(), 200, {"ETag": "v1"})
                )

        http = HTTP()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sync(root, only=["nbs"], http=http)
            state_path = root / "state/asian_oil.json"
            state = json.loads(state_path.read_text())
            source = state["sources"]["nbs"]
            doc = next(iter(source["documents"].values()))
            doc["checked_day"] = "2020-01-01"
            state_path.write_text(json.dumps(state))
            before = (root / "data/clean/asian_oil/nbs.json").read_bytes()
            http.cached = True
            self.assertEqual(sync(root, only=["nbs"], http=http), [])
            self.assertEqual(http.headers, {"If-None-Match": "v1"})
            self.assertEqual(
                (root / "data/clean/asian_oil/nbs.json").read_bytes(), before
            )

    def test_independent_provider_failure_keeps_verified_sibling(self):
        url = NBS + "202509/t20250916_1.html"
        index = f'<script>var countPage = 1;</script><a href="{url}" title="Energy Production in August 2025">Report</a>'.encode()

        class HTTP:
            def get(self, u, headers=None):
                if "ppac" in u:
                    raise OSError("provider offline")
                return (index, 200, {}) if u == NBS else (release(), 200, {})

        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(sync(folder, only=["ppac", "nbs"], http=HTTP()), ["ppac"])
            self.assertTrue((Path(folder) / "data/clean/asian_oil/nbs.json").exists())

    def test_meti_machine_headers_codes_null_and_scopes(self):
        from openpyxl import Workbook

        w = Workbook()
        w.remove(w.active)

        def sheet(suffix, headers, rows):
            s = w.create_sheet("data" + suffix)
            for _ in range(3):
                s.append([])
            s.append(headers)
            for row in rows:
                s.append(row)

        sheet(
            "_1",
            ["データ年月", "地域コード", "国コード", "輸入量（kl）"],
            [["202507", "00", None, 100], ["202507", "01", "US", 50]],
        )
        sheet(
            "_2",
            ["区分", "データ年月", "消費（原油処理）量（kl）", "月末在庫量（kl）"],
            [["04", "202507", 90, 20], ["00", "202507", 999, 200]],
        )
        columns = [
            "燃料油計（kl）",
            "ガソリン量（kl）",
            "ナフサ量（kl）",
            "ジェット燃料油量（kl）",
            "灯油量（kl）",
            "軽油量（kl）",
            "重油計（kl）",
        ]
        sheet(
            "_3",
            ["データ年月", "区分", "区分名", *columns],
            [
                ["202507", "55", "国内向販売", 10, 0, "X", 3, 4, 5, 6],
                ["202507", "53", "月末在庫合計", 20, 1, 2, 3, 4, 5, 6],
            ],
        )
        w["data_3"].append(["202507", "11", "生産(製油所)", 20, 1, 2, 3, 4, 5, 6])
        sheet(
            "_9", ["データ年月", "生産量（kl）", "在庫総量（kl）"], [["202507", 1, 30]]
        )
        b = io.BytesIO()
        w.save(b)
        rows = japan(b.getvalue())
        self.assertEqual(
            next(r["value"] for r in rows if r["metric"] == "throughput"), 90
        )
        self.assertEqual(
            next(r["value"] for r in rows if r["metric"] == "imports"), 100
        )
        gas = next(
            r
            for r in rows
            if r["metric"] == "consumption" and r["product"] == "gasoline"
        )
        self.assertEqual(gas["value"], 0)
        self.assertTrue(gas["demand_proxy"])
        self.assertIsNone(
            next(
                r["value"]
                for r in rows
                if r["metric"] == "consumption" and r["product"] == "naphtha"
            )
        )
        self.assertEqual(
            next(
                r["scope"]
                for r in rows
                if r["metric"] == "production" and r["product"] == "gasoline"
            ),
            "meti:refinery_product_production",
        )

    def test_bounded_restart_revision_outage_and_corrupt_recovery(self):
        urls = [NBS + f"202509/t20250916_{n}.html" for n in (1, 2)]
        index = (
            "<script>var countPage = 1;</script>"
            + "".join(
                f'<a href="{u}" title="Energy Production in August 2025">Report</a>'
                for u in urls
            )
        ).encode()

        class HTTP:
            production = 18
            fail = False
            calls = []

            def get(self, url, headers=None):
                self.calls.append((url, headers))
                if url == NBS:
                    return index, 200, {}
                if self.fail:
                    raise OSError("offline")
                return release(production=self.production), 200, {"ETag": "test"}

        http = HTTP()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.assertEqual(sync(root, only=["nbs"], budget=1, http=http), [])
            state = json.loads((root / "state/asian_oil.json").read_text())
            self.assertEqual(state["sources"]["nbs"]["pending_documents"], 1)
            sync(root, only=["nbs"], budget=1, http=http)
            self.assertEqual(validate(root), [])
            old = (root / "data/clean/asian_oil/nbs.json").read_bytes()
            http.fail = True
            self.assertEqual(
                sync(root, only=["nbs"], budget=2, http=http, force=True), ["nbs"]
            )
            self.assertEqual((root / "data/clean/asian_oil/nbs.json").read_bytes(), old)
            self.assertEqual(prepare(root)["series"][0]["poll_status"], "partial")
            http.fail = False
            http.production = 19
            sync(root, only=["nbs"], budget=2, http=http, force=True)
            self.assertNotEqual(
                (root / "data/clean/asian_oil/nbs.json").read_bytes(), old
            )
            self.assertGreater(
                len(list((root / "data/clean/asian_oil/revisions").glob("*.json"))), 1
            )
            state = json.loads((root / "state/asian_oil.json").read_text())
            doc = next(iter(state["sources"]["nbs"]["documents"].values()))
            old_version = {**doc, "parser_version": 0}
            self.assertFalse(document_valid(root, old_version))
            self.assertTrue(document_valid(root, old_version, require_parser=False))
            (root / f"data/raw/asian_oil/{doc['raw_sha256']}.bin").write_bytes(
                b"broken"
            )
            self.assertFalse(document_valid(root, doc))
            self.assertFalse(document_valid(root, old_version, require_parser=False))
            sync(root, only=["nbs"], budget=2, http=http)
            self.assertEqual(validate(root), [])

    def test_adapter_conversion_matches_store(self):
        from backend.markets.energy.store import Store

        rows = [
            record(
                "PPAC",
                "IN",
                "crude",
                "throughput",
                "2025-07",
                20,
                "MMT",
                "Crude refinery input",
            )
        ]
        for r in rows:
            r.update(source_url="https://ppac.gov.in/", raw_sha256="a" * 64)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "input.json"
            path.write_text(
                json.dumps(dict(schema_version=1, source="PPAC", records=rows))
            )
            store = Store(root)
            try:
                self.assertTrue(store.ingest("PPAC", "test", load, path))
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
