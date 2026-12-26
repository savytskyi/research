"""Depth summaries must reproduce the full book they were taken from."""

from collections import defaultdict
from math import floor
from random import Random

import numpy as np
import pytest

from backend.markets.crypto.depth_summary import LISTINGS, bin_unit, summarize
from backend.markets.crypto.flow_capture import Capture
from backend.markets.crypto.flow_decode import decode
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import HOUR, INSTRUMENTS
from backend.markets.crypto.order_book import OrderBook, level
from backend.markets.market_depth import crypto_profiles
from backend.markets.market_depth.crypto_history import Viewport, viewport
from tests.test_historical_market_depth import values

BASE = 1_790_000_000_000 // HOUR * HOUR
ITEM = next(item for item in INSTRUMENTS if item.id == LISTINGS[0])


def full_book(random, mid, count=600):
    book = OrderBook()
    offsets = [0.5 + n * 0.47 for n in range(count)]
    entries = [
        [[f"{mid + sign * offset:.2f}", 1 + random.randrange(5)] for offset in offsets]
        for sign in (-1, 1)
    ]
    book.binance_snapshot(
        dict(lastUpdateId=1, bids=entries[0], asks=entries[1]), limit=count
    )
    return book


def record(root, hours, spacing, *, summary_from=0):
    """Store what the collector would, and return the full books for a recount."""
    random, mid, full = Random(3), 45_000.0, []
    samples, summaries = [], []
    for index in range(hours * HOUR // spacing):
        mid += random.uniform(-9, 9)
        book, stamp = full_book(random, mid), BASE + index * spacing
        samples.append(book.sample(stamp))
        wide = index * spacing >= summary_from
        if wide:
            summaries.append(dict(summarize(book), time_ms=stamp))
        full.append((stamp, wide, book))
    store = FlowStorage(root)
    store.append(ITEM, "books", samples)
    store.append(ITEM, "depth", summaries)
    return full


def recount(full, view):
    """Average each cell from complete books, without the summary or shared readers."""
    step, origin = view["bin_seconds"] * 1000, view["start_ns"] // 1_000_000
    unit, edge = 5, view["low_price"] - view["price_step"] / 2
    total, seen = defaultdict(float), defaultdict(int)

    def row(index):
        return floor((index * unit - edge) / view["price_step"] + 1e-6)

    for stamp, wide, book in full:
        col = (stamp - origin) // step
        for side, levels in enumerate(book.top(10_000 if wide else 100)):
            steps = defaultdict(float)
            for price, quantity in levels:
                steps[floor(float(price) / unit + 0.5)] += float(quantity)
            ends = [min(steps), max(steps)]
            if wide:
                # The outermost step is only partly inside the known range, unless
                # the farthest bid lies exactly on the lower edge of its step.
                whole = float(levels[-1][0]) == (min(steps) - 0.5) * unit
                ends[side] += -1 if side else not whole
            rows = {row(index) for index in range(ends[0], ends[1] + 1)}
            for index in rows:
                seen[side, index, col] += 1
            for index, quantity in steps.items():
                if ends[0] <= index <= ends[1]:
                    total[side, row(index), col] += quantity
    result = np.zeros((2, view["rows"], view["columns"]))
    for (side, index, col), quantity in total.items():
        if 0 <= index < view["rows"]:
            result[side, index, col] = quantity / seen[side, index, col]
    return result


@pytest.mark.integration
@pytest.mark.parametrize(
    "hours, spacing, summary_from",
    [(1, 15_000, 0), (1, 15_000, HOUR // 2), (4, 60_000, 0), (4, 60_000, 90 * 60_000)],
)
def test_wide_average_matches_a_recount_of_full_books(
    tmp_path, hours, spacing, summary_from
):
    full = record(tmp_path, hours, spacing, summary_from=summary_from)
    view = Viewport(BASE, BASE + hours * HOUR, method="average")
    assert view.profiled == (hours > 2)
    result = viewport(tmp_path, ITEM, view)
    while result["progress"]["preparing"]:
        result = viewport(tmp_path, ITEM, view)
    assert result["price_step"] == 5
    assert max(result["recorded_depth"]["max_bps"]) > 55
    if not summary_from:
        assert result["recorded_depth"]["price"] == pytest.approx([277, 277], abs=6)
    assert result["price_step"] * result["rows"] >= 540
    drawn = values(result)[:, ::-1]
    np.testing.assert_allclose(drawn, recount(full, result), rtol=1e-4)


@pytest.mark.integration
def test_a_close_zoom_keeps_exact_levels(tmp_path):
    record(tmp_path, 1, 60_000)
    mid = 45_000
    close = Viewport(BASE, BASE + HOUR, mid - 20, mid + 20, method="average")
    assert viewport(tmp_path, ITEM, close)["price_step"] < 1
    latest = Viewport(BASE, BASE + HOUR, method="latest")
    assert viewport(tmp_path, ITEM, latest)["recorded_depth"]["price"][0] < 50


@pytest.mark.integration
def test_new_summaries_refresh_a_prepared_wide_hour(tmp_path):
    full = record(tmp_path, 3, 60_000, summary_from=3 * HOUR)
    view = Viewport(BASE, BASE + 3 * HOUR, method="average")

    def reach():
        return viewport(tmp_path, ITEM, view)["recorded_depth"]["max_bps"][0]

    assert reach() < 15
    summaries = [dict(summarize(book), time_ms=stamp) for stamp, _, book in full[:60]]
    FlowStorage(tmp_path).append(ITEM, "depth", summaries)
    assert reach() > 50
    folders = tmp_path.glob(f"state/**/{crypto_profiles.FOLDER}/*/metadata.json")
    assert len(list(folders)) == 4


def test_unit_and_partial_steps():
    assert [bin_unit(price) for price in (47_000, 50_001, 1500, 0.9)] == [
        5,
        10,
        0.2,
        0.0001,
    ]
    book = OrderBook()
    book.apply(
        [level(45_001, 2), level(44_998, 3), level(44_990, 7), level(44_981, 1)],
        [level(45_003, 4), level(45_012, 5), level(45_019, 6)],
        snapshot=True,
    )
    assert summarize(book) == dict(
        unit=5,
        bid=45_001,
        ask=45_003,
        bid_bin=9000,
        bids=[5, 0, 7, 0],
        ask_bin=9001,
        asks=[4, 5, 0],
    )
    book.apply([level(44_998, 0), level(44_990, 0), level(44_981, 0)], [])
    assert summarize(book) is None


def test_only_regular_listings_queue_a_summary():
    capture, book = Capture(), full_book(Random(1), 45_000)
    sample = dict(book.sample(BASE), event_ms=1, available_ms=2)
    capture.add_depth_summary(ITEM, book, sample)
    assert not capture.pending
    capture.regular_depth_ids = frozenset([ITEM.id])
    other = next(item for item in INSTRUMENTS if item.id not in LISTINGS)
    capture.add_depth_summary(other, book, sample)
    capture.add_depth_summary(ITEM, book, sample)
    item, feed, row = capture.pending["binance"].get_nowait()
    assert (item, feed, row["time_ms"], row["event_ms"]) == (ITEM, "depth", BASE, 1)
    assert capture.pending["binance"].empty()


@pytest.mark.integration
def test_collected_message_archives_both_feeds_at_one_time(tmp_path):
    capture = Capture()
    capture.set_items([ITEM], {ITEM.id: {"trades": False}})
    state = full_book(Random(1), 45_000)
    packet = dict(
        e="depthUpdate", s=ITEM.symbol, E=BASE, U=2, u=2, b=[["44999.40", "3"]], a=[]
    )
    decode(
        "binance-spot",
        packet,
        {ITEM.symbol: (ITEM, False, True)},
        {ITEM.symbol: state},
        None,
        capture,
        BASE,
    )
    queued = capture.pending["binance"]
    assert queued.get_nowait()[2]["status"] == "collector_started"
    rows = {feed: row for _, feed, row in (queued.get_nowait(), queued.get_nowait())}
    assert queued.empty()
    assert rows["books"]["time_ms"] == rows["depth"]["time_ms"] == BASE
    store = FlowStorage(tmp_path)
    for feed, row in rows.items():
        store.append_exchange("binance", feed, [dict(row, instrument=ITEM.id)])
    view = Viewport(BASE, BASE + 60_000, method="average")
    assert viewport(tmp_path, ITEM, view)["price_step"] == 5
