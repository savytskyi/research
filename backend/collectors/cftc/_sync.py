"""Collectors and normalizers for WTI (CFTC) and Brent (ICE) COT data."""

from datetime import date, datetime
from backend.common import cot
import io
import zipfile

import numpy as np
import pandas as pd
import requests

from backend.collectors.cftc import coverage
from backend.common.file_lock import exclusive
from backend.common.snapshots import capture
from backend.storage.path_io import data_exists, read_dataset_csv
from backend.common.common import (
    CONFIG,
    DATA,
    STATE,
    atomic_write_json,
    load_json,
    previous_year_settled,
    print_summary,
    revision_keys,
    settings,
    sha256_bytes,
    unpublished_new_year,
    utc_now,
)
from backend.storage.system import append_run_log
from backend.storage.path_io import (
    atomic_write_bytes,
    atomic_write_csv,
    read_csv_if_exists,
)
from backend.common.http import get, transient  # noqa: E402
from backend.markets.energy.cot_health import run_fetch  # noqa: E402


CFTC_START_YEAR = 2017
ICE_START_YEAR = 2011
CFTC_URL = "https://www.cftc.gov/files/dea/history/fut_disagg_txt_{year}.zip"
CFTC_BASELINE_URL = (
    "https://www.cftc.gov/files/dea/history/fut_disagg_txt_hist_2006_2016.zip"
)
# Disaggregated Futures-and-Options Combined report: options are included as delta-adjusted
# futures-equivalent contracts, so every row already contains the futures positions. It is a
# separate report, kept in its own raw/clean files and never added to the futures-only rows.
CFTC_COMBINED_URL = "https://www.cftc.gov/files/dea/history/com_disagg_txt_{year}.zip"
CFTC_COMBINED_BASELINE_URL = (
    "https://www.cftc.gov/files/dea/history/com_disagg_txt_hist_2006_2016.zip"
)
# ICE serves the current year's file from the "automated" folder that the report page
# (https://www.ice.com/report/122) links; past years stay under /futures/. The /futures/
# copy of the current year can remain online but frozen: in November 2026 it still ended
# at the 3 November report (Last-Modified 6 Nov) while the automated file had 10 November.
# Every candidate is read and the one with the latest position date wins, so a stale
# mirror can never hide a newer report and a moved file is still found.
ICE_URLS = (
    "https://www.ice.com/publicdocs/cot_report/automated/COTHist{year}.csv",
    "https://www.ice.com/publicdocs/futures/COTHist{year}.csv",
)

# _fetch_year: every candidate URL of a past year returned 404.
GONE = "gone"

# Report kind -> the FutOnly_or_Combined value every selected row must carry.
FUTURES_ONLY = "disaggregated_futures_only"
FUTURES_OPTIONS_COMBINED = "disaggregated_futures_options_combined"
REPORT_ROW_FLAG = {FUTURES_ONLY: "futonly", FUTURES_OPTIONS_COMBINED: "combined"}
MARKET_CONFIG = {
    FUTURES_ONLY: "cftc_markets.json",
    FUTURES_OPTIONS_COMBINED: "cftc_combined_markets.json",
}

DATE_COLUMNS = (
    "Report_Date_as_YYYY-MM-DD",
    "As_of_Date_Form_YYYY-MM-DD",
    "As_of_Date_Form_MM/DD/YYYY",
)


def _date_column(df):
    for column in DATE_COLUMNS:
        if column in df.columns:
            return column
    raise RuntimeError(
        "COT schema changed: no supported report-date column. "
        f"Columns: {list(df.columns)[:20]}"
    )


def _read_cftc_zip(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]
        if not names:
            raise RuntimeError("CFTC zip contains no files")
        with archive.open(names[0]) as stream:
            frame = pd.read_csv(stream, low_memory=False)
    _date_column(frame)
    return frame


def _read_ice_csv(content):
    frame = pd.read_csv(io.BytesIO(content), low_memory=False)
    _date_column(frame)
    if "Market_and_Exchange_Names" not in frame.columns:
        raise RuntimeError("ICE COT schema changed: missing market name")
    return frame


def _latest_date(frame):
    dates = pd.to_datetime(frame[_date_column(frame)], errors="coerce").dropna()
    return dates.max().strftime("%Y-%m-%d") if not dates.empty else ""


