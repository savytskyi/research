"""Supervise the crypto feed workers and serve their combined market data on one local socket.

The collector runs on its own, so the web server and plugins can restart without
interrupting an exchange connection or a recording.
"""

import json
import logging
from os import environ, getpid, getppid
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace

import requests

import backend.storage as storage
from backend.common import app_settings
from backend.common.common import ROOT, atomic_write_json
from backend.common.file_lock import LOCK_BUSY, state_lock

from .book_source import BookSource
from .book_stream import encode, serve_books
from .catalog import (
    CLIENTS,
    GROUPS,
    SELECTION,
    catalog_path,
    instruments,
    load,
    now_ms,
    public_instrument,
    refresh,
    selection,
)
from .flow_capture import compact
from .flow_routes import ROUTES
from .flow_storage import FlowStorage
from .funding_live import collect_funding
from .gateway import GatewayServer, Publications
from .http import Throttled
from .model import EXCHANGES
from .spot_venues import SOCKETS
from .workers import PROTOCOL, PROTOCOL_MISMATCH, WORKERS, route_owner

log = logging.getLogger(__name__)

# Workers publish every two seconds. A longer silence means the process is stuck.
SILENT_SECONDS = 60
STOP_SECONDS = 45
STATUS = "state/crypto_collector.json"


