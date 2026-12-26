"""Process isolation of the crypto collector: ownership, joined views and supervision."""

from contextlib import ExitStack, contextmanager
from dataclasses import replace
import json
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace


from backend.markets.crypto import (
    collector,
    flow_capture,
    flow_decode,
    flow_routes,
    gateway,
)
from backend.markets.crypto.book_source import BookSource
from backend.markets.crypto.book_stream import BookStreamHandler, serve_books
from backend.markets.crypto.catalog import FLOW_IDS
from backend.markets.crypto.continuous_books import Recorder
from backend.markets.crypto.flow_capture import Capture
from backend.markets.crypto.flow_routes import regular_flow_items
from backend.markets.crypto.gateway import GatewayServer, Publications
from backend.markets.crypto.live import LiveState
from backend.markets.crypto.model import Instrument
from backend.markets.crypto.order_book import OrderBook
from backend.markets.crypto.streams import URLS
from backend.markets.crypto.workers import WORKERS, owner, route_owner

BINANCE = Instrument("binance", "spot", "BTCUSDT", "BTC", "USDT", "BTC")
KRAKEN = Instrument(
    "kraken", "spot", "XBTUSDT", "BTC", "USDT", "BTC", ws_symbol="BTC/USDT"
)
HYPER = Instrument("hyperliquid", "perp", "BTC", "BTC", "USD", "BTC", "BTC")
ROUTE = {"binance": "binance-spot", "kraken": "kraken-spot"}


def test_every_route_and_listing_belongs_to_one_worker():
    routes = {*URLS, *flow_routes.ROUTES}
    assert {route_owner(route) for route in routes} == set(WORKERS)
    for item, route in (
        (BINANCE, "binance-spot"),
        (KRAKEN, "kraken-spot-trades"),
        (HYPER, "hyperliquid"),
    ):
        assert owner(item.id) == route_owner(route)
    assert owner("kraken:perp:PF_XBTUSD") == route_owner("kraken-trades")
    assert owner("okx:spot:BTC-USDT") == route_owner("okx")


def test_recorded_pilot_listings_collect_books_and_trades_by_default():
    listings = [
        Instrument(*key.split(":", 2), "BTC", "USDT", "BTC") for key in FLOW_IDS
    ]
    regular = regular_flow_items(listings, {})
    assert Recorder.instruments <= regular.keys()
    assert flow_decode.TRADE_EVIDENCE_IDS <= regular.keys()
    assert all(regular[key][1:] == (True, True) for key in Recorder.instruments)


def test_kraken_flow_limit_counts_both_markets_before_the_split():
    listings = [
        Instrument("kraken", market, f"{index:02}", "BTC", "USD", "BTC")
        for market in ("perp", "spot")
        for index in range(20)
    ]
    settings = {item.id: {"book": True} for item in listings}
    kept = 0
    for worker in ("kraken-spot", "kraken-perp"):
        capture = Capture(owns=lambda key, worker=worker: owner(key) == worker)
        capture.set_items(listings, settings)
        assert {owner(key) for key in capture.book_ids} <= {worker}
        kept += len(capture.book_ids)
    assert kept == 24


class Feed:
    """One worker's validated books on its own socket."""

    def __init__(self, path, item):
        self.path = path
        self.item = item
        self.route = ROUTE[item.exchange]
        self.capture = Capture()
        self.source = BookSource(self.capture, LiveState(), None, Event())
        self.capture.transport(self.route, "connected")
        self.book = OrderBook(track_levels=True)
        self.sequence = 1000

    def lease(self):
        plans, taps = self.source.plans()
        self.capture.set_items((self.item,), {}, tuple(plans["books"]), taps)

    def update(self, bid, *, snapshot=False):
        self.sequence += 1
        with self.book.lock:
            self.book.apply([(bid, "2")], [("100", "3")], snapshot=snapshot)
            self.capture.record_validated(
                self.item, self.book, self.sequence, self.sequence, snapshot, self.route
            )

    def transports(self):
        return {self.route: "connected"}


