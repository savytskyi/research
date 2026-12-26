"""Bounded official activity downloads; independent commits and revision overlap."""

import argparse
from datetime import date, timedelta
import hashlib
import io
import json
from pathlib import Path
import re
import ssl
import stat
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile
from backend.collectors.aviation.activity import CA_URL, EC_API, SG_API, load
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import atomic_write_bytes
from backend.common.http import flaky_host
from backend.common.file_lock import locked

from backend.common.data_providers import collection_url


def snapshot_bytes(path):
    if getattr(path.stat(), "st_flags", 0) & getattr(stat, "SF_DATALESS", 0x40000000):
        raise OSError(
            f"Activity snapshot is an iCloud placeholder; restore a local copy: {path.stem}"
        )
    return path.read_bytes()


def request(url, params=None, binary=False):
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    # curl uses the host trust store on macOS; do not disable certificate checks.
    # urllib remains available on hosts without curl and uses Python's CA setup.
    collection_url(url)
    if shutil.which("curl"):
        # curl --retry covers timeouts and HTTP 408/429/5xx, the StatCan outage pattern.
        retry = ["--retry", "2", "--retry-delay", "30"] if flaky_host(url) else []
        result = subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--max-time",
                "60",
                *retry,
                "--max-filesize",
                "8000000",
                "--silent",
                "--show-error",
                "--user-agent",
                "oil-data-collectors/2.0",
                "--header",
                "Accept: application/json, text/csv, application/zip",
                url,
            ],
            capture_output=True,
            timeout=65 + 180 * bool(retry),
        )  # 3 x 60 s attempts + 2 x 30 s waits
        if result.returncode:
            raise ValueError(result.stderr.decode(errors="replace").strip())
        content = result.stdout
    else:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "oil-data-collectors/2.0",
                "Accept": "application/json, text/csv, application/zip",
            },
        )
        with urllib.request.urlopen(
            req, timeout=60, context=ssl.create_default_context()
        ) as response:
            content = response.read(8_000_001)
    if len(content) > 8_000_000:
        raise ValueError("Activity response exceeds bounded download size")
    return content if binary else json.loads(content)


def ec_rows(start, end, fetch=request):
    """Use actual counts with server-side geography/date filters, never chart curves."""
    params = {
        "traffic.sync.dataType": "network-wide",
        "traffic.rankingCategory": "network",
        "networkType": "total",
        "dateRange": "DY",
        "traffic.sync.syncDate[after]": start,
        "traffic.sync.syncDate[before]": end,
        "itemsPerPage": 100,
    }
    rows, expected = [], None
    for page in range(1, 101):
        b = fetch(EC_API + "traffic_networks", {**params, "currentPage": page})
        m = b["meta"]
        if expected is None:
            expected = int(m["totalItems"])
        if int(m["totalItems"]) != expected or int(m["currentPage"]) != page:
            raise ValueError("Unstable Eurocontrol pagination")
        chunk = b["data"]
        if len(chunk) != min(100, expected - len(rows)):
            raise ValueError("Truncated Eurocontrol page")
        rows.extend(chunk)
        if len(rows) == expected:
            # The filter is on syncDate: a revised day is republished with a later syncDate than its traffic date
            # (2025-12-31 again on 2026-11-19), so keep the latest publication of each day.
            if any(
                not start <= r["traffic"]["sync"]["syncDate"][:10] <= end for r in rows
            ):
                raise ValueError("Ignored Eurocontrol date filter")
            latest = {}
            for r in sorted(rows, key=lambda r: r["traffic"]["sync"]["syncDate"]):
                latest[r["traffic"]["date"][:10]] = r
            return [latest[day] for day in sorted(latest)]
    raise ValueError("Eurocontrol download page budget exceeded; narrow backfill dates")


def qatar_rows(base, fetch=request):
    rows, expected = [], None
    for offset in range(0, 2000, 100):
        page = fetch(
            base + "/records",
            {"limit": 100, "offset": offset, "order_by": "year desc, month asc"},
        )
        if expected is None:
            expected = page["total_count"]
        if page["total_count"] != expected or len(page["results"]) != min(
            100, expected - offset
        ):
            raise ValueError("Unstable or truncated Qatar pagination")
        rows.extend(page["results"])
        if len(rows) == expected:
            return {"total_count": expected, "results": rows}
    raise ValueError("Qatar download page budget exceeded")


