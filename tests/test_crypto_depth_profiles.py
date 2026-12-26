"""Averaged crypto depth must reproduce the retained books it summarizes."""

from collections import defaultdict
from dataclasses import replace
from math import floor
from random import Random

import numpy as np
import pytest

from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import HOUR, INSTRUMENTS
from backend.markets.crypto.order_book import level
from backend.markets.market_depth import crypto_preparation, crypto_profiles
from backend.markets.market_depth.crypto_cells import Grid, cadence_step, default_range
from backend.markets.market_depth.crypto_history import Viewport, viewport
from tests.test_historical_market_depth import values

BASE = 1_790_000_000_000 // HOUR * HOUR
ITEM = replace(INSTRUMENTS[0], specs={"tickSize": "0.01"})


def walk(start, count, spacing, seed=1):
    random = Random(seed)
    mid, rows = 45_000.0, []
    for index in range(count):
        mid += random.uniform(-9, 9)
        rows.append(
            dict(
                time_ms=start + index * spacing,
                bids=[
                    level(f"{mid - 0.5 - n * 0.7:.2f}", 1 + random.randrange(5))
                    for n in range(20)
                ],
                asks=[
                    level(f"{mid + 0.5 + n * 0.7:.2f}", 1 + random.randrange(5))
                    for n in range(20)
                ],
            )
        )
    return rows


def expected(rows, view, unit):
    """Recompute every cell directly from the stored books, without shared code."""
    step = view["bin_seconds"] * 1000
    origin = view["start_ns"] // 1_000_000
    total, seen = defaultdict(float), defaultdict(int)
    edge = view["low_price"] - view["price_step"] / 2

    def row(price):
        center = floor(float(price) / unit + 0.5) * unit
        return floor((center - edge) / view["price_step"] + 1e-6)

    for book in rows:
        col = (book["time_ms"] - origin) // step
        for side, name in enumerate(("bids", "asks")):
            levels = book[name]
            ends = sorted((row(levels[0][0]), row(levels[-1][0])))
            for index in range(ends[0], ends[1] + 1):
                seen[side, index, col] += 1
            for price, quantity in levels:
                total[side, row(price), col] += float(quantity)
    result = np.zeros((2, view["rows"], view["columns"]))
    for (side, index, col), amount in total.items():
        if 0 <= index < view["rows"]:
            result[side, index, col] = amount / seen[side, index, col]
    return result


