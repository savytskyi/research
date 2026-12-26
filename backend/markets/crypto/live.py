"""Run one worker's exchange feeds for the crypto collector and publish sampled updates to it."""

import json
import logging
from resource import RUSAGE_SELF, getrusage
import signal
import sys
from dataclasses import replace
from threading import Event, Lock, Thread
from time import monotonic, sleep

import requests
import websocket
from backend.common import app_settings

import backend.storage as storage
from backend.common.common import ROOT
from backend.common.data_providers import enabled, provider_for_url

from .binance import FUTURES
from .book_source import BookSource
from .book_stream import serve_books
from .catalog import (
    CLIENTS,
    GROUPS,
    catalog_path,
    instruments,
    load,
    now_ms,
    number,
    selected,
    selection,
)
from .flow_routes import ROUTES as FLOW_ROUTES
from .flow_capture import Capture
from .flow_live import socket_feed as flow_socket
from .flow_storage import FlowStorage
from .http import Throttled
from .model import DAY, EXCHANGES, MINUTE, Observation, dec, derivative
from .options_live import stream as option_trades
from .spot_venues import SOCKETS as EXTRA_SPOT
from .store import append, append_liquidations, existing, watermarks
from .streams import URLS, belongs, subscriptions, updates
from .sync import retention
from .workers import (
    PROTOCOL,
    PROTOCOL_MISMATCH,
    WORKERS,
    owner,
    route_owner,
    worker_exchange,
)

log = logging.getLogger(__name__)
PUBLISH_LOCK = Lock()


def publish(**payload):
    with PUBLISH_LOCK:
        print(json.dumps(payload, allow_nan=False, separators=(",", ":")), flush=True)


