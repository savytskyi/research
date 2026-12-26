"""Inventory Intelligence: seasonal alignment, no look-ahead, STEO scope handling, surprises, tightness, API (offline)."""

import json
import math
import random
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.analytics.inventory_intel import analysis, api
from backend.analytics.inventory_intel.data import (
    Catalog,
    Obs,
    steo_compatible,
    steo_series,
    wpsr_rule_release,
)
from backend.analytics.inventory_intel.seasonal import (
    SeasonalSeries,
    rank_percentile,
    shift_year,
)
from backend.markets.energy.models import Observation, Series
from backend.markets.energy.store import Store
from backend.markets.energy.units import convert
from tests.synthetic_documents import steo_publication

ROOT = Path(__file__).resolve().parents[1]
CFG = json.loads((ROOT / "config/inventory_intel.json").read_text())
TH = CFG["thresholds"]


def fridays(start, end):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=7)


def seasonal_values(dates, base=430000, amplitude=15000, noise=1500, seed=7):
    rng = random.Random(seed)
    return {
        d.isoformat(): base
        + amplitude * math.sin(2 * math.pi * d.timetuple().tm_yday / 365.25)
        + rng.gauss(0, noise)
        for d in dates
    }


def points(values):
    return [Obs(p, v, None) for p, v in sorted(values.items())]


class AlignmentTests(unittest.TestCase):
    def test_calendar_alignment_does_not_drift_like_364_days(self):
        weeks = list(fridays(date(2010, 1, 1), date(2026, 10, 16)))
        s = SeasonalSeries(
            points({d.isoformat(): float(i) for i, d in enumerate(weeks)}), "weekly"
        )
        d = date(2026, 10, 16)
        for k, j in s.same_season(d, 15):
            self.assertIsNotNone(j)
            self.assertLessEqual(abs((s.dates[j] - shift_year(d, k)).days), 3)
        # A fixed 52-week offset is 15 x 1.25 days ~ 19 days off after 15 years.
        self.assertGreater(
            abs((d - timedelta(days=364 * 15) - shift_year(d, 15)).days), 14
        )

    def test_missing_year_makes_seasonal_average_unavailable(self):
        weeks = [
            d
            for d in fridays(date(2015, 1, 2), date(2026, 10, 16))
            if not (d.year == 2023 and d.month == 10)
        ]
        s = SeasonalSeries(points(seasonal_values(weeks)), "weekly")
        level = s.seasonal_level(date(2026, 10, 16), 1.0, 5)
        self.assertFalse(level["available"])
        self.assertIn("4 of 5", level["reason"])

    def test_previous_period_is_exact_never_nearest(self):
        weeks = [
            d
            for d in fridays(date(2020, 1, 3), date(2026, 10, 16))
            if d != date(2026, 10, 9)
        ]
        s = SeasonalSeries(points(seasonal_values(weeks)), "weekly")
        self.assertIsNone(s.previous(len(s.points) - 1))

    def test_monthly_compares_same_month(self):
        months = [
            date(y, m, 1)
            for y in range(2010, 2027)
            for m in range(1, 13)
            if date(y, m, 1) <= date(2026, 9, 1)
        ]
        s = SeasonalSeries(
            points({d.isoformat(): float(d.month * 10 + d.year) for d in months}),
            "monthly",
        )
        level = s.seasonal_level(date(2026, 9, 1), 0.0, 5)
        self.assertEqual(
            level["periods"], [f"{y}-09-01" for y in range(2025, 2020, -1)]
        )

    def test_definition_break_excludes_earlier_history(self):
        weeks = list(fridays(date(2012, 1, 6), date(2026, 10, 16)))
        s = SeasonalSeries(
            points(seasonal_values(weeks)),
            "weekly",
            breaks=[dict(period="2022-01-07", reason="test")],
        )
        self.assertEqual(s.dates[0], date(2022, 1, 7))
        self.assertFalse(s.seasonal_level(date(2026, 10, 16), 1.0, 10)["available"])


