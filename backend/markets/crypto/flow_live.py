"""Public trades and validated L2 books, isolated from candle collection and storage."""

import logging
from array import array
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import json
import termios
from time import monotonic, sleep
import requests
import websocket
from .catalog import now_ms
from .http import PublicApi, Throttled
from .order_book import BookGap
from backend.common.data_providers import enabled, provider_for_url
from .flow_routes import (
    LAG_RECONNECT_ROUTES,
    PROGRESS_ROUTES,
    TIMED_BOOK_ROUTES,
    URLS,
    dropped_feeds,
    requests_for,
    subscription_changes,
)
from .flow_decode import (
    MAX_EVENT_DELAY_MS,
    BinanceBootstrap,
    TradeTransport,
    decode,
)
from .flow_timing import StreamTimings, log_instrument_timings

log = logging.getLogger(__name__)

RECONNECT_EVENT_DELAY_MS = 30_000

RECONNECT_LAG_SECONDS = 10


def reconnect_delay_ms(route):
    """Kraken's perpetual books arrive on a socket without trades, and later than this
    they are discarded, so waiting for the backlog would keep nothing."""
    return MAX_EVENT_DELAY_MS if route == "kraken-perp" else RECONNECT_EVENT_DELAY_MS


class FlowSocket(websocket.WebSocket):
    """Reuse TLS reads across the header and payload of small market frames."""

    def __init__(self, *args, **kwargs):
        self._incoming = b""
        self._incoming_pos = 0
        super().__init__(*args, **kwargs)

    def receive_backlog(self):
        kernel = array("i", [0])
        try:
            fcntl.ioctl(self.sock, termios.FIONREAD, kernel, True)
            unread = kernel[0]
        except (OSError, AttributeError):
            unread = None
        tls = self.sock.pending() if hasattr(self.sock, "pending") else 0
        return unread, tls, len(self._incoming) - self._incoming_pos

    def recv_data(self, control_frame=False):
        """Take a whole text message straight from memory. The library reads the rest.

        Busy books send thousands of messages a second, each far smaller than a read.
        """
        data, start = self._incoming, self._incoming_pos + 2
        frames = self.frame_buffer
        if (
            start <= len(data)
            and data[start - 2] == 0x80 | websocket.ABNF.OPCODE_TEXT
            and frames.header is None
            and not frames.recv_buffer
            and self.cont_frame.recving_frames is None
        ):
            size = data[start - 1]
            if size == 126:
                size = int.from_bytes(data[start : start + 2])
                start += 2
            elif size > 126:  # Longer than 64 KiB, or masked.
                return super().recv_data(control_frame)
            if start + size <= len(data):
                self._incoming_pos = start + size
                return websocket.ABNF.OPCODE_TEXT, data[start : start + size]
        return super().recv_data(control_frame)

    def _recv(self, size):
        if self._incoming_pos == len(self._incoming) and size:
            self._incoming = super()._recv(max(size, 16_384))
            self._incoming_pos = 0
        start = self._incoming_pos
        self._incoming_pos = min(start + size, len(self._incoming))
        return self._incoming[start : self._incoming_pos]


