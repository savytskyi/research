import json
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

from backend.collectors.mysteel.parser import (
    TITLE,
    parse_text,
    parse_article,
    listing,
    reference_date,
)
from backend.collectors.mysteel.analytics import metrics
from backend.collectors.mysteel._sync import (
    sync,
    ARCHIVE,
    Fetcher,
    AccessRestrictedError,
)
from backend.common.common import sha256_bytes
from storage_seed import seed_csv
from backend.storage.path_io import (
    data_digest,
    data_exists,
    read_data_bytes,
    read_dataset_csv,
)
from sync_entry import run_sync_all

URL = "https://www.mysteel.com/oilchem/a/26092411/SYNTHETIC.html"


def article_html(period="20260924", published="2026-09-24"):
    return f"""<meta name="publish" content="published at {published} 11:35:06">
    <h1 class="logo">Synthetic site</h1>
    <h1 class="content-title">{TITLE}（{period}）</h1>
    <div id="article-content" class="content-text">
      汽油12.34万吨，环比涨0.5%，柴油56万吨，环比下2.5%。
    </div>"""


def listing_html():
    return (
        f'<a href="{URL}" title="{TITLE}（20260924）">Example</a>'
        '<div class="page"><a href="/article/b2xsbp/2.html?keyWord=">下一页</a></div>'
        "<script>var pageListDomain = 'https://' + window.location.hostname + '/list';</script>"
    )


class ParserTests(unittest.TestCase):
    def test_directions_punctuation_units(self):
        for case in (
            {
                "text": "汽油123.45万吨，环比下跌3.21%；柴油678.91万吨，环比上涨0.67%",
                "gasoline": -3.21,
                "diesel": 0.67,
            },
            {
                "text": "汽油123.45万吨，环比持平；柴油678.91万吨，环比下降0.67%",
                "gasoline": 0,
                "diesel": -0.67,
            },
        ):
            with self.subTest(text=case["text"]):
                row = parse_text(case["text"], TITLE + "（20260924）")
                self.assertEqual(row["gasoline_inventory_tonnes"], 1234500)
                self.assertEqual(row["diesel_inventory_tonnes"], 6789100)
                self.assertEqual(row["gasoline_wow_pct"], case["gasoline"])
                self.assertEqual(row["diesel_wow_pct"], case["diesel"])

    def test_article_html(self):
        row = parse_article(article_html(), URL)
        self.assertEqual(row["period"], "2026-09-24")
        self.assertEqual(row["gasoline_inventory_tonnes"], 123400)
        self.assertEqual(row["diesel_inventory_tonnes"], 560000)
        self.assertEqual(row["published_at"], "2026-09-24T11:35:06+08:00")
        self.assertEqual(row["source_url"], URL)

    def test_single_character_down_direction(self):
        row = parse_article(article_html("20250508", "2025-05-08"), URL)
        self.assertEqual(row["diesel_inventory_tonnes"], 560000)
        self.assertEqual(row["diesel_wow_pct"], -2.5)

    def test_malformed_missing_and_ambiguous(self):
        for text in [
            "汽油123.45万吨，环比下跌3.21%",
            "汽油bad万吨柴油678万吨",
            "汽油-1万吨柴油678万吨",
            "汽油0万吨柴油678万吨",
            "汽油10万吨汽油11万吨柴油12万吨",
            "汽油10万吨环比上涨-2%柴油12万吨",
        ]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_text(text, TITLE + "（20260924）")

    def test_percentage_punctuation_and_unrecognized_reported_value(self):
        text = "汽油库存为123.45万吨，环比下降：3.21%；柴油678.91万吨，环比上涨:0.67%"
        row = parse_text(text, TITLE + "（20260924）")
        self.assertEqual(row["gasoline_wow_pct"], -3.21)
        self.assertEqual(row["diesel_wow_pct"], 0.67)
        with self.assertRaises(ValueError):
            parse_text(
                text.replace("下降：3.21%", "下降：未知%"), TITLE + "（20260924）"
            )

    def test_optional_percentage_not_substitute(self):
        row = parse_text("汽油123.45万吨，柴油678.91万吨", TITLE + "（20260924）")
        self.assertIsNone(row["gasoline_wow_pct"])
        with self.assertRaises(ValueError):
            parse_text("汽油环比下跌3.21%，柴油环比下跌0.67%", TITLE + "（20260924）")

    def test_dates(self):
        for body in ["本周期（20260924）", "截至2026年9月24日", "统计日期：2026-09-24"]:
            self.assertEqual(reference_date(TITLE, body), "2026-09-24")
        self.assertEqual(reference_date(TITLE + "（20260924）", ""), "2026-09-24")
        self.assertEqual(
            reference_date(
                TITLE + "（20260924）", "本周期（20260924）。截至20260917旧库存"
            ),
            "2026-09-24",
        )
        with self.assertRaises(ValueError):
            reference_date(
                TITLE + "（20260924）", "本周期（20260924），调查日期20260917"
            )
        with self.assertRaises(ValueError):
            reference_date(TITLE, "2026-09-25 17:00 发布")
        with self.assertRaises(ValueError):
            reference_date(TITLE + "（20260924）", "本周期（20260917）")
        with self.assertRaises(ValueError):
            reference_date(TITLE + "（20260230）", "")

    def test_publication_is_not_observation(self):
        html = article_html().replace(
            "published at 2026-09-24", "published at 2026-09-25"
        )
        self.assertEqual(parse_article(html, URL)["period"], "2026-09-24")

    def test_listing_pagination(self):
        articles, next_url = listing(listing_html(), ARCHIVE)
        self.assertEqual(list(articles), [URL])
        self.assertEqual(
            next_url, "https://www.mysteel.com/list/article/b2xsbp/2.html?keyWord="
        )


