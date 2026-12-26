"""Official notices on the shared Saudi evidence contract; bounded public polling.

No authentication, browser challenge solving, proxies or third-party fallback.
Unverified formats fail closed. Source failures never erase a committed generation.
"""

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import re
import time
import uuid
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup
from backend.collectors.monitoring.notice_rules import SOURCES
from backend.collectors.monitoring.official_sources import (
    SourceFormatError,
    official_url,
    plain_text,
)
from backend.collectors.monitoring.official_store import (
    archive,
    add_articles,
    read_snapshot,
    commit_snapshot,
    validate_snapshot,
    read_json,
    record_health,
)
from backend.common.data_providers import enabled, provider_for_url
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.source_hold import clear_hold, set_hold
from backend.collectors.monitoring.notices_config import URLS

UA = requests.utils.default_user_agent()
MAX_ARTICLES = 30
MONTHS = dict(
    zip(
        [
            "كانون الثاني",
            "شباط",
            "آذار",
            "نيسان",
            "أيار",
            "حزيران",
            "تموز",
            "آب",
            "أيلول",
            "تشرين الأول",
            "تشرين الثاني",
            "كانون الأول",
        ],
        range(1, 13),
    )
)


class AccessRestricted(ValueError):
    pass


class PublicNoticeFetcher:
    """Bounded requests with robots checks before every redirect target."""

    def __init__(self, sleeper=time.sleep, timer=time.monotonic):
        self.robots = None
        self.policy_origin = None
        self.interval = 0.5
        self.last_request = None
        self.sleeper, self.timer = sleeper, timer

    def set_policy(self, url, robots):
        self.robots = robots
        self.policy_origin = urlsplit(url).netloc.lower()
        delay = robots.crawl_delay(UA) if robots else None
        rate = robots.request_rate(UA) if robots else None
        if rate:
            delay = max(delay or 0, rate.seconds / rate.requests)
        if delay is not None and delay > 30:
            raise AccessRestricted(
                "Published crawl delay exceeds the bounded poll budget"
            )
        self.interval = max(0.5, delay or 0)

    def __call__(self, url, source):
        initial_origin = urlsplit(official_url(url, source)).netloc
        if self.policy_origin and initial_origin != self.policy_origin:
            raise AccessRestricted(
                "Cross-origin request requires a separate robots-policy check"
            )
        for _ in range(6):
            url = official_url(url, source)
            if urlsplit(url).netloc != initial_origin:
                raise AccessRestricted(
                    "Cross-origin redirect requires a separate robots-policy check"
                )
            if self.robots and not self.robots.can_fetch(UA, url):
                raise AccessRestricted(
                    "robots.txt disallows request or redirect target"
                )
            if self.last_request is not None:
                wait = self.interval - (self.timer() - self.last_request)
                if wait > 0:
                    self.sleeper(wait)
            self.last_request = self.timer()
            response = get(
                url, timeout=25, retries=1, allow_redirects=False, user_agent=UA
            )
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location")
                if not location:
                    raise SourceFormatError("Redirect lacks Location")
                url = urljoin(url, location)
                continue
            if (
                response.status_code != 200
                or not response.content
                or len(response.content) > 15_000_000
            ):
                raise SourceFormatError(
                    "Expected a nonempty public response under 15 MB"
                )
            official_url(response.url, source)
            return response
        raise SourceFormatError("Too many official redirects")


def http_status(code):
    return (
        "permission_required"
        if code in (401, 403)
        else "unavailable"
        if code in (404, 410)
        else "failed"
    )


def retry_until(value, now):
    captured = datetime.fromisoformat(now)
    try:
        if value.strip().isdigit():
            deadline = captured + timedelta(seconds=int(value))
        else:
            deadline = parsedate_to_datetime(value)
            if deadline.tzinfo is None:
                raise ValueError("Retry-After date lacks timezone")
            deadline = deadline.astimezone(timezone.utc)
        if deadline > captured:
            return deadline.isoformat(timespec="seconds")
    except (ValueError, TypeError, OverflowError):
        pass
    return (captured + timedelta(minutes=5)).isoformat(timespec="seconds")


