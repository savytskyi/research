import io
import json
import os
import subprocess
import tempfile
import importlib.util
import unittest
from collections import Counter
from pathlib import Path
from backend.orchestration.run_status import DEFER_HEALTH_ENV
from backend.common.file_lock import LOCK_BUSY
from backend.common.job_module import job_module
from types import SimpleNamespace
from unittest.mock import patch

from backend.markets.energy import registry as energy_registry
from backend.collectors.monitoring import registry as fast_registry
from backend.common.common import ROOT
from backend.analytics.assessment import work_queue as assessment_queue
from backend.common.heavy_slot import TURN_ENV, YIELDED
from backend.orchestration import run_locks, runner, step_execution
from backend.orchestration.tiers import (
    ALL,
    DAILY,
    FAST,
    FROZEN,
    PETROLEUM_PREPARE,
    SLOW,
    STAGES,
    TIERS,
    Step,
    focus,
    lane_tier,
)

# Collectors that sync_all.py ran before the tier split; none may be lost.
LEGACY_COLLECTION = [
    "jodi/01_sync_primary.py",
    "jodi/02_sync_secondary.py",
    "jodi/10_crude_production.py",
    "jodi/11_crude_exports.py",
    "jodi/12_crude_imports.py",
    "jodi/13_crude_closing_stocks.py",
    "jodi/14_crude_stock_change.py",
    "jodi/15_crude_refinery_intake.py",
    "jodi/16_total_products_demand.py",
    "jodi/17_total_products_closing_stocks.py",
    "jodi/18_important_country_views.py",
    "jodi/19_jet_kerosene_demand.py",
    "jodi/inventories.py",
    "eia/90_sync_all_eia.py",
    "eia/petroleum.py",
    "eia/petroleum_validate.py",
    "eia/international.py",
    "eia/international_validate.py",
    "petroleum_trade/sync.py",
    "steo/sync.py",
    "official_production/sync.py",
    "official_production/validate.py",
    "asian_oil/sync.py",
    "asian_oil/validate.py",
    "eia/international_prepare.py",
    "market_context/sync.py",
    "pricing/sync.py",
    "mysteel/90_sync_all_mysteel.py",
    "gacc/90_sync_all_gacc.py",
    "cftc/40_sync_disaggregated.py",
    "cftc/41_cl_nymex.py",
    "cftc/42_brent_ice.py",
    "asof/62_release_date_audit.py",
    # Added after the split: point-in-time JODI basket vintages from captured snapshots.
    "jodi/vintages.py",
    # Refined-product imports/exports by product group from the secondary file.
    "jodi/20_product_trade.py",
    # Bounded daily US Census backfill, a no-op until CENSUS_DAILY_BUDGET is set.
    "petroleum_trade/census_daily.py",
    # Bounded daily UN Comtrade history backfill, a no-op until COMTRADE_DAILY_BUDGET is set.
    "comtrade/backfill_daily.py",
    # CFTC disaggregated futures-and-options combined reports (separate from futures only).
    "cftc/43_sync_combined.py",
    # Depth Archive publication check and import.
    "market_depth/sync.py",
    "crypto/sync_binance.py",
    "crypto/sync_kraken.py",
    "crypto/sync_hyperliquid.py",
    "crypto/sync_history.py",
    "world_bank/pink_sheet.py",
    "eia/gas_monthly.py",
    "eia/gas_weekly.py",
    "eia/generation.py",
    "asof/wngsr_archive.py",
    "cftc/bank_participation.py",
    "agriculture/sync.py",
    "metals/sync.py",
    "equities/research_sync.py",
    "equities/ownership_sync.py",
    "equities/etf_sync.py",
    "crypto/sync_research.py",
    "crypto/sync_options.py",
    "cftc/fx.py",
    "macro_market/sync.py",
    "macro_market/sync_us.py",
    "macro_market/sync_publisher_vintages.py",
    "macro_market/sync_calendar.py",
]


