"""Small official HTTP feeds only. Immutable evidence; atomic revision snapshots."""

import sys
import json
from datetime import datetime, timezone
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import requests
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.common.snapshots import capture
from backend.analytics.market_context.core import parse_tsa, parse_outlook

from backend.common.data_providers import collection_url

TSA = "https://www.tsa.gov/travel/passenger-volumes"
CPC = "https://www.cpc.ncep.noaa.gov/products/predictions/"


def read(path, fallback):
    return json.loads(path.read_text()) if path.exists() else fallback


def track(old, incoming, stamp):
    current = dict(old.get("values", {}))
    events = list(old.get("events", []))
    added = revised = 0
    for period, value in sorted(incoming.items()):
        if period in current and current[period] == value:
            continue
        kind = "revised" if period in current else "new"
        events.append(
            dict(
                period=period,
                previous=current.get(period),
                current=value,
                kind=kind,
                first_seen_at=stamp,
            )
        )
        added += kind == "new"
        revised += kind == "revised"
        current[period] = value
    return dict(
        values=current,
        events=events,
        new_observations=added,
        revised_observations=revised,
    )


def fetch(session, root, name, url, ttl_days=0):
    state = read(root / f"state/market_context_{name}.json", {})
    headers = {}
    # Reuse only checksum-verified content for a 304 response.
    content = None
    if state.get("receipt"):
        receipt = read(root / state["receipt"], {})
        path = root / receipt.get("raw_path", "missing")
        if path.is_file():
            from hashlib import sha256

            content = path.read_bytes()
            if sha256(content).hexdigest() != receipt["raw_sha256"]:
                raise ValueError("Market context raw checksum mismatch")
            if (
                ttl_days
                and state.get("checked_at")
                and (
                    datetime.now(timezone.utc)
                    - datetime.fromisoformat(state["checked_at"])
                ).total_seconds()
                < ttl_days * 86400
            ):
                return content.decode(), state
            if state.get("etag"):
                headers["If-None-Match"] = state["etag"]
            if state.get("last_modified"):
                headers["If-Modified-Since"] = state["last_modified"]
    response = session.get(
        collection_url(url), headers=headers, timeout=(10, 60), stream=True
    )
    with response:
        if response.status_code == 304 and content is not None:
            return content.decode(), {**state, "checked_at": utc_now()}
        response.raise_for_status()
        chunks, size = [], 0
        for chunk in response.iter_content(65536):
            size += len(chunk)
            if size > 8_000_000:
                raise ValueError("Official context response exceeds 8 MB budget")
            chunks.append(chunk)
    content = b"".join(chunks)
    receipt = capture(root, "market_context", name, content, url)
    return content.decode(), dict(
        receipt=receipt,
        checked_at=utc_now(),
        etag=response.headers.get("ETag"),
        last_modified=response.headers.get("Last-Modified"),
    )


