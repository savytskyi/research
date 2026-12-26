"""Serve the collector's local socket by joining the books of its worker processes."""

import json
import logging
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import BoundedSemaphore, Condition, Lock
from time import monotonic, thread_time

import duckdb

from backend.storage import StorageError

from .book_stream import (
    MAX_VIEW,
    VERSION,
    BookStreamHandler,
    BookStreamServer,
    encode,
)
from .catalog import now_ms
from .workers import WORKERS, owner

log = logging.getLogger(__name__)

# A slow worker loses its own books for one view. Clients allow three seconds.
VIEW_SECONDS = 2
RETRY_SECONDS = 5
WORKER_CHANNELS = ("books", "marks", "bars", "delivery")
AGGREGATE_OPERATIONS = ("regular-depth", "snapshots")


class Publications:
    """The latest encoded frame of each source, for any number of slow readers."""

    def __init__(self):
        self.changed = Condition()
        self.frames = {}
        self.revision = 0

    def publish(self, source, frame):
        with self.changed:
            self.revision += 1
            self.frames[source] = self.revision, frame
            self.changed.notify_all()

    def after(self, revision, timeout):
        with self.changed:
            self.changed.wait_for(lambda: self.revision > revision, timeout)
            return self.revision, [
                frame for stamp, frame in self.frames.values() if stamp > revision
            ]


class WorkerChannel:
    """One client's connection to one worker. A failed channel is never reused."""

    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX)
        try:
            self.socket.settimeout(VIEW_SECONDS)
            self.socket.connect(str(path))
            self.input = self.socket.makefile("rb")
        except BaseException:
            self.socket.close()
            raise

    def send(self, operation, **params):
        self.socket.sendall(
            encode(dict(version=VERSION, op=operation, **params)) + b"\n"
        )

    def read(self, deadline):
        self.socket.settimeout(max(0.001, deadline - monotonic()))
        line = self.input.readline(MAX_VIEW + 1)
        if not line.endswith(b"\n"):
            raise ConnectionError("Crypto worker closed its channel")
        return line

    def close(self):
        self.input.close()
        self.socket.close()


def read_view(channel, deadline):
    """Recorded events, the view without its books, and the still encoded books."""
    events = []
    while "stamp" not in (frame := json.loads(channel.read(deadline))):
        events.extend(frame["events"])
    return events, frame, channel.read(deadline).strip()


def partition(request):
    """Split requested instrument IDs between the workers which collect them."""
    plan = {}
    for channel in WORKER_CHANNELS:
        for key in request.get(channel, ()):
            name = owner(key)
            if name in WORKERS:
                plan.setdefault(name, {}).setdefault(channel, []).append(key)
    return plan