class SyncTests(unittest.TestCase):
    def setUp(self):
        switches = patch.dict(
            "os.environ",
            {"DATA_SOURCE_MYSTEEL_ENABLED": "true"},
        )
        switches.start()
        self.addCleanup(switches.stop)
        argv = patch("sys.argv", ["sync_all.py"])
        argv.start()
        self.addCleanup(argv.stop)
        health = patch("backend.markets.energy.health_report.write_health_report")
        health.start()
        self.addCleanup(health.stop)

    def test_upsert_incremental_duplicate_date_and_revisions(self):
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]
        duplicate_url = URL.replace("SYNTHETIC", "DUPLICATE")
        archive += f'<a href="{duplicate_url}">{TITLE}（20260924）</a>'
        calls = []

        def fetch(url, ttl):
            calls.append(url)
            return archive if url == ARCHIVE else article

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            first, counts = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual((len(first), counts["inserted"]), (1, 1))
            second, counts = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual(
                (len(second), counts["inserted"], counts["updated"]), (1, 0, 0)
            )
            article = article.replace("12.34", "13.34")
            third, counts = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual(counts["updated"], 1)
            self.assertEqual(third.iloc[0].gasoline_inventory_tonnes, 133400)
            self.assertEqual(third.iloc[0].combined_inventory_tonnes, 693400)

    def test_backfill_follows_pages_incremental_stops_and_preserves_history(self):
        article = article_html()
        archive = listing_html()
        second = "https://www.mysteel.com/list/article/b2xsbp/2.html?keyWord="
        old_url = URL.replace("26092411", "25092511")
        # First page spans the revision cutoff; initial backfill must still continue.
        archive += f'<a href="{old_url}">{TITLE}（20250925）</a>'
        old_article = article.replace("20260924", "20250925").replace(
            "2026-09-24", "2025-09-25"
        )
        calls = []

        def fetch(url, ttl):
            calls.append(url)
            if url == ARCHIVE:
                return archive
            if url == second:
                return f'<a href="{old_url}">{TITLE}（20250925）</a>'
            return old_article if url == old_url else article

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            first, _ = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual(len(first), 2)
            self.assertIn(second, calls)
            calls.clear()
            second_result, counts = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual(len(second_result), 2)
            self.assertIn(second, calls)
            self.assertNotIn(old_url, calls)
            self.assertEqual(counts["inserted"], 0)

    def test_partial_archive_is_not_marked_complete(self):
        archive = listing_html()
        article = article_html()

        def fetch(url, ttl):
            if url == ARCHIVE:
                return archive
            if url == URL:
                return article
            raise RuntimeError("403 inaccessible archive")

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            with (
                self.assertRaises(RuntimeError),
                self.assertLogs("mysteel", level="WARNING"),
            ):
                sync(data_dir=root / "data", state_dir=root / "state", fetch=fetch)
            state = json.loads((root / "state/mysteel_manifest.json").read_text())
            self.assertNotIn("archive_checked_at", state)
            self.assertFalse(state["archive_exhausted"])
            self.assertEqual(state["status"], "error")

    def test_failed_old_article_bypasses_bad_cached_response_on_retry(self):
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]
        old_url = URL.replace("26092411", "25092511")
        archive += f'<a href="{old_url}">{TITLE}（20250925）</a>'
        old_article = article.replace("20260924", "20250925").replace(
            "2026-09-24", "2025-09-25"
        )
        failed = True
        ttls = []

        def fetch(url, ttl):
            if url == ARCHIVE:
                return archive
            if url == old_url:
                ttls.append(ttl)
                return old_article.replace("12.34", "bad") if failed else old_article
            return article

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            # An unparseable article outside the recent window is a recorded history
            # gap ('partial'), not a failed sync.
            with self.assertLogs("mysteel", level="WARNING"):
                rows, counts = sync(
                    data_dir=root / "data", state_dir=root / "state", fetch=fetch
                )
            self.assertEqual(len(rows), 1)
            self.assertEqual(counts["historical_failures"], 1)
            state = json.loads((root / "state/mysteel_manifest.json").read_text())
            self.assertEqual(state["status"], "partial")
            self.assertEqual(state["articles"][old_url]["status"], "failed")
            failed = False
            rows, _ = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual(ttls[-1], 0)
            state = json.loads((root / "state/mysteel_manifest.json").read_text())
            self.assertEqual(state["status"], "ok")
            self.assertEqual(len(rows), 2)
            clean = root / "data/clean/mysteel"
            summary = json.loads((clean / "metrics.json").read_text())
            self.assertEqual(
                summary["_data_sha256"],
                data_digest(clean / "china_products_weekly.csv"),
            )

    def test_missing_stored_date_is_recovered_despite_parsed_manifest(self):
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]
        old_url = URL.replace("26092411", "25092511")
        archive += f'<a href="{old_url}">{TITLE}（20250925）</a>'
        old_article = article.replace("20260924", "20250925").replace(
            "2026-09-24", "2025-09-25"
        )

        def fetch(url, ttl):
            return (
                archive
                if url == ARCHIVE
                else old_article
                if url == old_url
                else article
            )

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            sync(data_dir=root / "data", state_dir=root / "state", fetch=fetch)
            path = root / "data/clean/mysteel/china_products_weekly.csv"
            rows = read_dataset_csv(path)
            seed_csv(path, rows[rows.period != "2025-09-25"])
            rows, counts = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertEqual(len(rows), 2)
            self.assertEqual(counts["inserted"], 1)

    def test_parser_upgrade_reprocesses_cached_history_automatically(self):
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]
        old_url = URL.replace("26092411", "25092511")
        archive += f'<a href="{old_url}">{TITLE}（20250925）</a>'
        old_article = article.replace("20260924", "20250925").replace(
            "2026-09-24", "2025-09-25"
        )
        calls = []

        def fetch(url, ttl):
            calls.append(url)
            return (
                archive
                if url == ARCHIVE
                else old_article
                if url == old_url
                else article
            )

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            sync(data_dir=root / "data", state_dir=root / "state", fetch=fetch)
            state_path = root / "state/mysteel_manifest.json"
            state = json.loads(state_path.read_text())
            state.pop("parser_version")
            state_path.write_text(json.dumps(state))
            calls.clear()
            _, counts = sync(
                data_dir=root / "data", state_dir=root / "state", fetch=fetch
            )
            self.assertIn(old_url, calls)
            self.assertEqual(counts["parsed"], 2)
            self.assertEqual(counts["updated"], 0)

    def test_blocked_discovery_reparses_saved_html_without_more_requests(self):
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]

        def initial(url, ttl):
            return archive if url == ARCHIVE else article

        class Blocked:
            def __init__(self):
                self.calls = []

            def __call__(self, url, ttl):
                self.calls.append(url)
                raise AccessRestrictedError("CAPTCHA")

            def cached(self, url):
                return article.replace("12.34", "13.34")

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            sync(data_dir=root / "data", state_dir=root / "state", fetch=initial)
            state_path = root / "state/mysteel_manifest.json"
            state = json.loads(state_path.read_text())
            state.pop("parser_version")
            state_path.write_text(json.dumps(state))
            blocked = Blocked()
            with (
                self.assertRaises(RuntimeError),
                self.assertLogs("mysteel", level="WARNING"),
            ):
                sync(data_dir=root / "data", state_dir=root / "state", fetch=blocked)
            self.assertEqual(blocked.calls, [ARCHIVE])
            state = json.loads(state_path.read_text())
            self.assertEqual(state["status"], "error")
            self.assertIsNone(state["parser_version"])
            summary = json.loads((root / "data/clean/mysteel/metrics.json").read_text())
            self.assertEqual(summary["gasoline"]["current"], 133400)

    def test_real_fetcher_run_writes_csv_not_over_article_cache(self):
        """Regression (2026-10-12..11-15): the evidence-migration loop reused `path`, so the merged CSV was
        written over the newest article's HTML cache; the CSV itself stayed frozen and the article then
        failed to parse on every other run."""
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]
        pages = {ARCHIVE: archive, URL: article}

        def get(url, **kwargs):
            return SimpleNamespace(apparent_encoding="utf-8", text=pages[url], url=url)

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
            patch("backend.collectors.mysteel._sync.get", side_effect=get) as calls,
            patch("backend.collectors.mysteel._sync.time.sleep"),
        ):
            root = Path(temp)
            csv_path = root / "data/clean/mysteel/china_products_weekly.csv"
            first, _ = sync(
                data_dir=root / "data",
                state_dir=root / "state",
                fetch=Fetcher(root / "data/raw/mysteel"),
            )
            self.assertEqual(len(first), 1)
            cache = root / "data/raw/mysteel" / (sha256_bytes(URL.encode()) + ".html")
            self.assertIn(TITLE, cache.read_text())
            # Second run: the manifest now lists the article, so the migration loop runs.
            second, _ = sync(
                data_dir=root / "data",
                state_dir=root / "state",
                fetch=Fetcher(root / "data/raw/mysteel"),
            )
            self.assertIn(TITLE, cache.read_text())
            self.assertTrue(read_data_bytes(csv_path).decode().startswith("period,"))
            self.assertEqual(len(second), 1)
            state = json.loads((root / "state/mysteel_manifest.json").read_text())
            self.assertEqual(state["status"], "cached")
            # A cache damaged by the old bug is refetched, never parsed or archived as evidence.
            cache.write_text(read_data_bytes(csv_path).decode())
            before = calls.call_count
            third, counts = sync(
                data_dir=root / "data",
                state_dir=root / "state",
                fetch=Fetcher(root / "data/raw/mysteel"),
            )
            self.assertEqual(counts["failed"], 0)
            self.assertGreater(calls.call_count, before)
            self.assertIn(TITLE, cache.read_text())
            payloads = [
                p.read_text()
                for p in (root / "data/raw/mysteel/payloads").glob("*.html")
            ]
            self.assertFalse(any(text.startswith("period,") for text in payloads))

    def test_captcha_response_does_not_overwrite_saved_public_html(self):
        with tempfile.TemporaryDirectory() as temp:
            fetcher = Fetcher(Path(temp))
            path = Path(temp) / (sha256_bytes(URL.encode()) + ".html")
            path.write_text("saved public evidence")
            response = SimpleNamespace(
                apparent_encoding="utf-8",
                text="<title>安全验证</title>",
                url="https://www.mysteel.com/captcha.html",
            )
            with (
                patch("backend.collectors.mysteel._sync.get", return_value=response),
                self.assertRaises(AccessRestrictedError),
            ):
                fetcher(URL, 0)
            self.assertEqual(path.read_text(), "saved public evidence")

    def test_refused_article_is_not_requested_again_and_stays_reported(self):
        refusal = requests.Response()
        refusal.status_code = 451
        calls = []

        def get(url, **_):
            calls.append(url)
            if url == ARCHIVE:
                listing = listing_html().split('<div class="page">')[0]
                return SimpleNamespace(apparent_encoding="utf-8", text=listing, url=url)
            raise requests.HTTPError("451 Client Error", response=refusal)

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
            patch("backend.collectors.mysteel._sync.get", side_effect=get),
            patch("backend.collectors.mysteel._sync.time.sleep"),
        ):
            root = Path(temp)
            for _ in range(2):
                with (
                    self.assertRaises(RuntimeError),
                    self.assertLogs("mysteel", level="WARNING"),
                ):
                    sync(
                        data_dir=root / "data",
                        state_dir=root / "state",
                        fetch=Fetcher(root),
                    )
            state = json.loads((root / "state/mysteel_manifest.json").read_text())
        refused = [url for url in calls if url != ARCHIVE]
        self.assertEqual(len(refused), 1)
        self.assertEqual(state["articles"][refused[0]]["status"], "refused")
        self.assertIn("refused by the publisher", " ".join(state["errors"]))

    def _run_master(self, codes):
        calls, envs = [], {}

        def run(args, cwd, **kwargs):
            name = kwargs["env"]["SR_STEP"].split()[0]
            calls.append(name)
            envs[name] = kwargs.get("env") or {}
            return SimpleNamespace(returncode=codes.get(name, 0))

        with tempfile.TemporaryDirectory() as temp:
            status_path = Path(temp) / "sync_status.json"
            with (
                patch("subprocess.run", side_effect=run),
                patch("builtins.print"),
                patch("backend.markets.energy.sync_report.watermark", return_value=0),
                patch("backend.markets.energy.sync_report.report", return_value=[]),
                patch(
                    "backend.collectors.monitoring.provider_state.report_noncollection"
                ),
                patch("backend.collectors.monitoring.registry.report_noncollection"),
                patch.dict("os.environ", {"SR_SYNC_STATUS_PATH": str(status_path)}),
                self.assertRaises(SystemExit),
            ):
                with patch("sys.argv", ["sync_all.py"]):
                    run_sync_all()
            status = json.loads(status_path.read_text())
        self.assertEqual(
            status["model_built"], "pipeline/02_build_monthly_model_table.py" in calls
        )
        return calls, envs

    def test_sync_status_keeps_last_success_of_a_failing_step(self):
        with tempfile.TemporaryDirectory() as temp:
            status_path = Path(temp) / "sync_status.json"

            def master(codes):
                def run(args, cwd, **kwargs):
                    # The start marker is on disk while steps run.
                    self.assertIsNone(
                        json.loads(status_path.read_text())["finished_at"]
                    )
                    return SimpleNamespace(
                        returncode=codes.get(kwargs["env"]["SR_STEP"].split()[0], 0)
                    )

                with (
                    patch("subprocess.run", side_effect=run),
                    patch("builtins.print"),
                    patch(
                        "backend.markets.energy.sync_report.watermark", return_value=0
                    ),
                    patch("backend.markets.energy.sync_report.report", return_value=[]),
                    patch(
                        "backend.collectors.monitoring.provider_state.report_noncollection"
                    ),
                    patch(
                        "backend.collectors.monitoring.registry.report_noncollection"
                    ),
                    patch.dict("os.environ", {"SR_SYNC_STATUS_PATH": str(status_path)}),
                    patch("sys.argv", ["sync_all.py"]),
                ):
                    try:
                        run_sync_all()
                    except SystemExit:
                        pass
                return json.loads(status_path.read_text())

            first = master({})
            earlier = "2026-01-01T00:00:00+00:00"
            status_path.write_text(
                json.dumps(
                    dict(
                        first, last_success={k: earlier for k in first["last_success"]}
                    )
                )
            )
            second = master({"eia/90_sync_all_eia.py": 1})
        step = "eia/90_sync_all_eia.py"
        self.assertEqual(second["last_success"][step], earlier)
        succeeded = "jodi/01_sync_primary.py"
        self.assertEqual(
            second["last_success"][succeeded],
            second["step_details"][succeeded]["finished_at"],
        )
        self.assertFalse(second["in_progress"])
        self.assertEqual(second["failed"][0], {"step": step, "exit": 1})

    def test_master_rebuilds_model_from_last_good_data_after_collector_failure(self):
        calls, envs = self._run_master({"mysteel/90_sync_all_mysteel.py": 1})
        self.assertIn("mysteel/90_sync_all_mysteel.py", calls)
        self.assertIn("cftc/40_sync_disaggregated.py", calls)
        self.assertIn("pipeline/01_validate.py", calls)
        self.assertIn("pipeline/02_build_monthly_model_table.py", calls)
        failed = json.loads(
            envs["pipeline/02_build_monthly_model_table.py"]["SR_SYNC_FAILED_STEPS"]
        )
        self.assertEqual(failed, ["mysteel/90_sync_all_mysteel.py"])

    def test_master_skips_model_when_a_model_input_fails_validation(self):
        calls, _ = self._run_master({"pipeline/01_validate.py": 2})
        self.assertNotIn("pipeline/02_build_monthly_model_table.py", calls)
        calls, _ = self._run_master({"pipeline/01_validate.py": 3})
        self.assertIn("pipeline/02_build_monthly_model_table.py", calls)
        # Exit 1 is an uncaught exception: later model-input checks never ran.
        calls, _ = self._run_master({"pipeline/01_validate.py": 1})
        self.assertNotIn("pipeline/02_build_monthly_model_table.py", calls)

    def test_parse_failure_preserves_good_data_and_retries(self):
        article = article_html()
        archive = listing_html().split('<div class="page">')[0]

        def fetch(url, ttl):
            return archive if url == ARCHIVE else article

        with (
            tempfile.TemporaryDirectory() as temp,
            patch("backend.collectors.mysteel._sync.append_run_log"),
        ):
            root = Path(temp)
            sync(data_dir=root / "data", state_dir=root / "state", fetch=fetch)
            article = article.replace("12.34", "bad")
            with (
                self.assertRaises(RuntimeError),
                self.assertLogs("mysteel", level="WARNING") as logs,
            ):
                sync(data_dir=root / "data", state_dir=root / "state", fetch=fetch)
            self.assertIn(URL, str(logs.output))
            self.assertIn("2026-09-24", str(logs.output))
            state = json.loads((root / "state/mysteel_manifest.json").read_text())
            self.assertEqual(state["articles"][URL]["status"], "failed")
            self.assertTrue(
                data_exists(root / "data/clean/mysteel/china_products_weekly.csv")
            )


class AnalyticsTests(unittest.TestCase):
    def test_missing_weeks_not_row_offsets(self):
        rows = [
            dict(period="2026-09-03", value=100),
            dict(period="2026-09-24", value=110),
        ]
        result = metrics(rows, "value")
        for key in [
            "wow_change",
            "wow_pct",
            "change_4w_pct",
            "yoy_pct",
            "historical_percentile",
            "percentile_5y",
            "percentile_10y",
            "seasonal_average",
        ]:
            self.assertIsNone(result[key], key)

    def test_changes_and_distribution_gates(self):
        start = date(2020, 1, 2)
        rows = [
            dict(period=(start + timedelta(weeks=i)).isoformat(), value=100 + i)
            for i in range(314)
        ]
        result = metrics(rows, "value")
        self.assertEqual(result["wow_change"], 1)
        self.assertAlmostEqual(result["change_4w_pct"], (413 / 409 - 1) * 100)
        self.assertAlmostEqual(result["yoy_pct"], (413 / 361 - 1) * 100)
        self.assertIsNotNone(result["percentile_5y"])
        self.assertIsNone(result["percentile_10y"])
        self.assertIsNotNone(result["seasonal_average"])


if __name__ == "__main__":
    unittest.main()
