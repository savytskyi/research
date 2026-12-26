"""Availability and selection of the exact archived MOMR editions."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re

from backend.collectors.steo.publication import (
    available_at,
    date_cutoff,
    eligible_editions,
    evidence_instant,
)
from backend.common.timestamp import timestamp


def publication_evidence(release, *, legacy_download=False):
    # A cover date identifies the issue. Publisher evidence must identify the
    # exact PDF, since a replacement can retain the original cover.
    evidence = release.get("publication") or {}
    # The retired downloader wrote the batch start into fetched_at before
    # downloading any PDF. It is not a receipt for those archived bytes.
    receipt = None if legacy_download else release.get("fetched_at")
    available, basis = None, None
    if (
        not release.get("reinstated")
        and evidence.get("source_sha256") == release["sha256"]
        and evidence.get("publication_source")
    ):
        try:
            if evidence.get("published_at"):
                available = timestamp(evidence["published_at"])
                basis = "publisher_timestamp"
            elif evidence.get("published_date"):
                day = date.fromisoformat(evidence["published_date"])
                available = date_cutoff(day + timedelta(days=1))
                basis = "publisher_date"
        except (ValueError, TypeError, AttributeError, OverflowError):
            pass
    if available is None:
        try:
            available, basis = timestamp(receipt), "report_retrieval"
        except (ValueError, TypeError, AttributeError):
            pass
    return dict(
        evidence,
        retrieved_at_utc=receipt,
        available_at=available.astimezone(timezone.utc).isoformat()
        if available
        else None,
        availability_basis=basis,
    )


def previous_month(vintage):
    year, month = map(int, vintage.split("-"))
    return f"{year - (month == 1)}-{month - 1 or 12:02}"


def current_reports(releases):
    """Select by acquisition, allowing a sole undated legacy report for display."""
    grouped = defaultdict(list)
    for row in releases:
        grouped[row["vintage"]].append(row)
    reports, conflicts = {}, {}
    for month, rows in grouped.items():
        dated = [(evidence_instant(row.get("fetched_at")), row) for row in rows]
        last = max((at for at, _ in dated if at is not None), default=None)
        tied = [row for at, row in dated if at == last]
        if len({r["sha256"] for r in tied}) > 1:
            conflicts[month] = "ambiguous editions with the same acquisition time"
        else:
            reports[month] = tied[-1]
    return reports, conflicts


def select_reports(index, cutoff, *, require_active=False):
    """Select one hash per month. A tied newest edition leaves that month unavailable."""
    editions = index.get("editions", [])
    cutoff = min(cutoff, datetime.now(timezone.utc))
    by_month = defaultdict(list)
    for entry in eligible_editions(editions, cutoff):
        by_month[entry["vintage"]].append(entry)

    reports, excluded = {}, {}
    vintages = {e["vintage"] for e in editions or index.get("vintages", [])}
    for month in sorted(vintages):
        candidates = by_month[month]
        if not candidates:
            excluded[month] = "no edition with verified availability by the cutoff"
        elif (
            len(
                {
                    (row["source_sha256"], row.get("sha256"))
                    for row in candidates
                    if available_at(row) == available_at(candidates[-1])
                }
            )
            > 1
        ):
            excluded[month] = "ambiguous editions with the same availability time"
        else:
            reports[month] = candidates[-1]
    if require_active and by_month:
        active = max((month for month, rows in by_month.items() if rows), default=None)
        if active in excluded:
            return {}, excluded
    return reports, excluded


def read_report(directory, entry):
    if not re.fullmatch(r"\d{4}-\d{2}-[a-f0-9]{64}\.json", entry["file"]) or not entry[
        "file"
    ].endswith(f"-{entry['sha256']}.json"):
        raise ValueError("OPEC prepared file name is invalid")
    content = (directory / entry["file"]).read_bytes()
    if sha256(content).hexdigest() != entry["sha256"]:
        raise ValueError("OPEC prepared checksum failed")
    report = json.loads(content)
    if "source_sha256" in entry and (
        report["sha256"] != entry["source_sha256"]
        or report["publication"] != entry["publication"]
        or report["vintage"] != entry["vintage"]
    ):
        raise ValueError("OPEC prepared edition metadata mismatch")
    report["production"] = [
        r for r in report.get("production", []) if r.get("unit") == "tb/d"
    ]
    report["forecasts"] = [
        r for r in report.get("forecasts", []) if r.get("unit") == "mb/d"
    ]
    return report
