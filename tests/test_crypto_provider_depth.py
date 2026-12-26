from decimal import Decimal as D

import pytest

from zlib import crc32

from backend.markets.crypto.catalog import binance_rows
from backend.markets.crypto.flow_capture import Capture
from backend.markets.crypto.flow_decode import decode
from backend.markets.crypto.flow_live import FlowSocket
from backend.markets.crypto.flow_routes import (
    KRAKEN_SPOT_BOOK_ROUTES,
    KRAKEN_SPOT_TRADE_ROUTE,
    ROUTES,
    requests_for,
)
from backend.markets.crypto.model import Instrument
from backend.markets.crypto.order_book import BookGap
from backend.markets.crypto.spot_venues import apply, instrument, messages


def listed(venue, base, quote):
    return Instrument(venue, "spot", f"{base}{quote}", base, quote, base)


def test_okx_book_subscription_acknowledgement():
    args = {"channel": "books", "instId": "BTC-USDT"}
    assert list(messages("okx", {"event": "subscribe", "arg": args})) == []
    snapshot = {"prevSeqId": -1, "seqId": 10, "bids": [], "asks": []}
    assert list(
        messages("okx", {"arg": args, "action": "snapshot", "data": [snapshot]})
    ) == [("BTC-USDT", True, snapshot)]


def test_extra_venue_snapshots_and_sequence_gaps():
    from backend.markets.crypto.order_book import OrderBook

    state = OrderBook(track_levels=True)
    with pytest.raises(BookGap, match="before snapshot"):
        apply("coinbase", state, False, {})
    apply("coinbase", state, True, {"bids": [["99", "1"]], "asks": [["100", "2"]]})
    apply(
        "coinbase",
        state,
        False,
        {"time": "2026-01-01T00:00:00Z", "changes": [["buy", "99", "2"]]},
    )
    assert state.best_quote().bid == D(99)
    bitstamp = OrderBook()
    apply(
        "bitstamp",
        bitstamp,
        True,
        {"microtimestamp": "2000", "bids": [["9", "1"]], "asks": [["10", "1"]]},
    )
    assert not apply(
        "bitstamp", bitstamp, True, {"microtimestamp": "1999", "bids": [], "asks": []}
    )[0]
    assert bitstamp.best_quote().bid == D(9)
    okx = OrderBook()
    apply(
        "okx",
        okx,
        True,
        {
            "prevSeqId": -1,
            "seqId": 10,
            "ts": "1",
            "bids": [["9", "1", "0", "1"]],
            "asks": [["10", "1", "0", "1"]],
        },
    )
    apply(
        "okx",
        okx,
        False,
        {"prevSeqId": 10, "seqId": 5, "ts": "2", "bids": [], "asks": []},
    )
    with pytest.raises(BookGap, match="sequence gap"):
        apply(
            "okx",
            okx,
            False,
            {"prevSeqId": 6, "seqId": 7, "ts": "3", "bids": [], "asks": []},
        )
    aliased = instrument(
        "coinbase",
        dict(
            base_currency="BTC",
            quote_currency="USDC",
            id="BTC-USDC",
            status="online",
            alias_to=["BTC-USD"],
            base_increment=".01",
        ),
    )
    assert aliased.quote == "USDC" and not aliased.active


def test_quarterly_catalog_preserves_units_and_expiry():
    class Client:
        def query(self, url, params=None):
            if url.endswith("/exchangeInfo"):
                template = dict(
                    baseAsset="BTC",
                    quoteAsset="USDT",
                    marginAsset="USDT",
                    status="TRADING",
                    deliveryDate=20000,
                    onboardDate=100,
                    orderTypes=["MARKET"],
                    filters=[
                        dict(
                            filterType="LOT_SIZE",
                            stepSize=".001",
                            maxQty="100",
                            minQty=".001",
                        )
                    ],
                )
                return {
                    "symbols": [
                        dict(template, symbol="BTCUSDT", contractType="PERPETUAL"),
                        dict(
                            template,
                            symbol="BTCUSDT_261225",
                            contractType="CURRENT_QUARTER",
                        ),
                    ]
                }
            return []

    items, _ = binance_rows(Client(), "usd-m", True)
    perp, dated = items
    assert perp.market == "perp"
    assert dated.market == "future" and dated.specs["expiry"] == 20000
    assert dated.volume_unit == "BTC" and dated.quote == "USDT"


