"""Resumable bulletin backfill and three-month revision refresh using shared storage."""

from datetime import datetime, timezone
import logging
import time
import pandas as pd
from backend.common.common import (
    DATA,
    STATE,
    atomic_write_json,
    load_json,
    merge_revisions,
    sha256_bytes,
    utc_now,
)
from backend.storage.system import append_run_log
from backend.storage.path_io import (
    remove_data,
    atomic_write_bytes,
    atomic_write_csv,
    read_csv_if_exists,
)
from backend.common.http import get, retain_html_evidence
from backend.collectors.gacc.parser import (
    INDEX,
    discover,
    parse_table,
    monthly_observations,
)
from backend.collectors.gacc.analytics import (
    month_offset,
    derive,
    snapshot,
    BARRELS_PER_TONNE,
    CONVERSION_SOURCE,
)


PARSER_VERSION = 3


class Fetcher:
    def __init__(self, raw_dir):
        self.raw_dir, self.last_request = raw_dir, 0
        self.upstream_fetches = 0
        self.last_upstream_success_at = None

    def __call__(self, url, ttl_hours=6):
        path = self.raw_dir / (sha256_bytes(url.encode()) + ".html")
        if path.exists() and time.time() - path.stat().st_mtime < ttl_hours * 3600:
            content = path.read_bytes()
            retain_html_evidence(self.raw_dir, url, content)
            return content.decode("utf-8")
        time.sleep(max(0, 1.0 - (time.monotonic() - self.last_request)))
        try:
            response = get(url, timeout=30, retries=1)
        finally:
            self.last_request = time.monotonic()
        response.encoding = "utf-8"
        html = response.text
        if (
            "Major Export Commodities" not in html
            and "Major Import Commodities" not in html
        ):
            raise ValueError(f"Expected GACC content absent: {url}")
        if path.exists():
            retain_html_evidence(self.raw_dir, url, path.read_bytes())
        stamp = utc_now()
        retain_html_evidence(self.raw_dir, url, html.encode("utf-8"), stamp)
        atomic_write_bytes(path, html.encode("utf-8"))
        self.upstream_fetches += 1
        self.last_upstream_success_at = stamp
        return html


def access_denied(exc):
    response = getattr(exc, "response", None)
    return response is not None and response.status_code in (401, 403, 429)