class NoLookAheadTests(unittest.TestCase):
    def test_statistics_ignore_later_observations(self):
        weeks = list(fridays(date(2012, 1, 6), date(2026, 10, 16)))
        values = seasonal_values(weeks)
        cut = date(2024, 6, 7)
        early = {p: v for p, v in values.items() if p <= cut.isoformat()}
        changed = dict(values)
        for p in changed:
            if p > cut.isoformat():
                changed[p] *= 3  # wildly different future
        for vals in (early, changed):
            s = SeasonalSeries(points(vals), "weekly")
            i = s.index[cut]
            res = (
                s.seasonal_level(cut, s.values[i], 5)["average"],
                s.seasonal_percentile(cut, s.values[i], 5)["percentile"],
                s.seasonal_change(cut, s.change(i), 5, 15)["z"],
            )
            if vals is early:
                expected = res
        self.assertEqual(res, expected)

    def test_chart_bands_use_prior_years_only(self):
        weeks = list(fridays(date(2012, 1, 6), date(2026, 10, 16)))
        s = SeasonalSeries(points(seasonal_values(weeks)), "weekly")
        rows, _ = s.chart(2026, 5, 8)
        row = next(r for r in rows if r["slot"] == "2026-10-16")
        hist = [
            s.values[s.find(shift_year(date(2026, 10, 16), k))] for k in range(1, 6)
        ]
        self.assertAlmostEqual(row["mean"], sum(hist) / 5)
        self.assertNotIn("p10", row)  # 5 years < quantile minimum
        self.assertIsNone(rows[-1]["current"])  # future weeks have no current value
        rows10, _ = s.chart(2026, 10, 8)
        self.assertIn("p90", next(r for r in rows10 if r["slot"] == "2026-10-16"))

    def test_percentile_formula(self):
        self.assertEqual(rank_percentile([1, 2, 3, 4], 2), 37.5)
        self.assertEqual(rank_percentile([1, 2, 3], 0), 0)


class SteoTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        base = self.root / "data/derived/steo"
        base.mkdir(parents=True)
        level = dict(
            label="OECD",
            unit="million bbl",
            context="End-of-period commercial inventories (million barrels)",
            definition="a",
            table="3atab",
        )
        flow = dict(
            level,
            unit="mb/d",
            context="Total Crude Oil and Other Liquids Inventory Net Withdrawals (million barrels per day)",
        )
        releases = [
            ("2016-01", "2016-01-12", flow, [("2015-11", 0.9)]),
            (
                "2024-01",
                "2024-01-09",
                level,
                [("2023-11", 2800.0), ("2023-12", 2790.0)],
            ),
            (
                "2024-02",
                "2024-02-06",
                level,
                [("2023-12", 2795.0), ("2024-01", 2770.0)],
            ),
        ]
        index = []
        for vintage, released, meta, hist in releases:
            name = f"{vintage}.json"
            curves = [dict(period=p, value=v, status="historical") for p, v in hist] + [
                dict(period="2030-01", value=1.0, status="estimate_forecast")
            ]
            (base / name).write_text(
                json.dumps(
                    dict(
                        source=f"https://x/{vintage}",
                        series={"pasc_oecd_t3": meta},
                        curves={"pasc_oecd_t3": curves},
                    )
                )
            )
            index.append(
                dict(
                    vintage=vintage,
                    released=released,
                    file=name,
                    publication=steo_publication(released),
                )
            )
        (base / "index.json").write_text(json.dumps(dict(vintages=index)))

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_withdrawal_releases_are_a_different_quantity(self):
        self.assertFalse(
            steo_compatible(dict(unit="mb/d", context="Inventory Net Withdrawals"))
        )
        self.assertTrue(
            steo_compatible(
                dict(
                    unit="million bbl",
                    context="End-of-period Inventories (million barrels)",
                )
            )
        )

    def test_newest_release_wins_and_forecasts_are_excluded(self):
        data, problem = steo_series(self.root, "pasc_oecd_t3")
        self.assertIsNone(problem)
        self.assertEqual(
            [(p.period, p.value) for p in data.points],
            [("2023-11-01", 2800.0), ("2023-12-01", 2795.0), ("2024-01-01", 2770.0)],
        )
        self.assertEqual(data.vintage["excluded_releases"], ["2016-01"])

    def test_as_of_uses_only_published_releases(self):
        data, _ = steo_series(
            self.root, "pasc_oecd_t3", datetime(2024, 1, 20, tzinfo=timezone.utc)
        )
        self.assertEqual(
            [(p.period, p.value) for p in data.points],
            [("2023-11-01", 2800.0), ("2023-12-01", 2790.0)],
        )
        _, problem = steo_series(
            self.root, "pasc_oecd_t3", datetime(2015, 1, 1, tzinfo=timezone.utc)
        )
        self.assertIsNotNone(problem)


