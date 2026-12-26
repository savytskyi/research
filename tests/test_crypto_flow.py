from datetime import UTC, datetime
from decimal import Decimal as D
from decimal import Decimal
import json
from random import Random
from threading import Event
from zlib import crc32

import pytest

from backend.markets.crypto import flow_decode, flow_live
from backend.markets.crypto.flow_api import book_metrics, heatmap, research
from backend.markets.crypto.flow_backfill import rest_pages
from backend.markets.crypto.flow_capture import Capture
from backend.markets.crypto.flow_decode import trade
from backend.markets.crypto.flow_storage import FlowStorage
from backend.markets.crypto.model import INSTRUMENTS, Instrument
from backend.markets.crypto.order_book import BookGap, OrderBook, level

ITEM = INSTRUMENTS[0]
T = 1_790_000_000_000


def test_binance_sequence_requires_a_bridging_event_and_previous_sequence():
    book = OrderBook()
    book.binance_snapshot(
        dict(lastUpdateId=101, bids=[["99", "1"]], asks=[["101", "1"]]), 1000
    )
    assert not book.binance_update(dict(U=96, u=100), True)
    assert book.binance_update(dict(U=100, u=102, b=[["99", "2"]], a=[]), True)
    assert book.sample(T)["bids"] == [(Decimal("99"), Decimal("2"))]
    with pytest.raises(BookGap, match="sequence"):
        book.binance_update(dict(U=106, u=107, pu=105), True)

    spot = OrderBook()
    spot.binance_snapshot(dict(lastUpdateId=101, bids=[], asks=[]), 1000)
    with pytest.raises(BookGap, match="sequence"):
        spot.binance_update(dict(U=103, u=103), False)


def test_sample_uses_utc_buckets_without_synthesizing_missing_packets():
    book = OrderBook()
    book.binance_snapshot(
        dict(lastUpdateId=101, bids=[["99", "1"]], asks=[["101", "1"]]), 1000
    )
    assert book.sample(T + 4990)["time_ms"] == T + 4990
    assert book.sample(T + 5010)["time_ms"] == T + 5010
    assert book.sample(T + 9999) is None
    assert book.sample(T + 15_007)["time_ms"] == T + 15_007


@pytest.mark.parametrize("route", ["binance-spot", "kraken-perp"])
def test_book_stream_reconnects_on_sustained_lag(route, monkeypatch, caplog):
    stop = Event()
    capture = Capture()
    item = ITEM
    if route == "kraken-perp":
        item = Instrument("kraken", "perp", "PF_XBTUSD", "BTC", "USD", "PF_XBTUSD")
    capture.set_items([item], {item.id: {"trades": False}})
    elapsed = 0
    # Moderate backlog stays connected. A timely update clears an earlier
    # severe backlog before the final severe run reaches the reconnect deadline.
    late = flow_live.reconnect_delay_ms(route) + 5_000
    transient = [late - 10_000] * 11 + [late] * 4 + [500]
    sustained = [late] * (flow_live.RECONNECT_LAG_SECONDS + 1)
    expected_packets = len(transient) + len(sustained)
    delays = iter(transient + sustained)

    class Socket:
        def send(self, _):
            pass

        def ping(self):
            pass

        def settimeout(self, _):
            pass

        def receive_backlog(self):
            return 64, 32, 16

        def recv_data(self, **_):
            nonlocal elapsed
            elapsed += 1
            if elapsed > expected_packets:
                pytest.fail("The delayed socket was left connected")
            return flow_live.websocket.ABNF.OPCODE_TEXT, b"{}"

        def close(self, **_):
            stop.set()

    monkeypatch.setattr(
        flow_live.websocket, "create_connection", lambda *a, **k: Socket()
    )
    monkeypatch.setattr(flow_live, "enabled", lambda _: True)
    monkeypatch.setattr(flow_live, "monotonic", lambda: elapsed)
    monkeypatch.setattr(flow_live, "now_ms", lambda: T + elapsed * 1_000)
    monkeypatch.setattr(
        flow_live, "decode", lambda *args: T + elapsed * 1_000 - next(delays)
    )

    flow_live.socket_feed(route, capture, stop)

    assert elapsed == expected_packets
    assert capture.transport_states()[route] == "disconnected"
    assert f"Book stream is {late} ms behind" in caplog.text


