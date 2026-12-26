"""Append-only publisher editions in the shared historical vintage store."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
import json
import math
from pathlib import Path

from backend.common.snapshots import capture
from backend.markets.energy.db import Database
from backend.markets.energy.models import digest
from backend.markets.energy.vintage_store import (
    VINTAGE_BATCH_ROWS,
    _insert_vintages,
    date_bound,
    timestamp,
)

QUALITY = "publisher_edition"
CATALOG_SOURCES = {
    "FRED",
    "Federal Reserve Board",
    "U.S. Treasury",
    "U.S. Bureau of Labor Statistics",
    "U.S. Bureau of Economic Analysis",
    "U.S. Census Bureau",
    "U.S. Department of Labor",
}
EXTRA_COLUMNS = (
    "edition",
    "available_at",
    "time_precision",
    "methodology",
    "first_release",
    "receipt_path",
    "publication_receipt_path",
    "edition_hash",
)
DAY = timedelta(days=1)


@dataclass(frozen=True)
class Reading:
    code: str
    period: str
    value: str
    unit: str
    methodology: str
    first_release: bool = False


@dataclass(frozen=True)
class Edition:
    label: str
    day: date
    readings: tuple[Reading, ...]
    precision: str = "date"
    released_at: str | None = None

    @property
    def available_at(self):
        if self.precision == "timestamp":
            return timestamp(self.released_at)
        # For a month/quarter, day is the last day of the vintage window.
        return date_bound(self.day.isoformat(), latest=True)


def series_id(code):
    # A stable research identity independent of current-data collection.
    return "macro:" + code


def retain(root, dataset, url, content, editions, *, publication_receipt=None):
    """Call only with editions parsed from an approved dataset's exact bytes."""
    root = Path(root)
    if not editions:
        return 0
    now = datetime.now(timezone.utc)
    rows = []
    for edition in editions:
        available = edition.available_at
        if edition.day > now.date() or (
            edition.precision == "timestamp" and available > now
        ):
            raise ValueError(f"Future publisher edition: {edition.label}")
        if len({(r.code, r.period) for r in edition.readings}) != len(edition.readings):
            raise ValueError(f"Duplicate observation in {edition.label}")
        by_code = defaultdict(list)
        for reading in edition.readings:
            by_code[reading.code].append(
                (
                    reading.period,
                    reading.value,
                    reading.unit,
                    reading.methodology,
                    reading.first_release,
                )
            )
        fingerprints = {
            code: digest(sorted(values)) for code, values in by_code.items()
        }
        for reading in edition.readings:
            value = float(reading.value.replace(",", ""))
            if (
                not math.isfinite(value)
                or date.fromisoformat(reading.period) >= edition.day
            ):
                raise ValueError(
                    f"Invalid observation in {edition.label}: {reading.period}"
                )
            rows.append((edition, fingerprints[reading.code], reading, value))
    receipt_path = capture(root, "macro_vintages", dataset, content, url)
    receipt = json.loads((root / receipt_path).read_text())
    sha = receipt["raw_sha256"]
    batches, staged = [], []
    previous = None
    for edition, fingerprint, reading, value in rows:
        if (
            edition is not previous
            and len(staged) + len(edition.readings) > VINTAGE_BATCH_ROWS
        ):
            if staged:
                batches.append(staged)
            staged = []
        previous = edition
        day = edition.day.isoformat()
        source = f"{dataset}/{reading.code}"
        # The next independently captured edition supplies its own evidence.
        # The storage interval records the edition's date, never perpetual validity.
        staged.append(
            (
                series_id(reading.code),
                reading.period,
                value,
                reading.value,
                reading.unit,
                day,
                day,
                QUALITY,
                source,
                receipt["first_seen_at"],
                receipt["raw_path"],
                sha,
                digest(
                    [
                        source,
                        edition.label,
                        day,
                        reading.period,
                        reading.value,
                        reading.unit,
                        reading.methodology,
                        edition.precision,
                        edition.released_at,
                        reading.first_release,
                        fingerprint,
                    ]
                ),
                day if edition.precision in ("date", "timestamp") else None,
                edition.label,
                edition.available_at.isoformat(),
                edition.precision,
                reading.methodology,
                reading.first_release,
                receipt_path,
                publication_receipt,
                fingerprint,
            )
        )
    batches.append(staged)
    db = Database(root)
    return sum(
        _insert_vintages(db, batch, batch_rows=len(batch), extra_columns=EXTRA_COLUMNS)
        for batch in batches
    )


