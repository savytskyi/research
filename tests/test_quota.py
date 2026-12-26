"""Persistent quotas and resumable checkpoints (lib/quota.py) and the collectors using them."""

import contextlib
import copy
from datetime import datetime, timezone
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.common.quota import (
    Journal,
    Limit,
    Quota,
    QuotaExhausted,
    SHORT_WAIT_SECONDS,
    connection_slot,
    replenished_in,
    retry_after,
)

from tests.synthetic_viirs import VIIRS_CSV

DAY = 86400
OCT = datetime(2026, 10, 17, 12, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self, now=OCT):
        self.now = now

    def __call__(self):
        return self.now


def state(root, source):
    return json.loads((Path(root) / "state/sync_state.json").read_text())["sources"][
        source
    ]


class QuotaTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock, self.sleep = Clock(), Mock()

    def quota(self, *limits, **kwargs):
        return Quota(
            self.root, "demo", limits, clock=self.clock, sleep=self.sleep, **kwargs
        )

    def test_daily_quota_resets_when_the_utc_date_changes(self):
        quota = self.quota(Limit("requests", "day", 10, 3))
        for _ in range(3):
            quota.acquire()
        with self.assertRaisesRegex(QuotaExhausted, "requests 3/10 today"):
            quota.acquire()
        # A later process on the same UTC day sees the persisted counter.
        with self.assertRaises(QuotaExhausted):
            self.quota(Limit("requests", "day", 10, 3)).acquire()
        self.clock.now += DAY
        self.quota(Limit("requests", "day", 10, 3)).acquire()
        self.assertEqual(state(self.root, "demo")["quota"]["requests/day"]["used"], 1)
        self.sleep.assert_not_called()

    def test_monthly_quota_resets_with_the_calendar_month_without_a_daily_split(self):
        from backend.collectors.monitoring.copernicus_imagery import sentinel_hub_quota

        quota = sentinel_hub_quota(self.root)
        quota.clock, quota.sleep = self.clock, self.sleep
        # A backfill may spend far more than 10,000/30 in one day ...
        quota.seed("requests", "2026-10", 8990)
        for _ in range(10):
            self.clock.now += 1
            quota.acquire(requests=1, processing_units=1)
        # ... but stops at 90% of the month.
        with self.assertRaisesRegex(QuotaExhausted, "requests 9000/10000 this month"):
            quota.acquire(requests=1, processing_units=1)
        self.clock.now = datetime(2026, 11, 1, 0, 5, tzinfo=timezone.utc).timestamp()
        quota.acquire(requests=1, processing_units=1)
        counters = state(self.root, "copernicus")["quota"]
        self.assertEqual(
            (counters["requests/month"]["window"], counters["requests/month"]["used"]),
            ("2026-11", 1),
        )

    def test_fixed_window_expires_naturally_and_long_resets_are_never_waited(self):
        quota = self.quota(Limit("transactions", 600, 5000))
        with self.assertRaises(QuotaExhausted):
            quota.exhaust("provider says so", "transactions")
        with self.assertRaisesRegex(QuotaExhausted, "per 600s window"):
            quota.acquire(transactions=1)
        self.sleep.assert_not_called()  # 10 minutes are never slept
        self.clock.now += 601
        quota.acquire(transactions=1)

    def test_short_pacing_sleeps_once_per_request(self):
        quota = self.quota(min_interval=1.1)
        quota.acquire()
        quota.acquire()
        self.sleep.assert_called_once()
        self.assertLessEqual(self.sleep.call_args.args[0], 1.1)

    def test_429_short_retry_after_is_waited_out(self):
        quota = self.quota()
        quota.throttled(retry_after({"Retry-After": "2"}))
        self.sleep.assert_called_once_with(2.0)
        quota.acquire()

    def test_429_long_retry_after_saves_a_cooldown_and_stops(self):
        quota = self.quota()
        with self.assertRaisesRegex(QuotaExhausted, "retry after"):
            quota.throttled(retry_after({"Retry-After": "3600"}))
        with self.assertRaisesRegex(QuotaExhausted, "cooldown"):
            self.quota().acquire()  # next process in the cooldown: no request, no wait
        self.assertTrue(
            all(c.args[0] <= SHORT_WAIT_SECONDS for c in self.sleep.call_args_list)
        )
        self.clock.now += 3601
        self.quota().acquire()

    def test_retry_after_formats(self):
        self.assertEqual(
            retry_after(
                {"retry-after": "Wed, 21 Oct 2015 07:28:10 GMT"}, now=1445412480
            ),
            10,
        )
        self.assertIsNone(retry_after({}))
        self.assertEqual(
            replenished_in(
                "Out of call volume quota. Quota will be replenished in 13:47:21."
            ),
            49641,
        )

    def test_cursor_status_and_log_line(self):
        quota = self.quota(Limit("requests", "day", 10, 1), label="DEMO")
        quota.begin()
        quota.acquire()
        with self.assertRaises(QuotaExhausted):
            quota.acquire()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            quota.finish(
                "PARTIAL_QUOTA",
                cursor={"reporter": "SA", "period": "202104", "hs": ["271019"]},
            )
        self.assertIn(
            "DEMO: PARTIAL_QUOTA; 1 requests this run; ~0 requests left today (UTC)",
            out.getvalue(),
        )
        self.assertIn(
            "resume next run from reporter=SA period=202104 hs=271019", out.getvalue()
        )
        entry = state(self.root, "demo")
        self.assertEqual(entry["cursor"]["period"], "202104")
        self.assertEqual(entry["last_run"]["status"], "PARTIAL_QUOTA")

    def test_sources_do_not_overwrite_each_other(self):
        Quota(self.root, "a", clock=self.clock).save_cursor({"x": 1})
        Quota(self.root, "b", clock=self.clock).save_cursor({"y": 2})
        self.assertEqual(state(self.root, "a")["cursor"], {"x": 1})

    def test_journal_ignores_a_torn_final_line(self):
        journal = Journal(self.root / "state/j.jsonl")
        journal.append({"n": 1})
        with journal.path.open("a") as handle:
            handle.write('{"n": 2')  # crash mid-write
        self.assertEqual(journal.read(), [{"n": 1}])
        journal.clear()
        self.assertEqual(journal.read(), [])

    def test_connection_slots_cap_concurrent_streams(self):
        with connection_slot(self.root, "ais", 2), connection_slot(self.root, "ais", 2):
            with self.assertRaises(QuotaExhausted):
                with connection_slot(self.root, "ais", 2):
                    pass
        with connection_slot(self.root, "ais", 2):
            pass