def test_lagging_kraken_perp_updates_reach_the_reconnect_rule(monkeypatch, caplog):
    """The real decoder must report event times, or the lag rule never runs."""
    item = Instrument("kraken", "perp", "PF_XBTUSD", "BTC", "USD", "PF_XBTUSD")
    capture = Capture()
    capture.set_items([item], {item.id: {"trades": False}})
    stop = Event()
    elapsed = 0

    def packet(kind, bids, asks, checksum):
        event = datetime.fromtimestamp((T + elapsed * 1_000 - 35_000) / 1_000, UTC)
        row = dict(symbol="PF_XBTUSD", bids=bids, asks=asks, checksum=crc32(checksum))
        if kind == "update":
            row["timestamp"] = event.isoformat().replace("+00:00", "Z")
        return dict(channel="book", type=kind, data=[row])

    class Socket:
        def send(self, _):
            pass

        def settimeout(self, _):
            pass

        def receive_backlog(self):
            return 0, 0, 0

        def recv_data(self, **_):
            nonlocal elapsed
            elapsed += 1
            if elapsed > flow_live.RECONNECT_LAG_SECONDS + 2:
                pytest.fail("The delayed socket was left connected")
            if elapsed == 1:
                one = [dict(price="99", qty="1")], [dict(price="100", qty="1")]
                message = packet("snapshot", *one, b"1001991")
            else:
                size = str(elapsed)
                message = packet(
                    "update", [dict(price="99", qty=size)], [], f"100199{size}".encode()
                )
            return flow_live.websocket.ABNF.OPCODE_TEXT, json.dumps(message).encode()

        def close(self, **_):
            stop.set()

    monkeypatch.setattr(
        flow_live.websocket, "create_connection", lambda *a, **k: Socket()
    )
    monkeypatch.setattr(flow_live, "enabled", lambda _: True)
    monkeypatch.setattr(flow_live, "monotonic", lambda: elapsed)
    monkeypatch.setattr(flow_live, "now_ms", lambda: T + elapsed * 1_000)

    flow_live.socket_feed("kraken-perp", capture, stop)

    assert "Book stream is 35000 ms behind" in caplog.text
    assert "kraken-perp" not in capture.book_progress


def test_live_trades_keep_their_receipt_time_and_snapshots_do_not():
    item = Instrument("kraken", "perp", "PF_XBTUSD", "BTC", "USD", "PF_XBTUSD")
    capture = Capture()
    capture.set_items([item], {item.id: {"trades": True, "book": False}})
    row = dict(
        symbol=item.stream_symbol, trade_id=7, timestamp="2026-12-24T00:00:00.000Z",
        side="buy", price="100", qty="1",
    )  # fmt: skip
    for kind in ("snapshot", "update"):
        flow_decode.decode(
            "kraken-perp",
            dict(channel="trade", type=kind, data=[dict(row, trade_id=kind)]),
            {item.stream_symbol: (item, True, False)},
            {},
            None,
            capture,
            T,
        )
    queued = capture.pending[item.exchange].queue
    assert [trade.get("received_ms") for _, _, trade in queued] == [None, T]


def test_hyperliquid_snapshot_keeps_event_separate_from_local_receipt():
    item = Instrument("hyperliquid", "perp", "BTC", "BTC", "USD", "BTC")
    capture = Capture()
    capture.set_items([item], {item.id: {"trades": False}}, tracked={item.id})
    event = T - flow_decode.MAX_EVENT_DELAY_MS - 1
    message = dict(
        channel="l2Book",
        data=dict(
            coin="BTC",
            time=event,
            levels=[[dict(px="99", sz="1")], [dict(px="101", sz="1")]],
        ),
    )
    assert (
        flow_decode.decode(
            "hyperliquid",
            message,
            {"BTC": (item, False, True)},
            {},
            None,
            capture,
            T,
        )
        == event
    )
    book = capture.validated[item.id]
    assert (book.event, book.received) == (event, T)
    assert capture.pending == {}