class TierDefinitionTests(unittest.TestCase):
    def test_every_job_belongs_to_exactly_one_tier(self):
        collectors = Counter(
            step.script for tier in TIERS.values() for step in tier.collection
        )
        self.assertEqual(sorted(collectors), sorted(LEGACY_COLLECTION))
        self.assertEqual(max(collectors.values()), 1)
        fast = Counter(name for tier in TIERS.values() for name in tier.fast_sources)
        self.assertEqual(set(fast), {s.source for s in fast_registry.SOURCE_PIPELINES})
        self.assertEqual(max(fast.values()), 1)
        energy = Counter(
            name for tier in TIERS.values() for name in tier.energy_sources
        )
        self.assertEqual(
            set(energy), {s.source for s in energy_registry.SOURCE_PIPELINES}
        )
        self.assertEqual(max(energy.values()), 1)
        for tier in TIERS.values():
            for step in (*tier.collection, *tier.options):
                self.assertTrue(
                    importlib.util.find_spec(job_module(step.script)) is not None,
                    step.script,
                )

    def test_shared_collector_entrypoints_keep_provider_arguments(self):
        from backend.collectors.jodi.extract_series import SERIES
        from backend.common.job_module import job_entrypoint

        for step in SLOW.collection:
            module, args = job_entrypoint(step.script)
            if module == "backend.collectors.jodi.extract_series":
                self.assertIn(args[0], SERIES)
        for country in ("australia", "canada", "japan", "uk"):
            with self.subTest(country=country):
                self.assertEqual(
                    job_entrypoint(f"official_inventories/{country}.py"),
                    ("backend.collectors.official_inventories.sync", (country,)),
                )
                self.assertEqual(
                    job_entrypoint(f"official_inventories/{country}_validate.py"),
                    (
                        "backend.collectors.official_inventories.sync",
                        (country, "--validate-only"),
                    ),
                )

    def test_operational_weather_has_an_independent_scheduler_lane(self):
        step = "weather/gfs_sync.py"
        tier = lane_tier(focus(FAST, [], [step]), "weather_forecast")
        self.assertEqual(tier.stages, (step,))
        self.assertFalse(tier.model)

    def test_equity_history_has_an_independent_scheduler_lane(self):
        step = "equities/scheduled.py"
        tier = lane_tier(focus(FAST, [], [step]), "equity_market")
        self.assertEqual(tier.stages, (step,))
        self.assertFalse(tier.options)
        self.assertFalse(tier.model)

    def test_frozen_jobs_are_registered_and_not_in_fast_or_daily(self):
        for name in FROZEN:
            self.assertIn(
                name,
                {s.source for s in fast_registry.SOURCE_PIPELINES} | set(STAGES),
            )
            self.assertNotIn(
                name,
                FAST.fast_sources + DAILY.fast_sources + FAST.stages + DAILY.stages,
            )

    def test_trading_critical_jobs_are_in_fast_tier(self):
        scripts = {step.script for step in FAST.collection}
        for script in (
            "eia/90_sync_all_eia.py",
            "pricing/sync.py",
            "cftc/41_cl_nymex.py",
        ):
            self.assertIn(script, scripts)
        self.assertEqual(
            [s.key for s in FAST.options],
            [
                "sync_options.py --job snapshot --if-due",
                "sync_options.py --job snapshot --symbol ES --if-due",
                "sync_options.py --job futures --no-prepare",
                "sync_options.py --job settlements",
                "sync_options.py --job futures-history --if-due",
                "sync_options.py --job equity-history --if-due",
                "sync_options.py --job futures-intraday --if-due",
                "sync_options.py --job catalog --symbol MCL --if-due",
                *(
                    f"sync_options.py --job snapshot --symbol {symbol} --if-due"
                    for symbol in ("NG", "HG", "GC", "SI", "ZC", "ZW", "ZS")
                ),
            ],
        )
        self.assertIn("assessment/prepare.py", FAST.stages)
        self.assertNotIn("jodi/01_sync_primary.py", scripts)

    def test_sync_all_is_the_union_in_one_pass(self):
        self.assertEqual(
            set(ALL.collection),
            set(FAST.collection + DAILY.collection + SLOW.collection),
        )
        self.assertIsNone(ALL.energy_scope)
        self.assertEqual(set(ALL.locks), set(TIERS))
        order = [s.script for s in ALL.collection]
        self.assertNotIn("opec/sync.py", order)
        self.assertNotIn("rigs/50_baker_hughes_north_america.py", order)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.status = Path(self.temp.name) / "sync_status.json"
        self.calls = []
        self.codes = {}
        for target in (
            patch("builtins.print"),
            patch("sys.stdout", new_callable=io.StringIO),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch(
                "backend.orchestration.runner.ibkr_reachable",
                return_value=(False, "IBKR closed"),
            ),
            patch("backend.orchestration.runner.record_snapshot_skip"),
            patch.dict("os.environ", {"SR_SYNC_STATUS_PATH": str(self.status)}),
        ):
            target.start()
            self.addCleanup(target.stop)

    def subprocess_run(self, args, cwd, **kwargs):
        step = kwargs["env"]["SR_STEP"].split()[0]
        self.calls.append((step, list(args[3:])))
        outcome = self.codes.get(step, 0)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if isinstance(outcome, tuple):
            os.write(kwargs["stdout"], outcome[1].encode())
            outcome = outcome[0]
        return SimpleNamespace(returncode=outcome)

    def run_tier(self, tier, **kwargs):
        with patch("subprocess.run", side_effect=self.subprocess_run):
            return runner.run_tier(tier, **kwargs)

    def read_status(self):
        return json.loads(self.status.read_text())

    def test_fast_tier_runs_only_its_jobs_and_scopes_energy(self):
        self.assertEqual(self.run_tier(FAST), 0)
        steps = [step for step, _ in self.calls]
        self.assertNotIn("jodi/01_sync_primary.py", steps)
        self.assertNotIn("fast/collect_portwatch.py", steps)
        # IBKR closed: the collecting options jobs are skipped, not failed; only the IBKR-free republish runs,
        # after pricing/sync.py so realized volatility sees this run's settlements.
        self.assertEqual(
            [args for step, args in self.calls if step == "sync_options.py"],
            [
                ["--job", "futures-publish"],
                ["--job", "futures-backfill"],
                ["--job", "publish"],
            ],
        )
        self.assertLess(steps.index("pricing/sync.py"), steps.index("sync_options.py"))
        self.assertIn("fast/collect_nga.py", steps)
        energy = dict(self.calls)["energy/sync.py"]
        self.assertEqual(
            [energy[i + 1] for i, a in enumerate(energy) if a == "--collect-source"],
            ["NOAA Weather", "Gulf disruptions"],
        )
        self.assertIn("--scope-source", energy)
        status = self.read_status()
        self.assertEqual(
            status["step_details"]["sync_options.py --job snapshot --if-due"]["status"],
            "skipped",
        )
        self.assertEqual(status["tier"], "fast")
        self.assertFalse(status["in_progress"])
        self.assertTrue(status["model_built"])

    def test_each_step_result_is_published_before_the_run_ends(self):
        seen = {}

        def run(args, cwd, **kwargs):
            step = kwargs["env"]["SR_STEP"].split()[0]
            if step == "pricing/sync.py":
                seen.update(self.read_status())
            return self.subprocess_run(args, cwd, **kwargs)

        tier = focus(FAST, {"eia/90_sync_all_eia.py", "pricing/sync.py"})
        with patch("subprocess.run", side_effect=run):
            runner.run_tier(tier)
        first = seen["step_details"]["eia/90_sync_all_eia.py"]
        self.assertTrue(seen["in_progress"])
        self.assertEqual((first["status"], first["pid"]), ("ok", os.getpid()))
        self.assertEqual(
            seen["last_success"]["eia/90_sync_all_eia.py"], first["finished_at"]
        )

    def test_later_result_of_another_run_is_kept(self):
        from backend.orchestration.run_status import merge_step_results

        early, late = "2026-12-23T08:00:00+00:00", "2026-12-23T09:00:00+00:00"
        step = "eia/gas_weekly.py"
        previous = dict(
            steps={step: 0},
            last_success={step: late},
            step_details={step: dict(status="ok", finished_at=late)},
        )
        failed = step_execution.StepRecord(
            step, "daily", "failed", early, early, exit=1
        )
        steps, success, details = merge_step_results(previous, {step: failed}, late)
        self.assertEqual((steps[step], success[step]), (0, late))
        self.assertEqual(details[step]["status"], "ok")

    def test_manual_source_run_has_its_own_lane(self):
        from scripts.sync_source import manual_tier

        weekly = dict(jobs=["eia/gas_weekly.py"], stages=["energy/sync.py"])
        tier = manual_tier("fast", [weekly])
        with run_locks.flock("sync_fast", blocking=False):
            self.run_tier(tier)
        self.assertIn("eia/gas_weekly.py", [step for step, _ in self.calls])
        self.assertEqual(tier.run_name, "fast_manual")

    def test_yielding_preparation_resumes_after_the_waiting_collector(self):
        step = STAGES[PETROLEUM_PREPARE]
        codes = iter([YIELDED, 0])
        turns = []

        def turn(command, timeout, env):
            turns.append(env[TURN_ENV])
            return next(codes), False, []

        with patch.object(runner, "execute", side_effect=turn) as execute:
            run = runner.TierRun(SLOW)
            self.assertEqual(run.run(step, kind="stage"), 0)
        self.assertEqual(execute.call_count, 2)
        self.assertEqual(run.records[step.key].status, "ok")
        # Every turn saved progress, so each one gets the whole limit.
        self.assertEqual(
            [call.args[1] for call in execute.call_args_list], [step.timeout] * 2
        )
        self.assertEqual(turns, ["1", "2"])

    def test_focused_run_runs_only_selected_jobs_and_keeps_tier_status(self):
        self.run_tier(FAST)
        tier_finished = self.read_status()["tiers"]["fast"]["finished_at"]
        self.calls = []
        tier = focus(
            FAST,
            ["fast:nga"],
            ["fast/build_infrastructure_status.py", "energy/sync.py"],
        )
        self.assertEqual(self.run_tier(tier), 0)
        steps = [step for step, _ in self.calls]
        self.assertEqual(
            steps,
            [
                "fast/collect_nga.py",
                "fast/validate_nga.py",
                "fast/build_infrastructure_status.py",
            ],
        )
        self.assertNotIn(
            "pipeline/01_validate.py", steps
        )  # no collector script: no model rebuild
        status = self.read_status()
        self.assertEqual(status["step_details"]["energy/sync.py"]["status"], "skipped")
        self.assertEqual(status["tiers"]["fast"]["finished_at"], tier_finished)
        self.assertIn("fast/collect_nga.py", status["focused_runs"]["fast"]["steps"])
        self.assertFalse(status["model_requested"])

        # Normalizing a few catalog sources never collects every energy source.
        self.calls = []
        self.run_tier(
            focus(FAST, ["eia/90_sync_all_eia.py"], ["energy/sync.py"], ["EIA"])
        )
        energy = dict(self.calls)["energy/sync.py"]
        self.assertIn("--no-collect", energy)
        self.assertEqual(
            [energy[i + 1] for i, a in enumerate(energy) if a == "--scope-source"],
            ["EIA"],
        )
        self.assertIn("pipeline/01_validate.py", [step for step, _ in self.calls])
        self.assertTrue(self.read_status()["model_requested"])

    def test_scheduler_runs_defer_the_provider_health_report(self):
        tier = focus(FAST, ["fast:nga"])
        with patch(
            "backend.markets.energy.health_report.write_health_report"
        ) as report:
            with patch.dict("os.environ", {DEFER_HEALTH_ENV: "1"}):
                self.run_tier(tier)
            report.assert_not_called()
            self.run_tier(tier)  # a manual --only run still writes it
            report.assert_called_once()
            with patch.dict("os.environ", {DEFER_HEALTH_ENV: "1"}):
                self.run_tier(FAST)  # full tier runs never defer
            self.assertEqual(report.call_count, 2)

    def test_petroleum_trade_only_keeps_publication_stages_without_the_oil_model(self):
        jobs = ["petroleum_trade/sync.py"]
        stages = [
            "petroleum_trade/sync.py --prepare-only",
            "trade_mirror/build.py",
            "russian_seaborne/sync.py",
            "assessment/prepare.py",
        ]
        petroleum = focus(SLOW, jobs, stages)
        self.assertFalse(petroleum.model)
        self.assertEqual(petroleum.stages, tuple(stages))
        self.assertTrue(focus(SLOW, [*jobs, "jodi/01_sync_primary.py"], stages).model)

    def test_pink_sheet_only_does_not_rebuild_the_oil_model(self):
        jobs = ["world_bank/pink_sheet.py"]
        pink_sheet = focus(SLOW, jobs)
        self.assertEqual([step.script for step in pink_sheet.collection], jobs)
        self.assertFalse(pink_sheet.model)
        self.assertTrue(focus(SLOW, [*jobs, "jodi/01_sync_primary.py"]).model)

    def test_focus_rejects_jobs_of_other_tiers(self):
        with self.assertRaises(ValueError):
            focus(FAST, ["jodi/01_sync_primary.py"])
        with self.assertRaises(ValueError):
            focus(DAILY, [], ["events/sync.py"])

    def test_options_job_runs_when_gateway_is_reachable(self):
        with patch(
            "backend.orchestration.runner.ibkr_reachable", return_value=(True, "")
        ):
            self.run_tier(FAST)
        self.assertEqual(
            self.calls[0], ("sync_options.py", ["--job", "snapshot", "--if-due"])
        )

    def test_model_inputs_not_collected_yet_are_pending_not_failed(self):
        # First synchronization: JODI (slow tier) has not run when the fast tier validates; exit 4.
        self.codes = {
            "pipeline/01_validate.py": (
                4,
                "jodi/secondary exists FAIL ...\n"
                "model inputs not collected yet: jodi/secondary\n",
            )
        }
        self.assertEqual(self.run_tier(FAST), 0)
        steps = [step for step, _ in self.calls]
        self.assertNotIn("pipeline/02_build_monthly_model_table.py", steps)
        status = self.read_status()
        detail = status["step_details"]
        self.assertEqual(detail["pipeline/01_validate.py"]["status"], "skipped")
        self.assertEqual(
            detail["pipeline/01_validate.py"]["reason"],
            "pending: model inputs not collected yet: jodi/secondary",
        )
        self.assertEqual(
            detail["pipeline/02_build_monthly_model_table.py"]["status"], "skipped"
        )
        self.assertTrue(
            detail["pipeline/02_build_monthly_model_table.py"]["reason"].startswith(
                "pending"
            )
        )
        self.assertNotIn(
            "pipeline/01_validate.py", [item["step"] for item in status["failed"]]
        )
        self.assertFalse(status["model_built"])

    def test_publish_stage_skips_while_an_options_snapshot_holds_the_lock(self):
        # 2026-12-08 15:45: the curve was captured, publish met the snapshot's CL lock (exit 75) and failed the run.
        self.codes = {
            "sync_options.py": (
                75,
                "Another CL options sync is running (...); exiting.\n",
            )
        }
        with patch.object(runner.obs, "event") as events:
            self.assertEqual(self.run_tier(FAST), 0)
        event = next(
            call.kwargs
            for call in events.call_args_list
            if call.args == ("sync.step.end",)
            and call.kwargs.get("step") == "sync_options.py --job publish"
        )
        self.assertEqual((event["status"], event["level"]), ("skipped", "warning"))
        status = self.read_status()
        detail = status["step_details"]["sync_options.py --job publish"]
        self.assertEqual(
            (detail["status"], detail["reason"]),
            ("skipped", "another options sync of this symbol is running"),
        )
        self.assertNotIn(
            "sync_options.py --job publish", [item["step"] for item in status["failed"]]
        )

    def test_cancelled_step_preserves_completed_work_and_releases_tier_lock(self):
        tier = focus(FAST, ["market_context/sync.py", "cftc/41_cl_nymex.py"])

        def cancel_second(command, cwd, **kwargs):
            if kwargs["env"]["SR_STEP"] == "cftc/41_cl_nymex.py":
                raise KeyboardInterrupt
            return SimpleNamespace(returncode=0)

        with patch("subprocess.run", side_effect=cancel_second):
            self.assertEqual(runner.run_tier(tier), 130)

        status = self.read_status()
        self.assertTrue(status["interrupted"])
        self.assertFalse(status["running"])
        self.assertEqual(
            status["step_details"]["market_context/sync.py"]["status"], "ok"
        )
        cancelled = status["step_details"]["cftc/41_cl_nymex.py"]
        self.assertEqual(
            (cancelled["exit"], cancelled["reason"]), (130, "cancelled by SIGINT")
        )
        progress = json.loads(
            self.status.with_name("sync_progress_fast.json").read_text()
        )
        self.assertTrue(progress["finished_at"])
        with run_locks.flock("sync_fast", blocking=False) as acquired:
            self.assertTrue(acquired)

    def test_failure_is_isolated_reported_and_carried_across_tiers(self):
        self.codes = {
            "eia/90_sync_all_eia.py": (
                1,
                "Traceback (most recent call last):\n"
                "ValueError: bad response ?api_key=SECRET\n",
            ),
            "fast/collect_gdacs.py": "timeout",
        }
        self.assertEqual(self.run_tier(FAST), 1)
        steps = [step for step, _ in self.calls]
        self.assertIn(
            "cftc/40_sync_disaggregated.py", steps
        )  # attempted after EIA failed
        self.assertIn("assessment/prepare.py", steps)
        detail = self.read_status()["step_details"]
        self.assertEqual(detail["eia/90_sync_all_eia.py"]["status"], "failed")
        self.assertIn(
            "ValueError: bad response", detail["eia/90_sync_all_eia.py"]["reason"]
        )
        self.assertNotIn("SECRET", detail["eia/90_sync_all_eia.py"]["reason"])
        self.assertEqual(detail["fast/collect_gdacs.py"]["status"], "timeout")
        for key in ("started_at", "finished_at", "duration_seconds"):
            self.assertIn(key, detail["cftc/41_cl_nymex.py"])

        # A later daily run keeps reporting the fast failure and passes it on.
        self.codes, self.calls = {}, []
        self.assertEqual(self.run_tier(DAILY), 0)
        status = self.read_status()
        self.assertIn({"step": "eia/90_sync_all_eia.py", "exit": 1}, status["failed"])
        self.assertEqual(status["steps"]["eia/90_sync_all_eia.py"], 1)
        energy = dict(self.calls)["energy/sync.py"]
        self.assertIn("eia/90_sync_all_eia.py", energy)
        model_env = json.loads(self.model_env())
        self.assertEqual(model_env, ["eia/90_sync_all_eia.py"])

        # The next successful fast run clears it.
        self.calls = []
        self.assertEqual(self.run_tier(FAST), 0)
        self.assertEqual(self.read_status()["failed"], [])
        self.assertEqual(set(self.read_status()["tiers"]), {"fast", "daily"})

    def test_overlapping_run_does_not_resurrect_a_failure_cleared_meanwhile(self):
        # 2026-10-25: a daily run started before petroleum_trade succeeded in the slow tier, then
        # finished after it and wrote the stale failure back from its start-time snapshot.
        trade, daily = (
            focus(SLOW, ["petroleum_trade/sync.py"]),
            focus(DAILY, ["asian_oil/validate.py"]),
        )
        self.codes = {"petroleum_trade/sync.py": 1}
        self.assertEqual(self.run_tier(trade), 1)
        self.assertEqual(self.read_status()["focused_runs"]["slow"]["exit"], 1)
        self.assertIn(
            {"step": "petroleum_trade/sync.py", "exit": 1}, self.read_status()["failed"]
        )

        self.codes = {}
        overlapped = self.subprocess_run

        def daily_step(args, cwd, **kwargs):
            if kwargs["env"]["SR_STEP"] == "asian_oil/validate.py":
                self.assertEqual(
                    self.run_tier(trade), 0
                )  # the slow tier succeeds mid-run
            return overlapped(args, cwd, **kwargs)

        with patch("subprocess.run", side_effect=daily_step):
            self.assertEqual(runner.run_tier(daily), 0)
        status = self.read_status()
        self.assertEqual(status["steps"]["petroleum_trade/sync.py"], 0)
        self.assertEqual(status["focused_runs"]["slow"]["exit"], 0)
        self.assertNotIn(
            "petroleum_trade/sync.py", [item["step"] for item in status["failed"]]
        )

    def model_env(self):
        with patch(
            "subprocess.run",
            side_effect=lambda args, cwd, **kw: (
                self.envs.append(kw["env"]) or SimpleNamespace(returncode=0)
            ),
        ):
            self.envs = []
            run = runner.TierRun(DAILY)
            run.started_at = "x"
            run.previous = self.read_status()
            run.run_model()
        return self.envs[1]["SR_SYNC_FAILED_STEPS"]

    def test_orchestration_error_in_one_phase_does_not_stop_the_others(self):
        with patch(
            "backend.collectors.monitoring.registry.run_fast_pipeline",
            side_effect=RuntimeError("broken registry"),
        ):
            self.assertEqual(self.run_tier(FAST), 1)
        self.assertIn("assessment/prepare.py", [s for s, _ in self.calls])
        status = self.read_status()
        self.assertFalse(status["in_progress"])
        self.assertIn(
            "broken registry",
            status["step_details"]["orchestration:run_fast_sources"]["reason"],
        )

    def test_frozen_job_runs_only_when_included(self):
        with patch.dict("os.environ", {"GFW_SHIPPING_ENABLED": "1"}):
            self.run_tier(SLOW)
            self.assertNotIn("fast/collect_gfw_shipping.py", [s for s, _ in self.calls])
            self.assertEqual(
                self.read_status()["step_details"]["fast:gfw_shipping"]["status"],
                "skipped",
            )
            self.calls = []
            self.run_tier(SLOW, include_frozen=True)
            self.assertIn("fast/collect_gfw_shipping.py", [s for s, _ in self.calls])

    def test_frozen_vessel_jobs_skip_by_default_and_run_when_included(self):
        self.run_tier(SLOW)
        called = [s for s, _ in self.calls]
        self.assertNotIn("fast/collect_gfw.py", called)
        self.assertNotIn("tanker_activity/sync.py", called)
        self.assertIn(
            "russian_seaborne/sync.py", called
        )  # uses the tanker_activity library, not its stage
        details = self.read_status()["step_details"]
        self.assertEqual(details["fast:gfw"]["status"], "skipped")
        self.assertEqual(details["tanker_activity/sync.py"]["status"], "skipped")
        self.assertIn("frozen", details["tanker_activity/sync.py"]["reason"])
        self.calls = []
        self.run_tier(SLOW, include_frozen=True)
        called = [s for s, _ in self.calls]
        self.assertIn("fast/collect_gfw.py", called)
        self.assertIn("tanker_activity/sync.py", called)

    def test_progress_lists_planned_steps_with_live_state_and_last_durations(self):
        progress_path = run_locks.sync_progress_path("fast")
        self.status.write_text(
            json.dumps(
                {
                    "step_details": {
                        "pricing/sync.py": {
                            "started_at": "2026-10-01T00:00:00+00:00",
                            "duration_seconds": 114.0,
                        }
                    }
                }
            )
        )
        seen = {}

        def record_progress(args, cwd, **kwargs):
            step = kwargs["env"]["SR_STEP"].split()[0]
            if step == "pricing/sync.py":
                seen.update(
                    {
                        item["step"]: item["status"]
                        for item in json.loads(progress_path.read_text())["steps"]
                    }
                )
            return self.subprocess_run(args, cwd, **kwargs)

        with patch("subprocess.run", side_effect=record_progress):
            runner.run_tier(FAST)
        # While pricing ran: earlier collectors done, pricing running, later steps pending.
        self.assertEqual(seen["eia/90_sync_all_eia.py"], "ok")
        self.assertEqual(seen["pricing/sync.py"], "running")
        self.assertEqual(seen["assessment/prepare.py"], "pending")
        self.assertEqual(seen["sync_options.py --job snapshot --if-due"], "skipped")
        progress = json.loads(progress_path.read_text())
        self.assertIsNotNone(progress["finished_at"])
        steps = {item["step"]: item for item in progress["steps"]}
        self.assertEqual(
            [item["step"] for item in progress["steps"]][: len(FAST.options)],
            [s.key for s in FAST.options],
        )
        self.assertEqual(steps["pricing/sync.py"]["expected_seconds"], 114.0)
        self.assertIsNone(steps["eia/90_sync_all_eia.py"]["expected_seconds"])
        self.assertEqual(steps["fast/validate_nga.py"]["status"], "ok")
        self.assertNotIn("pending", {item["status"] for item in progress["steps"]})

    def test_held_tier_lock_exits_without_running(self):
        with run_locks.flock("sync_fast", blocking=False) as acquired:
            self.assertTrue(acquired)
            self.assertEqual(self.run_tier(FAST), LOCK_BUSY)
            # sync_all needs every tier lock.
            self.assertEqual(self.run_tier(ALL), LOCK_BUSY)
        self.assertEqual(self.calls, [])

    def test_memory_heavy_step_wait_exhaustion_does_not_start_collector(self):
        from backend.storage.locks import Slots

        root = Path(self.temp.name)
        step = Step("energy/sync.py", 60)
        with (
            patch.object(runner, "ROOT", root),
            patch.object(runner, "execute", return_value=(0, False, [])) as execute,
            patch.dict(
                os.environ,
                {"SR_MEMORY_HEAVY_STEPS": "1", "SR_MEMORY_HEAVY_WAIT_SECONDS": "0"},
            ),
        ):
            run = runner.TierRun(FAST)
            with Slots(root, "memory_heavy", 1).acquire(0):
                self.assertEqual(run.run(step), 1)
                execute.assert_not_called()
            self.assertIn("slot did not become available", run.records[step.key].reason)
            self.assertEqual(run.run(step), 0)
            execute.assert_called_once()

    def test_rows_written_come_from_the_run_log(self):
        import backend.storage as storage

        root = Path(self.temp.name)
        storage.for_root(root).database(
            "system"
        ).migrate()  # the run log (system.sqlite run_log) exists

        def append(args, cwd, **kwargs):
            env = kwargs["env"]
            own, other = (
                (env["SR_RUN_ID"], env["SR_STEP"]),
                ("other-tier-run", "jodi/01_sync_primary.py"),
            )
            with storage.for_root(root).write("system") as con:
                con.executemany(
                    "INSERT INTO run_log (synced_at_utc, source, dataset, status, rows_before, rows_after, "
                    "new_rows, revised_rows, note, run_id, step) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        ("t", "EIA", "a", "ok", 1, 4, 3, 1, "", *own),
                        # a step of another tier running at the same time: not this step's rows
                        (
                            "t",
                            "JODI",
                            "primary",
                            "ok",
                            0,
                            7004600,
                            7004600,
                            0,
                            "",
                            *other,
                        ),
                        ("t", "EIA", "b", "error", 0, 0, 0, 0, "", *own),
                    ],
                )
            return SimpleNamespace(returncode=0)

        with (
            patch.object(runner, "ROOT", root),
            patch("subprocess.run", side_effect=append),
        ):
            run = runner.TierRun(FAST)
            run.run(Step("eia/90_sync_all_eia.py", 60))
        self.assertEqual(
            run.records["eia/90_sync_all_eia.py"].rows,
            dict(datasets=2, new_rows=3, revised_rows=1, errors=1),
        )


