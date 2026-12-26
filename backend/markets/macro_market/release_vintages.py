"""Populate the calendar and event studies with original publisher readings."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from backend.markets.energy.db import Database
from backend.markets.macro_market import calendar_sources as sources
from backend.markets.macro_market import publisher_vintages as archive
from backend.markets.macro_market.publisher_editions import REPORT_CODES

PUBLISHER_NAMES = {
    "BLS": "BLS",
    "BEA": "BEA",
    "Board": "Federal Reserve Board",
    "Census": "Census Bureau",
    "DOL": "U.S. Department of Labor",
}


def enrich(root, rows, *, now=None, max_id=None):
    now = now or datetime.now(timezone.utc)
    db = Database(root)
    existing = {(row["event"], row["date"]): row for row in rows}
    for event, code in REPORT_CODES.items():
        by_day = defaultdict(list)
        by_period = defaultdict(list)
        records = archive.records(db, code, dated_releases=True, max_id=max_id)
        for (_, dataset, _), edition in archive.editions(records):
            publisher = PUBLISHER_NAMES.get(dataset.split("-")[0])
            if not publisher:
                continue
            for reading in edition.values():
                stamp = datetime.fromisoformat(reading["available_at"])
                if stamp > now:
                    continue
                by_period[reading["period"]].append(reading)
                if reading["first_release"]:
                    by_day[reading["publication_date"]].append((reading, publisher))

        for day, candidates in by_day.items():
            if len(candidates) != 1:
                continue
            actual, publisher = candidates[0]
            period = actual["period"]
            same_period = by_period[period]
            if any(
                other["first_release"]
                and other["available_at"] < actual["available_at"]
                for other in same_period
            ):
                continue
            revisions, last = [], actual["value"]
            for row in same_period:
                if (
                    row["available_at"] > actual["available_at"]
                    and row["value"] != last
                    and row["unit"] == actual["unit"]
                    and row["methodology"] == actual["methodology"]
                ):
                    revisions.append(
                        dict(
                            date=row["publication_date"],
                            value=row["value"],
                            unit=row["unit"],
                        )
                    )
                    last = row["value"]
            reference = date.fromisoformat(period)
            month_number = (
                reference.year * 12
                + reference.month
                - 1
                - (3 if event == "us-gdp" else 1)
            )
            prior_period = (
                str(reference - timedelta(days=7))
                if event == "us-claims"
                else str(date(month_number // 12, month_number % 12 + 1, 1))
            )
            previous = next(
                (
                    r["value"]
                    for r in reversed(by_period[prior_period])
                    if r["available_at"] < actual["available_at"]
                    and r["unit"] == actual["unit"]
                    and r["methodology"] == actual["methodology"]
                ),
                None,
            )
            receipt = archive.receipt(db.root, actual)
            url = receipt["source_url"]
            release = existing.get((event, day))
            if release is None:
                release = sources.row(
                    event, day, publisher, url, zone="America/New_York"
                )
                rows.append(release)
            release.update(
                actual=actual["value"],
                previous=previous,
                actual_basis="Publisher first release",
                actual_available_at=actual["available_at"],
                value_unit=actual["unit"],
                value_date=day,
                reference=period,
                revisions=revisions,
                source=publisher,
                source_url=url,
                release_url=url,
                tentative=False,
                publication_receipt=actual["receipt_path"],
                methodology=actual["methodology"],
                time_precision=actual["time_precision"],
            )
            if actual["time_precision"] == "timestamp":
                release.update(
                    released_at=actual["available_at"],
                    scheduled_at=actual["available_at"],
                )
            else:
                release["released_at"] = None
    rows.sort(key=lambda row: (row["date"], row["scheduled_at"] or "", row["event"]))
