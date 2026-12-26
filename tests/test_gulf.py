from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import requests
from backend.collectors.gulf.core import (
    discover,
    parse_report,
    analyze,
    forecast_points,
    INDEX,
    NHC_CURRENT,
    NEWS,
    advisory_text,
)
from backend.collectors.gulf.sync import sync
from backend.collectors.gulf.validate import validate

FIXTURE = """<article>
  <h1>Final Update</h1>
  <div class="field--name-field-release-date">Tuesday, September 17, 2024</div>
  <p>Operator survey as of 11:30 a.m. CDT today. Repairs are underway before restart.</p>
  <table>
    <tr><th>Measure</th><th>Value</th><th>Percentage</th></tr>
    <tr><td>Oil shut in (BOPD)</td><td>12,345</td><td>4.25%</td></tr>
    <tr><td>Gas shut in (MMCFD)</td><td>42</td><td>8.5%</td></tr>
    <tr><td>Platforms evacuated</td><td>3</td><td>2%</td></tr>
  </table>
</article>"""
URL = "https://www.bsee.gov/report"
ITEM = dict(
    source_url=URL,
    event_id="2024-francine",
    event_name="Francine",
    season=2024,
    related_events=[],
    title="Final Update",
)
ARCHIVE = '<article><div id="2024"><h4><button aria-controls="francine">Tropical Storm Francine</button></h4><div id="francine"><a href="/report">Final Update</a></div></div></article>'


def report(day, oil, **kw):
    return dict(
        parse_report(FIXTURE, ITEM),
        published_date=f"2024-09-{day:02}",
        report_date=f"2024-09-{day:02}",
        survey_at=f"2024-09-{day:02}T16:30:00+00:00",
        oil_bpd=oil,
        final_report=False,
        source_url=URL + str(day),
        **kw,
    )


