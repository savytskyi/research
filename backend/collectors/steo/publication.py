"""Publication evidence and the conservative clock shared by STEO research readers."""

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from zoneinfo import ZoneInfo

EIA = "https://www.eia.gov/outlooks/steo/"
ARCHIVE = EIA + "outlook.php"
NEW_YORK = ZoneInfo("America/New_York")


@lru_cache(maxsize=1)
def audited_editions():
    return json.loads(Path(__file__).with_name("publication_dates.json").read_text())


def current_issue_date(html):
    """EIA labels the current issue separately from the table of archived issues."""
    match = re.search(
        r"<strong>Release Date:</strong>\s*([A-Za-z]+ \d{1,2}, \d{4})", html
    )
    return (
        datetime.strptime(match[1], "%B %d, %Y").date().isoformat() if match else None
    )


def evidence_instant(value):
    try:
        dt = datetime.fromisoformat(value)
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except (TypeError, ValueError):
        return None


def date_cutoff(day):
    """An exclusive New York day boundary for date-only score runs."""
    return datetime.combine(day, time.min, NEW_YORK)


def _after_publication_day(day):
    return date_cutoff(date.fromisoformat(day) + timedelta(days=1)).astimezone(
        timezone.utc
    )


def publication_evidence(vintage, archive_day, issue_day, retrieval, revised=False):
    audit = audited_editions().get(vintage, {})
    audited_day = audit.get("published_date")
    source = audit.get("source")
    if source and audited_day:
        published = audited_day
    elif issue_day:
        published, source = issue_day, ARCHIVE
    elif audited_day and archive_day == audit["archive_listed_date"]:
        published, source = audited_day, ARCHIVE
    else:
        published, source = None, None
    corrected = audit.get("workbook_correction_date") or None
    receipt = evidence_instant(retrieval)
    captured_before_correction = (
        not revised
        and corrected
        and receipt
        and receipt < date_cutoff(date.fromisoformat(corrected))
    )
    applicable_correction = None if captured_before_correction else corrected
    if revised or audit.get("workbook_timing_unverified") or not published:
        available = receipt
        basis = "workbook_retrieval"
        if available and published:
            available = max(available, _after_publication_day(published))
        if available and applicable_correction:
            available = max(available, _after_publication_day(applicable_correction))
    else:
        available = _after_publication_day(applicable_correction or published)
        basis = (
            "eia_workbook_correction_date"
            if applicable_correction
            else "eia_publication_date"
        )
    return dict(
        archive_listed_date=archive_day,
        scheduled_date=audit.get("scheduled_date") or None,
        published_date=published,
        published_at=None,
        publication_source=source,
        workbook_correction_date=corrected,
        workbook_correction_source=audit.get("workbook_correction_source") or None,
        retrieved_at_utc=retrieval,
        edition_role=(
            "corrected"
            if revised or applicable_correction
            else "original"
            if published and not audit.get("workbook_timing_unverified")
            else "unverified"
        ),
        available_at=available.isoformat() if available else None,
        availability_basis=basis if available else None,
    )


def available_at(entry):
    """Old prepared files and records with absent/invalid evidence fail closed."""
    return evidence_instant((entry.get("publication") or {}).get("available_at"))


def eligible(entry, cutoff):
    instant = available_at(entry)
    return instant is not None and instant <= cutoff


def known_by_day(entry, day):
    """Date-only fundamentals use evidence available by the start of the score day."""
    # A date-precision release becomes usable on the next New York calendar day.
    return eligible(entry, min(date_cutoff(day), datetime.now(timezone.utc)))


def edition_entries(index):
    """Expand source editions, with support for pre-edition prepared indexes."""
    return index.get("editions", index.get("vintages", []))


def unresolved_edition_conflicts(conflicts, cutoff):
    """Return conflicts open at cutoff, including intervals resolved since then."""
    errors = {}
    for conflict in conflicts:
        start = evidence_instant(conflict.get("edition_conflict_at"))
        end = evidence_instant(conflict.get("resolved_at"))
        if start is not None and start <= cutoff and (end is None or cutoff < end):
            errors[conflict["vintage"]] = conflict["error"]
    return errors