def _not_found(error):
    response = getattr(error, "response", None)
    return (
        isinstance(error, requests.HTTPError)
        and response is not None
        and response.status_code == 404
    )


def _fetch_year(url_templates, year, reader, today, retain):
    """(url, content, frame, latest position date) of the freshest candidate file, None or GONE.

    A candidate that is missing (HTTP 404) or unreadable is skipped while another one serves
    the year. On equal latest position dates the earlier candidate (the canonical URL) wins.
    When no candidate serves the year: None means the year's file is not published yet (first
    report of the year pending), GONE that every candidate of a past year returns 404 (ICE
    moved or retired the file); otherwise the first candidate's error is raised.
    """
    templates = (
        (url_templates,) if isinstance(url_templates, str) else tuple(url_templates)
    )
    best, errors = None, []
    timeout = settings()["request_timeout_seconds"]
    for template in templates:
        url = template.format(year=year)
        try:
            content = get(url, timeout=timeout).content
        except requests.RequestException as error:
            if not isinstance(error, requests.HTTPError) and not transient(error):
                raise
            errors.append(error)
            continue
        try:
            retain(url, content)
            frame = reader(content)
        except (RuntimeError, ValueError) as error:
            errors.append(error)
            continue
        latest = _latest_date(frame)
        if best is None or latest > best[3]:
            best = (url, content, frame, latest)
    if best is not None:
        return best
    if all(_not_found(error) for error in errors):
        if all(unpublished_new_year(error, year, today) for error in errors):
            return None
        if year < today.year:
            return GONE
    raise errors[0]


def _replaces_stored(url, latest, stored, url_templates, year):
    """Whether a fetched file may replace the stored copy of the same year.

    A file whose latest position date is older than the stored copy's never replaces it (a
    frozen fallback mirror must not roll data back). On the same latest date the file replaces
    the stored copy only from the same or a preferred candidate URL, so a revision published at
    the canonical URL is taken while a lower-priority mirror cannot overwrite it.
    """
    stored_latest = stored.get("latest_position_date") or ""
    if not stored_latest or latest > stored_latest:
        return True
    if latest < stored_latest:
        return False
    templates = (
        (url_templates,) if isinstance(url_templates, str) else tuple(url_templates)
    )
    rank = {
        template.format(year=year): index for index, template in enumerate(templates)
    }
    return rank.get(url, len(rank)) <= rank.get(stored.get("url"), len(rank))


def _years_to_check(raw_dir, extension, start_year, current_year, full, manifest=None):
    if full:
        return list(range(start_year, current_year + 1))
    missing = [
        year
        for year in range(start_year, current_year + 1)
        if not (raw_dir / f"cot_{year}{extension}").exists()
    ]
    years = set(missing + [current_year])
    previous = current_year - 1
    if previous >= start_year and not previous_year_settled(manifest or {}, previous):
        years.add(previous)
    return sorted(years)


def _require_report(frame, report, label):
    """Reject a single-report archive whose rows belong to the other report kind.

    CFTC publishes futures-only (fut_disagg) and combined (com_disagg) archives under
    near-identical names; a swapped URL would otherwise mix the two silently.
    """
    if report is None or "FutOnly_or_Combined" not in frame.columns:
        return frame
    flags = frame["FutOnly_or_Combined"].dropna().astype(str).str.strip().str.casefold()
    wrong = sorted(set(flags) - {REPORT_ROW_FLAG[report]})
    if wrong:
        raise RuntimeError(
            f"{label} archive is not a {report} report: FutOnly_or_Combined={wrong}"
        )
    return frame


def _archive_bytes(root, entry):
    receipt = load_json(root / entry["receipt"])
    content = (root / receipt["raw_path"]).read_bytes()
    if sha256_bytes(content) != entry["sha256"]:
        raise ValueError(f"COT archived bytes do not match {entry['sha256']}")
    return content


def _position_dates(frame):
    return pd.to_datetime(
        frame[_date_column(frame)], format="mixed", errors="coerce"
    ).dt.strftime("%Y-%m-%d")