def test_kraken_checksum_matches_the_digits_of_every_level_after_any_update():
    rng = Random(7)
    book = OrderBook()
    sides = {"bids": {}, "asks": {}}
    for step in range(400):
        change = {"bids": [], "asks": []}
        for side, base in (("bids", 90), ("asks", 100)):
            for _ in range(12 if step == 0 else rng.randrange(1, 3)):
                price = base + rng.randrange(10)
                # Equal numbers written with other digits have another checksum.
                size = "1" + "0" * rng.randrange(4)
                size = f"{size}.{'0' * rng.randrange(1, 4)}"
                if len(sides[side]) > 2 and rng.random() < 0.3:
                    size = "0"
                change[side].append(dict(price=str(price), qty=size))
                if size == "0":
                    sides[side].pop(price, None)
                else:
                    sides[side][price] = size
        levels = [(p, sides["asks"][p]) for p in sorted(sides["asks"])]
        levels += [(p, sides["bids"][p]) for p in sorted(sides["bids"], reverse=True)]
        digits = "".join(f"{p}{q.replace('.', '')}" for p, q in levels)
        book.kraken_update(change | {"checksum": crc32(digits.encode())}, step == 0)


def test_kraken_checksum_keeps_precision_and_validates_removals():
    book = OrderBook()
    book.kraken_update(
        dict(
            asks=[dict(price="101.0", qty="0.1000")],
            bids=[dict(price="99.0", qty="2.000")],
            checksum=crc32(b"101010009902000"),
        ),
        True,
    )
    book.kraken_update(
        dict(bids=[dict(price="99.0", qty="0")], checksum=crc32(b"10101000")), False
    )
    assert not book.bids
    with pytest.raises(BookGap, match="checksum"):
        book.kraken_update(
            dict(asks=[dict(price="101.0", qty="0.2000")], checksum=0), False
        )


def test_kraken_trims_after_applying_all_levels_in_a_packet():
    book = OrderBook(track_levels=True, record_changes=True)
    book.kraken_update(
        dict(
            asks=[dict(price="101", qty="1"), dict(price="102", qty="1")],
            bids=[dict(price="99", qty="1"), dict(price="98", qty="1")],
            checksum=crc32(b"10111021991981"),
        ),
        True,
        depth=2,
    )
    prior_id = book.level_ids[0][D("99")]
    book.kraken_update(
        dict(
            bids=[
                dict(price="97", qty="2"),
                dict(price="99", qty="3"),
                dict(price="98", qty="0"),
                dict(price="100", qty="1"),
            ],
            checksum=crc32(b"101110211001993"),
        ),
        False,
        depth=2,
    )
    assert book.top() == (
        [(D("100"), D("1")), (D("99"), D("3"))],
        [(D("101"), D("1")), (D("102"), D("1"))],
    )
    assert book.changes[0] == {
        D("97"): None,
        D("98"): None,
        D("99"): D("3"),
        D("100"): D("1"),
    }
    assert book.level_ids[0][D("99")] == prior_id


def test_watchlist_can_enable_trades_and_depth_independently():
    custom = Instrument("binance", "spot", "OTHERUSDT", "OTHER", "USDT", "OTHER")
    cap = Capture()
    cap.set_items(
        [ITEM, custom], {ITEM.id: {"trades": False}, custom.id: {"trades": True}}
    )
    assert cap.routes("binance-spot") == {
        ITEM.symbol: (ITEM, False, True),
        custom.symbol: (custom, True, False),
    }


