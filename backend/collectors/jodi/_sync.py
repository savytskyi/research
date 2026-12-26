from datetime import datetime
import io
import pandas as pd
import requests

from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import DATA, STATE, atomic_write_json
from backend.storage.path_io import atomic_write_bytes, atomic_write_csv
from backend.common.common import sha256_bytes, settings, utc_now, print_summary
from backend.storage.system import append_run_log
from backend.common.http import get
from backend.common.snapshots import capture
from backend.collectors.jodi.vintages import record_fetch

BASE = "https://www.jodidata.org/_resources/files/downloads/oil-data/annual-csv/{kind}/{filename}"

# Revisions change a few rows. A file that lost more than this is truncated.
MIN_REPLACEMENT_SHARE = 0.5


def _annual_urls(kind, year, current_year):
    archived = BASE.format(kind=kind, filename=f"{year}.csv")
    active = BASE.format(kind=kind, filename=f"{kind}year{year}.csv")
    return (active, archived) if year == current_year else (archived, active)


def _get_annual_file(kind, year, current_year, timeout):
    last_404 = None
    for url in _annual_urls(kind, year, current_year):
        try:
            return get(url, timeout=timeout), url
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
            last_404 = exc
    raise last_404


def _read_csv_bytes(content):
    for enc in ("utf-8-sig", "utf-8", "latin1"):
        try:
            return pd.read_csv(io.BytesIO(content), encoding=enc, low_memory=False)
        except UnicodeDecodeError:
            pass
    return pd.read_csv(io.BytesIO(content), low_memory=False)


def _years_to_check(kind, raw_dir, start_year, current_year, revision_years, full):
    if full:
        return list(range(start_year, current_year + 1))

    missing = [
        year
        for year in range(start_year, current_year + 1)
        if not (raw_dir / f"{kind}_{year}.csv").exists()
    ]
    recent_start = max(start_year, current_year - revision_years + 1)
    recent = range(recent_start, current_year + 1)
    return sorted(set(missing + list(recent)))


def sync_jodi(kind, full=False):
    s = settings()
    start_year = int(s["jodi_start_year"])
    current = datetime.now().year
    revision_years = int(s["jodi_revision_years"])
    raw_dir = DATA / "raw" / "jodi" / kind
    raw_dir.mkdir(parents=True, exist_ok=True)

    manifest_path = STATE / f"jodi_{kind}_manifest.json"
    if manifest_path.exists():
        import json

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {"source": "JODI", "kind": kind, "files": {}}

    years = _years_to_check(
        kind,
        raw_dir,
        start_year,
        current,
        revision_years,
        full,
    )

    downloaded = 0
    unchanged = 0
    for year in years:
        print(f"JODI {kind}: checking {year}")
        try:
            r, url = _get_annual_file(
                kind, year, current, timeout=s["request_timeout_seconds"]
            )
        except requests.HTTPError as exc:
            if (
                exc.response is not None
                and exc.response.status_code == 404
                and year == current
            ):
                print("  current-year file is not published yet; skipped")
                continue
            raise
        fetched_at = utc_now()
        content = r.content
        digest = sha256_bytes(content)
        old_digest = manifest.get("files", {}).get(str(year), {}).get("sha256")
        path = raw_dir / f"{kind}_{year}.csv"

        if digest == old_digest and path.exists():
            print("  unchanged")
            unchanged += 1
        else:
            # Validate before replacing a good local file.
            df = _read_csv_bytes(content)
            required = {
                "REF_AREA",
                "TIME_PERIOD",
                "ENERGY_PRODUCT",
                "FLOW_BREAKDOWN",
                "UNIT_MEASURE",
                "OBS_VALUE",
            }
            missing_cols = required - set(df.columns)
            if missing_cols:
                raise RuntimeError(
                    f"JODI {year} schema changed; missing {sorted(missing_cols)}"
                )
            stored = len(_read_csv_bytes(path.read_bytes())) if path.exists() else 0
            if df.empty or len(df) < stored * MIN_REPLACEMENT_SHARE:
                raise RuntimeError(
                    f"JODI {year} replacement refused: {len(df):,} rows instead of {stored:,}"
                )
            if path.exists():
                # Previously unversioned bytes: known now, not at their old mtime.
                prior_url = manifest.get("files", {}).get(str(year), {}).get("url", url)
                capture(
                    DATA.parent, "jodi", f"{kind}_{year}", path.read_bytes(), prior_url
                )
            capture(DATA.parent, "jodi", f"{kind}_{year}", content, url)
            atomic_write_bytes(path, content)
            print(f"  saved {path} ({len(df):,} rows)")
            downloaded += 1

        if digest == old_digest:
            capture(DATA.parent, "jodi", f"{kind}_{year}", content, url)

        # Every check, changed or not: fetch time and server timestamp for point-in-time vintages (jodi/vintages.py).
        record_fetch(
            DATA.parent,
            kind,
            year,
            url,
            digest,
            r.headers,
            fetched_at,
            digest != old_digest,
        )

        manifest.setdefault("files", {})[str(year)] = {
            "url": url,
            "sha256": digest,
            "checked_at_utc": fetched_at,
            "etag": r.headers.get("ETag"),
            "last_modified": r.headers.get("Last-Modified"),
        }

    atomic_write_json(manifest, manifest_path)

    # Rebuild merged CSV only from local raw files. No additional HTTP.
    frames = []
    for year in range(start_year, current + 1):
        p = raw_dir / f"{kind}_{year}.csv"
        if p.exists():
            df = read_dataset_csv(p, low_memory=False)
            df["SOURCE_YEAR_FILE"] = year
            frames.append(df)

    if not frames:
        raise RuntimeError(f"No local JODI {kind} files exist.")

    merged = pd.concat(frames, ignore_index=True, sort=False)
    key = [
        "REF_AREA",
        "TIME_PERIOD",
        "ENERGY_PRODUCT",
        "FLOW_BREAKDOWN",
        "UNIT_MEASURE",
    ]
    merged = merged.drop_duplicates(key, keep="last")
    merged = merged.sort_values(
        ["TIME_PERIOD", "REF_AREA", "ENERGY_PRODUCT", "FLOW_BREAKDOWN", "UNIT_MEASURE"]
    )
    out = DATA / "clean" / "jodi" / f"{kind}_all.csv"
    old_rows = len(read_dataset_csv(out, low_memory=False)) if data_exists(out) else 0
    atomic_write_csv(merged, out)

    append_run_log(
        "JODI",
        kind,
        "ok",
        old_rows,
        len(merged),
        max(0, len(merged) - old_rows),
        0,
        f"files changed={downloaded}; checked unchanged={unchanged}",
    )
    print_summary(
        f"JODI {kind}",
        merged,
        max(0, len(merged) - old_rows),
        0,
        "TIME_PERIOD",
    )
