"""Bounded official downloads, immutable raw files, and independent source commits."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import hashlib
import json
import math
import re
import time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser
import requests
from bs4 import BeautifulSoup
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes
from backend.storage.system import append_run_log
from backend.common.http import retry_flaky
from backend.common.source_hold import clear_hold, set_hold
from backend.collectors.official_inventories.parsers import (
    canada_products,
    canada_transport,
    uk_stocks,
    japan_reserves,
    australia_stocks,
)

from backend.common.data_providers import collection_url

SOURCE_IDS = {
    "canada": "statcan",
    "uk": "desnz",
    "japan": "anre",
    "australia": "australia",
}


class AccessRestrictedError(RuntimeError):
    """Publisher returned an access block or interactive anti-bot challenge."""


def is_access_challenge(raw: bytes) -> bool:
    """Detect interactive anti-bot/WAF interstitial HTML without solving or bypassing it."""
    sample = raw[:8192].decode("utf-8", errors="ignore").lower()
    return (
        "/_sec/verify?provider=interstitial" in sample
        or ("bm-verify=" in sample and "triggerinterstitialchallenge" in sample)
        or "cf-browser-verification" in sample
        or "cdn-cgi/challenge-platform" in sample
    )


SOURCES = {
    "canada": dict(
        source="Statistics Canada",
        country="CA",
        terms="https://www.statcan.gc.ca/en/reference/licence",
    ),
    "uk": dict(
        source="DESNZ",
        country="GB",
        terms="https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/",
    ),
    "japan": dict(
        source="ANRE via e-Stat",
        country="JP",
        terms="https://www.e-stat.go.jp/en/terms-of-use",
    ),
    "australia": dict(
        source="Australian Petroleum Statistics",
        country="AU",
        terms="https://www.energy.gov.au/copyright",
    ),
}
UA = "OilInventoryCollector/1.0 (official public statistical downloads)"


def archive_receipts(root, name, receipts):
    """Keep each attempt's provenance immutable; state is only the latest pointer."""
    content = json.dumps(
        receipts, sort_keys=True, ensure_ascii=False, indent=2
    ).encode()
    sha = hashlib.sha256(content).hexdigest()
    relative = f"data/raw/official_inventories/{name}/receipts/{sha}.json"
    path = Path(root) / relative
    if not path.exists():
        atomic_write_bytes(path, content)
    return dict(file=relative, sha256=sha)


class Downloads:
    MAX_REDIRECTS = 6

    def __init__(self, root, name):
        self.root, self.name = Path(root), name
        self.session = requests.Session()
        self.session.headers["User-Agent"] = UA
        self.rules, self.last = {}, {}
        self.receipts = []

    def close(self):
        self.session.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def get(self, url, *, _redirects=0):
        host = urlparse(url).netloc
        if host not in self.rules:
            robots_url = "https://" + host + "/robots.txt"
            r = self.fetch(robots_url, timeout=(10, 45), allow_redirects=True)
            self.archive(robots_url, r.content, r.status_code)
            if r.status_code in (401, 403):
                raise PermissionError("Robots access denied: " + host)
            rules = RobotFileParser()
            if r.status_code == 404:
                rules.parse([])
            else:
                r.raise_for_status()
                rules.parse(r.text.splitlines())
            self.rules[host] = rules
        rules = self.rules[host]
        if not rules.can_fetch(UA, url):
            raise PermissionError("Automated path disallowed: " + url)
        delay = max(1, rules.crawl_delay(UA) or 0)
        time.sleep(max(0, delay - (time.monotonic() - self.last.get(host, 0))))
        r = self.fetch(url, timeout=(10, 60), allow_redirects=False)
        self.last[host] = time.monotonic()
        if r.is_redirect:
            if _redirects >= self.MAX_REDIRECTS:
                raise ValueError(f"Too many redirects ({self.MAX_REDIRECTS}): {url}")
            # Re-check robots before following a new path/host.
            return self.get(
                urljoin(url, r.headers["Location"]), _redirects=_redirects + 1
            )
        r.raise_for_status()
        self.archive(url, r.content, r.status_code)
        return r.content

    def fetch(self, url, timeout, allow_redirects):
        def call():
            r = self.session.get(
                collection_url(
                    url,
                    provider="desnz" if "energy-trends" in url else None,
                    root=self.root,
                ),
                timeout=timeout,
                allow_redirects=allow_redirects,
            )
            if r.status_code >= 500:
                r.raise_for_status()
            return r

        return retry_flaky(call, url)

    def archive(self, url, content, status=200):
        sha = hashlib.sha256(content).hexdigest()
        path = self.root / "data/raw/official_inventories" / self.name / (sha + ".bin")
        if not path.exists():
            atomic_write_bytes(path, content)
        self.receipts.append(
            dict(
                url=url,
                sha256=sha,
                file=str(path.relative_to(self.root)),
                retrieved_at=utc_now(),
                http_status=status,
            )
        )
        return sha


