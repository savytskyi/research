"""Official petroleum expansion. Multidimensional data stay outside legacy model inputs."""

from pathlib import Path
from io import BytesIO
from datetime import datetime, timezone
import math
from urllib.parse import urlparse
import argparse
import hashlib
import json
import os
import re
import pandas as pd
from bs4 import BeautifulSoup
from backend.common.app_settings import load_environment
from backend.common.common import ROOT, atomic_write_json, utc_now
from backend.storage.path_io import data_exists, atomic_write_csv, read_csv_if_exists
from backend.storage.system import append_run_log
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.collectors.eia._sync import _fetch_all_pages
from backend.collectors.eia.petroleum_data import (
    COMPANY_NOTE as COMPANY_NOTE,
    clean_path,
    config,
    read_company,
    validate_api,
)


def sync_api(name, cfg, root=ROOT, full=False):
    root = Path(root)
    key = os.getenv("EIA_API_KEY")
    if not key:
        raise RuntimeError("EIA_API_KEY missing")
    path = clean_path(root, name)
    old = read_csv_if_exists(path)
    params = {
        "api_key": key,
        "frequency": cfg["frequency"],
        "data[0]": "value",
        "sort[0][column]": "period",
        "sort[0][direction]": "asc",
        "sort[1][column]": "series",
        "sort[1][direction]": "asc",
    }
    for facet, values in cfg["facets"].items():
        params[f"facets[{facet}][]"] = values
    state_path = root / "state/eia_petroleum.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    # Annual full-history audit catches revisions outside the rolling two-year window.
    last_full = state.get(name, {}).get("last_full_at")
    audit = (
        full
        or old.empty
        or not last_full
        or (datetime.now(timezone.utc) - datetime.fromisoformat(last_full)).days >= 365
    )
    if not audit:
        start = pd.to_datetime(old.period).max() - pd.DateOffset(years=2)
        params["start"] = start.strftime(
            "%Y-%m-%d" if cfg["frequency"] == "weekly" else "%Y-%m"
        )
    url = f"https://api.eia.gov/v2/{cfg['route']}/data/"
    _, payload = _fetch_all_pages(url, params, key, 90)
    new = validate_api(payload.get("response", {}).get("data", []), cfg)
    if not old.empty:
        if new.period.max() < old.period.max():
            raise ValueError("EIA response regresses the latest cached period")
        queried_old = old[old.period.ge(params["start"])] if "start" in params else old
        if set(queried_old.series) - set(new.series):
            raise ValueError(
                "EIA response omits an entire cached series; history retained for review"
            )
    now = utc_now()
    receipt = capture(
        root, "eia_petroleum", name, json.dumps(payload, sort_keys=True).encode(), url
    )
    new["source_url"] = url
    new["release_date"] = (
        None  # API observation rows have no historical release timestamp.
    )
    new["publication_status"] = cfg["status"]
    new["first_seen_at"] = now
    new["last_changed_at"] = now
    added, revised = len(new), 0  # for the run log
    if not old.empty:
        known = old.set_index(["series", "period"])
        for idx, row in new.iterrows():
            pair = (row.series, row.period)
            if pair in known.index:
                added -= 1
                before = known.loc[pair]
                new.at[idx, "first_seen_at"] = before.get("first_seen_at")
                a, b = before.value, row.value
                if (pd.isna(a) and pd.isna(b)) or (
                    pd.notna(a) and pd.notna(b) and float(a) == float(b)
                ):
                    new.at[idx, "last_changed_at"] = before.get("last_changed_at")
                else:
                    revised += 1
    # The complete queried window is authoritative, including deleted observations.
    retained = (
        old[old.period < params["start"]]
        if not old.empty and "start" in params
        else pd.DataFrame()
    )
    merged = pd.concat([retained, new], ignore_index=True).sort_values(
        ["series", "period"]
    )
    for series, start in cfg.get("history_start_by_series", {}).items():
        merged = merged[~merged.series.eq(series) | merged.period.ge(start)]
    if not old.empty:
        capture(
            root,
            "eia_petroleum",
            name + "_clean",
            old.to_csv(index=False).encode(),
            url,
        )
    atomic_write_csv(merged, path)
    state[name] = {
        "status": "ok",
        "checked_at": now,
        "rows": len(merged),
        "last_full_at": now if audit else last_full,
        "source_url": url,
        "receipt": receipt,
        "reported_numeric": int(new.value.notna().sum()),
        "reported_missing": int(new.value.isna().sum()),
    }
    # Latest publisher release is an event on the table, not an invented release
    # timestamp for every historical observation. A page outage cannot erase data.
    if cfg.get("release_page"):
        try:
            r = get(cfg["release_page"], timeout=30, retries=1)
            text = BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)
            match = re.search(r"Release Date:\s*(\d{1,2}/\d{1,2}/\d{4})", text)
            page_receipt = capture(
                root,
                "eia_petroleum",
                name + "_release_page",
                r.content,
                cfg["release_page"],
            )
            state[name]["publication_event"] = {
                "release_date": pd.Timestamp(match.group(1)).strftime("%Y-%m-%d")
                if match
                else None,
                "source_url": cfg["release_page"],
                "receipt": page_receipt,
                "association": "latest table release; historical observation release dates unknown",
            }
        except Exception as exc:
            state[name]["publication_event_error"] = redact_sensitive_text(exc)
    atomic_write_json(state, state_path)
    return len(merged), added, revised


