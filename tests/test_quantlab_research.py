"""Signal Research on synthetic prices with known effects. No database is opened."""

import csv
import gzip
import io
import os

import numpy as np
import pytest

from backend.analytics.events.reactions.study import StudyError
from backend.analytics.quantlab.signals import inference, research, workspace
from backend.analytics.quantlab.signals.bars import assemble, runs, weekly
from backend.analytics.quantlab.signals.model import (
    EVENT,
    FEATURE,
    Observations,
    Signal,
    Unavailable,
)
from backend.analytics.quantlab.signals.registry import public_registry
from backend.analytics.quantlab.signals.timeline import DAY, HOUR, Intervals, iso
from test_quantlab_signals import START, Fixture, minutes

INSTRUMENT = "test:spot:A"
HOURS = 4000


class Prices(Fixture):
    """Hourly synthetic history. Other timeframes come from it by resampling."""

    def timeframes(self, instrument):
        return ("1h", "4h", "1d")


def hourly(jumps, *, seed=1, drift=0.0, hours=HOURS):
    """A random walk that gains one percent in each listed hour."""
    moves = np.random.default_rng(seed).normal(drift, 0.2, hours)
    moves[jumps] += 1.0
    return minutes(100 * np.exp(np.cumsum(moves) / 100), step=HOUR)


def fixed(rows, kind=EVENT, **fields):
    """The public registry with a signal known at the start of the given hours."""
    registry = public_registry()
    at, value = (np.asarray(column, float) for column in zip(*rows))
    at = START + at.astype(np.int64) * HOUR
    batch = Observations(at, at, value, at + 10 * DAY)
    registry.signal(Signal("test.fixed", kind, "test", "", lambda *_: batch, **fields))
    return registry


def request(**changes):
    return dict(
        dict(instruments=[INSTRUMENT], signal="test.fixed", horizons=["1h"]),
        **{"from": iso(START), **changes},
    )


def studied(registry, bars, **changes):
    result = research.run(registry, Prices({INSTRUMENT: bars}), request(**changes))
    return result, result["analyses"][0]


EVERY_50 = np.arange(100, HOURS - 100, 50)


# Inference


def test_a_planted_effect_is_measured_against_the_unconditional_baseline():
    registry = fixed([(hour, 1) for hour in EVERY_50])
    result, analysis = studied(registry, hourly(EVERY_50, drift=0.02))
    row = analysis["horizons"][0]
    assert row["signal"]["n"] == row["occurrences"] == len(EVERY_50)
    assert row["baseline"]["n"] == HOURS
    assert row["excess"]["value"] == pytest.approx(1, abs=0.06)
    assert row["excess"]["ci95"][0] > 0.9 and row["excess"]["p_holm"] < 1e-6
    # The baseline includes the signal's own 2.5% of the hours.
    raw = row["signal"]["mean"] - row["baseline"]["mean"]
    assert row["excess"]["value"] == pytest.approx(raw)
    assert "in-sample" in " ".join(result["notes"])


def test_signals_without_information_rarely_look_significant():
    rejected = 0
    for seed in range(60):
        chosen = np.sort(np.random.default_rng(seed).choice(np.arange(50, 950), 80, False))  # fmt: skip
        bars = hourly([], seed=1000 + seed, hours=1000)
        _, analysis = studied(
            fixed([(hour, 1) for hour in chosen]), bars, horizons=["8h"]
        )
        rejected += analysis["horizons"][0]["excess"]["p"] < 0.05
    assert rejected <= 8  # 3 expected. Ignoring the overlap rejects far more often.


def test_overlapping_outcomes_count_once_and_widen_the_interval():
    # Runs of twelve consecutive signals share almost the same 12-hour outcome.
    hours = (np.arange(100, 3800, 100)[:, None] + np.arange(12)).ravel()
    _, analysis = studied(fixed([(h, 1) for h in hours]), hourly([]), horizons=["12h"])
    row = analysis["horizons"][0]
    assert row["signal"]["n"] == len(hours)
    assert row["signal"]["independent"] == len(hours) // 12
    assert "overlapping" in row["warnings"]
    low, high = row["signal"]["ci95"]
    naive = 2 * 1.96 * row["signal"]["std"] / np.sqrt(len(hours))
    assert high - low > 2 * naive