def annotate(items, content, url, release=None):
    sha = hashlib.sha256(content).hexdigest()
    for item in items:
        item["metadata"].update(source_url=url, raw_sha256=sha)
        for point in item["points"]:
            point.update(source_url=url, raw_sha256=sha, release_date=release)
    return items


def collect_canada(download):
    items = []
    for table, parser in [
        ("25100081", canada_products),
        ("25100075", canada_transport),
    ]:
        url = f"https://www150.statcan.gc.ca/t1/wds/rest/getFullTableDownloadCSV/{table}/en"
        result = json.loads(download.get(url))
        if (
            result.get("status") != "SUCCESS"
            or result.get("object")
            != f"https://www150.statcan.gc.ca/n1/tbl/csv/{table}-eng.zip"
        ):
            raise ValueError("Unexpected Statistics Canada export target")
        content = download.get(result["object"])
        items += annotate(parser(content), content, result["object"])
    return items


def collect_uk(download):
    page = "https://www.gov.uk/government/statistics/oil-and-oil-products-section-3-energy-trends"
    html = BeautifulSoup(download.get(page), "html.parser")
    links = [
        urljoin(page, a["href"])
        for a in html.select("a[href]")
        if "stocks of petroleum" in a.get_text(" ", strip=True).lower()
        and ".xlsx" in a["href"].lower()
    ]
    if (
        len(set(links)) != 1
        or urlparse(links[0]).netloc != "assets.publishing.service.gov.uk"
    ):
        raise ValueError("Official UK stock workbook not uniquely identified")
    content = download.get(links[0])
    return annotate(uk_stocks(content), content, links[0])


def collect_australia(download):
    from datetime import date

    page = f"https://www.energy.gov.au/publications/australian-petroleum-statistics-{date.today().year}"
    raw = download.get(page)
    if is_access_challenge(raw):
        raise AccessRestrictedError(
            "energy.gov.au served an interactive anti-bot interstitial challenge; "
            "no bypass attempted; previous validated data retained. "
            "Download manually and import with --import-workbook PATH --source-url URL."
        )
    html = BeautifulSoup(raw, "html.parser")
    links = [
        urljoin(page, a["href"])
        for a in html.select("a[href]")
        if "data extract" in a.get_text(" ", strip=True).lower()
        and ".xlsx" in a["href"].lower()
    ]
    if not links or urlparse(links[0]).netloc not in (
        "www.energy.gov.au",
        "energy.gov.au",
    ):
        raise ValueError("Australian petroleum statistics workbook not found")
    content = download.get(links[0])
    if is_access_challenge(content):
        raise AccessRestrictedError(
            "energy.gov.au served an interactive anti-bot challenge for the workbook download; "
            "no bypass attempted; previous validated data retained."
        )
    return annotate(australia_stocks(content), content, links[0])


def stored_report_texts(path):
    """{report SHA-256: extracted text} of the published Japan snapshot."""
    if not path.exists():
        return {}
    return {
        point["raw_sha256"]: point["native"]["report_text"]
        for item in json.loads(path.read_text())["series"]
        for point in item["points"]
        if point.get("raw_sha256") and point.get("native", {}).get("report_text")
    }


def keep_report_text(items, stored):
    """Keep the stored text of an unchanged report when a new extraction differs only in whitespace.

    The text is part of each observation's revision hash and every archived report is parsed again on each run,
    so another PDF library version would otherwise publish false revisions of the whole history."""
    for item in items:
        for point in item["points"]:
            before = stored.get(point["raw_sha256"])
            native = point["native"]
            text = native["report_text"]
            if (
                before
                and before != text
                and "".join(before.split()) == "".join(text.split())
            ):
                native["report_text"] = before
    return items


