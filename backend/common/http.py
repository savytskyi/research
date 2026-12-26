from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import partial
import math
import time
import urllib.error
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from backend.common import browser

from backend.common.data_providers import collection_url

UA = "oil-data-collectors/2.0 (+manual research collector)"

# These publishers' edges answer 403 to unregistered client names and accept the HTTP
# library's own identifier, which is what sends the request. Neither publishes a
# User-Agent requirement. Do not add hosts that refuse automated access as a policy.
STANDARD_CLIENT_HOSTS = ("eia.gov", "doleta.gov")


def default_agent(url):
    """The application identifier, or the HTTP library's own one where only that is accepted."""
    host = urlparse(url).hostname or ""
    if any(host == h or host.endswith("." + h) for h in STANDARD_CLIENT_HOSTS):
        return requests.utils.default_user_agent()
    return UA


def retain_html_evidence(raw_dir, url, content, upstream_at=None):
    """Archive mutable HTML caches without inventing legacy fetch timestamps."""
    import hashlib
    import json
    from backend.common.common import atomic_write_bytes, atomic_write_json, utc_now

    sha = hashlib.sha256(content).hexdigest()
    payload = raw_dir / "payloads" / f"{sha}.html"
    if payload.exists() and payload.read_bytes() != content:
        raise ValueError("HTML evidence checksum mismatch; mutable cache retained")
    if not payload.exists():
        atomic_write_bytes(payload, content)
    identity = hashlib.sha256(
        json.dumps([url, sha, upstream_at], sort_keys=True).encode()
    ).hexdigest()
    receipt = raw_dir / "receipts" / f"{identity}.json"
    if not receipt.exists():
        atomic_write_json(
            dict(
                source_url=url,
                sha256=sha,
                payload=str(payload.relative_to(raw_dir)),
                captured_at=utc_now(),
                upstream_fetched_at=upstream_at,
                encoding="UTF-8 decoded HTML cache evidence",
            ),
            receipt,
        )
    return sha


# Hosts with frequent brief outages (StatCan WDS: read timeouts, 503s, dropped
# connections, notably at weekends). Retried by collectors that use their own HTTP stack.
FLAKY_HOSTS = ("statcan.gc.ca",)


def transient(exc):
    """Timeouts, dropped connections and 5xx; never 4xx or parse errors."""
    if isinstance(exc, requests.exceptions.SSLError):
        return False
    if isinstance(exc, requests.HTTPError):
        return exc.response is not None and exc.response.status_code >= 500
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code >= 500
    return isinstance(
        exc,
        (
            requests.Timeout,
            requests.ConnectionError,
            requests.exceptions.ChunkedEncodingError,
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
        ),
    )


def flaky_host(url):
    host = urlparse(url).hostname or ""
    return any(host == h or host.endswith("." + h) for h in FLAKY_HOSTS)


def retry_flaky(call, url, waits=(30, 90), sleep=time.sleep):
    """Run call(); for FLAKY_HOSTS retry transient failures after each wait in turn."""
    for wait in waits if flaky_host(url) else ():
        try:
            return call()
        except Exception as exc:
            if not transient(exc):
                raise
            try:
                from backend.common import obs_http

                obs_http.retry(url, None, type(exc).__name__, wait_s=wait)
            except Exception:
                pass
            sleep(wait)
    return call()


def mount_https_retries(
    session, *, total, allowed_methods=Retry.DEFAULT_ALLOWED_METHODS
):
    """Configure HTTPS transport retries for a caller-owned session."""
    session.mount(
        "https://",
        HTTPAdapter(
            max_retries=Retry(
                total=total,
                backoff_factor=1,
                status_forcelist=[429, 500, 502, 503, 504],
                allowed_methods=allowed_methods,
                retry_after_max=MAX_RETRY_AFTER,
            )
        ),
    )


MAX_RETRY_AFTER = 60


def retry_after_seconds(value, *, default=0, now=None):
    """Parse Retry-After seconds or an HTTP date."""
    if value in (None, ""):
        return default
    try:
        delay = float(value)
    except (TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            reference = (
                datetime.now(timezone.utc)
                if now is None
                else datetime.fromtimestamp(now, timezone.utc)
                if isinstance(now, (int, float))
                else now
            )
            delay = (parsed - reference).total_seconds()
        except (TypeError, ValueError, IndexError, OverflowError):
            return default
    return max(0.0, delay) if math.isfinite(delay) else default


def get(
    url,
    params=None,
    timeout=90,
    retries=3,
    allow_redirects=True,
    user_agent=UA,
    retry_rate_limited=True,
    *,
    session=None,
    headers=None,
    max_retry_after=MAX_RETRY_AFTER,
    provider=None,
):
    """GET with bounded retries. Set retry_rate_limited=False to surface 429 immediately."""
    return request(
        "GET",
        url,
        params=params,
        timeout=timeout,
        retries=retries,
        allow_redirects=allow_redirects,
        user_agent=user_agent,
        retry_rate_limited=retry_rate_limited,
        session=session,
        headers=headers,
        max_retry_after=max_retry_after,
        provider=provider,
    )


def request(
    method,
    url,
    *,
    session=None,
    headers=None,
    params=None,
    timeout=90,
    retries=1,
    allow_redirects=True,
    user_agent=UA,
    retry_rate_limited=True,
    max_retry_after=MAX_RETRY_AFTER,
    provider=None,
    **kwargs,
):
    """Send a request, optionally using the caller's session. Retries are opt-in.

    A server's Retry-After is followed up to max_retry_after seconds. A longer delay
    surfaces the original HTTP error, and the scheduler's own retry takes over.
    """
    if retries < 1:
        raise ValueError("retries must be at least one")
    method = method.upper()
    request_headers = requests.structures.CaseInsensitiveDict()
    if user_agent is not None:
        request_headers["User-Agent"] = (
            default_agent(url) if user_agent == UA else user_agent
        )
    request_headers.update(headers or {})
    for attempt in range(retries):
        collection_url(url, provider=provider)
        try:
            # A separate connect timeout prevents a broken host from consuming the
            # entire read-timeout budget before a connection is established.
            request_timeout = (
                (10, timeout) if isinstance(timeout, (int, float)) else timeout
            )
            if (
                method == "GET"
                and session is None
                and not headers
                and not kwargs
                and browser.handles(url)
            ):
                # CAPTCHA-protected host with a person-verified Chrome session open.
                r = browser.get(url, params=params, timeout=timeout)
            else:
                transport = session if session is not None else requests
                send = (
                    transport.get
                    if method == "GET"
                    else partial(transport.request, method)
                )
                r = send(
                    url,
                    params=params,
                    timeout=request_timeout,
                    headers=request_headers,
                    allow_redirects=allow_redirects,
                    **kwargs,
                )
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            status = e.response.status_code if e.response is not None else None
            retryable = (
                transient(e)
                if status is None
                else status >= 500
                or status in ({408, 425, 429} if retry_rate_limited else {408, 425})
            )
            wait = 1.5 * (attempt + 1)
            if status in (429, 503):
                wait = max(
                    wait, retry_after_seconds(e.response.headers.get("Retry-After"))
                )
                if wait > max_retry_after:
                    retryable = False
            if kwargs.get("stream") and e.response is not None:
                e.response.close()
            if not retryable or attempt + 1 >= retries:
                raise
            try:
                from backend.common import obs_http

                obs_http.retry(
                    url,
                    attempt + 1,
                    f"{type(e).__name__} status={status}",
                    wait_s=wait,
                )
            except Exception:
                pass
            time.sleep(wait)
