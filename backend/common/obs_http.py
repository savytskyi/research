"""HTTP instrumentation for collectors (requests and urllib), installed by lib/obs_boot/sitecustomize.py.

Logged individually to the ``http`` stream (``http.request``): failures (timeouts, connection errors), non-2xx
responses, rate-limit signals (HTTP 429, ``Retry-After``, ``X-RateLimit-*``/``RateLimit-*`` headers at or below 10%
remaining), slow requests (> ``SR_HTTP_SLOW_MS``, default 10 000) and large responses (> 20 MB). Everything else
is aggregated per host into ``http.summary`` events (every 60 s while active and at exit): request count, bytes,
total/max duration, status counts. URLs are logged as scheme://host/path; query strings are dropped (they carry
API keys). Response bodies are never logged.

Requests to retired providers (FRED and ALFRED) are refused before they are sent, whichever client or call site
issues them.
"""

import atexit
import os
import threading
import time
from urllib.parse import urlsplit

from backend.common import obs

_lock = threading.Lock()
_hosts = {}
_installed = False
_last_flush = time.time()
LARGE_BYTES = 20 * 2**20
RATE_HEADERS = (
    "retry-after",
    "x-ratelimit-remaining",
    "x-ratelimit-limit",
    "x-ratelimit-reset",
    "ratelimit-remaining",
    "ratelimit-limit",
    "ratelimit-reset",
    "x-rate-limit-remaining",
    "x-rate-limit-limit",
)


RETIRED_HOSTS = frozenset(
    {"api.stlouisfed.org", "fred.stlouisfed.org", "alfred.stlouisfed.org"}
)


class RetiredProviderError(ValueError):
    pass


def refuse_retired(url):
    host = (urlsplit(str(url)).hostname or "").lower().rstrip(".")
    if host in RETIRED_HOSTS:
        raise RetiredProviderError("FRED and ALFRED collection is retired")


def _slow_ms():
    try:
        return float(os.environ.get("SR_HTTP_SLOW_MS") or 10000)
    except ValueError:
        return 10000.0


def safe_url(url):
    try:
        u = urlsplit(str(url))
        return f"{u.scheme}://{u.hostname or ''}{u.path}"[:300]
    except Exception:
        return "?"


def _rate(headers):
    out = {}
    try:
        for k in RATE_HEADERS:
            v = headers.get(k)
            if v is not None:
                out[k] = str(v)[:40]
    except Exception:
        pass
    return out


def _low_quota(rate):
    try:
        remaining = float(
            rate.get("x-ratelimit-remaining")
            or rate.get("ratelimit-remaining")
            or rate.get("x-rate-limit-remaining")
        )
        limit = float(
            rate.get("x-ratelimit-limit")
            or rate.get("ratelimit-limit")
            or rate.get("x-rate-limit-limit")
        )
        return limit > 0 and remaining <= 0.1 * limit
    except (TypeError, ValueError):
        return False


def record(method, url, ms, status=None, size=None, headers=None, error=None):
    host = urlsplit(str(url)).hostname or "?"
    rate = _rate(headers) if headers is not None else {}
    with _lock:
        h = _hosts.setdefault(
            host,
            {
                "requests": 0,
                "bytes": 0,
                "total_ms": 0.0,
                "max_ms": 0.0,
                "status": {},
                "errors": 0,
            },
        )
        h["requests"] += 1
        h["bytes"] += int(size or 0)
        h["total_ms"] += ms
        h["max_ms"] = max(h["max_ms"], ms)
        key = str(status) if status is not None else "error"
        h["status"][key] = h["status"].get(key, 0) + 1
        if error is not None:
            h["errors"] += 1
    notable = (
        error is not None
        or status is None
        or not (200 <= int(status) < 400)
        or status == 429
        or "retry-after" in rate
        or _low_quota(rate)
        or ms >= _slow_ms()
        or (size or 0) >= LARGE_BYTES
    )
    if notable:
        level = (
            "error"
            if error is not None or (status and int(status) >= 500)
            else "warning"
        )
        if status == 429 or "retry-after" in rate:
            kind = "http.rate_limited"
        elif error is not None and "timeout" in type(error).__name__.lower():
            kind = "http.timeout"
        else:
            kind = "http.request"
        obs.event(
            kind,
            stream="http",
            level=level,
            method=method,
            url=safe_url(url),
            status=status,
            ms=round(ms, 1),
            bytes=size,
            rate_limit=rate or None,
            error_type=type(error).__name__ if error is not None else None,
            error=str(error)[:500] if error is not None else None,
        )
    _maybe_flush()


def _maybe_flush():
    global _last_flush
    if time.time() - _last_flush >= 60:
        flush("periodic")


def flush(reason="exit"):
    global _last_flush
    with _lock:
        data = {
            h: dict(v, total_ms=round(v["total_ms"], 1), max_ms=round(v["max_ms"], 1))
            for h, v in _hosts.items()
        }
        _hosts.clear()
        _last_flush = time.time()
    if data:
        obs.event("http.summary", stream="http", reason=reason, hosts=data)


def retry(url, attempt, reason, wait_s=None):
    """Called by lib.http and collectors that retry: one event per retry."""
    obs.event(
        "http.retry",
        stream="http",
        level="warning",
        url=safe_url(url),
        attempt=attempt,
        reason=str(reason)[:300],
        wait_s=wait_s,
    )


def install():
    global _installed
    if _installed:
        return
    _installed = True
    atexit.register(flush)
    try:
        import requests.adapters

        original = requests.adapters.HTTPAdapter.send

        def send(self, request, *args, **kwargs):
            refuse_retired(request.url)
            started = time.perf_counter()
            try:
                response = original(self, request, *args, **kwargs)
            except Exception as exc:
                record(
                    request.method,
                    request.url,
                    (time.perf_counter() - started) * 1000,
                    error=exc,
                )
                raise
            try:
                length = response.headers.get("Content-Length")
                size = (
                    int(length)
                    if length and length.isdigit()
                    else (
                        len(response._content)
                        if getattr(response, "_content", False) not in (False, None)
                        else None
                    )
                )
                record(
                    request.method,
                    request.url,
                    (time.perf_counter() - started) * 1000,
                    response.status_code,
                    size,
                    response.headers,
                )
            except Exception:
                pass
            return response

        requests.adapters.HTTPAdapter.send = send
    except Exception:
        pass
    try:
        import urllib.request

        original_open = urllib.request.OpenerDirector.open

        def open_(self, fullurl, *args, **kwargs):
            url = (
                fullurl
                if isinstance(fullurl, str)
                else getattr(fullurl, "full_url", "?")
            )
            refuse_retired(url)
            started = time.perf_counter()
            try:
                response = original_open(self, fullurl, *args, **kwargs)
            except Exception as exc:
                status = getattr(exc, "code", None)
                record(
                    "GET",
                    url,
                    (time.perf_counter() - started) * 1000,
                    status,
                    headers=getattr(exc, "headers", None),
                    error=None if status else exc,
                )
                raise
            try:
                length = response.headers.get("Content-Length")
                record(
                    "GET",
                    url,
                    (time.perf_counter() - started) * 1000,
                    getattr(response, "status", None),
                    int(length) if length and length.isdigit() else None,
                    response.headers,
                )
            except Exception:
                pass
            return response

        urllib.request.OpenerDirector.open = open_
    except Exception:
        pass
