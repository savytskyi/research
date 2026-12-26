"""Incremental official downloads with immutable raw/normalized revisions."""

import argparse
from datetime import datetime, timezone
import json
import os
import ssl
from pathlib import Path
import sys
from urllib.parse import urljoin, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from html.parser import HTMLParser
from types import SimpleNamespace

import certifi  # requests dependency; the interpreter's own CA store may be empty
from backend.common.paths import ROOT
from backend.collectors.official_production.io import (
    atomic_write_bytes,
    atomic_write_json,
    locked,
    sha,
    read_bytes,
    read_text,
)
from backend.collectors.official_production import parsers
from backend.common.http import retry_flaky

from backend.common.data_providers import collection_url

VERSION = 3
UK_PAGE = "https://www.gov.uk/government/statistics/oil-and-oil-products-section-3-energy-trends"
NSTA = "https://services-eu1.arcgis.com/OZMfUznmLTnWccBc/arcgis/rest/services/UKCS_hydrocarbon_field_production_reports_PPRS_points_(WGS84)/FeatureServer/0"
SOURCES = {
    "statcan": (
        "Statistics Canada",
        "https://www150.statcan.gc.ca/n1/tbl/csv/25100063-eng.zip",
    ),
    "anp": (
        "ANP",
        "https://www.gov.br/anp/pt-br/centrais-de-conteudo/dados-abertos/arquivos/ppgn-el/producao-petroleo-m3.csv",
    ),
    "sodir": (
        "SODIR",
        "https://factpages.sodir.no/public?/Factpages/external/tableview/field_production_monthly&rs:Command=Render&rc:Toolbar=false&rc:Parameters=f&IpAddress=not_used&CultureCode=en&rs:Format=CSV&Top100=false",
    ),
    "cer": (
        "CER",
        "https://www.cer-rec.gc.ca/open/imports-exports/crude-oil-exports-by-destination-monthly.csv",
    ),
    "desnz": ("DESNZ", UK_PAGE),
    "desnz_exports": ("DESNZ", UK_PAGE),
    "nsta": ("NSTA", NSTA),
}


class Session:
    def __init__(self):
        self.headers = {}

    def get(self, url, *, params=None, headers=None, timeout=None):
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        request = Request(url, headers={**self.headers, **(headers or {})})
        if timeout is None:
            effective_timeout = 120
        elif isinstance(timeout, tuple):
            effective_timeout = timeout[-1]
        else:
            effective_timeout = timeout
        try:
            with urlopen(
                request,
                timeout=effective_timeout,
                context=ssl.create_default_context(
                    cafile=os.environ.get("REQUESTS_CA_BUNDLE")
                    or os.environ.get("SSL_CERT_FILE")
                    or certifi.where()
                ),
            ) as response:
                content, status, response_headers = (
                    response.read(),
                    response.status,
                    response.headers,
                )
        except HTTPError as error:
            if error.code != 304:
                raise
            content, status, response_headers = b"", 304, error.headers
        return SimpleNamespace(
            content=content,
            status_code=status,
            headers=response_headers,
            raise_for_status=lambda: None,
            json=lambda: json.loads(content),
        )


class Downloads(HTMLParser):
    def __init__(self, table="3.10"):
        super().__init__()
        self.table = table
        self.links = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href", "")
        if tag == "a" and f"ET_{self.table}" in href and href.lower().endswith(".xlsx"):
            self.links.append(urljoin(UK_PAGE, href))


def get(session, url, **kwargs):
    r = retry_flaky(
        lambda: session.get(
            collection_url(url, provider="desnz" if url == UK_PAGE else None),
            timeout=(15, 120),
            **kwargs,
        ),
        url,
    )
    if r.status_code != 304:
        r.raise_for_status()
    return r


