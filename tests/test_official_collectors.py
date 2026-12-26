import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend.collectors.monitoring.official_rules import classify
from backend.collectors.monitoring.official_sources import (
    ARAMCO_FEED,
    MINISTRY_NEWS,
    SourceFormatError,
    fetch,
    official_url,
    parse_aramco_feed,
    parse_aramco_article,
    publication_time,
)
from backend.collectors.monitoring.official_store import (
    commit_snapshot,
    read_snapshot,
    validate_snapshot,
)
from backend.collectors.monitoring.official_sync import collect_aramco, check_ministry
from backend.common.process_group import ProcessOutcome
from storage_seed import seed_text
from sync_entry import run_sync_all

ARTICLE_URL = "https://www.aramco.com/en/news-media/news/2026/synthetic-operations"
ARTICLE_TITLE = "Synthetic operations update"


def aramco_fixture():
    rss = f"""<rss version="2.0"><channel><title>Aramco fixture</title>
    <item><title>Fixture speech</title><link>https://www.aramco.com/en/news-media/speeches/2026/synthetic</link></item>
    <item><title>{ARTICLE_TITLE}</title><link>{ARTICLE_URL}</link>
    <pubDate>Sun, 10 May 2026 04:08:00 GMT</pubDate><guid>fixture-news-id</guid></item>
    </channel></rss>"""
    article = {
        "@type": "WebPage",
        "url": ARTICLE_URL,
        "mainEntity": {
            "@type": "Article",
            "headline": ARTICLE_TITLE,
            "datePublished": "2026-05-10T04:08:00Z",
            "articleBody": "<p>The East-West Pipeline capacity increased to 7.0 million barrels per day.</p>",
        },
    }
    html = f'<html><head><script type="application/ld+json">{json.dumps(article)}</script></head><body></body></html>'
    return rss.encode(), html.encode()


NOW = "2026-10-01T08:00:00+00:00"
LATER = "2026-10-02T08:00:00+00:00"


def response(body, url):
    return SimpleNamespace(
        content=body,
        url=url,
        status_code=200,
        headers={"Content-Type": "text/html; charset=utf-8"},
    )