class Client:
    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(5)
        self.socket.connect(str(path))
        self.input = self.socket.makefile("rb")

    def send(self, op, **params):
        self.socket.sendall(
            json.dumps(dict(version=1, op=op, **params)).encode() + b"\n"
        )

    def request(self, op, **params):
        self.send(op, **params)
        return json.loads(self.input.readline())

    def close(self):
        self.input.close()
        self.socket.close()


@contextmanager
def joined_feeds(plugins=True):
    with (
        TemporaryDirectory(prefix="sr-books-", dir="/tmp") as directory,
        ExitStack() as stack,
    ):
        root = Path(directory)
        feeds = {
            "binance": Feed(root / "binance", BINANCE),
            "kraken-spot": Feed(root / "kraken-spot", KRAKEN),
        }
        servers = {name: stack.enter_context(ExitStack()) for name in feeds}
        for name, feed in feeds.items():
            servers[name].enter_context(serve_books(feed.path, feed.source))
        source = BookSource(None, None, None, Event())
        source.update_catalog({i.id: i for i in (BINANCE, KRAKEN)}, {})
        publications = Publications()
        stack.enter_context(
            serve_books(
                root / "feed",
                source,
                GatewayServer,
                workers=feeds,
                publications=publications,
                plugins=plugins,
            )
        )
        client = Client(root / "feed")
        stack.callback(client.close)
        yield SimpleNamespace(
            feeds=feeds,
            servers=servers,
            client=client,
            publications=publications,
            source=source,
        )


def subscribe(joined, **params):
    assert len(joined.client.request("catalog")["listings"]) == 2
    ids = [BINANCE.id, KRAKEN.id]
    assert joined.client.request("subscribe", books=ids, **params) == {}
    for feed in joined.feeds.values():
        feed.lease()
        feed.update("99", snapshot=True)


def test_joined_view_matches_the_single_process_protocol():
    with joined_feeds() as joined:
        subscribe(joined)
        first = joined.client.request("view", pricePatches=True, timing=True)
        assert first["books"].keys() == {BINANCE.id, KRAKEN.id}
        assert first["books"][KRAKEN.id][:2] == [[["99", "2"]], [["100", "3"]]]
        assert first["subscribed"] == [BINANCE.id, KRAKEN.id]
        assert first["transports"]["kraken-spot"] == "connected"
        assert first["coverage"][KRAKEN.id] == {"feed": "full", "levels": 10}
        assert {"stamp", "revision", "marks", "confirmed", "removed", "overflow"} <= (
            first.keys()
        )
        joined.feeds["binance"].update("98")
        second = joined.client.request("view", pricePatches=True)
        assert second["books"].keys() == {BINANCE.id}
        assert second["books"][BINANCE.id]["base"] == first["books"][BINANCE.id][4]
        assert second["stamp"] >= first["stamp"]

        depth = joined.client.request("regular-depth", instruments=[KRAKEN.id])
        assert depth["books"][KRAKEN.id][3] == [["99", "2"]] and depth["at"] > 0


def test_a_stopped_worker_removes_only_its_own_books(monkeypatch):
    monkeypatch.setattr(gateway, "RETRY_SECONDS", 0)
    with joined_feeds() as joined:
        subscribe(joined)
        assert len(joined.client.request("view")["books"]) == 2
        # Closing the server ends its connections as a dead process would.
        joined.servers["kraken-spot"].close()
        joined.feeds["kraken-spot"].source.view = lambda _: (_ for _ in ()).throw(
            OSError
        )
        joined.feeds["binance"].update("98")
        view = joined.client.request("view")
        assert view["removed"] == [KRAKEN.id]
        assert view["subscribed"] == [BINANCE.id]
        assert view["books"].keys() == {BINANCE.id}

        feed = joined.feeds["kraken-spot"]
        del feed.source.view
        joined.servers["kraken-spot"].enter_context(serve_books(feed.path, feed.source))
        joined.client.request("view")
        feed.lease()
        feed.update("97", snapshot=True)
        recovered = joined.client.request("view")
        # A new connection starts from a full book, never from a patch.
        assert isinstance(recovered["books"][KRAKEN.id], list)
        assert recovered["subscribed"] == [BINANCE.id, KRAKEN.id]


