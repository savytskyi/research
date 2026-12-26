"""Read-only HTTP client for the free public Polymarket APIs.

Only GET (and the read-only POST /books batch) endpoints are used; no credentials, no orders.
- Gamma (https://gamma-api.polymarket.com): events, markets, search. Pages above 50 rows are
  served gzip-only, so every request advertises gzip.
- CLOB (https://clob.polymarket.com): order books and price history.

Requests are spaced by ``min_interval`` seconds and retried on 429 / 5xx / network errors with
exponential backoff (Retry-After honoured). Standard library only, so the module stays isolated.
"""

import gzip
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from backend.common.data_providers import require

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
USER_AGENT = "market-intelligence-collector/1.0"
RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}


class PolymarketError(Exception):
    pass


class Client:
    def __init__(
        self,
        min_interval=0.35,
        max_attempts=4,
        timeout=30,
        sleep=time.sleep,
        opener=None,
    ):
        self.min_interval = min_interval
        self.max_attempts = max_attempts
        self.timeout = timeout
        self.sleep = sleep
        self.opener = opener or urllib.request.urlopen
        self.requests = 0
        self._last = 0.0

    def _wait(self):
        delay = self._last + self.min_interval - time.monotonic()
        if delay > 0:
            self.sleep(delay)
        self._last = time.monotonic()

    def request(self, url, params=None, body=None):
        if params:
            url = f"{url}?{urllib.parse.urlencode(params, doseq=True)}"
        data = json.dumps(body).encode() if body is not None else None
        headers = {
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
            "User-Agent": USER_AGENT,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        last_error = None
        for attempt in range(self.max_attempts):
            require("polymarket")
            self._wait()
            self.requests += 1
            try:
                with self.opener(
                    urllib.request.Request(url, data=data, headers=headers),
                    timeout=self.timeout,
                ) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    return json.loads(raw)
            except urllib.error.HTTPError as e:
                if e.code not in RETRY_STATUS:
                    detail = e.read()[:300].decode("utf-8", "replace")
                    raise PolymarketError(f"HTTP {e.code} for {url}: {detail}") from e
                last_error = f"HTTP {e.code}"
                from backend.common.http import retry_after_seconds

                retry_after = e.headers.get("Retry-After") if e.headers else None
                parsed_retry = (
                    retry_after_seconds(retry_after, default=None)
                    if retry_after not in (None, "")
                    else None
                )
                backoff = parsed_retry if parsed_retry is not None else 2**attempt
            except (
                urllib.error.URLError,
                TimeoutError,
                ConnectionError,
                json.JSONDecodeError,
            ) as e:
                last_error = f"{type(e).__name__}: {e}"
                backoff = 2**attempt
            if attempt + 1 < self.max_attempts:
                self.sleep(min(backoff, 30))
        raise PolymarketError(
            f"{last_error} for {url} after {self.max_attempts} attempts"
        )

    # ------------------------------------------------------------------ Gamma
    def events(self, **params):
        return self.request(f"{GAMMA}/events", params)

    def events_by_id(self, ids):
        return (
            self.request(f"{GAMMA}/events", {"id": list(ids), "limit": len(ids)})
            if ids
            else []
        )

    def search(self, query, page=1, status="all", limit=50):
        return self.request(
            f"{GAMMA}/public-search",
            {
                "q": query,
                "page": page,
                "limit_per_type": limit,
                "events_status": status,
                "keep_closed_markets": 1,
                "search_tags": "false",
                "search_profiles": "false",
            },
        )

    # ------------------------------------------------------------------ CLOB
    def books(self, token_ids):
        return (
            self.request(f"{CLOB}/books", body=[{"token_id": t} for t in token_ids])
            if token_ids
            else []
        )

    def price_history(self, token_id, fidelity=60):
        data = self.request(
            f"{CLOB}/prices-history",
            {"market": token_id, "interval": "max", "fidelity": fidelity},
        )
        return data.get("history", []) if isinstance(data, dict) else []