class FlowConnection:
    """One connection of a route, from its subscriptions until it ends."""

    def __init__(self, route, capture, plan, api, executor):
        self.route = route
        self.capture = capture
        self.items, self.depths = plan
        self.api = api
        self.timed = route in TIMED_BOOK_ROUTES
        self.timings = StreamTimings(route)
        self.bootstrap = (
            BinanceBootstrap(
                executor,
                api,
                self.timings.stages if self.timed else None,
                self.timings.counters if self.timed else None,
            )
            if executor
            else None
        )
        self.trade_transport = TradeTransport(route)
        self.books = {}
        self.recording = self.recorded_listings()
        self.reset_reason = "transport_reset"
        self.lag_since = None
        self.ping_sent = None
        self.frames = 0
        self.ws = None

    def recorded_listings(self):
        return self.capture.recorded_ids.intersection(
            item.id for item, _, _ in self.items.values()
        )

    def open(self, provider):
        self.capture.transport(self.route, "connecting")
        # Text is decoded strictly by Python's native UTF-8 codec below.
        self.ws = websocket.create_connection(
            URLS[self.route], timeout=8, skip_utf8_validation=True, class_=FlowSocket
        )
        for request in requests_for(self.route, self.items, self.depths):
            if not enabled(provider):
                break
            self.ws.send(json.dumps(request))
            if self.route in ("hyperliquid", "bitstamp"):
                sleep(0.15)
        self.ws.settimeout(1)
        self.capture.transport(self.route, "connected")

    def run(self, provider, stop, recovering):
        """Receive until the plan needs another connection. Errors end it too."""
        seen = ping = check = permission_check = monotonic()
        next_report = seen + 60
        transport_second = None
        timings = self.timings
        while not stop.is_set():
            now = monotonic()
            # Provider settings are read from disk. Check on a timer while
            # receiving so a busy socket does not perform I/O per message.
            if now >= permission_check:
                if not enabled(provider):
                    return
                permission_check = now + 0.25
            if now >= next_report:
                if self.timed:
                    timings.log("timing")
                self.capture.report(self.route, timings.summary())
                timings.restart()
                next_report = now + 60
            if now >= check:
                if not self.follow_plan():
                    return
                check = now + 2
            if now - seen > 45:
                raise TimeoutError("No WebSocket activity in 45 seconds")
            if now - ping >= 20:
                if not enabled(provider):
                    return
                self.send_ping()
                ping = now
            sampled = self.timed and self.frames % 32 == 0
            started = monotonic() if sampled else None
            try:
                opcode, raw = self.ws.recv_data(control_frame=True)
            except websocket.WebSocketTimeoutException:
                if self.timed:
                    timings.counters["receive_timeouts"] += 1
                continue
            self.frames += 1
            if opcode == websocket.ABNF.OPCODE_CLOSE:
                raise ConnectionError("Exchange closed the socket")
            if sampled:
                timings.stages["since_prior_frame_ms"].append((started - seen) * 1000)
            seen = monotonic()
            stamp = now_ms()
            if sampled:
                self.sample_read(raw, seen - started)
            if stamp // 1000 != transport_second:
                transport_second = stamp // 1000
                self.capture.observe_trade_transport(self.items, stamp)
            if opcode == websocket.ABNF.OPCODE_TEXT:
                self.receive(raw, seen, stamp, sampled, recovering)
            elif opcode == websocket.ABNF.OPCODE_PONG:
                self.observe_pong(seen)

    def follow_plan(self):
        """Change subscriptions in place. False when the plan needs a new connection."""
        plan = self.capture.flow_subscriptions(self.route)
        before = self.items, self.depths
        if before != plan:
            changes = subscription_changes(self.route, before, plan)
            if not plan[0] or changes is None:
                log.info("%s flow subscriptions changed", self.route)
                return False
            dropped = dropped_feeds(self.items, plan[0])
            self.capture.invalidate(dropped, "subscription_removed")
            for symbol, (item, _, book) in dropped.items():
                if book:
                    self.forget_book(symbol, item)
            for symbol in self.depths.keys() - plan[1].keys():
                self.books.pop((symbol, "fast"), None)
            for request in changes:
                self.ws.send(json.dumps(request))
            log.info(
                "%s flow subscriptions updated in place, listings=%s",
                self.route,
                len(plan[0]),
            )
            self.items, self.depths = plan
        if self.recording != self.recorded_listings():
            log.info("%s recorded listings changed", self.route)
            return False
        return True

    def forget_book(self, symbol, item):
        self.books.pop(symbol, None)
        if self.bootstrap:
            self.bootstrap.forget(item)

    def send_ping(self):
        if self.route.startswith(("kraken", "hyperliquid")):
            self.ws.send('{"method":"ping"}')
        elif self.route == "okx":
            self.ws.send("ping")
        else:
            self.ws.ping()
        self.ping_sent = monotonic()

    def observe_pong(self, seen):
        if self.ping_sent is not None:
            self.timings.pings.append((seen - self.ping_sent) * 1000)
            self.ping_sent = None

    def sample_read(self, raw, seconds):
        stages = self.timings.stages
        stages["frame_read_ms"].append(seconds * 1000)
        for name, value in zip(
            ("kernel_recv_bytes", "tls_pending_bytes", "frame_buffer_bytes"),
            self.ws.receive_backlog(),
        ):
            if value is not None:
                stages[name].append(value)
        stages["frame_bytes"].append(len(raw))
        if self.bootstrap:
            stages["snapshot_jobs"].append(len(self.bootstrap.pending))

    def receive(self, raw, seen, stamp, sampled, recovering):
        """Decode one message and keep its listing's trades and books current."""
        route, timings = self.route, self.timings
        if route == "okx" and raw in (b"pong", "pong"):
            return
        started = monotonic() if sampled else None
        packet = json.loads(raw.decode("utf-8"), parse_float=str)
        if sampled:
            timings.stages["json_decode_ms"].append((monotonic() - started) * 1000)
        if not isinstance(packet, dict):
            return
        if route.startswith("kraken") and packet.get("method") == "pong":
            self.observe_pong(seen)
        if (
            packet.get("success") is False
            or packet.get("channel") == "error"
            or "code" in packet
        ):
            log.warning("%s order flow subscription: %s", route, packet)
            return
        try:
            event = decode(
                route,
                packet,
                self.items,
                self.books,
                self.api,
                self.capture,
                stamp,
                self.depths,
                self.bootstrap,
                self.trade_transport,
                timings.stages if sampled else None,
                timings.counters if self.timed else None,
                seen if sampled else None,
                timings.instruments if sampled else None,
                recovering if self.timed else None,
            )
        except BookGap as error:
            self.reload_book(packet, error, recovering)
            return
        if event is None:
            return
        timings.packets += 1
        if timings.packets % 32 == 1:
            timings.events.append(stamp - event)
            timings.processing.append((monotonic() - seen) * 1000)
        if route in PROGRESS_ROUTES:
            self.capture.confirm_book_progress(route, stamp, event)
        if route in LAG_RECONNECT_ROUTES:
            self.check_lag(stamp - event, seen)

    def check_lag(self, behind, seen):
        """Keep stale inputs out of current samples, but let a sequence-valid
        socket drain a backlog that does not last."""
        if behind <= reconnect_delay_ms(self.route):
            self.lag_since = None
        elif self.lag_since is None:
            self.lag_since = seen
        elif seen - self.lag_since >= RECONNECT_LAG_SECONDS:
            self.reset_reason = "receive_lag"
            raise ConnectionError(f"Book stream is {behind} ms behind")

    def reload_book(self, packet, error, recovering):
        """Other listings stay subscribed when Binance can restart one book by REST."""
        self.timings.gaps += 1
        if self.timed:
            self.timings.counters["book_gaps"] += 1
        if not self.route.startswith("binance"):
            self.reset_reason = "book_validation_failed"
            raise error
        symbol = packet["s"]
        item = self.items[symbol][0]
        self.capture.invalidate({symbol: (item, False, True)}, "book_validation_failed")
        if self.timed:
            recovering.setdefault(item.id, monotonic())
        self.forget_book(symbol, item)
        log.warning("%s reloading book: %s", symbol, error)

    def close(self, recovering):
        if self.bootstrap:
            self.bootstrap.close()
        self.capture.transport(self.route, "disconnected")
        invalidated = self.capture.invalidate(self.items, self.reset_reason)
        if self.timed:
            ended = monotonic()
            for item, _, book in self.items.values():
                if book:
                    recovering.setdefault(item.id, ended)
            log_instrument_timings(self.route, self.timings.instruments)
            self.timings.counters["books_invalidated"] += invalidated
            self.timings.log("transport ended")
        if self.ws is not None:
            self.ws.close(timeout=1)


