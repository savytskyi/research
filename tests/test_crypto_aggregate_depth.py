from dataclasses import replace
from decimal import Decimal as D
from types import SimpleNamespace
import time

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.markets.crypto.continuous_books import SCHEMA
from backend.markets.crypto.flow_api import analytical_connection
from backend.markets.crypto.flow_storage import FlowStorage, SCHEMAS
from backend.markets.crypto.model import DAY, Instrument, MINUTE, USD_REFERENCES
from backend.markets.market_depth import crypto_tiles
from backend.markets.market_depth.crypto_aggregate import Book, Settings, aggregate
from backend.markets.market_depth.crypto_aggregate_history import (
    fx_rates,
    historical_states,
    recorded_states,
)

CUTOFF = 1_798_000_019_999
KRAKEN = Instrument("kraken", "spot", "XXBTZUSD", "BTC", "USD", "BTC")
BINANCE = Instrument("binance", "spot", "BTCUSDT", "BTC", "USDT", "BTC")
LINEAR = Instrument("hyperliquid", "perp", "BTC", "BTC", "USD", "BTC")
INVERSE = Instrument(
    "binance",
    "perp",
    "BTCUSD_PERP",
    "BTC",
    "USD",
    "contracts",
    family="coin-m",
    specs={"contractSize": 100},
)
DATED = Instrument(
    "binance",
    "future",
    "BTCUSD_270326",
    "BTC",
    "USD",
    "contracts",
    specs={"baseUnitsPerContract": "0.01"},
)


def book(bid, ask, qty, *, received=CUTOFF, status=None, event=None, source="live"):
    return Book(
        received, ((D(bid), D(qty)),), ((D(ask), D(qty)),), event, status, source
    )


@pytest.mark.parametrize(
    ("mode", "adjustment", "width", "levels"),
    [
        ("absolute", "proportional", "1", [99, 98, 109, 124, 129]),
        ("relative", "proportional", "10", [-10, -10, -10, -8, -8]),
        ("basis", "additive", "0.1", [990, 990, 990, 990, 990]),
        ("basis", "proportional", "0.1", [990, 990, 990, 992, 992]),
    ],
)
def test_modes_preserve_prices_sides_and_quantities(mode, adjustment, width, levels):
    # Independently calculated from these five synchronized native books.
    items = [KRAKEN, BINANCE, LINEAR, INVERSE, DATED]
    books = dict(
        zip(
            (item.id for item in items),
            [
                book(99, 101, 2),
                book(99, 101, 3),
                book(109, 111, 4),
                book(124, 126, 5),
                book(129, 131, 12),
            ],
            strict=True,
        )
    )
    frame = aggregate(
        items,
        books,
        {"USDT": (D(".999"), CUTOFF - 2500, "kraken:spot:USDTZUSD")},
        CUTOFF,
        Settings(mode, D(width), adjustment),
        references=[KRAKEN],
        detail=True,
    )
    assert frame["reference"] == D(100)
    assert frame["included"] == 5
    assert frame["partial"] is False
    expected_bid_qty = [D(2), D(3), D(4), D(500) / D(124), D("0.12")]
    expected_ask_qty = [D(2), D(3), D(4), D(500) / D(126), D("0.12")]
    expected_bid_usd = [D(198), D("296.703"), D(436), D(500), D("15.48")]
    expected_ask_usd = [D(202), D("302.697"), D(444), D(500), D("15.72")]
    for side, expected_quantity, expected_value in (
        (0, expected_bid_qty, expected_bid_usd),
        (1, expected_ask_qty, expected_ask_usd),
    ):
        assert frame["totals"][side] == [sum(expected_quantity), sum(expected_value)]
        seen = set()
        for cell_side, bucket, qty, usd, contributions in frame["cells"]:
            if cell_side != side:
                continue
            assert qty == sum(row[1] for row in contributions)
            assert usd == sum(row[2] for row in contributions)
            for index, base, dollars in contributions:
                assert base == expected_quantity[index]
                assert dollars == expected_value[index]
                if not side:
                    assert bucket == levels[index]
                seen.add(index)
        assert seen == set(range(5))


def test_a_slow_local_clock_does_not_exclude_prompt_books():
    frame = aggregate(
        [KRAKEN],
        {KRAKEN.id: book(99, 101, 1, event=CUTOFF + 1000)},
        {},
        CUTOFF,
        Settings("relative", D(5)),
    )
    assert frame["statuses"] == ["included"]