def metric_stub(
    mid,
    *,
    change_z=None,
    pct=None,
    trend_z=None,
    change=-1000.0,
    freshness="current",
    frequency="weekly",
    unit="kb",
):
    return dict(
        id=mid,
        label=mid,
        available=True,
        frequency=frequency,
        unit=unit,
        group="crude",
        change=change,
        window=5,
        link=None,
        latest=dict(period="2026-10-16", value=400000.0),
        freshness=dict(status=freshness),
        seasonal_level=dict(available=False, reason="x"),
        percentile=dict(available=pct is not None, percentile=pct, reason="x"),
        seasonal_change=dict(
            available=change_z is not None, z=change_z, norm=0.0, reason="x"
        ),
        trend=dict(
            available=trend_z is not None,
            z=trend_z,
            periods=4,
            change=-2000.0,
            norm=0.0,
            reason="x",
            direction="falling",
        ),
        range5=dict(available=False, reason="x"),
        why="",
        scope="",
        classification=dict(
            change="draw",
            change_z=change_z,
            level_percentile=pct,
            level="low_for_season"
            if pct is not None and pct <= 20
            else "normal_for_season",
            trend="falling",
        ),
    )


class TightnessTests(unittest.TestCase):
    def test_outcomes(self):
        tight = {
            m: metric_stub(m, change_z=-1.5, pct=5, trend_z=-2)
            for m in ("crude", "cushing", "gasoline", "distillate")
        }
        self.assertEqual(analysis.tightness(tight, TH)["outcome"], "tightening")
        mixed = dict(
            tight,
            cushing=metric_stub("cushing", change_z=2, pct=95, trend_z=2),
            gasoline=metric_stub("gasoline", change_z=2, pct=95, trend_z=2),
        )
        self.assertEqual(analysis.tightness(mixed, TH)["outcome"], "mixed")
        neutral = {m: metric_stub(m, change_z=0.1, pct=50, trend_z=0.2) for m in tight}
        self.assertEqual(analysis.tightness(neutral, TH)["outcome"], "neutral")
        self.assertEqual(
            analysis.tightness({"crude": metric_stub("crude")}, TH)["outcome"],
            "unknown",
        )

    def test_stale_signals_carry_no_weight(self):
        data = {
            "oecd": metric_stub(
                "oecd",
                pct=5,
                trend_z=-2,
                freshness="stale",
                frequency="monthly",
                unit="million bbl",
            )
        }
        signals = analysis.tightness(data, TH)["signals"]
        self.assertTrue(
            all(s["direction"] == "unknown" and s["weight"] == 0 for s in signals)
        )

    def test_spr_is_never_a_tightness_input(self):
        self.assertNotIn("spr", analysis.TIGHTNESS_WEIGHTS)
        self.assertFalse(
            next(m for m in CFG["metrics"] if m["id"] == "spr")["tightness"]
        )


