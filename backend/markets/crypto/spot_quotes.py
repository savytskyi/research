"""Coalesced, ephemeral public spot BBO for preliminary research."""

import logging
from concurrent.futures import ThreadPoolExecutor
from threading import Lock, Thread
from time import monotonic

import requests

from .binance import SPOT as BN_SPOT
from .binance import Binance
from .catalog import now_ms
from .http import Throttled
from .kraken import SPOT as KR_SPOT
from .kraken import Kraken
from .spot_venues import SpotCatalog

log = logging.getLogger(__name__)
POLL_SECONDS = 90
VENUES = ("binance", "kraken", "bitstamp", "okx")


def top(venue):
    with requests.Session() as session:
        start = now_ms()
        if venue == "binance":
            data = Binance(session).query(BN_SPOT + "/api/v3/ticker/bookTicker")
            raw = [
                (
                    r["symbol"],
                    r["bidPrice"],
                    r["askPrice"],
                    r["bidQty"],
                    r["askQty"],
                    None,
                )
                for r in data
            ]
        elif venue == "kraken":
            data = Kraken(session).get(KR_SPOT + "/Ticker")
            raw = [
                (key, r["b"][0], r["a"][0], r["b"][2], r["a"][2], None)
                for key, r in data["result"].items()
            ]
        elif venue == "bitstamp":
            data = SpotCatalog(session).query("https://www.bitstamp.net/api/v2/ticker/")
            raw = [
                (
                    r["pair"].replace("/", "").lower(),
                    r["bid"],
                    r["ask"],
                    None,
                    None,
                    int(r["timestamp"]) * 1000,
                )
                for r in data
            ]
        else:
            data = SpotCatalog(session).query(
                "https://openapi.okx.com/api/v5/market/tickers?instType=SPOT"
            )
            if data["code"] != "0":
                raise ValueError("OKX spot ticker request failed")
            raw = [
                (
                    r["instId"],
                    r["bidPx"],
                    r["askPx"],
                    r["bidSz"],
                    r["askSz"],
                    int(r["ts"]),
                )
                for r in data["data"]
            ]
        end = now_ms()
    return {
        f"{venue}:spot:{symbol}": dict(
            bid=bid,
            ask=ask,
            bid_size=bsize,
            ask_size=asize,
            start=start if event is None else min(start, event),
            end=end if event is None else max(end, event),
        )
        for symbol, bid, ask, bsize, asize, event in raw
    }


def snapshot(cooldowns=None):
    quotes = {}
    cooldowns = {} if cooldowns is None else cooldowns
    with ThreadPoolExecutor(max_workers=len(VENUES)) as pool:
        futures = {
            venue: pool.submit(top, venue)
            for venue in VENUES
            if monotonic() >= cooldowns.get(venue, 0)
        }
        for venue, work in futures.items():
            try:
                quotes.update(work.result())
            except Throttled as error:
                cooldowns[venue] = monotonic() + error.delay
                log.warning("Public spot BBO request throttled for %s", venue)
            except (OSError, ValueError, TypeError, KeyError, IndexError):
                log.warning(
                    "Public spot BBO request failed for %s", venue, exc_info=True
                )
    return quotes


class SpotQuotes:
    def __init__(self):
        self.lock = Lock()
        self.latest = {}
        self.due = 0
        self.pending = False
        self.revision = 0
        self.cooldowns = {}

    def view(self, after):
        with self.lock:
            now = monotonic()
            if now >= self.due and not self.pending:
                self.due = now + POLL_SECONDS
                self.pending = True
                Thread(target=self.refresh, daemon=True).start()
            if after == self.revision:
                return {"revision": self.revision}
            return {"revision": self.revision, "quotes": self.latest}

    def refresh(self):
        quotes = {}
        try:
            quotes = snapshot(self.cooldowns)
        finally:
            with self.lock:
                self.latest = quotes
                self.revision += 1
                self.pending = False