def test_a_high_win_rate_below_the_baseline_is_flagged():
    rng = np.random.default_rng(3)
    moves = np.where(rng.random(HOURS) < 0.6, 0.2, -0.2)
    moves[EVERY_50] = np.where(rng.random(len(EVERY_50)) < 0.54, 0.2, -0.2)
    bars = minutes(100 * np.exp(np.cumsum(moves) / 100), step=HOUR)
    _, analysis = studied(fixed([(hour, 1) for hour in EVERY_50]), bars)
    row = analysis["horizons"][0]
    assert 50 < row["signal"]["positive"] < row["baseline"]["positive"]
    assert "below_baseline_rate" in row["warnings"]
    assert row["excess_positive"]["value"] < 0


def test_the_matched_baseline_removes_a_difference_in_conditions():
    """Returns are high in one block of hours, and so is the signal's share of it."""
    entry = np.arange(4000)
    strata = entry % 2
    chosen = np.zeros(4000, bool)
    chosen[1:3000:10] = True  # Odd stratum only
    value = np.random.default_rng(5).normal(strata * 1.0, 0.1)
    rows = inference.Sample(entry, value, chosen, entry, 1)
    result = inference.compare(rows, strata)
    assert result["excess"]["value"] == pytest.approx(0.5, abs=0.03)
    assert result["excess"]["p"] < 0.001
    assert result["matched"]["excess"]["value"] == pytest.approx(0, abs=0.02)
    assert result["matched"]["mean"] == pytest.approx(1, abs=0.02)
    # A stratum without comparable observations is reported, not extrapolated.
    strata = np.where(chosen & (entry < 1000), 7, strata)
    assert inference.compare(rows, strata)["matched"]["unmatched"] == 100


def test_too_few_independent_outcomes_have_no_interval_or_p_value():
    _, analysis = studied(fixed([(h, 1) for h in EVERY_50[:9]]), hourly(EVERY_50[:9]))
    row = analysis["horizons"][0]
    assert row["signal"]["mean"] > 0.8 and row["warnings"] == ["insufficient_sample"]
    assert row["excess"]["p"] is row["excess"]["ci95"] is None


@pytest.mark.parametrize("freedom,critical,t,p", [(9, 2.262, 2.5, 0.0339), (29, 2.045, 1.0, 0.3256)])  # fmt: skip
def test_small_samples_use_student_t(freedom, critical, t, p):
    result = inference.student(t, freedom)
    assert result == pytest.approx((critical, p), abs=0.002)


def test_repeated_tests_are_adjusted_together():
    registry = fixed([(hour, 1) for hour in EVERY_50])
    result, analysis = studied(registry, hourly([]), horizons=["1h", "2h", "4h", "8h"])
    tests = [row["excess"] for row in analysis["horizons"]]
    assert result["family"]["tests"] == 4
    assert all(item["p_holm"] >= item["q"] >= item["p"] for item in tests)


# Event study


def test_the_event_study_keeps_the_same_windows_at_every_offset():
    bars = hourly(EVERY_50)
    # Hourly returns resampled to four hours would blur the jump, so use hours.
    registry = fixed([(hour, 1) for hour in (1, *EVERY_50, HOURS - 2)], timeframes=("1h",))  # fmt: skip
    _, analysis = studied(registry, bars, timeframes=["1h"])
    study = analysis["event_study"]
    assert study["windows"] == len(EVERY_50)  # the two at the edges lack a full window
    points = {point["offset"]: point for point in study["points"]}
    assert set(points) == set(range(-20, 21))
    assert points[0]["mean"] == 0
    assert abs(points[-20]["mean"]) < 0.4
    assert points[1]["mean"] == pytest.approx(1, abs=0.06)
    assert points[1]["low"] < points[1]["mean"] < points[1]["high"]