class GatewayHandler(BookStreamHandler):
    def setup(self):
        super().setup()
        self.channels = {}
        self.retry_at = {}
        self.plan = {}
        self.record = False
        self.lost = set()
        self.readers = ThreadPoolExecutor(len(WORKERS), "crypto-view")

    def finish(self):
        self.readers.shutdown(wait=False)
        for channel in self.channels.values():
            channel.close()
        super().finish()

    def respond(self, operation, request):
        server = self.server
        if not server.plugins and operation not in AGGREGATE_OPERATIONS:
            return False
        match operation:
            case "catalog":
                return self.write_frame(
                    server.catalog_frame(server.source.catalog(self, request))
                )
            case "spot-quotes":
                return self.reply(server.source.spot_quotes.view(request.get("after")))
            case "sampled-books" | "observations":
                return self.history(operation, request)
            case "snapshots":
                return self.snapshots()
            case "regular-depth":
                return self.regular_depth(request)
            case "subscribe":
                return self.subscribe(request)
        return super().respond(operation, request)

    @contextmanager
    def isolated(self, name):
        """Confine a worker's failure to its own books."""
        try:
            yield
        except (OSError, ValueError, KeyError) as error:
            log.warning("Crypto worker %s view failed: %r", name, error)
            self.retry_at[name] = monotonic() + RETRY_SECONDS
            channel = self.channels.pop(name, None)
            if channel is not None:
                channel.close()
                self.lost.update(self.plan.get(name, {}).get("books", ()))

    def channel(self, name, deadline):
        if name not in self.channels:
            self.channels[name] = WorkerChannel(self.server.worker_path(name))
            if name in self.plan:
                self.lease(name, deadline)
        return self.channels[name]

    def lease(self, name, deadline):
        channel = self.channels[name]
        channel.send("subscribe", **self.plan.get(name, {}), record=self.record)
        channel.read(deadline)

    def available(self, names):
        now = monotonic()
        return [name for name in names if self.retry_at.get(name, 0) <= now]

    def subscribe(self, request):
        # The collector keeps the whole lease for catalogs and funding history.
        response = self.server.source.subscribe(self, request)
        self.plan = partition(request)
        self.record = request.get("record", False)
        deadline = monotonic() + VIEW_SECONDS
        for name in self.available(self.plan.keys() | self.channels.keys()):
            with self.isolated(name):
                if name in self.channels:
                    self.lease(name, deadline)
                else:
                    self.channel(name, deadline)
        return self.reply(response)

    def ask(self, names, operation, params, answer):
        """Start the same request on several workers so that they answer in parallel."""
        deadline = monotonic() + VIEW_SECONDS
        for name in self.available(names):
            with self.isolated(name):
                self.channel(name, deadline).send(operation, **params(name))
        asked = [name for name in names if name in self.channels]
        # Read together, so a stalled worker cannot use up the time of the others.
        return [
            (name, self.readers.submit(answer, self.channels[name], deadline))
            for name in asked
        ]

    def view(self, request):
        started = monotonic()
        options = dict(
            split=True,
            timing=request.get("timing") is True,
            pricePatches=request.get("pricePatches") is True,
        )
        asked = self.ask(tuple(self.plan), "view", lambda _: options, read_view)
        merged = dict(
            subscribed=[],
            stamp=0,
            marks={},
            transports=self.server.transports(),
            overflow=False,
            recorded={},
            coverage={},
            confirmed={},
            removed=[],
        )
        timing, events, books = {}, [], []
        for name, answer in asked:
            with self.isolated(name):
                received, frame, body = answer.result()
                events.extend(received)
                if body != b"{}":
                    books.append(body[1:-1])
                for key in ("marks", "transports", "recorded", "coverage", "confirmed"):
                    merged[key].update(frame[key])
                merged["subscribed"].extend(frame["subscribed"])
                merged["removed"].extend(frame["removed"])
                merged["stamp"] = max(merged["stamp"], frame["stamp"])
                merged["overflow"] |= frame["overflow"]
                for key, value in frame.get("collector_timing_ms", {}).items():
                    timing[key] = max(timing.get(key, 0), value)
        if self.record and any(name not in self.channels for name in self.plan):
            merged["overflow"] = True
        merged["removed"] = sorted(self.lost.union(merged["removed"]))
        merged["subscribed"].sort()
        self.lost.clear()
        merged["stamp"] = merged["stamp"] or now_ms()
        merged["revision"] = self.server.source.revision
        if options["timing"]:
            timing["workers_and_join"] = (monotonic() - started) * 1000
            merged["collector_timing_ms"] = timing
        # Each worker orders its own events. Their receipt times order the whole view.
        if not self.write_events(sorted(events, key=lambda event: event[1])):
            merged["overflow"] = True
        return self.write_frame(
            encode(merged)[:-1] + b',"books":{' + b",".join(books) + b"}}\n"
        )

    def regular_depth(self, request):
        ids = request.get("instruments")
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 48
            or any(not isinstance(key, str) or len(key) > 160 for key in ids)
        ):
            raise ValueError("Invalid depth selection")
        groups = {
            name: plan["books"] for name, plan in partition({"books": ids}).items()
        }
        asked = self.ask(
            tuple(groups),
            "regular-depth",
            lambda name: {"instruments": groups[name]},
            lambda channel, deadline: json.loads(channel.read(deadline)),
        )
        merged = dict(at=0, subscribed=[], books={})
        for name, answer in asked:
            with self.isolated(name):
                frame = answer.result()
                merged["at"] = max(merged["at"], frame["at"])
                merged["subscribed"].extend(frame["subscribed"])
                merged["books"].update(frame["books"])
        merged["at"] = merged["at"] or now_ms()
        merged["subscribed"].sort()
        return self.reply(merged)

    def snapshots(self):
        """Stream market publications until the client or the collector goes away."""
        revision = 0
        while not self.server.closing:
            revision, frames = self.server.publications.after(revision, 1)
            for frame in frames:
                self.wfile.write(frame)
        return False

    def history(self, operation, request):
        if not self.server.history.acquire(blocking=False):
            return self.write_frame(b'{"error":"history_busy"}\n')
        started, cpu = monotonic(), thread_time()
        source = self.server.source
        try:
            read = (
                source.sampled_books
                if operation == "sampled-books"
                else source.observations
            )
            result = read(request)
            loaded = monotonic()
            data = encode(result)
            log.info(
                "Crypto book history op=%s read_ms=%.1f encode_ms=%.1f "
                "cpu_ms=%.1f bytes=%s",
                operation,
                (loaded - started) * 1000,
                (monotonic() - loaded) * 1000,
                (thread_time() - cpu) * 1000,
                len(data),
            )
            if len(data) >= MAX_VIEW:
                data = b'{"error":"history_page_too_large"}'
        except ValueError:
            data = b'{"error":"invalid_history_query"}'
        except (OSError, duckdb.Error, StorageError):
            data = b'{"error":"history_unavailable"}'
        finally:
            self.server.history.release()
        return self.write_frame(data + b"\n")


class GatewayServer(BookStreamServer):
    """The consumer socket. Worker processes own the books behind it."""

    handler = GatewayHandler
    # Eight plugin and analytics connections, plus the web server's snapshot stream.
    client_limit = 9

    def __init__(self, path, source, *, workers, publications, plugins):
        self.workers = workers
        self.publications = publications
        self.plugins = plugins
        self.closing = False
        self.history = BoundedSemaphore(1)
        self.catalog_lock = Lock()
        self.catalog_revision = None
        self.catalog_bytes = b""
        super().__init__(path, source)

    def shutdown(self):
        self.closing = True
        super().shutdown()

    def worker_path(self, name):
        return self.workers[name].path

    def transports(self):
        return {
            route: status
            for worker in self.workers.values()
            for route, status in worker.transports().items()
        }

    def catalog_frame(self, catalog):
        with self.catalog_lock:
            if self.catalog_revision != catalog["revision"]:
                self.catalog_bytes = encode(catalog) + b"\n"
                self.catalog_revision = catalog["revision"]
            return self.catalog_bytes