def sync(root=ROOT, session=None):
    session = session or requests.Session()
    session.headers.update({"User-Agent": "OilDemandResearch/1.0"})
    errors = []
    with locked(root, "market_context"):
        health_path = root / "state/market_context_health.json"
        health = read(health_path, {"sources": {}})
        health.setdefault("sources", {})
        health.update(status="running", started_at=utc_now())
        atomic_write_json(health, health_path)
        jobs = [("tsa", TSA, parse_tsa)] + [
            (
                h,
                CPC + folder + "/" + folder + "temp_latest.kml",
                lambda t, h=h: parse_outlook(t, h),
            )
            for h, folder in [("6-10", "610day"), ("8-14", "814day")]
        ]
        # KML filenames use 610 / 814, unlike their directory names.
        jobs = [
            (
                name,
                url.replace("610daytemp", "610temp").replace("814daytemp", "814temp"),
                parser,
            )
            for name, url, parser in jobs
        ]
        for name, url, parser in jobs:
            path = root / f"data/clean/market_context/{name}.json"
            prior = read(path, {})
            stamp = utc_now()
            health["sources"][name] = {
                **health["sources"].get(name, {}),
                "status": "running",
                "checked_at": stamp,
            }
            atomic_write_json(health, health_path)
            try:
                text, meta = fetch(session, root, name, url)
                parsed = parser(text)
                receipts = (
                    {k: meta["receipt"] for k in parsed}
                    if name == "tsa"
                    else {parsed["publication_date"]: meta["receipt"]}
                )
                archive_errors = []
                if name == "tsa":
                    # Discover genuine archive links from the official page; do not
                    # infer old-year observations from comparison columns.
                    links = {
                        a.get("href")
                        for a in BeautifulSoup(text, "html.parser").find_all("a")
                    }
                    import re

                    for link in sorted(
                        x
                        for x in links
                        if x and re.fullmatch(r"/travel/passenger-volumes/20\d{2}", x)
                    ):
                        year = int(link.rsplit("/", 1)[-1])
                        if not 2019 <= year < datetime.now(timezone.utc).year:
                            continue
                        archive_name = f"tsa-{year}"
                        try:
                            archive, archive_meta = fetch(
                                session,
                                root,
                                archive_name,
                                urljoin(TSA, link),
                                ttl_days=7,
                            )
                            values = parse_tsa(archive)
                            if any(int(k[:4]) != year for k in values):
                                raise ValueError("TSA archive year mismatch")
                            parsed.update(values)
                            receipts.update(
                                {k: archive_meta["receipt"] for k in values}
                            )
                            atomic_write_json(
                                {**archive_meta, "status": "ok"},
                                root / f"state/market_context_{archive_name}.json",
                            )
                        except Exception as exc:
                            from backend.common.redaction import redact_sensitive_text

                            archive_errors.append(
                                f"{archive_name}: {redact_sensitive_text(exc)}"
                            )
                incoming = (
                    parsed if name == "tsa" else {parsed["publication_date"]: parsed}
                )
                if any(k > utc_now()[:10] for k in incoming):
                    raise ValueError("Future official observation/publication")
                # Local capture is only claimed after the responses were obtained.
                stamp = utc_now()
                tracked = track(prior, incoming, stamp)
                for event in tracked["events"][len(prior.get("events", [])) :]:
                    event["source_receipt"] = receipts[event["period"]]
                data = {
                    **tracked,
                    "source_url": url,
                    "checked_at": stamp,
                    "last_success_at": stamp,
                    "publication_date": None
                    if name == "tsa"
                    else parsed["publication_date"],
                    "status": "error" if archive_errors else "ok",
                    "detail": "; ".join(archive_errors) or None,
                }
                errors.extend(archive_errors)
                atomic_write_json(data, path)
                atomic_write_json(
                    {**meta, "checked_at": stamp, "status": "ok"},
                    root / f"state/market_context_{name}.json",
                )
                health["sources"][name] = {
                    k: data.get(k)
                    for k in (
                        "status",
                        "detail",
                        "checked_at",
                        "last_success_at",
                        "new_observations",
                        "revised_observations",
                    )
                }
            except Exception as exc:
                from backend.common.redaction import redact_sensitive_text

                detail = redact_sensitive_text(exc)
                errors.append(f"{name}: {detail}")
                stamp = utc_now()
                atomic_write_json(
                    {
                        **prior,
                        "source_url": url,
                        "status": "error",
                        "detail": detail,
                        "checked_at": stamp,
                        "new_observations": 0,
                        "revised_observations": 0,
                    },
                    path,
                )
                health["sources"][name] = dict(
                    status="error",
                    detail=detail,
                    checked_at=stamp,
                    last_success_at=prior.get("last_success_at"),
                    new_observations=0,
                    revised_observations=0,
                )
            atomic_write_json(health, health_path)
        health.update(status="error" if errors else "ok", finished_at=utc_now())
        atomic_write_json(health, health_path)
    for error in errors:
        print(error, file=sys.stderr)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(sync())