class Worker:
    """One supervised feed process."""

    def __init__(self, name, directory, publications):
        self.name = name
        self.path = Path(directory) / name
        self.publications = publications
        self.process = None
        self.started_at = None
        self.seen = None
        self.starts = 0
        self.last_exit = None
        self.health = {}
        self.outdated = False

    def supervise(self, stop):
        delay = 1
        while not stop.is_set():
            started = monotonic()
            try:
                self.launch()
            except OSError as error:
                log.error("Crypto worker %s could not start: %s", self.name, error)
                stop.wait(delay)
                delay = min(delay * 2, 60)
                continue
            if stop.is_set():
                self.terminate()
            with self.process:
                for line in self.process.stdout:
                    # A killed worker can leave half a line behind.
                    if line.endswith(b"\n"):
                        self.receive(line)
            code = self.process.returncode
            self.health = {}
            self.publications.publish(self.name, self.frame())
            self.last_exit = dict(code=code, at=now_ms())
            if code == PROTOCOL_MISMATCH:
                self.outdated = True
                return
            if stop.is_set():
                return
            log.error("Crypto worker %s exited with code %s", self.name, code)
            if monotonic() - started > 60:
                delay = 1
            stop.wait(delay)
            delay = min(delay * 2, 60)

    def frame(self):
        return encode(dict(source=self.name, live={}, flow={})) + b"\n"

    def command(self):
        return [
            sys.executable,
            "-m",
            "backend.markets.crypto.live",
            self.name,
            str(self.path),
            str(PROTOCOL),
        ]

    def launch(self):
        self.seen = monotonic()
        self.started_at = now_ms()
        self.starts += 1
        self.process = subprocess.Popen(
            self.command(),
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def receive(self, line):
        self.seen = monotonic()
        if line.startswith(b'{"health"'):
            self.health = json.loads(line)["health"]
        else:
            self.publications.publish(self.name, line)

    def running(self):
        return self.process is not None and self.process.poll() is None

    def reload(self):
        if self.running():
            try:
                self.process.stdin.write(b"reload\n")
                self.process.stdin.flush()
            except OSError:
                pass  # The process is exiting. Its successor reads current settings.

    def restart_if_silent(self):
        silent = monotonic() - (self.seen or monotonic())
        if self.running() and silent > SILENT_SECONDS:
            log.error("Crypto worker %s stopped responding", self.name)
            self.process.kill()

    def terminate(self):
        if self.running():
            self.process.terminate()

    def transports(self):
        reported = self.health.get("transports", {})
        return {
            route: reported.get(route, "disconnected")
            for route in ROUTES
            if route_owner(route) == self.name
        }

    def status(self):
        return dict(
            pid=self.process.pid if self.running() else None,
            started_at=self.started_at,
            starts=self.starts,
            last_exit=self.last_exit,
            silent_seconds=round(monotonic() - self.seen, 1) if self.seen else None,
            **self.health,
        )


def catalog_feed(root, exchange, group, stop, active=lambda: True):
    delay = 0
    with requests.Session() as session:
        client = CLIENTS[exchange](session)
        while not stop.wait(delay):
            if not active():
                delay = 1
                continue
            delay = 90
            try:
                refresh(root, exchange, group, client)
            except Throttled as error:
                delay = error.delay
                log.warning("%s %s discovery: %s", exchange, group, error)
            except Exception:
                log.exception("%s %s discovery failed", exchange, group)


def catalog_snapshot(catalog, snapshots):
    listings = {key: public_instrument(item) for key, item in catalog.items()}
    for snapshot in snapshots:
        for key, row in snapshot.get("listings", {}).items():
            if key in listings:
                listings[key]["ticker"] = row.get("ticker")
    return list(listings.values())


def funding_items(ids, catalog):
    """Leased perpetuals whose settlement history the collector can refresh."""
    items = (catalog.get(key) for key in ids)
    return tuple(
        item
        for item in items
        if item is not None
        and item.status == "trading"
        and item.market == "perp"
        and (
            (
                item.exchange == "binance"
                and item.family == "usd-m"
                and item.specs.get("contractType") == "PERPETUAL"
            )
            or (item.exchange == "hyperliquid" and not item.family)
        )
    )[:96]


def modified(paths):
    stamps = []
    for path in paths:
        try:
            stamps.append(path.stat().st_mtime_ns)
        except FileNotFoundError:
            stamps.append(None)
    return stamps


class Collector:
    def __init__(self, socket_path, directory, *, plugins):
        self.socket_path = socket_path
        self.plugins = plugins
        self.stop = Event()
        self.changed = Event()
        self.storage = storage.for_root(ROOT)
        self.source = BookSource(None, None, self.storage, self.changed)
        self.funding = SimpleNamespace(funding_items=())
        self.publications = Publications()
        self.workers = {
            name: Worker(name, directory, self.publications) for name in WORKERS
        }
        self.supervisors = []
        self.extra_groups = tuple((venue, "spot") for venue in SOCKETS)
        self.paths = [
            ROOT / "state" / SELECTION,
            *(catalog_path(ROOT, *group) for group in (*GROUPS, *self.extra_groups)),
        ]
        self.catalog = {}
        self.stamps = None
        self.started_at = now_ms()

    def background(self, target, *args):
        thread = Thread(target=target, args=args, name=target.__name__, daemon=True)
        thread.start()
        return thread

    def start(self):
        for group in GROUPS:
            self.background(catalog_feed, ROOT, *group, self.stop)
        if self.plugins:
            for venue, group in self.extra_groups:
                self.background(
                    catalog_feed,
                    ROOT,
                    venue,
                    group,
                    self.stop,
                    lambda venue=venue: self.source.active_venue(venue),
                )
            self.background(collect_funding, self.storage, self.funding, self.stop)
        self.background(compact, FlowStorage(ROOT), (*EXCHANGES, *SOCKETS), self.stop)
        self.supervisors = [
            self.background(worker.supervise, self.stop)
            for worker in self.workers.values()
        ]

    def refresh_catalog(self):
        """Publish new listings. Workers reload only when a listing or setting changed."""
        stamps = modified(self.paths)
        if stamps == self.stamps:
            return
        if self.stamps is None or stamps[1:] != self.stamps[1:]:
            snapshots = [load(path) for path in self.paths[1:]]
            self.catalog = instruments(ROOT, snapshots=snapshots)
            conventional = {
                key: item
                for key, item in self.catalog.items()
                if item.exchange in EXCHANGES and item.market != "future"
            }
            listings = catalog_snapshot(conventional, snapshots)
            self.publications.publish("catalog", encode(dict(catalog=listings)) + b"\n")
        self.stamps = stamps
        revision = self.source.revision
        self.source.update_catalog(self.catalog, selection(ROOT))
        if self.source.revision != revision:
            for worker in self.workers.values():
                worker.reload()

    def write_status(self):
        atomic_write_json(
            dict(
                pid=getpid(),
                started_at=self.started_at,
                updated_at=now_ms(),
                workers={name: w.status() for name, w in self.workers.items()},
            ),
            ROOT / STATUS,
        )

    def serve(self, alive):
        next_status = 0
        self.refresh_catalog()
        self.start()
        with serve_books(
            self.socket_path,
            self.source,
            GatewayServer,
            workers=self.workers,
            publications=self.publications,
            plugins=self.plugins,
        ):
            while alive() and not self.stop.is_set():
                self.changed.clear()
                self.refresh_catalog()
                plans, _ = self.source.plans()
                self.funding.funding_items = funding_items(
                    plans["funding"], self.catalog
                )
                now = monotonic()
                if now >= next_status:
                    self.write_status()
                    next_status = now + 10
                for worker in self.workers.values():
                    worker.restart_if_silent()
                    if worker.outdated:
                        log.error("Restarting the collector to match its new workers")
                        return
                self.changed.wait(0.5)

    def close(self):
        self.stop.set()
        for worker in self.workers.values():
            worker.terminate()
        deadline = monotonic() + STOP_SECONDS
        for supervisor in self.supervisors:
            supervisor.join(max(0, deadline - monotonic()))
        for worker in self.workers.values():
            if worker.running():
                log.error("Crypto worker %s did not stop in time", worker.name)
                worker.process.kill()


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    parent = getppid()
    # The web server passes the path to a collector it owns. A service reads it from .env.
    socket_path = environ.get("SR_CRYPTO_SOCKET")
    if socket_path and parent == 1:
        return 0
    socket_path = socket_path or app_settings.get("SR_CRYPTO_SOCKET", ROOT)
    if not socket_path:
        log.error("Set SR_CRYPTO_SOCKET to the collector's socket path")
        return 64
    Path(socket_path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with state_lock("crypto_collector", blocking=False, root=ROOT) as acquired:
        if not acquired:
            log.error("Another crypto collector is running")
            return LOCK_BUSY
        # Worker sockets need a short path. Unix limits it to about 100 characters.
        with TemporaryDirectory(prefix="sr-crypto-", dir="/tmp") as directory:
            collector = Collector(
                socket_path,
                directory,
                plugins=app_settings.get("SR_PLUGIN_TRUSTED_LOCAL", ROOT) == "1",
            )
            signal.signal(signal.SIGTERM, lambda *_: collector.stop.set())
            signal.signal(signal.SIGINT, lambda *_: collector.stop.set())
            try:
                # A collector started by the web server follows it down.
                collector.serve(lambda: getppid() == parent)
            finally:
                collector.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