def test_freshness_coverage_and_partial_exclusions():
    items = [KRAKEN, BINANCE, LINEAR, INVERSE, DATED]
    kraken = replace(book(99, 101, 1), bids=((D(99), D(1)), (D(95), D(2))))
    books = {
        KRAKEN.id: kraken,
        BINANCE.id: book(99, 101, 4, received=CUTOFF - 10_000),
        LINEAR.id: book(99, 101, 2, received=CUTOFF + 1),
        INVERSE.id: book(99, 101, 3, event=CUTOFF + 1001),
    }
    settings = Settings("relative", D(5))
    frame = aggregate(items, books, {}, CUTOFF, settings, detail=True)
    assert frame["statuses"] == [
        "included",
        "stale",
        "future_receipt",
        "exchange_clock",
        "unavailable",
    ]
    assert frame["partial"] and frame["included"] == 1
    assert frame["books"][0]["levels"] == [2, 1]
    assert frame["books"][0]["distance_bps"] == [-500, 100]
    assert frame["books"][0]["coverage"] == [[-500, -100], [100, 100]]
    assert frame["totals"] == [[3, 289], [1, 101]]
    assert aggregate([BINANCE], {BINANCE.id: book(99, 101, 1)}, {}, CUTOFF, settings)[
        "statuses"
    ] == ["missing_usd_rate"]
    assert aggregate([KRAKEN], books, {}, CUTOFF, replace(settings, mode="basis"))[
        "statuses"
    ] == ["missing_reference"]
    assert aggregate([LINEAR], {}, {}, CUTOFF, settings)["cells"] == []


def test_legacy_requires_opt_in_and_keeps_partial_warning():
    books = {KRAKEN.id: book(99, 101, 1, source="legacy_sample")}
    settings = Settings("absolute", D(1))
    assert aggregate([KRAKEN], books, {}, CUTOFF, settings)["statuses"] == [
        "continuity_unverified"
    ]
    frame = aggregate([KRAKEN], books, {}, CUTOFF, replace(settings, strict=False))
    assert frame["included"] == 1 and frame["partial"]


class SampleStore:
    def __init__(self, path, files):
        self.path = path
        self.paths = files

    def files(self, *_):
        return self.paths

    def directory(self, _):
        return self.path


@pytest.mark.integration
def test_compacted_books_preserve_sparse_asof_states(tmp_path):
    start = CUTOFF // DAY * DAY
    store = FlowStorage(tmp_path)
    levels = dict(bids=[(D(99), D(3))], asks=[(D(101), D(4))])
    for batch in range(16):
        samples = []
        for index in range(batch * 2100, (batch + 1) * 2100):
            at = start + index * 1000
            available = at + (20_000 if index % 23 == 0 else 0)
            samples.append(
                dict(time_ms=at, available_ms=available, status="sample", **levels)
            )
        store.append(KRAKEN, "books", samples)
    cutoffs = [start + index * 1000 for index in (23, 8192, 16384, 24576, 32913)]
    expected = historical_states(store, tmp_path, [KRAKEN], cutoffs)
    assert expected[cutoffs[0]][KRAKEN.id].received == cutoffs[0] - 1000

    store.compact(KRAKEN.exchange, "2099-01-01")
    (path,) = store.files(KRAKEN.exchange, "books", start, start + DAY)
    with pq.ParquetFile(path) as archive:
        metadata = archive.metadata
        sizes = [metadata.row_group(i).num_rows for i in range(metadata.num_row_groups)]
        assert sizes == [8192, 8192, 8192, 8192, 832]
        assert all(
            metadata.row_group(i).column(1).statistics.has_min_max
            for i in range(metadata.num_row_groups)
        )
    assert historical_states(store, tmp_path, [KRAKEN], cutoffs) == expected


@pytest.mark.integration
def test_tiles_use_latest_available_observation_and_do_not_bridge_gap(tmp_path):
    base = CUTOFF // 3_600_000 * 3_600_000
    cutoff = base + 29_999
    later = cutoff + 30_000
    schema = SCHEMAS["books"]
    levels = dict(bids=[(D(99), D(3))], asks=[(D(101), D(4))])
    other = replace(KRAKEN, symbol="XXBTZUSD-OTHER")
    items = [KRAKEN, other]
    legacy = dict(instrument=KRAKEN.id, time_ms=cutoff - 5000, **levels)
    after = dict(
        instrument=KRAKEN.id,
        time_ms=cutoff - 1,
        available_ms=cutoff + 1,
        status="sample",
        event_ms=cutoff - 10,
        **levels,
    )
    gap = dict(
        instrument=KRAKEN.id,
        time_ms=later - 5000,
        available_ms=later - 5000,
        bids=[],
        asks=[],
        status="transport_reset",
    )
    files = [str(tmp_path / name) for name in ("legacy.parquet", "new.parquet")]
    pq.write_table(
        pa.Table.from_pylist(
            [legacy, {**legacy, "instrument": other.id, "time_ms": cutoff - 1000}],
            schema=pa.schema(list(schema)[:4]),
        ),
        files[0],
    )
    pq.write_table(pa.Table.from_pylist([after, gap], schema=schema), files[1])
    store = SampleStore(tmp_path, files)
    with analytical_connection() as con:
        expected = sorted(
            crypto_tiles.synchronized_samples(
                con, tmp_path, store, items, [cutoff, later], 29999
            )
        )
        assert [row[2:5] for row in expected] == [
            (cutoff - 5000, None, None),
            (later - 5000, None, "transport_reset"),
            (cutoff - 1000, None, None),
        ]
        for item in items:
            crypto_tiles.prepare_tile(con, tmp_path, store, item, base, files)
        cached = sorted(
            crypto_tiles.synchronized_samples(
                con, tmp_path, store, items, [cutoff, later], 29999
            )
        )
        assert expected == cached