def test_depth_bands_report_truncation_and_imbalance_only_when_covered():
    book = (
        T,
        [dict(price=99.99, quantity=2), dict(price=99.9, quantity=1)],
        [dict(price=100.01, quantity=1), dict(price=100.1, quantity=2)],
    )
    _, mid, spread, five, _, twenty_five = book_metrics(ITEM, book)
    assert mid == 100
    assert spread == pytest.approx(2)
    assert five == [2, 1, pytest.approx(1 / 3), True, True]
    assert twenty_five == [3, 3, None, False, False]


def test_binance_rest_keeps_same_millisecond_across_pages():
    class API:
        params = []

        def query(self, url, *, params):
            self.params.append(params)
            start = params.get("fromId", 1)
            count = 1000 if len(self.params) == 1 else 1
            return [
                dict(a=i, f=i, l=i, T=T, m=False, p="10", q="1")
                for i in range(start, start + count)
            ]

    api = API()
    pages = list(rest_pages(api, INSTRUMENTS[1], T, T + 60_000))
    assert [len(page) for page in pages] == [1000, 1]
    assert api.params[1]["fromId"] == 1001
    assert pages[1][0]["id"] == "1001"


@pytest.mark.integration
def test_parquet_capture_deduplicates_trade_ids_and_reuses_heatmap(tmp_path):
    store = FlowStorage(tmp_path)
    observed = [trade("one", T, "buy", 100, 4), trade("two", T + 100, "sell", 101, 2)]
    for _ in range(16):
        store.append(ITEM, "trades", observed)
    store.append(INSTRUMENTS[5], "trades", [trade("one", T, "sell", 100, 9)])
    store.append(
        ITEM, "books", [dict(time_ms=T, bids=[level(99.9, 2)], asks=[level(100.1, 1)])]
    )
    store.compact(ITEM.exchange, "2099-01-01")
    assert len(store.files(ITEM.exchange, "trades", T, T + 1000)) == 1
    (market,) = research(tmp_path, ITEM, T, T + 1000)["markets"]
    flow = market["flow"]
    assert flow["count"] == 2
    assert flow["series"][0][3:] == (4, 2, 2, 2)
    assert sum(row[1] + row[2] for row in flow["profile"]) == 6
    assert market["history"][0][1] == 100
    plot = heatmap(tmp_path, ITEM, T - 5000, T + 5000, T - 5000, T + 5000)
    assert plot["columns"] == 2
    assert plot["progress"]["ready"] == 1
    assert len(plot["trades"]) == 2
    assert len(plot["depth"]) == 1


@pytest.mark.integration
def test_order_flow_rollup_reuses_completed_blocks_and_accepts_late_trades(
    tmp_path, monkeypatch
):
    from backend.markets.crypto import flow_rollup

    step = flow_rollup.BLOCK
    start = T // step * step
    end = start + step * 2
    store = FlowStorage(tmp_path)
    store.append(
        ITEM,
        "trades",
        [
            trade("one", start + 5_000, "buy", 100, 4),
            trade("two", end - 15, "sell", 101, 2),
        ],
    )
    cold = research(tmp_path, ITEM, start, end)["markets"][0]["flow"]
    assert cold["count"] == 2
    assert sum(row[1] + row[2] for row in cold["profile"]) == 6

    prepare_prints = flow_rollup.prepare_prints

    def unexpected_raw_read(*args):
        pytest.fail("A cache hit opened raw trades")

    monkeypatch.setattr(flow_rollup, "prepare_prints", unexpected_raw_read)
    warm = research(tmp_path, ITEM, start, end)["markets"][0]["flow"]
    assert warm == cold

    monkeypatch.setattr(flow_rollup, "prepare_prints", prepare_prints)
    store.append(ITEM, "trades", [trade("three", start + 5_001, "buy", 102, 3)])
    refreshed = research(tmp_path, ITEM, start, end)["markets"][0]["flow"]
    assert refreshed["count"] == 3
    assert sum(row[1] + row[2] for row in refreshed["profile"]) == 9