class LiveState:
    def __init__(self):
        self.items = ()
        self.public_ids = frozenset()
        self.funding_items = ()
        self.mark_ids = frozenset()
        self.delivery_ids = frozenset()
        self.marks = {}
        self.ids = set()
        self.rows = {}
        self.completed = {}
        self.liquidations = {}
        self.takers = {}
        self.mark_samples = {}
        self.mark_minutes = {}
        self.lock = Lock()
        self.flush_locks = {exchange: Lock() for exchange in EXCHANGES}
        self.closed = False

    def close(self):
        with self.lock:
            self.closed = True

    def set_items(self, items, marks=(), deliveries=(), public=None):
        with self.lock:
            self.items = items
            self.mark_ids = frozenset(marks)
            self.delivery_ids = frozenset(deliveries)
            self.marks = {
                key: value for key, value in self.marks.items() if key in self.mark_ids
            }
            self.ids = {item.id for item in items}
            self.public_ids = (
                self.ids if public is None else {item.id for item in public}
            )
            self.rows = {
                key: value for key, value in self.rows.items() if key in self.ids
            }

    def mark_view(self, instruments):
        with self.lock:
            return {key: self.marks[key] for key in instruments if key in self.marks}

    def invalidate_marks(self, instruments):
        with self.lock:
            for instrument in instruments:
                self.marks.pop(instrument, None)

    def update(self, instrument, kind, event, payload, received):
        with self.lock:
            if self.closed or instrument.id not in self.ids:
                return
            if kind == "mark":
                if instrument.id in self.mark_ids:
                    mark, indicated = map(dec, payload)
                    if mark is None or mark <= 0:
                        return
                    previous = self.marks.get(instrument.id)
                    if previous is None or event >= previous[0]:
                        self.marks[instrument.id] = (event, mark, indicated)
                    minute = event // MINUTE * MINUTE
                    key = instrument.id, minute
                    if (
                        minute > self.mark_minutes.get(instrument.id, -1)
                        and minute >= received - 2 * MINUTE
                    ):
                        self.mark_minutes[instrument.id] = minute
                        self.mark_samples[key] = (
                            instrument,
                            "live_mark",
                            Observation(event, (mark, indicated)),
                        )
                return
            if kind == "taker_trade":
                start = event // MINUTE * MINUTE
                if received >= start + MINUTE + 15_000:
                    return
                identity, side, quantity = payload
                _, seen, totals = self.takers.setdefault(
                    (instrument.id, start), (instrument, set(), [0, 0])
                )
                if identity not in seen:
                    seen.add(identity)
                    totals[side == "sell"] += quantity
                return
            row = self.rows.setdefault(instrument.id, {})
            if kind == "liquidation":
                self.liquidations[instrument.id, payload.id] = (instrument, payload)
            elif kind == "quote":
                if event >= row.get("quoteAt", 0):
                    row.update(
                        bid=number(payload[0]), ask=number(payload[1]), quoteAt=event
                    )
            elif kind == "ticker":
                if event >= row.get("tickerAt", 0):
                    row.update(
                        {
                            name: number(value)
                            for name, value in payload.items()
                            if value is not None
                        }
                    )
                    row["tickerAt"] = event
                    if payload.get("price") and event >= row.get("priceAt", 0):
                        row["priceAt"] = event
            else:
                candle, final = payload
                if final:
                    self.completed[instrument.id, candle.time_ms] = (
                        instrument,
                        "bars",
                        candle,
                    )
                if candle.time_ms >= received // MINUTE * MINUTE - 2 * MINUTE:
                    recent = {
                        entry[0]: entry
                        for entry in row.get("bars", ())
                        if entry[0] >= received // MINUTE * MINUTE - 2 * MINUTE
                    }
                    recent[candle.time_ms] = [
                        candle.time_ms,
                        *map(float, candle.values),
                        candle.time_ms,
                        1,
                    ]
                    row["bars"] = [recent[t] for t in sorted(recent)]
                    if (
                        candle.time_ms == received // MINUTE * MINUTE
                        and event >= row.get("priceAt", 0)
                    ):
                        row.update(price=float(candle.values[3]), priceAt=event)

    def interest(self, values):
        with self.lock:
            for instrument, amount, t in values:
                if instrument in self.ids:
                    self.rows.setdefault(instrument, {}).update(
                        restInterest=float(amount), interestAt=t
                    )

    def snapshot(self):
        with self.lock:
            return {
                key: row.copy()
                for key, row in self.rows.items()
                if key in self.public_ids
            }

    def flush(self, db, exchange, *, final=False):
        with self.flush_locks[exchange]:
            self._flush(db, exchange, final=final)

    def _flush(self, db, exchange, *, final):
        with self.lock:
            events = {
                key: entry
                for key, entry in self.liquidations.items()
                if entry[0].exchange == exchange
            }
            takers = {}
            if exchange == "hyperliquid":
                cutoff = now_ms() - MINUTE - (0 if final else 15_000)
                takers = {
                    key: (item, "live_taker", derivative(key[1], *totals, None))
                    for key, (item, _, totals) in self.takers.items()
                    if key[1] <= cutoff
                }
            batch = {
                key: entry
                for key, entry in self.completed.items()
                if entry[0].exchange == exchange
            }
            # REST repairs any older minutes after an extended disk outage.
            floor = now_ms() - 15 * MINUTE
            for key, entry in batch.items():
                if key[1] < floor:
                    self.completed.pop(key, None)
            batch = {key: entry for key, entry in batch.items() if key[1] >= floor}
            mark_samples = {
                key: entry
                for key, entry in self.mark_samples.items()
                if exchange == "binance" and key[1] >= floor
            }
            if exchange == "binance":
                self.mark_samples = mark_samples.copy()
        if events:
            append_liquidations(db, list(events.values()))
        with self.lock:
            for key, entry in events.items():
                if self.liquidations.get(key) is entry:
                    del self.liquidations[key]
        if batch or takers or mark_samples:
            append(
                db,
                [*batch.values(), *takers.values(), *mark_samples.values()],
                source="websocket",
                priority="urgent",
            )
        with self.lock:
            for key in takers:
                self.takers.pop(key, None)
            for key, entry in batch.items():
                if self.completed.get(key) is entry:
                    del self.completed[key]
            for key in mark_samples:
                self.mark_samples.pop(key, None)