def records(frame):
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def sync(full=False, *, data_dir=DATA, state_dir=STATE, fetch=None, log=True):
    clean = data_dir / "clean" / "gacc"
    path, evidence_path = (
        clean / "china_petroleum_trade_monthly.csv",
        clean / "reported_quantities.csv",
    )
    state_path = state_dir / "gacc_manifest.json"
    old, evidence = read_csv_if_exists(path), read_csv_if_exists(evidence_path)
    state = load_json(state_path) if state_path.exists() else {}
    fetch = fetch or Fetcher(data_dir / "raw" / "gacc")
    if isinstance(fetch, Fetcher):
        for url in state.get("tables", {}):
            path = fetch.raw_dir / (sha256_bytes(url.encode()) + ".html")
            if path.exists():
                retain_html_evidence(fetch.raw_dir, url, path.read_bytes())
    errors, tables = [], {}
    counts = dict(
        months_discovered=0,
        unchanged_observations=0,
        tables_parsed=0,
        inserted=0,
        updated=0,
        removed=0,
        skipped=0,
        failed=0,
    )
    manifest = state.get("tables", {})
    now = datetime.now(timezone.utc)
    checked = (
        datetime.fromisoformat(state["archive_checked_at"])
        if state.get("archive_checked_at")
        else None
    )
    backfill = (
        full
        or old.empty
        or not checked
        or state.get("archive_incomplete", False)
        or (now - checked).days >= 30
    )
    archive_ok = True
    blocked = False
    try:
        archives, found = discover(fetch(INDEX, 0 if full else 6))
        tables.update(found)
        # Archive URLs come exclusively from the inspected site's year-selector script.
        for url in archives:
            if url == INDEX:
                continue
            year = int(url.rsplit("monthly", 1)[1][:4])
            if not backfill and year < now.year - 1:
                continue
            try:
                _, found = discover(
                    fetch(url, 0 if full else 6 if year >= now.year - 1 else 24 * 30),
                    url,
                )
                tables.update(found)
            except Exception as exc:
                errors.append(f"Archive {url}: {exc}")
                archive_ok = False
                if access_denied(exc):
                    blocked = True
                    break
    except Exception as exc:
        errors.append(f"Index {INDEX}: {exc}")
        archive_ok = False
        blocked = access_denied(exc)
    cutoff = month_offset(str(old.period.max()), -2) if not old.empty else None
    new_rows, refreshed_urls = [], set()
    for url, direction in tables.items():
        manifest.setdefault(url, dict(direction=direction, status="pending"))
    for index, (url, info) in enumerate(sorted(manifest.items())):
        if blocked:
            break
        if (
            not full
            and info.get("parser_version") == PARSER_VERSION
            and not old.empty
            and info.get("status") == "parsed"
            and info.get("period", "") < cutoff
        ):
            counts["skipped"] += 1
            continue
        try:
            recent = cutoff is None or info.get("period", "9999") >= cutoff
            ttl = 0 if full else 6 if recent else 24 * 365
            rows = parse_table(fetch(url, ttl), url, info["direction"])
            new_rows.extend(rows)
            refreshed_urls.add(url)
            manifest[url] = dict(
                direction=info["direction"],
                status="parsed",
                period=rows[0]["period"],
                parser_version=PARSER_VERSION,
            )
            counts["tables_parsed"] += 1
            if counts["tables_parsed"] % 12 == 0:
                print(
                    f"GACC parsed {counts['tables_parsed']} tables ({index + 1}/{len(manifest)})",
                    flush=True,
                )
        except Exception as exc:
            info["status"] = "failed"
            counts["failed"] += 1
            message = f"Table {url}: {exc}"
            errors.append(message)
            logging.warning(message)
            # Respect explicit access denials; do not continue hammering a blocked host.
            if access_denied(exc):
                break
    counts["months_discovered"] = len(
        {v["period"] for v in manifest.values() if v.get("period")}
    )
    if new_rows:
        new = pd.DataFrame(new_rows).sort_values(
            ["published_at", "source_url"], na_position="first"
        )
        # Each successful page is an authoritative replacement of that page's
        # rows, including withdrawals. Failed pages retain their previous data.
        if not evidence.empty:
            evidence = evidence[~evidence.source_url.isin(refreshed_urls)]
        evidence, _, _ = merge_revisions(
            evidence, new, ["source_url", "series", "period"]
        )
        evidence = evidence.sort_values(["series", "period"])
        atomic_write_csv(evidence, evidence_path)
    output = (
        pd.DataFrame(monthly_observations(records(evidence)))
        if not evidence.empty
        else old
    )
    if not output.empty or (new_rows and not old.empty):
        if output.empty:
            output = pd.DataFrame(columns=old.columns)
        output = output.sort_values(["series", "period"])
        _, counts["inserted"], counts["updated"] = merge_revisions(
            old, output, ["series", "period"]
        )
        old_keys = set(zip(old.series, old.period)) if not old.empty else set()
        output_keys = set(zip(output.series, output.period))
        counts["removed"] = len(old_keys - output_keys)
        counts["unchanged_observations"] = (
            len(output) - counts["inserted"] - counts["updated"]
        )
        atomic_write_csv(output, path)
        derived = pd.DataFrame(derive(records(output)))
        if derived.empty:
            derived = pd.DataFrame(columns=list(output.columns))
        atomic_write_csv(derived, clean / "derived_monthly.csv")
        active_series = set(output.series)
        previous_series = set(old.series) if not old.empty else set()
        for obsolete in previous_series - active_series:
            remove_data(clean / (obsolete.lower() + ".csv"))
        for series, frame in output.groupby("series"):
            atomic_write_csv(frame, clean / (series.lower() + ".csv"))
        atomic_write_json(snapshot(records(output)), clean / "metrics.json")
        atomic_write_json(
            dict(
                source="GACC / China Customs",
                country="CN",
                frequency="monthly",
                canonical_unit="metric_tonnes",
                conversion_source=CONVERSION_SOURCE,
                barrels_per_tonne=BARRELS_PER_TONNE,
            ),
            clean / "metadata.json",
        )
    if archive_ok and backfill:
        state["archive_checked_at"] = now.isoformat()
    state.update(
        archive_incomplete=not archive_ok,
        parser_version=PARSER_VERSION,
        tables=manifest,
        checked_at=utc_now(),
        counts=counts,
        errors=errors,
        status="error" if errors or output.empty else "ok",
    )
    if getattr(fetch, "last_upstream_success_at", None):
        state["last_upstream_success_at"] = fetch.last_upstream_success_at
    if state["status"] == "ok" and getattr(fetch, "upstream_fetches", None) == 0:
        state["status"] = "cached"
    atomic_write_json(state, state_path)
    note = " | ".join(f"{k}: {v}" for k, v in counts.items())
    print("\nChina Customs / GACC: " + note, flush=True)
    if not output.empty:
        print(
            output.groupby("series").period.agg(["min", "max", "count"]).to_string(),
            flush=True,
        )
    if log:
        append_run_log(
            "GACC / China Customs",
            "china_petroleum_trade_monthly",
            state["status"],
            len(old),
            len(output),
            counts["inserted"],
            counts["updated"],
            note,
        )
    if errors or output.empty:
        raise RuntimeError(
            f"GACC incomplete: {len(errors)} errors; {len(output)} observations. See state/gacc_manifest.json"
        )
    return output, counts