def test_flow_socket_checks_provider_permission_on_timer_even_when_frames_are_busy(
    monkeypatch,
):
    stop = Event()
    capture = Capture()
    capture.set_items([ITEM], {ITEM.id: {"trades": False}})
    elapsed = 0.0
    checks = []

    class Socket:
        def send(self, _):
            pass

        def settimeout(self, _):
            pass

        def receive_backlog(self):
            return 64, 32, 16

        def recv_data(self, **_):
            nonlocal elapsed
            elapsed += 0.01
            if elapsed > 0.55:
                pytest.fail("The socket kept receiving after permission was revoked")
            return flow_live.websocket.ABNF.OPCODE_TEXT, b"{}"

        def close(self, **_):
            stop.set()

    def allowed(_provider):
        checks.append(elapsed)
        return elapsed < 0.25

    monkeypatch.setattr(
        flow_live.websocket, "create_connection", lambda *a, **k: Socket()
    )
    monkeypatch.setattr(flow_live, "enabled", allowed)
    monkeypatch.setattr(flow_live, "monotonic", lambda: elapsed)
    monkeypatch.setattr(flow_live, "decode", lambda *_args: None)

    flow_live.socket_feed("binance-spot", capture, stop)

    assert elapsed == pytest.approx(0.25)
    assert checks == pytest.approx([0.0, 0.0, 0.0, 0.25])


def test_trade_transport_stamps_and_deduplicates_before_archive_queue():
    from backend.markets.crypto.flow_decode import TradeTransport

    transport = TradeTransport("binance-spot")
    first = trade("1", T, "buy", 100, 4)
    other = trade("2", T + 10, "sell", 100, 2)
    assert transport.annotate(ITEM.id, first, T + 100) == {
        **first,
        "received_ms": T + 100,
        "source": "binance-spot",
        "transport_session": transport.session,
        "transport_sequence": 1,
    }
    assert transport.annotate(ITEM.id, first, T + 101) is None
    assert transport.annotate(ITEM.id, other, T + 102)["transport_sequence"] == 2
    new_transport = TradeTransport("binance-spot")
    assert new_transport.annotate(ITEM.id, first, T + 150)["transport_sequence"] == 1
    assert new_transport.session != transport.session


@pytest.mark.integration
def test_trade_archive_evidence_and_compaction_preserve_legacy_nulls(tmp_path):
    import pyarrow.parquet as pq

    from backend.markets.crypto.market_history import trade_evidence

    store = FlowStorage(tmp_path)
    transport = flow_decode.TradeTransport("binance-spot")
    first, second, third = (trade(str(i), T + i, "buy", 100, 4) for i in range(3))
    store.append(ITEM, "trades", [first])
    path = store.files(ITEM.exchange, "trades", T, T + 1000)[0]
    table = (
        pq.ParquetFile(path)
        .read()
        .drop(["received_ms", "source", "transport_session", "transport_sequence"])
    )
    pq.write_table(table, path)
    assert (
        trade_evidence(
            tmp_path,
            dict(exchange=ITEM.exchange, instruments=[ITEM.id], start=T, stop=T + 1000),
        )["status"]
        == "receipt_evidence_missing"
    )
    for _ in range(15):
        store.append(ITEM, "trades", [first])
    live = transport.annotate(ITEM.id, first, T + 42)
    transport.annotate(ITEM.id, second, T + 43)  # Lost from the recorder queue.
    live_again = transport.annotate(ITEM.id, third, T + 45)
    store.append(ITEM, "trades", [live, live, live_again])
    store.compact(ITEM.exchange, "2099-01-01")
    (path,) = store.files(ITEM.exchange, "trades", T, T + 1000)
    assert pq.ParquetFile(path).read()["received_ms"].null_count == 16
    result = trade_evidence(
        tmp_path,
        dict(exchange=ITEM.exchange, instruments=[ITEM.id], start=T, stop=T + 1000),
    )
    assert result["status"] == "transport_evidence"
    (session,) = result["sessions"]
    assert session["rows"] == session["unique_ids"] == 2
    assert session["sequence_breaks"] == 1
    assert session["first_receipt_ms"] == T + 42