def configuration(root):
    cfg = json.loads((root / "config/aviation_activity.json").read_text())
    if cfg.get("schema_version") != 1:
        raise ValueError("Invalid aviation configuration")
    allowed = set(
        "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE IS LI NO CH AL BA GE MD ME MK RS TR UA".split()
    )
    seen = set()
    for a in cfg["airports"]:
        if not re.fullmatch("[A-Z]{4}", a["icao"]) or a["icao"] in seen:
            raise ValueError("Invalid/duplicate airport")
        seen.add(a["icao"])
        if a["source"] == "Eurostat airports":
            if (
                a["country"] not in allowed
                or a["code"] != a["country"] + "_" + a["icao"]
            ):
                raise ValueError("Airport outside verified Eurostat reuse coverage")
        elif a["source"] == "Qatar CAA":
            if (
                a["icao"] != "OTHH"
                or a["country"] != "QA"
                or a["code"] != "air-traffic-data"
            ):
                raise ValueError("Unsupported Qatar airport")
        elif (
            a["source"] != "SingStat"
            or a["icao"] != "WSSS"
            or a["country"] != "SG"
            or a["code"] != "M650031"
        ):
            raise ValueError(
                "Unsupported airport/source; no automatic per-airport API fallback"
            )
    ec = cfg["eurocontrol"]
    if ec.get("airports"):
        raise ValueError(
            "Eurocontrol airport collection is not enabled; configure verified Eurostat airports instead"
        )
    if not 1 <= ec["revision_overlap_days"] <= 366:
        raise ValueError("Invalid revision overlap")
    date.fromisoformat(ec["start"])
    return cfg


def commit(root, key, envelope, previous):
    content = json.dumps(envelope, separators=(",", ":"), allow_nan=False).encode()
    batches = list(load(content))
    path = root / f"data/clean/aviation/activity/{key}.json"
    if path.exists():
        old = list(load(snapshot_bytes(path)))
        old_keys = {
            (s.id, p.period) for s, points in old for p in points if p.value is not None
        }
        new_keys = {
            (s.id, p.period)
            for s, points in batches
            for p in points
            if p.value is not None
        }
        if old_keys - new_keys:
            raise ValueError(
                "Replacement removes valid history; previous snapshot retained"
            )
    sha = hashlib.sha256(content).hexdigest()
    atomic_write_bytes(root / f"data/raw/aviation/{sha}.json", content)
    atomic_write_bytes(path, content)
    return dict(
        previous,
        source=envelope["source"],
        sha256=sha,
        status="ok",
        last_sync=utc_now(),
        collection_state="upstream",
        last_period=max(
            p.period for _, points in batches for p in points if p.value is not None
        ),
        detail=None,
    )