def _aggregate(frames):
    # Defragment after concatenating schema variants from older archives. This
    # also avoids pandas' highly-fragmented-frame warning when adding our date.
    all_rows = pd.concat(frames, ignore_index=True, sort=False).copy()
    # ICE files list futures-only and futures+options rows for the same market and
    # date (2011-2013 under an identical market name); CFTC contract codes can share
    # a name. Both belong in the key, or one row silently replaces the other.
    key = ["Market_and_Exchange_Names", "observation_date"]
    if "FutOnly_or_Combined" in all_rows.columns:
        key.append("FutOnly_or_Combined")
    if "CFTC_Contract_Market_Code" in all_rows.columns:
        # Codes parse as numbers in some year files and text in others.
        all_rows["_contract_key"] = _normalized_contract_code(
            all_rows["CFTC_Contract_Market_Code"]
        )
        key.append("_contract_key")
    all_rows = (
        all_rows.drop_duplicates(key, keep="last")
        .drop(columns=["_contract_key"], errors="ignore")
        .sort_values(["observation_date", "Market_and_Exchange_Names"])
        .reset_index(drop=True)
    )
    return all_rows


def _sync_year_files(source, url_template, start_year, extension, reader, **kwargs):
    file_key = (kwargs.pop("file_key", None) or source).lower()
    with exclusive(STATE / f"{file_key}_cot.lock"):
        return _sync_archives(
            source, url_template, start_year, extension, reader, file_key, **kwargs
        )


