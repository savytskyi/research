"""Market-change and anomaly engine: statistics, change detection, scoring, consensus, disagreements, API (offline)."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
import json
import math
from pathlib import Path
import random
import shutil
import tempfile
import unittest

import numpy as np
import pandas as pd
import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import perf_counter

import backend.storage as storage

from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.energy.units import convert
from backend.markets.pricing.build import calculate
from backend.analytics.market_signals import api, classify, config as signal_config
from backend.analytics.market_signals.engine import Engine, rank
from backend.analytics.market_signals.inputs import Catalog, classify_chain
from backend.analytics.market_signals.stats import (
    Point,
    SeriesStats,
    _sliding,
    z_score_to_rarity,
)
from backend.analytics.market_signals.store import SignalStore

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
WEEKLY = dict(
    years=5, min_coverage=0.8, previous_tolerance_days=0, lookup_tolerance_days=0
)
MONTHLY = dict(
    years=10, min_coverage=0.8, previous_tolerance_days=0, lookup_tolerance_days=0
)


def fridays(start, end):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=7)


def months(start_year, end):
    y, m = start_year, 1
    while date(y, m, 1) <= end:
        yield date(y, m, 1)
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def inventory_values(weeks, seed=7):
    """Seasonal weekly stocks: annual cycle plus deterministic noise (kb)."""
    rng = random.Random(seed)
    return {
        w.isoformat(): 430000
        + 15000 * math.sin(2 * math.pi * w.timetuple().tm_yday / 365.25)
        + rng.gauss(0, 1500)
        for w in weeks
    }


class Repo:
    """A temporary repository root with an energy catalog built through Store.ingest (real revision chains)."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        for name in ("market_signals.json", "events.json"):
            shutil.copy(ROOT / "config" / name, self.root / "config" / name)
        self.store = Store(self.root)
        self.snapshots = 0

    def close(self):
        self.store.close()
        shutil.rmtree(self.root)

    def ingest(self, source, dataset, series, values):
        """values: {period: value}; one complete snapshot of one series."""
        self.snapshots += 1
        path = self.root / f"data/clean/{dataset}-{self.snapshots}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, sort_keys=True))

        def loader(content):
            rows = json.loads(content)
            observations = []
            for period, value in sorted(rows.items()):
                c = convert(value, series.unit, series.unit)
                observations.append(
                    Observation(
                        period=period,
                        value=c.value,
                        original_value=value,
                        original_unit=series.unit,
                        conversion={},
                    )
                )
            yield series, observations

        assert self.store.ingest(source, dataset, loader, path), self.store.db.execute(
            "SELECT detail FROM sync_runs ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]

    def engine(self, mode="incremental", now=NOW, **options):
        cfg = signal_config.load(self.root)
        store = SignalStore(self.root)
        try:
            return Engine(self.root, cfg, store, now=now).run(mode, **options)
        finally:
            store.close()

    def derived_rows(self):
        with self.signals().db as db:
            return {
                table: [tuple(row) for row in db.execute(sql)]
                for table, sql in {
                    "history": "SELECT * FROM signal_history ORDER BY series_key, period",
                    "signals": "SELECT id, is_latest, record FROM signals ORDER BY id",
                    "disagreements": "SELECT id, record FROM disagreements ORDER BY id",
                    "revision_scores": """SELECT revision_id, revision_sigma, material FROM observation_changes
                        WHERE origin='catalog' AND kind='revision' ORDER BY revision_id""",
                }.items()
            }

    def assert_full_equivalence(self, test):
        incremental = self.derived_rows()
        self.engine("full")
        test.assertEqual(incremental, self.derived_rows())

    def signals(self):
        return SignalStore(self.root)

    def events_db(self, expected=None, period=None):
        """Recorded consensus: event rows in the root's fundamentals.duckdb (fixture rows via SQL)."""
        with storage.for_root(self.root).write("fundamentals") as db:
            if period:
                db.execute(
                    """INSERT INTO events (id, event_type, title, reference_period, schedule_basis, source, status,
                    created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                    [
                        f"eia_wpsr:{period}",
                        "eia_wpsr",
                        "WPSR",
                        period,
                        "rule",
                        "EIA",
                        "released",
                        NOW.isoformat(),
                        NOW.isoformat(),
                    ],
                )
                db.execute(
                    """INSERT INTO event_metrics (event_id, metric, label, units, basis, expected, expected_source,
                    expected_quality) VALUES (?,?,?,?,?,?,?,?)""",
                    [
                        f"eia_wpsr:{period}",
                        "crude_inventories",
                        "Crude",
                        "million barrels",
                        "change",
                        expected,
                        "Test poll" if expected is not None else None,
                        "pre_release" if expected is not None else None,
                    ],
                )


CRUDE = Series(
    source="EIA",
    source_series_id="WCESTUS1",
    country="US",
    commodity="oil",
    product="crude",
    metric="stocks",
    frequency="weekly",
    unit="kb",
    title="U.S. crude stocks ex-SPR",
    scope="commercial_excluding_spr",
    stale_after_days=21,
)
SPR = Series(
    source="EIA",
    source_series_id="WCSSTUS1",
    country="US",
    commodity="oil",
    product="crude",
    metric="stocks",
    frequency="weekly",
    unit="kb",
    title="U.S. SPR",
    scope="strategic",
    stale_after_days=21,
)


def chain_row(id_, period, value, supersedes=None, run=1, deleted=0):
    return dict(
        id=id_,
        period=period,
        value=value,
        supersedes=supersedes,
        is_deleted=deleted,
        run_id=run,
        recorded_at=f"2026-10-{run:02d}T00:00:00+00:00",
    )


class SlidingWindowTests(unittest.TestCase):
    def test_matches_brute_force_numpy(self):
        rng = np.random.default_rng(3)
        values = rng.normal(0, 10, 400)
        values[[5, 50, 51, 300]] = np.nan
        starts = [max(0, i - 60) for i in range(len(values))]
        out = _sliding(values, starts, absolute=True)
        for i in (70, 150, 299, 399):
            ref = values[starts[i] : i]
            ref = ref[~np.isnan(ref)]
            self.assertEqual(out["count"][i], len(ref))
            self.assertAlmostEqual(out["mean"][i], ref.mean(), places=9)
            self.assertAlmostEqual(out["sd"][i], ref.std(ddof=1), places=9)
            self.assertAlmostEqual(out["median"][i], np.median(ref), places=12)
            self.assertAlmostEqual(
                out["q75"][i] - out["q25"][i],
                np.subtract(*np.percentile(ref, [75, 25])),
                places=12,
            )
            x = values[i]
            self.assertAlmostEqual(
                out["pct"][i],
                100 * ((ref < x).sum() + 0.5 * (ref == x).sum()) / len(ref),
            )
            self.assertAlmostEqual(
                out["abs_pct"][i],
                100
                * ((np.abs(ref) < abs(x)).sum() + 0.5 * (np.abs(ref) == abs(x)).sum())
                / len(ref),
            )

    def test_a_constant_window_has_no_deviation(self):
        noise = np.random.default_rng(4).normal(0, 10, 50)
        values = np.append(noise, np.full(40, 0.1))
        out = _sliding(values, [max(0, i - 20) for i in range(len(values))])
        self.assertEqual(out["sd"][89], 0.0)


class StatsTests(unittest.TestCase):
    def weekly(self, values):
        return SeriesStats(
            [Point(k, v) for k, v in sorted(values.items())], "weekly", WEEKLY
        )

    def test_previous_requires_exact_prior_period(self):
        st = self.weekly(
            {
                "2026-01-02": 1.0,
                "2026-01-09": None,
                "2026-01-16": 3.0,
                "2026-01-30": 4.0,
            }
        )
        self.assertEqual(
            st.prev[st.index["2026-01-16"]],
            (None, "previous period 2026-01-09 has no reported value"),
        )
        self.assertIn("absent", st.prev[st.index["2026-01-30"]][1])
        self.assertTrue(math.isnan(st.changes[st.index["2026-01-30"]]))

    def test_no_look_ahead(self):
        weeks = list(fridays(date(2015, 1, 2), date(2026, 10, 16)))
        values = inventory_values(weeks)
        target = weeks[-10].isoformat()
        before = self.weekly(values)
        later = dict(values, **{w.isoformat(): 0.0 for w in weeks[-9:]})
        after = self.weekly(later)
        i = before.index[target]
        for name in (
            "level_distribution",
            "change_distribution",
            "seasonal_change",
            "seasonal_level",
        ):
            self.assertEqual(getattr(before, name)(i), getattr(after, name)(i), name)

    def test_insufficient_history_is_explicit(self):
        weeks = list(fridays(date(2025, 1, 3), date(2026, 10, 16)))
        st = self.weekly(inventory_values(weeks))
        i = len(weeks) - 1
        self.assertFalse(st.level_distribution(i)["available"])
        self.assertIn("5-year window", st.level_distribution(i)["reason"])
        self.assertFalse(st.seasonal_level(i)["available"])
        self.assertEqual(st.seasonal_level(i)["years_found"], 1)

    def test_seasonal_change_uses_same_week_of_prior_years(self):
        weeks = list(fridays(date(2015, 1, 2), date(2026, 10, 16)))
        values = inventory_values(weeks)
        st = self.weekly(values)
        i = len(weeks) - 1
        result = st.seasonal_change(i)
        anchors = [
            date.fromisoformat(d)
            for d in (
                "2025-10-17",
                "2024-10-18",
                "2023-10-13",
                "2022-10-14",
                "2021-10-15",
            )
        ]
        exact = [
            values[d.isoformat()] - values[(d - timedelta(days=7)).isoformat()]
            for d in anchors
        ]
        self.assertAlmostEqual(result["norm_change"], sum(exact) / 5)
        self.assertEqual(result["sample_n"], 25)
        self.assertIsNotNone(result["z"])

    def test_contract_roll_breaks_comparability(self):
        points = [
            Point(d, v)
            for d, v in (("2026-10-01", 1.0), ("2026-10-02", 1.2), ("2026-10-05", 0.4))
        ]
        window = dict(
            years=5,
            min_coverage=0.8,
            previous_tolerance_days=5,
            lookup_tolerance_days=4,
        )
        st = SeriesStats(points, "daily", window, breaks=frozenset({"2026-10-05"}))
        self.assertEqual(st.prev[1][0], 0)
        self.assertIsNone(st.prev[2][0])
        self.assertIn("roll", st.prev[2][1])

    def test_rarity_mapping(self):
        self.assertAlmostEqual(z_score_to_rarity(1.96), 95.0, places=1)
        self.assertIsNone(z_score_to_rarity(None))


class ChainTests(unittest.TestCase):
    def test_classification(self):
        rows = [
            chain_row(1, "2026-01-02", 10),
            chain_row(2, "2026-01-09", 11),
            chain_row(3, "2026-01-16", 12, run=2),
            chain_row(4, "2026-01-09", 11.5, supersedes=2, run=2),
            chain_row(5, "2025-12-26", 9, run=2),
            chain_row(6, "2026-01-02", 10, supersedes=1, run=3),
            chain_row(7, "2026-01-16", None, supersedes=3, run=4, deleted=1),
            chain_row(8, "2026-01-16", 12, supersedes=7, run=5),
        ]
        kinds = [k for k, _, _ in classify_chain(rows)]
        self.assertEqual(
            kinds,
            [
                "initial_load",
                "initial_load",
                "new_period",
                "revision",
                "backfill",
                "metadata_revision",
                "withdrawal",
                "restoration",
            ],
        )


class DirectionTests(unittest.TestCase):
    cfg = signal_config.load(ROOT)

    def record(self, **overrides):
        base = dict(
            previous=dict(available=True, change=-5000.0),
            seasonal_change=dict(available=False),
            change_distribution=dict(available=True, robust_z=2.5),
            level_distribution=dict(available=False),
            seasonal_level=dict(available=False),
        )
        base.update(overrides)
        return base

    def direction(self, profile, record, product="crude"):
        meta = dict(unit="kb", product=product)
        return classify.direction(
            record, self.cfg.profiles[profile], meta, "crude_oil", self.cfg.scoring
        )

    def test_inventory_needs_seasonal_comparison(self):
        self.assertEqual(
            self.direction("inventory", self.record())["direction"], "unknown"
        )
        bullish = self.record(
            seasonal_change=dict(available=True, z=-2.0, deviation=-4000.0)
        )
        self.assertEqual(self.direction("inventory", bullish)["direction"], "bullish")
        neutral = self.record(
            seasonal_change=dict(available=True, z=0.2, deviation=-300.0)
        )
        self.assertEqual(self.direction("inventory", neutral)["direction"], "neutral")

    def test_inventory_draw_with_high_level_is_mixed(self):
        record = self.record(
            seasonal_change=dict(available=True, z=-2.0, deviation=-4000.0),
            level_distribution=dict(available=True, percentile=92.0),
            seasonal_level=dict(available=True, deviation=20000.0),
        )
        self.assertEqual(self.direction("inventory", record)["direction"], "mixed")

    def test_ambiguous_metrics_are_unknown(self):
        for profile in (
            "inventory_policy",
            "trade_flow",
            "positioning",
            "price",
            "location_spread",
        ):
            self.assertEqual(
                self.direction(profile, self.record())["direction"], "unknown", profile
            )

    def test_supply_and_curve(self):
        up = self.record(previous=dict(available=True, change=300.0))
        self.assertEqual(self.direction("production", up)["direction"], "bearish")
        small = self.record(
            previous=dict(available=True, change=10.0),
            change_distribution=dict(available=True, robust_z=0.4),
        )
        self.assertEqual(self.direction("production", small)["direction"], "neutral")
        no_history = self.record(change_distribution=dict(available=False))
        self.assertEqual(
            self.direction("production", no_history)["direction"], "unknown"
        )
        widen = self.record(previous=dict(available=True, change=0.6))
        result = self.direction("futures_spread", widen)
        self.assertEqual(
            (result["direction"], result["basis"]), ("bullish", "market_implied")
        )
        self.assertEqual(
            self.direction("rig_count", up, product="natural_gas")["direction"],
            "unknown",
        )

    def test_stale_never_ranks_above_low(self):
        self.assertEqual(classify.tier(90, "stale", self.cfg.scoring), "low")
        self.assertEqual(classify.tier(90, "fresh", self.cfg.scoring), "high")
        self.assertEqual(
            classify.tier(None, "fresh", self.cfg.scoring), "insufficient_data"
        )


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.weeks = list(fridays(date(2015, 1, 2), date(2026, 10, 9)))
        self.values = inventory_values(self.weeks)
        self.repo.ingest("EIA", "us_commercial_crude_stocks_weekly", CRUDE, self.values)
        self.repo.ingest(
            "EIA",
            "us_spr_crude_stocks_weekly",
            SPR,
            {k: 400000 - i for i, k in enumerate(sorted(self.values))},
        )

    def tearDown(self):
        self.repo.close()

    def latest(self, key):
        store = self.repo.signals()
        try:
            row = store.db.execute(
                "SELECT record FROM signals WHERE series_key=? AND is_latest=1", (key,)
            ).fetchone()
            return json.loads(row[0])
        finally:
            store.close()

    def next_release(self, draw=-9000.0, revise=None):
        latest = self.weeks[-1].isoformat()
        week = (self.weeks[-1] + timedelta(days=7)).isoformat()
        values = dict(self.values, **{week: self.values[latest] + draw})
        if revise is not None:
            values[latest] = self.values[latest] + revise
        self.repo.ingest("EIA", "us_commercial_crude_stocks_weekly", CRUDE, values)
        return week, latest

    def test_first_run_is_a_full_baseline(self):
        summary = self.repo.engine()
        self.assertEqual(
            (summary["mode"], summary["full_reason"]),
            ("full", "no previous successful run"),
        )
        record = self.latest("catalog:" + CRUDE.id)
        self.assertEqual(record["development"]["status"], "baseline_import")
        self.assertFalse(record["development"]["fresh_development"])
        for name in (
            "previous",
            "yoy",
            "seasonal_level",
            "seasonal_change",
            "level_distribution",
            "change_distribution",
        ):
            self.assertTrue(record[name]["available"], name)
        kinds = [b["kind"] for b in record["baselines"]]
        self.assertEqual(kinds, ["previous_period", "seasonal", "modeled", "consensus"])
        consensus = record["baselines"][-1]
        self.assertFalse(consensus["available"])  # no events database: never invented
        self.assertEqual(record["primary_baseline"]["kind"], "modeled")
        self.assertTrue(record["evidence"][0]["revision_id"])
        self.assertEqual(record["source_refs"]["catalog_series_id"], CRUDE.id)
        self.assertIn("seasonal_change", record["formulas"])
        spr = self.latest("catalog:" + SPR.id)
        self.assertEqual(spr["direction"]["direction"], "unknown")

    def test_weekly_refresh_recomputes_without_faking_a_release_or_full_reset(self):
        with self.assertRaisesRegex(
            ValueError, "compatible successful incremental baseline"
        ):
            self.repo.engine(refresh_weekly=True)
        self.repo.engine()
        old = self.latest("catalog:" + CRUDE.id)
        summary = self.repo.engine(refresh_weekly=True)
        self.assertEqual(summary["mode"], "incremental")
        self.assertTrue(summary["refreshed_weekly"])
        self.assertEqual(summary["series_evaluated"], 2)
        self.assertEqual(summary["changes_detected"], 0)
        new = self.latest("catalog:" + CRUDE.id)
        self.assertEqual(old["development"], new["development"])
        self.assertEqual(old["seasonal_level"], new["seasonal_level"])

    def test_incremental_release_and_revision(self):
        self.repo.engine()
        week, prior = self.next_release(draw=-9000.0, revise=+800.0)
        summary = self.repo.engine()
        self.assertEqual(summary["mode"], "incremental")
        self.assertEqual(summary["series_evaluated"], 1)
        self.assertEqual(summary["changes_detected"], 2)
        record = self.latest("catalog:" + CRUDE.id)
        self.assertEqual(record["period"], week)
        development = record["development"]
        self.assertEqual(development["status"], "new_release")
        self.assertTrue(development["fresh_development"])
        same = development["previous_revised_in_same_release"]
        self.assertAlmostEqual(same["revised_value"] - same["first_seen_value"], 800.0)
        # The change compares two values of one vintage: the revised prior week.
        self.assertAlmostEqual(record["previous"]["change"], -9000.0 - 800.0)
        self.assertEqual(record["direction"]["direction"], "bullish")
        store = self.repo.signals()
        try:
            changes = {
                r["kind"]: dict(r)
                for r in store.db.execute("SELECT * FROM observation_changes")
            }
            self.assertEqual(set(changes), {"new_period", "revision"})
            self.assertEqual(changes["revision"]["period"], prior)
            self.assertAlmostEqual(changes["revision"]["revision_abs"], 800.0)
            prior_status = json.loads(
                store.db.execute(
                    "SELECT record FROM signals WHERE series_key=? AND period=?",
                    ("catalog:" + CRUDE.id, prior),
                ).fetchone()[0]
            )
            self.assertEqual(prior_status["development"]["status"], "revised")
        finally:
            store.close()

    def test_full_recomputation_keeps_changes_of_recovered_catalog_history(self):
        # Changes recovered with an earlier catalog's history (negative revision ids, maintenance/history_recovery)
        # cannot be rebuilt from this catalog: a full run must keep them and must not classify that history again.
        self.repo.engine()
        store = self.repo.signals()
        try:
            store.add_changes(
                [
                    dict(
                        run_id=-1,
                        origin="catalog",
                        series_key="catalog:recovered",
                        period="2026-10-01",
                        kind="revision",
                        value=1.0,
                        previous_value=2.0,
                        revision_abs=-1.0,
                        revision_pct=-50.0,
                        revision_sigma=None,
                        material=0,
                        revision_id=-99_000_001,
                        superseded_revision_id=-99_000_000,
                        catalog_run_id=-990_000,
                        detected_at="2026-10-02T00:00:00+00:00",
                    )
                ]
            )
            before = store.db.execute(
                "SELECT count(*) FROM observation_changes WHERE origin='catalog' AND revision_id > 0"
            ).fetchone()[0]
        finally:
            store.close()
        self.repo.engine("full")
        store = self.repo.signals()
        try:
            self.assertEqual(
                1,
                store.db.execute(
                    "SELECT count(*) FROM observation_changes WHERE revision_id < 0"
                ).fetchone()[0],
            )
            self.assertEqual(
                before,
                store.db.execute(
                    "SELECT count(*) FROM observation_changes WHERE origin='catalog' AND revision_id > 0"
                ).fetchone()[0],
            )
        finally:
            store.close()

    def test_incremental_equals_full_recomputation(self):
        self.repo.engine()
        self.next_release(draw=-2000.0, revise=+300.0)
        self.repo.engine()
        self.repo.assert_full_equivalence(self)

    def test_consensus_arrival_edits_and_clear_without_observation_revisions(self):
        current = self.weeks[-1].isoformat()
        historical = self.weeks[-3].isoformat()
        key = "catalog:" + CRUDE.id
        self.repo.engine()
        old_hash = self.latest(key)["input_hash"]
        self.repo.events_db(expected=-3.0, period=current)
        for expected, source in [
            (-3.0, "Test poll"),
            (-3.0, "Corrected attribution"),
            (-1.5, "Revision"),
            (None, None),
        ]:
            with storage.for_root(self.repo.root).write("fundamentals") as db:
                db.execute(
                    "UPDATE event_metrics SET expected=?, expected_source=? WHERE event_id=?",
                    (expected, source, f"eia_wpsr:{current}"),
                )
            if expected == -1.5:
                self.repo.events_db(expected=1.5, period=historical)
            summary = self.repo.engine()
            self.assertEqual(
                summary["catalog_watermark"], summary["previous_watermark"]
            )
            self.assertEqual(
                (summary["series_evaluated"], summary["changes_detected"]), (1, 0)
            )
            record = self.latest(key)
            baseline = next(b for b in record["baselines"] if b["kind"] == "consensus")
            self.assertEqual(baseline["available"], expected is not None)
            self.assertEqual(baseline.get("expected"), expected)
            self.assertEqual(baseline.get("source"), source)
            self.assertNotEqual(record["input_hash"], old_hash)
            old_hash = record["input_hash"]
            self.assertEqual(self.repo.engine()["series_evaluated"], 0)
            self.repo.assert_full_equivalence(self)

    def test_late_revision_updates_earlier_retained_reliability(self):
        self.repo.engine()
        values = dict(self.values)
        values[self.weeks[-1].isoformat()] = -100000.0
        self.repo.ingest("EIA", "us_commercial_crude_stocks_weekly", CRUDE, values)
        self.assertEqual(self.repo.engine()["series_evaluated"], 1)
        self.repo.assert_full_equivalence(self)

    def test_historical_restoration_updates_prior_revision_score_and_statistics(self):
        dataset = "us_commercial_crude_stocks_weekly"
        key = "catalog:" + CRUDE.id
        # The delayed week falls in the latest revision's trailing window.
        gap = self.weeks[-9].isoformat()
        latest = self.weeks[-1].isoformat()
        values = {p: v for p, v in self.values.items() if p != gap}
        self.repo.ingest("EIA", dataset, CRUDE, values)
        self.repo.engine()
        values[latest] += 5000.0
        self.repo.ingest("EIA", dataset, CRUDE, values)
        self.repo.engine()
        previous = self.repo.derived_rows()
        values[gap] = self.values[gap] + 10000.0
        self.repo.ingest("EIA", dataset, CRUDE, values)
        summary = self.repo.engine()
        self.assertEqual(
            (summary["series_evaluated"], summary["changes_detected"]), (1, 1)
        )
        current = self.repo.derived_rows()
        self.assertNotEqual(current["revision_scores"], previous["revision_scores"])
        self.assertEqual(
            [row for row in previous["history"] if row[0] == key and row[1] < gap],
            [row for row in current["history"] if row[0] == key and row[1] < gap],
        )
        self.assertIn(gap, {row[1] for row in current["history"] if row[0] == key})
        self.repo.assert_full_equivalence(self)

    def test_first_seen_historical_observation_recomputes_dependent_periods(self):
        keys = sorted(self.values)
        gap = "2014-12-26"
        self.repo.engine()
        self.repo.ingest(
            "EIA",
            "us_commercial_crude_stocks_weekly",
            CRUDE,
            self.values | {gap: self.values[keys[0]] + 1000.0},
        )
        self.assertEqual(self.repo.engine()["changes_detected"], 1)
        with self.repo.signals().db as db:
            kind = db.execute(
                "SELECT kind FROM observation_changes WHERE period=?", (gap,)
            ).fetchone()[0]
        self.assertEqual(kind, "backfill")
        self.repo.assert_full_equivalence(self)

    def test_definition_only_change_refreshes_detail_without_rewriting_history(self):
        self.repo.engine()
        before = self.repo.derived_rows()["history"]
        renamed = replace(
            CRUDE, title="Updated stocks title", metadata={"archival": True}
        )
        self.repo.ingest(
            "EIA", "us_commercial_crude_stocks_weekly", renamed, self.values
        )
        summary = self.repo.engine()
        self.assertEqual(
            (summary["series_evaluated"], summary["changes_detected"]), (1, 0)
        )
        self.assertEqual(summary["catalog_watermark"], summary["previous_watermark"])
        record = self.latest("catalog:" + CRUDE.id)
        self.assertEqual(record["series"]["title"], renamed.title)
        self.assertIn(
            "archival series: no longer updated", record["reliability"]["reasons"]
        )
        self.assertEqual(before, self.repo.derived_rows()["history"])
        self.repo.assert_full_equivalence(self)

    def test_existing_baseline_repairs_stale_detail_without_full_reset(self):
        period = self.weeks[-1].isoformat()
        self.repo.engine()
        self.repo.events_db(expected=-3.0, period=period)
        before = self.repo.derived_rows()["history"]
        with self.repo.signals().db as db:
            db.execute("UPDATE runs SET detail='{}' WHERE status='ok'")
        summary = self.repo.engine()
        self.assertEqual(
            (summary["mode"], summary["series_evaluated"]), ("incremental", 2)
        )
        self.assertEqual(summary["changes_detected"], 0)
        self.assertEqual(before, self.repo.derived_rows()["history"])
        record = self.latest("catalog:" + CRUDE.id)
        self.assertEqual(record["primary_baseline"]["expected"], -3.0)
        self.assertEqual(self.repo.engine()["series_evaluated"], 0)
        self.repo.assert_full_equivalence(self)

    def test_unchanged_catalog_evaluates_nothing(self):
        empty = Series(
            source="EIA",
            source_series_id="WCRIMUS2",
            country="US",
            commodity="oil",
            product="crude",
            metric="imports",
            frequency="weekly",
            unit="kb/d",
            title="U.S. crude imports",
        )
        self.repo.ingest(
            "EIA", "us_crude_imports_weekly", empty, {self.weeks[-1].isoformat(): None}
        )
        self.assertEqual(self.repo.engine()["series_evaluated"], 3)
        summary = self.repo.engine()
        self.assertEqual(
            (summary["mode"], summary["series_evaluated"], summary["changes_detected"]),
            ("incremental", 0, 0),
        )

    def test_revision_only_is_not_a_development(self):
        self.repo.engine()
        values = dict(self.values)
        latest = self.weeks[-1].isoformat()
        values[latest] += 5000.0
        self.repo.ingest("EIA", "us_commercial_crude_stocks_weekly", CRUDE, values)
        self.repo.engine()
        record = self.latest("catalog:" + CRUDE.id)
        self.assertEqual(record["development"]["status"], "revised")
        cfg = signal_config.load(self.repo.root)
        self.assertEqual(rank([record], NOW, cfg.scoring, include_stale=True), [])
        self.assertEqual(
            len(
                rank(
                    [record], NOW, cfg.scoring, include_stale=True, include_revised=True
                )
            ),
            1,
        )

    def test_recorded_consensus_baseline(self):
        week = (self.weeks[-1] + timedelta(days=7)).isoformat()
        self.repo.events_db(expected=-2.0, period=week)
        self.repo.engine()
        self.next_release(draw=-9000.0)
        self.repo.engine()
        record = self.latest("catalog:" + CRUDE.id)
        consensus = record["primary_baseline"]
        self.assertEqual(consensus["kind"], "consensus")
        self.assertEqual(consensus["source"], "Test poll")
        self.assertAlmostEqual(consensus["actual"], -9.0)
        self.assertAlmostEqual(consensus["deviation"], -7.0)
        self.assertAlmostEqual(consensus["deviation_native"], -7000.0)
        self.assertEqual(
            record["source_refs"]["consensus"]["event_id"], f"eia_wpsr:{week}"
        )

    def test_empty_consensus_is_unavailable(self):
        week = (self.weeks[-1] + timedelta(days=7)).isoformat()
        self.repo.events_db(expected=None, period=week)
        self.repo.engine()
        self.next_release()
        self.repo.engine()
        consensus = [
            b
            for b in self.latest("catalog:" + CRUDE.id)["baselines"]
            if b["kind"] == "consensus"
        ][0]
        self.assertFalse(consensus["available"])
        self.assertEqual(
            consensus["reason"], "no consensus was recorded for this release"
        )

    def test_api(self):
        self.repo.engine()
        self.next_release(draw=-12000.0)
        self.repo.engine()
        import os

        # A legacy MARKET_SIGNALS_DB path of the form <root>/data/market_signals/<file> selects that root.
        os.environ["MARKET_SIGNALS_DB"] = str(
            self.repo.root / "data/market_signals/signals.sqlite3"
        )
        try:
            ranked = api.handle(
                "ranked", {"as_of": NOW.isoformat(), "limit": 5}, root=self.repo.root
            )
            self.assertEqual(ranked["items"][0]["series"]["key"], "catalog:" + CRUDE.id)
            self.assertTrue(ranked["items"][0]["id"])
            # Consumers such as Market Pulse group compact records by profile without fetching each record.
            self.assertEqual(ranked["items"][0]["profile"], "inventory")
            self.assertIn("positioning_state", ranked["items"][0])
            detail = api.handle(
                "signal", {"id": ranked["items"][0]["id"]}, root=self.repo.root
            )
            self.assertIn("evidence", detail["record"])
            self.assertTrue(detail["history"])
            digest = api.handle(
                "digest",
                {"as_of": NOW.isoformat(), "min_tier": "noise"},
                root=self.repo.root,
            )
            self.assertTrue(
                all(len(m) <= api.TELEGRAM_LIMIT for m in digest["messages"])
            )
            self.assertIn("U.S. crude stocks", digest["messages"][0])
            later = api.handle(
                "digest",
                {"as_of": NOW.isoformat(), "since": "2999-01-01"},
                root=self.repo.root,
            )
            self.assertEqual(later["items"], [])
            self.assertEqual(
                api.handle("status", {}, root=self.repo.root)["counts"]["series"], 2
            )
            # ranked carries the same last-run summary as status, without status's table counts.
            self.assertEqual(
                ranked["status"],
                api.handle("status", {}, root=self.repo.root)["last_run"],
            )
            self.assertNotIn("detail", ranked["status"])
            with self.assertRaises(api.ApiError) as raised:
                api.handle("nope", {}, root=self.repo.root)
            self.assertEqual(raised.exception.status, 404)
            with self.assertRaises(api.ApiError):
                api.handle("ranked", {"limit": "x"}, root=self.repo.root)
        finally:
            del os.environ["MARKET_SIGNALS_DB"]


class DisagreementTests(unittest.TestCase):
    def test_world_contributions_follow_late_totals_and_prior_period_revisions(self):
        repo = Repo()
        self.addCleanup(repo.close)
        country = Series(
            source="EIA International",
            source_series_id="SA/57/1",
            country="SA",
            commodity="oil",
            product="crude_and_condensate",
            metric="production",
            frequency="monthly",
            unit="kb/d",
            title="Saudi production",
        )
        world = replace(
            country,
            country=None,
            region="World",
            source_series_id="WORL/57/1",
            title="World production",
        )
        unrelated = replace(
            country, product="total_liquids", source_series_id="SA/53/1"
        )
        prior, latest = "2026-07-01", "2026-08-01"
        repo.ingest(country.source, "sa", country, {prior: 9000, latest: 9500})
        repo.ingest(
            unrelated.source, "sa_liquids", unrelated, {prior: 10000, latest: 11000}
        )
        repo.engine()
        for values, world_change in [
            ({latest: 80000}, None),
            ({prior: 79000, latest: 80000}, 1000),
            ({prior: 79500, latest: 80000}, 500),
            ({prior: 79500}, None),
            ({prior: 79500, latest: 79500}, 0),
        ]:
            with self.subTest(values=values):
                repo.ingest(world.source, "world", world, values)
                summary = repo.engine()
                self.assertEqual(
                    (summary["mode"], summary["series_evaluated"]), ("incremental", 2)
                )
                with repo.signals().db as db:
                    record = json.loads(
                        db.execute(
                            "SELECT record FROM signals WHERE series_key=? AND is_latest=1",
                            ("catalog:" + country.id,),
                        ).fetchone()[0]
                    )
                contribution = record["contribution"]
                self.assertEqual(contribution["available"], latest in values)
                self.assertEqual(contribution.get("world_change"), world_change)
                self.assertEqual(
                    contribution.get("share_of_world_change"),
                    500 / world_change if world_change else None,
                )
                self.assertEqual(repo.engine()["series_evaluated"], 0)
                repo.assert_full_equivalence(self)

    def test_same_definition_compared_at_common_period_only(self):
        repo = Repo()
        try:
            periods = [m.isoformat() for m in months(2012, date(2026, 6, 1))]
            rng = random.Random(1)
            base = {
                p: 3500 + 50 * math.sin(i / 3) + rng.gauss(0, 10)
                for i, p in enumerate(periods)
            }
            jodi = Series(
                source="JODI",
                source_series_id="SA/TOTPRODS/TOTDEMO",
                country="SA",
                commodity="oil",
                product="total_petroleum_products",
                metric="consumption",
                frequency="monthly",
                unit="kb/d",
                title="Saudi total products demand",
            )
            eia = Series(
                source="EIA International",
                source_series_id="SA/54/2",
                country="SA",
                commodity="oil",
                product="total_petroleum_products",
                metric="consumption",
                frequency="monthly",
                unit="kb/d",
                title="Saudi petroleum consumption",
                scope="eia_international:54:2",
            )
            crude = Series(
                source="JODI",
                source_series_id="SA/CRUDEOIL/INDPROD",
                country="SA",
                commodity="oil",
                product="crude",
                metric="production",
                frequency="monthly",
                unit="kb/d",
                title="Saudi crude",
            )
            condensate = Series(
                source="EIA International",
                source_series_id="SA/57/1",
                country="SA",
                commodity="oil",
                product="crude_and_condensate",
                metric="production",
                frequency="monthly",
                unit="kb/d",
                title="Saudi crude and condensate",
                scope="eia_international:57:1",
            )
            jodi_values = {p: v * 1.02 + rng.gauss(0, 3) for p, v in base.items()}
            eia_values = {p: v for p, v in base.items() if p < "2026-06-01"}
            eia_values["2026-05-01"] = (
                base["2026-05-01"] * 0.80
            )  # abnormal divergence at the latest common period
            repo.ingest("JODI", "demand", jodi, jodi_values)
            repo.ingest("EIA International", "consumption", eia, eia_values)
            repo.ingest("JODI", "production", crude, {p: 9000 for p in periods})
            repo.ingest(
                "EIA International",
                "production",
                condensate,
                {p: 9500 for p in periods},
            )
            summary = repo.engine()
            self.assertEqual(summary["disagreements_flagged"], 1)
            store = repo.signals()
            try:
                records = [
                    json.loads(r[0])
                    for r in store.db.execute("SELECT record FROM disagreements")
                ]
            finally:
                store.close()
            self.assertEqual(
                len(records), 1
            )  # crude vs crude_and_condensate is never compared
            record = records[0]
            self.assertEqual(record["period"], "2026-05-01")
            self.assertIn(
                "latest common period 2026-05-01", record["compared_period_note"]
            )
            self.assertIn("level_gap", record["kinds"])
            skipped = [
                s
                for s in summary["related_not_compared"]
                if s["metric"] == "production"
            ]
            self.assertTrue(
                any(
                    "crude vs crude_and_condensate" in reason
                    for s in skipped
                    for reason in s["reasons"]
                )
            )
            # Revising one provider's historical comparison window changes the
            # pair aggregate even though its latest common observation is unchanged.
            eia_values["2026-04-01"] *= 0.9
            repo.ingest(eia.source, "consumption", eia, eia_values)
            self.assertEqual(repo.engine()["series_evaluated"], 1)
            with repo.signals().db as db:
                updated = json.loads(
                    db.execute("SELECT record FROM disagreements").fetchone()[0]
                )
            self.assertEqual(updated["period"], record["period"])
            self.assertNotEqual(updated["gap_history"], record["gap_history"])
            repo.assert_full_equivalence(self)
            # Withdraw all overlapping values and ensure the cached pair is removed.
            repo.ingest(eia.source, "consumption", eia, {"2026-07-01": 3500})
            repo.engine()
            self.assertEqual(repo.derived_rows()["disagreements"], [])
            repo.assert_full_equivalence(self)
        finally:
            repo.close()


class PricingChangeTests(unittest.TestCase):
    def test_first_seen_evidence(self):
        repo = Repo()
        try:
            directory = repo.root / "data/derived/pricing"
            directory.mkdir(parents=True)

            def publish(points, *, roll=None, name="Brent−WTI spot differential"):
                import hashlib

                payload = json.dumps(
                    dict(
                        id="brent_wti",
                        points=[
                            dict(date=d, value=v, roll=d == roll) for d, v in points
                        ],
                    )
                )
                digest = hashlib.sha256(payload.encode()).hexdigest()
                (directory / f"brent_wti-{digest}.json").write_text(payload)
                (directory / "index.json").write_text(
                    json.dumps(
                        dict(
                            series=[
                                dict(
                                    id="brent_wti",
                                    name=name,
                                    legs=["brent_spot", "wti_spot"],
                                    formula="Brent − WTI",
                                    unit="USD/barrel",
                                    status="current",
                                    file=f"brent_wti-{digest}.json",
                                    sha256=digest,
                                )
                            ]
                        )
                    )
                )

            days = [date(2020, 1, 1) + timedelta(days=i) for i in range(2400)]
            days = pd.to_datetime([d for d in days if d.weekday() < 5])
            wti = pd.Series(80.0, index=days)
            brent = 84 + pd.Series(
                [math.sin(i / 20) for i in range(len(days))], index=days
            )

            def spread_points(wti):
                spread, _ = calculate({"brent_spot": brent, "wti_spot": wti})[
                    "brent_wti"
                ]
                return [
                    (d.date().isoformat(), value)
                    for d, value in spread.dropna().items()
                ]

            points = spread_points(wti)
            publish(points)
            repo.engine()
            store = repo.signals()
            try:
                self.assertEqual(
                    [
                        r[0]
                        for r in store.db.execute(
                            "SELECT kind FROM observation_changes"
                        )
                    ],
                    ["initial_load"],
                )
            finally:
                store.close()
            # Brent is unchanged at the revised period. A WTI-only correction
            # changes the published spread, and a delayed WTI quote completes the new date.
            wti.iloc[-1] -= 0.5
            new_date = pd.Timestamp("2026-07-30")
            brent.loc[new_date] = 89.0
            wti.loc[new_date] = 80.0
            revised = spread_points(wti)
            publish(revised)
            summary = repo.engine()
            self.assertEqual(summary["changes_detected"], 2)
            store = repo.signals()
            try:
                kinds = sorted(
                    r[0]
                    for r in store.db.execute(
                        "SELECT kind FROM observation_changes WHERE kind!='initial_load'"
                    )
                )
                record = json.loads(
                    store.db.execute(
                        "SELECT record FROM signals WHERE is_latest=1"
                    ).fetchone()[0]
                )
            finally:
                store.close()
            self.assertEqual(kinds, ["new_period", "revision"])
            self.assertEqual(record["development"]["status"], "new_release")
            self.assertEqual(
                record["direction"]["direction"], "unknown"
            )  # relative value, no outright direction
            self.assertTrue(
                record["source_refs"]["pricing_file"].startswith(
                    "data/derived/pricing/brent_wti-"
                )
            )
            repo.assert_full_equivalence(self)

            publish(revised, roll=revised[-1][0], name="Renamed spread")
            summary = repo.engine()
            self.assertEqual(
                (summary["series_evaluated"], summary["changes_detected"]), (1, 0)
            )
            with repo.signals().db as db:
                updated = json.loads(
                    db.execute(
                        "SELECT record FROM signals WHERE is_latest=1"
                    ).fetchone()[0]
                )
            self.assertEqual(updated["series"]["title"], "Renamed spread")
            self.assertIn("contract roll", updated["previous"]["reason"])
            self.assertNotEqual(updated["input_hash"], record["input_hash"])
            self.assertEqual(repo.engine()["series_evaluated"], 0)
            repo.assert_full_equivalence(self)

            publish(revised[:-1])
            repo.engine()
            self.assertEqual(repo.engine()["series_evaluated"], 0)
            self.assertNotIn(
                revised[-1][0], {row[1] for row in repo.derived_rows()["history"]}
            )
            repo.assert_full_equivalence(self)

            publish(revised)
            repo.engine()
            self.assertEqual(repo.engine()["series_evaluated"], 0)
            self.assertIn(
                revised[-1][0], {row[1] for row in repo.derived_rows()["history"]}
            )
            repo.assert_full_equivalence(self)
        finally:
            repo.close()


class ConfigTests(unittest.TestCase):
    def test_rules_reference_known_profiles(self):
        cfg = signal_config.load(ROOT)
        crude = dict(
            source="EIA",
            source_series_id="WCESTUS1",
            metric="stocks",
            product="crude",
            frequency="weekly",
            unit="kb",
            scope="commercial_excluding_spr",
            country="US",
            region="Americas",
            commodity="oil",
        )
        self.assertEqual(cfg.assign(crude).profile.name, "inventory")
        comtrade = dict(
            crude, source="UN Comtrade", source_series_id="x", metric="imports"
        )
        self.assertIsNone(cfg.assign(comtrade))
        jodi = dict(
            source="JODI",
            source_series_id="x",
            metric="production",
            product="crude",
            frequency="monthly",
            unit="kb/d",
            scope="national",
            country="TT",
            region="Americas",
            commodity="oil",
        )
        assignment = cfg.assign(jodi)
        self.assertAlmostEqual(assignment.relevance, 0.6 * cfg.country_weight("TT"))
        with self.assertRaises(ValueError):
            signal_config.load(
                ROOT,
                dict(
                    cfg.raw, rules=[dict(source="EIA", profile="missing", relevance=1)]
                ),
            )


if __name__ == "__main__":
    unittest.main()


@pytest.mark.integration
def test_market_signals_preparation_leaves_light_slot_for_research(monkeypatch):
    repo = Repo()
    reached = Event()
    resume = Event()
    catalog_series = Catalog.series

    def pause_catalog(self):
        reached.set()
        assert resume.wait(10)
        return catalog_series(self)

    st = storage.for_root(repo.root)
    other = storage.Storage(st.settings)
    try:
        repo.ingest("EIA", "us_crude_stocks", CRUDE, {"2026-10-16": 400000})
        repo.engine()
        repo.ingest("EIA", "us_crude_stocks", CRUDE, {"2026-10-16": 410000})
        with st.write("options") as writer:
            writer.execute("CREATE TABLE fixture_captures (id INTEGER)")
        st.release()
        other.database("research").prepare()
        other.release()
        monkeypatch.setattr(Catalog, "series", pause_catalog)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with st.write("options") as writer:
                writer.execute("INSERT INTO fixture_captures VALUES (1)")
                job = pool.submit(repo.engine)
                try:
                    assert reached.wait(5)
                    # Hold the first light slot as a collector would. Research
                    # must still get the second while Market Signals evaluates.
                    started = perf_counter()
                    with st.light_slots.acquire(0.5):
                        print(f"research admission: {perf_counter() - started:.3f}s")
                    with other.read("research") as con:
                        assert con.execute(
                            "SELECT count(*) FROM market_signals.runs WHERE status='ok'"
                        ).fetchone() == (1,)
                    print(
                        f"research read and admission probe: {perf_counter() - started:.3f}s"
                    )
                finally:
                    resume.set()
            assert job.result(10)["series_evaluated"] == 1
    finally:
        other.release()
        st.release()
        repo.close()


@pytest.mark.integration
def test_failed_market_signals_publication_keeps_last_good_state(monkeypatch):
    repo = Repo()
    st = storage.for_root(repo.root)
    try:
        repo.ingest("EIA", "us_crude_stocks", CRUDE, {"2026-10-16": 400000})
        first = repo.engine()
        repo.ingest("EIA", "us_crude_stocks", CRUDE, {"2026-10-16": 410000})

        def fail(*args):
            raise RuntimeError("publication interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(SignalStore, "replace_disagreements", fail)
            with pytest.raises(RuntimeError, match="publication interrupted"):
                repo.engine()
        with st.read("research") as con:
            assert con.execute(
                "SELECT value FROM market_signals.signal_history"
            ).fetchall() == [(400000.0,)]
            assert con.execute(
                "SELECT status FROM market_signals.runs ORDER BY id"
            ).fetchall() == [("ok",), ("error",)]
        assert (
            repo.signals().last_ok_run()["catalog_watermark"]
            == first["catalog_watermark"]
        )
        assert repo.engine()["changes_detected"] == 1
    finally:
        st.release()
        repo.close()