def company_tag(url):
    """Year ('2025') or month ('2026-10') of an official company import workbook address."""
    match = re.search(
        r"/petroleum/imports/companylevel/archive/(\d{4})/(?:(\d{4})_(\d{2})/)?data/[^/]+\.xlsx?$",
        urlparse(url).path,
    )
    if not match or urlparse(url).hostname != "www.eia.gov":
        raise ValueError(f"Not an official company import workbook address: {url}")
    year, _, month = match.groups()
    return f"{year}-{month}" if month else year


def parse_company(content, url, release_date=None):
    frame = pd.read_excel(BytesIO(content), dtype=str, keep_default_na=False)
    frame.columns = [str(c).strip().upper() for c in frame.columns]
    required = {
        "RPT_PERIOD",
        "R_S_NAME",
        "LINE_NUM",
        "PROD_NAME",
        "PORT_CODE",
        "PORT_CITY",
        "PORT_PADD",
        "GCTRY_CODE",
        "CNTRY_NAME",
        "QUANTITY",
    }
    if not required.issubset(frame.columns):
        raise ValueError("Company imports workbook schema changed")
    frame["source_row"] = (
        frame.index + 2
    )  # Original Excel row, including header. Line numbers can repeat by processing facility.
    frame = frame[
        frame.PROD_NAME.str.strip().str.upper().isin(["CRUDE OIL", "CRUDE OIL,FOREIGN"])
    ].copy()
    if frame.empty:
        raise ValueError("Workbook has no crude oil records")

    def period(s):
        s = str(s).strip()
        if re.fullmatch(r"\d{4}", s):
            year = int(s[:2])
            return f"{1900 + year if year >= 86 else 2000 + year:04d}-{s[2:]}"
        if re.fullmatch(r"\d{6}", s):
            return s[:4] + "-" + s[4:]
        return pd.Timestamp(s).strftime("%Y-%m")

    frame["period"] = frame.RPT_PERIOD.map(period)
    pd.to_datetime(frame.period, errors="raise")
    frame["value"] = pd.to_numeric(frame.QUANTITY, errors="coerce")
    if (
        frame.value.isna() & ~frame.QUANTITY.isin(["", "NA", "W", "--", "-", "(s)"])
    ).any():
        raise ValueError("Unrecognized company import quantity")
    if any(not math.isfinite(float(v)) or v < 0 for v in frame.value.dropna()):
        raise ValueError("Invalid import quantity")
    frame["units"] = "MBBL"
    frame["source_url"] = url
    frame["release_date"] = release_date
    frame["publication_status"] = (
        "monthly_final_revisions"
        if re.search(r"/data/impa", url)
        else "monthly_revisable"
    )
    return frame