# Numeric features


def test_a_feature_is_studied_by_size_without_a_threshold():
    rng = np.random.default_rng(7)
    size = rng.normal(0, 1, HOURS)
    moves = 0.3 * size + rng.normal(0, 0.5, HOURS)
    bars = minutes(100 * np.exp(np.cumsum(moves) / 100), step=HOUR)
    registry = fixed(list(enumerate(size)), FEATURE)
    result, analysis = studied(
        registry, bars, mode="feature", bins=dict(type="quantile", count=4)
    )
    row = analysis["horizons"][0]
    means = [item["signal"]["mean"] for item in row["bins"]]
    assert means == sorted(means) and means[0] < -0.2 < 0.2 < means[-1]
    assert {item["signal"]["n"] for item in row["bins"]} == {HOURS // 4}
    assert row["association"]["rho"] > 0.4 and row["association"]["p"] < 1e-6
    assert result["family"]["tests"] == 4
    edges = dict(type="edges", edges=[-1, 1])
    _, analysis = studied(registry, bars, mode="feature", bins=edges)
    bins = analysis["horizons"][0]["bins"]
    assert [(item["low"], item["high"]) for item in bins] == [(None, -1), (-1, 1), (1, None)]  # fmt: skip
    assert bins[0]["signal"]["n"] == (size < -1).sum()


def test_bin_edges_come_from_the_development_period_and_windows_do_not_cross_the_split():
    size = np.arange(HOURS, dtype=float)
    registry = fixed(list(enumerate(size)), FEATURE)
    cut = START + 2000 * HOUR
    _, analysis = studied(
        registry,
        hourly([]),
        mode="feature",
        horizons=["10h"],
        bins=dict(type="quantile", count=2),
        holdout_from=iso(cut),
    )
    row = analysis["horizons"][0]
    assert row["edges"][0] == pytest.approx(995, abs=1)
    counts = {
        name: sum(item["signal"]["n"] for item in part["bins"])
        for name, part in row["holdout"].items()
    }
    # The last nine development windows would end after the split.
    assert counts == dict(development=1991, holdout=HOURS - 2000 - 9)


# Requests


def test_the_price_path_is_the_coarsest_that_measures_the_horizon():
    history = Prices({INSTRUMENT: hourly([], hours=48)})

    def price(horizon, timeframe="1d", detailed=False):
        return research.price_timeframe(
            history, INSTRUMENT, timeframe, horizon, detailed
        )

    assert price("3d") == "1d" and price("4h") == "4h" and price("2h") == "1h"
    assert price("bars:3", "4h") == "4h" and price("sessions:1") == "1d"
    assert price("sessions:1", "4h") == "1h" and price("1d", detailed=True) == "1h"
    with pytest.raises(Unavailable, match="finest stored bars are 1h"):
        price("5m")


def test_an_unsupported_horizon_or_instrument_is_reported_beside_the_others():
    registry = fixed([(hour, 1) for hour in EVERY_50])
    history = Prices({INSTRUMENT: hourly([])})
    raw = request(instruments=[INSTRUMENT, "futures:XX"], horizons=["5m", "1h"])
    history.timeframes = lambda name: ("1h",) if name == INSTRUMENT else ("1d",)
    history._load = _refuse_other(history._load)
    first, second = research.run(registry, history, raw)["analyses"]
    assert [row["status"] for row in first["horizons"]] == ["unavailable", "ok"]
    assert second["status"] == "unavailable" and second["reason"]


def _refuse_other(load):
    def loader(instrument, *args):
        if instrument != INSTRUMENT:
            raise Unavailable("No stored daily bars")
        return load(instrument, *args)

    return loader


@pytest.mark.parametrize(
    "changes,message",
    [
        (dict(mode="other"), "mode"),
        (dict(instruments=[]), "instruments"),
        (dict(signal="technical.rsi", timeframes=["1h"]), "is a number"),
        (dict(condition=dict(value=True)), "takes no condition"),
        (dict(mode="feature"), "no numeric value"),
        (dict(timeframes=["1h"]), "takes no timeframe"),
        (dict(bins=dict(type="width", count=3)), "Bins apply"),
        (dict(holdout_from="2001-01-01T00:00:00Z"), "holdout"),
        (dict(surprise=1), "Unknown field"),
    ],
)
def test_invalid_requests_say_what_to_change(changes, message):
    with pytest.raises(StudyError, match=message):
        studied(fixed([(5, 1)]), hourly([], hours=48), **changes)


def test_a_matrix_compares_timeframes_and_labels_bar_horizons():
    registry = public_registry()
    history = Prices({INSTRUMENT: hourly([])})
    raw = request(
        mode="matrix",
        signal="technical.macd_cross",
        timeframes=["4h", "1h"],
        horizons=["bars:2"],
    )
    result = research.run(registry, history, raw)
    assert [item["timeframe"] for item in result["analyses"]] == ["1h", "4h"]
    assert "different elapsed time" in result["comparability"][0]
    assert all("occurrences" not in item for item in result["analyses"])
    assert research.resolve(registry, history, result["config"]) == result["config"]


# Weekly bars


def daily(days, *, skip=()):
    keep = np.setdiff1d(np.arange(days), list(skip))
    start = START + keep * DAY  # 2 March 2026 is a Monday
    close = 100.0 + keep
    rows = dict(start=start, open=close - 1, high=close + 2, low=close - 3, close=close)
    rows.update(volume=np.ones(len(keep)), available=start + DAY)
    rows["contract"] = np.full(len(keep), "TEST", object)
    observed = runs(start, DAY, Intervals(), 0)
    return assemble(rows, DAY, "1d", Intervals(), observed, 0, {})


def test_weekly_bars_run_from_monday_and_need_every_session():
    bars = weekly(daily(32, skip=[16]), 0)
    assert [iso(at)[:10] for at in bars.start] == ["2026-03-02", "2026-03-09", "2026-03-23"]  # fmt: skip
    assert bars.open.tolist() == [99, 106, 120]
    assert bars.high.tolist() == [108, 115, 129] and bars.low.tolist() == [97, 104, 118]
    assert bars.close.tolist() == [106, 113, 127] and bars.volume.tolist() == [7, 7, 7]
    assert bars.segment[1] == bars.segment[0] != bars.segment[2]
    assert (bars.available == bars.end).all()


# Cached results


def test_a_repeated_request_reuses_the_result_and_exports_every_occurrence(tmp_path):
    registry = fixed([(hour, 1) for hour in range(60, 3800, 5)])
    history = Prices({INSTRUMENT: hourly([])})
    history.cache = tmp_path
    raw = request(horizons=["1h", "4h"])
    first = workspace.run(registry, history, raw)
    again = workspace.run(registry, history, raw)
    assert (first["cached"], again["cached"]) == (False, True)
    assert dict(again, cached=False) == first
    table = first["analyses"][0]["occurrences"]
    assert table["total"] == 748 and len(table["columns"]["value"]) == workspace.SHOWN
    assert table["columns"]["evaluated"][0] > table["columns"]["evaluated"][1]
    exported = gzip.decompress((tmp_path / f"research/{first['key']}.csv.gz").read_bytes())  # fmt: skip
    rows = list(csv.DictReader(io.StringIO(exported.decode())))
    assert len(rows) == 748
    assert float(rows[-1]["4h outcome"]) == table["horizons"]["4h"]["outcome"][0]
    changed = workspace.run(registry, history, dict(raw, side="short"))
    assert changed["key"] != first["key"]


def test_the_cache_keeps_recent_results_only(tmp_path, monkeypatch):
    monkeypatch.setattr(workspace, "RETAINED", 2)
    for age in range(4):
        for suffix in ("json", "csv"):
            path = tmp_path / f"{age}.{suffix}.gz"
            path.write_bytes(b"x")
            os.utime(path, (1000 - age, 1000 - age))
    workspace.prune(tmp_path)
    assert sorted(path.name[0] for path in tmp_path.iterdir()) == ["0", "0", "1", "1"]