def active_edition_problem(items, ambiguous, conflicts):
    """Report a conflict on the newest eligible issue before any fallback."""
    latest = max({item["vintage"] for item in items} | ambiguous, default=None)
    if latest in ambiguous:
        return f"STEO {latest} has ambiguous editions at the same availability boundary"
    return conflicts.get(latest)


def _source_identity(entry):
    return entry.get("source_sha256") or entry.get("sha256")


def _same_workbook(a, b):
    identity = _source_identity(a)
    return a == b or (identity is not None and identity == _source_identity(b))


def _order_boundary(entries, boundary):
    """Use publisher receipts at or before the shared eligibility boundary."""
    receipts = {}
    for entry in entries:
        receipt = evidence_instant(entry["publication"].get("retrieved_at_utc"))
        receipt = receipt if receipt is not None and receipt <= boundary else None
        previous = receipts.get(receipt)
        if previous is not None and (
            not _same_workbook(previous, entry)
            or previous.get("sha256") != entry.get("sha256")
        ):
            return []
        receipts[receipt] = entry
    if None in receipts:
        unknown = receipts[None]
        if any(not _same_workbook(unknown, entry) for entry in receipts.values()):
            return []
        if len(receipts) == 1:
            return [unknown]
        del receipts[None]
    return [receipts[receipt] for receipt in sorted(receipts)]


def edition_boundaries(entries):
    """Yield issue and availability boundaries with their receipt-ordered editions.

    An empty ordered list marks conflicting workbooks without evidence of order.
    """
    dated = [
        (entry["vintage"], instant, entry)
        for entry in entries
        if (instant := available_at(entry)) is not None
    ]
    key = lambda row: row[:2]
    for (vintage, instant), group in groupby(sorted(dated, key=key), key=key):
        rows = [entry for _, _, entry in group]
        yield vintage, instant, rows, _order_boundary(rows, instant)


def eligible_editions(entries, cutoff):
    """Eligible entries sorted by issue and availability, retaining all ties."""
    return sorted(
        (entry for entry in entries if eligible(entry, cutoff)),
        key=lambda entry: (entry["vintage"], available_at(entry)),
    )


def steo_edition_history(entries, cutoff, *, ambiguous=None):
    """Read edition history in issue order, clearing it at unresolved boundaries."""
    history = {}
    for vintage, _, _, ordered in edition_boundaries(
        entry for entry in entries if eligible(entry, cutoff)
    ):
        if not ordered:
            history.pop(vintage, None)
            if ambiguous is not None:
                ambiguous.add(vintage)
            continue
        if ambiguous is not None:
            ambiguous.discard(vintage)
        history.setdefault(vintage, []).extend(ordered)
    return [entry for vintage in sorted(history) for entry in history[vintage]]


def select_editions(entries, cutoff, *, first=False, ambiguous=None):
    """Select the latest eligible workbook, or the first for release-day scores."""
    selected = {}
    # Legacy indexes with multiple digests did not identify the first workbook.
    eligible_entries = (
        entry
        for entry in entries
        if eligible(entry, cutoff)
        and (
            not first
            or entry["publication"].get("edition_role")
            or entry.get("source_revision_count", 1) == 1
        )
    )
    for vintage, _, _, ordered in edition_boundaries(eligible_entries):
        if first and vintage in selected:
            continue
        selected[vintage] = (ordered[0] if first else ordered[-1]) if ordered else None
    if ambiguous is not None:
        ambiguous.update(
            vintage for vintage, entry in selected.items() if entry is None
        )
    return [entry for entry in selected.values() if entry is not None]


def verified_editions(entries, cutoff, conflicts=(), *, history=False):
    """Exclude unresolved issues and flag an active conflict before fallback."""
    ambiguous = set()
    select = steo_edition_history if history else select_editions
    rows = select(entries, cutoff, ambiguous=ambiguous)
    errors = unresolved_edition_conflicts(conflicts, cutoff)
    problem = active_edition_problem(rows, ambiguous, errors)
    return [row for row in rows if row["vintage"] not in errors], problem