def import_company(root, workbook, url, release_date=None):
    """Import one browser-downloaded workbook and republish the company history.

    EIA's robots.txt disallows automated access to these files (/*archive/), so nothing here requests them.
    """
    root = Path(root)
    now = utc_now()
    tag = company_tag(url)
    content = Path(workbook).read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    frame = parse_company(content, url, release_date)
    expected = (
        {tag} if len(tag) == 7 else {f"{tag}-{month:02d}" for month in range(1, 13)}
    )
    if set(frame.period) != expected:
        raise ValueError("Incomplete or mismatched import file periods")
    state_path = root / "state/eia_company.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    files = state.setdefault("files", {})
    cached = clean_path(root, "company_files/" + tag)
    receipt = capture(root, "eia_petroleum", "company_" + tag, content, url)
    frame["first_seen_at"] = now
    frame["source_version"] = digest
    if data_exists(cached):
        prior = read_company(cached)
        capture(
            root,
            "eia_petroleum",
            "company_clean_" + tag,
            prior.to_csv(index=False).encode(),
            url,
        )
        # A source line number is reused across ports and facilities.
        keys = [
            "period",
            "R_S_NAME",
            "LINE_NUM",
            "PORT_CODE",
            "GCTRY_CODE",
            "CNTRY_NAME",
            "PCOMP_RNAM",
            "PCOMP_SNAM",
            "PCOMP_STAT",
        ]
        keys = [key for key in keys if key in frame and key in prior]
        prior_keys = prior[keys].fillna("").astype(str).agg("\x1f".join, axis=1)
        new_keys = frame[keys].fillna("").astype(str).agg("\x1f".join, axis=1)
        known = dict(zip(prior_keys, prior.first_seen_at))
        frame["first_seen_at"] = [known.get(key, now) for key in new_keys]
    atomic_write_csv(frame, cached)
    files[tag] = {
        "status": "ok",
        "checked_at": now,
        "sha256": digest,
        "source_url": url,
        "receipt": receipt,
    }
    # Annual revised files supersede overlapping monthly files by period, preventing duplication.
    annual_periods = set()
    frames = []
    for name in sorted(files, key=lambda name: (len(name), name)):
        path = clean_path(root, "company_files/" + name)
        if not data_exists(path):
            continue
        part = read_company(path)
        if len(name) == 4:
            annual_periods.update(part.period)
        else:
            part = part[~part.period.isin(annual_periods)]
        frames.append(part)
    company = pd.concat(frames, ignore_index=True)
    atomic_write_csv(company, clean_path(root, "company"))
    atomic_write_json(
        dict(
            files=files,
            status="ok",
            attempted_at=now,
            cached_files=len(frames),
            latest_imported_period=company.period.max(),
        ),
        state_path,
    )
    print(f"Company imports {tag}: {len(frame)} rows", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--build-only", action="store_true")
    parser.add_argument(
        "--import-company",
        type=Path,
        metavar="WORKBOOK",
        help="Import a browser-downloaded company-level workbook (requires --source-url)",
    )
    parser.add_argument("--source-url", help="EIA address of the workbook")
    parser.add_argument("--release-date", help="Release date printed on the page")
    args = parser.parse_args()
    if bool(args.import_company) != bool(args.source_url):
        parser.error("--import-company and --source-url are used together")
    load_environment(ROOT)
    failed = []
    if args.import_company:
        import_company(ROOT, args.import_company, args.source_url, args.release_date)
        append_run_log("EIA petroleum", "company", "ok")
    elif not args.build_only:
        for name, cfg in config().items():
            try:
                count, added, revised = sync_api(name, cfg, full=args.full)
                append_run_log(
                    "EIA petroleum",
                    name,
                    "ok",
                    rows_before=count - added,
                    rows_after=count,
                    new_rows=added,
                    revised_rows=revised,
                )
                print(name, count, "rows", flush=True)
            except Exception as exc:
                message = redact_sensitive_text(exc)
                failed.append(name)
                path = ROOT / "state/eia_petroleum.json"
                state = json.loads(path.read_text()) if path.exists() else {}
                state[name] = {
                    **state.get(name, {}),
                    "status": "error",
                    "attempted_at": utc_now(),
                    "error": message,
                }
                atomic_write_json(state, path)
                append_run_log("EIA petroleum", name, "error", note=message)
                print(name, message, flush=True)
    from backend.collectors.eia.petroleum_build import build

    build(ROOT)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    from backend.common.file_lock import locked

    with locked(ROOT, "eia_petroleum"):
        main()