def _sync_archives(
    source,
    url_template,
    start_year,
    extension,
    reader,
    file_key,
    *,
    full=False,
    baseline_url=None,
    dataset=FUTURES_ONLY,
    report=None,
    output_name=None,
    project=None,
    supplied=None,
):
    """``supplied`` maps years to operator-supplied files. No request is sent for them or for other years."""
    today = datetime.now()
    raw_dir = DATA / "raw" / "cftc" / file_key
    state_path = STATE / f"{file_key}_cot_manifest.json"
    output = (
        DATA
        / "clean"
        / "cftc"
        / f"{output_name or file_key + '_disaggregated_all'}.csv"
    )
    root = DATA.parent
    default_flag = REPORT_ROW_FLAG.get(report, "futonly")
    manifest = load_json(state_path) if state_path.exists() else {"files": {}}
    files = manifest["files"]
    archives = (["baseline"] if baseline_url else []) + [
        str(year) for year in range(start_year, today.year + 1)
    ]

    def path(key):
        return raw_dir / f"cot_{key}{extension}"

    def retain(key, url, content):
        return capture(root, "cftc", f"{file_key}_{key}", content, url)

    def stored_archive(key):
        entry = files.get(key, {})
        if "receipt" in entry:
            return _archive_bytes(root, entry), entry
        if not path(key).exists():
            return None, entry
        content = path(key).read_bytes()
        sha = sha256_bytes(content)
        if entry.get("sha256") and sha != entry["sha256"]:
            raise ValueError(
                f"{file_key}/{key}: legacy archive and manifest checksum differ"
            )
        entry = {
            **entry,
            "sha256": sha,
            "receipt": retain(key, entry.get("url"), content),
        }
        files[key] = entry
        return content, entry

    def parse(content):
        frame = _require_report(reader(content), report, file_key)
        frame["observation_date"] = _position_dates(frame)
        if frame.empty or frame["observation_date"].isna().any():
            raise ValueError(
                f"{file_key} COT archive contains no rows or invalid report dates"
            )
        return frame

    def coverage_keys(frame):
        return coverage.keys(frame, frame["observation_date"], source, default_flag)

    def publish(frame=None):
        # The pending manifest names only validated, immutable bytes. Complete the
        # projections from those bytes after an interruption, before fetching again.
        if frame is None:
            frame = assemble({})
        atomic_write_csv(frame, output)
        for key, entry in files.items():
            if "receipt" in entry and (
                not path(key).exists()
                or sha256_bytes(path(key).read_bytes()) != entry["sha256"]
            ):
                atomic_write_bytes(path(key), _archive_bytes(root, entry))
        manifest.pop("pending", None)
        atomic_write_json(manifest, state_path)

    def assemble(parsed):
        frames = []
        for key in archives:
            if key in parsed:
                frame = parsed[key]
            else:
                content, _ = stored_archive(key)
                if content is None:
                    continue
                frame = parse(content)
            frames.append(project(frame) if project else frame)
        if not frames:
            raise RuntimeError(f"No local {source} COT year files are available")
        return _aggregate(frames)

    if manifest.get("pending"):
        publish()

    years = _years_to_check(raw_dir, extension, start_year, today.year, full, manifest)
    checks = (
        ["baseline"] if baseline_url and (full or not path("baseline").exists()) else []
    )
    checks += list(map(str, years))
    if supplied is not None:
        checks = sorted(supplied)
    notes, parsed, changed = [], {}, 0
    withdrawals = {tuple(row) for row in manifest.get("withdrawals", [])}
    for key in checks:
        print(f"{source} COT: checking {key}")
        old_bytes, stored = stored_archive(key)

        if supplied is not None:
            url, content = supplied[key]
            frame = parse(content)
            fetched = (url, content, frame, _latest_date(frame))
        elif key == "baseline":
            content = get(
                baseline_url, timeout=settings()["request_timeout_seconds"]
            ).content
            retain(key, baseline_url, content)
            frame = parse(content)
            fetched = (baseline_url, content, frame, _latest_date(frame))
        else:
            fetched = _fetch_year(
                url_template,
                int(key),
                parse,
                today,
                lambda url, content: retain(key, url, content),
            )
        if fetched is None:
            continue
        if fetched == GONE:
            if old_bytes is None:
                raise RuntimeError(
                    f"{source} COT {key} file is not served by any candidate URL and no copy is stored"
                )
            notes.append(f"{key} file no longer served (404); stored copy kept")
            continue

        url, content, frame, latest = fetched
        sha = sha256_bytes(content)
        old_frame = (
            parse(old_bytes)
            if old_bytes is not None and sha != stored["sha256"]
            else None
        )
        if old_bytes is not None and not stored.get("latest_position_date"):
            stored["latest_position_date"] = _latest_date(
                old_frame if old_frame is not None else frame
            )
        approved = set()
        missing = set()
        if old_frame is not None:
            new_keys = coverage_keys(frame)
            missing = coverage_keys(old_frame) - new_keys
            if missing:
                approved = coverage.reviewed_withdrawals(
                    root, CONFIG, file_key, key, sha, missing
                )
        if (
            key != "baseline"
            and old_bytes is not None
            and not _replaces_stored(url, latest, stored, url_template, int(key))
            and not (
                approved
                and _replaces_stored(
                    url, stored["latest_position_date"], stored, url_template, int(key)
                )
            )
        ):
            notes.append(
                f"{key}: {url} ends {latest}, older than or not preferred to the stored copy "
                f"({stored.get('latest_position_date')}, {stored.get('url')}); stored copy kept"
            )
            files[key] = {**stored, "checked_at_utc": utc_now()}
            continue
        coverage.require_coverage(f"{file_key}/{key} ({sha})", missing, set(), approved)
        withdrawals.update(approved)
        parsed[key] = frame
        changed += int(sha != stored.get("sha256"))
        files[key] = {
            "url": url,
            "sha256": sha,
            "receipt": retain(key, url, content),
            "latest_position_date": latest,
            "checked_at_utc": utc_now(),
        }

    all_rows = assemble(parsed)
    previous = read_csv_if_exists(output)
    if not previous.empty or withdrawals:
        published_keys = coverage_keys(all_rows)
        if not previous.empty:
            coverage.require_coverage(
                str(output), coverage_keys(previous), published_keys, withdrawals
            )
        withdrawals.difference_update(published_keys)
    manifest["withdrawals"] = sorted(withdrawals)
    manifest["pending"] = True
    atomic_write_json(manifest, state_path)
    publish(all_rows)
    new_rows = max(0, len(all_rows) - len(previous))
    append_run_log(
        source,
        dataset,
        "ok",
        len(previous),
        len(all_rows),
        new_rows,
        0,
        f"year files changed={changed}",
    )
    print_summary(
        f"{source} {dataset.replace('_', ' ')}",
        all_rows[["Market_and_Exchange_Names", "observation_date"]],
        new_rows=new_rows,
        date_col="observation_date",
    )
    latest = all_rows["observation_date"].max()
    origin = files.get(str(max(years)), {}).get("url") if years else None
    detail = f"Upstream aggregate committed; latest position date {latest}" + (
        f" ({origin})" if origin else ""
    )
    return detail + "".join(f"; {note}" for note in notes)