def sync(root=ROOT, *, full=False, start=None, end=None, fetch=request, only=None):
    root = Path(root)
    cfg = configuration(root)
    with locked(root, "aviation_activity"):
        state_path = root / "state/aviation_activity.json"
        state = (
            json.loads(state_path.read_text()) if state_path.exists() else {"files": {}}
        )
        errors = []
        jobs = [(a["source"], a["icao"], a) for a in cfg["airports"]]
        if cfg.get("canada_weekly"):
            jobs.append(("Statistics Canada", "canada_weekly", None))
        ec = cfg["eurocontrol"]
        ec_allowed = (
            ec.get("enabled")
            and ec.get("rights_reference")
            and ec.get("allow_derived_indicators")
        )
        state["eurocontrol"] = {
            "status": "enabled" if ec_allowed else "disabled",
            "detail": "Daily European network API verified; dashboard and derived-indicator reuse permission required."
            if not ec_allowed
            else ec["rights_reference"],
        }
        state["unavailable_hubs"] = cfg.get("unavailable_hubs", {})
        if ec_allowed:
            jobs.append(("EUROCONTROL", "europe_daily", None))
        elif ec.get("enabled"):
            errors.append(
                "EUROCONTROL enabled without a rights reference covering dashboard reuse and derived indicators"
            )
        for source, key, airport in jobs:
            if only and key not in only:
                continue
            previous = state["files"].get(key, {})
            try:
                envelope = {
                    "schema_version": 1,
                    "source": source,
                    "retrieved_at": utc_now(),
                }
                if source == "Eurostat airports":
                    from backend.collectors.aviation.eurostat import FILTERS

                    params = {
                        "lang": "EN",
                        "freq": "M",
                        **FILTERS,
                        "rep_airp": airport["code"],
                    }
                    # Small per-airport responses; full revised history audit monthly.
                    path = root / f"data/clean/aviation/activity/{key}.json"
                    old = json.loads(snapshot_bytes(path)) if path.exists() else None
                    audit = (
                        full
                        or not old
                        or previous.get("audit_month") != date.today().isoformat()[:7]
                    )
                    probe = fetch(
                        "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/avia_paoa",
                        {**params, "lastTimePeriod": 1},
                    )
                    if (
                        not audit
                        and probe.get("updated") == previous.get("updated")
                        and hashlib.sha256(snapshot_bytes(path)).hexdigest()
                        == previous.get("sha256")
                    ):
                        state["files"][key] = dict(
                            previous,
                            status="ok",
                            last_checked_at=utc_now(),
                            collection_state="cached",
                            detail=None,
                        )
                        continue
                    envelope.update(
                        airport=airport,
                        payload=fetch(
                            "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/avia_paoa",
                            params,
                        ),
                    )
                elif source == "SingStat":
                    envelope["payload"] = fetch(SG_API, {"seriesNoORrowNo": "1.2"})
                elif source == "Qatar CAA":
                    base = "https://www.data.gov.qa/api/explore/v2.1/catalog/datasets/air-traffic-data"
                    envelope["source_metadata"] = fetch(base)
                    envelope["payload"] = qatar_rows(base, fetch)
                elif source == "Statistics Canada":
                    binary = fetch(CA_URL, binary=True)
                    with zipfile.ZipFile(io.BytesIO(binary)) as z:
                        if z.getinfo("23100287.csv").file_size > 8_000_000:
                            raise ValueError("Oversized Canada CSV")
                        envelope["csv"] = z.read("23100287.csv").decode("utf-8-sig")
                else:
                    path = root / f"data/clean/aviation/activity/{key}.json"
                    old = (
                        json.loads(snapshot_bytes(path))
                        if path.exists()
                        else {"rows": []}
                    )
                    beginning = start or (
                        ec["start"]
                        if full or not previous.get("last_period")
                        else (
                            date.fromisoformat(previous["last_period"])
                            - timedelta(days=ec["revision_overlap_days"])
                        ).isoformat()
                    )
                    finish = end or (date.today() - timedelta(days=1)).isoformat()
                    if beginning > finish:
                        raise ValueError("Backfill start is after end")
                    fresh = ec_rows(beginning, finish, fetch)
                    days = {r["traffic"]["date"][:10] for r in fresh}
                    envelope.update(
                        rows=[
                            r
                            for r in old["rows"]
                            if not beginning <= r["traffic"]["date"][:10] <= finish
                            and r["traffic"]["date"][:10] not in days
                        ]
                        + fresh,
                        rights_reference=ec["rights_reference"],
                        allow_derived_indicators=True,
                    )
                    if not fresh:
                        raise ValueError(
                            "Empty Eurocontrol range; previous snapshot retained"
                        )
                item = commit(root, key, envelope, previous)
                item.update(
                    updated=envelope.get("payload", {}).get("updated"),
                    audit_month=date.today().isoformat()[:7],
                )
                state["files"][key] = item
                print(
                    f"Aviation {source}/{key}: through {item['last_period']}",
                    flush=True,
                )
            except Exception as exc:
                state["files"][key] = dict(
                    previous,
                    source=source,
                    status="error",
                    detail=str(exc),
                    last_attempt=utc_now(),
                )
                errors.append(f"{source}/{key}: {exc}")
            finally:
                state.update(
                    status="error" if errors else "ok",
                    errors=errors,
                    last_attempt=utc_now(),
                )
                atomic_write_json(state, state_path)
        active = {key for _, key, _ in jobs}
        for key, item in state["files"].items():
            if key not in active:
                item.update(
                    status="disabled",
                    detail="Removed/disabled in aviation configuration; retained as historical data",
                )
        # A targeted repair must not erase unresolved failures in other datasets.
        errors = [error for error in errors if error.startswith("EUROCONTROL enabled")]
        errors.extend(
            f"{item['source']}/{key}: {item.get('detail')}"
            for key, item in state["files"].items()
            if key in active and item["status"] == "error"
        )
        state.update(
            status="error" if errors else "ok", errors=errors, last_attempt=utc_now()
        )
        atomic_write_json(state, state_path)
        for error in errors:
            print(error, file=sys.stderr)
        return bool(errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--start", help="Eurocontrol daily backfill start, YYYY-MM-DD")
    parser.add_argument("--end", help="Eurocontrol daily backfill end, YYYY-MM-DD")
    parser.add_argument(
        "--only",
        nargs="+",
        help="Configured airport ICAO codes, canada_weekly, or europe_daily",
    )
    args = parser.parse_args()
    raise SystemExit(
        sync(full=args.full, start=args.start, end=args.end, only=args.only)
    )
