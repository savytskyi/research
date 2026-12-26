"""Catalog, collection leases and point-in-time observations for the local market feed."""

from collections import defaultdict, deque
from dataclasses import asdict, dataclass, field
from threading import Lock

from .flow_routes import regular_flow_items
from .market_history import observations, sampled_books
from .spot_quotes import SpotQuotes
from .spot_venues import SOCKETS

CHANNELS = ("books", "marks", "bars", "delivery", "funding")


@dataclass
class Lease:
    venues: tuple = ()
    instruments: dict = field(default_factory=dict)
    events: deque | None = None
    overflow: bool = False

    def observe(self, kind, stamp, instrument, book):
        queue = self.events
        if queue is None:
            return
        if self.overflow or len(queue) >= 16_384:
            self.overflow = True
            return
        queue.append((kind, stamp, instrument, book))


class BookSource:
    def __init__(self, capture, state, storage, changed):
        self.capture = capture
        self.state = state
        self.storage = storage
        self.changed = changed
        self.lock = Lock()
        self.leases = {}
        self.listings = {}
        self.catalog_rows = ()
        self.settings = {}
        self.regular_books = ()
        self.revision = 0
        self.spot_quotes = SpotQuotes()

    def active_venue(self, venue):
        with self.lock:
            prefix = f"{venue}:spot:"
            return any(
                key.startswith(prefix) and settings.get("book") is True
                for key, settings in self.settings.items()
            ) or any(venue in entry.venues for entry in self.leases.values())

    def catalog(self, owner, request):
        venues = request.get("venues", [])
        if (
            not isinstance(venues, list)
            or len(venues) > len(SOCKETS)
            or any(
                not isinstance(venue, str) or venue not in SOCKETS for venue in venues
            )
        ):
            raise ValueError("Invalid spot catalogs")
        with self.lock:
            lease = self.leases.setdefault(owner, Lease())
            if lease.venues != tuple(venues):
                lease.venues = tuple(venues)
                self.changed.set()
            return dict(
                listings=self.catalog_rows,
                settings=self.settings,
                regular_books=self.regular_books,
                revision=self.revision,
                spot_quotes=True,
            )

    def subscribe(self, owner, request):
        instruments = {}
        for channel in CHANNELS:
            ids = request.get(channel, [])
            if (
                not isinstance(ids, list)
                or len(ids) > 512
                or any(not isinstance(key, str) or len(key) > 160 for key in ids)
            ):
                raise ValueError("Invalid subscription")
            instruments[channel] = tuple(dict.fromkeys(ids))
        record = request.get("record", False)
        if not isinstance(record, bool):
            raise ValueError("Invalid recording mode")
        with self.lock:
            lease = self.leases.setdefault(owner, Lease())
            if lease.instruments != instruments or (lease.events is not None) != record:
                lease.instruments = instruments
                lease.events = deque() if record else None
                lease.overflow = False
                self.changed.set()
        return {}

    def release(self, owner):
        with self.lock:
            if self.leases.pop(owner, None) is not None:
                self.changed.set()

    def update_catalog(self, listings, settings):
        with self.lock:
            if self.listings != listings or self.settings != settings:
                self.listings = listings
                self.catalog_rows = tuple(asdict(item) for item in listings.values())
                self.settings = settings
                self.regular_books = tuple(
                    key
                    for key, (_, _, book) in regular_flow_items(
                        listings.values(), settings
                    ).items()
                    if book
                )
                self.revision += 1

    def plans(self):
        channels = {channel: {} for channel in CHANNELS}
        taps = defaultdict(list)
        with self.lock:
            for lease in self.leases.values():
                for channel, ids in lease.instruments.items():
                    channels[channel].update(dict.fromkeys(ids))
                if lease.events is not None:
                    for key in lease.instruments.get("books", ()):
                        taps[key].append(lease.observe)
        return channels, taps

    def view(self, owner):
        with self.lock:
            lease = self.leases[owner]
            instruments = lease.instruments
            revision = self.revision
        marks = self.state.mark_view(instruments.get("marks", ()))
        ids = frozenset(instruments.get("books", ()))

        def drain(_stamp, depths, progress):
            queue = lease.events
            if queue is not None:
                confirmed = {
                    key: progress[depth.route]
                    for key, depth in depths.items()
                    if depth.route in progress
                }
                lease.events = deque()
                return queue, lease.overflow, confirmed
            return [], False, {}

        books, subscribed, stamp, (events, overflow, recorded) = (
            self.capture.validated_view(ids, drain)
        )
        return dict(
            books=books,
            subscribed=sorted(subscribed),
            stamp=stamp,
            revision=revision,
            marks=marks,
            transports=self.capture.transport_states(),
            coverage=self.capture.coverage(books.keys()),
            events=events,
            overflow=overflow,
            recorded=recorded,
        )

    def regular_depth(self, ids):
        if (
            not isinstance(ids, list)
            or not 1 <= len(ids) <= 48
            or any(not isinstance(key, str) or len(key) > 160 for key in ids)
        ):
            raise ValueError("Invalid depth selection")
        books, subscribed, stamp, _ = self.capture.validated_view(
            frozenset(ids), lambda *_: None, regular=True
        )
        return dict(
            at=stamp,
            subscribed=sorted(subscribed),
            books={
                key: (book.received, book.event, book.sequence, book.bids, book.asks)
                for key, book in books.items()
            },
        )

    def sampled_books(self, request):
        with self.lock:
            listings = self.listings
        return sampled_books(self.storage.root, listings, request)

    def observations(self, request):
        return observations(self.storage, request)