def nsta_download(session):
    before = get(session, NSTA, params={"f": "json"}).json()
    if "error" in before:
        raise ValueError(before["error"])
    if not before.get("editingInfo"):
        raise ValueError("NSTA edit metadata missing")
    ids = get(
        session,
        NSTA + "/query",
        params={"f": "json", "where": "1=1", "returnIdsOnly": "true"},
    ).json()
    if "objectIds" not in ids:
        raise ValueError(f"NSTA ID query failed: {ids}")
    all_ids = sorted(ids["objectIds"])
    result = []
    if not all_ids:
        raise ValueError("NSTA returned no reporting units")
    if len(all_ids) != len(set(all_ids)):
        raise ValueError("Duplicate NSTA IDs")
    fields = "OBJECTID,FIELDNAME,FIELDAREA,LOCATION,UNITNAME,UNITTYPCOD,PERIODYR,PERIODMNTH,OILPRODM3,GCONDVOL"
    for i in range(0, len(all_ids), 1000):
        part = all_ids[i : i + 1000]
        payload = get(
            session,
            NSTA + "/query",
            params={
                "f": "json",
                "where": f"OBJECTID >= {part[0]} AND OBJECTID <= {part[-1]}",
                "outFields": fields,
                "returnGeometry": "false",
                "resultRecordCount": 2000,
            },
        ).json()
        if "error" in payload or payload.get("exceededTransferLimit"):
            raise ValueError("Incomplete NSTA page")
        rows = [x["attributes"] for x in payload.get("features", [])]
        if len(rows) != len(part) or {r["OBJECTID"] for r in rows} != set(part):
            raise ValueError("Missing NSTA IDs")
        result.extend(rows)
    after = get(session, NSTA, params={"f": "json"}).json()
    if before.get("editingInfo") != after.get("editingInfo"):
        raise ValueError("NSTA changed during pagination; retry next run")
    return json.dumps(
        sorted(result, key=lambda r: r["OBJECTID"]), sort_keys=True
    ).encode(), before.get("editingInfo")