def socket_feed(route, capture, stop):
    """Keep one route connected, waiting longer after each failure in a row."""
    delay = 1
    recovering = {}
    provider = provider_for_url(URLS[route])
    with requests.Session() as session, ExitStack() as stack:
        api = PublicApi(session, {"public": 0.5})
        executor = (
            stack.enter_context(
                ThreadPoolExecutor(max_workers=1, thread_name_prefix=route)
            )
            if route.startswith("binance")
            else None
        )
        while not stop.is_set():
            if not enabled(provider):
                capture.transport(route, "provider_disabled")
                stop.wait(1)
                continue
            plan = capture.flow_subscriptions(route)
            if not plan[0]:
                capture.transport(route, "waiting_for_subscriptions")
                stop.wait(1)
                continue
            started = monotonic()
            pause = 0
            connection = FlowConnection(route, capture, plan, api, executor)
            try:
                connection.open(provider)
                connection.run(provider, stop, recovering)
            except (
                OSError,
                requests.RequestException,
                ValueError,
                KeyError,
                TypeError,
                websocket.WebSocketException,
            ) as error:
                if connection.timed:
                    connection.timings.counters["disconnects"] += 1
                log.warning("%s order flow disconnected: %s", route, error)
                if monotonic() - started > 60:
                    delay = 1
                pause = max(delay, error.delay if isinstance(error, Throttled) else 0)
                delay = min(delay * 2, 60)
            finally:
                connection.close(recovering)
            stop.wait(pause)