@pytest.mark.integration
@pytest.mark.parametrize("hours, spacing", [(1, 5000), (8, 30_000)])
def test_average_matches_a_direct_recount_of_retained_books(tmp_path, hours, spacing):
    rows = walk(BASE, hours * HOUR // spacing, spacing)
    FlowStorage(tmp_path).append(ITEM, "books", rows)
    view = Viewport(BASE, BASE + hours * HOUR, method="average")
    assert view.profiled == (hours > 2)
    result = viewport(tmp_path, ITEM, view)
    while result["progress"]["preparing"]:
        result = viewport(tmp_path, ITEM, view)
    unit = 1.0 if view.profiled else 0.01
    drawn = values(result)[:, ::-1]
    assert np.count_nonzero(drawn) > 1000
    np.testing.assert_allclose(drawn, expected(rows, result, unit), rtol=1e-5)
    assert result["recorded_depth"]["samples"] == len(rows)
    assert result["recorded_depth"]["price"] == pytest.approx([13.8, 13.8], abs=0.05)
    assert result["liquidity"]


@pytest.mark.integration
def test_average_uses_only_books_that_reached_the_price(tmp_path):
    near = dict(bids=[level(99, 4)], asks=[level(101, 4)])
    deep = dict(bids=[level(99, 4), level(98, 6)], asks=[level(101, 4), level(102, 8)])
    empty = dict(bids=[level(99, 4), level(97, 1)], asks=[level(101, 4), level(103, 1)])
    books = [near, deep, empty]
    FlowStorage(tmp_path).append(
        ITEM, "books", [dict(time_ms=BASE + 1000 * i, **b) for i, b in enumerate(books)]
    )
    view = Viewport(BASE, BASE + 5000, low=97, high=103, rows=7, method="average")
    drawn = values(viewport(tmp_path, replace(ITEM, specs={}), view))[:, ::-1]
    # One book never recorded 98 and is excluded. Another recorded it as empty.
    np.testing.assert_allclose(drawn[0, :, 0], [1, 3, 4, 0, 0, 0, 0])
    np.testing.assert_allclose(drawn[1, :, 0], [0, 0, 0, 0, 4, 4, 1])


@pytest.mark.integration
def test_profiles_report_unprepared_hours_and_refresh_after_late_files(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(crypto_profiles, "READ_SECONDS", 0)
    monkeypatch.setattr(crypto_profiles, "BATCH_HOURS", 1)
    store = FlowStorage(tmp_path)
    for hour in range(3):
        store.append(ITEM, "books", walk(BASE + hour * HOUR, 10, 60_000, hour))
    view = Viewport(BASE, BASE + 3 * HOUR, method="average")

    def load():
        return viewport(tmp_path, ITEM, view)

    first = load()
    assert first["progress"]["preparing"] == 2
    assert first["coverage"]["preparing"] == [
        [BASE * 1_000_000, (BASE + 2 * HOUR) * 1_000_000]
    ]
    # The newest hour is served first, and absent hours are never drawn as books.
    assert all(start >= (BASE + 2 * HOUR) * 1_000_000 for start, _ in first["depth"])
    assert load()["progress"]["preparing"] == 1
    complete = load()
    assert complete["progress"]["preparing"] == 0
    assert complete["recorded_depth"]["samples"] == 30
    assert complete["book_coverage"]["observed_minutes"] == 30
    store.append(ITEM, "books", walk(BASE + 30 * 60_000, 1, 1, 9))
    assert load()["recorded_depth"]["samples"] == 31


def test_rows_hold_equal_tick_counts_and_cover_the_range():
    grid = Grid.fit(45_026.94, 45_764.51, 420, 0.01)
    prices = np.arange(4_502_694, 4_576_452) / 100
    rows = grid.row(prices)
    counts = np.bincount(rows)
    assert rows.min() == 0 and rows.max() == grid.rows - 1
    assert set(counts[:-1]) == {grid.stride}
    assert grid.bounds[0] <= prices[0] and prices[-1] <= grid.bounds[1]
    assert Grid.fit(45_000, 45_010, 420, 1).rows == 11
    assert Grid.fit(100, 100, 420, 1).rows == 3


def test_column_width_follows_the_recorded_cadence_and_keeps_outages():
    view = Viewport(BASE, BASE + HOUR, method="average")
    regular = np.arange(BASE, BASE + HOUR, 5000.0)
    assert cadence_step(regular, view) == 5000
    assert cadence_step(np.arange(BASE, BASE + HOUR, 18_300.0), view) == 20_000
    outage = regular[(regular < BASE + HOUR / 4) | (regular > BASE + HOUR / 2)]
    assert cadence_step(outage, view) == 5000


def test_default_range_ignores_far_levels_of_a_thin_book():
    samples = np.array([[0, 700, 1490, 1492, 2300], [1, 700, 1500, 1502, 2300]], float)
    low, high = default_range(samples, (1488, 1503))
    assert 1450 < low < 1488 and 1503 < high < 1540
    samples[:, 1], samples[:, 4] = samples[:, 2] - 1, samples[:, 3] + 1
    assert default_range(samples, (None, None)) == (1489, 1503)


@pytest.mark.integration
def test_schedule_prepares_the_default_week_and_bounds_the_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(crypto_preparation, "listings", lambda _: {ITEM.id: ITEM})
    monkeypatch.setattr(crypto_preparation, "now_ms", lambda: BASE + 3 * HOUR)
    monkeypatch.setattr(crypto_preparation, "DEFAULTS", (ITEM.id, "absent:spot:X"))
    store = FlowStorage(tmp_path)
    for hour in range(3):
        store.append(ITEM, "books", walk(BASE + hour * HOUR, 10, 60_000, hour))
    state = tmp_path / "state"
    result = crypto_preparation.scheduled(tmp_path, state)
    assert result == dict(default_profile_hours_missing=0)
    view = Viewport(BASE, BASE + 3 * HOUR, method="average")
    monkeypatch.setattr(crypto_profiles, "_build", None)  # A read builds nothing.
    # The newest hour settles five minutes after it closes.
    ready, missing = crypto_profiles.prepare(
        None, state, store, ITEM, view.start, view.end - HOUR, 0
    )
    assert (len(ready), missing) == (2, [])
    folder = ready[0].parent
    size = crypto_preparation.bytes_used(folder)
    assert crypto_preparation.trim_profiles(state, size) == size
    assert crypto_preparation.trim_profiles(state, size - 1) < size
    assert len(list(folder.glob("*/metadata.json"))) == 1