class Repo:
    """Temporary repository with a real energy catalog (Store.ingest) and an events database."""

    def __init__(self):
        self.root = Path(tempfile.mkdtemp())
        (self.root / "config").mkdir()
        shutil.copy(
            ROOT / "config/inventory_intel.json",
            self.root / "config/inventory_intel.json",
        )
        self.store = Store(self.root)
        self.n = 0

    def close(self):
        self.store.close()
        shutil.rmtree(self.root)

    def ingest(self, sid, scope, values, unit="kb", metric="stocks", product="crude"):
        self.n += 1
        series = Series(
            source="EIA",
            source_series_id=sid,
            country="US",
            commodity="oil",
            product=product,
            metric=metric,
            frequency="weekly",
            unit=unit,
            title=sid,
            scope=scope,
            stale_after_days=21,
        )
        path = self.root / f"data/clean/{sid}-{self.n}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, sort_keys=True))

        def loader(content):
            yield (
                series,
                [
                    Observation(
                        period=p,
                        value=convert(v, unit, unit).value,
                        original_value=v,
                        original_unit=unit,
                        conversion={},
                    )
                    for p, v in sorted(json.loads(content).items())
                ],
            )

        assert self.store.ingest("EIA", sid.lower(), loader, path)

    def events(self, period, expected):
        # The event tables live in fundamentals.duckdb (formerly data/events/events.sqlite3).
        with self.store.db:
            db = self.store.db
            now = "2026-10-21T00:00:00Z"
            db.execute(
                """INSERT INTO events (id, event_type, title, reference_period, scheduled_at, schedule_basis, source, status,
                created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    f"eia_wpsr:{period}",
                    "eia_wpsr",
                    "WPSR",
                    period,
                    "2026-10-22T15:00:00Z",
                    "holiday_rule",
                    "EIA",
                    "released",
                    now,
                    now,
                ),
            )
            db.execute(
                """INSERT INTO event_metrics (event_id, metric, label, units, basis, expected, expected_source, expected_quality)
                VALUES (?,?,?,?,?,?,?,?)""",
                (
                    f"eia_wpsr:{period}",
                    "crude_inventories",
                    "Crude",
                    "million barrels",
                    "change",
                    expected,
                    "Test poll",
                    "pre_release",
                ),
            )


@pytest.mark.integration
def test_catalog_cutoff_compares_instants_across_fractional_seconds():
    from backend.analytics.supply_demand.data import Catalog as SupplyCatalog

    repo = Repo()
    try:
        for stamp, value in [
            ("2026-10-22T15:00:00Z", 0),
            ("2026-10-22T15:00:00.500Z", 8),
        ]:
            with patch("backend.markets.energy.store.utc_now", return_value=stamp):
                repo.ingest("WCESTUS1", "commercial", {"2026-10-16": value})
        inventory = Catalog(repo.root)
        supply = SupplyCatalog(repo.root)
        with inventory.db.read() as con:
            sid = con.execute("SELECT id FROM series").fetchone()[0]
            for ms, expected in [(0, 0), (250, 0), (500, 8)]:
                cutoff = datetime(2026, 10, 22, 15, tzinfo=timezone.utc) + timedelta(
                    milliseconds=ms
                )
                rows, later, _ = inventory._as_of(
                    con, sid, cutoff, lambda *_: None, {}, "reconstructed"
                )
                assert later == 0
                assert rows[0][1] == expected
                assert (
                    supply.values([sid], "2026-10", cutoff)[sid]["2026-10"][0]
                    == expected
                )
    finally:
        repo.close()


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = Repo()
        weeks = list(fridays(date(2009, 1, 2), date(2026, 10, 16)))
        crude = seasonal_values(weeks)
        crude["2026-10-16"] = crude["2026-10-09"] - 9000  # an unusual draw
        cls.crude = crude
        cls.repo.ingest("WCESTUS1", "commercial_excluding_spr", crude)
        cls.repo.ingest(
            "WCSSTUS1",
            "strategic",
            seasonal_values(weeks, base=380000, amplitude=0, seed=2),
        )
        cls.repo.ingest(
            "W_EPC0_SAX_YCUOK_MBBL",
            "facility",
            seasonal_values(weeks, base=30000, amplitude=3000, noise=500, seed=3),
        )
        cls.repo.ingest(
            "W_EPC0_VSD_NUS_DAYS",
            "commercial_excluding_spr",
            {d.isoformat(): 25 + (d.year - 2020) * 0.1 for d in weeks},
            unit="days",
        )
        cls.repo.events("2026-10-16", -2.0)

    @classmethod
    def tearDownClass(cls):
        cls.repo.close()

    def overview(self, **params):
        return api.handle("overview", params, root=self.repo.root)

    def test_overview_metrics_and_missing_series(self):
        data = self.overview()
        crude = next(m for m in data["metrics"] if m["id"] == "crude")
        self.assertTrue(crude["available"])
        self.assertEqual(crude["latest"]["period"], "2026-10-16")
        self.assertAlmostEqual(crude["change"], -9000, places=3)
        self.assertTrue(crude["classification"]["unusual"])
        self.assertEqual(crude["previous"]["period"], "2026-10-09")
        gasoline = next(m for m in data["metrics"] if m["id"] == "gasoline")
        self.assertFalse(gasoline["available"])
        self.assertFalse(
            next(m for m in data["metrics"] if m["id"] == "oecd")["available"]
        )
        self.assertFalse(data["crude_balance"]["available"])
        self.assertTrue(
            any(
                n["kind"] == "unusual_move" and "crude" in n["metrics"]
                for n in data["interpretation"]
            )
        )

    def test_recorded_consensus_is_used_and_labelled(self):
        table = next(t for t in self.overview()["surprises"] if t["metric"] == "crude")
        last = table["rows"][-1]
        self.assertEqual(last["basis"], "consensus")
        self.assertAlmostEqual(last["consensus"]["surprise"], -9.0 - -2.0, places=6)
        self.assertEqual(
            last["released_at"], "2026-10-22T15:00:00Z"
        )  # holiday release time from the events database
        earlier = table["rows"][-2]
        self.assertIsNone(earlier["consensus"])
        self.assertEqual(earlier["basis"], "model")
        self.assertIn("not market consensus", earlier["model"]["label"])

    def test_as_of_respects_release_lag(self):
        # 2026-10-16 is released 2026-10-22 15:00Z (holiday); on the 21st the latest week is 2026-10-09.
        data = self.overview(as_of="2026-10-21")
        crude = next(m for m in data["metrics"] if m["id"] == "crude")
        self.assertEqual(crude["latest"]["period"], "2026-10-09")
        self.assertTrue(data["point_in_time"])
        cushing = next(m for m in data["metrics"] if m["id"] == "cushing")
        self.assertEqual(
            cushing["latest"]["period"], "2026-10-09"
        )  # the release time is per report, not per series
        self.assertEqual(wpsr_rule_release("2026-10-16"), "2026-10-21T14:30:00Z")

    def test_seasonal_endpoint(self):
        chart = api.handle(
            "seasonal", dict(metric="crude", window="10"), root=self.repo.root
        )
        self.assertEqual(chart["years"], list(range(2016, 2026)))
        self.assertTrue(chart["quantiles"])
        with self.assertRaises(api.ApiError):
            api.handle(
                "seasonal", dict(metric="crude", window="7"), root=self.repo.root
            )
        with self.assertRaises(api.ApiError):
            api.handle("seasonal", dict(metric="nope"), root=self.repo.root)

    def test_seasonal_endpoint_accepts_weekly_flows(self):
        repo = Repo()
        try:
            weeks = list(fridays(date(2019, 1, 4), date(2026, 10, 16)))
            repo.ingest(
                "WPULEUS3",
                "refinery",
                seasonal_values(weeks, base=90, amplitude=4, noise=1),
                unit="%",
                metric="utilization",
            )
            chart = api.handle("seasonal", dict(metric="utilization"), root=repo.root)
            self.assertEqual(
                (chart["unit"], chart["label"]), ("%", "Refinery utilization")
            )
            self.assertEqual(
                chart["years"], list(range(2021, 2026))
            )  # the current year is never in its own average
            self.assertTrue(
                all(r["mean"] is not None for r in chart["rows"] if r["n"] == 5)
            )
        finally:
            repo.close()

    def test_reported_days_of_supply_has_its_own_seasonality(self):
        data = self.overview()
        cover = next(m for m in data["metrics"] if m["id"] == "crude_cover")
        self.assertEqual(
            (cover["group"], cover["unit"], cover["latest"]["value"]),
            ("cover", "days", 25.6),
        )
        self.assertAlmostEqual(cover["seasonal_level"]["average"], 25.3)
        self.assertFalse(
            any("crude_cover" in n["metrics"] for n in data["interpretation"])
        )
        self.assertFalse(
            any(n["metric"] == "crude_cover" for n in data["tightness"]["signals"])
        )
        prior = api.handle(
            "seasonal",
            dict(metric="crude_cover", as_of="2026-10-21"),
            root=self.repo.root,
        )
        self.assertEqual((prior["unit"], prior["latest"]), ("days", "2026-10-09"))

    def test_cushing_comparison_requires_aligned_stock_weeks(self):
        data = self.overview()
        stocks = {
            m["id"]: m for m in data["metrics"] if m["id"] in ("crude", "cushing")
        }
        cushing = stocks["cushing"]
        cushing["change"] = 0
        self.assertTrue(
            any(
                n["kind"] == "cushing_share"
                for n in analysis.interpretation(stocks, {}, TH)
            )
        )
        cushing["latest"]["period"] = "2026-10-09"
        cushing["change"] = 300
        self.assertFalse(
            any(
                n["kind"] in ("cushing_share", "conflict")
                for n in analysis.interpretation(stocks, {}, TH)
            )
        )

    def test_signals_endpoint_is_compact(self):
        data = api.handle("signals", {}, root=self.repo.root)
        self.assertIn(
            data["outcome"], ("tightening", "loosening", "mixed", "neutral", "unknown")
        )
        self.assertEqual(data["link"], "/inventories")
        self.assertTrue(all(s["direction"] != "unknown" for s in data["signals"]))


class BalanceTests(unittest.TestCase):
    def test_weekly_trend_requires_every_week(self):
        points = [Obs(f"2026-01-{day:02d}", day, None) for day in (2, 9, 23, 30)]
        series = SeasonalSeries(points, "weekly")
        self.assertIsNone(series.change(3, 4))
        self.assertIsNone(series.change_at(date(2026, 1, 30), 4))
        self.assertEqual(series.change(3), 7)

    def test_residual_identity(self):
        weeks = [d.isoformat() for d in fridays(date(2025, 1, 3), date(2026, 10, 16))]

        def series(values, unit="kb/d"):
            return type(
                "S",
                (),
                dict(
                    frequency="weekly",
                    unit=unit,
                    points=[Obs(p, v, None) for p, v in zip(weeks, values)],
                ),
            )()

        n = len(weeks)
        flows = dict(
            production=series([13000.0] * n),
            imports=series([6000.0] * n),
            exports=series([4000.0] * n),
            crude_inputs=series([16000.0] * n),
        )
        total = series(
            [800000.0 - 7 * 1000 * i + (500 if i == n - 1 else 0) for i in range(n)],
            "kb",
        )
        out = analysis.crude_balance(dict(flows, total_crude=total), CFG)
        self.assertTrue(out["available"])
        self.assertAlmostEqual(out["latest"]["implied"], -7000)
        self.assertAlmostEqual(out["latest"]["residual"], 500)
        self.assertEqual(out["residual_mean_52w"], 0)
        del flows["imports"].points[-10]
        gap = analysis.crude_balance(dict(flows, total_crude=total), CFG)
        self.assertIsNone(gap["residual_mean_52w"])
        self.assertEqual(gap["latest"]["residual"], 500)
        flows["exports"].unit = "bcf/d"
        self.assertFalse(
            analysis.crude_balance(dict(flows, total_crude=total), CFG)["available"]
        )


if __name__ == "__main__":
    unittest.main()


@pytest.mark.integration
def test_catalog_strict_excludes_values_first_captured_after_the_cutoff():
    from backend.analytics.inventory_intel.data import Events

    repo = Repo()
    try:
        with patch(
            "backend.markets.energy.store.utc_now", return_value="2026-10-22T15:00:00Z"
        ):
            repo.ingest("WCESTUS1", "commercial", {"2026-10-16": 400_000})
        cutoff = datetime(2026, 10, 21, 21, tzinfo=timezone.utc)
        events = Events(repo.root)
        strict = Catalog(repo.root, provenance="strict").series(
            "EIA", "WCESTUS1", events, cutoff
        )
        reconstructed = Catalog(repo.root).series("EIA", "WCESTUS1", events, cutoff)
        assert not strict.points
        assert strict.vintage["excluded"] == 1
        assert reconstructed.vintage["later_vintage"] == 1
        assert reconstructed.points[0].value == 400_000
    finally:
        repo.close()