@pytest.mark.integration
def test_recorded_states_cut_at_a_gap_and_reject_future_availability(tmp_path):
    from backend.markets.crypto.continuous_books import directory

    store = SampleStore(tmp_path, [])
    root = directory(store) / time.strftime("%Y-%m-%d", time.gmtime(CUTOFF / 1000))
    root.mkdir(parents=True)
    columns = dict(
        instrument=BINANCE.id,
        session="test",
        generation=1,
        base=None,
        kind="snapshot",
        changes=b'[[["99","1"]],[["101","1"]]]',
    )
    rows = [
        dict(columns, time_ms=CUTOFF - 2000, revision=1),
        dict(
            columns,
            time_ms=CUTOFF + 1000,
            revision=2,
            base=1,
            kind="gap",
            reason="transport_reset",
            changes=None,
        ),
        dict(
            columns,
            time_ms=CUTOFF + 2000,
            available_ms=CUTOFF + 4000,
            revision=3,
            generation=3,
        ),
    ]
    pq.write_table(
        pa.Table.from_pylist(rows, schema=SCHEMA),
        root / f"{CUTOFF - 2000}-{CUTOFF + 2000}-test.parquet",
    )
    frames = recorded_states(
        store, (BINANCE.id,), [CUTOFF, CUTOFF + 1000, CUTOFF + 3000, CUTOFF + 4000]
    )
    assert [
        frames[t][BINANCE.id].status
        for t in (CUTOFF, CUTOFF + 1000, CUTOFF + 3000, CUTOFF + 4000)
    ] == [
        None,
        "transport_reset",
        "transport_reset",
        None,
    ]


@pytest.mark.integration
def test_fx_vintages_are_filtered_by_close_and_known_at_cutoff(
    memory_duckdb, monkeypatch
):
    from contextlib import nullcontext
    from backend.markets.market_depth import crypto_aggregate_history

    con = memory_duckdb
    monkeypatch.setattr(
        crypto_aggregate_history, "existing", lambda _: nullcontext(con)
    )
    con.execute(
        "CREATE TABLE crypto_observations (instrument VARCHAR, time_ms BIGINT, received_ns BIGINT, feed VARCHAR, close DECIMAL(20,8))"
    )
    key = "kraken:spot:USDTZUSD"
    con.executemany(
        "INSERT INTO crypto_observations VALUES (?,?,?,'bars',?)",
        [
            (key, CUTOFF - 120_000, (CUTOFF - 30_000) * 1_000_000, ".99"),
            (key, CUTOFF - 120_000, (CUTOFF + 1) * 1_000_000, ".98"),
            (key, CUTOFF - 30_000, (CUTOFF - 1) * 1_000_000, "1.01"),
        ],
    )
    store = SimpleNamespace(storage=SimpleNamespace(database_for=lambda _: None))
    result = fx_rates(store, [CUTOFF, CUTOFF + 1], {"USDT"})
    assert result[CUTOFF]["USDT"] == (D(".99"), CUTOFF - 60_000, key)
    assert result[CUTOFF + 1]["USDT"] == (D(".98"), CUTOFF - 60_000, key)


def test_live_regular_depth_is_read_only_and_respects_transport():
    from backend.markets.crypto.book_source import BookSource
    from backend.markets.crypto.flow_capture import Capture
    from backend.markets.crypto.order_book import OrderBook

    capture = Capture()
    capture.set_items([KRAKEN], {})
    state = OrderBook()
    state.apply([(D(99), D(1))], [(D(101), D(1))], snapshot=True)
    capture.transport("kraken-spot", "connected")
    capture.record_validated(KRAKEN, state, CUTOFF, CUTOFF, True, "kraken-spot")
    source = BookSource(capture, None, None, None)
    live = source.regular_depth([KRAKEN.id])
    assert live["books"][KRAKEN.id] == (
        CUTOFF,
        CUTOFF,
        None,
        ((D(99), D(1)),),
        ((D(101), D(1)),),
    )
    assert live["subscribed"] == [KRAKEN.id]
    assert not capture.tracked_ids and not source.leases and state.level_ids is None
    capture.transport("kraken-spot", "disconnected")
    assert source.regular_depth([KRAKEN.id])["books"] == {}