def sync_cftc(full=False):
    return run_fetch(
        DATA.parent,
        "CFTC",
        lambda: _sync_year_files(
            "CFTC",
            CFTC_URL,
            CFTC_START_YEAR,
            ".zip",
            _read_cftc_zip,
            full=full,
            baseline_url=CFTC_BASELINE_URL,
            report=FUTURES_ONLY,
        ),
    )


def sync_cftc_combined(full=False):
    """CFTC Disaggregated Futures-and-Options Combined history (2006 baseline + yearly files).

    Fetch health is tracked separately (state/cftc_combined_fetch_health.json) so a combined
    download failure never marks the futures-only CFTC collector as failed, or vice versa.
    """
    return run_fetch(
        DATA.parent,
        "CFTC_COMBINED",
        lambda: _sync_year_files(
            "CFTC",
            CFTC_COMBINED_URL,
            CFTC_START_YEAR,
            ".zip",
            _read_cftc_zip,
            full=full,
            baseline_url=CFTC_COMBINED_BASELINE_URL,
            file_key="cftc_combined",
            dataset=FUTURES_OPTIONS_COMBINED,
            report=FUTURES_OPTIONS_COMBINED,
        ),
    )


def import_ice_cot(year, content, url):
    """Publish an ICE yearly file that the operator downloaded, with the checks of a collected file."""
    return _sync_year_files(
        "ICE",
        ICE_URLS,
        ICE_START_YEAR,
        ".csv",
        _read_ice_csv,
        supplied={str(year): (url, content)},
    )


def sync_ice_cot(full=False):
    return run_fetch(
        DATA.parent,
        "ICE",
        lambda: _sync_year_files(
            "ICE",
            ICE_URLS,
            ICE_START_YEAR,
            ".csv",
            _read_ice_csv,
            full=full,
        ),
    )


def _normalized_contract_code(series):
    return coverage.contract_code(series)


_REPORT_CAPTURE_COLUMNS = ("downloaded_at", "available_date", "availability_quality")


def _track_observations(out, old):
    """Keep report provenance and timestamp each change to the normalized row."""
    revision = "revision_first_seen_at"
    timestamps = [*_REPORT_CAPTURE_COLUMNS, revision]
    key = "observation_date"
    added, changed = revision_keys(
        old.drop(columns=timestamps, errors="ignore"), out, [key]
    )
    previous = (
        old.drop_duplicates(key, keep="last").set_index(key).reindex(columns=timestamps)
        if not old.empty
        else pd.DataFrame(columns=timestamps)
    )
    out = out.reset_index(drop=True)
    for field in timestamps:
        out[field] = out[key].map(previous[field]).astype("string")

    seen = utc_now()
    new = out[key].isin(added)
    out.loc[new, "downloaded_at"] = seen
    out.loc[new, "available_date"] = seen[:10]
    out.loc[new, "availability_quality"] = "first_seen_download"
    out.loc[out[key].isin(added | changed), revision] = seen
    return out, len(added), len(changed)


def _numeric_column(frame, *names):
    result = None
    for name in names:
        if name in frame.columns:
            values = pd.to_numeric(frame[name], errors="coerce")
            values = values.where(np.isfinite(values))
            result = values if result is None else result.combine_first(values)
    if result is None:
        raise RuntimeError(f"COT schema changed: none of {names} exists")
    return result


def _market_config(name, report=FUTURES_ONLY):
    if report not in MARKET_CONFIG:
        raise RuntimeError(f"Unsupported COT report {report}")
    cfg = load_json(CONFIG / MARKET_CONFIG[report])[name]
    if cfg.get("report", FUTURES_ONLY) != report:
        raise RuntimeError(f"{name} is configured as {cfg.get('report')}, not {report}")
    return cfg


def _source_file(source, report):
    # CFTC publishes the two reports as separate archives; ICE puts both kinds in one file
    # and tags each row with FutOnly_or_Combined.
    if source == "CFTC" and report == FUTURES_OPTIONS_COMBINED:
        return DATA / "clean" / "cftc" / "cftc_combined_disaggregated_all.csv"
    return DATA / "clean" / "cftc" / f"{source.lower()}_disaggregated_all.csv"


