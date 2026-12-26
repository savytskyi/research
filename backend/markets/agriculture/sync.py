"""Collect official USDA grain and oilseed fundamentals with the existing daily scheduler."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import json
import os
import ssl
import sys
from urllib.parse import urlsplit


import pyarrow as pa
from requests import Session
from requests.adapters import HTTPAdapter

import backend.storage as storage
from backend.markets.agriculture import usda
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture

STATE = "state/agriculture.json"
# Verified releases without readable observations (notices, unsupported layouts): recorded once, never retried.
UNREADABLE = ROOT / "config/usda_unreadable_releases.json"
PSD_FILES = ("psd_grains_pulses_csv.zip", "psd_oilseeds_csv.zip")
CROP_INDEX = "https://esmis.nal.usda.gov/api/v1/release/findByPubId/2179"
EXPORT_REPORT = "https://esrqs.fas.usda.gov/api/reports/WeeklyHistorialReportData"
# Public DigiCert Global G2 TLS RSA SHA256 2020 CA1, documented in README.md.
EXPORT_INTERMEDIATE = """-----BEGIN CERTIFICATE-----
MIIEyDCCA7CgAwIBAgIQDPW9BitWAvR6uFAsI8zwZjANBgkqhkiG9w0BAQsFADBh
MQswCQYDVQQGEwJVUzEVMBMGA1UEChMMRGlnaUNlcnQgSW5jMRkwFwYDVQQLExB3
d3cuZGlnaWNlcnQuY29tMSAwHgYDVQQDExdEaWdpQ2VydCBHbG9iYWwgUm9vdCBH
MjAeFw0yMTAzMzAwMDAwMDBaFw0zMTAzMjkyMzU5NTlaMFkxCzAJBgNVBAYTAlVT
MRUwEwYDVQQKEwxEaWdpQ2VydCBJbmMxMzAxBgNVBAMTKkRpZ2lDZXJ0IEdsb2Jh
bCBHMiBUTFMgUlNBIFNIQTI1NiAyMDIwIENBMTCCASIwDQYJKoZIhvcNAQEBBQAD
ggEPADCCAQoCggEBAMz3EGJPprtjb+2QUlbFbSd7ehJWivH0+dbn4Y+9lavyYEEV
cNsSAPonCrVXOFt9slGTcZUOakGUWzUb+nv6u8W+JDD+Vu/E832X4xT1FE3LpxDy
FuqrIvAxIhFhaZAmunjZlx/jfWardUSVc8is/+9dCopZQ+GssjoP80j812s3wWPc
3kbW20X+fSP9kOhRBx5Ro1/tSUZUfyyIxfQTnJcVPAPooTncaQwywa8WV0yUR0J8
osicfebUTVSvQpmowQTCd5zWSOTOEeAqgJnwQ3DPP3Zr0UxJqyRewg2C/Uaoq2yT
zGJSQnWS+Jr6Xl6ysGHlHx+5fwmY6D36g39HaaECAwEAAaOCAYIwggF+MBIGA1Ud
EwEB/wQIMAYBAf8CAQAwHQYDVR0OBBYEFHSFgMBmx9833s+9KTeqAx2+7c0XMB8G
A1UdIwQYMBaAFE4iVCAYlebjbuYP+vq5Eu0GF485MA4GA1UdDwEB/wQEAwIBhjAd
BgNVHSUEFjAUBggrBgEFBQcDAQYIKwYBBQUHAwIwdgYIKwYBBQUHAQEEajBoMCQG
CCsGAQUFBzABhhhodHRwOi8vb2NzcC5kaWdpY2VydC5jb20wQAYIKwYBBQUHMAKG
NGh0dHA6Ly9jYWNlcnRzLmRpZ2ljZXJ0LmNvbS9EaWdpQ2VydEdsb2JhbFJvb3RH
Mi5jcnQwQgYDVR0fBDswOTA3oDWgM4YxaHR0cDovL2NybDMuZGlnaWNlcnQuY29t
L0RpZ2lDZXJ0R2xvYmFsUm9vdEcyLmNybDA9BgNVHSAENjA0MAsGCWCGSAGG/WwC
ATAHBgVngQwBATAIBgZngQwBAgEwCAYGZ4EMAQICMAgGBmeBDAECAzANBgkqhkiG
9w0BAQsFAAOCAQEAkPFwyyiXaZd8dP3A+iZ7U6utzWX9upwGnIrXWkOH7U1MVl+t
wcW1BSAuWdH/SvWgKtiwla3JLko716f2b4gp/DA/JIS7w7d7kwcsr4drdjPtAFVS
slme5LnQ89/nD/7d+MS5EHKBCQRfz5eeLjJ1js+aWNJXMX43AYGyZm0pGrFmCW3R
bpD0ufovARTFXFZkAdl9h6g4U5+LXUZtXMYnhIHUfoyMo5tS58aI7Dd8KvvwVVo4
chDYABPPTHPbqjc1qCmBaZx2vN4Ye5DUys/vZwP9BFohFrH/6j/f3IL16/RZkiMN
JCqVJUzKoZHm1Lesh3Sz8W2jmdv51b2EQJ8HmA==
-----END CERTIFICATE-----
"""
QUICK_STATS = "https://quickstats.nass.usda.gov/api/api_GET/"
CHUNK_SIZE = 8


class ExportSalesAdapter(HTTPAdapter):
    def __init__(self):
        # ESRQS serves only its leaf. Supply DigiCert's missing intermediate and
        # require a chain to a trusted root from the normal Requests CA bundle.
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
        self.context.load_verify_locations(cadata=EXPORT_INTERMEDIATE)
        super().__init__()

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host, pool = super().build_connection_pool_key_attributes(request, verify, cert)
        pool["ssl_context"] = self.context
        return host, pool


def request(url, **kwargs):
    options = dict(timeout=35, retries=2, retry_rate_limited=False)
    if not url.startswith(EXPORT_REPORT + "?"):
        return get(url, **options, **kwargs)
    with Session() as session:
        session.mount(EXPORT_REPORT + "?", ExportSalesAdapter())
        return get(url, session=session, **options, **kwargs)


def known_releases(db, source):
    if not db.path.exists():
        return {}
    with db.read() as con:
        if not con.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema = 'agriculture' AND table_name = 'releases'"
        ).fetchone():
            return {}
        return dict(
            con.execute(
                "SELECT url, arg_max(sha256, retrieved_at) FROM agriculture.releases "
                "WHERE source = ? GROUP BY url",
                [source],
            ).fetchall()
        )


def unreadable_releases(path=None):
    """URL -> sha256 of releases verified to hold no observations the parsers read."""
    path = path or UNREADABLE
    if not path.exists():
        return {}
    return {r["url"]: r["sha256"] for r in json.loads(path.read_text())["releases"]}


def _download(task, previous, fetch, unreadable=None):
    url, parser = task
    response = fetch(url)
    content = response.content
    digest = sha256(content).hexdigest()
    if previous.get(url) == digest:
        return url, digest, None, []
    if (unreadable or {}).get(url) == digest:
        return url, digest, content, []  # recorded as retrieved, without observations
    data = list(parser(content))
    if not data:
        raise ValueError(f"{url} contained no recognized observations")
    return url, digest, content, data


def collect(root, db, source, tasks, previous, fetch=request):
    records, failures = 0, []
    if not tasks:
        return records, failures
    unreadable = unreadable_releases()
    with ThreadPoolExecutor(max_workers=min(4, len(tasks))) as executor:
        for i in range(0, len(tasks), CHUNK_SIZE):
            batch = tasks[i : i + CHUNK_SIZE]
            pending = [
                executor.submit(_download, item, previous, fetch, unreadable)
                for item in batch
            ]
            prepared = []
            for (url, _), future in zip(batch, pending):
                try:
                    downloaded = future.result()
                    if source == "export_sales" or downloaded[2] is not None:
                        prepared.append(downloaded)
                except Exception as exc:
                    failures.append(f"{url}: {redact_sensitive_text(exc)}")
            if not prepared:
                continue
            retrieved = datetime.now(timezone.utc)
            for url, digest, content, _ in prepared:
                if content is not None:
                    capture(
                        root,
                        "agriculture",
                        source,
                        content,
                        url,
                        retrieved_at=retrieved.isoformat(),
                    )
            with db.write(priority="bulk") as con:
                for url, digest, content, points in prepared:
                    if content is None:
                        con.execute(
                            "UPDATE agriculture.releases SET checked_at = ? "
                            "WHERE source = ? AND url = ? AND retrieved_at = ("
                            "SELECT max(retrieved_at) FROM agriculture.releases WHERE source = ? AND url = ?)",
                            [retrieved, source, url, source, url],
                        )
                        continue
                    seen = con.execute(
                        "SELECT 1 FROM agriculture.releases "
                        "WHERE source = ? AND url = ? AND sha256 = ? LIMIT 1",
                        [source, url, digest],
                    ).fetchone()
                    con.execute(
                        "INSERT INTO agriculture.releases VALUES (?, ?, ?, ?, ?)",
                        [source, url, digest, retrieved, retrieved],
                    )
                    if seen or not points:
                        continue
                    con.register("agriculture_batch", pa.Table.from_pylist(points))
                    try:
                        con.execute(
                            "INSERT INTO agriculture.observations BY NAME SELECT ? AS source, ? AS url, "
                            "? AS sha256, * FROM agriculture_batch",
                            [source, url, digest],
                        )
                    finally:
                        con.unregister("agriculture_batch")
                    records += len(points)
    return records, failures


def wasde_tasks(previous, fetch, budget):
    urls = usda.wasde_links(fetch(usda.WASDE_LIST).text)
    selected = list(
        dict.fromkeys(urls[:2] + [url for url in urls if url not in previous][:budget])
    )
    return [(url, usda.parse_wasde) for url in selected]


def crop_tasks(previous, fetch, budget):
    # The catalog has 25 releases per page, newest first. Collect a portable history, including revisions.
    latest, archive = [], []
    page = 0
    while True:
        document = fetch(CROP_INDEX, params={"page": page}).json()
        releases = document["results"]
        for index, release in enumerate(releases):
            for url in release["files"]:
                parsed = urlsplit(url)
                if (
                    parsed.scheme != "https"
                    or parsed.netloc != "esmis.nal.usda.gov"
                    or not parsed.path.startswith("/sites/default/release-files/")
                    or not parsed.path.lower().endswith(".txt")
                ):
                    continue
                if page == 0 and index < 2:
                    latest.append(url)
                elif url not in previous:
                    archive.append(url)
                break
        if (
            not releases
            or len(latest) + len(archive) >= budget
            or page + 1 >= document["pager"]["total_pages"]
        ):
            break
        page += 1
    if not latest:
        raise ValueError("No current Crop Progress text releases in publisher index")
    current = list(dict.fromkeys(latest))[:budget]
    history = [url for url in dict.fromkeys(archive) if url not in latest]
    return (
        [(url, usda.parse_crop_progress) for url in current],
        [(url, usda.parse_crop_progress) for url in history[: budget - len(current)]],
    )


def export_fetch(fetch, url):
    # The USDA historical report uses this upper bound. Keep the report identity stable across daily checks.
    cutoff = datetime.now(timezone.utc).strftime("%m/%d/%Y")
    return fetch(url, params={"WeekEndingDate": cutoff}, allow_redirects=False)


def quick_stats_fetch(fetch, url):
    crop = url.split("#")[-1]
    return fetch(
        QUICK_STATS,
        params={
            "key": os.environ["USDA_NASS_API_KEY"],
            "source_desc": "SURVEY",
            "commodity_desc": crop.upper(),
            "agg_level_desc": "NATIONAL",
            "freq_desc": "ANNUAL",
            "domain_desc": "TOTAL",
            "format": "JSON",
        },
    )


def sync(root=ROOT, *, only=None, budget=75, fetch=request):
    db = storage.for_root(root).database("fundamentals")
    source_tasks = {
        "wasde": lambda previous: wasde_tasks(previous, fetch, budget),
        "psd": lambda previous: [
            (usda.PSD_BASE + file, usda.parse_psd) for file in PSD_FILES
        ],
        "crop_progress": lambda previous: crop_tasks(previous, fetch, budget),
    }
    source_tasks["export_sales"] = lambda previous: [
        (
            f"{EXPORT_REPORT}?CommodityId={report_id}",
            partial(usda.parse_export_sales, report_id=report_id),
        )
        for report_id in usda.ESR_CROPS
    ]
    if os.environ.get("USDA_NASS_API_KEY"):
        source_tasks["quick_stats"] = lambda previous: [
            (f"{QUICK_STATS}#{crop}", partial(usda.parse_quick_stats, crop=crop))
            for crop in ("corn", "wheat", "soybeans")
        ]
    elif only == "quick_stats":
        raise ValueError("USDA_NASS_API_KEY is required for Quick Stats")

    state = {}
    with locked(root, "agriculture"):
        for source, tasks in source_tasks.items():
            if only and source != only:
                continue
            try:
                previous = known_releases(db, source)
                download = {
                    "export_sales": partial(export_fetch, fetch),
                    "quick_stats": partial(quick_stats_fetch, fetch),
                }.get(source, fetch)
                selected = tasks(previous)
                if source == "crop_progress":
                    current, history = selected
                    inserted, errors = collect(
                        root, db, source, current, previous, download
                    )
                    try:
                        archived, archive_errors = collect(
                            root, db, source, history, previous, download
                        )
                    except Exception as exc:
                        archived, archive_errors = 0, [redact_sensitive_text(exc)]
                    state[source] = dict(
                        inserted=inserted + archived,
                        errors=errors,
                        archive_errors=archive_errors,
                    )
                else:
                    inserted, errors = collect(
                        root, db, source, selected, previous, download
                    )
                    state[source] = dict(inserted=inserted, errors=errors)
            except Exception as exc:
                state[source] = dict(inserted=0, errors=[redact_sensitive_text(exc)])
            print(
                f"{source}: {state[source]['inserted']} observations",
                flush=True,
            )
            for error in state[source]["errors"][:5]:
                print(error, file=sys.stderr, flush=True)
            if archive_errors := state[source].get("archive_errors"):
                print(
                    f"{source}: {len(archive_errors)} historical download or parse errors",
                    flush=True,
                )
        if not only:
            atomic_write_json(
                dict(
                    status="partial"
                    if any(
                        r["errors"] or r.get("archive_errors") for r in state.values()
                    )
                    else "ok",
                    errors=[
                        {"item": f"{source} archive", "error": error}
                        for source, result in state.items()
                        for error in result.get("archive_errors", [])
                    ],
                    checked_at=datetime.now(timezone.utc).isoformat(),
                    sources=state,
                ),
                root / STATE,
            )
    return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        choices=["wasde", "psd", "crop_progress", "export_sales", "quick_stats"],
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=75,
        help="Maximum new archive files per source per run",
    )
    args = parser.parse_args()
    from backend.common.app_settings import load_environment

    load_environment(ROOT)
    if args.budget < 1:
        parser.error("--budget must be positive")
    return int(
        any(
            r["errors"] or (args.source and r.get("archive_errors"))
            for r in sync(only=args.source, budget=args.budget).values()
        )
    )


if __name__ == "__main__":
    sys.exit(main())