class OfficialTests(unittest.TestCase):
    def setUp(self):
        argv = patch("sys.argv", ["sync_all.py"])
        argv.start()
        self.addCleanup(argv.stop)
        health = patch("backend.markets.energy.health_report.write_health_report")
        health.start()
        self.addCleanup(health.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rss, self.html = aramco_fixture()
        self.item = parse_aramco_feed(self.rss)[0]
        self.calls = []

    def fetcher(self, url, source):
        self.calls.append((url, source))
        return response(self.rss if url == ARAMCO_FEED else self.html, url)

    def collect(self, now=NOW):
        return collect_aramco(self.root, self.fetcher, lambda: now)

    def health(self, source="aramco"):
        return json.loads((self.root / "state" / (source + "_health.json")).read_text())

    def test_rss_shape_excludes_speeches(self):
        items = parse_aramco_feed(self.rss)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["published_at"], "2026-05-10T04:08:00+00:00")
        self.assertTrue(items[0]["source_record_id"])

    def test_json_ld_extraction_excludes_navigation(self):
        article = parse_aramco_article(self.html, self.item)
        self.assertIn("East-West Pipeline", article["text"])
        self.assertNotIn("<li>", article["text"])
        self.assertEqual(article["title"], self.item["title"])

    def test_date_only_and_naive_dates_not_fabricated(self):
        self.assertEqual(publication_time("2026-05-10"), ("", "2026-05-10"))
        self.assertEqual(publication_time("2026-05-10T04:08:00"), ("", "2026-05-10"))
        self.assertEqual(publication_time(""), ("", ""))
        self.assertEqual(
            publication_time("2026-05-10T07:08:00+03:00")[0],
            "2026-05-10T04:08:00+00:00",
        )

    def test_bad_and_empty_feed_fail_closed(self):
        for payload in (
            b"<html>Access denied</html>",
            b"not xml",
            b"<rss><channel><title>Aramco</title></channel></rss>",
        ):
            with self.subTest(payload=payload), self.assertRaises(SourceFormatError):
                parse_aramco_feed(payload)

    def test_duplicate_rss_items_deduplicate_but_conflicts_fail(self):
        import xml.etree.ElementTree as ET

        root = ET.fromstring(self.rss)
        channel = root.find("channel")
        item = next(
            i for i in channel.findall("item") if "/news/" in i.findtext("link")
        )
        channel.append(copy.deepcopy(item))
        self.assertEqual(len(parse_aramco_feed(ET.tostring(root))), 1)
        channel[-1].find("title").text = "Conflicting title"
        with self.assertRaises(SourceFormatError):
            parse_aramco_feed(ET.tostring(root))

    def test_external_feed_link_rejected(self):
        with self.assertRaises(SourceFormatError):
            parse_aramco_feed(self.rss.replace(b"www.aramco.com", b"example.com"))

    def test_wrong_article_identity_or_format_rejected(self):
        for payload in (
            b"<html>Blocked</html>",
            self.html.replace(b'"articleBody"', b'"body"'),
            self.html.replace(
                self.item["source_url"].encode(), b"https://www.aramco.com/wrong"
            ),
        ):
            with (
                self.subTest(payload=payload[:20]),
                self.assertRaises(SourceFormatError),
            ):
                parse_aramco_article(payload, self.item)

    def test_official_url_allowlist(self):
        for url in (
            "http://www.aramco.com/foo",
            "https://www.aramco.com.evil.test/a",
            "https://user:pass@www.aramco.com/a",
            "https://www.aramco.com:444/a",
        ):
            with self.subTest(url=url), self.assertRaises(SourceFormatError):
                official_url(url, "aramco")

    def test_redirect_to_third_party_never_requested(self):
        redirect = SimpleNamespace(
            status_code=302, headers={"Location": "https://example.com/x"}
        )
        with patch(
            "backend.collectors.monitoring.official_sources.get", return_value=redirect
        ) as http:
            with self.assertRaises(SourceFormatError):
                fetch(ARAMCO_FEED, "aramco")
        http.assert_called_once()
        self.assertFalse(http.call_args.kwargs["allow_redirects"])

    def test_all_requested_asset_aliases(self):
        for name, expected in [
            ("Petroline", "sa_east_west_pipeline"),
            ("East–West Pipeline", "sa_east_west_pipeline"),
            ("Ras Tanura", "sa_ras_tanura"),
            ("Ju’aymah", "sa_juaymah"),
            ("الجعيمة", "sa_juaymah"),
        ]:
            with self.subTest(name=name):
                self.assertEqual(classify(name + " shutdown.")[0]["asset_id"], expected)
        self.assertEqual(classify("Yanbu maintenance.")[0]["region_id"], "sa_yanbu")

    def test_negated_future_and_hypothetical_are_not_state_assertions(self):
        for text in [
            "No shutdown at Ras Tanura.",
            "Petroline will restart next month.",
            "If an attack damages the oil terminal, it could shut down.",
            "Ju'aymah is not operating.",
            "لا توجد أضرار في رأس تنورة",
        ]:
            rows = classify(text)
            self.assertTrue(rows, text)
            self.assertEqual({r["claimed_status"] for r in rows}, {"unknown"})
            self.assertTrue(all(r["claim_text"] == text for r in rows))

    def test_no_news_and_unrelated_news_do_not_imply_operation(self):
        self.assertEqual(classify(""), [])
        self.assertEqual(classify("A football team won a match."), [])
        self.assertEqual(classify("The software pipeline was shut down."), [])
        self.assertEqual(classify("Aramco reduced administrative costs."), [])
        self.assertEqual(classify("Maintenance of a school roof."), [])

    def test_generic_foreign_refinery_not_mapped_to_saudi(self):
        row = classify("A refinery in China restarted.")[0]
        self.assertEqual(row["asset_id"], "")
        self.assertEqual(row["region_id"], "unspecified")

    def test_emission_reduction_is_not_reduced_capacity(self):
        rows = classify("The refinery will reduce emissions from operations.")
        self.assertFalse(
            any(r["claim_type"] == "reduced_capacity_mention" for r in rows)
        )
        for text in (
            "The refinery reduced its crude oil production.",
            "Oil output was reduced.",
            "Petroline capacity has been cut.",
        ):
            self.assertTrue(
                any(
                    r["claim_type"] == "reduced_capacity_mention"
                    for r in classify(text)
                )
            )

    def test_sentence_context_no_asset_carryover(self):
        rows = classify("Ras Tanura was discussed. A foreign refinery was shut down.")
        shutdown = [r for r in rows if r["claim_type"] == "shutdown_mention"]
        self.assertTrue(shutdown)
        self.assertTrue(all(not r["asset_id"] for r in shutdown))

    def test_repeated_sync_idempotent_and_freshness_advances(self):
        a = self.collect()
        current = self.root / "data/clean/aramco/current.json"
        before = current.read_bytes()
        b = self.collect(LATER)
        self.assertEqual(a, b)
        self.assertEqual(current.read_bytes(), before)
        self.assertEqual(len(b["articles"]), 1)
        self.assertEqual(b["official_events"][0]["retrieved_at"], NOW)
        self.assertEqual(self.health()["last_success_at"], LATER)
        self.assertEqual(
            self.health()["latest_relevant_event_at"], "2026-05-10T04:08:00+00:00"
        )
        self.assertEqual(
            len(list((self.root / "data/raw/aramco/payloads").glob("*"))), 2
        )
        self.assertEqual(len(list((self.root / "data/raw/aramco/polls").glob("*"))), 2)
        validate_snapshot(self.root, "aramco", read_snapshot(self.root, "aramco"))

    def test_changed_article_preserves_vintages_and_reversion(self):
        first = self.collect()
        initial_html = self.html
        self.html = self.html.replace(b"7.0 million", b"6.0 million")
        second = self.collect(LATER)
        self.assertEqual(len(second["articles"]), 2)
        self.assertEqual(
            second["articles"][1]["supersedes_revision_id"],
            first["articles"][0]["revision_id"],
        )
        self.assertEqual(second["official_events"][1]["available_at"], LATER)
        self.html = initial_html
        third = self.collect("2026-10-03T08:00:00+00:00")
        self.assertEqual(len(third["articles"]), 3)
        self.assertEqual(len({a["revision_id"] for a in third["articles"]}), 3)

    def test_cosmetic_html_changes_no_evidence_revision(self):
        first = self.collect()
        self.html = self.html.replace(b"<body>", b"<body><nav>Changed navigation</nav>")
        second = self.collect(LATER)
        self.assertEqual(first, second)
        self.assertEqual(
            len(list((self.root / "data/raw/aramco/payloads").glob("*"))), 3
        )

    def test_classifier_revision_preserves_prior_evidence(self):
        with patch(
            "backend.collectors.monitoring.official_store.VERSION",
            "saudi-official-keywords-v2",
        ):
            first = self.collect()
        second = self.collect(LATER)
        third = self.collect("2026-10-03T08:00:00+00:00")
        self.assertEqual(len(second["articles"]), 2)
        self.assertEqual(second["articles"][0], first["articles"][0])
        self.assertEqual(second, third)

    def test_changed_to_irrelevant_retains_history_clears_current_freshness(self):
        self.collect()
        from backend.collectors.monitoring.official_sources import JsonLdParser

        p = JsonLdParser()
        p.feed(self.html.decode())
        obj = json.loads(p.scripts[0])
        obj["mainEntity"].update(
            headline="Community event", articleBody="<p>Local football match.</p>"
        )
        self.html = (
            '<script type="application/ld+json">' + json.dumps(obj) + "</script>"
        ).encode()
        result = self.collect(LATER)
        self.assertEqual(len(result["articles"]), 2)
        self.assertEqual(len(result["official_events"]), 1)
        self.assertFalse(result["articles"][-1]["relevant"])
        self.assertEqual(self.health()["latest_relevant_event_at"], "")

    def test_successful_poll_with_zero_relevant_articles(self):
        from backend.collectors.monitoring.official_sources import JsonLdParser

        p = JsonLdParser()
        p.feed(self.html.decode())
        obj = json.loads(p.scripts[0])
        obj["mainEntity"].update(
            headline="Community event", articleBody="<p>Football match.</p>"
        )
        self.html = (
            '<script type="application/ld+json">' + json.dumps(obj) + "</script>"
        ).encode()
        snapshot = self.collect()
        self.assertEqual(len(snapshot["articles"]), 1)
        self.assertEqual(snapshot["official_events"], [])
        self.assertEqual(snapshot["claims"], [])
        self.assertEqual(self.health()["poll_status"], "ok")
        self.assertEqual(self.health()["latest_relevant_event_at"], "")
        self.assertEqual(read_snapshot(self.root, "aramco"), snapshot)

    def test_evicted_article_is_still_revisited(self):
        self.collect()
        old_url = self.item["source_url"]
        new_url = old_url + "-new"
        old_html = self.html
        self.rss = self.rss.replace(old_url.encode(), new_url.encode()).replace(
            self.item["source_record_id"].encode(), b"different-native-guid"
        )
        new_html = old_html.replace(old_url.encode(), new_url.encode())
        requested = []

        def next_poll(url, source):
            requested.append(url)
            if url == ARAMCO_FEED:
                return response(self.rss, url)
            return response(old_html if url == old_url else new_html, url)

        result = collect_aramco(self.root, next_poll, lambda: LATER)
        self.assertIn(old_url, requested)
        self.assertIn(new_url, requested)
        self.assertEqual(len(result["articles"]), 2)

    def test_date_only_publication_not_assigned_effective_time(self):
        self.html = self.html.replace(b"2026-05-10T04:08:00Z", b"2026-05-10")
        result = self.collect()
        event = result["official_events"][0]
        self.assertEqual(event["published_at"], "")
        self.assertEqual(event["time_precision"], "day")
        self.assertEqual(event["available_at"], NOW)
        self.assertEqual(result["claims"][0]["observed_at"], "")

    def test_failed_article_does_not_commit_or_clear_success(self):
        self.collect()
        manifest = self.root / "data/clean/aramco/current.json"
        before = manifest.read_bytes()
        self.html = b"<html>Challenge page</html>"
        with self.assertRaises(SourceFormatError):
            self.collect(LATER)
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(self.health()["last_success_at"], NOW)
        self.assertEqual(self.health()["poll_status"], "failed")
        self.assertEqual(self.health()["last_attempt_at"], LATER)

    def test_staged_validation_failure_keeps_committed_pointer(self):
        self.collect()
        manifest = self.root / "data/clean/aramco/current.json"
        before = manifest.read_bytes()
        self.html = self.html.replace(b"7.0 million", b"6.0 million")
        with patch(
            "backend.collectors.monitoring.official_sync.validate_snapshot",
            side_effect=ValueError("bad staged rows"),
        ):
            with self.assertRaises(ValueError):
                self.collect(LATER)
        self.assertEqual(manifest.read_bytes(), before)

    def test_mid_commit_failure_keeps_previous_generation(self):
        snapshot = self.collect()
        manifest = self.root / "data/clean/aramco/current.json"
        before = manifest.read_bytes()
        with patch(
            "backend.collectors.monitoring.official_store.atomic_write_csv",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                commit_snapshot(self.root, "aramco", snapshot)
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(read_snapshot(self.root, "aramco"), snapshot)

    def test_validation_rejects_corruption_and_wrong_ownership(self):
        snapshot = self.collect()
        for field, value in [
            ("source", "saudi_energy"),
            ("available_at", "2000-01-01T00:00:00+00:00"),
            ("publication_revision_id", "missing"),
            ("claimed_status", "operating"),
            ("matched_rules_json", "[]"),
        ]:
            bad = copy.deepcopy(snapshot)
            bad["claims"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_snapshot(self.root, "aramco", bad)
        raw = self.root / snapshot["articles"][0]["raw_path"]
        raw.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            validate_snapshot(self.root, "aramco", snapshot)

    def test_committed_checksum_checked_on_read(self):
        self.collect()
        manifest = json.loads(
            (self.root / "data/clean/aramco/current.json").read_text()
        )
        seed_text(self.root / manifest["files"]["claims"]["path"], "bad\n")
        with self.assertRaises(ValueError):
            read_snapshot(self.root, "aramco")

    def test_ministry_failure_is_explicit_and_does_not_touch_aramco(self):
        self.collect()

        def unavailable(url, source):
            self.assertEqual(url, MINISTRY_NEWS)
            raise ConnectionError("Site unavailable")

        with self.assertRaises(ConnectionError):
            check_ministry(self.root, unavailable, lambda: LATER)
        self.assertEqual(self.health()["last_success_at"], NOW)
        self.assertEqual(self.health("saudi_energy")["poll_status"], "failed")
        self.assertEqual(self.health("saudi_energy")["last_success_at"], "")
        self.assertFalse((self.root / "data/clean/saudi_energy").exists())

    def test_reachable_ministry_page_not_misreported_as_collected(self):
        def ministry(url, source):
            return response(b"<html>Unverified actual format</html>", url)

        with self.assertRaisesRegex(SourceFormatError, "parser is not implemented"):
            check_ministry(self.root, ministry, lambda: NOW)
        self.assertEqual(self.health("saudi_energy")["poll_status"], "failed")
        self.assertTrue(list((self.root / "data/raw/saudi_energy/payloads").glob("*")))

    def test_sync_all_runs_aramco_and_defers_ministry_even_after_legacy_failure(self):
        called = []
        legacy_step = "jodi/01_sync_primary.py"
        ministry_step = "fast/check_saudi_energy.py"
        status_path = self.root / "sync_status.json"

        def run_job(command, *, cwd, timeout, env, stdout, stderr):
            step = env["SR_STEP"].split()[0]
            called.append(step)
            return ProcessOutcome(code=int(step in (legacy_step, ministry_step)))

        with (
            patch(
                "backend.orchestration.step_execution.run_job_process",
                side_effect=run_job,
            ),
            patch("backend.orchestration.runner.ROOT", self.root),
            patch(
                "subprocess.Popen",
                side_effect=AssertionError("Unexpected child process"),
            ) as popen,
            patch("builtins.print"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch("backend.collectors.monitoring.provider_state.report_noncollection"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch.dict(
                "os.environ",
                {
                    "SR_SYNC_STATUS_PATH": str(status_path),
                    "SR_ASSESSMENT_PENDING_PATH": str(
                        self.root / "assessment_pending.json"
                    ),
                    "SR_STORAGE_DIR": str(self.root / "data/db"),
                    "SR_STORAGE_LOCK_DIR": str(self.root / "storage-locks"),
                    "SR_STORAGE_TEMP_DIR": str(self.root / "storage-tmp"),
                    "SR_LOG_DIR": str(self.root / "logs"),
                },
            ),
            self.assertRaises(SystemExit) as error,
        ):
            run_sync_all(["--no-browser"])

        popen.assert_not_called()
        self.assertEqual(error.exception.code, 1)
        self.assertEqual(
            json.loads(status_path.read_text())["failed"],
            [{"step": legacy_step, "exit": 1}],
        )
        self.assertLess(
            called.index(legacy_step), called.index("fast/collect_aramco.py")
        )
        self.assertLess(
            called.index("fast/collect_aramco.py"),
            called.index("fast/validate_aramco.py"),
        )
        self.assertNotIn("fast/check_saudi_energy.py", called)


if __name__ == "__main__":
    unittest.main()