def test_extra_kraken_books_use_shallow_subscriptions_without_duplication():
    existing = listed("kraken", "BTC", "USDT")
    extra = listed("kraken", "ETH", "USDT")
    capture = Capture()
    capture.set_items(
        (existing, extra), {existing.id: {"book": True, "trades": True}}, (extra.id,)
    )
    requests = []
    for route in (*KRAKEN_SPOT_BOOK_ROUTES, KRAKEN_SPOT_TRADE_ROUTE):
        items, depths = capture.flow_subscriptions(route)
        requests.extend(requests_for(route, items, depths))
    assert sorted(
        (row["params"]["symbol"], row["params"].get("depth", 0)) for row in requests
    ) == sorted(
        [
            ([existing.stream_symbol], 0),
            ([existing.stream_symbol], 100),
            ([extra.stream_symbol], 10),
        ]
    )


def test_kraken_perpetual_trades_keep_their_own_socket():
    item = Instrument("kraken", "perp", "PF_XBTUSD", "BTC", "USD", "PF_XBTUSD")
    capture = Capture()
    capture.set_items((item,), {item.id: {"book": True, "trades": True}})
    subscribed = {}
    for route in ROUTES:
        items, depths = capture.flow_subscriptions(route)
        for row in requests_for(route, items, depths) if items else ():
            assert row["params"]["asset_class"] == "derivatives"
            subscribed.setdefault(route, []).append(row["params"]["channel"])
    assert subscribed == {"kraken-perp": ["book"], "kraken-perp-trades": ["trade"]}


def test_delayed_kraken_update_preserves_validation_without_archiving():
    item = listed("kraken", "ETH", "USDT")
    capture = Capture()
    capture.set_items((item,), {}, (item.id,))
    items, depths = capture.flow_subscriptions("kraken-spot")
    books = {}
    row = {
        "symbol": item.stream_symbol,
        "timestamp": "2026-01-01T00:00:00Z",
        "checksum": crc32(b"1001991"),
        "bids": [{"price": "99", "qty": "1"}],
        "asks": [{"price": "100", "qty": "1"}],
    }
    received = 1767225620000
    decode(
        "kraken-spot",
        {"channel": "book", "type": "snapshot", "data": [row]},
        items,
        books,
        None,
        capture,
        received,
        depths,
    )
    assert (
        capture.validated_view({item.id}, lambda *_: None)[0][item.id].event
        == received - 20_000
    )
    assert capture.books == {}
    row["timestamp"] = "2026-01-01T00:00:20Z"
    assert (
        decode(
            "kraken-spot",
            {"channel": "book", "type": "update", "data": [row]},
            items,
            books,
            None,
            capture,
            received,
            depths,
        )
        == received
    )
    assert (
        capture.validated_view({item.id}, lambda *_: None)[0][item.id].event == received
    )
    assert capture.books[item.id]["time_ms"] == received


