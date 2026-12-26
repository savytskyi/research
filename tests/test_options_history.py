"""Options history: snapshot retention, as-of / comparison selection, same-contract
changes, disappearing expiries and new strikes, OI null/zero, multipliers, partial IBKR responses, run
validation, raw storage and the scheduled pipeline. Offline: fake gateway, in-memory / temp databases."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from backend.markets.options import pipeline, portfolio
from backend.markets.options.analytics import formulas as f
from backend.markets.options.analytics import queries, snapshots
from backend.markets.options.collector import (
    SnapshotCollector,
    observation_row,
    validate_run,
)
from backend.markets.options.models import GatewayError, MarketDataResult
from backend.markets.options.store import OptionsStore
from backend.markets.options.values import PARSED_KEYS, option_fields, residual_raw
from tests.test_options import (
    NOON,
    OPTIONS,
    ClosedGateway,
    FakeGateway,
    config,
    full_raw,
)
from tests.test_options_analytics import FUT, Fixture, full_chain, obs
from backend.markets.options.duck import OneShot  # noqa: E402

STATS = dict(complete_count=0, partial_count=0, failed_count=0)


def stats(complete=0, partial=0, failed=0):
    return dict(
        STATS, complete_count=complete, partial_count=partial, failed_count=failed
    )


class DeadGateway(FakeGateway):
    """A session that drops on batch ``drop_at`` and cannot reconnect."""

    def __init__(self, drop_at, **kw):
        super().__init__(fail_batches={drop_at}, **kw)

    def ensure_connected(self):
        raise GatewayError("IBKR connection lost and reconnect attempts exhausted")


# Retention -----------------------------------------------------------------------------------
class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.store = OptionsStore(":memory:")

    def tearDown(self):
        self.store.close()

    def collect(self, gateway, clock):
        return SnapshotCollector(
            gateway, self.store, config(), clock=lambda: clock
        ).run("CL", months=3)

    def test_every_run_appends_and_never_replaces(self):
        first = self.collect(FakeGateway(), NOON)
        second_raws = {c.con_id: full_raw(c.right, bid=4.0, ask=4.2) for c in OPTIONS}
        second = self.collect(FakeGateway(raws=second_raws), NOON + timedelta(hours=3))
        db = OneShot(self.store)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM option_snapshot_runs").fetchone()[0], 2
        )
        per_run = dict(
            db.execute(
                "SELECT run_id, COUNT(*) FROM option_observations GROUP BY run_id"
            ).fetchall()
        )
        self.assertEqual(per_run, {first["run_id"]: 24, second["run_id"]: 24})
        # The first snapshot's values are untouched by the second collection.
        bids = dict(
            db.execute(
                "SELECT run_id, MAX(bid) FROM option_observations GROUP BY run_id"
            ).fetchall()
        )
        self.assertEqual(bids, {first["run_id"]: 2.9, second["run_id"]: 4.0})
        # Each snapshot is its own run with its own start time (the fake gateway stamps one capture time).
        started = dict(
            db.execute("SELECT id, started_at FROM option_snapshot_runs").fetchall()
        )
        self.assertLess(started[first["run_id"]], started[second["run_id"]])

    def test_static_metadata_is_stored_once_per_contract(self):
        self.collect(FakeGateway(), NOON)
        self.collect(FakeGateway(), NOON + timedelta(days=1))
        db = OneShot(self.store)
        contracts, distinct = db.execute(
            "SELECT COUNT(*), COUNT(DISTINCT con_id) FROM option_contracts"
        ).fetchone()
        self.assertEqual((contracts, distinct), (24, 24))
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM option_expiries").fetchone()[0], 4
        )
        first, last = db.execute(
            "SELECT first_seen_at, last_seen_at FROM option_contracts LIMIT 1"
        ).fetchone()
        self.assertLess(
            first, last
        )  # seen again: last_seen_at moves, the row is not duplicated


# Validation / partial IBKR responses ----------------------------------------------------------
class ValidationTests(unittest.TestCase):
    def test_validate_run_rules(self):
        policy = dict(min_data_share=0.5)
        self.assertEqual(validate_run(stats(complete=10), 10, None, 0, policy)[0], "ok")
        self.assertEqual(
            validate_run(stats(complete=8, failed=2), 10, None, 0, policy)[0], "partial"
        )
        self.assertEqual(
            validate_run(stats(complete=10), 10, None, 1, policy)[0], "partial"
        )  # a month undiscovered
        status, error, detail = validate_run(stats(failed=10), 10, None, 0, policy)
        self.assertEqual(
            (status, error), ("failed", "no market data received for any contract")
        )
        status, error, detail = validate_run(
            stats(complete=9, failed=1), 10, "connection lost", 0, policy, uncollected=1
        )
        self.assertEqual(status, "failed")
        self.assertIn(
            "interrupted: connection lost (1 of 10 contracts never collected)", error
        )
        # Lost only during the retry pass: every contract was requested once -> usable, flagged.
        status, error, detail = validate_run(
            stats(complete=9, failed=1), 10, "connection lost", 0, policy, uncollected=0
        )
        self.assertEqual(
            (status, error, detail["session_lost"]),
            ("partial", None, "connection lost"),
        )
        status, error, detail = validate_run(
            stats(partial=4, failed=6), 10, None, 0, policy
        )
        self.assertEqual(
            (status, detail["data_share"], detail["passed"]), ("failed", 0.4, False)
        )
        self.assertIn("only 40.0%", error)

    def test_missing_near_money_quotes_downgrade_to_partial(self):
        # Run 4 (2026-10-14): 125 of 256 near-money rows quoted; greeks/OI fine, implied vol unusable.
        policy = dict(min_data_share=0.5, min_near_money_quote_share=0.8)
        status, error, detail = validate_run(
            stats(complete=10), 10, None, 0, policy, near_money=(125, 256)
        )
        self.assertEqual(
            (status, error, detail["passed"], detail["near_money_quote_share"]),
            ("partial", None, True, 0.4883),
        )
        self.assertIn("125 of 256 near-money contracts", detail["warning"])
        self.assertEqual(
            validate_run(
                stats(complete=10), 10, None, 0, policy, near_money=(250, 250)
            )[0],
            "ok",
        )
        self.assertEqual(
            validate_run(stats(complete=10), 10, None, 0, policy, near_money=(0, 0))[0],
            "ok",
        )

    def test_revalidate_stored_runs_applies_the_minimum_share(self):
        store = OptionsStore(":memory:")
        self.addCleanup(store.close)
        ids = []
        for status, complete, partial, requested in (
            ("partial", 489, 391, 9046),
            ("ok", 1872, 626, 2498),
            ("partial", 40, 20, 100),
            ("failed", 0, 0, 10),
        ):
            run_id = store.start_run(
                "CL", "NYMEX", "2026-10-12T15:00:00Z", "2026-10-12", {}, "live", 1
            )
            store.update_run(
                run_id,
                status=status,
                contracts_requested=requested,
                complete_count=complete,
                partial_count=partial,
                failed_count=requested - complete - partial,
            )
            ids.append(run_id)
        self.assertEqual(store.revalidate_runs(0.5, "CL"), [ids[0]])
        rows = {
            r["id"]: r
            for r in OneShot(store).execute(
                "SELECT id, status, error FROM option_snapshot_runs"
            )
        }
        self.assertEqual(
            [rows[i]["status"] for i in ids], ["failed", "ok", "partial", "failed"]
        )
        self.assertIn("only 9.7% of 9046", rows[ids[0]]["error"])
        self.assertEqual(store.revalidate_runs(0.5, "CL"), [])  # idempotent
        self.assertEqual(store.revalidate_runs(0.5, "MCL"), [])

    def setUp(self):
        self.store = OptionsStore(":memory:")

    def tearDown(self):
        self.store.close()

    def collect(self, gateway, **collection):
        cfg = config()
        cfg["collection"].update(collection)
        return SnapshotCollector(gateway, self.store, cfg, clock=lambda: NOON).run(
            "CL", months=3
        )

    def usable_expiries(self, run_id):
        snapshots.refresh_catalog(OneShot(self.store))
        return (
            OneShot(self.store)
            .execute(
                "SELECT COUNT(*) FROM option_expiry_snapshots WHERE run_id = ? AND usable = 1",
                (run_id,),
            )
            .fetchone()[0]
        )

    def test_partial_ibkr_response_is_partial_and_usable(self):
        empty = {c.con_id: {} for c in OPTIONS[:3]}  # three tickers come back empty
        summary = self.collect(FakeGateway(raws=empty))
        self.assertEqual(summary["status"], "partial")
        self.assertTrue(summary["validation"]["passed"])
        rows = dict(
            OneShot(self.store)
            .execute(
                "SELECT c.con_id, o.status FROM option_observations o JOIN option_contracts c ON c.id = o.option_contract_id "
                "WHERE o.run_id = ?",
                (summary["run_id"],),
            )
            .fetchall()
        )
        self.assertEqual(
            {rows[c] for c in empty}, {"failed"}
        )  # kept as explicit failed rows, never dropped
        self.assertEqual(sum(s == "complete" for s in rows.values()), 21)
        self.assertGreater(self.usable_expiries(summary["run_id"]), 0)

    def test_mostly_empty_chain_is_failed_and_never_usable(self):
        empty = {
            c.con_id: {} for c in OPTIONS[6:]
        }  # only the first expiry (6 contracts) returns data
        summary = self.collect(FakeGateway(raws=empty))
        self.assertEqual(summary["status"], "failed")
        self.assertIn("requested contracts returned market data", summary["error"])
        self.assertEqual(self.usable_expiries(summary["run_id"]), 0)
        events = [
            r[0]
            for r in OneShot(self.store).execute(
                "SELECT message FROM option_run_events WHERE run_id = ? AND stage IN ('market_data', 'validate')",
                (summary["run_id"],),
            )
        ]
        self.assertTrue(
            any("no market data for any of" in m for m in events)
        )  # silent data stop is visible
        self.assertTrue(any(m.startswith("failed:") for m in events))

    def test_interrupted_run_is_failed_not_partial(self):
        summary = self.collect(DeadGateway(drop_at=3))
        self.assertEqual(summary["status"], "failed")
        self.assertIn("interrupted", summary["error"])
        run = (
            OneShot(self.store)
            .execute(
                "SELECT status, error, finished_at FROM option_snapshot_runs WHERE id = ?",
                (summary["run_id"],),
            )
            .fetchone()
        )
        self.assertEqual(run["status"], "failed")
        self.assertIsNotNone(run["finished_at"])
        self.assertEqual(self.usable_expiries(summary["run_id"]), 0)

    def test_session_lost_in_retry_pass_keeps_the_snapshot(self):
        empty = {
            c.con_id: {} for c in OPTIONS[:3]
        }  # 24 contracts / batch 4 = 6 batches; 3 retried in batch 7
        summary = self.collect(DeadGateway(drop_at=7, raws=empty))
        self.assertEqual(summary["status"], "partial")
        self.assertEqual(summary["validation"]["uncollected"], 0)
        self.assertGreater(self.usable_expiries(summary["run_id"]), 0)

    def test_gateway_unavailable_writes_no_run(self):
        summary = self.collect(ClosedGateway())
        self.assertEqual(summary["status"], "failed")
        self.assertIn("Cannot connect", summary["error"])
        self.assertIsNone(summary.get("run_id"))
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM option_snapshot_runs")
            .fetchone()[0],
            0,
        )


class FreshnessTests(unittest.TestCase):
    def test_stale_means_a_due_snapshot_is_missing(self):
        from backend.markets.options import api

        fx = Fixture()
        fx.run("2026-10-16", "19:30:00", rows=full_chain())  # Friday post-settlement
        a = fx.analytics()
        ref = a.expiry(FUT, "20261117", "LO")
        settings = pipeline.schedule_settings(config())
        weekend = api.freshness(
            a, ref, None, now=SATURDAY + timedelta(days=1), schedule=settings
        )
        self.assertFalse(weekend["stale"])  # ~44 h old, but nothing was due since
        self.assertEqual((weekend["snapshots"], weekend["history"]), (1, False))
        monday = api.freshness(
            a,
            ref,
            None,
            now=datetime(2026, 10, 19, 13, 0, tzinfo=timezone.utc),
            schedule=settings,
        )
        self.assertTrue(
            monday["stale"]
        )  # the Monday morning window ended without a snapshot
        self.assertEqual(monday["expected_window"]["name"], "morning")
        self.assertTrue(
            api.freshness(
                a, ref, "2026-10-16T20:00:00Z", now=SATURDAY, schedule=settings
            )["replay"]
        )


# Raw storage ---------------------------------------------------------------------------------
class RawStorageTests(unittest.TestCase):
    def test_residual_raw_drops_only_parsed_values(self):
        raw = full_raw(
            "C",
            time="2026-10-12T16:00:00+00:00",
            minTick=0.01,
            prevBid=2.8,
            snapshotPermissions=0,
        )
        residual = residual_raw(raw)
        self.assertEqual(
            residual,
            {
                "time": "2026-10-12T16:00:00+00:00",
                "minTick": 0.01,
                "prevBid": 2.8,
                "snapshotPermissions": 0,
                "modelGreeks": {"tickAttrib": 0},
                "bidGreeks": {"tickAttrib": 0},
                "askGreeks": {"tickAttrib": 0},
            },
        )
        self.assertFalse(PARSED_KEYS & residual.keys())
        # Every value dropped from raw is in the parsed columns.
        fields = option_fields(raw, "C")
        self.assertEqual(
            (fields["bid"], fields["open_interest"], fields["model_gamma"]),
            (2.9, 150.0, 0.03),
        )

    def test_full_mode_and_parse_errors_keep_the_whole_ticker(self):
        contract = OPTIONS[0]
        result = MarketDataResult(contract.con_id, full_raw("C"), [], NOON)
        full = observation_row(
            1, contract, 1, result, "2026-10-12", None, 1, raw_storage="full"
        )
        self.assertEqual(full["raw"], full_raw("C"))
        broken = MarketDataResult(
            contract.con_id, {"modelGreeks": "not a dict"}, [], NOON
        )
        row = observation_row(1, contract, 1, broken, "2026-10-12", None, 1)
        self.assertEqual(
            (row["status"], row["raw"]), ("failed", {"modelGreeks": "not a dict"})
        )


# As-of selection and comparisons --------------------------------------------------------------
class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()
        self.r1 = self.fx.run(
            "2026-10-12", "20:00:00", rows=full_chain(oi=100.0, iv=0.40)
        )  # post-settlement D-1
        self.r2 = self.fx.run(
            "2026-10-13", "12:30:00", rows=full_chain(oi=120.0, iv=0.42)
        )  # morning
        self.r_bad = self.fx.run(
            "2026-10-13", "15:00:00", status="failed", rows=full_chain(oi=1.0)
        )
        self.r3 = self.fx.run(
            "2026-10-13", "16:30:00", rows=full_chain(oi=120.0, iv=0.45)
        )  # intraday
        self.a = self.fx.analytics()
        self.ref = self.a.expiry(FUT, "20261117", "LO")

    def resolved(self, **kw):
        return {
            p: (r["snapshot"] or {}).get("run_id")
            for p, r in snapshots.resolve_presets(self.fx.db, self.fx.lo, **kw).items()
        }

    def test_prior_is_the_previous_snapshot_previous_is_the_previous_trading_day(self):
        got = self.resolved()
        self.assertEqual(
            (got["current"], got["prior"], got["previous"]), (self.r3, self.r2, self.r1)
        )

    def test_as_of_replays_history(self):
        got = self.resolved(as_of="2026-10-13T14:00:00Z")
        self.assertEqual(
            (got["current"], got["prior"], got["previous"]), (self.r2, self.r1, self.r1)
        )
        first = snapshots.resolve(
            self.fx.db, self.fx.lo, "prior", as_of="2026-10-12T23:00:00Z"
        )
        self.assertEqual((first["status"], first["snapshot"]), ("no_data", None))
        self.assertEqual(
            first["reason"], "no completed snapshot before the current one"
        )
        # Configurable targets: a trading date, or a capture time (failed runs never qualify).
        self.assertEqual(
            snapshots.resolve(self.fx.db, self.fx.lo, "2026-10-12")["snapshot"][
                "run_id"
            ],
            self.r1,
        )
        self.assertEqual(
            snapshots.resolve(self.fx.db, self.fx.lo, "2026-10-13T15:30:00Z")[
                "snapshot"
            ]["run_id"],
            self.r2,
        )

    def test_changes_compare_the_same_contract(self):
        chain = {
            (r["strike"], r["right"]): r for r in self.a.chain(self.ref)["contracts"]
        }
        row = chain[(95.0, "C")]
        self.assertEqual(
            (row["oi_change_previous"], row["oi_change_prior"]), (20.0, None)
        )
        self.assertEqual(row["oi_change_flag_prior"], "no_earlier_oi_session")
        self.assertAlmostEqual(row["iv_change_vol_points_prior"], 3.0)
        self.assertAlmostEqual(row["iv_change_vol_points_previous"], 5.0)
        strikes = {r["strike"]: r for r in self.a.strikes(self.ref)["strikes"]}
        self.assertEqual(strikes[95.0]["oi_change_previous"], 40.0)  # call + put
        self.assertEqual(strikes[95.0]["open_interest_prior"], 240.0)

    def test_comparison_against_a_target_reports_the_snapshot_used(self):
        out = self.a.overview(self.ref, compare="prior")
        self.assertEqual(out["snapshots"]["comparison"]["snapshot"]["run_id"], self.r2)
        self.assertEqual(
            out["snapshots"]["comparison"]["snapshot"]["captured_at"],
            "2026-10-13T12:30:00.000Z",
        )


class ChainChangeTests(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def test_new_strike_has_no_change_instead_of_a_fake_one(self):
        base = {k: v for k, v in full_chain(oi=100.0).items() if k[0] != 100.0}
        self.fx.run("2026-10-12", rows=base)
        self.fx.run("2026-10-13", rows=full_chain(oi=100.0))
        a = self.fx.analytics()
        ref = a.expiry(FUT, "20261117", "LO")
        strikes = {r["strike"]: r for r in a.strikes(ref)["strikes"]}
        self.assertIsNone(strikes[100.0]["oi_change_previous"])
        self.assertEqual(strikes[100.0]["oi_change_flag_previous"], "no_base")
        self.assertEqual(strikes[95.0]["oi_change_previous"], 0.0)
        movers = a.movers(ref, "oi_increase")["rows"]
        self.assertFalse(
            [m for m in movers if m["strike"] == 100.0]
        )  # never ranked as a +100 addition

    def test_disappearing_expiry_keeps_its_last_snapshot_and_is_not_current_elsewhere(
        self,
    ):
        both = dict(full_chain())
        both.update(
            {
                ((self.fx.weekly, k), r): obs(50.0, 5.0, 0.5, 0.02)
                for k in (90.0, 95.0, 100.0)
                for r in "CP"
            }
        )
        r1 = self.fx.run("2026-10-12", rows=both)
        r2 = self.fx.run(
            "2026-10-13", rows=full_chain()
        )  # the weekly expired: no rows any more
        snapshots.refresh_catalog(self.fx.db)
        weekly = snapshots.resolve_presets(self.fx.db, self.fx.weekly)
        self.assertEqual(weekly["current"]["snapshot"]["run_id"], r1)
        self.assertEqual(weekly["prior"]["status"], "no_data")
        lo = snapshots.resolve_presets(self.fx.db, self.fx.lo)
        self.assertEqual(
            (lo["current"]["snapshot"]["run_id"], lo["prior"]["snapshot"]["run_id"]),
            (r2, r1),
        )

    def test_oi_null_and_zero(self):
        self.assertEqual(
            f.oi_change(50.0, 0.0), dict(change=50.0, pct=None, flag="from_zero")
        )
        self.assertEqual(
            f.oi_change(0.0, 0.0), dict(change=0.0, pct=None, flag="zero_to_zero")
        )
        self.assertEqual(f.oi_change(None, 10.0)["flag"], "no_current")
        self.assertEqual(
            f.oi_change(10.0, None), dict(change=None, pct=None, flag="no_base")
        )
        rows = {
            (90.0, "C"): obs(oi=0.0),
            (95.0, "C"): obs(oi=None, volume=3.0),
            (100.0, "C"): obs(oi=10.0),
        }
        self.fx.run("2026-10-12", rows=rows)
        self.fx.run(
            "2026-10-13",
            rows={
                (90.0, "C"): obs(oi=25.0),
                (95.0, "C"): obs(oi=40.0),
                (100.0, "C"): obs(oi=None, volume=1.0),
            },
        )
        a = self.fx.analytics()
        chain = {
            r["strike"]: r
            for r in a.chain(a.expiry(FUT, "20261117", "LO"))["contracts"]
        }
        self.assertEqual(
            (chain[90.0]["oi_change_previous"], chain[90.0]["oi_change_flag_previous"]),
            (25.0, "from_zero"),
        )
        self.assertEqual(
            (chain[95.0]["oi_change_previous"], chain[95.0]["oi_change_flag_previous"]),
            (None, "no_base"),
        )
        self.assertEqual(
            (
                chain[100.0]["oi_change_previous"],
                chain[100.0]["oi_change_flag_previous"],
            ),
            (None, "no_current"),
        )


# Multipliers ---------------------------------------------------------------------------------
class MultiplierTests(unittest.TestCase):
    def test_gex_scales_with_the_contract_multiplier(self):
        cl = f.gross_gamma_exposure(0.05, 100.0, 1000.0, 90.0)
        mcl = f.gross_gamma_exposure(0.05, 100.0, 100.0, 90.0)
        self.assertAlmostEqual(cl, 0.05 * 100 * 1000 * 90**2 * 0.01)
        self.assertAlmostEqual(cl, 10 * mcl)

    def test_query_uses_each_contracts_own_multiplier(self):
        fx = Fixture()
        fx.db.execute(
            "UPDATE option_contracts SET multiplier = 100 WHERE id = ?",
            (fx.contracts[(fx.lo, 95.0, "C")],),
        )
        run = fx.run(
            "2026-10-13",
            rows={
                (95.0, "C"): obs(100.0, gamma=0.05),
                (95.0, "P"): obs(100.0, gamma=0.05),
            },
        )
        row = queries.strike_rows(fx.db, [(fx.lo, run)])[0]
        self.assertAlmostEqual(
            row["put_gross_gamma_exposure"], 10 * row["call_gross_gamma_exposure"]
        )

    def test_portfolio_cl_and_mcl_net_out(self):
        long_mcl = portfolio.exposure(10, 100.0, 1.0, 0.0, 0.0, 0.0)
        short_cl = portfolio.exposure(-1, 1000.0, 1.0, 0.0, 0.0, 0.0)
        self.assertAlmostEqual(long_mcl["cl_delta"] + short_cl["cl_delta"], 0.0)
        self.assertEqual(
            (long_mcl["raw_delta"], short_cl["raw_delta"]), (10.0, -1.0)
        )  # own-contract units
        option = portfolio.exposure(
            -3, 100.0, 0.4, 0.05, -0.02, 0.1
        )  # 3 short MCL options
        self.assertAlmostEqual(option["barrel_delta"], -120.0)
        self.assertAlmostEqual(option["cl_gamma"], -0.015)
        self.assertAlmostEqual(option["theta_usd"], 6.0)
        self.assertAlmostEqual(option["vega_usd"], -30.0)


# Pipeline ------------------------------------------------------------------------------------
INTRADAY = datetime(
    2026, 10, 12, 16, 0, tzinfo=timezone.utc
)  # 12:00 New York, intraday window
SATURDAY = datetime(2026, 10, 17, 16, 0, tzinfo=timezone.utc)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = OptionsStore(":memory:")
        self.config = config()
        self.sleeps = []

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def run_job(self, factory, now=INTRADAY, if_due=True):
        return pipeline.run_pipeline(
            lambda **kw: factory(),
            self.store,
            self.config,
            "CL",
            root=self.root,
            if_due=if_due,
            now=now,
            sleep=self.sleeps.append,
            rate_refresh=lambda name: None,
        )

    def never(self):
        raise AssertionError("IBKR must not be contacted")

    def state(self):
        return json.loads((self.root / "state/options_pipeline_CL.json").read_text())

    def test_windows(self):
        settings = pipeline.schedule_settings(self.config)
        self.assertEqual(pipeline.current_window(settings, INTRADAY)[0], "intraday")
        morning = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)  # 08:00 EDT
        self.assertEqual(pipeline.current_window(settings, morning)[0], "morning")
        settle = datetime(2026, 10, 12, 19, 0, tzinfo=timezone.utc)  # 15:00 EDT
        self.assertEqual(
            pipeline.current_window(settings, settle)[0], "post_settlement"
        )
        self.assertIsNone(
            pipeline.current_window(
                settings, datetime(2026, 10, 12, 18, 0, tzinfo=timezone.utc)
            )
        )
        self.assertIsNone(pipeline.current_window(settings, SATURDAY))
        winter = datetime(
            2026, 12, 14, 13, 0, tzinfo=timezone.utc
        )  # 08:00 EST: windows follow exchange time
        self.assertEqual(pipeline.current_window(settings, winter)[0], "morning")
        self.assertIsNone(
            pipeline.current_window(
                settings, datetime(2026, 10, 12, 12, 30, tzinfo=timezone.utc)
            )
        )  # 08:30: closed before the open

    def test_last_completed_window(self):
        settings = pipeline.schedule_settings(self.config)
        sat = pipeline.last_completed_window(settings, SATURDAY)
        self.assertEqual(
            (sat["name"], sat["start"]), ("post_settlement", "2026-10-16T18:45:00.000Z")
        )  # Friday
        monday_early = datetime(2026, 10, 19, 10, 0, tzinfo=timezone.utc)  # 06:00 EDT
        self.assertEqual(
            pipeline.last_completed_window(settings, monday_early)["start"],
            "2026-10-16T18:45:00.000Z",
        )
        during = datetime(
            2026, 10, 12, 16, 30, tzinfo=timezone.utc
        )  # intraday window still open
        self.assertEqual(
            pipeline.last_completed_window(settings, during)["name"], "morning"
        )

    def test_not_due_never_connects(self):
        out = self.run_job(self.never, now=SATURDAY)
        self.assertEqual(
            (out["status"], out["reason"]),
            ("not_due", "outside the configured schedule windows"),
        )

    def test_full_sequence_then_window_is_done(self):
        out = self.run_job(FakeGateway)
        run_id = out["run_id"]
        self.assertIn(out["status"], ("ok", "partial"))
        self.assertEqual(out["window"], "intraday")
        stages = out["stages"]
        self.assertEqual(stages["collection"]["status"], "ok")
        self.assertTrue(stages["collection"]["validation"]["passed"])
        self.assertEqual(stages["gamma"]["status"], "ok")
        self.assertTrue(stages["gamma"]["full_chain"])
        self.assertIn("status", stages["volatility"])
        db = OneShot(self.store)
        modules = {
            r[0]
            for r in db.execute(
                "SELECT module FROM analytics_runs WHERE snapshot_run_id = ?", (run_id,)
            )
        }
        self.assertEqual(
            modules, {"gamma", "gamma_profile", "gamma_trace", "volatility"}
        )  # all computed from this one snapshot
        self.assertEqual(
            stages["gamma"]["snapshot_heatmap_analytics_run_id"],
            db.execute(
                "SELECT id FROM analytics_runs WHERE module = 'gamma_trace' AND snapshot_run_id = ?",
                (run_id,),
            ).fetchone()[0],
        )
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM option_snapshot_runs").fetchone()[0], 1
        )
        self.assertEqual(self.state()["last_success"]["run_id"], run_id)
        again = self.run_job(self.never)
        self.assertEqual(again["status"], "not_due")
        self.assertIn(f"snapshot run {run_id}", again["reason"])

    def test_gateway_unavailable_retries_then_fails_cleanly(self):
        (self.root / "state").mkdir()
        (self.root / "state/options_pipeline_CL.json").write_text(
            json.dumps(dict(last_success=dict(run_id=7)))
        )
        out = self.run_job(ClosedGateway)
        self.assertEqual(out["status"], "failed")
        self.assertIn("Cannot connect", out["error"])
        self.assertEqual(
            len(out["stages"]["collection"]["attempts"]), 3
        )  # collect_retries = 2
        self.assertEqual(self.sleeps, [60.0, 60.0])
        self.assertEqual(out["stages"]["gamma"]["status"], "skipped")
        self.assertEqual(out["stages"]["volatility"]["status"], "skipped")
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM option_snapshot_runs")
            .fetchone()[0],
            0,
        )
        state = self.state()
        self.assertEqual(state["last_attempt"]["status"], "failed")
        self.assertEqual(state["last_success"], dict(run_id=7))  # earlier success kept
        # A failed window stays due: the next call collects again.
        self.assertEqual(
            self.run_job(FakeGateway)["stages"]["collection"]["status"], "ok"
        )

    def test_connected_without_market_data_is_not_retried(self):
        out = self.run_job(lambda: FakeGateway(raws={c.con_id: {} for c in OPTIONS}))
        self.assertEqual(out["status"], "failed")
        self.assertEqual(len(out["stages"]["collection"]["attempts"]), 1)
        self.assertEqual(self.sleeps, [])
        self.assertFalse(
            pipeline.retryable(dict(status="failed", error="PaperAccountError: paper"))
        )
        self.assertTrue(
            pipeline.retryable(
                dict(
                    status="failed",
                    error="interrupted: lost (24 of 24 contracts never collected)",
                )
            )
        )

    def test_interrupted_collection_is_not_retried_and_feeds_nothing(self):
        out = self.run_job(lambda: DeadGateway(drop_at=3))
        self.assertEqual(out["status"], "failed")
        self.assertEqual(
            len(out["stages"]["collection"]["attempts"]), 1
        )  # it collected data: no blind re-run
        self.assertEqual(out["stages"]["gamma"]["status"], "skipped")
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM analytics_runs")
            .fetchone()[0],
            0,
        )
        snapshots.refresh_catalog(OneShot(self.store))
        self.assertEqual(
            OneShot(self.store)
            .execute("SELECT COUNT(*) FROM option_expiry_snapshots WHERE usable = 1")
            .fetchone()[0],
            0,
        )

    def test_cli_snapshot_job(self):
        import io
        from contextlib import redirect_stdout
        import scripts.sync_options as sync_options

        self.config["pipeline"]["collect_retries"] = (
            0  # the CLI path sleeps for real between retries
        )
        (self.root / "config").mkdir()
        (self.root / "config/options.json").write_text(json.dumps(self.config))
        with redirect_stdout(io.StringIO()) as out:
            code = sync_options.main(
                ["--job", "snapshot", "--db", str(self.root / "o.sqlite3")],
                root=self.root,
                gateway_factory=lambda settings: ClosedGateway(),
            )
        self.assertEqual(code, 1)
        self.assertIn("collection  failed", out.getvalue())
        with redirect_stdout(io.StringIO()):
            with self.assertRaises(SystemExit):
                sync_options.main(["--job", "chain", "--if-due"], root=self.root)


if __name__ == "__main__":
    unittest.main()