def collect_japan(download):
    # Independent e-Stat publication only; never follows blocked ANRE links.
    page = "https://www.e-stat.go.jp/stat-search/files?layout=dataset&toukei=00551140"
    html = BeautifulSoup(download.get(page), "html.parser")
    pagination = html.select_one(".stat-paginate-index")
    count = re.search(r"\d+/(\d+)", pagination.get_text()) if pagination else None
    pages = int(count[1]) if count else 1
    if pages > 20:
        raise ValueError("Unexpected e-Stat archive pagination; review request budget")
    files = []
    for page_number in range(1, pages + 1):
        if page_number > 1:
            html = BeautifulSoup(
                download.get(page + f"&page={page_number}"), "html.parser"
            )
        entries = html.select("article.stat-resource_list-item-dataset")
        if not entries:
            raise ValueError("Missing e-Stat archive page")
        for article in entries:
            link = article.select_one('a[href*="fileKind=2"]')
            if link:
                release = re.search(
                    r"公開.*?(\d{4}-\d{2}-\d{2})", article.get_text(" ", strip=True)
                )
                entry = (urljoin(page, link["href"]), release[1] if release else None)
                if (
                    urlparse(entry[0]).netloc != "www.e-stat.go.jp"
                    or urlparse(entry[0]).path != "/stat-search/file-download"
                ):
                    raise ValueError("Unexpected e-Stat reserve download target")
                if entry not in files:
                    files.append(entry)
    if not files:
        raise ValueError("No public e-Stat reserve reports")
    files.sort(key=lambda entry: entry[1] or "", reverse=True)
    cache_path = download.root / "state/official_inventories_japan_reports.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    texts = stored_report_texts(
        download.root / "data/clean/official_inventories/japan.json"
    )
    merged = {}
    rejected = []
    for index, (url, release) in enumerate(files):
        try:
            # Re-fetch latest three for revisions; immutable cached older reports.
            if index >= 3 and url in cache:
                content = (download.root / cache[url]["file"]).read_bytes()
                if hashlib.sha256(content).hexdigest() != cache[url]["sha256"]:
                    raise ValueError("Corrupt cached e-Stat report")
            else:
                content = download.get(url)
                cache[url] = download.receipts[-1]
            items = keep_report_text(
                annotate(japan_reserves(content), content, url, release), texts
            )
            for item in items:
                key = item["code"]
                if key not in merged:
                    merged[key] = {**item, "points": []}
                # Newest publication wins for an overlapping observation month.
                existing = {p["period"] for p in merged[key]["points"]}
                merged[key]["points"].extend(
                    p for p in item["points"] if p["period"] not in existing
                )
        except (ValueError, KeyError) as error:
            if index < 3:
                raise
            rejected.append(dict(url=url, reason=str(error)))
    atomic_write_json(cache, cache_path)
    atomic_write_json(
        rejected, download.root / "reports/japan_inventory_archive_gaps.json"
    )
    if not merged:
        raise ValueError("No supported Japan reports")
    return list(merged.values())


def validate_payload(payload):
    from backend.markets.energy.models import Series
    from backend.markets.energy.units import convert
    from datetime import datetime
    from backend.collectors.official_inventories.parsers import numeric

    if payload.get("schema_version") != 1 or not payload.get("series"):
        raise ValueError("Empty official inventory snapshot")
    if (payload.get("source"), payload.get("country"), payload.get("terms")) not in {
        (cfg["source"], cfg["country"], cfg["terms"]) for cfg in SOURCES.values()
    }:
        raise ValueError("Unexpected official inventory source/country/terms")
    seen = set()
    for item in payload["series"]:
        Series(
            payload["source"],
            item["code"],
            payload["country"],
            "oil",
            item["product"],
            item["metric"],
            item["frequency"],
            item["unit"],
            item["title"],
            scope=item["scope"],
        )
        if item["code"] in seen or not item["points"]:
            raise ValueError("Duplicate or empty official inventory series")
        seen.add(item["code"])
        periods = set()
        for p in item["points"]:
            datetime.strptime(p["period"], "%Y-%m")
            numeric(p["value"], item["metric"] == "stock_adjustment")
            converted = convert(
                p.get("original_value", p["value"]),
                p.get("original_unit", item["unit"]),
                item["unit"],
                source=payload["source"],
            ).value
            if (converted is None) != (p["value"] is None) or (
                converted is not None
                and not math.isclose(converted, p["value"], rel_tol=1e-9, abs_tol=1e-9)
            ):
                raise ValueError(
                    "Official inventory value does not match native unit conversion"
                )
            if (
                p["period"] in periods
                or not re.fullmatch("[a-f0-9]{64}", p.get("raw_sha256", ""))
                or not p.get("source_url")
            ):
                raise ValueError("Duplicate observation or missing provenance")
            periods.add(p["period"])
        if not any(p["value"] is not None for p in item["points"]):
            raise ValueError("No numeric official inventory observations")
    return payload