def publication_date_ar(text):
    value = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")).strip()
    for month, number in MONTHS.items():
        m = re.fullmatch(r"(\d{1,2})\s+" + month + r"\s+(\d{4})", value)
        if m:
            return datetime(int(m[2]), number, int(m[1])).date().isoformat()
    raise SourceFormatError("Unrecognized SOMO publication date")


def parse_somo_index(payload, url):
    soup = BeautifulSoup(payload, "html.parser")
    if not soup.title or "SOMO" not in soup.title.get_text():
        raise SourceFormatError("Expected official SOMO news listing")
    items = {}
    for a in soup.select("a[href]"):
        target = urljoin(url, a["href"])
        if re.fullmatch(r"/ar/news/\d+", urlsplit(target).path):
            target = official_url(target, "iraq_somo")
            items.setdefault(urlsplit(target).path, target)
    if not items:
        raise SourceFormatError("Empty SOMO news listing; coverage unknown")
    return list(items.values())


def parse_somo_article(payload, url):
    if not re.fullmatch(r"/ar/news/\d+", urlsplit(official_url(url, "iraq_somo")).path):
        raise SourceFormatError("Unexpected SOMO article URL")
    soup = BeautifulSoup(payload, "html.parser")
    article = soup.select_one("main article")
    if article is None:
        raise SourceFormatError("Missing SOMO article container")
    title = article.select_one("h1")
    body = article.select_one(".fr-view")
    # Inspected format: publication date is the first direct p of article;
    # dates in the signed statement body can differ and are not substituted.
    date = article.find("p", recursive=False)
    if title is None or body is None or date is None:
        raise SourceFormatError("SOMO headline, date or article body missing")
    text = plain_text(str(body))
    if not text or not title.get_text(strip=True):
        raise SourceFormatError("Empty SOMO article")
    return dict(
        source_url=official_url(url, "iraq_somo"),
        source_record_id=urlsplit(url).path.rsplit("/", 1)[-1],
        title=title.get_text(" ", strip=True),
        description="",
        text=text,
        published_at="",
        publication_date=publication_date_ar(date.get_text(" ", strip=True)),
    )


def check_robots(source, url, fetcher, capture):
    robots = urljoin(url, "/robots.txt")
    try:
        response = fetcher(robots, source)
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code in (404, 410):
            capture(exc.response)
            return None
        raise
    capture(response)
    text = response.content.decode("utf-8-sig")
    if "<html" in text.lower() or not re.search(r"(?im)^\s*user-agent\s*:", text):
        raise AccessRestricted("Robots response is not a verified robots file")
    parser = RobotFileParser(robots)
    parser.parse(text.splitlines())
    if not parser.can_fetch(UA, url):
        raise AccessRestricted("robots.txt disallows this public notice URL")
    return parser


def source_status(root, source, status, attempt, detail, completed):
    record_health(
        root,
        source,
        attempt,
        status == "ok",
        detail,
        completed,
        partial=status == "partial",
        poll_status=status,
    )