def socket_feed(route, state):
    delay = 1
    provider = provider_for_url(URLS[route])
    while True:
        if not enabled(provider):
            sleep(1)
            continue
        items = {
            item.stream_symbol: item for item in state.items if belongs(route, item)
        }
        if not items:
            sleep(1)
            continue
        ws = None
        started = monotonic()
        try:
            # Text is decoded strictly by Python's native UTF-8 codec below.
            ws = websocket.create_connection(
                URLS[route], timeout=8, skip_utf8_validation=True
            )
            ws.settimeout(1)
            # Preserve BBO and candle subscriptions before using remaining Hyperliquid capacity for trades.
            takers = (
                [symbol for symbol, item in items.items() if item.market == "perp"]
                if route == "hyperliquid"
                else []
            )
            if route == "hyperliquid":
                takers = takers[: max(0, 950 - 2 * len(items) - len(state.mark_ids))]
            mark_symbols = [
                symbol for symbol, item in items.items() if item.id in state.mark_ids
            ]
            for request in subscriptions(route, list(items), takers, mark_symbols):
                if not enabled(provider):
                    break
                ws.send(json.dumps(request))
                # Hyperliquid limits sent messages per minute. Binance also caps control messages per second.
                if route == "hyperliquid":
                    sleep(0.15)
                elif route.startswith("binance"):
                    sleep(0.25)
            last_seen = last_ping = check = monotonic()
            permission_check = check
            while True:
                now = monotonic()
                # Provider settings are read from disk. Check on a timer while
                # receiving so a busy socket does not perform I/O per message.
                if now >= permission_check:
                    if not enabled(provider):
                        break
                    permission_check = now + 0.25
                if now >= check:
                    current = {
                        item.stream_symbol: item.id
                        for item in state.items
                        if belongs(route, item)
                    }
                    if current != {key: item.id for key, item in items.items()} or (
                        route in ("binance-usd", "hyperliquid")
                        and mark_symbols
                        != [
                            symbol
                            for symbol, item in items.items()
                            if item.id in state.mark_ids
                        ]
                    ):
                        delay = 1
                        break
                    check = now + 1
                if now - last_seen > 45:
                    raise TimeoutError("No WebSocket messages for 45 seconds")
                if now - last_ping >= 20:
                    if not enabled(provider):
                        break
                    if route == "kraken-trades":
                        ws.send('{"event":"ping"}')
                    elif route.startswith(("kraken", "hyperliquid")):
                        ws.send('{"method":"ping"}')
                    else:
                        ws.ping()
                    last_ping = now
                try:
                    opcode, raw = ws.recv_data()
                except websocket.WebSocketTimeoutException:
                    continue
                if opcode == websocket.ABNF.OPCODE_CLOSE:
                    raise ConnectionError("Exchange closed the WebSocket")
                last_seen = monotonic()
                if opcode not in (
                    websocket.ABNF.OPCODE_TEXT,
                    websocket.ABNF.OPCODE_BINARY,
                ):
                    continue
                payload = (
                    raw.decode("utf-8") if opcode == websocket.ABNF.OPCODE_TEXT else raw
                )
                packet = json.loads(payload, parse_float=str)
                if not isinstance(packet, dict):
                    continue
                if (
                    packet.get("success") is False
                    or packet.get("channel") == "error"
                    or "code" in packet
                ):
                    log.warning("%s subscription: %s", route, packet)
                    continue
                received = now_ms()
                try:
                    for symbol, kind, event, payload in updates(
                        route, packet, received
                    ):
                        if symbol in items:
                            state.update(items[symbol], kind, event, payload, received)
                except (KeyError, TypeError, ValueError):
                    log.warning(
                        "%s could not decode a market update", route, exc_info=True
                    )
        except (OSError, ValueError, websocket.WebSocketException) as error:
            log.warning("%s disconnected: %s", route, error)
            if monotonic() - started > 60:
                delay = 1
            sleep(delay)
            delay = min(delay * 2, 60)
        finally:
            if route in ("binance-usd", "hyperliquid"):
                state.invalidate_marks(item.id for item in items.values())
            if ws is not None:
                ws.close(timeout=1)


def fetch_tail(client, item, start, end):
    rows = []
    for page in client.pages(item, "bars", start, end):
        rows.extend((item, "bars", row) for row in page)
    return rows


def delivery_observations(client, items, now):
    by_base = {item.base: item for item in items}
    for base, item in by_base.items():
        delivery = replace(item, market="delivery")
        rows = client.query(
            FUTURES + "/futures/data/delivery-price",
            params={"pair": item.base + item.quote},
        )
        for row in rows:
            stamp, price = int(row["deliveryTime"]), dec(row["deliveryPrice"])
            if stamp <= now and price and price > 0:
                yield delivery, "delivery", Observation(stamp, (price,))