# ------------------------------------------------------------------ Comtrade
def comtrade_response(rows=(), status=200, headers=None, text=""):
    body = {"data": list(rows), "count": len(rows), "error": ""}
    return Mock(
        status_code=status,
        headers=headers or {},
        json=lambda: body,
        content=json.dumps(body).encode(),
        text=text,
    )


class ComtradeResumeTests(TestCase):
    PERIODS = ("202401", "202402", "202403")

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / ".env").write_text("DATA_SOURCE_COMTRADE_ENABLED=true\n")
        (self.root / "config/comtrade.json").write_text(
            json.dumps({"reporters": [{"code": 842, "iso2": "US"}]})
        )
        fixture = json.loads(
            Path(__file__).with_name("synthetic_comtrade.json").read_text()
        )["data"][0]
        self.row = fixture
        self.trades, self.crash_on = [], None
        self.clock = Clock(datetime(2025, 1, 1, 12, tzinfo=timezone.utc).timestamp())
        patcher = patch("backend.collectors.comtrade.sync.append_run_log")
        patcher.start()
        self.addCleanup(patcher.stop)

    def transport(self, url, **kw):
        params = kw["params"]
        if "getDa" in url:
            rows = [
                {
                    "period": int(p),
                    "reporterCode": 842,
                    "freqCode": "M",
                    "classificationCode": "H6",
                    "datasetChecksum": 1,
                }
                for p in self.PERIODS
            ]
            return comtrade_response(rows)
        if params["period"] == self.crash_on:
            raise KeyboardInterrupt  # process killed mid-run
        self.trades.append(params["period"])
        return comtrade_response([{**self.row, "period": int(params["period"])}])

    def run_sync(self, daily_limit=450):
        from backend.collectors.comtrade.client import Client
        from backend.collectors.comtrade.sync import sync

        client = Client(
            self.root,
            "KEY",
            daily_limit=daily_limit,
            transport=self.transport,
            sleep=lambda _: None,
            clock=self.clock,
        )
        with (
            patch.dict("os.environ", {}, clear=True),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            sync(
                self.root,
                client=client,
                now=datetime.fromtimestamp(self.clock(), timezone.utc),
            )
        return out.getvalue()

    def periods(self):
        return json.loads((self.root / "data/clean/comtrade/US.json").read_text())[
            "periods"
        ]

    def test_resume_after_quota_exhaustion_without_duplicate_ingestion(self):
        log = self.run_sync(daily_limit=3)  # 1 availability + 2 partitions
        self.assertEqual(self.trades, ["202403", "202402"])
        self.assertIn("PARTIAL_QUOTA", log)
        self.assertIn("resume next run from reporter=US period=202401", log)
        self.assertEqual(
            json.loads((self.root / "state/comtrade_sync.json").read_text())["status"],
            "partial",
        )
        self.assertEqual(state(self.root, "comtrade")["cursor"]["period"], "202401")
        self.run_sync(daily_limit=3)  # same UTC day: stops before any request
        self.assertEqual(self.trades, ["202403", "202402"])
        self.clock.now += DAY
        log = self.run_sync(daily_limit=3)
        self.assertEqual(
            self.trades, ["202403", "202402", "202401"]
        )  # each partition fetched once
        self.assertIn("COMPLETE", log)
        self.assertEqual(sorted(self.periods()), list(self.PERIODS))
        self.assertTrue(all(len(p["rows"]) == 1 for p in self.periods().values()))

    def test_resume_after_process_interruption(self):
        self.crash_on = "202402"
        with (
            self.assertRaises(KeyboardInterrupt),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.run_sync()
        self.assertEqual(list(self.periods()), ["202403"])  # committed before the crash
        self.assertEqual(state(self.root, "comtrade")["last_run"]["status"], "RUNNING")
        self.crash_on = None
        self.run_sync()
        self.assertEqual(self.trades, ["202403", "202402", "202401"])
        self.assertEqual(sorted(self.periods()), list(self.PERIODS))

    def test_429_short_retry_after_retries_and_long_stops_cleanly(self):
        from backend.collectors.comtrade.client import BudgetReached, Client

        sleeps = []
        transport = Mock(
            side_effect=[
                comtrade_response(status=429, headers={"Retry-After": "2"}),
                comtrade_response(),
            ]
        )
        client = Client(
            self.root, "KEY", transport=transport, sleep=sleeps.append, clock=self.clock
        )
        client.request("x", {})
        self.assertIn(2.0, sleeps)
        self.assertEqual(transport.call_count, 2)
        transport = Mock(
            return_value=comtrade_response(status=429, headers={"Retry-After": "7200"})
        )
        client = Client(
            self.root, "KEY", transport=transport, sleep=sleeps.append, clock=self.clock
        )
        with self.assertRaises(BudgetReached):
            client.request("x", {})
        self.assertTrue(all(s <= SHORT_WAIT_SECONDS for s in sleeps))
        self.assertEqual(transport.call_count, 1)

    def test_daily_quota_403_is_a_quota_stop(self):
        from backend.collectors.comtrade.client import BudgetReached, Client

        transport = Mock(
            return_value=comtrade_response(
                status=403,
                text="Out of call volume quota. Quota will be replenished in 10:00:00.",
            )
        )
        with self.assertRaises(BudgetReached):
            Client(
                self.root,
                "KEY",
                transport=transport,
                sleep=lambda _: None,
                clock=self.clock,
            ).request("x", {})
        with self.assertRaises(BudgetReached):
            Client(
                self.root,
                "KEY",
                transport=transport,
                sleep=lambda _: None,
                clock=self.clock,
            ).request("x", {})
        self.assertEqual(transport.call_count, 1)

    def test_legacy_ledger_is_migrated_once(self):
        from backend.collectors.comtrade.client import BudgetReached, Client

        (self.root / "state").mkdir()
        (self.root / "state/comtrade_http.json").write_text(
            json.dumps({"day": "2025-01-01", "calls": 450})
        )
        with self.assertRaises(BudgetReached):
            Client(
                self.root,
                "KEY",
                transport=Mock(),
                sleep=lambda _: None,
                clock=self.clock,
            ).request("x", {})


# ------------------------------------------------------------------ Census
class CensusQuotaTests(TestCase):
    def run_census(self, root, transport, budget=5):
        from backend.collectors.petroleum_trade.sync import sync, tasks

        mapping = json.loads(Path("config/petroleum_trade.json").read_text())
        now = datetime(2024, 2, 1, tzinfo=timezone.utc)
        selected = [t for t in tasks(mapping, now) if t["source"] == "Census"][:2]
        with (
            patch.dict("os.environ", {"CENSUS_API_KEY": "test-secret"}),
            patch(
                "backend.collectors.petroleum_trade.sync.tasks",
                side_effect=lambda *args: iter(selected),
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return sync(root, budget=budget, transport=transport, now=now), selected

    def setup_root(self, root):
        (root / "config").mkdir()
        (root / "config/petroleum_trade.json").write_text(
            Path("config/petroleum_trade.json").read_text()
        )

    def test_long_retry_after_is_partial_not_fatal_and_checkpointed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            transport = Mock(
                return_value=Mock(status_code=429, headers={"Retry-After": "86400"})
            )
            failed, selected = self.run_census(root, transport)
            self.assertFalse(failed)  # quota exhaustion is not a failed step
            self.assertEqual(transport.call_count, 1)
            census = json.loads(
                (root / "state/petroleum_trade_health.json").read_text()
            )["sources"]["Census"]
            self.assertEqual(census["status"], "partial")
            self.assertIn("Quota stop", census["detail"])
            entry = state(root, "census")
            self.assertEqual(entry["last_run"]["status"], "PARTIAL_QUOTA")
            self.assertEqual(entry["cursor"], {"partition": selected[0]["id"]})
            self.assertNotIn(
                "test-secret", (root / "state/sync_state.json").read_text()
            )
            # The next run inside the cooldown spends nothing.
            self.run_census(root, transport)
            self.assertEqual(transport.call_count, 1)

    def test_daily_backfill_is_off_until_enabled_and_shares_one_daily_counter_with_other_runs(
        self,
    ):
        from backend.collectors.petroleum_trade import census_daily
        from tests.test_petroleum_trade import census_body

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            body = census_body(time="2024-01")
            transport = Mock(
                return_value=Mock(
                    status_code=200,
                    json=lambda: body,
                    content=json.dumps(body).encode(),
                )
            )
            with (
                patch.dict("os.environ", {"CENSUS_DAILY_BUDGET": ""}),
                patch.object(census_daily, "sync") as run,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(census_daily.main(root), 0)
            run.assert_not_called()
            with patch.dict("os.environ", {"CENSUS_DAILY_REQUEST_CAP": "1"}):
                self.run_census(
                    root, transport
                )  # e.g. the weekly run spends the whole daily allowance
                self.assertEqual(transport.call_count, 1)
                daily = lambda root, **kw: self.run_census(
                    root, transport, budget=kw["budget"]
                )[0]
                with (
                    patch.dict("os.environ", {"CENSUS_DAILY_BUDGET": "50"}),
                    patch.object(census_daily, "sync", side_effect=daily),
                ):
                    census_daily.main(root)
            self.assertEqual(
                transport.call_count, 1
            )  # the daily run found the shared counter used up
            self.assertEqual(
                state(root, "census")["last_run"]["status"], "PARTIAL_QUOTA"
            )

    def test_daily_backfill_budget_is_one_allowance_per_day_across_scheduled_and_manual_runs(
        self,
    ):
        from backend.collectors.petroleum_trade import census_daily
        from tests.test_petroleum_trade import census_body

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.setup_root(root)
            body = census_body(time="2024-01")
            transport = Mock(
                return_value=Mock(
                    status_code=200,
                    json=lambda: body,
                    content=json.dumps(body).encode(),
                )
            )
            budgets = []

            def daily(root, **kw):
                budgets.append(kw["budget"])
                return self.run_census(root, transport, budget=kw["budget"])[0]

            with (
                patch.dict("os.environ", {"CENSUS_DAILY_BUDGET": "2"}),
                patch.object(census_daily, "sync", side_effect=daily),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                for _ in range(
                    3
                ):  # the scheduled run, then two manual runs the same UTC day
                    census_daily.main(root)
            self.assertEqual(budgets, [2])
            self.assertEqual(transport.call_count, 2)
            self.assertEqual(
                state(root, "census_daily")["quota"]["requests/day"]["used"], 2
            )

    def test_short_retry_after_retries_the_same_partition(self):
        with TemporaryDirectory() as tmp, patch("time.sleep") as sleep:
            root = Path(tmp)
            self.setup_root(root)
            transport = Mock(
                side_effect=[
                    Mock(status_code=429, headers={"Retry-After": "1"}),
                    Mock(status_code=204),
                    Mock(status_code=204),
                ]
            )
            failed, selected = self.run_census(root, transport)
            self.assertFalse(failed)
            # The retried national probe finds the month unreleased; its district partition waits with it.
            self.assertEqual(transport.call_count, 2)
            sleep.assert_any_call(1.0)
            self.assertEqual(
                transport.call_args_list[0].kwargs["params"],
                transport.call_args_list[1].kwargs["params"],
            )
            self.assertEqual(state(root, "census")["last_run"]["status"], "COMPLETE")


# ------------------------------------------------------------------ KCS
QUOTA_XML = (
    b"<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
    b"<returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</returnAuthMsg>"
    b"<returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
)


class KcsQuotaTests(TestCase):
    def test_daily_quota_stops_kcs_and_next_day_resumes_without_duplicates(self):
        from backend.collectors.petroleum_trade.national import KCS, sync_national
        from tests.synthetic_national_trade import national_trade_config

        config = national_trade_config()
        config.pop("india")
        config["japan"].pop("totals_index", None)
        calls, quota_after = [], [2]

        def transport(url, **kw):
            if url != KCS:
                raise ValueError("Unrelated source disabled in test")
            p = kw["params"]
            calls.append((p["strtYymm"], p["cntyCd"], p["hsSgn"]))
            if len(calls) > quota_after[0]:
                return Mock(status_code=200, content=QUOTA_XML, raise_for_status=Mock())
            xml = (
                f"<response><header><resultCode>00</resultCode></header><body><totalCount>1</totalCount><items><item>"
                f"<year>{p['strtYymm'][:4]}.{p['strtYymm'][4:]}</year><hsCd>{p['hsSgn']}</hsCd><statCd>{p['cntyCd']}</statCd>"
                f"<impWgt>1000</impWgt><impDlr>20</impDlr><expWgt>0</expWgt><expDlr>0</expDlr></item></items></body></response>"
            )
            return Mock(status_code=200, content=xml.encode(), raise_for_status=Mock())

        with (
            TemporaryDirectory() as tmp,
            patch.dict(
                "os.environ", {"KCS_SERVICE_KEY": "k", "KCS_REQUEST_BUDGET": "4"}
            ),
        ):
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config/bilateral_trade.json").write_text(json.dumps(config))
            (root / "config/petroleum_trade.json").write_text(
                Path("config/petroleum_trade.json").read_text()
            )
            day1 = datetime(2026, 10, 12, tzinfo=timezone.utc)
            with (
                patch("backend.common.quota.time.time", return_value=day1.timestamp()),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                health = sync_national(root, budget=4, transport=transport, now=day1)
                self.assertEqual(health["Korea Customs"]["status"], "partial")
                self.assertIn("Quota stop", health["Korea Customs"]["detail"])
                self.assertEqual(len(calls), 3)
                self.assertIn("KCS: PARTIAL_QUOTA", out.getvalue())
                stopped_at = state(root, "kcs")["cursor"]
                self.assertEqual(
                    (
                        stopped_at["period"].replace("-", ""),
                        stopped_at["partner"],
                        stopped_at["hs"],
                    ),
                    calls[2],
                )
                sync_national(root, budget=4, transport=transport, now=day1)
                self.assertEqual(len(calls), 3)  # same UTC day: no further KCS calls
            day2 = datetime(2026, 10, 13, tzinfo=timezone.utc)
            quota_after[0] = 100
            with (
                patch("backend.common.quota.time.time", return_value=day2.timestamp()),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                sync_national(root, budget=4, transport=transport, now=day2)
            self.assertEqual(calls[3], calls[2])  # resumes at the first unfinished item
            self.assertEqual(
                len(set(calls[3:]) & set(calls[:2])), 0
            )  # committed work is not requested again
            manifest = json.loads(
                (root / "data/clean/petroleum_trade/manifest.json").read_text()
            )
            kcs = [k for k in manifest["partitions"] if k.startswith("kcs-")]
            self.assertEqual(len(kcs), len(set(kcs)))
            self.assertEqual(len(kcs), 6)


# ------------------------------------------------------------------ FIRMS
class FirmsCheckpointTests(TestCase):
    NOW = "2026-10-11T18:00:00+00:00"
    EMPTY = (
        b"latitude,longitude,bright_ti4,scan,track,acq_date,acq_time,satellite,instrument,confidence,"
        b"version,bright_ti5,frp,daynight\n"
    )

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        from shapely.geometry import box, mapping

        self.config = dict(
            rois=[
                dict(
                    id="abqaiq",
                    name="Test",
                    region_id="saudi_arabia",
                    geometry=mapping(box(49.69, 25.92, 49.72, 25.95)),
                    geometry_method="Test",
                    references=[{"url": "https://www.worldbank.org/"}],
                )
            ],
            firms_product="VIIRS_NOAA20_NRT",
            initial_days=45,
            max_requests=100,
            flare_workbook_url="https://thedocs.worldbank.org/en/doc/x/flares.xlsx",
        )
        self.area, self.crash_on, self.quota_on = [], None, None

    def fetch(self, url, **kw):
        if "data_availability" in url:
            return SimpleNamespace(
                content=b"data_id,min_date,max_date\nVIIRS_NOAA20_NRT,2026-10-01,2026-10-03\n"
            )
        day = url.rsplit("/", 1)[1]
        if day == self.crash_on:
            raise RuntimeError("process killed")
        if day == self.quota_on:
            return SimpleNamespace(
                content=b"Exceeding allowed transaction limit.", status_code=200
            )
        self.area.append(day)
        return SimpleNamespace(
            content=(VIIRS_CSV if day == "2026-10-01" else self.EMPTY)
        )

    def sync(self):
        from backend.collectors.monitoring import satellite_evidence as s

        with (
            patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            code = s.sync(
                self.root,
                "firms",
                copy.deepcopy(self.config),
                fetch=self.fetch,
                now=self.NOW,
            )
        return code, out.getvalue()

    def tables(self):
        from backend.collectors.monitoring import satellite_evidence as s

        return s.read_tables(self.root, "firms")

    def test_crash_keeps_completed_queries_and_resume_ingests_once(self):
        self.crash_on = "2026-10-02"
        with self.assertRaises(RuntimeError):
            self.sync()
        self.assertEqual(
            len(Journal(self.root / "state/firms_pending.jsonl").read()), 1
        )
        self.crash_on = None
        code, _ = self.sync()
        self.assertEqual(code, 0)
        self.assertEqual(
            self.area, ["2026-10-01", "2026-10-02", "2026-10-03"]
        )  # 10-01 not re-queried
        tables = self.tables()
        self.assertEqual(
            sorted(c["date"] for c in tables["coverage"]),
            ["2026-10-01", "2026-10-02", "2026-10-03"],
        )
        ids = [r["record_id"] for r in tables["observations"]]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3)
        self.assertFalse((self.root / "state/firms_pending.jsonl").exists())

    def test_transaction_limit_stops_firms_cleanly_and_resumes(self):
        self.quota_on = "2026-10-02"
        code, log = self.sync()
        self.assertEqual(code, 0)  # not a failure of sync_all
        self.assertIn("FIRMS: PARTIAL_QUOTA", log)
        self.assertIn("resume next run from date=2026-10-02", log)
        health = json.loads((self.root / "state/firms_health.json").read_text())
        self.assertEqual(health["poll_status"], "partial")
        self.assertEqual([c["date"] for c in self.tables()["coverage"]], ["2026-10-01"])
        before = list(self.area)
        self.sync()  # same 10-minute window: no FIRMS calls at all
        self.assertEqual(self.area, before)
        with patch(
            "backend.common.quota.time.time",
            return_value=datetime.now(timezone.utc).timestamp() + 601,
        ):
            self.quota_on = None
            self.sync()
        self.assertEqual(self.area, ["2026-10-01", "2026-10-02", "2026-10-03"])
        self.assertEqual(
            len({r["record_id"] for r in self.tables()["observations"]}), 3
        )

    def test_map_key_status_bounds_the_run(self):
        from backend.collectors.monitoring import satellite_evidence as s

        with (
            patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            s.sync(
                self.root,
                "firms",
                copy.deepcopy(self.config),
                fetch=self.fetch,
                now=self.NOW,
                key_status=lambda key: (5000, 4499),
            )
        self.assertEqual(
            self.area, []
        )  # 1 transaction left: the availability call only
        self.assertEqual(
            state(self.root, "firms")["last_run"]["status"], "PARTIAL_QUOTA"
        )


# ------------------------------------------------------------------ Copernicus
class SentinelHubTests(TestCase):
    def test_token_is_reused_units_recorded_and_long_429_stops(self):
        from backend.collectors.monitoring import copernicus_imagery as imagery

        with TemporaryDirectory() as tmp:
            quota = imagery.sentinel_hub_quota(Path(tmp))
            quota.sleep = Mock()

            def context(response):
                response.__enter__ = Mock(return_value=response)
                response.__exit__ = Mock(return_value=False)
                return response

            token = context(Mock(status_code=200))
            token.json.return_value = {"access_token": "t", "expires_in": 600}
            ok = lambda: context(
                Mock(
                    status_code=200,
                    headers={"x-processingunits-spent": "0.25"},
                    iter_content=Mock(return_value=[b"png"]),
                )
            )
            limited = context(Mock(status_code=429, headers={"Retry-After": "120"}))
            post = Mock(side_effect=[token, ok(), ok(), limited])
            client = imagery.ProcessClient("id", "secret", quota=quota, post=post)
            client.render({}, 100)
            client.render({}, 100)
            with self.assertRaises(QuotaExhausted):
                client.render({}, 100)
            self.assertEqual(
                [c.args[0] for c in post.call_args_list].count(imagery.TOKEN), 1
            )
            counters = state(tmp, "copernicus")["quota"]
            self.assertEqual(counters["requests/month"]["used"], 3)
            self.assertAlmostEqual(counters["processing_units/month"]["used"], 0.5)
            quota.sleep.assert_not_called()


# ------------------------------------------------------------------ AISStream
class AisStreamLimitTests(TestCase):
    def test_subscription_rejects_more_than_200_mmsis(self):
        from backend.analytics.tanker_activity.stream import subscription_message

        config = {"regions": [{"bounding_box": [[1, 2], [3, 4]]}]}
        self.assertNotIn("FiltersShipMMSI", subscription_message("k", config))
        self.assertEqual(
            len(
                subscription_message("k", {**config, "mmsi_filter": list(range(200))})[
                    "FiltersShipMMSI"
                ]
            ),
            200,
        )
        with self.assertRaisesRegex(ValueError, "200"):
            subscription_message("k", {**config, "mmsi_filter": list(range(201))})


# ------------------------------------------------------------------ review regressions
class ReviewRegressionTests(TestCase):
    def test_limit_stop_is_persisted_before_raising(self):
        with TemporaryDirectory() as tmp:
            quota = Quota(
                tmp,
                "a",
                (Limit("requests", "day", 10, 1),),
                clock=Clock(),
                sleep=Mock(),
            )
            quota.acquire()
            with self.assertRaises(QuotaExhausted):
                quota.acquire()
            self.assertIn("requests 1/10", state(tmp, "a")["last_quota_stop"]["reason"])
            self.assertEqual(
                quota.exhausted, state(tmp, "a")["last_quota_stop"]["reason"]
            )

    def test_repeated_short_sentinel_hub_429_is_reported_as_quota_stop(self):
        from backend.collectors.monitoring import copernicus_imagery as imagery

        with TemporaryDirectory() as tmp:
            quota = imagery.sentinel_hub_quota(Path(tmp))
            quota.sleep = Mock()

            def context(response):
                response.__enter__ = Mock(return_value=response)
                response.__exit__ = Mock(return_value=False)
                return response

            token = context(Mock(status_code=200))
            token.json.return_value = {"access_token": "t", "expires_in": 600}
            limited = lambda: context(
                Mock(status_code=429, headers={"Retry-After": "1"})
            )
            client = imagery.ProcessClient(
                "id",
                "secret",
                quota=quota,
                post=Mock(side_effect=[token, limited(), limited()]),
            )
            with self.assertRaises(QuotaExhausted):
                client.render({}, 10)
            self.assertTrue(quota.exhausted)

    def test_http_get_can_leave_429_to_the_caller_but_still_retries_5xx(self):
        import requests
        from backend.common import http

        def reply(status):
            response = requests.Response()
            response.status_code = status
            return response

        def local_time():
            # Only backend.common.http's own sleeps: patching time.sleep itself also counts other threads (storage lease monitors
            # left by earlier tests poll with time.sleep(0.05)).
            import time

            fake = Mock(wraps=time)
            fake.sleep = Mock()
            return patch.object(http, "time", fake)

        with (
            patch.object(http.requests, "get", side_effect=[reply(429)]) as get,
            local_time() as fake_time,
        ):
            sleep = fake_time.sleep
            with self.assertRaises(requests.HTTPError):
                http.get("https://example.com", retry_rate_limited=False)
            self.assertEqual(get.call_count, 1)
            sleep.assert_not_called()
        with (
            patch.object(
                http.requests, "get", side_effect=[reply(503), reply(200)]
            ) as get,
            local_time(),
        ):
            self.assertEqual(
                http.get("https://example.com", retry_rate_limited=False).status_code,
                200,
            )
            self.assertEqual(get.call_count, 2)

    def test_firms_long_retry_after_becomes_a_cooldown(self):
        from backend.collectors.monitoring import satellite_evidence as s

        with TemporaryDirectory() as tmp:
            clock = Clock()
            quota = Quota(tmp, "firms", (s.FIRMS_LIMIT,), clock=clock, sleep=Mock())
            limited = SimpleNamespace(
                status_code=429, headers={"Retry-After": "3600"}, content=b""
            )
            with self.assertRaises(QuotaExhausted):
                s.firms_fetch(
                    lambda url, **kw: limited, quota, "https://firms.example/area"
                )
            clock.now += 601  # the 10-minute window has reset, but the provider asked for an hour
            with self.assertRaisesRegex(QuotaExhausted, "cooldown"):
                quota.acquire(transactions=1)


class ComtradeBudgetTests(TestCase):
    """Our own per-run cap vs the provider's quota."""

    PERIODS = ComtradeResumeTests.PERIODS
    setUp, transport = ComtradeResumeTests.setUp, ComtradeResumeTests.transport

    def comtrade(self, **kwargs):
        from backend.collectors.comtrade.client import Client
        from backend.collectors.comtrade.sync import sync

        client = Client(
            self.root,
            "KEY",
            transport=self.transport,
            sleep=lambda _: None,
            clock=self.clock,
            **kwargs,
        )
        with (
            patch.dict("os.environ", {}, clear=True),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            sync(
                self.root,
                client=client,
                now=datetime.fromtimestamp(self.clock(), timezone.utc),
            )
        return out.getvalue()

    def test_local_run_budget_is_partial_budget_not_provider_quota(self):
        log = self.comtrade(budget=3)  # 1 availability + 2 partitions, then our own cap
        self.assertIn("COMTRADE: PARTIAL_BUDGET", log)
        self.assertIn(
            "stopped by local safety budget: run request budget of 3 reached", log
        )
        self.assertNotIn("PARTIAL_QUOTA", log)
        entry = state(self.root, "comtrade")
        self.assertEqual(entry["last_run"]["status"], "PARTIAL_BUDGET")
        self.assertEqual(
            entry["cursor"]["period"], "202401"
        )  # same checkpoint as a quota stop
        self.assertNotIn("last_quota_stop", entry)
        log = self.comtrade(
            budget=3
        )  # same day: provider quota untouched, resumes at once
        self.assertEqual(self.trades, ["202403", "202402", "202401"])
        self.assertIn("COMPLETE", log)

    def test_provider_quota_is_partial_quota(self):
        log = self.comtrade(daily_limit=3)
        self.assertIn("COMTRADE: PARTIAL_QUOTA", log)
        self.assertIn("stopped by provider quota: requests 3/500 today (UTC)", log)
        self.assertEqual(state(self.root, "comtrade")["cursor"]["period"], "202401")


class FirmsHealthTimesTests(TestCase):
    def test_firms_quota_stop_before_first_query_keeps_last_success_at(self):
        firms = FirmsCheckpointTests("test_map_key_status_bounds_the_run")
        firms.setUp()
        self.addCleanup(firms.tmp.cleanup)
        firms.sync()  # a successful run at NOW
        health_path = firms.root / "state/firms_health.json"
        first = json.loads(health_path.read_text())
        self.assertEqual(
            (first["last_success_at"], first["last_data_at"]), (firms.NOW, firms.NOW)
        )
        from backend.collectors.monitoring import satellite_evidence as s

        later = "2026-10-11T19:00:00+00:00"
        with (
            patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            code = s.sync(
                firms.root,
                "firms",
                copy.deepcopy(firms.config),
                fetch=firms.fetch,
                now=later,
                key_status=lambda key: (5000, 4600),
            )  # already past the 90% stop
        self.assertEqual(code, 0)
        self.assertIn("FIRMS: PARTIAL_QUOTA", out.getvalue())
        health = json.loads(health_path.read_text())
        self.assertEqual(health["last_attempt_at"], later)
        self.assertEqual(health["last_success_at"], firms.NOW)  # no request succeeded
        self.assertEqual(health["last_data_at"], firms.NOW)
        self.assertEqual(health["poll_status"], "partial")

    def test_firms_first_run_quota_stop_has_no_success_time(self):
        firms = FirmsCheckpointTests("test_map_key_status_bounds_the_run")
        firms.setUp()
        self.addCleanup(firms.tmp.cleanup)
        from backend.collectors.monitoring import satellite_evidence as s

        with (
            patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            s.sync(
                firms.root,
                "firms",
                copy.deepcopy(firms.config),
                fetch=firms.fetch,
                now=firms.NOW,
                key_status=lambda key: (5000, 5000),
            )
        health = json.loads((firms.root / "state/firms_health.json").read_text())
        self.assertIsNone(health["last_success_at"])
        self.assertIsNone(health["last_data_at"])
        self.assertEqual(firms.area, [])


class SyncStateCorruptionTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "state/sync_state.json"
        self.backup = self.root / "state/sync_state.json.bak"

    def quota(self):
        return Quota(
            self.root,
            "demo",
            (Limit("requests", "day", 10, 9),),
            clock=Clock(),
            sleep=Mock(),
        )

    def test_missing_state_on_first_run_starts_empty(self):
        self.assertFalse(self.path.exists())
        quota = self.quota()
        self.assertTrue(quota.is_new())
        quota.acquire()
        self.assertEqual(state(self.root, "demo")["quota"]["requests/day"]["used"], 1)
        self.assertEqual(
            json.loads(self.backup.read_text()), json.loads(self.path.read_text())
        )

    def test_corrupt_primary_recovers_from_backup(self):
        quota = self.quota()
        quota.acquire()
        quota.acquire()
        quota.save_cursor({"period": "202401"})
        self.path.write_text('{"sources": {"demo": {"quo')  # torn / hand-damaged
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(quota.cursor, {"period": "202401"})
            quota.acquire()
        self.assertIn("RECOVERED quota/checkpoint state from backup", err.getvalue())
        self.assertEqual(
            state(self.root, "demo")["quota"]["requests/day"]["used"], 3
        )  # not reset to 1
        self.assertEqual(state(self.root, "demo")["cursor"], {"period": "202401"})

    def test_structurally_invalid_primary_also_uses_backup(self):
        quota = self.quota()
        quota.acquire()
        self.path.write_text(json.dumps({"sources": {"demo": "oops"}}))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(quota.remaining(), {"requests/day": 8})

    def test_corrupt_primary_and_backup_fail_safely(self):
        from backend.common.quota import SyncStateCorrupt

        quota = self.quota()
        quota.acquire()
        self.path.write_text("not json")
        self.backup.write_text("[]")
        for action in (quota.begin, quota.acquire, lambda: quota.cursor):
            with self.assertRaises(SyncStateCorrupt) as caught:
                action()
            self.assertIn("needs attention", str(caught.exception))
            self.assertIn("sync_state.json.bak", str(caught.exception))
        self.assertEqual(
            self.path.read_text(), "not json"
        )  # nothing overwritten with empty state
        self.assertEqual(self.backup.read_text(), "[]")

    def test_corrupt_state_stops_comtrade_before_any_request(self):
        from backend.collectors.comtrade.client import Client
        from backend.collectors.comtrade.sync import sync
        from backend.common.quota import SyncStateCorrupt

        (self.root / "config").mkdir()
        (self.root / ".env").write_text("DATA_SOURCE_COMTRADE_ENABLED=true\n")
        (self.root / "config/comtrade.json").write_text(
            json.dumps({"reporters": [{"code": 842, "iso2": "US"}]})
        )
        self.path.parent.mkdir()
        self.path.write_text("{")
        self.backup.write_text("{")
        transport = Mock()
        client = Client(self.root, "KEY", transport=transport, sleep=lambda _: None)
        with (
            patch("backend.collectors.comtrade.sync.append_run_log"),
            patch.dict("os.environ", {}, clear=True),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SyncStateCorrupt),
        ):
            sync(self.root, client=client)
        transport.assert_not_called()


class SecondReviewRegressionTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def corrupt_state(self):
        (self.root / "state").mkdir(exist_ok=True)
        (self.root / "state/sync_state.json").write_text("{")
        (self.root / "state/sync_state.json.bak").write_text("{")

    def test_malformed_counter_recovers_from_backup_instead_of_crashing(self):
        quota = Quota(
            self.root,
            "demo",
            (Limit("requests", "day", 10, 9),),
            clock=Clock(),
            sleep=Mock(),
        )
        quota.acquire()
        path = self.root / "state/sync_state.json"
        damaged = json.loads(path.read_text())
        damaged["sources"]["demo"]["quota"]["requests/day"]["used"] = "lots"
        path.write_text(json.dumps(damaged))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            quota.acquire()
        self.assertIn("malformed", err.getvalue())
        self.assertEqual(state(self.root, "demo")["quota"]["requests/day"]["used"], 2)

    def test_census_local_budget_is_partial_budget(self):
        census = CensusQuotaTests()
        census.setup_root(self.root)
        from tests.test_petroleum_trade import census_body

        body = census_body(time="2024-01")
        transport = Mock(
            return_value=Mock(
                status_code=200, json=lambda: body, content=json.dumps(body).encode()
            )
        )
        census.run_census(self.root, transport, budget=1)
        entry = state(self.root, "census")
        self.assertEqual(entry["last_run"]["status"], "PARTIAL_BUDGET")
        self.assertIsNotNone(entry["cursor"])

    def test_corrupt_state_stops_census_only(self):
        census = CensusQuotaTests()
        census.setup_root(self.root)
        self.corrupt_state()
        transport = Mock(return_value=Mock(status_code=204))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            failed, _ = census.run_census(self.root, transport)
        self.assertTrue(failed)  # a real error, not a quota stop
        self.assertIn(
            "CENSUS: ERROR; Quota/checkpoint state needs attention", err.getvalue()
        )
        self.assertFalse(
            [c for c in transport.call_args_list if "census.gov" in str(c.args[0])]
        )
        health = json.loads(
            (self.root / "state/petroleum_trade_health.json").read_text()
        )
        self.assertEqual(health["sources"]["Census"]["status"], "error")
        self.assertEqual(
            health["sources"]["Comext"]["status"], "ok"
        )  # other sources unaffected
        self.assertIn(
            "finished_at", health
        )  # the job ran to the end instead of crashing
        self.assertEqual((self.root / "state/sync_state.json").read_text(), "{")

    def kcs(self, transport, env):
        from backend.collectors.petroleum_trade.national import sync_national
        from tests.synthetic_national_trade import national_trade_config

        config = national_trade_config()
        config.pop("india")
        config["japan"].pop("totals_index", None)
        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "config/bilateral_trade.json").write_text(json.dumps(config))
        (self.root / "config/petroleum_trade.json").write_text(
            Path("config/petroleum_trade.json").read_text()
        )
        now = datetime(2026, 10, 12, tzinfo=timezone.utc)
        with (
            patch.dict("os.environ", {"KCS_SERVICE_KEY": "k", **env}),
            contextlib.redirect_stdout(io.StringIO()) as out,
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            health = sync_national(self.root, budget=4, transport=transport, now=now)
        return health, out.getvalue(), err.getvalue()

    def kcs_transport(self, calls):
        from backend.collectors.petroleum_trade.national import KCS

        def transport(url, **kw):
            if url != KCS:
                raise ValueError("Unrelated source disabled in test")
            p = kw["params"]
            calls.append(p["hsSgn"])
            xml = (
                f"<response><header><resultCode>00</resultCode></header><body><totalCount>1</totalCount><items><item>"
                f"<year>{p['strtYymm'][:4]}.{p['strtYymm'][4:]}</year><hsCd>{p['hsSgn']}</hsCd><statCd>{p['cntyCd']}</statCd>"
                f"<impWgt>1000</impWgt><impDlr>20</impDlr><expWgt>0</expWgt><expDlr>0</expDlr></item></items></body></response>"
            )
            return Mock(status_code=200, content=xml.encode(), raise_for_status=Mock())

        return transport

    def test_kcs_run_budget_is_partial_budget(self):
        calls = []
        _, out, _ = self.kcs(self.kcs_transport(calls), {"KCS_REQUEST_BUDGET": "2"})
        self.assertEqual(len(calls), 2)
        self.assertIn("KCS: PARTIAL_BUDGET", out)
        self.assertIn(
            "stopped by local safety budget: run budget of 2 requests used", out
        )

    def test_corrupt_state_stops_kcs_only(self):
        self.corrupt_state()
        calls = []
        health, _, err = self.kcs(self.kcs_transport(calls), {})
        self.assertEqual(calls, [])
        self.assertEqual(health["Korea Customs"]["status"], "error")
        self.assertIn("needs attention", health["Korea Customs"]["detail"])
        self.assertIn("KCS: ERROR", err)
        self.assertIn("Japan Customs", health)

    def firms(self):
        firms = FirmsCheckpointTests("test_map_key_status_bounds_the_run")
        firms.setUp()
        self.addCleanup(firms.tmp.cleanup)
        return firms

    def test_firms_local_request_cap_is_partial_budget(self):
        firms = self.firms()
        firms.config["max_requests"] = 2  # availability + one area query
        _, log = firms.sync()
        self.assertEqual(firms.area, ["2026-10-01"])
        self.assertIn("FIRMS: PARTIAL_BUDGET", log)
        self.assertIn("resume next run from date=2026-10-02", log)

    def test_firms_journal_recovery_alone_is_data_not_success(self):
        from backend.collectors.monitoring import satellite_evidence as s

        firms = self.firms()
        firms.crash_on = "2026-10-02"
        with self.assertRaises(RuntimeError):
            firms.sync()
        later = "2026-10-11T19:00:00+00:00"
        with (
            patch.dict("os.environ", {"FIRMS_MAP_KEY": "TEST_SECRET"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            s.sync(
                firms.root,
                "firms",
                copy.deepcopy(firms.config),
                fetch=firms.fetch,
                now=later,
                key_status=lambda key: (5000, 5000),
            )
        health = json.loads((firms.root / "state/firms_health.json").read_text())
        self.assertIsNone(health["last_success_at"])  # no request of this run succeeded
        self.assertEqual(
            health["last_data_at"], later
        )  # the crashed run's query is now committed
        self.assertEqual(
            [c["date"] for c in firms.tables()["coverage"]], ["2026-10-01"]
        )