def test_kraken_perpetual_clock_failure_keeps_book_for_scanner_but_marks_sample_gap():
    item = Instrument("kraken", "perp", "PF_XBTUSD", "BTC", "USD", "PF_XBTUSD")
    capture = Capture()
    capture.set_items((item,), {item.id: {"trades": False}}, (item.id,))
    items, depths = capture.flow_subscriptions("kraken-perp")
    books = {}
    received = 1767225620000
    row = {
        "symbol": item.stream_symbol,
        "timestamp": "2026-01-01T00:00:20Z",
        "checksum": crc32(b"1001991"),
        "bids": [{"price": "99", "qty": "1"}],
        "asks": [{"price": "100", "qty": "1"}],
    }
    for kind, stamp, timestamp in (
        ("snapshot", received, "2026-01-01T00:00:20Z"),
        ("update", received + 5_000, "2026-01-01T00:00:00Z"),
    ):
        decode(
            "kraken-perp",
            {"channel": "book", "type": kind, "data": [dict(row, timestamp=timestamp)]},
            items,
            books,
            None,
            capture,
            stamp,
            depths,
        )
    view = capture.validated_view({item.id}, lambda *_: None)[0][item.id]
    assert (view.received, view.event) == (received + 5_000, received - 20_000)
    assert item.id not in capture.books
    queue = capture.pending["kraken"]
    assert queue.get_nowait()[2]["status"] == "collector_started"
    assert queue.get_nowait()[2]["status"] == "sample"
    assert queue.get_nowait()[2]["status"] == "exchange_clock"
    assert queue.empty()


def test_flow_socket_reuses_tls_reads(monkeypatch):
    from websocket import WebSocket

    frames = iter((b"abcdefgh", b"ijkl"))
    reads = []

    def read(_socket, size):
        reads.append(size)
        return next(frames)

    monkeypatch.setattr(WebSocket, "_recv", read)
    connection = FlowSocket()
    assert connection._recv(2) == b"ab"
    assert connection._recv(3) == b"cde"
    assert connection._recv(5) == b"fgh"
    assert connection._recv(4) == b"ijkl"
    assert reads == [16_384, 16_384]


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 130, 4096])
def test_flow_socket_reads_the_same_messages_as_the_library(monkeypatch, chunk):
    from websocket import ABNF, WebSocket

    def frame(opcode, body, fin=1):
        size = len(body)
        if size < 126:
            length = bytes([size])
        elif size <= 0xFFFF:
            length = b"\x7e" + size.to_bytes(2)
        else:
            length = b"\x7f" + size.to_bytes(8)
        return bytes([fin << 7 | opcode]) + length + body

    text, more = ABNF.OPCODE_TEXT, ABNF.OPCODE_CONT
    stream = b"".join(
        (
            frame(text, b"{}"),
            frame(text, b""),
            frame(text, b"a" * 125) + frame(text, b"b" * 126),
            frame(ABNF.OPCODE_PONG, b"pong"),
            # A control message may arrive between the parts of a split message.
            frame(text, b"first ", fin=0),
            frame(ABNF.OPCODE_PONG, b""),
            frame(more, b"second"),
            frame(ABNF.OPCODE_BINARY, b"\x00\xff"),
            frame(text, b"c" * 70_000),
            frame(text, b"last"),
        )
    )

    def messages(kind):
        parts = iter(
            [stream[i : i + chunk] for i in range(0, len(stream), chunk)]
            + [TimeoutError()]
        )
        pending = b""

        def read(_socket, size):
            nonlocal pending
            if not pending:
                pending = next(parts)
                if isinstance(pending, Exception):
                    raise pending
            data, pending = pending[:size], pending[size:]
            return data

        monkeypatch.setattr(WebSocket, "_recv", read)
        connection, received = kind(skip_utf8_validation=True), []
        with pytest.raises(TimeoutError):
            while True:
                received.append(connection.recv_data(control_frame=True))
        return received

    expected = messages(WebSocket)
    assert len(expected) == 10
    assert messages(FlowSocket) == expected


def test_kraken_lease_changes_keep_existing_book_shard_ownership():
    regular = listed("kraken", "ETH", "USD")
    extra = listed("kraken", "BTC", "USDT")
    capture = Capture()

    def routes(tracked):
        capture.set_items((regular, extra), {regular.id: {"book": True}}, tracked)
        return {
            symbol: route
            for route in KRAKEN_SPOT_BOOK_ROUTES
            for symbol in capture.flow_subscriptions(route)[0]
        }

    initial = routes(())
    with_lease = routes((extra.id,))
    assert len(with_lease) == 2
    assert with_lease[regular.stream_symbol] == initial[regular.stream_symbol]
    assert routes(()) == initial
    assert routes((extra.id,)) == with_lease
