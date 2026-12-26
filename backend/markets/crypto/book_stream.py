"""Private local transport for coherent views of one process's validated books."""

from contextlib import contextmanager
import json
from itertools import batched
from pathlib import Path
import socketserver
from threading import BoundedSemaphore, Thread
from time import monotonic

import duckdb

from backend.storage import StorageError

VERSION = 1
MAX_REQUEST = 128 * 1024
MAX_VIEW = 32 * 1024 * 1024
MAX_EVENTS = 128 * 1024 * 1024


def encode(value):
    return json.dumps(
        value, default=str, allow_nan=False, separators=(",", ":")
    ).encode()


def book_data(book):
    return (
        book.bids,
        book.asks,
        book.received,
        book.event,
        book.revision,
        book.sequence,
        book.generation,
        book.bid_ids,
        book.ask_ids,
        book.session,
    )


def side_patch(before, before_ids, after, after_ids):
    if (
        len(before) != len(after)
        or len(before_ids) != len(after_ids)
        or len(after) != len(after_ids)
    ):
        return None
    changes = []
    limit = max(1, len(after) // 4)
    for index, (old, new) in enumerate(zip(before, after)):
        if (
            old[0] is not new[0]
            or old[1] is not new[1]
            or before_ids[index] != after_ids[index]
        ):
            changes.append((index, *new, after_ids[index]))
            if len(changes) > limit:
                return None
    return changes


def side_changes(before, before_ids, after, after_ids):
    if len(before) != len(before_ids) or len(after) != len(after_ids):
        return None
    prior = dict(zip(before_ids, before))
    updated = []
    limit = max(1, max(len(before), len(after)) // 3)
    for identity, level in zip(after_ids, after):
        earlier = prior.pop(identity, None)
        if earlier is None or level[0] is not earlier[0] or level[1] is not earlier[1]:
            updated.append((identity, *level))
            if len(updated) > limit:
                return None
    if len(prior) + len(updated) > limit:
        return None
    return dict(removed=list(prior), updated=updated)


def book_update(previous, current, price_patches):
    if previous is not None and (previous.session, previous.generation) == (
        current.session,
        current.generation,
    ):
        diff = side_changes if price_patches else side_patch
        bids = diff(previous.bids, previous.bid_ids, current.bids, current.bid_ids)
        asks = diff(previous.asks, previous.ask_ids, current.asks, current.ask_ids)
        if bids is not None and asks is not None:
            return dict(
                base=previous.revision,
                revision=current.revision,
                sequence=current.sequence,
                received=current.received,
                event=current.event,
                bids=bids,
                asks=asks,
            )
    return book_data(current)


class BookStreamHandler(socketserver.StreamRequestHandler):
    def handle(self):
        if not self.server.clients.acquire(blocking=False):
            return
        try:
            self.connection.settimeout(10)
            self.serve()
        except (OSError, ValueError, KeyError, duckdb.Error, StorageError):
            return
        finally:
            self.server.source.release(self)
            self.server.clients.release()

    def serve(self):
        self.previous = {}
        self.preceding_delivery = {}
        for line in iter(lambda: self.rfile.readline(MAX_REQUEST + 1), b""):
            if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                return
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("version") != VERSION:
                return
            if not self.respond(request.get("op"), request):
                return

    def respond(self, operation, request):
        """Answer one request. A false result closes the connection."""
        source = self.server.source
        match operation:
            case "regular-depth":
                return self.reply(source.regular_depth(request.get("instruments")))
            case "subscribe":
                return self.reply(source.subscribe(self, request))
            case "view":
                return self.view(request)
        return False

    def reply(self, response):
        return self.write_frame(encode(response) + b"\n")

    def write_frame(self, frame):
        if len(frame) > MAX_VIEW:
            return False
        self.wfile.write(frame)
        return True

    def write_events(self, events):
        """Send recorded updates in bounded frames. False means some were dropped."""
        sent = 0
        for batch in batched(events, 32):
            payload = encode({"events": batch})
            sent += len(payload)
            if len(payload) > MAX_VIEW or sent > MAX_EVENTS:
                return False
            self.wfile.write(payload + b"\n")
        return True

    def view(self, request):
        timed = request.get("timing") is True
        started = monotonic()
        view = self.server.source.view(self)
        viewed = monotonic()
        books = view.pop("books")
        events = (
            (event, stamp, key, book_data(book) if book else None)
            for event, stamp, key, book in view.pop("events")
        )
        if not self.write_events(events):
            view["overflow"] = True
        changed = {}
        for key, book in books.items():
            earlier = self.previous.get(key)
            if earlier is None or (earlier.session, earlier.revision) != (
                book.session,
                book.revision,
            ):
                changed[key] = book_update(
                    earlier, book, request.get("pricePatches") is True
                )
        response = {
            **view,
            "confirmed": {
                key: book.confirmed
                for key, book in books.items()
                if book.confirmed is not None
            },
            "removed": sorted(self.previous.keys() - books.keys()),
        }
        self.previous = books
        if timed:
            response["collector_timing_ms"] = {
                "view": (viewed - started) * 1000,
                "patch_and_event_delivery": (monotonic() - viewed) * 1000,
                **self.preceding_delivery,
            }
        encode_started = monotonic()
        # The collector process joins several workers' books without decoding them.
        if request.get("split") is True:
            frame = encode(response) + b"\n" + encode(changed) + b"\n"
        else:
            frame = encode({**response, "books": changed}) + b"\n"
        encoded = monotonic()
        if not self.write_frame(frame):
            return False
        if timed:
            self.preceding_delivery = {
                "prior_view_encode": (encoded - encode_started) * 1000,
                "prior_view_write": (monotonic() - encoded) * 1000,
            }
        return True


class BookStreamServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    block_on_close = False
    # Reconnecting clients must not be refused while the accept loop is busy.
    request_queue_size = 16

    handler = BookStreamHandler
    client_limit = 8

    def __init__(self, path, source):
        self.clients = BoundedSemaphore(self.client_limit)
        self.source = source
        super().__init__(str(path), self.handler)


@contextmanager
def serve_books(path, source, server_type=BookStreamServer, **options):
    path = Path(path)
    if path.exists():
        if not path.is_socket():
            raise ValueError("Book stream path already exists")
        path.unlink()
    with server_type(path, source, **options) as server:
        path.chmod(0o600)
        thread = Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            path.unlink(missing_ok=True)
