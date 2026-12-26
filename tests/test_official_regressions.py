"""Regression cases from the Saudi collector review; no network or live writes."""

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import requests

from backend.collectors.monitoring.official_rules import classify
from backend.collectors.monitoring.official_sources import (
    ARAMCO_FEED,
    JsonLdParser,
    parse_aramco_feed,
)
from backend.collectors.monitoring.official_store import (
    commit_snapshot,
    read_snapshot,
    validate_snapshot,
    digest,
    add_articles,
)
from backend.collectors.monitoring.official_sync import collect_aramco
from test_official_collectors import response, aramco_fixture, NOW, LATER


class OfficialRegressions(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rss, self.html = aramco_fixture()
        self.item = parse_aramco_feed(self.rss)[0]
        self.url = self.item["source_url"]

    def collect(self, fetcher=None, at=NOW):
        def default(url, source):
            return response(self.rss if url == ARAMCO_FEED else self.html, url)

        return collect_aramco(self.root, fetcher or default, lambda: at)

    def article_text(self, text):
        parser = JsonLdParser()
        parser.feed(self.html.decode())
        obj = json.loads(parser.scripts[0])
        obj["mainEntity"].update(
            headline="Official operations update", articleBody="<p>" + text + "</p>"
        )
        return (
            '<script type="application/ld+json">' + json.dumps(obj) + "</script>"
        ).encode()

    def new_feed(self, url, guid):
        return self.rss.replace(self.url.encode(), url.encode()).replace(
            self.item["source_record_id"].encode(), guid.encode()
        )

    def test_url_migration_preserves_native_identity_history_and_aliases(self):
        first = self.collect()
        new = self.url + "-renamed"
        rss = self.new_feed(new, self.item["source_record_id"])
        html = self.html.replace(self.url.encode(), new.encode())
        requested = []

        def moved(url, source):
            requested.append(url)
            return response(rss if url == ARAMCO_FEED else html, url)

        second = self.collect(moved, LATER)
        third = self.collect(moved, "2026-10-03T08:00:00+00:00")
        self.assertEqual(len({a["record_id"] for a in second["articles"]}), 1)
        self.assertEqual(len(second["articles"]), 2)
        self.assertEqual(second["articles"][0], first["articles"][0])
        self.assertEqual(
            second["articles"][1]["supersedes_revision_id"],
            first["articles"][0]["revision_id"],
        )
        self.assertEqual(set(second["articles"][1]["url_aliases"]), {self.url, new})
        self.assertNotIn(self.url, requested)
        self.assertEqual(second, third)

    def test_verified_official_redirect_can_change_canonical_url(self):
        self.collect()
        new = self.url + "-canonical"

        def redirect(url, source):
            if url == ARAMCO_FEED:
                return response(self.rss, url)
            return response(self.html.replace(self.url.encode(), new.encode()), new)

        result = self.collect(redirect, LATER)
        self.assertEqual(len({a["record_id"] for a in result["articles"]}), 1)
        self.assertEqual(result["articles"][-1]["source_url"], new)
        self.assertEqual(set(result["articles"][-1]["url_aliases"]), {self.url, new})

    def test_historical_404_preserves_old_evidence_and_commits_new_article(self):
        first = self.collect()
        new = self.url + "-new"
        rss = self.new_feed(new, "new-native-id")
        html = self.html.replace(self.url.encode(), new.encode())

        def old_gone(url, source):
            if url == self.url:
                raise requests.HTTPError("404 Not Found")
            return response(rss if url == ARAMCO_FEED else html, url)

        result = self.collect(old_gone, LATER)
        self.assertEqual(len(result["articles"]), 2)
        self.assertEqual(first["articles"][0], result["articles"][0])
        health = json.loads((self.root / "state/aramco_health.json").read_text())
        self.assertEqual(health["poll_status"], "partial")
        self.assertEqual(health["last_success_at"], NOW)
        self.assertIn("historical-only", health["detail"])
        polls = [
            json.loads(p.read_text())
            for p in (self.root / "data/raw/aramco/polls").glob("*.json")
        ]
        partial = next(p for p in polls if p["status"] == "partial")
        self.assertEqual(partial["historical_errors"][0]["source_url"], self.url)
        validate_snapshot(self.root, "aramco", result)

    def test_broken_historical_html_does_not_block_current_feed(self):
        self.collect()
        new = self.url + "-new"
        rss = self.new_feed(new, "new-native-id")
        html = self.html.replace(self.url.encode(), new.encode())

        def broken(url, source):
            return response(
                rss
                if url == ARAMCO_FEED
                else (b"<html>blocked</html>" if url == self.url else html),
                url,
            )

        result = self.collect(broken, LATER)
        self.assertEqual(len(result["articles"]), 2)
        self.assertEqual(
            json.loads((self.root / "state/aramco_health.json").read_text())[
                "poll_status"
            ],
            "partial",
        )

    def test_current_feed_failure_still_keeps_previous_snapshot(self):
        self.collect()
        pointer = self.root / "data/clean/aramco/current.json"
        before = pointer.read_bytes()

        def failed(url, source):
            if url == ARAMCO_FEED:
                return response(self.rss, url)
            raise requests.HTTPError("404 Not Found")

        with self.assertRaises(requests.HTTPError):
            self.collect(failed, LATER)
        self.assertEqual(pointer.read_bytes(), before)

    def test_missing_extra_or_modified_claims_are_rejected_before_commit(self):
        snapshot = self.collect()
        pointer = self.root / "data/clean/aramco/current.json"
        before = pointer.read_bytes()
        for mutation in (
            "remove_all",
            "remove_one",
            "change_text",
            "change_rules",
            "change_status",
            "change_value",
        ):
            bad = copy.deepcopy(snapshot)
            if mutation == "remove_all":
                bad["claims"] = []
            elif mutation == "remove_one":
                bad["claims"].pop()
            elif mutation == "change_text":
                bad["claims"][0]["claim_text"] = "Made up assertion"
            elif mutation == "change_rules":
                bad["claims"][0]["matched_rules_json"] = '["fake:rule"]'
            elif mutation == "change_status":
                bad["claims"][0]["claimed_status"] = "shut"
            else:
                bad["claims"][0]["value"] = "100"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                commit_snapshot(self.root, "aramco", bad)
            self.assertEqual(pointer.read_bytes(), before)
        bad = copy.deepcopy(snapshot)
        extra = copy.deepcopy(bad["claims"][0])
        extra["record_id"] += "extra"
        extra["revision_id"] += "extra"
        bad["claims"].append(extra)
        with self.assertRaises(ValueError):
            validate_snapshot(self.root, "aramco", bad)

    def test_legacy_classifier_vintages_replay_and_cannot_lose_claims(self):
        with patch(
            "backend.collectors.monitoring.official_store.VERSION",
            "saudi-official-keywords-v1",
        ):
            first = self.collect()
        with patch(
            "backend.collectors.monitoring.official_store.VERSION",
            "saudi-official-keywords-v2",
        ):
            second = self.collect(at=LATER)
        third = self.collect(at="2026-10-03T08:00:00+00:00")
        self.assertEqual(third["articles"][:2], second["articles"])
        validate_snapshot(self.root, "aramco", third)
        bad = copy.deepcopy(third)
        bad["claims"] = [
            c
            for c in bad["claims"]
            if c["publication_revision_id"] != first["articles"][0]["revision_id"]
        ]
        with self.assertRaises(ValueError):
            validate_snapshot(self.root, "aramco", bad)

    def test_existing_url_based_ids_survive_upgrade_and_url_migration(self):
        from backend.collectors.monitoring.official_sources import parse_aramco_article
        from backend.collectors.monitoring.official_store import archive, normalize

        legacy_id = "aramco:" + digest(self.url)
        meta = archive(self.root, "aramco", response(self.html, self.url), NOW)
        article = parse_aramco_article(self.html, self.item)
        with patch(
            "backend.collectors.monitoring.official_store.VERSION",
            "saudi-official-keywords-v2",
        ):
            row, event, claims = normalize(
                "aramco", article, meta, {"record_id": legacy_id}
            )
        first = {"articles": [row], "official_events": [event], "claims": claims}
        commit_snapshot(self.root, "aramco", first)
        new = self.url + "-new"
        rss = self.new_feed(new, self.item["source_record_id"])

        def moved(url, source):
            return response(
                rss
                if url == ARAMCO_FEED
                else self.html.replace(self.url.encode(), new.encode()),
                url,
            )

        result = self.collect(moved, LATER)
        self.assertEqual({a["record_id"] for a in result["articles"]}, {legacy_id})
        self.assertEqual(result["articles"][0], row)

    def test_structured_assertions_survive_storage_validation_and_repeat_sync(self):
        self.html = self.article_text(
            "Ras Tanura has shut down since 2026-09-30.\nPetroline has a capacity of 7.0 million barrels per day."
        )
        first = self.collect()
        second = self.collect(at=LATER)
        self.assertEqual(first, second)
        self.assertEqual(read_snapshot(self.root, "aramco"), first)
        asserted = [
            c for c in first["claims"] if c["claim_type"] == "status_statement"
        ][0]
        self.assertEqual(
            (asserted["claimed_status"], asserted["effective_from"]),
            ("shut", "2026-09-30"),
        )
        self.assertEqual(asserted["observed_at"], "")
        quantity = [
            c for c in first["claims"] if c["claim_type"] == "capacity_statement"
        ][0]
        self.assertEqual(
            (quantity["value"], quantity["unit"]), ("7000000", "barrels/day")
        )

    def test_historical_revisits_have_bounded_rotating_request_count(self):
        # Build a known archive from actual-format fixture variants with distinct IDs.
        from backend.collectors.monitoring.official_sources import parse_aramco_article
        from backend.collectors.monitoring.official_store import archive

        snapshots = {"articles": [], "official_events": [], "claims": []}
        for i in range(12):
            url = self.url + f"-{i}"
            item = {**self.item, "source_url": url, "source_record_id": f"guid-{i}"}
            html = self.html.replace(self.url.encode(), url.encode())
            meta = archive(self.root, "aramco", response(html, url), NOW)
            article = parse_aramco_article(html, item)
            snapshots = add_articles(snapshots, "aramco", [(article, meta)])
        commit_snapshot(self.root, "aramco", snapshots)
        called = []

        def fetcher(url, source):
            called.append(url)
            if url == ARAMCO_FEED:
                return response(self.rss, url)
            return response(self.html.replace(self.url.encode(), url.encode()), url)

        self.collect(fetcher, LATER)
        self.assertEqual(len(called), 7)  # feed + current release + five revisits
        day_one = set(called)
        called.clear()
        self.collect(fetcher, "2026-10-03T08:00:00+00:00")
        self.assertEqual(len(called), 7)
        self.assertNotEqual(day_one, set(called))


class OfficialRuleRegressions(unittest.TestCase):
    def structured(self, text):
        return [r for r in classify(text) if r["claim_type"].endswith("_statement")]

    def test_sentence_boundaries_never_transfer_shutdown_to_other_asset(self):
        rows = classify("Ras Tanura is operating. meanwhile, Yanbu shut down.")
        self.assertFalse(
            any(
                r["asset_id"] == "sa_ras_tanura"
                and r["claim_type"] == "shutdown_mention"
                for r in rows
            )
        )
        self.assertTrue(
            any(
                r["region_id"] == "sa_yanbu" and r["claim_type"] == "shutdown_mention"
                for r in rows
            )
        )

    def test_event_word_forms(self):
        for word, kind in [
            ("restarting", "restart_mention"),
            ("resuming", "restart_mention"),
            ("restoring", "restart_mention"),
            ("shutting down", "shutdown_mention"),
            ("suspending", "shutdown_mention"),
        ]:
            self.assertIn(
                kind,
                [
                    r["claim_type"]
                    for r in classify("The oil terminal is " + word + ".")
                ],
            )

    def test_asserted_status_is_separate_from_physical_inference(self):
        cases = [
            ("Ras Tanura has shut down.", "shut"),
            ("Petroline is operating normally.", "operating"),
            ("Petroline is operating at reduced capacity.", "operating_reduced"),
            ("The oil terminal is restarting.", "restarting"),
            ("Petroline restarted.", "operating"),
        ]
        for text, status in cases:
            self.assertEqual(self.structured(text)[0]["claimed_status"], status)

    def test_negated_conditional_multi_subject_and_relative_date_abstain(self):
        for text in [
            "Petroline is not shut down.",
            "Petroline may have shut down.",
            "If Petroline is shut down, Ras Tanura will restart.",
            "Petroline is operating and Ras Tanura is shut down.",
            "Petroline will restart next month.",
            "Petroline shut down yesterday.",
            "Petroline has a capacity of 7 million barrels per day, unlike Ras Tanura.",
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.structured(text), [])

    def test_dates_and_quantities_are_literal_and_typed(self):
        c = self.structured("Petroline will shut down on 2026-10-15 until 2026-10-20.")[
            0
        ]
        self.assertEqual(
            (c["claim_type"], c["effective_from"], c["effective_until"]),
            ("planned_status_statement", "2026-10-15", "2026-10-20"),
        )
        for text in [
            "Petroline will shut down on 2026-02-30.",
            "Petroline will shut down on 2026-10-20 until 2026-10-15.",
        ]:
            self.assertEqual(self.structured(text), [])
        c = self.structured("Petroline is operating at 750 thousand barrels per day.")[
            0
        ]
        self.assertEqual(
            (c["claim_type"], c["value"], c["unit"]),
            ("throughput_statement", "750000", "barrels/day"),
        )
        c = self.structured(
            "Saudi Arabia reduced oil production by 1.5 million barrels per day."
        )[0]
        self.assertEqual(
            (c["claim_type"], c["value"], c["claimed_status"]),
            ("production_reduction_statement", "1500000", "unknown"),
        )

    def test_decimal_quantity_is_not_split_into_sentences(self):
        c = self.structured("Petroline has a capacity of 7.5 million barrels per day.")[
            0
        ]
        self.assertEqual(c["value"], "7500000")


if __name__ == "__main__":
    unittest.main()
