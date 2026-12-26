"""Saved assessment results: the same evidence as measuring every history, and safe interruption."""

from datetime import date, timedelta
from unittest import mock

import pytest

from backend.analytics.assessment import results, trade_cache
from backend.analytics.assessment.context import store
from backend.analytics.assessment.fundamentals import build
from backend.analytics.assessment.results import (
    AssessmentYielded,
    ResultCache,
    YieldPoint,
)
from backend.analytics.assessment.storage import canonical
from backend.analytics.assessment.trade import prepare_trade
from tests.test_assessment_trade_cache import Fixture as Slices, slice_rows

DAY = date(2026, 11, 16)


def weekly(n, end=date(2026, 11, 6), base=100.0):
    return [
        dict(
            date=(end - timedelta(days=7 * (n - 1 - i))).isoformat(), value=base + i % 5
        )
        for i in range(n)
    ]


def monthly(n, last=(2026, 9), base=10.0):
    months = [divmod(last[0] * 12 + last[1] - n + i, 12) for i in range(n)]
    return [
        dict(date=f"{y}-{m + 1:02d}-01", value=base + i)
        for i, (y, m) in enumerate(months)
    ]


class Histories:
    def __init__(self, points):
        self.points, self.read = points, []

    def load(self, series):
        self.read.append(series["id"])
        return dict(points=self.points[series["id"]], warnings=["w"])


class Series:
    def __init__(self, root):
        self.root = root
        self.points, self.items = {}, {}
        self.put("stocks", weekly(300), "weekly", metric="stocks", product="crude")
        self.put("runs", weekly(300), "weekly", metric="refinery_runs", product="crude")
        self.put("detail", monthly(60), "monthly", source="UN Comtrade", country="FR")
        self.put("forecast", monthly(30, last=(2027, 3)), "monthly", country="US")
        self.put("empty", [], "weekly", metric="stocks", product="gasoline")
        for country in ("FR", "DE", "IT"):
            self.put(
                f"jodi-{country}",
                monthly(60),
                "monthly",
                source="JODI",
                country=country,
            )

    def put(
        self,
        sid,
        points,
        frequency,
        *,
        source="EIA",
        country="US",
        metric="imports",
        product="crude",
    ):
        self.points[sid] = points
        self.items[sid] = dict(
            id=sid,
            title=sid,
            source=source,
            dataset="test",
            commodity="oil",
            metric=metric,
            product=product,
            frequency=frequency,
            unit="kb/d",
            scope="national",
            country=country,
            region=None,
            sync_status="ok",
            last_success_at="2026-11-15T00:00:00Z",
            generation=1,
            revision_cutoff=None,
            sha256=results.hashlib.sha256(canonical(points)).hexdigest(),
        )

    def run(self, as_of=DAY, saved=None, yield_point=None):
        histories = Histories(self.points)
        inputs, objects = {}, {}
        value = build(
            self.root,
            {"series": list(self.items.values())},
            as_of,
            histories,
            inputs,
            objects,
            results=saved,
            yield_point=yield_point,
        )
        return canonical([value, inputs, objects]), histories.read


@pytest.fixture
def series(tmp_path):
    return Series(tmp_path)


def test_saved_results_equal_a_full_measurement_at_every_cutoff(series):
    series.run(saved=ResultCache(series.root, "series"))
    reused = 0
    for days in (0, 1, 5, 12, 60, 200):  # past every stale limit
        cutoff = DAY + timedelta(days=days)
        cache = ResultCache(series.root, "series")
        assert series.run(cutoff, cache)[0] == series.run(cutoff)[0]
        reused += cache.counts["reused"]
    assert reused


def test_only_changed_histories_are_read_again(series):
    series.run(saved=ResultCache(series.root, "series"))
    _, unchanged = series.run(saved=ResultCache(series.root, "series"))
    # Cohort members are summed and unfinished periods can still change, so those are always read.
    assert unchanged == ["forecast", "jodi-FR", "jodi-DE", "jodi-IT"]
    series.put("stocks", weekly(300, base=90.0), "weekly", metric="stocks")
    value, read = series.run(saved=ResultCache(series.root, "series"))
    assert "stocks" in read and "runs" not in read
    assert value == series.run()[0]