def test_an_unresponsive_worker_does_not_hold_back_the_others(monkeypatch):
    monkeypatch.setattr(gateway, "VIEW_SECONDS", 0.3)
    release = Event()
    with joined_feeds() as joined:
        subscribe(joined)
        joined.client.request("view")
        original = joined.feeds["kraken-spot"].source.view

        def blocked(owner):
            release.wait(5)
            return original(owner)

        joined.feeds["kraken-spot"].source.view = blocked
        joined.feeds["binance"].update("98")
        started = monotonic()
        view = joined.client.request("view")
        assert monotonic() - started < 1.5
        assert view["books"].keys() == {BINANCE.id}
        assert view["removed"] == [KRAKEN.id]
        # The stuck worker is left alone briefly instead of delaying every view.
        started = monotonic()
        joined.client.request("view")
        assert monotonic() - started < 0.25
        release.set()


def test_a_stalled_worker_does_not_use_up_the_time_of_a_large_reply(monkeypatch):
    def paced(handler, frame):
        # A busy host delivers a large reply in pieces.
        for start in range(0, len(frame), 4096):
            handler.wfile.write(frame[start : start + 4096])
            sleep(0.005)
        return True

    monkeypatch.setattr(BookStreamHandler, "write_frame", paced)
    monkeypatch.setattr(gateway, "VIEW_SECONDS", 0.5)
    release = Event()
    with joined_feeds() as joined:
        subscribe(joined)
        binance, kraken = joined.feeds["binance"], joined.feeds["kraken-spot"]
        with kraken.book.lock:
            kraken.book.apply(
                [(str(99 - i / 1000), "1.23456789") for i in range(1, 1000)], []
            )
        monkeypatch.setitem(flow_capture.BOOK_DEPTHS, "kraken", 1000)
        kraken.update("98.5")
        original = binance.source.view

        def blocked(owner):
            release.wait(5)
            return original(owner)

        binance.source.view = blocked
        view = joined.client.request("view")
        release.set()
        assert view["books"].keys() == {KRAKEN.id}
        assert len(view["books"][KRAKEN.id][0]) == 1000


def test_recorded_events_are_ordered_across_workers():
    with joined_feeds() as joined:
        subscribe(joined, record=True)
        joined.feeds["binance"].sequence = 5000
        joined.feeds["binance"].update("98")
        joined.feeds["kraken-spot"].sequence = 3000
        joined.feeds["kraken-spot"].update("97")
        joined.client.send("view")
        events = []
        while "stamp" not in (frame := json.loads(joined.client.input.readline())):
            events.extend(frame["events"])
        stamps = [event[1] for event in events]
        assert stamps == sorted(stamps) and {3001, 5001} <= set(stamps)
        assert not frame["overflow"]


def test_aggregate_mode_refuses_leases_and_streams_snapshots():
    with joined_feeds(plugins=False) as joined:
        joined.publications.publish("binance", b'{"source":"binance"}\n')
        assert joined.client.request("snapshots") == {"source": "binance"}
        joined.publications.publish("binance", b'{"source":"binance","n":2}\n')
        assert json.loads(joined.client.input.readline())["n"] == 2
    with joined_feeds(plugins=False) as joined:
        joined.client.send("catalog")
        assert joined.client.input.readline() == b""
        assert not joined.source.leases


class ScriptedWorker(collector.Worker):
    script = ""

    def command(self):
        return [sys.executable, "-c", self.script]