def persist_feed(st, exchange, state):
    db = st.database_for(exchange)
    due = next_delivery = 0
    end_by_id = {}
    with requests.Session() as session:
        client = CLIENTS[exchange](session)
        while True:
            try:
                state.flush(db, exchange)
                if now_ms() >= due:
                    # Wait for the exchange to publish the previous minute, with overlapping REST retries.
                    end = (now_ms() - 8000) // MINUTE * MINUTE
                    due = end + MINUTE + 8000
                    items = [item for item in state.items if item.exchange == exchange]
                    marks = (
                        watermarks(db)
                        if any(item.id not in end_by_id for item in items)
                        else {}
                    )
                    end_by_id = {
                        item.id: end_by_id.get(
                            item.id, marks.get((item.id, "bars"), end)
                        )
                        for item in items
                    }
                    derivative_ids = [
                        item.id for item in items if item.market == "perp"
                    ]
                    if exchange == "binance" and derivative_ids:
                        with existing(db) as con:
                            if con is not None:
                                state.interest(
                                    con.execute(
                                        """
                                    SELECT instrument, arg_max(open_interest, time_ms), max(time_ms)
                                    FROM (
                                        SELECT instrument, time_ms, open_interest
                                        FROM crypto_observations
                                        WHERE feed = 'oi' AND time_ms >= ? AND instrument IN (SELECT unnest(?))
                                        QUALIFY row_number() OVER (
                                            PARTITION BY instrument, time_ms ORDER BY received_ns DESC
                                        ) = 1
                                    ) latest
                                    WHERE open_interest IS NOT NULL
                                    GROUP BY instrument
                                """,
                                        [end - 2 * 60 * MINUTE, derivative_ids],
                                    ).fetchall()
                                )
                    if (
                        exchange == "binance"
                        and state.delivery_ids
                        and end >= next_delivery
                    ):
                        try:
                            selected_deliveries = (
                                item for item in items if item.id in state.delivery_ids
                            )
                            deliveries = list(
                                delivery_observations(client, selected_deliveries, end)
                            )
                            if deliveries:
                                append(db, deliveries)
                            next_delivery = end + 5 * MINUTE
                        except (
                            requests.RequestException,
                            ValueError,
                            KeyError,
                            TypeError,
                        ):
                            log.warning(
                                "Binance delivery price recovery failed", exc_info=True
                            )
                    recovered = []
                    advanced = []
                    try:
                        for item in items:
                            floor = end - min(retention(item, "bars") or DAY, DAY)
                            start = max(floor, end_by_id[item.id] - 3 * MINUTE)
                            if start >= end:
                                continue
                            try:
                                recovered.extend(fetch_tail(client, item, start, end))
                                advanced.append(item.id)
                            except Throttled:
                                raise
                            except (
                                requests.RequestException,
                                ValueError,
                                KeyError,
                                TypeError,
                            ) as error:
                                log.warning(
                                    "%s REST candle recovery: %s", item.id, error
                                )
                    finally:
                        if recovered:
                            append(db, recovered, priority="urgent")
                        for item_id in advanced:
                            end_by_id[item_id] = end
            except Throttled as error:
                due = now_ms() + error.delay * 1000
                log.warning("%s REST candle recovery: %s", exchange, error)
            except Exception:
                log.exception("%s completed candle storage failed", exchange)
            sleep(5)


def start(target, *args):
    thread = Thread(target=target, args=args, name=target.__name__, daemon=True)
    thread.start()
    return thread


def follow_collector(stream, reload, changed, stop):
    """Reload settings when the collector asks, and stop when it goes away."""
    for _ in stream:
        reload.set()
        changed.set()
    stop.set()
    changed.set()


def process_health(loop_lag_max, publish_max, recorder):
    usage = getrusage(RUSAGE_SELF)
    return dict(
        cpu_seconds=round(usage.ru_utime + usage.ru_stime, 2),
        maxrss=usage.ru_maxrss,
        loop_lag_max_ms=round(loop_lag_max * 1000, 1),
        publish_max_ms=round(publish_max * 1000, 1),
        recorder_dropped=recorder.dropped if recorder else None,
    )


def requested_items(catalog, plans, standard):
    """Selected listings plus those a client leases for quotes, candles or marks."""
    requested = dict.fromkeys((*plans["bars"], *plans["marks"], *plans["delivery"]))
    extra = tuple(
        item
        for item in catalog.values()
        if item.id in requested and item.active and item not in standard
    )
    return (*standard, *extra)


