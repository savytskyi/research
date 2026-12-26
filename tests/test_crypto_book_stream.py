import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Event

import pytest

from backend.markets.crypto.book_source import BookSource
from backend.markets.crypto.book_stream import serve_books
from backend.markets.crypto.flow_capture import Capture
from backend.markets.crypto.live import LiveState
from backend.markets.crypto.model import Instrument
from backend.markets.crypto.order_book import OrderBook


def test_extra_catalog_refresh_follows_saved_books_without_plugin_lease():
    source = BookSource(Capture(), LiveState(), None, Event())
    assert not source.active_venue("okx")
    settings = {"okx:spot:BTC-USDT": {"book": True, "trades": False}}
    source.update_catalog({}, settings)
    assert source.active_venue("okx")
    assert not source.active_venue("coinbase")
    source.update_catalog({}, {"okx:spot:BTC-USDT": {"book": False}})
    assert not source.active_venue("okx")


@pytest.mark.integration
def test_validated_book_stream_reuses_live_depth_and_releases_selection():
    item = Instrument("binance", "spot", "ABCUSDT", "ABC", "USDT", "ABC")
    capture = Capture()
    changed = Event()
    source = BookSource(capture, LiveState(), None, changed)
    settings = {item.id: {"book": True}}
    source.update_catalog({item.id: item}, settings)

    with TemporaryDirectory(prefix="sr-books-", dir="/tmp") as directory:
        check_stream(Path(directory) / "feed", source, capture, item, settings, changed)


def check_stream(path, source, capture, item, settings, changed):
    with (
        serve_books(path, source),
        socket.socket(socket.AF_UNIX) as client,
    ):
        client.settimeout(2)
        client.connect(str(path))
        with client.makefile("rb") as stream:

            def request(op, **params):
                client.sendall(
                    json.dumps({"version": 1, "op": op, **params}).encode() + b"\n"
                )
                return json.loads(stream.readline())

            assert source.regular_books == (item.id,)
            assert request("subscribe", books=[item.id]) == {}
            plans, taps = source.plans()
            capture.set_items((item,), settings, plans["books"], taps)
            assert len(capture.routes("binance-spot")) == 1

            order_book = OrderBook(track_levels=True)
            with order_book.lock:
                order_book.apply([("99", "2")], [("100", "3")], snapshot=True)
                capture.record_validated(
                    item, order_book, 1000, 1000, True, "binance-spot"
                )
            first = request("view", timing=True)
            assert first["collector_timing_ms"].keys() == {
                "view",
                "patch_and_event_delivery",
            }
            assert first["books"][item.id][:4] == [
                [["99", "2"]],
                [["100", "3"]],
                1000,
                1000,
            ]
            assert all(first["books"][item.id][i] for i in (7, 8, 9))
            assert first["subscribed"] == [item.id]

            capture.confirm_book_progress("binance-spot", 1100, 1100)
            second = request("view")
            assert second["books"] == {} and second["confirmed"] == {item.id: 1100}

            with order_book.lock:
                order_book.apply([("99", "4")], [], snapshot=False)
                capture.record_validated(
                    item, order_book, 1200, 1200, False, "binance-spot"
                )
            delta = request("view")["books"][item.id]
            assert delta["base"] == first["books"][item.id][4]
            assert delta["bids"][0][:3] == [0, "99", "4"]
            assert delta["asks"] == []

            with order_book.lock:
                order_book.apply([("98", "3")], [], snapshot=False)
                capture.record_validated(
                    item, order_book, 1250, 1250, False, "binance-spot"
                )
            price_changes = request("view", pricePatches=True)["books"][item.id]
            assert price_changes["base"] == delta["revision"]
            assert price_changes["bids"]["updated"][0][1:] == ["98", "3"]
            assert price_changes["bids"]["removed"] == []

            capture.transport("binance-spot", "disconnected")
            capture.invalidate({item.stream_symbol: (item, False, True)})
            third = request("view")
            assert third["removed"] == [item.id] and third["confirmed"] == {}
            changed.clear()
        client.shutdown(socket.SHUT_RDWR)
        assert changed.wait(2)
        assert source.plans()[0]["books"] == {}
        capture.set_items((item,), settings)
        assert len(capture.routes("binance-spot")) == 1


def test_binance_bootstrap_buffers_deltas_until_rest_snapshot_is_ready():
    from concurrent.futures import Future

    from backend.markets.crypto.flow_decode import BinanceBootstrap

    class Executor:
        def submit(self, *_):
            return snapshot

    item = Instrument("binance", "spot", "ABCUSDT", "ABC", "USDT", "ABC")
    snapshot = Future()
    state = OrderBook()
    bootstrap = BinanceBootstrap(Executor(), None)
    assert not bootstrap.prepare(
        item, {"U": 5, "u": 5, "b": [["99", "2"]], "a": []}, state
    )
    assert not state.initialized

    snapshot.set_result(
        {"lastUpdateId": 4, "bids": [["99", "1"]], "asks": [["100", "3"]]}
    )
    assert bootstrap.prepare(
        item, {"U": 6, "u": 6, "b": [], "a": [["100", "4"]]}, state
    )
    assert state.sequence == 6
    assert state.top() == ([(99, 2)], [(100, 4)])