def test_catalog_fields_always_come_from_the_current_catalog(series):
    series.run(saved=ResultCache(series.root, "series"))
    series.items["stocks"].update(
        sync_status="error", last_success_at="2026-11-16T09:00:00Z", title="New"
    )
    series.items["runs"]["stale_after_days"] = 3
    value, _ = series.run(saved=ResultCache(series.root, "series"))
    assert value == series.run()[0]


def test_an_earlier_cutoff_is_measured(series):
    series.run(saved=ResultCache(series.root, "series"))
    earlier = DAY - timedelta(days=30)
    value, _ = series.run(earlier, ResultCache(series.root, "series"))
    assert value == series.run(earlier)[0]


def test_a_saved_result_that_differs_from_its_source_discards_the_cache(series):
    cache = ResultCache(series.root, "series", today=DAY)
    series.run(saved=cache)
    key = next(k for k in cache.entries if k.startswith("stocks|"))
    cache.entries[key][0] = cache.entries[key][0].replace(
        '"current":', '"current":9999,"was":'
    )
    cache.recorded = dict(cache.entries)
    cache.flush()
    later = DAY + timedelta(days=30)
    checked = ResultCache(series.root, "series", today=later)
    assert checked.reverify
    assert series.run(saved=checked)[0] == series.run()[0]
    assert checked.suspicious == key
    assert "stocks" in series.run(saved=ResultCache(series.root, "series"))[1]


def test_an_interrupted_run_continues_and_completes(series):
    turns, completed = 0, None
    while completed is None:
        turns += 1
        assert turns < 20
        point = YieldPoint(waiting=lambda: True, after=0)
        point.started = point.checked = -10
        cache = ResultCache(series.root, "series")
        with mock.patch.object(results, "perf_counter", side_effect=ticking()):
            try:
                completed, _ = series.run(saved=cache, yield_point=point)
            except AssessmentYielded:
                pass
    assert turns > 2
    assert completed == series.run()[0]


def ticking():
    now = 1e6
    while True:
        now += 10
        yield now


def test_a_run_without_new_results_never_yields():
    point = YieldPoint(waiting=lambda: True, after=0)
    point.checked = -10
    point.check(0, pytest.fail)
    with pytest.raises(AssessmentYielded):
        point.check(1, lambda: None)


@pytest.fixture
def slices():
    fixture = Slices()
    yield fixture
    fixture.close()


def trade(slices, as_of, saved=True, pause=None):
    hashes, objects = {}, {}
    cache = trade_cache.TradeCache(slices.root, slices.dir, store=store(slices.root))
    found = ResultCache(slices.root, "slices") if saved else None
    value = prepare_trade(
        slices.root, as_of, hashes, objects, cache=cache, results=found, pause=pause
    )
    return canonical(dict(value, hashes=hashes, objects=objects)), found


def test_saved_slice_results_equal_the_full_path(slices):
    trade(slices, DAY)
    for days in (0, 1, 40, 300):
        cutoff = DAY + timedelta(days=days)
        value, found = trade(slices, cutoff)
        assert value == slices.full(cutoff)
        assert found.counts["reused"] or days == 300


def test_a_revised_slice_is_calculated_again(slices):
    trade(slices, DAY)
    slices.replace(2, slice_rows(77))
    slices.entries[0]["reporting_age_days"] = 5
    slices.publish()
    value, found = trade(slices, DAY)
    assert value == slices.full()
    assert found.counts["recorded"] == 1 and found.counts["reused"] == 5


def test_interrupted_trade_keeps_its_finished_slices(slices):
    def stop(new, save):
        if new >= 4:
            save()
            raise AssessmentYielded

    with pytest.raises(AssessmentYielded):
        trade(slices, DAY, pause=stop)
    value, found = trade(slices, DAY)
    assert found.counts["reused"] >= 2
    assert value == slices.full()