def run(worker, socket_path):
    """Collect one worker's feeds until its collector stops it."""
    exchange = worker_exchange(worker)
    groups = [group for group in GROUPS if group[0] == exchange]
    if exchange is None:
        groups = [(venue, "spot") for venue in EXTRA_SPOT]
    exchanges = (exchange,) if exchange else tuple(EXTRA_SPOT)

    def owns(instrument):
        return owner(instrument) == worker

    state = LiveState()
    st = storage.for_root(ROOT)
    stop, writer_stop = Event(), Event()
    changed, reload = Event(), Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    flow_store = FlowStorage(ROOT)
    recorder = None
    if app_settings.get("SR_CRYPTO_RECORD_PILOT", ROOT) == "1":
        from .continuous_books import Recorder

        if any(map(owns, Recorder.instruments)):
            recorder = Recorder(flow_store)
            recorder.thread.start()
    capture = Capture(recorder, owns)
    source = BookSource(capture, state, st, changed)
    start(follow_collector, sys.stdin, reload, changed, stop)
    for route in URLS:
        if route_owner(route) == worker:
            start(socket_feed, route, state)
    if exchange:
        start(persist_feed, st, exchange, state)
    writers = [
        start(capture.persist, flow_store, venue, writer_stop) for venue in exchanges
    ]
    options_writer = (
        start(option_trades, ROOT, st.database("deribit"), stop)
        if worker == "spot-venues"
        else None
    )
    for route in FLOW_ROUTES:
        if route_owner(route) == worker:
            start(flow_socket, route, capture, stop)

    reload.set()
    previous = None
    next_publish = next_health = monotonic()
    loop_lag_max = publish_max = 0.0
    try:
        with serve_books(socket_path, source):
            while not stop.is_set():
                changed.clear()
                refresh_plan = reload.is_set()
                if refresh_plan:
                    reload.clear()
                    snapshots = [load(catalog_path(ROOT, *group)) for group in groups]
                    catalog = {
                        key: item
                        for key, item in instruments(ROOT, snapshots=snapshots).items()
                        if item.exchange in exchanges
                    }
                    settings = selection(ROOT)
                    source.update_catalog(catalog, settings)
                plans, taps = source.plans()
                if refresh_plan or (plans, taps) != previous:
                    standard = tuple(
                        item
                        for item in selected(ROOT, catalog=catalog, settings=settings)
                        if owns(item.id)
                    )
                    state.set_items(
                        requested_items(catalog, plans, standard),
                        plans["marks"],
                        plans["delivery"],
                        standard,
                    )
                    capture.set_items(
                        catalog.values(), settings, tuple(plans["books"]), taps
                    )
                    previous = plans, taps
                now = monotonic()
                if now >= next_publish:
                    loop_lag_max = max(loop_lag_max, now - next_publish)
                    publish(
                        source=worker, live=state.snapshot(), flow=capture.snapshot()
                    )
                    finished = monotonic()
                    publish_max = max(publish_max, finished - now)
                    next_publish = finished + 2
                if now >= next_health:
                    health = process_health(loop_lag_max, publish_max, recorder)
                    publish(health={**health, **capture.health()})
                    loop_lag_max = publish_max = 0.0
                    next_health = now + 10
                changed.wait(max(0, min(2, next_publish - monotonic())))
    finally:
        stop.set()
        state.close()
        capture.close()
        if recorder is not None:
            recorder.close()
        writer_stop.set()
        if exchange:
            try:
                state.flush(st.database_for(exchange), exchange, final=True)
            except Exception:
                log.exception("%s could not flush remaining live market data", exchange)
        for writer in writers:
            writer.join()
        if options_writer:
            options_writer.join(timeout=5)


def main(argv=None):
    worker, socket_path, protocol = sys.argv[1:] if argv is None else argv
    logging.basicConfig(
        level=logging.INFO,
        format=f"%(asctime)s %(levelname)s [{worker}] %(message)s",
    )
    if int(protocol) != PROTOCOL:
        log.error("The running collector is older than this worker")
        return PROTOCOL_MISMATCH
    if worker not in WORKERS:
        raise ValueError(f"Unknown crypto worker {worker}")
    run(worker, socket_path)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        pass