@contextmanager
def supervised(script):
    worker = ScriptedWorker("binance", "/tmp", Publications())
    worker.script = script
    stop = Event()
    thread = Thread(target=worker.supervise, args=(stop,), daemon=True)
    thread.start()
    try:
        yield worker
    finally:
        stop.set()
        worker.terminate()
        thread.join(10)
        assert not thread.is_alive()


def until(condition):
    deadline = monotonic() + 15
    while not condition():
        assert monotonic() < deadline
        sleep(0.02)


PUBLISH = """
import json, sys
print(json.dumps({"source": "binance", "live": {"a": 1}, "flow": {}}), flush=True)
print(json.dumps({"health": {"transports": {"binance-spot": "connected"}}}), flush=True)
"""


def test_a_crashed_worker_restarts_and_clears_its_published_state():
    with supervised(PUBLISH + "sys.stdin.readline(); sys.exit(3)") as worker:
        until(lambda: worker.health)
        assert worker.transports()["binance-spot"] == "connected"
        assert worker.transports()["binance-usd"] == "disconnected"
        worker.reload()
        until(lambda: worker.last_exit)
        assert worker.last_exit["code"] == 3
        until(lambda: worker.starts == 2 and worker.health)
        frames = worker.publications.after(0, 1)[1]
        assert json.loads(frames[0])["live"] == {"a": 1}


def test_a_worker_killed_while_writing_restarts():
    partial = 'sys.stdout.write(\'{"health": {"tra\'); sys.stdout.flush(); sys.exit(9)'
    with supervised(PUBLISH + partial) as worker:
        until(lambda: worker.starts >= 2)
        assert worker.last_exit["code"] == 9


def test_a_worker_which_cannot_start_is_tried_again(monkeypatch):
    launch = collector.Worker.launch
    failures = [OSError("Too many processes")]

    def unreliable(worker):
        if failures:
            raise failures.pop()
        launch(worker)

    monkeypatch.setattr(ScriptedWorker, "launch", unreliable, raising=False)
    with supervised(PUBLISH + "sys.stdin.readline()") as worker:
        until(lambda: worker.health)


def test_a_silent_worker_is_killed(monkeypatch):
    with supervised(PUBLISH + "import time; time.sleep(60)") as worker:
        until(lambda: worker.health)
        worker.restart_if_silent()
        assert worker.running()
        monkeypatch.setattr(collector, "SILENT_SECONDS", -1)
        worker.restart_if_silent()
        until(lambda: worker.last_exit)
        monkeypatch.setattr(collector, "SILENT_SECONDS", 60)


def test_a_worker_from_a_newer_protocol_restarts_the_collector():
    with supervised("import sys; sys.exit(78)") as worker:
        until(lambda: worker.outdated)
        assert worker.starts == 1


def hyperliquid_packet(levels, stamp, *, fast=False):
    sides = [
        [{"px": str(100 - i), "sz": "1", "n": 1} for i in range(levels)],
        [{"px": str(101 + i), "sz": "1", "n": 1} for i in range(levels)],
    ]
    data = dict(coin="BTC", time=stamp, levels=sides)
    return dict(channel="l2Book", data=data | ({"fast": True} if fast else {}))


