from base64 import b64decode
from gzip import decompress

import numpy as np
import pytest

from backend.markets.crypto.continuous_books import Recorder
from backend.markets.crypto.flow_decode import trade
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import INSTRUMENTS, Instrument
from backend.markets.crypto.order_book import level
from backend.markets.market_depth import history
from backend.markets.market_depth.crypto_history import Viewport, viewport

START = 1_790_000_000_000
ITEM = INSTRUMENTS[0]


def book(stamp, bid_size, ask_size=2):
    return dict(time_ms=stamp, bids=[level(99, bid_size)], asks=[level(101, ask_size)])


def values(view):
    return np.frombuffer(
        decompress(b64decode(view["quantities"])), dtype="<f4"
    ).reshape(2, view["rows"], view["columns"])


@pytest.mark.integration
def test_observed_levels_and_deduplicated_trade_sizes(tmp_path):
    store = FlowStorage(tmp_path)
    store.append(
        ITEM, "books", [book(START, 17), book(START + 1000, 3), book(START + 10000, 5)]
    )
    prints = [
        trade("buy", START + 10, "buy", 100, 4),
        trade("sell", START + 11, "sell", 100, 2),
        trade("second", START + 12, "buy", 101, 3),
    ]
    store.append(ITEM, "trades", prints)
    store.append(ITEM, "trades", prints[:1])
    kwargs = dict(start=START, end=START + 15000, rows=3)
    latest = viewport(tmp_path, ITEM, Viewport(**kwargs))
    peak = viewport(tmp_path, ITEM, Viewport(**kwargs, method="maximum"))
    assert latest["observed_books"] == 2
    assert latest["depth"] == [
        [START * 1_000_000, (START + 5000) * 1_000_000],
        [(START + 10000) * 1_000_000, (START + 15000) * 1_000_000],
    ]
    np.testing.assert_array_equal(values(latest)[0, 2], [3, 0, 5])
    np.testing.assert_array_equal(values(peak)[0, 2], [17, 0, 5])
    np.testing.assert_array_equal(values(latest)[1, 0], [2, 0, 2])
    assert latest["trade_count"] == 3
    assert [point[1:] for point in latest["trade_points"]] == [
        (100, 1, 4),
        (101, 1, 3),
        (100, 0, 2),
    ]
    assert latest["last"][0] == [0.012, 101]
    assert latest["profile"]["bids"][0]["base_quantity"] == 5
    cropped = viewport(tmp_path, ITEM, Viewport(**kwargs, low=99.5, high=100.5))
    assert not values(cropped).any()
    assert [point[3] for point in cropped["trade_points"]] == [4, 2]