def test_a_throttled_snapshot_delays_only_its_book(monkeypatch):
    from concurrent.futures import Future

    from backend.markets.crypto import flow_decode
    from backend.markets.crypto.http import Throttled

    requested = []

    class Executor:
        def submit(self, *_):
            future = Future()
            future.set_exception(Throttled("HTTP 429", "120"))
            requested.append(future)
            return future

    clock = [1000.0]
    monkeypatch.setattr(flow_decode, "monotonic", lambda: clock[0])
    item = Instrument("binance", "spot", "ABCUSDT", "ABC", "USDT", "ABC")
    packet = {"U": 5, "u": 5, "b": [["99", "2"]], "a": []}
    bootstrap = flow_decode.BinanceBootstrap(Executor(), None)
    state = OrderBook()
    assert not bootstrap.prepare(item, packet, state)
    clock[0] += 119
    assert not bootstrap.prepare(item, packet, state)
    assert len(requested) == 1
    clock[0] += 2
    assert not bootstrap.prepare(item, packet, state)
    assert len(requested) == 2

    # A valid book keeps its levels when the wider snapshot is refused.
    valid = OrderBook()
    levels = dict(bids=[["99", "1"]], asks=[["100", "1"]])
    valid.binance_snapshot(dict(lastUpdateId=4, **levels), 1)
    monkeypatch.setattr(OrderBook, "binance_thin", lambda self: True)
    other = Instrument("binance", "spot", "XYZUSDT", "XYZ", "USDT", "XYZ")
    assert not bootstrap.refresh(other, packet, valid)
    assert valid.initialized and bootstrap.refresh_at[other.id] == clock[0] + 120


def test_binance_book_widens_from_a_new_snapshot_without_a_gap(monkeypatch):
    from concurrent.futures import Future

    from backend.markets.crypto import flow_decode, order_book
    from backend.markets.crypto.flow_decode import BinanceBootstrap

    class Executor:
        def submit(self, *_):
            requests.append(Future())
            return requests[-1]

    monkeypatch.setattr(order_book, "DEPTH", 2)
    monkeypatch.setattr(order_book, "REFRESH", 4)
    monkeypatch.setattr(flow_decode, "REFRESH_SECONDS", 0)
    monkeypatch.setattr(flow_decode, "SNAPSHOT_LEVELS", 6)
    item = Instrument("binance", "spot", "ABCUSDT", "ABC", "USDT", "ABC")
    requests = []
    levels = lambda prices: [[str(price), "1"] for price in prices]
    state = OrderBook()
    state.binance_snapshot(
        dict(
            lastUpdateId=10,
            bids=levels(range(99, 93, -1)),
            asks=levels(range(100, 106)),
        ),
        6,
    )
    bootstrap = BinanceBootstrap(Executor(), None)

    def update(sequence, bids=(), asks=()):
        row = dict(U=sequence, u=sequence, b=list(bids), a=list(asks))
        assert state.binance_update(row, False)
        return bootstrap.refresh(item, row, state)

    assert not update(11, asks=[["100", "0"], ["101", "0"]]) and not requests
    # Three asks are left inside the snapshot's range, so a wider one is requested.
    assert not update(12, asks=[["102", "0"]]) and len(requests) == 1
    assert not update(13, asks=[["107", "5"]])
    assert state.top()[1] == [(103, 1), (104, 1), (105, 1)]

    # A snapshot older than the buffered updates cannot be bridged and changes nothing.
    requests[0].set_result(dict(lastUpdateId=10, bids=levels([99]), asks=levels([103])))
    assert not update(14) and state.sequence == 14 and len(state.asks) == 3

    assert not update(15) and len(requests) == 2
    requests[1].set_result(
        dict(
            lastUpdateId=15,
            bids=levels(range(99, 93, -1)),
            asks=levels(range(103, 109)),
        )
    )
    assert update(16, asks=[["103", "4"]])
    assert state.sequence == 16 and state.bounds == (94, 108)
    assert state.top()[1][0] == (103, 4) and len(state.asks) == 6
    assert not state.binance_thin()


def test_binance_gap_drops_a_pending_wider_snapshot():
    from concurrent.futures import Future

    from backend.markets.crypto.flow_decode import BinanceBootstrap

    class Executor:
        def submit(self, *_):
            return Future()

    item = Instrument("binance", "spot", "ABCUSDT", "ABC", "USDT", "ABC")
    state = OrderBook()
    state.binance_snapshot(
        dict(lastUpdateId=1, bids=[["99", "1"]], asks=[["100", "1"]]), 1
    )
    bootstrap = BinanceBootstrap(Executor(), None)
    assert not bootstrap.refresh(item, dict(U=2, u=2, b=[], a=[]), state)
    assert item.id in bootstrap.pending
    bootstrap.forget(item)
    assert not bootstrap.pending


@pytest.mark.integration
def test_worker_socket_serves_regular_depth_without_leases():
    item = Instrument("binance", "spot", "ABCUSDT", "ABC", "USDT", "ABC")
    capture = Capture()
    source = BookSource(capture, LiveState(), None, Event())
    capture.set_items((item,), {item.id: {"book": True}})
    order_book = OrderBook()
    order_book.apply([("99", "2")], [("100", "3")], snapshot=True)
    capture.transport("binance-spot", "connected")
    capture.record_validated(item, order_book, 1000, 1000, True, "binance-spot")
    with TemporaryDirectory(prefix="sr-books-", dir="/tmp") as directory:
        path = Path(directory) / "feed"
        with (
            serve_books(path, source),
            socket.socket(socket.AF_UNIX) as client,
        ):
            client.settimeout(2)
            client.connect(str(path))
            with client.makefile("rb") as stream:
                client.sendall(
                    json.dumps(
                        {"version": 1, "op": "regular-depth", "instruments": [item.id]}
                    ).encode()
                    + b"\n"
                )
                view = json.loads(stream.readline())
                assert view["books"][item.id] == [
                    1000,
                    1000,
                    None,
                    [["99", "2"]],
                    [["100", "3"]],
                ]
                client.sendall(b'{"version":1,"op":"catalog"}\n')
                assert stream.readline() == b""
    assert not source.leases
