"""Bounded official API client. No invented offset/page continuation protocol."""

from datetime import datetime, timezone
import hashlib
import json
import time
import requests
from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json
from backend.common.http import UA
from backend.common.quota import (
    Limit,
    Quota,
    QuotaExhausted,
    replenished_in,
    retry_after,
)
from .mapping import deduplicate

from backend.common.data_providers import require

BASE = "https://comtradeapi.un.org/"
DAILY_ALLOWANCE = (
    500  # free registered key: 500 calls/day, 1 call/second, 100k records/call
)


class BudgetReached(QuotaExhausted):
    """Normal resumable stop, not a successful complete backfill."""


class RunBudgetReached(BudgetReached):
    """Our own COMTRADE_REQUEST_BUDGET per-run cap, not the provider's quota."""


def _text(response):
    text = getattr(response, "text", None)
    return text if isinstance(text, str) else ""


class Client:
    def __init__(
        self,
        root,
        key,
        *,
        budget=100,
        daily_limit=450,
        transport=requests.get,
        sleep=time.sleep,
        clock=time.time,
    ):
        self.root, self.key = root, key
        self.public = not bool(key)
        self.budget, self.daily_limit = budget, min(daily_limit, 450)
        self.transport, self.sleep, self.clock = transport, sleep, clock
        if not isinstance(budget, int) or budget < 1 or self.daily_limit < 1:
            raise ValueError("Comtrade request budgets must be positive")
        self.calls = 0
        self.quota = Quota(
            root,
            "comtrade",
            (Limit("requests", "day", DAILY_ALLOWANCE, self.daily_limit),),
            min_interval=4.1 if self.public else 1.1,
            clock=clock,
            sleep=sleep,
        )
        legacy = root / "state/comtrade_http.json"
        if legacy.exists() and self.quota.is_new():
            # One-time migration of the former private ledger; it is no longer written.
            old = json.loads(legacy.read_text())
            self.quota.seed(
                "requests",
                old.get("day", ""),
                old.get("calls", 0),
                old.get("next_at", 0) if old.get("cooldown_status", 429) == 429 else 0,
            )
        self.archives = []

    def request(self, path, params):
        if self.public and path.startswith("data/v1/getDa/"):
            path = path.replace("data/v1/getDa/", "public/v1/getDa/", 1)
        for attempt in range(4):
            require("comtrade", self.root)
            if self.calls >= self.budget:
                raise RunBudgetReached(
                    f"run request budget of {self.budget} reached (COMTRADE_REQUEST_BUDGET)"
                )
            try:
                self.quota.acquire()  # reserved before sending, including retries; paces 1 call/s
            except QuotaExhausted as exc:
                raise BudgetReached(str(exc)) from None
            self.calls += 1
            try:
                response = self.transport(
                    BASE + path,
                    params=params,
                    timeout=(10, 60),
                    headers={
                        "User-Agent": UA,
                        **({"Ocp-Apim-Subscription-Key": self.key} if self.key else {}),
                    },
                    allow_redirects=False,
                )
            except requests.RequestException:
                if attempt == 3:
                    raise RuntimeError(
                        "Comtrade transport failed (credentials omitted)"
                    ) from None
                self.sleep(2**attempt)
                continue
            if response.status_code == 403 and "quota" in _text(response).lower():
                # APIM: "Out of call volume quota. Quota will be replenished in HH:MM:SS."
                try:
                    self.quota.exhaust(
                        "Comtrade daily call volume quota exhausted (HTTP 403)",
                        "requests",
                        replenished_in(_text(response)),
                    )
                except QuotaExhausted as exc:
                    raise BudgetReached(str(exc)) from None
            if response.status_code == 429:
                delay = retry_after(response.headers, self.clock())
                if delay is None:
                    delay = replenished_in(_text(response))
                if delay is None and attempt < 2:
                    delay = 2 ** (
                        attempt + 1
                    )  # unexplained 429: brief backoff, then stop
                try:
                    self.quota.throttled(delay, "Comtrade HTTP 429")
                except QuotaExhausted as exc:
                    raise BudgetReached(str(exc)) from None
                continue
            if response.status_code >= 500:
                delay = max(
                    2 ** (attempt + 1), retry_after(response.headers, self.clock()) or 0
                )
                if attempt == 3 or delay > 2**3:
                    raise RuntimeError(
                        f"Comtrade HTTP {response.status_code}; retries exhausted or server cooldown; checkpoint retained"
                    )
                self.sleep(delay)
                continue
            if response.status_code != 200:
                raise RuntimeError(
                    f"Comtrade HTTP {response.status_code}; no snapshot replaced"
                )
            body = response.json()
            if body.get("error") or not isinstance(body.get("data"), list):
                raise ValueError("Invalid Comtrade API response; no snapshot replaced")
            content = response.content
            sha = hashlib.sha256(content).hexdigest()
            atomic_write_bytes(self.root / f"data/raw/comtrade/{sha}.json", content)
            self.archives.append(sha)
            return body
        raise BudgetReached("Comtrade rate limited on every retry; checkpoint retained")

    def trade(self, reporter, period, codes, flows=("M", "X"), cap=100000):
        if self.public:
            cap = min(cap, 500)
            if len(codes) > 1 or len(flows) > 1:
                return deduplicate(
                    [
                        row
                        for code in codes
                        for flow in flows
                        for row in self.trade(reporter, period, [code], (flow,), cap)
                    ]
                )
        params = dict(
            reporterCode=reporter,
            period=period,
            cmdCode=",".join(codes),
            flowCode=",".join(flows),
            partner2Code=0,
            customsCode="C00",
            motCode=0,
            maxRecords=cap,
            includeDesc="true",
            breakdownMode="classic",
        )
        cache_key = None
        cache_path = self.root / "state/comtrade_partial_requests.json"
        cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
        if self.public and getattr(self, "release_identity", None):
            cache_key = hashlib.sha256(
                json.dumps([params, self.release_identity], sort_keys=True).encode()
            ).hexdigest()
        retained = cache.get(cache_key) if cache_key else None
        if retained:
            content = (
                self.root / f"data/raw/comtrade/{retained['sha256']}.json"
            ).read_bytes()
            if hashlib.sha256(content).hexdigest() != retained["sha256"]:
                raise ValueError("Comtrade partial response checksum mismatch")
            body = json.loads(content)
            self.archives.append(retained["sha256"])
        else:
            body = self.request(
                "public/v1/preview/C/M/HS" if self.public else "data/v1/get/C/M/HS",
                params,
            )
            if (
                cache_key
                and len(body["data"]) < cap
                and body.get("count", len(body["data"])) == len(body["data"])
            ):
                retained = dict(
                    sha256=self.archives[-1],
                    fetched_at=datetime.fromtimestamp(
                        self.clock(), timezone.utc
                    ).isoformat(),
                )
                cache[cache_key] = retained
                atomic_write_json(cache, cache_path)
        if retained:
            body = {
                **body,
                "data": [
                    {**r, "_first_seen_at": retained["fetched_at"]}
                    for r in body["data"]
                ],
            }

        rows = body["data"]
        if len(rows) >= cap or body.get("count", len(rows)) > len(rows):
            # Partition the query, never silently publish a truncated page.
            if len(codes) > 1:
                mid = len(codes) // 2
                return deduplicate(
                    self.trade(reporter, period, codes[:mid], flows, cap)
                    + self.trade(reporter, period, codes[mid:], flows, cap)
                )
            if len(flows) > 1:
                return deduplicate(
                    self.trade(reporter, period, codes, ("M",), cap)
                    + self.trade(reporter, period, codes, ("X",), cap)
                )
            raise ValueError(
                "Truncated atomic query: bulk access needed; checkpoint not advanced"
            )
        return deduplicate(rows)
