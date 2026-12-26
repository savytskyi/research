"""Bounded public downloads, restartable backfill, revisions and independent providers."""

import argparse
from functools import partial
import json
from pathlib import Path
import re
import ssl
import time
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlparse, parse_qs
from http.cookiejar import CookieJar
from urllib.request import (
    Request,
    build_opener,
    HTTPSHandler,
    HTTPRedirectHandler,
    HTTPCookieProcessor,
)
from urllib.robotparser import RobotFileParser

from pypdf.errors import PyPdfError

from backend.collectors.official_production.io import (
    atomic_write_bytes,
    atomic_write_json,
    read_bytes,
    read_text,
)
from backend.collectors.asian_oil.evidence import locked, now, row_key, sha
from backend.collectors.asian_oil.sources import SOURCES, PPAC, NBS, METI
from backend.collectors.asian_oil.parsers import parse, nbs_verified
from backend.common.paths import ROOT

from backend.common.data_providers import collection_url

NBS_CORROBORATIONS = {
    "https://www.stats.gov.cn/english/PressRelease/201912/t20191217_1718006.html": "https://www.stats.gov.cn/sj/zxfb/202302/t20230203_1900566.html",
    "https://www.stats.gov.cn/english/PressRelease/202107/t20210716_1819562.html": "https://www.stats.gov.cn/sj/zxfb/202302/t20230203_1901159.html",
    "https://www.stats.gov.cn/english/PressRelease/202509/t20250916_1961283.html": "https://www.stats.gov.cn/sj/zxfb/202509/t20250915_1961176.html",
}

ROOT = ROOT
STATE = "state/asian_oil.json"
VERSION = 10
PPAC_PARSER_VERSION = 13
NBS_PARSER_VERSION = 12


def parser_version(kind):
    return (
        PPAC_PARSER_VERSION
        if kind in ("ppac_demand", "ppac_supply")
        else NBS_PARSER_VERSION
        if kind == "nbs"
        else VERSION
    )


AGENT = "AsianOilStatistics/1.0"
HOSTS = (
    "ppac.gov.in",
    "www.stats.gov.cn",
    "www.e-stat.go.jp",
    "stats.paj.gr.jp",
    "www.data.go.kr",
)


class PublicRedirects(HTTPRedirectHandler):
    def __init__(self, robots):
        self.robots = robots

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(newurl)
        if (
            target.scheme != "https"
            or target.hostname != urlparse(req.full_url).hostname
            or target.port not in (None, 443)
            or target.username
            or target.password
        ):
            raise PermissionError("Unapproved public-source redirect")
        rules = self.robots.get(target.hostname)
        if rules and not rules.can_fetch(AGENT, newurl):
            raise PermissionError("robots.txt disallows redirect target")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def tls_context(system_bundle="/etc/ssl/cert.pem"):
    """Verifying context trusting certifi's roots plus the host bundle.

    macOS's /etc/ssl/cert.pem lacks newer roots (ppac.gov.in moved to Sectigo
    Public Server Authentication Root R46 in 2026-11); certifi carries them.
    """
    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    if Path(system_bundle).exists():
        context.load_verify_locations(cafile=system_bundle)
    return context