def receipt(root, row):
    imported = json.loads((Path(root) / row["receipt_path"]).read_text())
    if (
        imported["raw_sha256"] != row["raw_sha256"]
        or imported["raw_path"] != row["raw_path"]
    ):
        raise ValueError("Publisher edition receipt mismatch")
    return imported


def records(db, code, *, end=None, max_id=None, dated_releases=False):
    if not db.exists():
        return []
    clauses = ["series_id=?", "availability_quality=?"]
    params = [series_id(code), QUALITY]
    if dated_releases:
        clauses.append("publication_date IS NOT NULL")
    if end:
        clauses.append("available_at BETWEEN ? AND ?")
        params.extend([(end - timedelta(days=95)).isoformat(), end.isoformat()])
    if max_id is not None:
        clauses.append("id<=?")
        params.append(max_id)
    condition = " AND ".join(clauses)
    return [
        dict(row)
        for row in db.execute(
            f"""SELECT * FROM historical_vintages
            WHERE {condition}
            ORDER BY available_at, source_dataset, edition, period, id""",
            params,
        ).fetchall()
    ]


def editions(rows):
    """Suppress conflicting versions of the same edition rather than backdating corrections."""
    grouped = defaultdict(dict)
    fingerprints = defaultdict(set)
    for row in rows:
        key = (row["available_at"], row["source_dataset"], row["edition"])
        fingerprints[key].add(row["edition_hash"])
        grouped[key][row["period"]] = row
    for key, values in sorted(grouped.items()):
        yield key, values if len(fingerprints[key]) == 1 else {}


def edition_boundaries(rows):
    # Retention writes UTC timestamps in a single ISO format.
    for available, group in groupby(editions(rows), key=lambda entry: entry[0][0]):
        yield timestamp(available), [values for _, values in group]


def agreeing_edition(candidates):
    """Return one intact edition when all candidates agree on readings and availability."""
    first = candidates[0]
    if len(candidates) == 1:
        return first
    fields = (
        "value",
        "unit",
        "methodology",
        "availability_date",
        "time_precision",
        "first_release",
        "publication_date",
    )

    def signature(edition):
        return {
            period: tuple(row.get(field) for field in fields)
            for period, row in edition.items()
        }

    expected = signature(first)
    if not expected or any(signature(other) != expected for other in candidates[1:]):
        return {}

    def evidence(edition):
        row = edition[min(edition)]
        return (
            row["source_dataset"],
            row.get("raw_sha256", ""),
            row.get("receipt_path", ""),
        )

    # The financial result is already fixed. Keep an original evidence record.
    return min(candidates, key=evidence)


def at(rows, cutoff):
    """Use a single evidenced edition at the latest eligible boundary."""
    latest = []
    for available, candidates in edition_boundaries(rows):
        if available > cutoff:
            break
        latest = candidates
    return agreeing_edition(latest) if latest else {}


def cutoff(day):
    return datetime.combine(date.fromisoformat(day), time.max, timezone.utc)


def watermark(root, *, dated_codes=()):
    """Highest committed publisher vintage id, optionally limited to dated releases."""
    db = Database(root)
    if not db.exists():
        return 0
    sql = "SELECT coalesce(max(id), 0) FROM historical_vintages WHERE availability_quality=?"
    params = [QUALITY]
    if dated_codes:
        sql += " AND publication_date IS NOT NULL AND series_id=ANY(?)"
        params.append([series_id(code) for code in dated_codes])
    return db.execute(sql, params).fetchone()[0]


def coverage(root):
    db = Database(root)
    if not db.exists():
        return []
    return [
        dict(row)
        for row in db.execute(
            """SELECT source_dataset, time_precision, count(*) AS records,
            count(DISTINCT edition) AS editions, min(period) AS first_period,
            max(period) AS last_period, min(available_at) AS first_available,
            max(available_at) AS last_available, max(retrieved_at) AS last_retrieved
            FROM historical_vintages WHERE availability_quality=?
            GROUP BY ALL ORDER BY source_dataset, time_precision""",
            [QUALITY],
        ).fetchall()
    ]