def collect_source(source, root=ROOT, fetcher=None, clock=utc_now):
    if source not in SOURCES:
        raise ValueError("Unknown official notice source")
    fetcher = fetcher or PublicNoticeFetcher()
    with locked(root, source):
        attempt = clock()
        url = URLS[source].format(year=datetime.fromisoformat(attempt).year)
        status, detail, responses, errors = "failed", "Interrupted", [], []
        snapshot = None
        urls, attempted_urls = [], []
        backoff_path = root / "state" / f"{source}_notice_backoff.json"
        discovery_succeeded, historical_deferred = False, 0

        def capture(response):
            metadata = archive(root, source, response, clock())
            if response.headers.get("Retry-After"):
                metadata["retry_after"] = response.headers["Retry-After"]
            responses.append(metadata)
            if response.status_code in (429, 503):
                until = retry_until(response.headers.get("Retry-After", ""), clock())
                atomic_write_json(
                    {"retry_until": until, "source_url": response.url}, backoff_path
                )
            return metadata

        try:
            record_health(root, source, attempt, False, "Collection in progress")
            backoff = read_json(backoff_path, {})
            if backoff.get("retry_until") and datetime.fromisoformat(
                backoff["retry_until"]
            ) > datetime.fromisoformat(attempt):
                status, detail = (
                    "failed",
                    "Requests deferred until "
                    + backoff["retry_until"]
                    + " following upstream rate limit or outage",
                )
                return dict(source=source, status=status, detail=detail)
            snapshot = read_snapshot(root, source)
            robots = check_robots(source, url, fetcher, capture)
            if isinstance(fetcher, PublicNoticeFetcher):
                fetcher.set_policy(url, robots)
            response = fetcher(url, source)
            capture(response)
            if source != "iraq_somo":
                # These endpoints are official but direct responses were blocked or
                # missing on verification. Do not deploy a guessed HTML/PDF parser.
                raise SourceFormatError(
                    "Official endpoint reached; publication format remains unverified. "
                    "Archive available for parser verification; no events extracted."
                )
            urls = parse_somo_index(response.content, response.url)
            discovery_succeeded = True
            # Rolling discovery + daily rotating historical revisits for corrections.
            latest = {a["record_id"]: a for a in snapshot["articles"]}
            current_ids = {urlsplit(target).path.rsplit("/", 1)[-1] for target in urls}
            old = sorted(
                {
                    a["source_url"]
                    for a in latest.values()
                    if a["source_record_id"] not in current_ids
                }
            )
            historical_deferred = max(0, len(old) - 5)
            if old:
                offset = (
                    datetime.fromisoformat(attempt).date().toordinal() * 5 % len(old)
                )
                old = (old[offset:] + old[:offset])[:5]
            current = urls[:MAX_ARTICLES]
            if len(urls) > MAX_ARTICLES:
                rotating = urls[MAX_ARTICLES - 5 :]
                offset = (
                    datetime.fromisoformat(attempt).date().toordinal()
                    * 5
                    % len(rotating)
                )
                current = (
                    urls[: MAX_ARTICLES - 5]
                    + (rotating[offset:] + rotating[:offset])[:5]
                )
            selected = current + old
            captured = []
            for target in selected:
                attempted_urls.append(target)
                try:
                    if robots and not robots.can_fetch(UA, target):
                        raise AccessRestricted("robots.txt disallows article URL")
                    article_response = fetcher(target, source)
                    meta = archive(root, source, article_response, clock())
                    meta["requested_url"] = target
                    responses.append(meta)
                    article = parse_somo_article(
                        article_response.content, article_response.url
                    )
                    if urlsplit(target).path != urlsplit(article_response.url).path:
                        raise SourceFormatError(
                            "Article redirect changed native identity; manual verification required"
                        )
                    captured.append((article, meta))
                except (requests.RequestException, ValueError, UnicodeError) as exc:
                    code = (
                        exc.response.status_code
                        if isinstance(exc, requests.HTTPError)
                        and exc.response is not None
                        else None
                    )
                    if code is not None:
                        capture(exc.response)
                    outcome = (
                        "permission_required"
                        if isinstance(exc, AccessRestricted)
                        else http_status(code)
                        if code is not None
                        else "unavailable"
                        if isinstance(exc, SourceFormatError)
                        else "failed"
                    )
                    errors.append(
                        {
                            "source_url": target,
                            "detail": redact_sensitive_text(exc),
                            "status": outcome,
                        }
                    )
                    if code in (401, 403, 429):
                        # Stop this source on access denial/rate limiting, retain any
                        # completed articles, and try other sources independently.
                        break
            if not captured:
                status = (
                    "failed"
                    if any(e["status"] == "failed" for e in errors)
                    else errors[0]["status"]
                )
                detail = (
                    "No complete articles retrieved; prior evidence retained. "
                    + json.dumps(errors)
                )
                return dict(source=source, status=status, detail=detail)
            updated = add_articles(snapshot, source, captured)
            if (
                updated != snapshot
                or not (root / "data/clean" / source / "current.json").exists()
            ):
                commit_snapshot(root, source, updated)
            snapshot = updated
            status = "partial" if errors or len(urls) > MAX_ARTICLES else "ok"
            detail = (
                f"{len(captured)} articles retrieved; {len(updated['official_events'])} publication vintages; "
                f"{len(updated['claims'])} excerpts. Rolling first-page discovery; not complete history. "
                f"{len(errors)} article failures; {len(set(urls) - set(attempted_urls))} deferred current links; "
                f"{historical_deferred} deferred historical revisits. "
                "Attributed statements; no independent physical verification. Public read access; reuse licence unconfirmed."
            )
        except requests.HTTPError as exc:
            code = exc.response.status_code if exc.response is not None else None
            if exc.response is not None:
                capture(exc.response)
            status = http_status(code)
            detail = f"{exc.response.url if exc.response is not None else url}: HTTP {code}; no access-control bypass; prior evidence retained"
        except AccessRestricted as exc:
            status, detail = "permission_required", str(exc)
        except SourceFormatError as exc:
            status, detail = "unavailable", str(exc)
        except Exception as exc:
            status, detail = (
                "failed",
                redact_sensitive_text(f"{type(exc).__name__}: {exc}"),
            )
        finally:
            completed = clock()
            atomic_write_json(
                dict(
                    source=source,
                    started_at=attempt,
                    finished_at=completed,
                    status=status,
                    detail=detail,
                    responses=responses,
                    errors=errors,
                    discovery_succeeded=discovery_succeeded,
                    discovered_count=len(urls) if discovery_succeeded else None,
                    attempted_article_count=len(attempted_urls),
                    deferred_current_count=len(set(urls) - set(attempted_urls))
                    if discovery_succeeded
                    else None,
                    historical_deferred_count=historical_deferred,
                ),
                root / "data/raw" / source / "polls" / f"{uuid.uuid4().hex}.json",
            )
            source_status(root, source, status, attempt, detail, completed)
        return dict(source=source, status=status, detail=detail)


