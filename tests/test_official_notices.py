import json
import re
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import requests

from backend.collectors.monitoring.notices import (
    collect_source,
    run,
    parse_somo_article,
    parse_somo_index,
    publication_date_ar,
    URLS,
)
from backend.collectors.monitoring.notice_rules import classify
from backend.collectors.monitoring.official_sources import (
    official_url,
    SourceFormatError,
)
from backend.collectors.monitoring.official_store import (
    read_snapshot,
    validate_snapshot,
)
from backend.collectors.monitoring.infrastructure import official_status, decide

NOW = "2026-10-11T08:00:00+00:00"
LATER = "2026-10-12T08:00:00+00:00"
URL = "https://www.somooil.gov.iq/ar/news/126"


def response(body, url):
    return SimpleNamespace(
        content=body, url=url, status_code=200, headers={"Content-Type": "text/html"}
    )


def article(text, title="Official notice"):
    return (
        "<main><article><h1>"
        + title
        + '</h1><p>١ أيلول ٢٠٢٦</p><div class="fr-view"><p>'
        + text
        + "</p></div></article></main>"
    ).encode()


class NoticeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.body = article("The refinery is shut down.")
        self.index = b'<title>SOMO</title><a href="/ar/news/126">Notice</a><a href="/ar/news/126">Duplicate</a>'
        self.calls = []

    def fetch(self, url, source):
        self.calls.append(url)
        if url.endswith("/robots.txt"):
            return response(b"User-agent: *\nDisallow: /admin", url)
        return response(self.index if url == URLS["iraq_somo"] else self.body, url)

    def collect(self, clock=NOW, fetcher=None):
        return collect_source(
            "iraq_somo", self.root, fetcher or self.fetch, lambda: clock
        )

    def snapshot(self):
        return read_snapshot(self.root, "iraq_somo")

    def test_deduplication_repeated_poll_does_not_renew_availability(self):
        self.assertEqual(self.collect()["status"], "ok")
        first = self.snapshot()
        self.assertEqual(len(first["articles"]), 1)
        self.collect(LATER)
        self.assertEqual(first, self.snapshot())
        self.assertEqual(self.calls.count(URL), 2)
        health = json.loads((self.root / "state/iraq_somo_health.json").read_text())
        self.assertEqual(health["last_success_at"], LATER)
        self.assertEqual(health["latest_relevant_event_date"], "2026-09-01")
        self.assertEqual(first["claims"][0]["retrieved_at"], NOW)

    def test_correction_and_irrelevant_revision_preserve_history(self):
        self.collect()
        self.body = article("The refinery has resumed operations.")
        self.collect(LATER)
        data = self.snapshot()
        self.assertEqual(len(data["articles"]), 2)
        self.assertEqual(
            {
                r["claimed_status"]
                for r in data["claims"]
                if r["claim_type"] == "status_statement"
            },
            {"shut", "operating"},
        )
        self.body = article("A scholarship ceremony was held.")
        self.collect(LATER)
        data = self.snapshot()
        self.assertEqual(len(data["articles"]), 3)
        self.assertFalse(data["articles"][-1]["relevant"])
        self.assertEqual(len(data["official_events"]), 2)
        validate_snapshot(self.root, "iraq_somo", data)

    def test_source_failure_preserves_generation_and_last_success(self):
        self.collect()
        pointer = (self.root / "data/clean/iraq_somo/current.json").read_bytes()

        def outage(url, source):
            raise requests.ConnectionError("offline")

        self.assertEqual(self.collect(LATER, outage)["status"], "failed")
        self.assertEqual(
            pointer, (self.root / "data/clean/iraq_somo/current.json").read_bytes()
        )
        health = json.loads((self.root / "state/iraq_somo_health.json").read_text())
        self.assertEqual(health["last_success_at"], NOW)
        self.assertEqual(health["last_attempt_at"], LATER)

    def test_partial_articles_and_future_success_do_not_erase_history(self):
        self.collect()
        self.index += b'<a href="/ar/news/125">Second</a>'

        def partial(url, source):
            if url.endswith("/125"):
                raise requests.ConnectionError("offline")
            return self.fetch(url, source)

        self.assertEqual(self.collect(LATER, partial)["status"], "partial")
        self.assertEqual(len(self.snapshot()["articles"]), 1)

    def test_robots_disallow_and_challenge_prevent_page_requests(self):
        def deny(url, source):
            self.calls.append(url)
            return response(b"User-agent: *\nDisallow: /", url)

        self.assertEqual(self.collect(fetcher=deny)["status"], "permission_required")
        self.assertEqual(len(self.calls), 1)

        def challenge(url, source):
            return response(b"<html>Just a moment</html>", url)

        self.assertEqual(
            self.collect(fetcher=challenge)["status"], "permission_required"
        )

    def test_403_and_404_are_not_empty_successes(self):
        for code, status in [(403, "permission_required"), (404, "unavailable")]:

            def denied(url, source):
                r = requests.Response()
                r.status_code, r.url, r._content = code, url, b"denied"
                raise requests.HTTPError(response=r)

            self.assertEqual(self.collect(fetcher=denied)["status"], status)
            self.assertFalse((self.root / "data/clean/iraq_somo/current.json").exists())

    def test_unverified_source_format_stays_gated_even_after_http200(self):
        result = collect_source("cpc", self.root, self.fetch, lambda: NOW)
        self.assertEqual(result["status"], "unavailable")
        self.assertFalse((self.root / "data/clean/cpc/current.json").exists())

    def test_malformed_index_and_article_fail_closed(self):
        with self.assertRaises(SourceFormatError):
            parse_somo_index(b"<html>blocked</html>", URL)
        with self.assertRaises(SourceFormatError):
            parse_somo_article(b"<main>Missing</main>", URL)
        with self.assertRaises(SourceFormatError):
            publication_date_ar("yesterday")
        with self.assertRaises(SourceFormatError):
            official_url("https://evil.test/ar/news/1", "iraq_somo")

    def test_incident_denial_plan_and_consideration_never_imply_shutdown(self):
        for text in [
            "A tanker incident occurred in the Red Sea.",
            "The refinery is not shut down.",
            "The refinery will be shut down.",
            "Libya oil authorities are considering declaring force majeure.",
            "An attack on the pipeline did not halt oil exports.",
        ]:
            rows = classify(text)
            self.assertTrue(rows, text)
            self.assertEqual({r["claimed_status"] for r in rows}, {"unknown"})

    def test_all_requested_regions_and_asset_kinds_are_deterministic(self):
        for location in [
            "Red Sea",
            "Strait of Hormuz",
            "Gulf of Oman",
            "Suez Canal",
            "Bab el-Mandeb",
        ]:
            rows = classify(
                f"A maritime advisory reports an incident in the {location}."
            )
            self.assertTrue(any(r["region_id"] != "unspecified" for r in rows))
        for kind in ["pipeline", "export terminal", "refinery", "oilfield"]:
            self.assertTrue(classify(f"The {kind} was shut down."))

    def test_reported_quantities_do_not_become_lost_supply(self):
        rows = classify(
            "The refinery has capacity of 1.5 million barrels per day and storage of 30,000 barrels."
        )
        quantities = [r for r in rows if r.get("value")]
        self.assertEqual(
            [(r["value"], r["unit"]) for r in quantities],
            [("1500000.0", "barrels/day"), ("30000", "barrels")],
        )
        self.assertTrue(all(r["claimed_status"] == "unknown" for r in quantities))

    def test_arabic_reported_volume_preserves_explicit_unit(self):
        rows = classify(
            "تحميل شحنة إضافية من منتوج النفثا في ميناء خور الزبير بكمية تبلغ 30 ألف طن."
        )
        quantities = [r for r in rows if r.get("value")]
        self.assertEqual(
            [(r["value"], r["unit"]) for r in quantities], [("30000", "tonnes")]
        )
        self.assertEqual(quantities[0]["asset_id"], "khor_al_zubair")

    def test_contradictory_statements_retained_and_no_arbitrary_winner(self):
        self.body = article(
            "The refinery is shut down. The refinery is operating normally."
        )
        self.collect()
        claims = [
            r
            for r in self.snapshot()["claims"]
            if r["claim_type"] == "status_statement"
        ]
        self.assertEqual({r["claimed_status"] for r in claims}, {"shut", "operating"})
        # Exercise the existing inference conflict policy with its strict subject grammar.
        config = {
            "assets": [{"official_subject_pattern": r"The refinery"}],
            "official_freshness_days": 60,
        }
        cutoff = __import__("datetime").datetime.fromisoformat(NOW)
        official = official_status(claims, cutoff, config)
        self.assertTrue(official["contradictory"])
        self.assertEqual(
            decide(official, {"state": "missing"}, {"state": "missing"})[0],
            "conflicting_evidence",
        )

    def test_stale_notice_is_not_refreshed_by_retrieval(self):
        self.collect()
        config = {
            "assets": [{"official_subject_pattern": r"The refinery"}],
            "official_freshness_days": 30,
        }
        cutoff = __import__("datetime").datetime.fromisoformat(NOW)
        official = official_status(self.snapshot()["claims"], cutoff, config)
        self.assertFalse(official["fresh"])
        self.assertEqual(
            decide(official, {"state": "missing"}, {"state": "missing"})[0], "unknown"
        )

    def test_validator_detects_tampered_claim(self):
        self.collect()
        data = self.snapshot()
        data["claims"][0]["claimed_status"] = "operating"
        with self.assertRaises(ValueError):
            validate_snapshot(self.root, "iraq_somo", data)

    def test_sync_registration_and_validation(self):
        from backend.collectors.monitoring.registry import SOURCE_PIPELINES

        self.assertTrue(any(p.source == "official_notices" for p in SOURCE_PIPELINES))
        self.collect()
        run(self.root, validate=True)

    def poll(self):
        return json.loads(
            next((self.root / "data/raw/iraq_somo/polls").glob("*.json")).read_text()
        )

    def test_paragraph_boundaries_do_not_assign_context_across_blocks(self):
        body = b'<main><article><h1>Notice</h1><p>1 \xd8\xa3\xd9\x8a\xd9\x84\xd9\x88\xd9\x84 2026</p><div class="fr-view"><p>Oil pipeline project</p><p>A software restart was completed</p></div></article></main>'
        a = parse_somo_article(body, URL)
        self.assertIn("\n", a["text"])
        self.assertFalse(
            any(r["claim_type"] == "restart_mention" for r in classify(a["text"]))
        )

    def test_multiple_assets_preserve_volume_without_assigning_it_to_one(self):
        rows = classify(
            "ZEFYROS is heading to Khor Zubair to load 30 thousand tonnes of oil."
        )
        quantity = next(r for r in rows if r.get("value"))
        self.assertEqual(
            (quantity["value"], quantity["unit"], quantity["asset_id"]),
            ("30000", "tonnes", ""),
        )
        self.assertEqual(quantity["claimed_status"], "unknown")

    def test_quantity_unicode_units_and_malformed_numbers(self):
        for literal, value, unit in [
            ("٣٠ ألف طن", "30000", "tonnes"),
            ("١٫٥ مليون برميل يومياً", "1500000.0", "barrels/day"),
            ("750,000 b/d", "750000", "barrels/day"),
            ("12 tonnes per year", "12", "tonnes/year"),
            ("100 barrels daily", "100", "barrels/day"),
            ("100 barrels/day", "100", "barrels/day"),
        ]:
            rows = classify("Oil capacity is " + literal + ".")
            q = next(r for r in rows if r.get("value"))
            self.assertEqual((q["value"], q["unit"]), (value, unit))
        for literal in ["1,5 million bpd", "12,00 bpd", "2 tonnes per month"]:
            self.assertFalse(
                any(
                    r.get("value") for r in classify("Oil capacity is " + literal + ".")
                ),
                literal,
            )

    def test_named_asset_context_and_force_majeure_are_explicit(self):
        rows = classify("Force majeure has been declared at Sharara oilfield.")
        fm = next(r for r in rows if r["claim_type"] == "force_majeure_statement")
        self.assertEqual(
            (fm["asset_id"], fm["claimed_status"]),
            ("sharara_oilfield", "force_majeure_declared"),
        )
        rows = classify("The NOC has lifted force majeure at Sharara oilfield.")
        self.assertTrue(
            any(r["claimed_status"] == "force_majeure_lifted" for r in rows)
        )
        for sentence in [
            "Force majeure may be declared at Sharara oilfield.",
            "The NOC has not declared force majeure at Sharara oilfield.",
            "The NOC will declare force majeure at Sharara oilfield.",
        ]:
            self.assertTrue(classify(sentence))
            self.assertTrue(
                all(r["claimed_status"] == "unknown" for r in classify(sentence))
            )
        self.assertTrue(
            any(
                r["claimed_status"] == "shut"
                for r in classify("Sharara oilfield is shut down.")
            )
        )

    def test_frozen_classifier_versions_replay_previous_vintages(self):
        from backend.collectors.monitoring.notice_rules import VERSION
        from backend.collectors.monitoring.official_store import (
            add_articles,
            archive,
            commit_snapshot,
        )
        from unittest.mock import patch

        for i, version in enumerate(
            [
                "official-disruption-notices-v1",
                "official-disruption-notices-v2",
                "official-disruption-notices-v3",
                VERSION,
            ]
        ):
            a = parse_somo_article(self.body, URL)
            meta = archive(self.root, "iraq_somo", response(self.body, URL), NOW)
            with patch(
                "backend.collectors.monitoring.official_store.NOTICE_VERSION", version
            ):
                snapshot = add_articles(self.snapshot(), "iraq_somo", [(a, meta)])
                commit_snapshot(self.root, "iraq_somo", snapshot)
            self.assertEqual(len(snapshot["articles"]), i + 1)
        validate_snapshot(self.root, "iraq_somo", snapshot)

    def test_denied_robots_is_archived_and_unchanged_poll_retains_manifest(self):
        def deny(url, source):
            return response(b"User-agent: *\nDisallow: /", url)

        self.collect(fetcher=deny)
        poll = self.poll()
        self.assertTrue(poll["responses"][0]["raw_path"])
        self.assertIsNone(poll["discovered_count"])
        self.collect()
        path = self.root / "data/clean/iraq_somo/current.json"
        before = path.read_bytes()
        self.collect(LATER)
        self.assertEqual(path.read_bytes(), before)

    def test_total_article_network_failure_is_failed_not_empty_or_unavailable(self):
        def outage(url, source):
            if re.search(r"/news/\d+", url):
                raise requests.ConnectionError("offline")
            return self.fetch(url, source)

        self.assertEqual(self.collect(fetcher=outage)["status"], "failed")

    def test_article_rate_limit_stops_source_and_preserves_failure_response(self):
        self.index += b'<a href="/ar/news/125">Second</a>'

        def limited(url, source):
            if url == URL:
                r = requests.Response()
                r.status_code, r.url, r._content = 429, url, b"rate limited"
                r.headers["Retry-After"] = "60"
                raise requests.HTTPError(response=r)
            return self.fetch(url, source)

        self.assertEqual(self.collect(fetcher=limited)["status"], "failed")
        poll = self.poll()
        self.assertEqual(poll["deferred_current_count"], 1)
        self.assertTrue(
            any(r["http_status"] == 429 and r["raw_path"] for r in poll["responses"])
        )
        self.assertNotIn("https://www.somooil.gov.iq/ar/news/125", self.calls)

    def test_oversized_current_listing_rotates_deferred_articles(self):
        self.index = (
            "<title>SOMO</title>"
            + "".join(f'<a href="/ar/news/{i}">Notice</a>' for i in range(50))
        ).encode()
        self.collect()
        day_one = {a["source_record_id"] for a in self.snapshot()["articles"]}
        self.assertEqual(len(day_one), 30)
        self.collect(LATER)
        self.assertGreater(len(self.snapshot()["articles"]), 30)

    def test_public_fetcher_checks_redirect_robots_before_request_and_paces(self):
        from backend.collectors.monitoring.notices import (
            PublicNoticeFetcher,
            AccessRestricted,
        )
        from urllib.robotparser import RobotFileParser
        from unittest.mock import patch

        robot = RobotFileParser()
        robot.parse(["User-agent: *", "Disallow: /blocked", "Crawl-delay: 2"])
        sleeps = []
        client = PublicNoticeFetcher(sleeper=sleeps.append, timer=lambda: 0)
        client.set_policy(URL, robot)
        redirect = response(b"redirect", URL)
        redirect.status_code, redirect.headers = 302, {"Location": "/blocked"}
        with patch(
            "backend.collectors.monitoring.notices.get", return_value=redirect
        ) as get:
            with self.assertRaises(AccessRestricted):
                client(URL, "iraq_somo")
            self.assertEqual(get.call_count, 1)
        with patch(
            "backend.collectors.monitoring.notices.get",
            return_value=response(b"ok", URL),
        ):
            client(URL, "iraq_somo")
        self.assertEqual(sleeps, [2])

    def test_source_failure_does_not_prevent_other_source_attempts(self):
        from unittest.mock import patch

        with patch(
            "backend.collectors.monitoring.notices.collect_source",
            side_effect=lambda source, *args: {
                "source": source,
                "status": "failed" if source == "ukmto" else "unavailable",
                "detail": "test",
            },
        ) as collect:
            results = run(self.root)
        self.assertEqual(len(results), 6)
        self.assertEqual(collect.call_count, 6)

    def test_a_disabled_source_is_left_out(self):
        from unittest.mock import patch

        module = "backend.collectors.monitoring.notices"
        with (
            patch(f"{module}.enabled", side_effect=lambda key, *_: key != "libya_noc"),
            patch(
                f"{module}.collect_source",
                side_effect=lambda source, *_: dict(
                    source=source, status="ok", detail=""
                ),
            ),
        ):
            results = run(self.root)
        self.assertEqual(len(results), 5)
        self.assertNotIn("libya_noc", {row["source"] for row in results})

    def test_retry_after_cooldown_does_not_make_requests(self):
        from backend.collectors.monitoring.notices import retry_until

        self.assertEqual(retry_until("60", NOW), "2026-10-11T08:01:00+00:00")
        self.assertEqual(
            retry_until("Sun, 11 Oct 2026 08:02:00 GMT", NOW),
            "2026-10-11T08:02:00+00:00",
        )
        path = self.root / "state/iraq_somo_notice_backoff.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"retry_until": "2026-10-11T08:01:00+00:00"}))
        self.assertEqual(self.collect()["status"], "failed")
        self.assertFalse(self.calls)

    def test_corrupt_source_health_does_not_stop_collection(self):
        path = self.root / "state/iraq_somo_health.json"
        path.parent.mkdir(parents=True)
        path.write_text("malformed")
        self.assertEqual(self.collect()["status"], "ok")
        self.assertEqual(json.loads(path.read_text())["poll_status"], "ok")

    def test_unexpected_source_failure_does_not_skip_remaining_sources(self):
        from unittest.mock import patch

        def broken(source, *args):
            if source == "ukmto":
                raise OSError("unable to write source state")
            return {"source": source, "status": "unavailable", "detail": "test"}

        with patch(
            "backend.collectors.monitoring.notices.collect_source", side_effect=broken
        ) as collect:
            results = run(self.root)
        self.assertEqual(len(results), 6)
        self.assertEqual(results[0]["status"], "failed")
        self.assertEqual(collect.call_count, 6)

    def test_notice_publication_has_deterministic_event_type(self):
        self.collect()
        self.assertEqual(
            self.snapshot()["official_events"][0]["event_type"], "shutdown"
        )

    def test_named_aliases_do_not_match_inside_unrelated_words(self):
        rows = classify(
            "A tanker incident occurred near Ceyhanville in the Red Seabed."
        )
        self.assertTrue(rows)
        self.assertTrue(
            all(r["asset_id"] == "" and r["region_id"] == "unspecified" for r in rows)
        )

    def test_public_fetcher_requires_policy_for_direct_cross_origin_links(self):
        from backend.collectors.monitoring.notices import (
            PublicNoticeFetcher,
            AccessRestricted,
        )
        from unittest.mock import patch

        client = PublicNoticeFetcher()
        client.set_policy(URL, None)
        with patch("backend.collectors.monitoring.notices.get") as get:
            with self.assertRaises(AccessRestricted):
                client("https://somooil.gov.iq/ar/news/126", "iraq_somo")
            get.assert_not_called()

    def test_native_id_deduplicates_query_aliases_and_historical_revisits(self):
        self.collect()
        self.index = b'<title>SOMO</title><a href="/ar/news/126?tracking=new">One</a><a href="/ar/news/126?tracking=other">Duplicate</a>'
        self.calls.clear()
        self.collect(LATER)
        article_calls = [u for u in self.calls if "/news/126" in u]
        self.assertEqual(article_calls, [URL + "?tracking=new"])
        self.assertEqual(len(self.snapshot()["articles"]), 2)
        self.assertEqual(len({a["record_id"] for a in self.snapshot()["articles"]}), 1)

    def test_all_blocked_notices_set_access_restricted_hold_and_clear_on_recovery(self):
        from datetime import datetime
        from backend.common.source_hold import read_hold

        def blocked_fetcher(url, source):
            response = type(
                "Response",
                (),
                dict(status_code=403, url=url, content=b"forbidden", headers={}),
            )()
            raise requests.HTTPError("403 Forbidden", response=response)

        results = run(self.root, fetcher=blocked_fetcher, clock=lambda: NOW)
        self.assertTrue(all(r["status"] == "permission_required" for r in results))
        health = json.loads(
            (self.root / "state/official_notices_health.json").read_text()
        )
        self.assertEqual(health["poll_status"], "permission_required")
        hold = read_hold(
            self.root,
            "official_notices",
            now=datetime.fromisoformat(NOW),
        )
        self.assertIsNotNone(hold)
        self.assertEqual(hold["kind"], "access_restricted")

        # When any sub-source recovers (iraq_somo succeeds), the hold clears automatically.
        def recovering_fetcher(url, source):
            if source == "iraq_somo":
                return self.fetch(url, source)
            return blocked_fetcher(url, source)

        recovered = run(self.root, fetcher=recovering_fetcher, clock=lambda: LATER)
        self.assertTrue(any(r["status"] == "ok" for r in recovered))
        self.assertIsNone(
            read_hold(
                self.root,
                "official_notices",
                now=datetime.fromisoformat(LATER),
            )
        )


if __name__ == "__main__":
    unittest.main()