def select_market_rows(frame, cfg, source, report):
    """Rows of one market and one report kind, at most one per position date.

    ICE renamed its Brent combined row in March 2013 ("ICE Brent Crude Futures" tagged
    Combined, then "ICE Brent Crude Futures and Options"); market_names lists every name
    used for the same market, and two names on one date are an error, never a choice.
    """
    flag = REPORT_ROW_FLAG[report]
    if source == "CFTC":
        if "CFTC_Contract_Market_Code" not in frame.columns:
            raise RuntimeError("CFTC schema changed: missing contract market code")
        codes = _normalized_contract_code(frame["CFTC_Contract_Market_Code"])
        selected = frame.loc[codes.eq(cfg["contract_market_code"])].copy()
    elif source == "ICE":
        names = cfg.get("market_names") or [cfg["market_name"]]
        selected = frame.loc[
            frame["Market_and_Exchange_Names"].astype(str).isin(names)
        ].copy()
    else:
        raise RuntimeError(f"Unsupported COT source {source}")
    if "FutOnly_or_Combined" in selected.columns:
        flags = selected["FutOnly_or_Combined"].astype(str).str.strip().str.casefold()
        selected = selected.loc[flags.eq(flag)].copy()
    elif report != FUTURES_ONLY:
        raise RuntimeError(
            f"{source} file has no FutOnly_or_Combined column; cannot select {report}"
        )
    if source == "ICE" and not selected.empty:
        per_date = selected.groupby("observation_date")[
            "Market_and_Exchange_Names"
        ].nunique()
        clashes = per_date[per_date > 1]
        if not clashes.empty:
            raise RuntimeError(
                f"{cfg.get('market_name')}: more than one market name on {list(clashes.index[:5])}"
            )
    return selected


def extract_market(name, report=FUTURES_ONLY):
    cfg = _market_config(name, report)
    source = cfg["source"].upper()
    stream = (
        "cftc_combined"
        if source == "CFTC" and report != FUTURES_ONLY
        else source.lower()
    )
    with exclusive(STATE / f"{stream}_cot.lock"):
        return _extract_market(name, report, cfg, source, stream)