class GulfTests(TestCase):
    def test_report_units_dates_final_not_zero(self):
        r = parse_report(FIXTURE, ITEM)
        self.assertEqual(
            (
                r["oil_bpd"],
                r["gas_mmcf_d"],
                r["oil_pct"],
                r["gas_pct"],
                r["platforms_evacuated"],
            ),
            (12345, 42, 4.25, 8.5, 3),
        )
        self.assertEqual(r["survey_at"], "2024-09-17T16:30:00+00:00")
        self.assertTrue(r["final_report"])
        self.assertIsNone(analyze([r], date(2024, 9, 17))["current_estimated_oil_bpd"])
        self.assertTrue(r["recovery_notes"])
        bare_percent = FIXTURE.replace("%", "")
        self.assertEqual(parse_report(bare_percent, ITEM)["oil_pct"], 4.25)

    def test_integral_is_report_bounded_and_does_not_bridge_gaps(self):
        rows = [report(10, 100), report(11, 60), report(14, 20), report(15, 0)]
        e = analyze(rows, date(2024, 9, 16))["events"][0]
        self.assertEqual(e["accumulated_barrel_days"], 90)
        self.assertEqual(e["documented_days"], 2)
        self.assertEqual(len(e["gaps"]), 1)
        self.assertEqual(e["change_oil_bpd"], -20)
        self.assertEqual(e["recovery_from_peak_pct"], 100)
        self.assertIsNone(
            analyze([report(10, 100)], date(2024, 9, 11))["events"][0][
                "accumulated_barrel_days"
            ]
        )
        self.assertIsNone(analyze(rows, date(2025, 1, 1))["current_estimated_oil_bpd"])
        self.assertEqual(
            analyze(rows, date(2024, 9, 16))["current_estimated_oil_bpd"], 0
        )

    def test_missing_rate_and_failure_are_unknown(self):
        rows = [report(10, 100), report(11, None)]
        self.assertIsNone(
            analyze(rows, date(2024, 9, 11))["events"][0]["accumulated_barrel_days"]
        )
        self.assertIsNone(
            analyze([report(10, 100)], date(2024, 9, 10), False)[
                "current_estimated_oil_bpd"
            ]
        )
        self.assertIsNone(analyze([], date(2024, 9, 10))["current_estimated_oil_bpd"])
        pct_only = FIXTURE.replace("12,345", "unavailable")
        self.assertIsNone(parse_report(pct_only, ITEM)["oil_bpd"])
        mcf = FIXTURE.replace("MMCFD", "MCFD").replace(">42<", ">42000<")
        self.assertEqual(parse_report(mcf, ITEM)["gas_mmcf_d"], 42)
        bcf = FIXTURE.replace("MMCFD", "BCFD").replace(">42<", ">0.042<")
        self.assertEqual(parse_report(bcf, ITEM)["gas_mmcf_d"], 42)

    def test_archive_dates_and_reused_url_are_checked(self):
        # Old pages lack release metadata; the official archive supplies their date.
        old = FIXTURE.replace("field--name-field-release-date", "old-date")
        r = parse_report(old, dict(ITEM, archive_published_date="2024-09-17"))
        self.assertEqual(r["published_date"], "2024-09-17")
        self.assertEqual(r["publication_date_basis"], "official_archive")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            parse_report(FIXTURE, dict(ITEM, archive_published_date="2021-08-29"))
        h2 = ARCHIVE.replace("h4", "h2").replace(
            "Final Update</a>", "Final Update September 17, 2024</a>"
        )
        self.assertEqual(discover(h2)[0][0]["archive_published_date"], "2024-09-17")

    def test_sync_registration_follows_existing_noaa_collector(self):
        from backend.markets.energy.registry import SOURCE_PIPELINES

        paths = [p.collect for p in SOURCE_PIPELINES]
        self.assertIn("gulf/sync.py", paths)
        self.assertLess(paths.index("weather/sync.py"), paths.index("gulf/sync.py"))

    def test_shared_reports_deduplicated(self):
        html = ARCHIVE.replace(
            "</div></article>",
            '<h4><button aria-controls="marco">Hurricane Marco</button></h4><div id="marco"><a href="/report">Shared</a></div></div></article>',
        )
        rows, _ = discover(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["related_events"], ["2024-marco"])

    def test_forecast_month_rollover(self):
        rows = forecast_points(
            "FORECAST VALID 01/0600Z 25.0N  89.0W\nOUTLOOK VALID 02/1800Z 31.0N 90.0W",
            "2024-08-31T21:00:00Z",
        )
        self.assertEqual(rows[0]["valid_at"], "2024-09-01T06:00:00+00:00")
        self.assertEqual(rows[0]["longitude"], -89)
        self.assertEqual(rows[0]["kind"], "forecast")

    def test_incremental_revision_and_outage_preserve_history(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            payloads = {
                INDEX: ARCHIVE,
                URL: FIXTURE,
                NHC_CURRENT: json.dumps({"activeStorms": []}),
            }

            def get(cache, url, ttl_hours=0):
                from hashlib import sha256

                text = (
                    '<main><form action="/newsroom/news-items"></form></main>'
                    if url.startswith(NEWS)
                    else payloads[url]
                )
                digest = sha256(text.encode()).hexdigest()
                raw = root / f"data/raw/gulf/{digest}.bin"
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_text(text)
                return text, dict(
                    url=url, sha256=digest, checked_at="2024-09-17T20:00:00+00:00"
                )

            with patch("backend.collectors.gulf.sync.Cache.get", get):
                sync(root, today=date(2024, 9, 17))
                sync(root, today=date(2024, 9, 17))
                p = root / "data/clean/gulf/disruptions.json"
                self.assertEqual(len(json.loads(p.read_text())["report_history"]), 1)
                payloads[URL] = FIXTURE.replace("12,345", "12,346")
                sync(root, today=date(2024, 9, 17))
                self.assertEqual(len(json.loads(p.read_text())["report_history"]), 2)
                validate(root)
            with patch(
                "backend.collectors.gulf.sync.Cache.get",
                side_effect=requests.ConnectionError("offline"),
            ):
                self.assertEqual(sync(root, today=date(2025, 1, 1)), 1)
            data = json.loads(p.read_text())
            self.assertEqual(len(data["report_history"]), 2)
            self.assertEqual(data["reports"][0]["oil_bpd"], 12346)
            self.assertIsNone(data["current_estimated_oil_bpd"])
            self.assertEqual(data["sources"]["nhc"]["status"], "error")

    def test_mixed_survey_times_use_consistent_date_endpoints(self):
        a, b = report(10, 100), report(11, 60)
        b["survey_at"] = None
        i = analyze([a, b], date(2024, 9, 12))["events"][0]["intervals"][0]
        self.assertEqual(
            (i["start"], i["end"], i["days"]), ("2024-09-10", "2024-09-11", 1)
        )
        self.assertEqual(i["time_basis"], "report_date")

    def test_missing_calendar_day_not_bridged_by_close_survey_times(self):
        a, b = report(10, 100), report(12, 60)
        a["survey_at"] = "2024-09-10T23:00:00+00:00"
        b["survey_at"] = "2024-09-12T00:00:00+00:00"
        e = analyze([a, b], date(2024, 9, 12))["events"][0]
        self.assertIsNone(e["accumulated_barrel_days"])

    def test_negative_reported_volume_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Invalid BSEE oil_bpd"):
            parse_report(FIXTURE.replace("12,345", "-12,345"), ITEM)

    def test_district_table_uses_regional_total(self):
        html = "<article><table><tr><td>Districts</td><td>West</td><td>East</td><td>Total</td></tr><tr><td>Oil, BOPD Shut-in</td><td>10</td><td>90</td><td>100</td></tr><tr><td>Gas, MMCF/D Shut-in</td><td>20</td><td>42</td><td>200</td></tr></table></article>"
        r = parse_report(html, dict(ITEM, archive_published_date="2024-09-17"))
        self.assertEqual((r["oil_bpd"], r["gas_mmcf_d"]), (100, 200))
        self.assertIsNone(r["oil_pct"])

    def test_forecast_mutable_url_race_is_rejected(self):
        text = "AL092026 FORECAST/ADVISORY NUMBER 20 1500 UTC SUN OCT 11 2026"
        p = dict(advNum="020", issuance="2026-10-11T15:00:00Z")
        advisory_text(text, "AL092026", p)
        with self.assertRaisesRegex(ValueError, "number mismatch"):
            advisory_text(text.replace("NUMBER 20", "NUMBER 21"), "AL092026", p)
        with self.assertRaisesRegex(ValueError, "identity mismatch"):
            advisory_text(text.replace("AL092026", "AL102026"), "AL092026", p)
        with self.assertRaisesRegex(ValueError, "issuance mismatch"):
            advisory_text(text.replace("1500 UTC", "2100 UTC"), "AL092026", p)

    def test_freshness_uses_exact_survey_age(self):
        r = report(10, 100)
        self.assertEqual(
            analyze([r], date(2024, 9, 12), as_of="2024-09-12T16:30:00+00:00")[
                "current_estimated_oil_bpd"
            ],
            100,
        )
        self.assertIsNone(
            analyze([r], date(2024, 9, 12), as_of="2024-09-12T16:31:00+00:00")[
                "current_estimated_oil_bpd"
            ]
        )

    def test_failed_collection_still_runs_gulf_validation(self):
        from backend.markets.energy.registry import run_sources

        calls = []

        def run(path, timeout):
            calls.append(path)
            return 1 if path == "gulf/sync.py" else 0

        self.assertEqual(
            run_sources(run, {"Gulf disruptions"}),
            [("Gulf disruptions", "gulf/sync.py", 1)],
        )
        self.assertEqual(calls, ["gulf/sync.py", "gulf/validate.py"])

    def test_newsroom_parsing_keeps_dates_and_excludes_nonstorms(self):
        from backend.collectors.gulf.core import discover_news

        html = (
            '<main><form action="/newsroom/news-items"></form><div class="bsee-section"><header><h2><a '
            'href="/rafael">Final Update: BSEE Monitors Gulf Activities in Response to Hurricane '
            "Rafael</a></h2></header><time>November 12, 2024</time></div><div "
            'class="bsee-section"><header><h2><a href="/other">Offshore oil production '
            'resumes</a></h2></header><time>November 13, 2024</time></div><a aria-label="Next page" '
            'href="?page=1">Next</a></main>'
        )
        rows, next_url = discover_news(html, NEWS)
        self.assertEqual(
            [(r["event_id"], r["archive_published_date"]) for r in rows],
            [("2024-rafael", "2024-11-12")],
        )
        self.assertEqual(next_url, NEWS + "?page=1")

    def test_migrated_report_keeps_publication_and_original_report_day(self):
        html = (
            "<h1>Hurricane Gustav/Hurricane Ike Activity Statistics Update – December 03, "
            '2008</h1><article><div class="field--name-field-release-date">Wednesday, May 29, '
            "2013</div><table><tr><td>Oil, BOPD Shut-in</td><td>193,910</td></tr></table></article>"
        )
        r = parse_report(html, dict(ITEM, archive_published_date="2013-05-29"))
        self.assertEqual(
            (r["published_date"], r["report_date"], r["event_id"]),
            ("2013-05-29", "2008-12-03", "2008-gustav-ike"),
        )
        self.assertIsNone(analyze([r], date(2013, 5, 29))["current_estimated_oil_bpd"])

    def test_validator_rejects_wrong_rate_and_tampered_current_estimate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def get(cache, url, ttl_hours=0):
                from hashlib import sha256

                html = (
                    ARCHIVE
                    if url == INDEX
                    else FIXTURE
                    if url == URL
                    else json.dumps({"activeStorms": []})
                    if url == NHC_CURRENT
                    else '<main><form action="/newsroom/news-items"></form></main>'
                )
                digest = sha256(html.encode()).hexdigest()
                raw = root / f"data/raw/gulf/{digest}.bin"
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_text(html)
                return html, dict(
                    url=url, sha256=digest, checked_at="2024-09-17T20:00:00+00:00"
                )

            with patch("backend.collectors.gulf.sync.Cache.get", get):
                sync(root, today=date(2024, 9, 17))
            p = root / "data/clean/gulf/disruptions.json"
            original = json.loads(p.read_text())
            data = json.loads(p.read_text())
            data["reports"][0]["oil_bpd"] = 1
            p.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "original evidence"):
                validate(root)
            original["current_estimated_oil_bpd"] = 1
            p.write_text(json.dumps(original))
            with self.assertRaisesRegex(
                ValueError, "current_estimated_oil_bpd mismatch"
            ):
                validate(root)

    def test_noaa_failures_preserve_complete_active_list_and_prior_forecasts(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "data/clean/weather/storms.json"
            p.parent.mkdir(parents=True)
            position = dict(
                id="AL062024",
                name="FRANCINE",
                time="2024-09-17T15:00:00Z",
                latitude=25,
                longitude=-90,
                kind="preliminary_best_track",
                source_url="https://www.nhc.noaa.gov/data/",
            )
            p.write_text(
                json.dumps(dict(fetched_at="2024-09-17T20:00:00Z", points=[position]))
            )
            storms = [
                dict(
                    id=f"al0{i}2024",
                    name=f"Storm{i}",
                    lastUpdate="2024-09-17T15:00:00Z",
                    latitudeNumeric=25,
                    longitudeNumeric=-90,
                    forecastAdvisory=dict(
                        url=f"https://www.nhc.noaa.gov/{i}",
                        advNum="001",
                        issuance="2024-09-17T15:00:00Z",
                    ),
                )
                for i in (6, 7)
            ]
            payloads = {
                INDEX: ARCHIVE,
                URL: FIXTURE,
                NHC_CURRENT: json.dumps(dict(activeStorms=storms)),
            }
            payloads.update(
                {
                    f"https://www.nhc.noaa.gov/{i}": f"AL0{i}2024 FORECAST/ADVISORY NUMBER 1 1500 UTC TUE SEP 17 2024\nFORECAST VALID 18/0600Z 26.0N 90.0W"
                    for i in (6, 7)
                }
            )

            def get(cache, url, ttl_hours=0):
                from hashlib import sha256

                html = (
                    '<main><form action="/newsroom/news-items"></form></main>'
                    if url.startswith(NEWS)
                    else payloads[url]
                )
                digest = sha256(html.encode()).hexdigest()
                raw = root / f"data/raw/gulf/{digest}.bin"
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_text(html)
                return html, dict(
                    url=url, sha256=digest, checked_at="2024-09-17T20:00:00Z"
                )

            target = root / "data/clean/gulf/disruptions.json"
            with patch("backend.collectors.gulf.sync.Cache.get", get):
                sync(root, today=date(2024, 9, 17))
                first = json.loads(target.read_text())
                self.assertEqual(len(first["active_storms"]), 2)
                self.assertEqual(len(first["active_storms"][0]["forecast_points"]), 1)
                # Same feed, mutable forecast URL raced to a different advisory.
                payloads["https://www.nhc.noaa.gov/6"] = payloads[
                    "https://www.nhc.noaa.gov/6"
                ].replace("NUMBER 1", "NUMBER 2")
                sync(root, today=date(2024, 9, 17))
                second = json.loads(target.read_text())
                self.assertEqual(second["active_storms"][0]["forecast_points"], [])
                self.assertTrue(
                    any(
                        a["id"] == "AL062024" and a["forecast_points"]
                        for a in second["advisory_history"]
                    )
                )
                # A partially processed malformed feed must retain the complete prior active list.
                payloads[NHC_CURRENT] = json.dumps(
                    dict(activeStorms=[storms[0], dict(id="albad")])
                )
                p.unlink()
                self.assertEqual(sync(root, today=date(2024, 9, 17)), 1)
                third = json.loads(target.read_text())
                self.assertEqual(len(third["active_storms"]), 2)
                self.assertEqual(third["historical_gulf_positions"], [position])
                self.assertEqual(third["sources"]["nhc"]["status"], "error")

    def test_newsroom_collection_survives_hurricane_index_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            news = '<main><form action="/newsroom/news-items"></form><div class="bsee-section"><header><h2><a href="/report">Final Update: Hurricane Francine</a></h2></header><time>September 17, 2024</time></div></main>'

            def get(cache, url, ttl_hours=0):
                from hashlib import sha256

                if url == INDEX:
                    raise requests.ConnectionError("index offline")
                html = (
                    news
                    if url.startswith(NEWS)
                    else FIXTURE
                    if url == URL
                    else json.dumps(dict(activeStorms=[]))
                )
                digest = sha256(html.encode()).hexdigest()
                raw = root / f"data/raw/gulf/{digest}.bin"
                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_text(html)
                return html, dict(
                    url=url, sha256=digest, checked_at="2024-09-17T20:00:00Z"
                )

            with patch("backend.collectors.gulf.sync.Cache.get", get):
                self.assertEqual(sync(root, today=date(2024, 9, 17)), 1)
            data = json.loads((root / "data/clean/gulf/disruptions.json").read_text())
            self.assertEqual(len(data["reports"]), 1)
            self.assertEqual(data["reports"][0]["event_id"], "2024-francine")
            self.assertIsNone(data["current_estimated_oil_bpd"])

    def test_health_report_counts_retained_bsee_reports(self):
        from backend.markets.energy.health_report import _event_evidence

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "data/clean/gulf/disruptions.json"
            target.parent.mkdir(parents=True)
            target.write_text(
                json.dumps(
                    {
                        "reports": [
                            {"published_date": "2024-09-12"},
                            {"published_date": "2024-09-17"},
                        ]
                    }
                )
            )
            tables, _, _, _ = _event_evidence(
                root,
                "Gulf disruptions",
                {},
                None,
                {},
                None,
                "partial",
                "partial_collection",
                None,
                None,
            )
            self.assertEqual(len(tables), 1)
            self.assertEqual(tables[0]["record_count"], 2)
            self.assertEqual(tables[0]["first_observation"], "2024-09-12")
            self.assertEqual(tables[0]["latest_observation"], "2024-09-17")