def run(root=ROOT, fetcher=None, clock=utc_now, validate=False):
    results = []
    for source in SOURCES:
        if validate:
            with locked(root, source):
                if (root / "data/clean" / source / "current.json").exists():
                    validate_snapshot(root, source, read_snapshot(root, source))
            continue
        if not enabled(provider_for_url(URLS[source]), root):
            continue
        try:
            result = collect_source(source, root, fetcher, clock)
        except Exception as exc:
            # A filesystem/telemetry failure in one source must not skip the rest.
            result = dict(
                source=source,
                status="failed",
                detail=redact_sensitive_text(f"{type(exc).__name__}: {exc}"),
            )
        results.append(result)
        print(source + ": " + result["status"].upper() + " — " + result["detail"])
    if not validate:
        status = (
            "ok"
            if all(r["status"] == "ok" for r in results)
            else "partial"
            if any(r["status"] in ("ok", "partial") for r in results)
            else "permission_required"
            if results and all(r["status"] == "permission_required" for r in results)
            else "failed"
            if any(r["status"] == "failed" for r in results)
            else "unavailable"
        )
        completed = clock()
        source_status(
            root, "official_notices", status, completed, json.dumps(results), completed
        )
        now = datetime.fromisoformat(completed)
        if status in ("ok", "partial"):
            clear_hold(root, "official_notices")
        elif results and any(r["status"] == "permission_required" for r in results):
            restricted = [
                r["source"] for r in results if r["status"] == "permission_required"
            ]
            other = [
                f"{r['source']} ({r['status']})"
                for r in results
                if r["status"] != "permission_required"
            ]
            hours = 24 if not other else 12
            reason = (
                f"{len(restricted)} sources permission_required ({', '.join(restricted)})"
                + (f"; {', '.join(other)}" if other else "")
            )
            set_hold(
                root,
                "official_notices",
                now + timedelta(hours=hours),
                kind="access_restricted",
                now=now,
                reason=reason,
            )
    return results