@pytest.mark.integration
def test_peak_spans_two_days_without_filling_unobserved_columns(tmp_path):
    from backend.markets.crypto.model import DAY

    store = FlowStorage(tmp_path)
    store.append(
        ITEM,
        "books",
        [
            book(START, 17),
            book(START + 1000, 3),
            book(START + DAY + 1000, 5),
        ],
    )
    view = Viewport(START, START + 2 * DAY, rows=3, method="maximum")
    result = viewport(tmp_path, ITEM, view)
    bid = values(result)[0, 2]
    assert bid[0] == 17
    assert bid[(DAY + 1000) // view.step] == 5
    assert np.count_nonzero(bid) == 2
    assert result["profile"]["bids"][0]["quantity"] == 5
    with pytest.raises(ValueError, match="two days"):
        Viewport(START, START + 2 * DAY + 1, method="maximum")


@pytest.mark.integration
def test_consolidation_requires_synchronized_compatible_spot_books(tmp_path):
    store = FlowStorage(tmp_path)
    other = Instrument("okx", "spot", "BTC-USDT", "BTC", "USDT", "BTC")
    store.append(ITEM, "books", [book(START + 200, 3), book(START + 5000, 50)])
    store.append(other, "books", [book(START + 600, 4), book(START + 6100, 65)])
    for item in (ITEM, other):
        store.append(item, "trades", [trade("same", START + 100, "sell", 99, 2)])
    view = Viewport(START, START + 10000, rows=3)
    result = viewport(tmp_path, ITEM, view, other=other)
    np.testing.assert_array_equal(values(result)[0, 2], [7, 0])
    assert result["trade_count"] == 2
    assert result["trade_points"][0][3] == 4
    with pytest.raises(ValueError, match="compatible spot"):
        viewport(tmp_path, ITEM, view, other=INSTRUMENTS[2])


@pytest.mark.integration
def test_incremental_replays_and_reports_break_until_next_checkpoint(tmp_path):
    store = FlowStorage(tmp_path)
    recorder = Recorder(store)

    def update(stamp, revision, kind, base, changes):
        return dict(
            instrument=ITEM.id,
            time_ms=stamp,
            event_ms=stamp,
            kind=kind,
            session="fixture",
            generation=1,
            revision=revision,
            base=base,
            changes=changes,
        )

    recorder.publish(
        [
            update(START - 100, 1, "snapshot", None, ([("99", "2")], [("101", "3")])),
            update(START + 300, 2, "update", 1, ([("99", "7")], [])),
            update(START + 5500, 4, "update", 3, ([("99", "9")], [])),
            update(START + 11200, 5, "snapshot", 4, ([("99", "4")], [("101", "3")])),
        ]
    )
    view = Viewport(START, START + 15000, rows=3, recorded=True)
    result = viewport(tmp_path, ITEM, view)
    np.testing.assert_array_equal(values(result)[0, 2], [7, 0, 4])
    assert result["gaps"] == [
        [
            (START + 301) * 1_000_000,
            (START + 11200) * 1_000_000,
            "continuity check failed",
        ]
    ]
    assert not result["trade_points"]


@pytest.mark.integration
def test_recorded_view_only_carries_between_fresh_linked_rows(tmp_path):
    store = FlowStorage(tmp_path)

    def row(offset, revision, kind="update", delay=0, generation=1, **fields):
        stamp = START + offset
        return dict(
            instrument=ITEM.id,
            time_ms=stamp,
            event_ms=stamp - delay,
            kind=kind,
            session="fixture",
            generation=generation,
            revision=revision,
            base=revision - 1,
            sequence=revision,
            first_sequence=revision,
            changes=([(99, revision)], [(101, 2)]),
            **fields,
        )

    Recorder(store).publish(
        [
            row(-200, 1, "snapshot"),
            row(11_000, 2),
            row(16_000, 3, delay=20_000),
            row(22_000, 4),
            row(24_000, 5, "gap", reason="transport_reset"),
            row(32_000, 6, "snapshot", generation=6),
            row(39_999, 7, generation=6, available_ms=START + 40_001),
        ]
    )
    view = Viewport(START, START + 40_000, rows=3, recorded=True)
    result = viewport(tmp_path, ITEM, view)
    np.testing.assert_array_equal(values(result)[0, 2], [1, 1, 2, 0, 4, 0, 6, 0])
    coverage = result["book_coverage"]
    assert coverage["unchanged_columns"] == 2
    assert coverage["observed_columns"] == 3
    assert coverage["unchanged"] == [[START * 1_000_000, (START + 10_000) * 1_000_000]]
    assert result["gaps"] == [
        [
            (START + 11_001) * 1_000_000,
            (START + 22_000) * 1_000_000,
            "stale exchange update",
        ],
        [(START + 22_001) * 1_000_000, (START + 32_000) * 1_000_000, "transport_reset"],
    ]
    assert result["depth"][-1][1] == (START + 32_001) * 1_000_000


@pytest.mark.integration
def test_coarse_sampled_view_exposes_empty_minutes_inside_populated_column(tmp_path):
    base = START // 180_000 * 180_000
    store = FlowStorage(tmp_path)
    store.append(ITEM, "books", [book(base + 100, 1), book(base + 120_100, 2)])
    result = viewport(tmp_path, ITEM, Viewport(base, base + 180_000, columns=1, rows=3))
    assert result["observed_books"] == 1
    assert result["book_coverage"]["observed_minutes"] == 2
    assert result["book_coverage"]["total_minutes"] == 3
    assert result["depth"] == [
        [base * 1_000_000, (base + 60_000) * 1_000_000],
        [(base + 120_000) * 1_000_000, (base + 180_000) * 1_000_000],
    ]


def test_asset_class_requires_underlying_evidence():
    assert history.asset_class("CME", "ES", "FUTURES") == "equities"
    assert history.asset_class("NYMEX", "CL", "FUTURES") == "commodities"
    assert history.asset_class("NASDAQ", "AAPL", "STK") == "equities"
    assert history.asset_class("CBOT", "ZN", "FUTURES") is None


@pytest.mark.parametrize("quotes_first", (False, True))
def test_heatmap_request_survives_a_newer_request_during_preparation(
    tmp_path, monkeypatch, quotes_first
):
    from datetime import date
    from types import SimpleNamespace
    from backend.markets.market_depth import (
        archive_quotes,
        preparation,
        preparation_records,
    )

    reader = SimpleNamespace(revision="test")
    day = date(2026, 10, 16)
    for quotes in (quotes_first, not quotes_first):
        preparation_records.request_heatmap(
            tmp_path, reader, "CME:ESZ6", day, quotes=quotes
        )
    original = preparation_records.requested_heatmap(reader, tmp_path)
    assert original["quotes"]
    calls = []

    def prepare_heatmap(_reader, _state, request):
        calls.append(("depth", request))
        preparation_records.request_heatmap(tmp_path, reader, "CME:NQU6", day)
        return True

    def prepare_quotes(_reader, _state, contract, requested_day):
        calls.append(("quotes", contract, requested_day))
        return True

    monkeypatch.setattr(preparation, "_prepare_requested_heatmap", prepare_heatmap)
    monkeypatch.setattr(archive_quotes, "prepare", prepare_quotes)
    monkeypatch.setattr(
        preparation, "prepare_retained_heatmaps", lambda *_: {"missing": 0}
    )
    monkeypatch.setattr(preparation, "progress", lambda *_a, **_kw: {})
    assert preparation.prepare_scheduled(reader, tmp_path) == {
        "revision": "test",
        "heatmaps": {"missing": 0},
    }
    assert calls == [("depth", original), ("quotes", "CME:ESZ6", day)]
    assert (
        preparation_records.requested_heatmap(reader, tmp_path)["contract"]
        == "CME:NQU6"
    )


def test_scheduled_tile_priority_uses_only_targeted_catalog(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from datetime import date
    from types import SimpleNamespace
    from backend.markets.market_depth import preparation

    contract = "COMEX:GCG7"
    day = date(2026, 12, 10)
    db = SimpleNamespace(execute=lambda _: None)
    reader = SimpleNamespace(
        revision="fixture",
        catalog=lambda: nullcontext(db),
        inventory=lambda: pytest.fail(
            "A prioritized pass must not scan the full inventory"
        ),
    )
    tile = SimpleNamespace(
        key="fixture",
        day=day,
        reason=None,
        path=lambda cache: cache / "fixture",
    )
    (tmp_path / preparation.PRIORITY).write_text(
        '{"selection":"COMEX:GCG7","first":"2026-12-10","last":"2026-12-10"}'
    )

    def plan(_reader, chosen, first, last, *, connection, cache):
        assert (chosen, first, last, connection) == (contract, day, day, db)
        return None, [(tile, {"instrument_type": "FUT@BMD"}, None, [], None)]

    monkeypatch.setattr(preparation.heatmaps, "plan", plan)
    monkeypatch.setattr(preparation, "_prepare_heatmap", lambda *_: True)
    result = preparation.prepare_retained_heatmaps(reader, tmp_path)
    (row,) = result["results"]
    assert (row["contract"], row["date"], row["ready"]) == (contract, str(day), True)
    assert row["seconds"] >= 0
    assert row["error"] is None


@pytest.mark.integration
def test_prepared_latest_matches_raw_with_partial_bins_and_late_files(tmp_path):
    from backend.markets.crypto.flow_api import analytical_connection
    from backend.markets.crypto.model import HOUR
    from backend.markets.market_depth import crypto_tiles

    store = FlowStorage(tmp_path)
    base = START // HOUR * HOUR
    view = Viewport(base + 5003, base + 7 * HOUR + 45_001, rows=3)
    for hour in (base, base + 2 * HOUR, base + 7 * HOUR):
        store.append(
            ITEM,
            "books",
            [
                book(hour + 1000, 1),
                book(hour + 18_000, 2),
                book(hour + 43_000, 3),
                book(hour + 50_000, 4),
            ],
        )
    raw = viewport(tmp_path, ITEM, view)
    with analytical_connection() as con:
        for hour in (base, base + 2 * HOUR, base + 7 * HOUR):
            files = store.files(ITEM.exchange, "books", hour, hour + HOUR)
            crypto_tiles.prepare_tile(con, tmp_path / "state", store, ITEM, hour, files)
    warmed = viewport(tmp_path, ITEM, view)
    assert warmed == raw
    assert raw["profile"]["timestamp_ms"] == base + 7 * HOUR + 43_000
    assert raw["profile"]["bids"][0]["quantity"] == 3
    store.append(ITEM, "books", [book(base + 7 * HOUR + 44_001, 12)])
    assert viewport(tmp_path, ITEM, view)["profile"]["bids"][0]["quantity"] == 12


@pytest.mark.integration
def test_latest_viewport_keeps_explicit_gap_with_or_without_prepared_tiles(tmp_path):
    from backend.markets.crypto.flow_api import analytical_connection
    from backend.markets.crypto.model import HOUR
    from backend.markets.market_depth import crypto_tiles

    store = FlowStorage(tmp_path)
    base = START // HOUR * HOUR
    view = Viewport(base, base + 7 * HOUR)
    gap_minute = base + 120_000
    store.append(
        ITEM,
        "books",
        [
            book(base + 1000, 7),
            dict(time_ms=base + 2000, bids=[], asks=[], status="transport_reset"),
            book(base + 61_000, 4),
            dict(time_ms=gap_minute + 1000, bids=[], asks=[], status="exchange_clock"),
        ],
    )

    narrow = viewport(tmp_path, ITEM, Viewport(base, base + 10_000))
    assert narrow["depth"] == []
    assert narrow["book_coverage"]["observed_minutes"] == 1

    raw = viewport(tmp_path, ITEM, view)
    with analytical_connection() as con:
        files = store.files(ITEM.exchange, "books", base, base + HOUR)
        crypto_tiles.prepare_tile(con, tmp_path / "state", store, ITEM, base, files)
    warmed = viewport(tmp_path, ITEM, view)
    assert warmed == raw
    assert raw["depth"] == [[(base + 60_000) * 1_000_000, gap_minute * 1_000_000]]
    assert raw["book_coverage"]["observed_minutes"] == 2


@pytest.mark.integration
def test_trade_rollups_preserve_native_totals_and_exact_edges(tmp_path):
    from backend.markets.crypto.flow_api import analytical_connection
    from backend.markets.crypto.flow_rollup import BLOCK, cache_folder, summarize
    from backend.markets.crypto.model import HOUR

    store = FlowStorage(tmp_path)
    base = START // HOUR * HOUR
    rows = [
        trade("outside", base + 500, "buy", 100, 40),
        trade("edge", base + 1500, "sell", 100, 2),
        trade("buy", base + BLOCK + 100, "buy", 100, 4),
        {**trade("unknown", base + BLOCK + 200, "sell", 101, 3), "side": None},
    ]
    store.append(ITEM, "trades", rows)
    store.append(ITEM, "trades", rows[-2:])
    with analytical_connection() as con:
        files = store.files(ITEM.exchange, "trades", base, base + HOUR)
        summarize(
            con,
            files,
            ITEM,
            base + BLOCK,
            base + HOUR,
            True,
            cache_folder(tmp_path / "state" / "crypto_flow_rollups", ITEM),
        )
    narrow = viewport(tmp_path, ITEM, Viewport(base + 1000, base + HOUR))
    wide = viewport(tmp_path, ITEM, Viewport(base + 1000, base + 7 * HOUR))
    assert narrow["trade_count"] == wide["trade_count"] == 3
    assert narrow["trade_totals"] == wide["trade_totals"] == [(0, 2), (1, 4), (2, 3)]
    assert sum(point[3] for point in wide["trade_points"]) == 9


@pytest.mark.integration
def test_coverage_index_distinguishes_feeds_and_missing_minutes(tmp_path):
    from datetime import date, datetime, timezone
    from backend.markets.market_depth.crypto_coverage import calendar

    day = datetime(2026, 9, 21, tzinfo=timezone.utc)
    start = int(day.timestamp() * 1000)
    store = FlowStorage(tmp_path)
    store.append(ITEM, "books", [book(start + 5_000, 2), book(start + 125_000, 7)])
    store.append(ITEM, "trades", [trade("print", start + 65_000, "sell", 100, 2)])
    first = calendar(tmp_path, ITEM, date(2026, 9, 1))
    row = first["days"][20]
    assert row["session_status"] == "partial"
    assert row["first_recorded_ns"] == (start + 5000) * 1_000_000
    assert row["feeds"]["books"]["minutes"] == [[0, 1], [2, 3]]
    assert row["feeds"]["trades"]["minutes"] == [[1, 2]]
    assert row["feeds"]["incremental"] is None
    assert first["days"][21]["session_status"] == "no data"
    assert calendar(tmp_path, ITEM, date(2026, 9, 1)) == first


@pytest.mark.integration
def test_coverage_updates_only_appended_batches(tmp_path, monkeypatch):
    from datetime import date, datetime, timezone
    from backend.markets.market_depth import crypto_coverage

    month = date(2026, 9, 1)
    start = int(datetime(2026, 9, 21, tzinfo=timezone.utc).timestamp() * 1000)
    store = FlowStorage(tmp_path)
    store.append(ITEM, "books", [book(start + 3000, 7)])
    crypto_coverage.calendar(tmp_path, ITEM, month)
    store.append(ITEM, "books", [book(start + 125_000, 4)])
    index = crypto_coverage._index
    reads = []

    def measure(con, files, feed, left, exchange):
        reads.extend(files)
        return index(con, files, feed, left, exchange)

    monkeypatch.setattr(crypto_coverage, "_index", measure)
    result = crypto_coverage.calendar(tmp_path, ITEM, month)
    assert len(reads) == 1
    assert result["days"][20]["feeds"]["books"]["minutes"] == [[0, 1], [2, 3]]


@pytest.mark.integration
def test_calendar_serves_only_indexed_batches_and_marks_pending(tmp_path, monkeypatch):
    from datetime import date, datetime, timezone
    from backend.markets.market_depth import crypto_coverage

    month = date(2026, 9, 1)
    start = int(datetime(2026, 9, 21, tzinfo=timezone.utc).timestamp() * 1000)
    store = FlowStorage(tmp_path)
    store.append(ITEM, "books", [book(start + 3000, 7)])
    indexed = crypto_coverage.calendar(tmp_path, ITEM, month)["days"][20]
    store.append(ITEM, "books", [book(start + 125_000, 4)])

    with monkeypatch.context() as patch:

        def unexpected_scan():
            pytest.fail("A calendar read opened an analytical connection")

        patch.setattr(crypto_coverage, "analytical_connection", unexpected_scan)
        preview = crypto_coverage.calendar(tmp_path, ITEM, month, prepared_only=True)
    row = preview["days"][20]
    assert row["index_pending"]
    assert row["feeds"]["books"] == indexed["feeds"]["books"]
    result = crypto_coverage.prepare_requested(
        tmp_path, tmp_path / "state", {ITEM.id: ITEM}
    )
    assert result == {"days": 1, "more": False}
    prepared = crypto_coverage.calendar(tmp_path, ITEM, month, prepared_only=True)
    assert not prepared["days"][20]["index_pending"]
    assert prepared["days"][20]["feeds"]["books"]["minutes"] == [[0, 1], [2, 3]]


@pytest.mark.integration
def test_default_crypto_week_uses_listing_specific_coverage(tmp_path):
    from datetime import date, datetime, timezone

    from backend.markets.crypto.model import DAY
    from backend.markets.market_depth.crypto_coverage import selection_window

    store = FlowStorage(tmp_path)
    other = Instrument(ITEM.exchange, "spot", "OTHER", "OTHER", ITEM.quote, "OTHER")
    store.append(ITEM, "books", [book(START, 17), book(START + 2 * DAY, 3)])
    store.append(other, "books", [book(START + 10 * DAY, 3)])
    now = datetime.fromtimestamp((START + 10 * DAY) / 1000, timezone.utc)

    archive = selection_window(tmp_path, ITEM, now=now)
    assert archive["historical"]
    assert (archive["through"] - archive["from_date"]).days == 6
    assert archive["end_ms"] - archive["start_ms"] == 7 * DAY
    assert [day["session_status"] for day in archive["days"]] == ["partial", "partial"]
    assert archive["days"][-1]["last_recorded_ns"] == (START + 2 * DAY) * 1_000_000

    recent = selection_window(tmp_path, other, now=now)
    assert not recent["historical"]
    assert recent["through"] == now.date()
    assert recent["end_ms"] == START + 10 * DAY
    empty = selection_window(
        tmp_path, ITEM, date(2025, 1, 1), date(2025, 1, 7), now=now
    )
    assert empty["days"] == []


@pytest.mark.integration
def test_default_week_defers_a_day_of_many_small_files(tmp_path):
    from datetime import datetime, timezone

    from backend.markets.crypto.model import DAY
    from backend.markets.market_depth.crypto_coverage import selection_window

    store = FlowStorage(tmp_path)
    store.append(ITEM, "books", [book(START, 17)])
    for minute in range(9):
        store.append(ITEM, "books", [book(START + DAY + minute * 60_000, 17)])
    now = datetime.fromtimestamp((START + DAY) / 1000 + 3600, timezone.utc)
    days = selection_window(tmp_path, ITEM, now=now)["days"]
    assert [day["session_status"] for day in days] == ["partial", "indexing"]


@pytest.mark.integration
def test_default_week_reads_the_index_and_defers_large_scans(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from backend.markets.crypto.model import DAY
    from backend.markets.market_depth import crypto_coverage

    store = FlowStorage(tmp_path)
    for offset in range(3):
        store.append(ITEM, "books", [book(START + offset * DAY, 17)])
    now = datetime.fromtimestamp((START + 2 * DAY) / 1000 + 60, timezone.utc)
    today = now.date()
    exact = crypto_coverage.selection_window(tmp_path, ITEM, now=now)
    assert [day["index_pending"] for day in exact["days"]] == [False] * 3

    # Without an index or allowance, a day is unknown rather than empty.
    monkeypatch.setattr(crypto_coverage, "SCAN_BYTES", 0)
    waiting = crypto_coverage.selection_window(tmp_path, ITEM, now=now)
    assert [day["session_status"] for day in waiting["days"]] == ["indexing"] * 3
    assert waiting["start_ms"] == exact["start_ms"]
    queued = crypto_coverage._request_path(tmp_path / "state", ITEM.exchange)
    assert f'"{today.replace(day=1)}"' in queued.read_text()

    monkeypatch.setattr(
        crypto_coverage,
        "_month_days",
        lambda _: [row["session_date"] for row in exact["days"]],
    )
    crypto_coverage.prepare_requested(tmp_path, tmp_path / "state", {ITEM.id: ITEM})
    assert crypto_coverage.selection_window(tmp_path, ITEM, now=now) == exact

    # New files leave the indexed observations visible.
    store.append(ITEM, "books", [book(START + 2 * DAY + 60_000, 3)])
    latest = crypto_coverage.selection_window(tmp_path, ITEM, now=now)["days"][-1]
    assert latest["index_pending"] and latest["session_status"] == "partial"
    assert latest["last_recorded_ns"] == exact["days"][-1]["last_recorded_ns"]


@pytest.mark.integration
@pytest.mark.parametrize("blocked", (False, True))
def test_scheduled_preparation_records_admission_and_stages(
    tmp_path, monkeypatch, blocked
):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from backend.markets.market_depth import (
        __main__ as cli,
        crypto_coverage,
        crypto_preparation,
        preparation,
        preparation_status,
    )

    monkeypatch.setattr(preparation_status.obs, "log_dir", lambda: tmp_path)
    monkeypatch.delenv("SR_LOG_DISABLE", raising=False)
    monkeypatch.setattr(
        preparation, "_blocking_reason", lambda _: "host load" if blocked else None
    )
    monkeypatch.setattr(preparation, "prepare_retained_heatmaps", lambda *_: {})
    monkeypatch.setattr(preparation, "progress", lambda *_, **__: {})
    monkeypatch.setattr(crypto_preparation, "listings", lambda _: {})
    monkeypatch.setattr(crypto_preparation, "scheduled", lambda *_: {"books": 1})
    monkeypatch.setattr(crypto_coverage, "prepare_requested", lambda *_: None)
    reader = SimpleNamespace(revision="fixture")

    result = cli._prepare_scheduled(reader, tmp_path, tmp_path)
    recorded = [
        (row["action"], row.get("stage", row.get("reason")))
        for row in preparation_status.events(datetime.now(timezone.utc), "fixture")
    ]
    if blocked:
        assert result == {"paused": "host load"}
        assert recorded == [("attempt", None), ("pause", "host load")]
        return
    assert result["crypto"] == {"books": 1}
    assert recorded == [
        ("attempt", None),
        ("admitted", None),
        ("stage", "scheduled"),
        ("stage", "heatmaps"),
        ("stage_end", "heatmaps"),
        ("stage", "inventory"),
        ("stage_end", "inventory"),
        ("stage", "crypto archive"),
        ("stage_end", "crypto archive"),
        ("stage_end", "scheduled"),
    ]


@pytest.mark.parametrize("obstacle", ["research", "load", "stuck", "maintenance"])
def test_scheduled_preparation_waits_for_its_turn(tmp_path, monkeypatch, obstacle):
    from types import SimpleNamespace
    from backend.markets.market_depth import __main__ as cli, depth_archive, preparation

    clock = [0]
    research = preparation.worker(tmp_path / "state")
    if obstacle in ("research", "stuck"):
        assert research.__enter__()
    if obstacle == "maintenance":
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / preparation.BACKFILL_PAUSE).touch()

    def sleep(seconds):
        clock[0] += seconds
        if obstacle == "research" and clock[0] == 60:
            research.__exit__(None, None, None)

    monkeypatch.setattr(preparation, "monotonic", lambda: clock[0])
    monkeypatch.setattr(preparation, "sleep", sleep)
    monkeypatch.setattr(
        preparation,
        "_blocking_reason",
        lambda _: "host load" if obstacle == "load" and clock[0] < 90 else None,
    )
    monkeypatch.setattr(depth_archive, "DepthArchive", lambda **_: None)
    monkeypatch.setattr(preparation, "limit_parallelism", lambda: None)
    monkeypatch.setattr(cli, "_prepare_scheduled", lambda *_: {"ran_at": clock[0]})
    args = SimpleNamespace(
        source="depth_archive",
        action="prepare-scheduled",
        archive_generation=None,
        date=None,
        through=None,
    )
    try:
        result = cli._run_history(args, tmp_path)
    finally:
        if obstacle == "stuck":
            research.__exit__(None, None, None)
    assert (
        result
        == {
            "research": {"ran_at": 60},
            "load": {"ran_at": 90},
            "stuck": {"running": True},
            "maintenance": {"ran_at": 0},
        }[obstacle]
    )
    assert clock[0] == (
        preparation.TURN_WAIT_SECONDS if obstacle == "stuck" else result["ran_at"]
    )


@pytest.mark.parametrize("quiet_after", [60, None])
def test_crypto_stage_waits_out_a_pause_after_futures(
    tmp_path, monkeypatch, quiet_after
):
    from types import SimpleNamespace
    from backend.markets.market_depth import (
        __main__ as cli,
        crypto_coverage,
        crypto_preparation,
        preparation,
    )

    clock, busy = [0], []

    def futures(*_):
        busy.append(True)
        return {"heatmaps": 1}

    def blocker(_):
        if not busy or quiet_after is not None and clock[0] >= quiet_after:
            return None
        return "host load"

    def sleep(seconds):
        clock[0] += seconds

    monkeypatch.setattr(preparation, "monotonic", lambda: clock[0])
    monkeypatch.setattr(preparation, "sleep", sleep)
    monkeypatch.setattr(preparation, "_blocking_reason", blocker)
    monkeypatch.setattr(preparation, "prepare_scheduled", futures)
    monkeypatch.setattr(crypto_preparation, "listings", lambda _: {})
    monkeypatch.setattr(crypto_preparation, "scheduled", lambda *_: {"books": 1})
    monkeypatch.setattr(crypto_coverage, "prepare_requested", lambda *_: {"days": 2})
    result = cli._prepare_scheduled(
        SimpleNamespace(revision="fixture"), tmp_path, tmp_path
    )
    if quiet_after is None:
        assert result == {"heatmaps": 1, "crypto_paused": "host load"}
        assert clock[0] == preparation.QUIET_WAIT_SECONDS
    else:
        assert result == {
            "heatmaps": 1,
            "crypto_calendar": {"days": 2},
            "crypto": {"books": 1},
        }
        assert clock[0] == quiet_after


def test_a_chart_that_cannot_be_drawn_does_not_block_the_backlog(tmp_path, monkeypatch):
    """One empty capture on a viewed date must not hold up every other chart."""
    from datetime import date
    from types import SimpleNamespace
    from backend.markets.market_depth import preparation, preparation_records

    reader = SimpleNamespace(revision="test", stale_ns=0, raw_path=lambda raw: raw)
    day = date(2026, 11, 11)

    def tile(key):
        return SimpleNamespace(
            key=key, day=day, reason=None, path=lambda cache: cache / key
        )

    entries = [
        (tile(key), dict(id=key, alias=key), key, [], None)
        for key in ("empty", "slow", "good")
    ]
    monkeypatch.setattr(
        preparation.heatmaps, "plan", lambda *_a, **_kw: (None, entries)
    )
    attempts = []
    outcomes = dict(
        empty=ValueError("This capture has no priced events in its opening window"),
        slow=TimeoutError("Replay reached its preparation time limit"),
    )

    def prepare_tile(_visual, raw, _tile, _capture, _gaps, _rule, _stale, target, **_):
        attempts.append(raw)
        if raw in outcomes:
            raise outcomes[raw]
        target.mkdir(parents=True)
        (target / "metadata.json").write_text("{}")

    monkeypatch.setattr(preparation.heatmaps, "prepare_tile", prepare_tile)
    monkeypatch.setattr(
        preparation, "prepare_retained_heatmaps", lambda *_: {"missing": 0}
    )
    monkeypatch.setattr(preparation, "progress", lambda *_a, **_kw: {})
    preparation_records.request_heatmap(tmp_path, reader, "NYMEX:CLZ6", day)

    # A chart that only ran out of time keeps its place, so the next run resumes it.
    assert preparation.prepare_scheduled(reader, tmp_path)["heatmap_pending"]
    assert attempts == ["empty", "slow"]
    assert preparation_records.requested_heatmap(reader, tmp_path)

    del outcomes["slow"]
    result = preparation.prepare_scheduled(reader, tmp_path)
    assert result == {"revision": "test", "heatmaps": {"missing": 0}}
    assert attempts == ["empty", "slow", "slow", "good"]
    assert not preparation_records.requested_heatmap(reader, tmp_path)
