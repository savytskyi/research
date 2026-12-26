"""Bounded settlement refresh for the shared crypto collector."""

import logging

import requests

from backend.common.data_providers import enabled, provider_for_url

from .catalog import CLIENTS, now_ms
from .http import Throttled
from .model import DAY, HOUR
from .store import append, existing
from .streams import URLS

log = logging.getLogger(__name__)
VENUES = {"binance": "binance-usd", "hyperliquid": "hyperliquid"}


def coverage(db, item):
    with existing(db, heavy=True) as con:
        if con is None:
            return None, None
        return con.execute(
            """SELECT min(time_ms), max(time_ms) FROM crypto_observations
            WHERE instrument=? AND feed='funding'""",
            [item.id],
        ).fetchone()


def refresh(db, client, item, now, backfilled):
    start = max(now - 91 * DAY, item.listed_at or 0)
    first, last = coverage(db, item)
    ranges = []
    if not backfilled and first is not None and first > start + 8 * HOUR:
        ranges.append((start, first - 1))
    if last is None or now - last >= HOUR:
        ranges.append((max(start, last + 1 if last is not None else start), now))
    rows = [
        (item, "funding", row)
        for lower, upper in ranges
        for page in client.pages(item, "funding", lower, upper)
        for row in page
    ]
    if rows:
        append(db, rows, priority="bulk")


def collect_funding(storage, state, stop):
    """Reuse the provider clients and storage without blocking live depth or quotes."""
    backfilled = set()
    due = {}
    with requests.Session() as session:
        clients = {venue: CLIENTS[venue](session) for venue in VENUES}
        while not stop.wait(10):
            now = now_ms()
            processed = 0
            for item in state.funding_items:
                if stop.is_set():
                    return
                provider = provider_for_url(URLS[VENUES[item.exchange]])
                if due.get(item.id, 0) > now or not enabled(provider):
                    continue
                if processed >= 8:
                    break
                processed += 1
                try:
                    refresh(
                        storage.database_for(item.exchange),
                        clients[item.exchange],
                        item,
                        now,
                        item.id in backfilled,
                    )
                    backfilled.add(item.id)
                    due[item.id] = now + 5 * 60_000
                except Throttled as error:
                    due[item.id] = now + max(300_000, int(error.delay * 1000))
                    break
                except Exception:
                    due[item.id] = now + 600_000
                    log.exception("%s funding refresh failed", item.id)