class AssessmentQueueRunnerTests(unittest.TestCase):
    """Scheduler runs request assessment instead of running it; the assessment lane and manual runs run it and clear
    exactly the requests made before they started (analytics/assessment/work_queue.py)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.status = Path(self.temp.name) / "sync_status.json"
        self.calls = []
        self.codes = {}
        for target in (
            patch("builtins.print"),
            patch("sys.stdout", new_callable=io.StringIO),
            patch("backend.markets.energy.health_report.write_health_report"),
            patch("backend.collectors.monitoring.registry.report_noncollection"),
            patch("backend.markets.energy.sync_report.watermark", return_value=0),
            patch("backend.markets.energy.sync_report.report", return_value=[]),
            patch(
                "backend.orchestration.runner.ibkr_reachable",
                return_value=(False, "IBKR closed"),
            ),
            patch("backend.orchestration.runner.record_snapshot_skip"),
            patch.dict("os.environ", {"SR_SYNC_STATUS_PATH": str(self.status)}),
        ):
            target.start()
            self.addCleanup(target.stop)
        os.environ.pop(assessment_queue.DEFER_ENV, None)

    def subprocess_run(self, args, cwd, **kwargs):
        step = kwargs["env"]["SR_STEP"].split()[0]
        self.calls.append(step)
        if self.codes.get(step) == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        return SimpleNamespace(returncode=self.codes.get(step, 0))

    def run_tier(self, tier, defer=False):
        env = {assessment_queue.DEFER_ENV: "1"} if defer else {}
        with (
            patch("subprocess.run", side_effect=self.subprocess_run),
            patch.dict("os.environ", env),
        ):
            return runner.run_tier(tier)

    def pending(self):
        return assessment_queue.read(
            ROOT
        )  # follows SR_SYNC_STATUS_PATH: the temporary directory

    def test_pending_file_follows_the_isolated_status_path(self):
        self.assertEqual(
            assessment_queue._path(ROOT),
            self.status.with_name("assessment_pending.json"),
        )

    def test_scheduler_run_requests_assessment_instead_of_running_it(self):
        tier = focus(
            FAST,
            ["fast:nga"],
            ["fast/build_infrastructure_status.py", "assessment/prepare.py"],
        )
        self.assertEqual(self.run_tier(tier, defer=True), 0)
        self.assertNotIn("assessment/prepare.py", self.calls)
        self.assertIn(
            "fast/build_infrastructure_status.py", self.calls
        )  # its own stages still run first
        requests = self.pending()["requests"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["sources"], ["nga"])
        detail = json.loads(self.status.read_text())["step_details"][
            "assessment/prepare.py"
        ]
        self.assertEqual(detail["status"], "skipped")
        self.assertIn("queued for the assessment lane", detail["reason"])

    def test_assessment_lane_runs_it_and_clears_earlier_requests(self):
        assessment_queue.request(ROOT, sources=["eia_weekly"], run="fast")
        lane = lane_tier(focus(FAST, [], ["assessment/prepare.py"]), "assessment")
        self.assertEqual(
            self.run_tier(lane, defer=True), 0
        )  # the scheduler sets DEFER on the lane run too
        self.assertEqual(self.calls, ["assessment/prepare.py"])
        state = self.pending()
        self.assertEqual(state["requests"], [])
        self.assertEqual(state["last_attempt"]["status"], "ok")

    def test_assessment_history_batch_respects_a_host_override(self):
        lane = lane_tier(focus(FAST, [], ["assessment/prepare.py"]), "assessment")
        batch_env = "SR_ENERGY_HISTORY_BATCH"
        with (
            patch.dict("os.environ"),
            patch.object(self, "subprocess_run", wraps=self.subprocess_run) as child,
        ):
            os.environ.pop(batch_env, None)
            self.assertEqual(self.run_tier(lane), 0)
            self.assertEqual(child.call_args.kwargs["env"][batch_env], "1000")
            os.environ[batch_env] = "250"
            self.assertEqual(self.run_tier(lane), 0)
            self.assertEqual(child.call_args.kwargs["env"][batch_env], "250")

    def test_failed_or_timed_out_assessment_keeps_pending_requests(self):
        assessment_queue.request(ROOT, sources=["gulf_disruptions"], run="fast")
        lane = lane_tier(focus(FAST, [], ["assessment/prepare.py"]), "assessment")
        for outcome, status in ((1, "failed"), ("timeout", "timeout")):
            self.codes["assessment/prepare.py"] = outcome
            self.run_tier(lane, defer=True)
            state = self.pending()
            self.assertEqual(len(state["requests"]), 1, outcome)
            self.assertEqual(state["last_attempt"]["status"], status)

    def test_manual_runs_still_run_assessment_inline_and_clear_requests(self):
        assessment_queue.request(ROOT, sources=["opec"], run="daily")
        tier = focus(
            FAST,
            ["fast:nga"],
            ["fast/build_infrastructure_status.py", "assessment/prepare.py"],
        )
        self.assertEqual(self.run_tier(tier, defer=False), 0)
        self.assertIn("assessment/prepare.py", self.calls)
        self.assertEqual(self.pending()["requests"], [])
        self.calls.clear()
        self.assertEqual(self.run_tier(FAST, defer=False), 0)  # full tier
        self.assertIn("assessment/prepare.py", self.calls)

    def test_nga_and_gdacs_request_assessment_again(self):
        # Their infrastructure evidence (data/derived/infrastructure_status_daily.csv) is an assessment input; a request
        # costs their run nothing, so it is restored after P3 removed the inline stage.
        from backend.orchestration import source_status

        sources = {s["id"]: s for s in source_status.load_sources(ROOT)}
        for sid in ("nga", "gdacs"):
            self.assertIn("assessment/prepare.py", sources[sid]["stages"])
        self.assertEqual(
            sorted(sid for sid, s in sources.items() if s.get("assessment_priority")),
            ["cftc_cot", "eia_weekly", "ice_cot", "opec"],
        )


class RegistrySelectionTests(unittest.TestCase):
    def test_fast_pipeline_selects_sources(self):
        calls = []
        with (
            patch.object(fast_registry, "report_noncollection"),
            patch.object(fast_registry, "SOURCE_CHECKS", ()),
        ):
            fast_registry.run_fast_pipeline(
                lambda step, timeout: calls.append(step) or 0, sources={"nga"}
            )
        self.assertEqual(calls, ["fast/collect_nga.py", "fast/validate_nga.py"])

    def test_energy_sources_and_timeout_select_sources(self):
        calls = []
        energy_registry.run_sources(
            lambda step, timeout: calls.append(step) or 0, {"Gulf disruptions"}
        )
        self.assertEqual(calls, ["gulf/sync.py", "gulf/validate.py"])
        self.assertEqual(
            energy_registry.pipeline_timeout_seconds({"Gulf disruptions"}),
            1800 + 2 * 1800,
        )
        self.assertGreater(
            energy_registry.pipeline_timeout_seconds(),
            energy_registry.pipeline_timeout_seconds(set()),
        )


if __name__ == "__main__":
    unittest.main()
