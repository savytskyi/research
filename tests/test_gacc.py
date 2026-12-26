"""Offline fixture tests; never request GACC during unit tests."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json
import requests
from bs4 import BeautifulSoup
from backend.collectors.gacc.parser import (
    INDEX,
    discover,
    parse_table,
    monthly_observations,
    quantity,
    tonnes,
)
from backend.collectors.gacc.analytics import kbd, BARRELS_PER_TONNE, derive, metrics
from backend.collectors.gacc._sync import sync
from backend.storage.path_io import data_exists, read_dataset_csv

EXPORT_URL = (
    "http://english.customs.gov.cn/Statics/483644f3-811c-41bc-a7b5-27a5a266e72f.html"
)
IMPORT_URL = (
    "http://english.customs.gov.cn/Statics/4b78370a-cd59-4e25-b483-5ef203143664.html"
)


def commodity_table(direction, year, month, rows, *, month_label=None, ytd_label=None):
    title = f"Major {direction} Commodities in Quantity and Value, 1-{month}.{year}"
    if month_label is None:
        month_label = str(month)
    if ytd_label is None:
        ytd_label = f"1to{month}"
    body = "".join(
        f"<tr><td>{name}</td><td>{unit}</td><td><span>{monthly}</span></td><td>99999</td>"
        f"<td>{ytd}</td><td>88888</td></tr>"
        for name, unit, monthly, ytd in rows
    )
    return f"""<title>{title}</title><h1>{title}</h1><p>{year}/{month:02}/25</p><table>
      <tr><th rowspan="2">Commodity</th><th rowspan="2">Quantity Unit</th>
          <th colspan="2"><b>{month_label}</b></th><th colspan="2">{ytd_label}</th></tr>
      <tr><th>Quantity</th><th>Value</th><th>Quantity</th><th>Value</th></tr>{body}
    </table>"""


EXPORTS = [
    ("Refined petroleum products", "10000T", 100, 740),
    ("Gasoline", "10000T", 20, 130),
    ("Aviation kerosene", "10000T", 32, 180),
    ("Fuel oils", "10000T", 10, 70),
    ("Diesel oils", "10000T", 25, 160),
]
IMPORTS = [
    ("Crude petroleum oils", "10000T", 57, 420),
    ("Refined petroleum products", "10000T", 45, 268),
    ("Aviation kerosene", "10000T", 3, 10),
    ("Fuel oils", "10000T", 13, 57),
    ("Naphtha", "10000T", 17, 103),
]


def fixture(name):
    if name.startswith("monthly"):
        runs = 12 if name == "monthly2018.html" else 8
        rows = []
        for pos in range(runs):
            for label, url in [("Export", EXPORT_URL), ("Import", IMPORT_URL)]:
                href = url if pos == 0 else f"/Statics/synthetic-{label}-{pos}.html"
                rows.append(
                    f"<tr><td>Major {label} Commodities in Quantity and Value</td>"
                    f'<td><a href="{href}">Table</a></td></tr>'
                )
        return (
            "<script>location.replace('/statics/report/monthly2018.html')</script><table>"
            + "".join(rows)
            + "</table>"
        )
    if name == "exports_201812_incomplete_header.html":
        return commodity_table(
            "Export", 2018, 12, EXPORTS, month_label="", ytd_label="1to"
        )
    if name == "exports_202201.html":
        return commodity_table("Export", 2022, 1, EXPORTS)
    if name == "imports_201802.html":
        legacy = [
            (name, unit, value, total) for name, unit, value, total in IMPORTS[:2]
        ]
        legacy += [
            ("Gasoline", "T", 1234, 2468),
            ("Kerosene", "T", 7, 15),
            ("Other fuel oil", "T", 15, 25),
        ]
        return commodity_table("Import", 2018, 2, legacy, ytd_label="1to")
    if name == "exports_202608.html":
        return commodity_table("Export", 2026, 8, EXPORTS)
    if name == "imports_202608.html":
        return commodity_table("Import", 2026, 8, IMPORTS)
    raise AssertionError(f"Unexpected synthetic GACC page {name}")


def fixture_pages():
    soup = BeautifulSoup(fixture("monthly.html"), "html.parser")
    for a in soup.find_all("a", href=True):
        if a["href"] not in (EXPORT_URL, IMPORT_URL):
            a.decompose()
    for script in soup.find_all("script"):
        script.decompose()
    return {
        INDEX: str(soup),
        EXPORT_URL: fixture("exports_202608.html"),
        IMPORT_URL: fixture("imports_202608.html"),
    }


class GaccTests(unittest.TestCase):
    def setUp(self):
        self.exports = parse_table(
            fixture("exports_202608.html"), EXPORT_URL, "exports"
        )
        self.imports = parse_table(
            fixture("imports_202608.html"), IMPORT_URL, "imports"
        )

    def test_archive_discovery(self):
        archives, tables = discover(fixture("monthly.html"))
        self.assertIn(
            "http://english.customs.gov.cn/statics/report/monthly2018.html", archives
        )
        self.assertEqual(tables[EXPORT_URL], "exports")
        self.assertEqual(len(tables), 16)
        self.assertEqual(len(discover(fixture("monthly2018.html"))[1]), 24)

    def test_monthly_not_ytd_or_usd(self):
        rows = {r["product"]: r for r in self.exports}
        self.assertEqual(rows["DIESEL"]["value"], 250000)
        self.assertEqual(rows["DIESEL"]["ytd_tonnes"], 1600000)
        self.assertEqual(rows["GASOLINE"]["value"], 200000)
        self.assertEqual(rows["JET_FUEL"]["value"], 320000)
        self.assertEqual(rows["REFINED_PRODUCTS"]["value"], 1000000)
        self.assertEqual(rows["DIESEL"]["original_value"], 25)
        self.assertEqual(rows["DIESEL"]["original_unit"], "10000T")

    def test_imports_and_total(self):
        rows = {r["product"]: r for r in self.imports}
        self.assertEqual(rows["CRUDE_OIL"]["value"], 570000)
        self.assertEqual(rows["CRUDE_OIL"]["ytd_tonnes"], 4200000)
        self.assertEqual(rows["REFINED_PRODUCTS"]["value"], 450000)
        self.assertEqual(rows["NAPHTHA"]["value"], 170000)

    def test_units(self):
        self.assertEqual(tonnes(239, "10000T"), 2390000)
        self.assertEqual(tonnes(239, "T"), 239)
        with self.assertRaises(ValueError):
            tonnes(239, "USD")

    def cumulative(self, period, value):
        return dict(
            self.exports[-1],
            period=period,
            value=None,
            ytd_tonnes=value,
            derivation="unavailable",
            original_value=None,
        )

    def test_january_ytd(self):
        r = monthly_observations([self.cumulative("2024-01-01", 500)])[0]
        self.assertEqual(r["value"], 500)
        self.assertEqual(r["derivation"], "january_ytd")

    def test_ytd_difference(self):
        rows = monthly_observations(
            [self.cumulative("2024-01-01", 500), self.cumulative("2024-02-01", 850)]
        )
        self.assertEqual(rows[-1]["value"], 350)
        self.assertEqual(rows[-1]["derivation"], "ytd_difference")
        self.assertEqual(rows[-1]["previous_ytd_source_url"], EXPORT_URL)

    def test_year_boundary(self):
        rows = monthly_observations(
            [self.cumulative("2023-12-01", 9000), self.cumulative("2024-01-01", 500)]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value"], 500)

    def test_missing_previous_ytd(self):
        self.assertEqual(monthly_observations([self.cumulative("2024-03-01", 800)]), [])
        self.assertEqual(
            monthly_observations(
                [self.cumulative("2024-01-01", 500), self.cumulative("2024-03-01", 800)]
            )[-1]["period"],
            "2024-01-01",
        )

    def test_negative_ytd_difference_missing(self):
        self.assertEqual(
            len(
                monthly_observations(
                    [
                        self.cumulative("2024-01-01", 500),
                        self.cumulative("2024-02-01", 400),
                    ]
                )
            ),
            1,
        )

    def test_direct_monthly_preferred(self):
        row = dict(self.exports[-1], period="2024-02-01")
        self.assertEqual(
            monthly_observations([self.cumulative("2024-01-01", 500), row])[-1][
                "value"
            ],
            250000,
        )

    def test_recompute_derived_after_revision(self):
        rows = monthly_observations(
            [self.cumulative("2024-01-01", 500), self.cumulative("2024-02-01", 850)]
        )
        rows[0]["ytd_tonnes"] = 550
        self.assertEqual(monthly_observations(rows)[-1]["value"], 300)

    def test_invalid_values(self):
        for v in ["-", "", "N/A"]:
            self.assertIsNone(quantity(v))
        self.assertEqual(quantity("0"), 0)
        for v in ["NaN", "inf", "-1", "*REF!", "abc"]:
            with self.assertRaises(ValueError):
                quantity(v)

    def test_reject_wrong_headers_and_direction(self):
        html = (
            fixture("exports_202608.html")
            .replace("1to8", "Cumulative")
            .replace("<b>8</b>", "<b>Unknown</b>")
        )
        with self.assertRaises(ValueError):
            parse_table(html, EXPORT_URL)
        with self.assertRaises(ValueError):
            parse_table(fixture("exports_202608.html"), EXPORT_URL, "imports")
        with self.assertRaises(ValueError):
            discover("<html>Access denied</html>")

    def test_calendar_days_and_factors(self):
        self.assertAlmostEqual(kbd(29000, "CRUDE_OIL", "2024-02-01"), 7.32)
        self.assertAlmostEqual(kbd(28000, "DIESEL", "2023-02-01"), 7.23)
        self.assertEqual(len(set(BARRELS_PER_TONNE.values())), 7)
        self.assertIsNone(kbd(1e6, "REFINED_PRODUCTS", "2024-01-01"))
        self.assertNotEqual(
            kbd(1e6, "GASOLINE", "2024-01-01"), kbd(1e6, "JET_FUEL", "2024-01-01")
        )

    def test_net_trade_same_month_only(self):
        rows = derive(self.imports + self.exports)
        nets = {
            r["product"]: r["value"] for r in rows if r["direction"] == "net_exports"
        }
        self.assertEqual(nets["JET_FUEL"], 290000)
        self.assertEqual(nets["FUEL_OIL"], -30000)
        self.assertEqual(nets["REFINED_PRODUCTS"], 550000)
        self.assertNotIn("DIESEL", nets)

    def test_calendar_metrics_gaps_and_zero(self):
        rows = [
            dict(period="2023-08-01", value=100),
            dict(period="2024-06-01", value=200),
            dict(period="2024-08-01", value=150),
        ]
        m = metrics(rows)
        self.assertIsNone(m["mom_pct"])
        self.assertEqual(m["yoy_pct"], 50)
        self.assertIsNone(m["average_3m"])
        self.assertIsNone(m["historical_percentile"])
        self.assertIsNone(
            metrics([dict(period="2024-07-01", value=0), rows[-1]])["mom_pct"]
        )

    def test_historical_layout_and_exact_labels(self):
        exports = parse_table(fixture("exports_202201.html"), EXPORT_URL)
        diesel = next(r for r in exports if r["product"] == "DIESEL")
        self.assertEqual(diesel["value"], 250000)
        imports = parse_table(fixture("imports_201802.html"), IMPORT_URL)
        rows = {r["product"]: r for r in imports}
        self.assertEqual(rows["CRUDE_OIL"]["value"], 570000)
        self.assertEqual(rows["GASOLINE"]["value"], 1234)
        self.assertIn("KEROSENE", rows)
        self.assertNotIn("JET_FUEL", rows)
        self.assertIn("OTHER_FUEL_OIL", rows)
        self.assertNotIn("FUEL_OIL", rows)

    def test_blank_month_header_never_assumed_monthly(self):
        rows = parse_table(fixture("exports_201812_incomplete_header.html"), EXPORT_URL)
        self.assertTrue(all(r["value"] is None for r in rows))
        self.assertTrue(any(r["ytd_tonnes"] is not None for r in rows))
        self.assertEqual(monthly_observations(rows), [])

    def test_complete_rolling_and_seasonal_metrics(self):
        from backend.collectors.gacc.analytics import month_offset

        rows = [
            dict(period=month_offset("2020-01-01", i), value=float(i + 1))
            for i in range(49)
        ]
        m = metrics(rows)
        self.assertEqual(m["average_3m"], 48)
        self.assertEqual(m["average_6m"], 46.5)
        self.assertEqual(m["average_12m"], 43.5)
        self.assertEqual(m["change_3m"], 3)
        self.assertEqual(m["seasonal_percentile"], 100)
        self.assertIsNotNone(m["zscore"])

    def test_duplicate_direct_monthly_wins_in_any_order(self):
        direct = self.exports[-1]
        cumulative = dict(
            direct,
            value=None,
            derivation="unavailable",
            published_at="2026-09-20",
            source_url=EXPORT_URL.replace("483644f3", "bbbbbbbb"),
        )
        for rows in ([direct, cumulative], [cumulative, direct]):
            result = monthly_observations(rows)
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["value"], direct["value"])
            self.assertEqual(result[0]["source_url"], direct["source_url"])

    def test_newer_duplicate_publication_wins(self):
        newer = dict(self.exports[-1], value=260000, published_at="2026-09-21")
        for rows in ([newer, self.exports[-1]], [self.exports[-1], newer]):
            self.assertEqual(monthly_observations(rows)[0]["value"], 260000)

    def test_ytd_availability_uses_both_inputs(self):
        previous = dict(self.cumulative("2024-01-01", 500), published_at="2024-04-01")
        current = dict(self.cumulative("2024-02-01", 850), published_at="2024-03-01")
        row = monthly_observations([previous, current])[-1]
        self.assertEqual(row["published_at"], "2024-03-01")
        self.assertEqual(row["available_date"], "2024-04-01")
        self.assertEqual(row["previous_ytd_tonnes"], 500)
        self.assertEqual(row["previous_ytd_published_at"], "2024-04-01")
        previous["published_at"] = None
        self.assertIsNone(
            monthly_observations([previous, current])[-1]["available_date"]
        )

    def test_net_availability_and_inputs(self):
        raw = monthly_observations(self.imports + self.exports)
        for row in raw:
            if row["direction"] == "imports":
                row["available_date"] = "2026-10-01"
        net = next(
            r for r in derive(raw) if r["series"] == "CHINA_JET_FUEL_NET_EXPORTS"
        )
        self.assertEqual(net["available_date"], "2026-10-01")
        self.assertEqual(net["export_value"] - net["import_value"], net["value"])

    def test_conflicting_page_and_table_dates_rejected(self):
        soup = BeautifulSoup(fixture("exports_202608.html"), "html.parser")
        soup.title.string = soup.title.get_text().replace("1-8.2026", "1-7.2026")
        with self.assertRaisesRegex(ValueError, "Conflicting table dates"):
            parse_table(str(soup), EXPORT_URL)

    def test_duplicate_commodity_rejected(self):
        soup = BeautifulSoup(fixture("exports_202608.html"), "html.parser")
        row = next(
            r
            for r in soup.find_all("tr")
            if r.get_text(" ", strip=True).startswith("Diesel oils")
        )
        row.insert_after(BeautifulSoup(str(row), "html.parser"))
        with self.assertRaisesRegex(ValueError, "Duplicate petroleum"):
            parse_table(str(soup), EXPORT_URL)

    def test_table_withdrawal_removes_stale_series_files(self):
        pages = fixture_pages()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kwargs = dict(
                data_dir=root / "data",
                state_dir=root / "state",
                fetch=lambda u, t: pages[u],
                log=False,
            )
            sync(**kwargs)
            soup = BeautifulSoup(pages[IMPORT_URL], "html.parser")
            next(
                r
                for r in soup.find_all("tr")
                if r.get_text(" ", strip=True).startswith("Naphtha")
            ).decompose()
            pages[IMPORT_URL] = str(soup)
            result, counts = sync(**kwargs)
            self.assertEqual(counts["removed"], 1)
            self.assertNotIn("CHINA_NAPHTHA_IMPORTS", set(result.series))
            self.assertFalse(
                data_exists(root / "data/clean/gacc/china_naphtha_imports.csv")
            )

    def test_all_monthly_quantities_withdrawn_clears_outputs(self):
        pages = fixture_pages()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kwargs = dict(
                data_dir=root / "data",
                state_dir=root / "state",
                fetch=lambda u, t: pages[u],
                log=False,
            )
            sync(**kwargs)
            for url in (EXPORT_URL, IMPORT_URL):
                soup = BeautifulSoup(pages[url], "html.parser")
                for row in soup.find_all("tr"):
                    cells = row.find_all("td", recursive=False)
                    if len(cells) == 6 and cells[1].get_text(strip=True) == "10000T":
                        cells[2].clear()
                        cells[2].append("-")
                        cells[4].clear()
                        cells[4].append("-")
                pages[url] = str(soup)
            with self.assertRaises(RuntimeError):
                sync(**kwargs)
            self.assertTrue(
                read_dataset_csv(
                    root / "data/clean/gacc/china_petroleum_trade_monthly.csv"
                ).empty
            )
            self.assertEqual(
                json.loads((root / "data/clean/gacc/metrics.json").read_text()), {}
            )

    def test_access_denial_stops_all_further_requests(self):
        pages = fixture_pages()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kwargs = dict(data_dir=root / "data", state_dir=root / "state", log=False)
            sync(fetch=lambda u, t: pages[u], **kwargs)
            for status in (401, 403, 429):
                calls = []

                def denied(url, ttl):
                    calls.append(url)
                    response = requests.Response()
                    response.status_code = status
                    raise requests.HTTPError("Denied", response=response)

                with self.assertRaises(RuntimeError):
                    sync(fetch=denied, **kwargs)
                self.assertEqual(calls, [INDEX])
                self.assertEqual(
                    len(
                        read_dataset_csv(
                            root / "data/clean/gacc/china_petroleum_trade_monthly.csv"
                        )
                    ),
                    10,
                )

    def test_interrupted_parser_upgrade_retries_unprocessed_old_pages(self):
        pages = fixture_pages()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kwargs = dict(data_dir=root / "data", state_dir=root / "state", log=False)
            sync(fetch=lambda u, t: pages[u], **kwargs)
            path = root / "state/gacc_manifest.json"
            state = json.loads(path.read_text())
            for info in state["tables"].values():
                info["period"] = "2020-01-01"
                info["parser_version"] = 0
            path.write_text(json.dumps(state))
            first_url = sorted([IMPORT_URL, EXPORT_URL])[0]

            def interrupted(url, ttl):
                if url == first_url:
                    response = requests.Response()
                    response.status_code = 403
                    raise requests.HTTPError("Denied", response=response)
                return pages[url]

            with self.assertRaises(RuntimeError):
                sync(fetch=interrupted, **kwargs)
            calls = []

            def fetch(url, ttl):
                calls.append(url)
                return pages[url]

            sync(fetch=fetch, **kwargs)
            self.assertIn(IMPORT_URL, calls)
            self.assertIn(EXPORT_URL, calls)

    def test_retry_old_archive_after_failed_full_discovery(self):
        pages = fixture_pages()
        archive = "http://english.customs.gov.cn/statics/report/monthly2018.html"
        pages[INDEX] += "<script>location.replace('" + archive + "')</script>"
        pages[archive] = fixture_pages()[INDEX]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            kwargs = dict(data_dir=root / "data", state_dir=root / "state", log=False)
            sync(fetch=lambda u, t: pages[u], **kwargs)

            def failed(url, ttl):
                if url == archive:
                    raise ValueError("Archive temporarily unavailable")
                return pages[url]

            with self.assertRaises(RuntimeError):
                sync(full=True, fetch=failed, **kwargs)
            calls = []

            def fetch(url, ttl):
                calls.append(url)
                return pages[url]

            sync(fetch=fetch, **kwargs)
            self.assertIn(archive, calls)

    def test_duplicate_revision_and_incremental_sync(self):
        html = fixture("monthly.html")
        soup = BeautifulSoup(html, "html.parser")
        for a in soup.find_all("a", href=True):
            if a["href"] not in (EXPORT_URL, IMPORT_URL):
                a.decompose()
        for s in soup.find_all("script"):
            s.decompose()
        pages = {
            INDEX: str(soup),
            EXPORT_URL: fixture("exports_202608.html"),
            IMPORT_URL: fixture("imports_202608.html"),
        }
        calls = []

        def fetch(url, ttl=6):
            calls.append(url)
            return pages[url]

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            out, first = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch, log=False
            )
            self.assertEqual(len(out), 10)
            self.assertEqual(first["inserted"], 10)
            _, second = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch, log=False
            )
            self.assertEqual(second["inserted"], 0)
            self.assertEqual(second["updated"], 0)
            self.assertEqual(out.duplicated(["series", "period"]).sum(), 0)
            pages[EXPORT_URL] = pages[EXPORT_URL].replace(
                "<span>25</span>", "<span>26</span>"
            )
            _, third = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch, log=False
            )
            self.assertEqual(third["inserted"], 0)
            self.assertEqual(third["updated"], 1)


if __name__ == "__main__":
    unittest.main()