def sync(root=ROOT, *, force=False, only=None, session=None, prepare_output=True):
    root = Path(root)
    session = session or Session()
    session.headers.update({"User-Agent": "OfficialOilStatistics/2.0"})
    state_path = root / "state/official_production.json"
    with locked(root):
        state = (
            json.loads(read_text(state_path)) if state_path.exists() else {"files": {}}
        )
        failed = []
        for name, (source, base_url) in SOURCES.items():
            if only and name not in only:
                continue
            now = datetime.now(timezone.utc)
            stamp = now.isoformat()
            old = state["files"].get(name, {})
            clean_path = root / f"data/clean/official_production/{name}.json"
            try:
                raw_path = (
                    root
                    / f"data/raw/official_production/{name}/{old.get('raw_sha256')}.bin"
                )
                archive = (
                    root
                    / f"data/clean/official_production/revisions/{name}/{old.get('clean_sha256')}.json"
                )
                intact = (
                    sha(read_bytes(clean_path)) == old.get("clean_sha256")
                    and sha(read_bytes(raw_path)) == old.get("raw_sha256")
                    and sha(read_bytes(archive)) == old.get("clean_sha256")
                )
            except OSError:
                intact = False
            valid = intact and old.get("parser_version") == VERSION
            if (
                valid
                and not force
                and old.get("status") == "ok"
                and (now - datetime.fromisoformat(old["last_success"])).total_seconds()
                < 86400
            ):
                continue
            try:
                url = base_url
                info = None
                upstream_content_checked = True
                if name in ("desnz", "desnz_exports"):
                    page = get(session, UK_PAGE)
                    discovery = Downloads("3.15" if name == "desnz_exports" else "3.10")
                    discovery.feed(page.content.decode("utf-8"))
                    links = discovery.links
                    if len(set(links)) != 1:
                        raise ValueError(
                            f"Current {name} XLSX download not uniquely identified"
                        )
                    url = links[0]
                    if not url.startswith("https://assets.publishing.service.gov.uk/"):
                        raise ValueError("Unexpected DESNZ download host")
                if name == "nsta":
                    meta = get(session, NSTA, params={"f": "json"}).json()
                    if (
                        intact
                        and not force
                        and meta.get("editingInfo")
                        and meta.get("editingInfo") == old.get("editing_info")
                    ):
                        if valid:
                            old.update(
                                last_poll=stamp, status="ok", collection_state="cached"
                            )
                            old.pop("error", None)
                            continue
                        content, info = read_bytes(raw_path), meta["editingInfo"]
                        upstream_content_checked = False
                    else:
                        content, info = nsta_download(session)
                    headers = {}
                else:
                    conditional = {}
                    if intact and old.get("url") == url and not force:
                        if old.get("etag"):
                            conditional["If-None-Match"] = old["etag"]
                        if old.get("last_modified"):
                            conditional["If-Modified-Since"] = old["last_modified"]
                    response = get(session, url, headers=conditional)
                    if response.status_code == 304:
                        if not intact:
                            raise ValueError("HTTP 304 without a valid local snapshot")
                        if valid:
                            old.update(last_success=stamp, last_poll=stamp, status="ok")
                            old.pop("error", None)
                            continue
                        content = read_bytes(raw_path)
                        headers = {
                            "ETag": old.get("etag"),
                            "Last-Modified": old.get("last_modified"),
                        }
                    else:
                        content = response.content
                        headers = response.headers
                raw_hash = sha(content)
                series = getattr(parsers, name)(content)
                raw_path = root / f"data/raw/official_production/{name}/{raw_hash}.bin"
                payload = dict(
                    schema_version=1,
                    parser_version=VERSION,
                    source=source,
                    url=url,
                    raw_sha256=raw_hash,
                    captured_at=stamp,
                    series=series,
                )
                from backend.collectors.official_production.validate import (
                    validate_payload,
                )

                validate_payload(payload)
                clean = json.dumps(
                    payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
                ).encode()
                clean_hash = sha(clean)
                archive = (
                    root
                    / f"data/clean/official_production/revisions/{name}/{clean_hash}.json"
                )
                # Identical source payloads do not create artificial observation revisions.
                if raw_hash == old.get("raw_sha256") and valid:
                    old.update(last_success=stamp, last_poll=stamp, status="ok")
                    old.pop("error", None)
                    continue
                atomic_write_bytes(raw_path, content)
                atomic_write_bytes(archive, clean)
                atomic_write_bytes(clean_path, clean)
                periods = [p["period"] for s in series for p in s["points"]]
                state["files"][name] = dict(
                    source=source,
                    url=url,
                    raw_sha256=raw_hash,
                    clean_sha256=clean_hash,
                    parser_version=VERSION,
                    etag=headers.get("ETag"),
                    last_modified=headers.get("Last-Modified"),
                    editing_info=info,
                    last_success=stamp
                    if upstream_content_checked
                    else old.get("last_success"),
                    last_poll=stamp,
                    processed_at=stamp,
                    collection_state="upstream"
                    if upstream_content_checked
                    else "cached",
                    status="ok",
                    first_period=min(periods),
                    last_period=max(periods),
                    series=len(series),
                    revisions=old.get("revisions", []) + [clean_hash],
                )
                print(name, len(series), min(periods), max(periods), flush=True)
            except Exception as error:
                failed.append(name)
                state["files"][name] = {
                    **old,
                    "source": source,
                    "status": "failed",
                    "last_poll": stamp,
                    "error": str(error),
                }
                print(f"{name}: {error}", file=sys.stderr, flush=True)
            finally:
                atomic_write_json(state, state_path)
        if prepare_output:
            from backend.collectors.official_production.prepare import prepare

            try:
                prepare(root, state)
                state["publication"] = {
                    "status": "ok",
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                }
            except Exception as error:
                failed.append("prepare")
                state["publication"] = {
                    "status": "failed",
                    "error": str(error),
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                }
                print(f"prepare: {error}", file=sys.stderr, flush=True)
            atomic_write_json(state, state_path)
        return failed


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--force", action="store_true")
    p.add_argument("--source", action="append", choices=SOURCES)
    args = p.parse_args()
    sys.exit(bool(sync(force=args.force, only=args.source)))