def test_proportional_bucket_exact_boundary_on_reference_listing():
    snapshot = book("45074.9", "45075", 1)
    frame = aggregate(
        [KRAKEN],
        {KRAKEN.id: snapshot},
        {},
        CUTOFF,
        Settings("basis", D(25)),
        references=[KRAKEN],
    )
    assert [cell[:2] for cell in frame["cells"]] == [[0, 1802], [1, 1803]]


@pytest.mark.integration
def test_sparse_cutoffs_reuse_discovery_and_preserve_asof_ties(tmp_path):
    from backend.markets.crypto.flow_rollup import BLOCK

    midnight = CUTOFF // DAY * DAY
    cutoffs = [midnight + 4000, midnight + 9000, midnight + BLOCK + 4000]
    bids = [(D(99), D(1))]
    asks = [(D(101), D(1))]
    listing = KRAKEN.id

    def snapshot(at, **fields):
        return dict(instrument=listing, time_ms=at, bids=bids, asks=asks) | fields

    class Store(SampleStore):
        def files(self, exchange, feed, start, end):
            self.calls.append((start, end))
            return self.by_day.get(start, [])

    store = Store(tmp_path, [])
    store.calls = []
    store.by_day = {}
    for day, samples in (
        (midnight - DAY, [snapshot(midnight - 500)]),
        (
            midnight,
            [
                snapshot(midnight + 4000, available_ms=midnight + 4001),
                snapshot(midnight + 4000, bids=[], asks=[], status="transport_reset"),
                snapshot(midnight + 10_000),
                snapshot(cutoffs[-1] - 50, bids=[(D(99), D(2))]),
                snapshot(cutoffs[-1] - 50, bids=[(D(99), D(3))]),
                snapshot(cutoffs[-1] + 1),
                snapshot(cutoffs[-1], instrument="kraken:spot:other"),
            ],
        ),
    ):
        path = tmp_path / f"{day}.parquet"
        pq.write_table(
            pa.Table.from_pylist(samples, schema=SCHEMAS["books"]),
            path,
            row_group_size=1,
        )
        store.by_day[day] = [str(path)]

    with analytical_connection() as con:
        rows = sorted(
            crypto_tiles.synchronized_samples(
                con, tmp_path, store, [KRAKEN], cutoffs, 29_999
            ),
            key=lambda row: row[1],
        )
    assert store.calls == [(midnight - DAY, midnight), (midnight, midnight + DAY)]
    assert [(row[1], row[2], row[4]) for row in rows] == [
        (cutoffs[0], cutoffs[0], "transport_reset"),
        (cutoffs[1], cutoffs[0], "transport_reset"),
        (cutoffs[2], cutoffs[2] - 50, None),
    ]
    assert rows[-1][5] == [{"price": D(99), "quantity": D(3)}]


def test_live_uses_fresh_direct_fx_without_opening_storage(tmp_path, monkeypatch):
    from backend.markets.market_depth import crypto_aggregate_api as api

    usdt = USD_REFERENCES[0]
    quotes = {"USDT"}
    assert not api.live_rates({usdt.id: [CUTOFF + 1, 0.98, 1]}, CUTOFF, quotes, ())
    assert not api.live_rates(
        {usdt.id: [CUTOFF - MINUTE - 1, 0.98, 1]}, CUTOFF, quotes, ()
    )
    assert not api.live_rates({usdt.id: [CUTOFF, 1, 0.98]}, CUTOFF, quotes, ())
    assert not api.live_rates(
        {BINANCE.id: [CUTOFF, 0.98, 1]}, CUTOFF, quotes, [BINANCE]
    )

    monkeypatch.setattr(api, "cached_listings", lambda *_: {BINANCE.id: BINANCE})
    monkeypatch.setattr(
        api, "live_states", lambda *_: (CUTOFF, {BINANCE.id: book(99, 101, 2)})
    )

    def unexpected_storage(_):
        pytest.fail("live depth opened historical storage despite available FX")

    monkeypatch.setattr(api, "FlowStorage", unexpected_storage)
    args = api.parse_args(["live", "--instrument", BINANCE.id])
    frame = api.query(tmp_path, args, live_fx={usdt.id: [CUTOFF - 1, 0.98, 1]})[
        "frames"
    ][0]
    assert frame["included"] == 1
    assert frame["books"][0]["quote_usd"] == D(".99")
    assert frame["books"][0]["fx_age_ms"] == 1