def _extract_market(name, report, cfg, source, stream):
    src = _source_file(source, report)
    if not data_exists(src):
        raise SystemExit(
            f"Run the {source} {report} COT collector before extracting {name}."
        )

    frame = read_dataset_csv(src, low_memory=False)
    selected = select_market_rows(frame, cfg, source, report)

    if selected.empty:
        names = sorted(frame["Market_and_Exchange_Names"].dropna().astype(str).unique())
        nearby = [
            market
            for market in names
            if "CRUDE" in market.upper() or "WTI" in market.upper()
        ]
        raise RuntimeError(
            f"No {source} market matched {name}. Nearby markets: {nearby[:30]}"
        )

    selected["observation_date"] = pd.to_datetime(
        selected["observation_date"], errors="coerce"
    ).dt.strftime("%Y-%m-%d")
    selected = (
        selected.dropna(subset=["observation_date"])
        .sort_values("observation_date", kind="stable")
        .drop_duplicates("observation_date", keep="last")
    )

    out = pd.DataFrame(
        {
            "source": source,
            "series": name,
            "observation_date": selected["observation_date"],
            "release_date": pd.NA,
            "estimated_release_date": selected["observation_date"].map(
                lambda d: (
                    cot.scheduled(date.fromisoformat(d), source == "ICE")
                    .date()
                    .isoformat()
                    if d >= cot.START.isoformat()
                    else (date.fromisoformat(d) + cot.DAY * 3).isoformat()
                )
            ),
            "market_name": selected["Market_and_Exchange_Names"].astype(str),
            "unit": selected.get(
                "Contract_Units", pd.Series(pd.NA, index=selected.index)
            ),
            "open_interest": _numeric_column(selected, "Open_Interest_All"),
            "producer_merchant_long": _numeric_column(
                selected, "Prod_Merc_Positions_Long_All"
            ),
            "producer_merchant_short": _numeric_column(
                selected, "Prod_Merc_Positions_Short_All"
            ),
            "swap_dealer_long": _numeric_column(selected, "Swap_Positions_Long_All"),
            "swap_dealer_short": _numeric_column(
                selected, "Swap__Positions_Short_All", "Swap_Positions_Short_All"
            ),
            "managed_money_long": _numeric_column(
                selected, "M_Money_Positions_Long_All"
            ),
            "managed_money_short": _numeric_column(
                selected, "M_Money_Positions_Short_All"
            ),
            # Other reportables, spreads and non-reportables complete the open-interest identity:
            # OI = sum over categories of (long + spread) + non-reportable long, and the same on the
            # short side (PMPU has no spread column). Market Pulse uses it for shares of open interest.
            "other_reportable_long": _numeric_column(
                selected, "Other_Rept_Positions_Long_All"
            ),
            "other_reportable_short": _numeric_column(
                selected, "Other_Rept_Positions_Short_All"
            ),
            "swap_dealer_spread": _numeric_column(
                selected, "Swap__Positions_Spread_All", "Swap_Positions_Spread_All"
            ),
            "managed_money_spread": _numeric_column(
                selected, "M_Money_Positions_Spread_All"
            ),
            "other_reportable_spread": _numeric_column(
                selected, "Other_Rept_Positions_Spread_All"
            ),
            "nonreportable_long": _numeric_column(
                selected, "NonRept_Positions_Long_All"
            ),
            "nonreportable_short": _numeric_column(
                selected, "NonRept_Positions_Short_All"
            ),
        }
    )
    out["producer_merchant_net"] = (
        out["producer_merchant_long"] - out["producer_merchant_short"]
    )
    out["swap_dealer_net"] = out["swap_dealer_long"] - out["swap_dealer_short"]
    out["managed_money_net"] = out["managed_money_long"] - out["managed_money_short"]
    out["other_reportable_net"] = (
        out["other_reportable_long"] - out["other_reportable_short"]
    )
    out["managed_money_net_pct_oi"] = (
        out["managed_money_net"] / out["open_interest"].replace(0, pd.NA) * 100
    )
    cot.weekly_stats(out, source == "ICE")

    if report != FUTURES_ONLY:
        # Futures-only files keep their existing schema; combined files say what they are.
        out.insert(2, "report", report)
        _validate_combined_market(name, cfg.get("futures_only_series"), out)

    path = DATA / "clean" / "cftc" / f"{name}.csv"
    old = read_csv_if_exists(path)
    if not old.empty:
        approved = coverage.market_dates(
            coverage.active_withdrawals(STATE, stream), cfg, REPORT_ROW_FLAG[report]
        )
        coverage.require_coverage(
            name, set(old["observation_date"]), set(out["observation_date"]), approved
        )
        # Annual position archives cannot supersede independently recorded publication evidence.
        if "release_date" in old and old["release_date"].notna().any():
            releases = old.drop_duplicates("observation_date", keep="last").set_index(
                "observation_date"
            )["release_date"]
            out["release_date"] = out["observation_date"].map(releases)
    out, added, revised = _track_observations(out, old)
    atomic_write_csv(out, path)
    append_run_log(source, name, "ok", len(old), len(out), added, revised)
    print_summary(f"{source} {name}", out, added, revised, "observation_date")
    return out


def check_combined_contains_futures(combined, futures_only):
    """Dates where combined open interest is below futures-only open interest.

    Options enter the combined report as delta-adjusted futures equivalents on top of the
    futures positions, so combined OI >= futures-only OI on every shared date. A violation
    means the two files were swapped or a market was mismatched.
    """
    merged = combined[["observation_date", "open_interest"]].merge(
        futures_only[["observation_date", "open_interest"]],
        on="observation_date",
        suffixes=("_combined", "_futures"),
    )
    bad = merged.loc[merged["open_interest_combined"] < merged["open_interest_futures"]]
    return bad["observation_date"].tolist()


def _validate_combined_market(name, pair, out):
    pair_path = DATA / "clean" / "cftc" / f"{pair}.csv" if pair else None
    if pair_path is not None and data_exists(pair_path):
        bad = check_combined_contains_futures(
            out, read_dataset_csv(pair_path, low_memory=False)
        )
        if bad:
            raise RuntimeError(
                f"{name}: combined open interest below futures-only {pair} on {bad[:5]}"
                f" ({len(bad)} dates); refusing to publish a possibly swapped report"
            )


def extract_combined_market(name):
    return extract_market(name, FUTURES_OPTIONS_COMBINED)