def run(name, root=ROOT, validate_only=False, import_workbook=None, source_url=None):
    cfg = SOURCES[name]
    path = Path(root) / f"data/clean/official_inventories/{name}.json"
    state_path = Path(root) / f"state/official_inventories_{name}.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    if validate_only:
        content = path.read_bytes()
        payload = validate_payload(json.loads(content))
        if (
            not re.fullmatch("[a-f0-9]{64}", state.get("clean_sha256", ""))
            or hashlib.sha256(content).hexdigest() != state["clean_sha256"]
        ):
            raise ValueError("Official inventory clean checksum mismatch")
        if state.get("receipts"):
            receipt = state["receipts"]
            if (
                hashlib.sha256((Path(root) / receipt["file"]).read_bytes()).hexdigest()
                != receipt["sha256"]
            ):
                raise ValueError(
                    "Official inventory provenance receipt checksum mismatch"
                )
        for sha in {p["raw_sha256"] for s in payload["series"] for p in s["points"]}:
            raw = Path(root) / "data/raw/official_inventories" / name / (sha + ".bin")
            if hashlib.sha256(raw.read_bytes()).hexdigest() != sha:
                raise ValueError("Official inventory raw provenance checksum mismatch")
        return
    download = Downloads(root, name)
    try:
        # Archive attribution/permission terms along with each fetch run.
        if import_workbook:
            if (
                name != "australia"
                or not source_url
                or urlparse(source_url).netloc
                not in ("www.energy.gov.au", "energy.gov.au")
                or not urlparse(source_url).path.startswith("/sites/default/files/")
            ):
                raise ValueError(
                    "Workbook import requires its official Australian publication URL"
                )
            content = Path(import_workbook).read_bytes()
            # Embedded workbook licence checked by parser; no HTTP fetch claimed.
            items = annotate(australia_stocks(content), content, source_url)
            download.archive(source_url, content, status=None)
            download.receipts[-1]["acquisition"] = (
                "user_authorized_browser_download_import"
            )
        else:
            download.get(cfg["terms"])
            items = globals()["collect_" + name](download)
        payload = validate_payload(
            dict(
                schema_version=1,
                source=cfg["source"],
                country=cfg["country"],
                retrieved_at=utc_now(),
                terms=cfg["terms"],
                series=items,
                acquisition="browser_download_import"
                if import_workbook
                else "automated_public_download",
            )
        )
        if path.exists():
            previous = validate_payload(json.loads(path.read_text()))
            old_keys = {
                (s["code"], p["period"])
                for s in previous["series"]
                for p in s["points"]
            }
            new_keys = {(s["code"], p["period"]) for s in items for p in s["points"]}
            if not old_keys.issubset(new_keys):
                raise ValueError(
                    "Official inventory replacement would truncate stored series/history; retained previous snapshot for review"
                )
        atomic_write_json(payload, path)
        count = sum(len(s["points"]) for s in items)
        state.update(
            status="ok",
            last_success_at=utc_now(),
            records=count,
            detail=None,
            acquisition=payload["acquisition"],
            clean_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        append_run_log(cfg["source"], name, "ok", rows_after=count)
        if source_id := SOURCE_IDS.get(name):
            clear_hold(root, source_id)
        print(cfg["source"], count, "observations", flush=True)
    except Exception as error:
        restricted = isinstance(error, AccessRestrictedError) or (
            isinstance(error, requests.HTTPError)
            and error.response is not None
            and error.response.status_code in (401, 403)
        )
        state.update(
            status="permission_required" if restricted else "error",
            detail=str(error),
        )
        if restricted and (source_id := SOURCE_IDS.get(name)):
            now = datetime.now(timezone.utc)
            set_hold(
                root,
                source_id,
                now + timedelta(hours=24),
                kind="manual_import" if name == "australia" else "access_restricted",
                now=now,
                reason=str(error),
            )
        append_run_log(cfg["source"], name, "error", note=str(error))
        raise
    finally:
        state["attempted_at"] = utc_now()
        state["receipts"] = archive_receipts(root, name, download.receipts)
        atomic_write_json(state, state_path)
        atomic_write_json(
            download.receipts,
            Path(root) / f"state/official_inventories_{name}_receipts.json",
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument(
        "--import-workbook",
        type=Path,
        help="Australia only: validated official workbook downloaded through an ordinary browser",
    )
    parser.add_argument(
        "--source-url", help="Exact official URL of imported Australian workbook"
    )
    args = parser.parse_args()
    with locked(ROOT, "official_inventories_" + args.source):
        run(
            args.source,
            validate_only=args.validate_only,
            import_workbook=args.import_workbook,
            source_url=args.source_url,
        )