def test_fast_and_full_hyperliquid_books_are_never_combined():
    capture = Capture()
    capture.set_items((HYPER,), {}, (HYPER.id,))
    capture.transport("hyperliquid", "connected")
    items, depths = capture.flow_subscriptions("hyperliquid")
    requests = [
        request["subscription"]
        for request in flow_routes.requests_for("hyperliquid", items, depths)
        if request["subscription"]["type"] == "l2Book"
    ]
    assert requests == [
        {"type": "l2Book", "coin": "BTC"},
        {"type": "l2Book", "coin": "BTC", "fast": True},
    ]
    books = {}

    def feed(levels, stamp, **options):
        flow_decode.decode(
            "hyperliquid",
            hyperliquid_packet(levels, stamp, **options),
            items,
            books,
            None,
            capture,
            stamp,
        )

    def view(**options):
        ids = frozenset((HYPER.id,))
        return capture.validated_view(ids, lambda *_: None, lambda: 0, **options)[0][
            HYPER.id
        ]

    feed(20, 1_000_000)
    assert len(view().bids) == 20
    assert capture.coverage({HYPER.id})[HYPER.id] == {"feed": "full", "levels": 20}
    feed(5, 1_000_500, fast=True)
    fast, full = view(), view(regular=True)
    assert (len(fast.bids), fast.event) == (5, 1_000_500)
    assert (len(full.bids), full.event) == (20, 1_000_000)
    assert fast.generation != full.generation
    assert capture.coverage({HYPER.id})[HYPER.id] == {"feed": "fast", "levels": 5}
    # Recording and the archive sample come from the full book only.
    assert len(capture.books[HYPER.id]["bids"]) == 20

    # A quiet fast feed gives way to the full book, and returns when it recovers.
    feed(20, 1_004_000)
    assert (len(view().bids), view().event) == (20, 1_004_000)
    assert capture.coverage({HYPER.id})[HYPER.id]["feed"] == "full"
    feed(5, 1_004_500, fast=True)
    assert len(view().bids) == 5

    capture.set_items((HYPER,), {}, ())
    feed(5, 1_005_000, fast=True)
    assert capture.fast == {}


def plan(*entries, depths=None):
    return {
        item.stream_symbol: (item, trades, book) for item, trades, book in entries
    }, depths or {}


def test_lease_changes_keep_existing_subscriptions_open():
    other = Instrument("binance", "spot", "ETHUSDT", "ETH", "USDT", "ETH")
    before = plan((BINANCE, True, True))
    after = plan((BINANCE, True, True), (other, False, True))
    assert flow_routes.subscription_changes("binance-spot", before, after) == [
        {"method": "SUBSCRIBE", "params": ["ethusdt@depth@100ms"], "id": 1}
    ]
    assert flow_routes.subscription_changes("binance-spot", after, before) == [
        {"method": "UNSUBSCRIBE", "params": ["ethusdt@depth@100ms"], "id": 1}
    ]
    assert flow_routes.dropped_feeds(after[0], before[0]) == {
        "ETHUSDT": (other, False, True)
    }
    shallow = plan((KRAKEN, False, True), depths={"BTC/USDT": 10})
    assert flow_routes.subscription_changes("kraken-spot", plan(), shallow) == [
        {
            "method": "subscribe",
            "params": {
                "channel": "book",
                "symbol": ["BTC/USDT"],
                "snapshot": True,
                "depth": 10,
            },
        }
    ]
    renamed = replace(BINANCE, status="limit_only")
    assert (
        flow_routes.subscription_changes(
            "binance-spot", before, plan((renamed, True, True))
        )
        == []
    )
    retick = replace(BINANCE, specs={"tickSize": "0.1"})
    assert (
        flow_routes.subscription_changes(
            "binance-spot", before, plan((retick, True, True))
        )
        is None
    )
    # Another depth needs a new book, so the socket starts again.
    full = plan((KRAKEN, False, True))
    assert flow_routes.subscription_changes("kraken-spot", shallow, full) is None
    assert flow_routes.subscription_changes("okx", plan(), shallow) is None


def test_stopping_marks_the_end_of_each_sampled_book():
    capture = Capture()
    capture.set_items((BINANCE,), {})
    capture.add(BINANCE, "books", dict(time_ms=1, bids=[(99, 1)], asks=[(100, 1)]))
    capture.close()
    capture.add(BINANCE, "books", dict(time_ms=2, bids=[(99, 1)], asks=[(100, 1)]))
    queue = capture.pending["binance"]
    rows = [queue.get_nowait()[2] for _ in range(queue.qsize())]
    assert [row.get("status") for row in rows] == [
        "collector_started",
        None,
        "collector_stopped",
    ]