class PublicHTTP:
    """No login, proxy rotation or anti-bot bypass. Verify TLS; honor robots."""

    def __init__(self):
        self.robots = {}
        self.last_request = 0
        self.context = tls_context()
        self.opener = build_opener(
            HTTPSHandler(context=self.context),
            PublicRedirects(self.robots),
            HTTPCookieProcessor(CookieJar()),
        )

    def get(self, url, headers=None):
        parsed = urlparse(url)
        host = parsed.hostname
        if (
            host not in HOSTS
            or parsed.scheme != "https"
            or parsed.port not in (None, 443)
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Unapproved download host")
        if host not in self.robots:
            robots_url = f"https://{host}/robots.txt"
            try:
                content, _, _ = self._get(robots_url, {})
                text = content.decode("utf-8", errors="replace")
                # PPAC serves an HTML error page with HTTP 200 at robots.txt.
                if "<html" in text.lower():
                    if host != "ppac.gov.in" or not re.search(
                        r"404|not found", text, re.I
                    ):
                        raise PermissionError(
                            "Unexpected HTML robots response; collection deferred"
                        )
                    text = ""
            except HTTPError as error:
                if error.code not in (404, 410):
                    raise
                text = ""
            rules = RobotFileParser()
            rules.parse(text.splitlines())
            self.robots[host] = rules
        if not self.robots[host].can_fetch(AGENT, url):
            raise PermissionError("robots.txt disallows this public URL")
        return self._get(url, headers or {})

    def _get(self, url, headers, data=None):
        collection_url(url)
        time.sleep(max(0, 1 - (time.monotonic() - self.last_request)))
        self.last_request = time.monotonic()
        request = Request(
            quote(url, safe=":/?=&%"),
            data=data,
            headers={"User-Agent": AGENT, **headers},
        )
        try:
            with self.opener.open(request, timeout=45) as response:
                if urlparse(response.url).hostname != urlparse(url).hostname:
                    raise ValueError("Unexpected cross-host redirect")
                content = response.read(30_000_001)
                if len(content) > 30_000_000:
                    raise ValueError("Public download exceeds size limit")
                # A bounded read returns short data silently when the connection drops.
                declared = response.headers.get("Content-Length")
                if declared and len(content) < int(declared):
                    raise ConnectionError(
                        f"Incomplete download: {len(content)} of {declared} bytes"
                    )
                return content, response.status, dict(response.headers)
        except HTTPError as error:
            if error.code == 304:
                return b"", 304, dict(error.headers)
            raise


def soup(content):
    from bs4 import BeautifulSoup

    return BeautifulSoup(content, "html.parser")


def discover_ppac(content):
    found = {}
    for a in soup(content).find_all("a", href=True):
        u = urljoin(PPAC, a["href"])
        title = a.get_text(" ", strip=True)
        if urlparse(u).hostname != "ppac.gov.in" or not urlparse(u).path.endswith(
            "/download.php"
        ):
            continue
        if (
            not parse_qs(urlparse(u).query)
            .get("file", [""])[0]
            .lower()
            .endswith(".pdf")
        ):
            continue
        kind = (
            "ppac_demand"
            if re.search(
                r"Industry (?:Consumption|Performance Review) Report", title, re.I
            )
            or "ICR_" in u
            else "ppac_supply"
            if re.search(r"crude oil", title, re.I)
            and re.search(r"monthly", title, re.I)
            else None
        )
        if not kind:
            continue
        # Filename timestamps are server-upload identifiers, not release dates.
        # Report year is inferred only to identify a dated release, never observations.
        years = re.findall(r"20\d{2}", title)
        if not years and kind == "ppac_supply":
            continue
        if not years and kind == "ppac_demand" and "menu/" not in u:
            continue
        found[u] = dict(url=u, kind=kind, title=title)
    return [{**doc, "listing_rank": rank} for rank, doc in enumerate(found.values())]


def discover_nbs(content, base):
    result = []
    for a in soup(content).find_all("a", href=True):
        title = a.get("title") or a.get_text(" ", strip=True)
        if not re.search(r"Energy Production (?:in|from|From)", title, re.I):
            continue
        url = urljoin(base, a["href"])
        if url.startswith(NBS) and re.search(r"/20\d{4}/t\d{8}_\d+\.html$", url):
            result.append(dict(url=url, kind="nbs", title=title))
    return result


def nbs_release_links(content, base):
    """Press-release links of any topic on an NBS index page (layout check)."""
    return [
        u
        for u in (
            urljoin(base, a["href"]) for a in soup(content).find_all("a", href=True)
        )
        if u.startswith(NBS) and re.search(r"/20\d{4}/t\d{8}_\d+\.html$", u)
    ]


def newest_known_nbs(queue, count=2):
    """Newest already-discovered energy releases, kept in the daily revision check while page 1 has none."""
    dated = [
        (m[1], d)
        for d in queue
        if d.get("kind") == "nbs" and (m := re.search(r"/t(\d{8})_", d.get("url", "")))
    ]
    return [dict(d) for _, d in sorted(dated, key=lambda x: x[0], reverse=True)[:count]]


def discover_meti(content):
    result = []
    for article in soup(content).select("article.stat-resource_list-item-dataset"):
        label = article.select_one(".stat-resource_list-detail-item-text")
        if not label or not label.get_text("", strip=True).endswith("時系列表"):
            continue
        a = article.find(
            "a", href=re.compile(r"file-download\?statInfId=\d+&fileKind=0$")
        )
        if not a:
            continue
        details = article.select(".stat-resource_list-detail > li")
        title = " ".join(p.get_text(" ", strip=True) for p in details[:4])
        result.append(
            dict(
                url=urljoin("https://www.e-stat.go.jp", a["href"]),
                kind="meti",
                title=title,
            )
        )
    return result


def supported_container(kind, content):
    if kind.startswith("ppac_"):
        # A truncated copy is not retained evidence of the report: download it again.
        return content.startswith(b"%PDF-") and b"%%EOF" in content[-2048:]
    if kind == "meti":
        return content.startswith((b"PK", b"\xd0\xcf\x11\xe0"))
    if kind == "nbs":
        return bool(re.search(rb"<title[^>]*>[^<]*Energy production", content, re.I))
    return True


def document_valid(root, doc, *, require_parser=True):
    if (
        (
            require_parser
            and doc.get("parser_version") != parser_version(doc.get("kind"))
        )
        or not doc.get("clean_sha256")
        or not doc.get("raw_sha256")
    ):
        return False
    try:
        return (
            sha(read_bytes(root / f"data/raw/asian_oil/{doc['raw_sha256']}.bin"))
            == doc["raw_sha256"]
            and sha(
                read_bytes(
                    root / f"data/clean/asian_oil/documents/{doc['clean_sha256']}.json"
                )
            )
            == doc["clean_sha256"]
        )
    except OSError:
        return False


def assemble(root, name, item):
    """Latest verified document wins; previous successful documents remain on outage."""
    rows = {}
    documents = sorted(
        item.get("documents", {}).values(),
        key=lambda x: (
            x.get("release_order", ""),
            -x.get("listing_rank", 0) if name == "ppac" else 0,
            x.get("captured_at", ""),
        ),
    )
    for doc in documents:
        if not doc.get("clean_sha256"):
            continue
        path = root / f"data/clean/asian_oil/documents/{doc['clean_sha256']}.json"
        b = read_bytes(path)
        if sha(b) != doc["clean_sha256"]:
            raise ValueError("Asian document checksum mismatch")
        for r in json.loads(b)["records"]:
            rows[row_key(r)] = r
    if not rows:
        return None
    records = sorted(rows.values(), key=row_key)
    payload = dict(
        schema_version=1,
        parser_version=max(
            d.get("parser_version", VERSION) for d in documents if d.get("clean_sha256")
        ),
        source=SOURCES[name]["source"],
        records=records,
    )
    data = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    digest = sha(data)
    atomic_write_bytes(root / f"data/clean/asian_oil/revisions/{digest}.json", data)
    atomic_write_bytes(root / f"data/clean/asian_oil/{name}.json", data)
    item.update(
        clean_sha256=digest,
        first_period=min(r["period"] for r in records),
        last_period=max(r["period"] for r in records),
        observations=len(records),
    )
    return payload


def backfill_progress(root, item, name):
    """Document completion has a known denominator; archive completeness may not."""
    queue = item.get("queue", [])
    docs = item.get("documents", {})
    downloaded = sum(
        bool(
            docs.get(sha(d["url"].encode()), {}).get("raw_sha256")
            or docs.get(sha(d["url"].encode()), {}).get("rejected_raw_sha256")
        )
        for d in queue
    )
    valid = sum(
        document_valid(root, docs.get(sha(d["url"].encode()), {}))
        and docs.get(sha(d["url"].encode()), {}).get("status") != "error"
        for d in queue
    )
    failed = [
        {"url": d["url"], "title": d.get("title", ""), "reason": d.get("error", "")}
        for d in docs.values()
        if d.get("status") == "error"
    ]
    discovered = bool(item.get("discovery_complete"))
    # NBS truncates its rolling index: finishing it cannot certify all history.
    scope_complete = discovered and name != "nbs"
    item["backfill"] = {
        "discovered_documents": len(queue),
        "collected_documents": valid,
        "downloaded_documents": downloaded,
        "unattempted_documents": len(queue) - downloaded,
        "validated_documents": valid,
        "remaining_documents": len(queue) - valid,
        "failed_documents": failed,
        "known_documents_pct": round(100 * valid / len(queue), 2) if queue else 0,
        "discovery_complete": discovered,
        "historical_complete": bool(
            scope_complete and valid == len(queue) and not item.get("omitted_metrics")
        ),
        "completion_scope": "Published PPAC archive report links"
        if name == "ppac"
        else "Selected e-Stat monthly time-series archive"
        if name == "meti"
        else "Rolling English release index; older releases exist outside the index",
        "earliest_observation": item.get("first_period"),
        "latest_observation": item.get("last_period"),
        "discovery_page": item.get("discovery_page", 0),
        "discovery_pages": item.get("discovery_pages"),
        "unresolved_quality_issues": item.get("omitted_metrics", []),
        "older_history_unverified": name == "nbs",
    }


def save_state(root, state):
    atomic_write_json(state, root / STATE)


def document_key(doc):
    """Identity of a document in ``item["documents"]``."""
    return sha(doc["url"].encode())


def checkpoint_discovery(root, state, item, body, found, page, url):
    """Save one listing page with its queue entries and cursor before the next request."""
    digest = sha(body)
    atomic_write_bytes(root / f"data/raw/asian_oil/{digest}.bin", body)
    enqueue(item, found)
    item["discovery_page"] = page
    item.setdefault("discovery_snapshots", {})[url] = {
        "raw_sha256": digest,
        "retrieved_at": now(),
    }
    save_state(root, state)


def enqueue(item, found):
    known = {d["url"]: d for d in item.get("queue", [])}
    known.update({d["url"]: d for d in found})
    item["queue"] = list(known.values())


def discover_meti_reports(http, first, url, item, pages, checkpoint):
    """Public result pagination; the cursor restarts after the final page."""
    discovered = discover_meti(first)
    if not discovered:
        raise ValueError("METI e-Stat time-series listing missing")
    last = soup(first).select_one(".stat-paginate-last[data-page]")
    if not last or not str(last.get("data-page", "")).isdigit():
        raise ValueError("METI pagination metadata missing")
    last_page = int(last["data-page"])
    if last_page < 1:
        raise ValueError("METI pagination metadata invalid")
    page = max(1, int(item.get("discovery_page", 1)))
    if page >= last_page:
        item["discovery_complete"] = True
    checkpoint(first, discovered, page, url)
    for _ in range(max(0, pages - 1)):
        if page >= last_page:
            page = 1
            item["discovery_complete"] = True
            break
        page += 1
        page_url = METI + f"&page={page}"
        body, _, _ = http.get(page_url)
        current = soup(body).select_one("[data-page_current]")
        if not current or current.get("data-page_current") != str(page):
            raise ValueError("METI listing page mismatch")
        part = discover_meti(body)
        discovered.extend(part)
        checkpoint(body, part, page, page_url)
    item.update(discovery_page=page, discovery_pages=last_page)
    return discovered


def discover_nbs_reports(root, http, first, url, item, pages, checkpoint):
    discovered = discover_nbs(first, NBS)
    match = re.search(rb"var countPage\s*=\s*(\d+)", first)
    # Page 1 holds ~15 releases; the monthly energy release scrolls to page 2 before the next
    # one appears, so only a page without pagination or any release links means a changed layout.
    if not match or not nbs_release_links(first, NBS):
        raise ValueError("NBS release index changed")
    if not discovered:
        discovered = newest_known_nbs(item.get("queue", []))
    count = int(match[1])
    page = int(item.get("discovery_page", 0))
    if count == 1:
        item["discovery_complete"] = True
    # Verified older release outside the rolling 500-release index.
    local_archive = root / "config/nbs_archive.local.json"
    if local_archive.is_file():
        discovered.extend(json.loads(local_archive.read_text()))
    checkpoint(first, discovered, page, url)
    for _ in range(max(0, pages - 1)):
        page += 1
        if page >= count:
            page = 0
            item["discovery_complete"] = True
            break
        page_url = NBS + f"index_{page}.html"
        body, _, _ = http.get(page_url)
        part = discover_nbs(body, page_url)
        discovered.extend(part)
        checkpoint(body, part, page, page_url)
    item.update(discovery_page=page, discovery_pages=count)
    return discovered


def discover_reports(root, state, name, item, http, pages):
    """Reports listed by the source, newest first. Listing pages and the cursor are saved as they are read."""
    url = SOURCES[name]["url"]
    if item.get("discovery_schema") != 2:
        item.update(discovery_page=0, discovery_complete=False, discovery_schema=2)
    first, _, _ = http.get(url)
    atomic_write_bytes(root / f"data/raw/asian_oil/{sha(first)}.bin", first)
    checkpoint = partial(checkpoint_discovery, root, state, item)
    match name:
        case "ppac":
            discovered = discover_ppac(first)
            item["discovery_complete"] = True
            checkpoint(first, discovered, 0, url)
        case "paj" | "knoc":
            from backend.collectors.asian_oil.providers import (
                discover_paj,
                discover_knoc,
            )

            discover = discover_paj if name == "paj" else discover_knoc
            discovered = discover(first, url)
            item["discovery_complete"] = True
        case "meti":
            discovered = discover_meti_reports(
                http, first, url, item, pages, checkpoint
            )
        case _:
            discovered = discover_nbs_reports(
                root, http, first, url, item, pages, checkpoint
            )
    if not discovered:
        raise ValueError("No public reports discovered")
    return discovered


def due_documents(root, item, latest, *, force, retry_errors):
    """Queued documents to request: invalid ones, the newest once a day and all once a month for revisions."""
    audit = force or item.get("audit_month") != now()[:7]
    due = []
    for doc in item["queue"]:
        previous = item["documents"].get(document_key(doc), {})
        audit_due = audit and previous.get("audit_month") != now()[:7]
        quarantined = previous.get("quarantined") and previous.get(
            "attempted_parser_version"
        ) == parser_version(doc["kind"])
        if quarantined and not (force or retry_errors or audit_due):
            continue
        if (
            not document_valid(root, previous)
            or force
            or (doc["url"] in latest and previous.get("checked_day") != now()[:10])
            or audit_due
        ):
            due.append(doc)
    return due


def select_documents(name, item, pending, latest, *, budget, retry_errors):
    """Documents of this run in discovery order (newest first), reserving slots for the backfill."""

    def failed(doc):
        return item["documents"].get(document_key(doc), {}).get("status") == "error"

    def extends_history_late(doc):
        # Each modern METI workbook contains sixteen months. Annual March
        # workbooks extend history sooner than consecutive overlapping
        # vintages; remaining vintages are still audited incrementally.
        return name == "meti" and not re.search(
            r"調査年月\s+20\d{2}年3月", doc["title"]
        )

    fresh = [d for d in pending if d["url"] in latest]
    backlog = [d for d in pending if d["url"] not in latest]
    # A malformed old release must not starve unattempted backfill.
    backlog.sort(key=lambda d: (failed(d), extends_history_late(d)))
    if retry_errors:
        backlog.sort(key=lambda d: not failed(d))
    # Daily refresh must leave room for history even at budget=1.
    fresh_slots = (
        min(len(fresh), 2, max(0, budget - 1)) if backlog else min(len(fresh), budget)
    )
    return (fresh[:fresh_slots] + backlog[: budget - fresh_slots])[:budget]


class Download(NamedTuple):
    content: bytes
    headers: dict
    captured_at: str | None  # unknown for rejected files kept before it was recorded
    cached: bool


def cached_download(root, doc, previous, *, retry_errors):
    """The retained file of a document whose parser changed or whose rejection is retried."""
    rejected = previous.get("status") == "error"
    digest = previous.get("rejected_raw_sha256" if rejected else "raw_sha256")
    outdated = previous.get("parser_version") != parser_version(doc["kind"])
    path = root / f"data/raw/asian_oil/{digest}.bin"
    if not digest or not (outdated or retry_errors) or not path.exists():
        return None
    content = read_bytes(path)
    if sha(content) != digest or not supported_container(doc["kind"], content):
        return None
    captured_at = previous.get("rejected_captured_at" if rejected else "captured_at")
    return Download(content, {}, captured_at, cached=True)


def download_document(http, doc, previous, *, conditional):
    """The published file, or None when the publisher reports no change since ``previous``."""
    headers = {}
    if conditional and previous.get("etag"):
        headers["If-None-Match"] = previous["etag"]
    if conditional and previous.get("last_modified"):
        headers["If-Modified-Since"] = previous["last_modified"]
    content, status, response_headers = http.get(doc["url"], headers)
    if status == 304:
        return None
    return Download(content, response_headers, now(), cached=False)


def nbs_definition_evidence(root, http, url, previous):
    """The Chinese release that corroborates a definition: the retained copy, else a new download."""
    evidence = previous.get("definition_evidence")
    if evidence:
        path = root / f"data/raw/asian_oil/{evidence.get('raw_sha256')}.bin"
        if path.exists() and sha(content := read_bytes(path)) == evidence["raw_sha256"]:
            return evidence, content
    content, _, _ = http.get(url)
    evidence = {"url": url, "raw_sha256": sha(content), "retrieved_at": now()}
    atomic_write_bytes(
        root / f"data/raw/asian_oil/{evidence['raw_sha256']}.bin", content
    )
    return evidence, content


def parse_document(root, source, doc, content, previous):
    """Parsed rows and the number of quarantined sections; both kinds of parser evidence are retained."""
    extraction_evidence = {}
    quarantine = []
    rows = parse(
        doc["kind"],
        content,
        extraction_evidence=extraction_evidence,
        quarantine=quarantine,
    )
    digest = sha(content)
    if quarantine:
        atomic_write_json(
            {
                "source": source,
                "source_url": doc["url"],
                "raw_sha256": digest,
                "captured_at": previous.get("captured_at", now()),
                "published": False,
                "sections": quarantine,
            },
            root / f"data/clean/asian_oil/quarantine/{digest}.json",
        )
    if extraction_evidence:
        evidence_bytes = json.dumps(
            extraction_evidence,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        evidence_digest = sha(evidence_bytes)
        evidence_file = f"data/raw/asian_oil/ocr/{evidence_digest}.json"
        atomic_write_bytes(root / evidence_file, evidence_bytes)
        for row in rows:
            row.update(
                extraction_evidence_sha256=evidence_digest,
                extraction_evidence_file=evidence_file,
            )
    return rows, len(quarantine)


def release_order(name, doc, rows):
    """Source index release ordering beats download/backfill ordering."""
    if name == "nbs":
        return re.search(r"/t(\d{8})_", doc["url"])[1]
    dates = re.findall(r"20\d{2}-\d{2}-\d{2}", doc["title"])
    return dates[0] if dates else max(r["period"] for r in rows)


def accept_document(root, http, name, doc, previous, download):
    """Parse, validate and save one downloaded document; returns its queue record."""
    from backend.collectors.asian_oil.validate import validate_payload

    content = download.content
    source = SOURCES[name]["source"]
    version = parser_version(doc["kind"])
    digest = sha(content)
    evidence, quarantined = None, 0
    corroboration = NBS_CORROBORATIONS.get(doc["url"])
    if name == "nbs" and corroboration and b"processing capacity" in content.lower():
        evidence, evidence_bytes = nbs_definition_evidence(
            root, http, corroboration, previous
        )
        rows = nbs_verified(content, evidence_bytes, evidence)
    else:
        rows, quarantined = parse_document(root, source, doc, content, previous)
    if not rows:
        raise ValueError("No supported petroleum observations")
    stamp = download.captured_at or now()
    order = release_order(name, doc, rows)
    if download.cached:
        check = dict(
            checked_day=previous.get("checked_day", stamp[:10]),
            audit_month=previous.get("audit_month"),
            etag=previous.get("etag"),
            last_modified=previous.get("last_modified"),
        )
    else:
        check = dict(
            checked_day=stamp[:10],
            audit_month=stamp[:7],
            etag=download.headers.get("ETag"),
            last_modified=download.headers.get("Last-Modified"),
        )
    for r in rows:
        r.update(
            source_url=doc["url"],
            raw_sha256=digest,
            retrieved_at=download.captured_at,
            release_order=order,
            source_listing_rank=doc.get("listing_rank"),
            retrieval_timestamp_status="recorded"
            if download.captured_at
            else "unknown_for_legacy_rejected_raw",
            parsed_at=now(),
            source_last_modified=check["last_modified"],
        )
    payload = dict(
        schema_version=1, parser_version=version, source=source, records=rows
    )
    validate_payload(payload)
    clean = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    clean_hash = sha(clean)
    atomic_write_bytes(
        root / f"data/clean/asian_oil/documents/{clean_hash}.json", clean
    )
    print(f"{name}: {len(rows)} observations · {doc['title']}", flush=True)
    return {
        **doc,
        "status": "ok",
        "parser_version": version,
        "raw_sha256": digest,
        "clean_sha256": clean_hash,
        "captured_at": stamp,
        "release_order": order,
        **check,
        "definition_evidence": evidence,
        "quarantined_sections": quarantined,
        "quarantine_file": f"data/clean/asian_oil/quarantine/{digest}.json"
        if quarantined
        else None,
    }


def rejected_document(doc, previous, error, download):
    """Queue record of a failed document. Its last valid snapshot and the rejected file stay referenced."""
    record = {
        **previous,
        **doc,
        "status": "error",
        "error": str(error),
        "checked_day": now()[:10],
        "attempted_parser_version": parser_version(doc["kind"]),
        "quarantined": bool(
            download
            and isinstance(error, (ValueError, PyPdfError))
            and supported_container(doc["kind"], download.content)
        ),
        "audit_month": now()[:7],
    }
    if download:
        record.update(
            rejected_raw_sha256=sha(download.content),
            rejected_captured_at=download.captured_at,
            rejected_source_headers=download.headers,
        )
    return record


def collect_document(root, http, name, item, doc, *, force, retry_errors):
    """Update one document's queue record; returns (checked with the publisher, error or None)."""
    key = document_key(doc)
    previous = item["documents"].get(key, {})
    download = None
    try:
        valid = document_valid(root, {**previous, "kind": doc["kind"]})
        if not force:
            download = cached_download(root, doc, previous, retry_errors=retry_errors)
        if download is None:
            download = download_document(
                http, doc, previous, conditional=valid and not force
            )
        if download is None:
            if not valid:
                raise ValueError("304 without valid Asian snapshot")
            unchanged = True
        else:
            # Preserve rejected layouts too, so failures are auditable offline.
            digest = sha(download.content)
            atomic_write_bytes(
                root / f"data/raw/asian_oil/{digest}.bin", download.content
            )
            unchanged = valid and digest == previous["raw_sha256"]
        checked = download is None or not download.cached
        if unchanged:
            previous.update(status="ok")
            if checked:
                previous.update(checked_day=now()[:10], audit_month=now()[:7])
        else:
            item["documents"][key] = accept_document(
                root, http, name, doc, previous, download
            )
        return checked, None
    except Exception as error:
        item["documents"][key] = rejected_document(doc, previous, error, download)
        return False, f"{doc['url']}: {error}"


def omitted_metrics(root, name):
    records = json.loads(read_text(root / f"data/clean/asian_oil/{name}.json")).get(
        "records", []
    )
    return sorted(
        {
            f"{row['period']}: {issue}"
            for row in records
            for issue in row.get("omitted_metrics", [])
        }
    )


def publish_source(root, name, item, *, waiting, errors, checked):
    """Assemble the source's snapshot from its valid documents and record its status."""
    item["rejections"] = [
        {k: d[k] for k in ("url", "title", "error") if k in d}
        for d in item["documents"].values()
        if d.get("status") == "error"
    ]
    item["pending_documents"] = waiting + len(errors)
    if not item["pending_documents"] and all(
        d.get("audit_month") == now()[:7] for d in item["documents"].values()
    ):
        item["audit_month"] = now()[:7]
    assemble(root, name, item)
    issues = omitted_metrics(root, name) if item.get("clean_sha256") else []
    item.update(
        status="partial"
        if errors
        or issues
        or item["rejections"]
        or item["pending_documents"]
        or not item.get("discovery_complete")
        else "ok",
        errors=errors,
        omitted_metrics=issues,
    )
    if checked:
        item["last_success"] = now()
    item["collection_state"] = "upstream" if checked else "cached"
    if not item.get("clean_sha256"):
        raise ValueError("No valid source snapshot yet")


def sync_source(root, state, name, item, http, *, budget, pages, force, retry_errors):
    """Discover, collect and publish one source; returns its errors. A failure keeps what was saved before it."""
    errors = []
    try:
        discovered = discover_reports(root, state, name, item, http, pages)
        # Commit the queue together with its cursor before any report
        # request can be interrupted or fail.
        enqueue(item, discovered)
        save_state(root, state)
        latest = {x["url"] for x in discovered[:2]}
        pending = due_documents(
            root, item, latest, force=force, retry_errors=retry_errors
        )
        selected = select_documents(
            name, item, pending, latest, budget=budget, retry_errors=retry_errors
        )
        checks = 0
        for doc in selected:
            try:
                checked, error = collect_document(
                    root, http, name, item, doc, force=force, retry_errors=retry_errors
                )
            finally:
                save_state(root, state)
            checks += checked
            if error:
                errors.append(error)
        publish_source(
            root,
            name,
            item,
            waiting=len(pending) - len(selected),
            errors=errors,
            checked=checks > 0,
        )
    except Exception as error:
        errors.append(str(error))
        item.update(status="error", errors=errors)
    return errors


def source_detail(item, errors):
    if errors:
        detail = "; ".join(errors[:3])
    else:
        detail = f"{item.get('pending_documents', 0)} known documents pending bounded backfill"
        if not item.get("discovery_complete"):
            detail += "; historical discovery ongoing"
    if item.get("omitted_metrics"):
        detail += "; omitted sections: " + "; ".join(item["omitted_metrics"])
    return detail


def sync(
    root=ROOT,
    *,
    only=None,
    budget=12,
    pages=3,
    force=False,
    retry_errors=False,
    http=None,
    prepare_output=True,
    full_backfill=False,
):
    if full_backfill:
        budget = 100000
        pages = 100000
    if budget < 1 or pages < 1:
        raise ValueError("Positive download and discovery budgets required")
    root = Path(root)
    http = http or PublicHTTP()
    with locked(root):
        path = root / STATE
        state = (
            json.loads(read_text(path))
            if path.exists()
            else {"schema_version": 1, "sources": {}}
        )
        failures = []
        for name, cfg in SOURCES.items():
            if only and name not in only:
                continue
            item = state["sources"].setdefault(
                name, {"documents": {}, "queue": [], "discovery_page": 0}
            )
            item.update(source=cfg["source"], last_attempt=now())
            if not cfg["enabled"]:
                item.update(status="restricted", detail=cfg["permission"])
                continue
            errors = sync_source(
                root,
                state,
                name,
                item,
                http,
                budget=budget,
                pages=pages,
                force=force,
                retry_errors=retry_errors,
            )
            backfill_progress(root, item, name)
            if errors:
                failures.append(name)
            item["detail"] = source_detail(item, errors)
            save_state(root, state)
        state["checked_at"] = now()
        save_state(root, state)
        if prepare_output:
            from backend.collectors.asian_oil.prepare import prepare

            prepare(root, state)
        if failures:
            reasons = "; ".join(
                f"{name}: {state['sources'][name]['errors'][0]}" for name in failures
            )
            print(f"Asian oil collection failed: {reasons}", flush=True)
        return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="append", choices=SOURCES)
    parser.add_argument(
        "--budget",
        type=int,
        default=12,
        help="Maximum document downloads per provider per run",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=3,
        help="Discovery pages per provider per run; cursor persists",
    )
    parser.add_argument(
        "--full-backfill",
        action="store_true",
        help="Drain all published discovery pages and known reports in this run; checkpoints survive interruption",
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument(
        "--retry-errors",
        action="store_true",
        help="Prioritize rejected reports after a parser correction",
    )
    args = parser.parse_args()
    raise SystemExit(
        bool(
            sync(
                only=args.source,
                budget=args.budget,
                pages=args.pages,
                force=args.force,
                retry_errors=args.retry_errors,
                full_backfill=args.full_backfill,
            )
        )
    )
