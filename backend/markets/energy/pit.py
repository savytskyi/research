"""Strict point-in-time access; never consult the current observations table.

ALFRED supplies dates, not release instants or necessarily original publisher
dates. A date becomes usable at 12:00 UTC the following day (after that date in
every civil timezone). Revision boundary uncertainty is excluded conservatively.
First-seen catalog history requires explicit opt-in and is labelled accordingly.
"""

from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path
from .models import digest
from .vintage_store import (
    _insert_vintages,
    date_bound as date_bound,
    timestamp as timestamp,
)


class HistoricalAvailabilityError(ValueError):
    pass


def alfred_definition_versions(payload, code):
    """Validate the provider's full real-time series definitions."""
    rows = payload.get("seriess")
    if not isinstance(rows, list) or not rows:
        raise ValueError(f"ALFRED series metadata unavailable for {code}")
    definitions = []
    for row in rows:
        start, end = (
            date.fromisoformat(row[key]).isoformat()
            for key in ("realtime_start", "realtime_end")
        )
        if (
            row.get("id") != code
            or start > end
            or not all(
                isinstance(row.get(key), str) and row[key]
                for key in ("units", "frequency", "seasonal_adjustment_short")
            )
        ):
            raise ValueError(f"Invalid ALFRED series metadata for {code}")
        definitions.append((start, end, row))
    definitions.sort(key=lambda version: version[0])
    if any(left[1] >= right[0] for left, right in zip(definitions, definitions[1:])):
        raise ValueError(f"Overlapping ALFRED series metadata for {code}")
    return definitions


def alfred_metadata_receipt(detail):
    if not detail.startswith("{"):
        return None  # Checkpoints written before historical metadata was captured.
    return json.loads(detail).get("series_metadata_receipt")


def _vintage_definitions(root, receipt_path, code):
    base = Path("data/raw/fred/snapshots")
    dataset = f"alfred_metadata_{code}"
    receipt_path = Path(receipt_path)
    # Production's data directory can be a symlink to its storage volume.
    archive = (root / "data").resolve() / "raw/fred/snapshots"
    receipt_file = (root / receipt_path).resolve()
    if (
        receipt_path.parent != base / dataset
        or receipt_file.parent != archive / dataset
        or receipt_file.suffix != ".json"
    ):
        raise HistoricalAvailabilityError("Unsafe ALFRED metadata receipt path")
    receipt = json.loads(receipt_file.read_text())
    path = (root / receipt["raw_path"]).resolve()
    if (
        receipt.get("dataset") != dataset
        or receipt.get("source") != "fred"
        or path.parent != archive
        or path.name != receipt_file.stem + ".bin"
        or receipt_file.stem != receipt["raw_sha256"]
    ):
        raise HistoricalAvailabilityError(
            "ALFRED metadata receipt belongs to a different source"
        )
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != receipt["raw_sha256"]:
        raise HistoricalAvailabilityError("ALFRED series metadata checksum mismatch")
    return alfred_definition_versions(json.loads(raw), code), receipt["raw_sha256"]


def import_alfred(store, sid, payload, receipt):
    """Only full real-time intervals; clipped current FRED results are unsafe."""
    if (
        payload.get("realtime_start") != "1776-07-04"
        or payload.get("realtime_end") != "9999-12-31"
        or payload.get("output_type") != 1
        or payload.get("units") != "lin"
    ):
        raise ValueError("ALFRED requires untransformed, full real-time intervals")
    series = store.db.execute(
        "SELECT * FROM series WHERE id=? AND source=?", (sid, "FRED")
    ).fetchone()
    if not series:
        raise ValueError("Unknown FRED catalog series")
    if receipt.get("dataset") != "alfred_" + series["source_series_id"]:
        raise ValueError("ALFRED receipt belongs to a different series")
    rows = payload.get("observations")
    if not isinstance(rows, list) or len(rows) != int(payload.get("count", -1)):
        raise ValueError("Incomplete ALFRED pagination")
    raw = (store.root / receipt["raw_path"]).read_bytes()
    if (
        hashlib.sha256(raw).hexdigest() != receipt["raw_sha256"]
        or json.loads(raw) != payload
    ):
        raise ValueError("ALFRED raw evidence mismatch")
    # Validate and build every row first, holding no database lock (a full ALFRED history is tens of thousands of
    # intervals: INDPRO 40,668 rows). The former loop ran one INSERT OR IGNORE per row inside ONE write transaction:
    # 417 s holding fundamentals' write lock on 2026-12-07 (~10 ms per statement), which stalled every fundamentals
    # reader and writer, the scheduler tick included.
    staged, seen = [], {}
    for row in rows:
        p, start, end = (
            date.fromisoformat(row[k]).isoformat()
            for k in ("date", "realtime_start", "realtime_end")
        )
        if start > end:
            raise ValueError("Reversed ALFRED vintage interval")
        value = None if row["value"] == "." else float(row["value"])
        if value is not None and not math.isfinite(value):
            raise ValueError("Nonfinite ALFRED value")
        key = (p, start)
        if key in seen and seen[key] != (row["value"], end):
            raise ValueError("Conflicting ALFRED vintage intervals")
        seen[key] = (row["value"], end)
        semantic = [sid, p, row["value"], start, end, series["unit"]]
        staged.append(
            (
                sid,
                p,
                value,
                row["value"],
                series["unit"],
                start,
                end,
                "verified_vintage_date",
                "ALFRED/" + series["source_series_id"],
                receipt["first_seen_at"],
                receipt["raw_path"],
                receipt["raw_sha256"],
                digest(semantic),
                None,
            )
        )
    return _insert_vintages(store.db, staged)


def as_of(
    store, series_id, periods, at, *, allow_first_seen=False, allow_legacy_alfred=False
):
    with store.read():  # one read connection and snapshot for every period
        return _as_of(
            store,
            series_id,
            periods,
            at,
            allow_first_seen=allow_first_seen,
            allow_legacy_alfred=allow_legacy_alfred,
        )


def _as_of(store, series_id, periods, at, *, allow_first_seen, allow_legacy_alfred):
    # fmt: off
    """Return every requested period or raise; missing numeric values stay None.

Date-only vintage boundary gaps, absent periods and unverified historical
availability are errors, not empty results or a fallback to today's history.
"""
    # fmt: on
    cutoff = timestamp(at)
    result = []
    from backend.markets.macro_market import publisher_vintages, vintages

    series = store.db.execute(
        "SELECT source,source_series_id FROM series WHERE id=?", [series_id]
    ).fetchone()
    published = {}
    if series_id.startswith("macro:") or (
        series and series["source"] in publisher_vintages.CATALOG_SOURCES
    ):
        code = (
            series_id.removeprefix("macro:")
            if series_id.startswith("macro:")
            else series["source_series_id"]
        )
        published = vintages.as_of(
            publisher_vintages.records(store.db, code, end=cutoff), cutoff
        )
    check = None
    if allow_legacy_alfred:
        check = store.db.execute(
            "SELECT * FROM vintage_checks WHERE series_id=?", (series_id,)
        ).fetchone()
    metadata_receipt = alfred_metadata_receipt(check["detail"]) if check else None
    definitions = None
    for period in periods:
        if period in published:
            row = published[period]
            result.append(
                dict(
                    row,
                    unit_verified=True,
                    source_version=row["raw_sha256"],
                    first_seen_at=row["retrieved_at"],
                )
            )
            continue
        old_vintages = (
            store.db.execute(
                "SELECT * FROM historical_vintages WHERE series_id=? AND period=? AND availability_quality='verified_vintage_date' ORDER BY id",
                (series_id, period),
            ).fetchall()
            if check
            else []
        )
        latest = {r["availability_date"]: dict(r) for r in old_vintages}
        eligible = []
        for row in latest.values():
            start = date_bound(row["availability_date"], latest=True)
            end_date = row["valid_through_date"]
            end = (
                date_bound(
                    (date.fromisoformat(end_date) + timedelta(days=1)).isoformat(),
                    latest=False,
                )
                if end_date != "9999-12-31"
                else None
            )
            if (
                start <= cutoff
                and (end is None or cutoff < end)
                and check
                and cutoff <= timestamp(check["checked_at"])
            ):
                eligible.append(
                    dict(
                        row,
                        available_at=start.isoformat(),
                        time_precision="date",
                        source_version=row["raw_sha256"],
                        first_seen_at=row["retrieved_at"],
                    )
                )
        if eligible:
            chosen = max(eligible, key=lambda r: r["availability_date"])
            if metadata_receipt and definitions is None:
                code = chosen["source_dataset"].removeprefix("ALFRED/")
                definitions, definition_sha = _vintage_definitions(
                    store.root, metadata_receipt, code
                )
            if definitions is None:
                chosen["unit_verified"] = False
            else:
                release_date = chosen["availability_date"]
                definition = next(
                    (
                        row
                        for start, end, row in definitions
                        if start <= release_date <= end
                    ),
                    None,
                )
                chosen.update(
                    unit=definition["units"] if definition else None,
                    unit_verified=definition is not None,
                    frequency=definition["frequency"] if definition else None,
                    seasonal_adjustment=definition["seasonal_adjustment_short"]
                    if definition
                    else None,
                    series_metadata_sha256=definition_sha,
                )
            result.append(chosen)
            continue
        if allow_first_seen:
            # Resolve the local bound for the requested period, including withdrawals.
            definition = store.db.execute(
                "SELECT unit,source_series_id FROM series WHERE id=?", (series_id,)
            ).fetchone()
            rows = (
                store.db.execute(
                    """SELECT * FROM observation_revision_availability WHERE series_id=? AND period=?
                       AND CAST(available_at AS TIMESTAMPTZ) <= ? ORDER BY id""",
                    (series_id, period, cutoff),
                ).fetchall()
                if definition
                else []
            )
            known = [
                dict(
                    r,
                    unit=definition["unit"],
                    source_series_id=definition["source_series_id"],
                )
                for r in rows
            ]
            if known and not known[-1]["is_deleted"]:
                result.append(
                    dict(
                        known[-1],
                        availability_quality="first_seen_only"
                        if known[-1]["input_validated_at"]
                        else "successful_run_bound",
                        available_at=known[-1]["available_at"],
                        publication_date=None,
                        revision_date=None,
                        time_precision="timestamp",
                        source_dataset=known[-1]["source_series_id"],
                        first_seen_at=known[-1]["input_validated_at"],
                        source_version=known[-1]["raw_sha256"],
                    )
                )
                continue
        raise HistoricalAvailabilityError(
            f"{series_id}/{period}: no reliable vintage at {at}; historical backtest unavailable"
        )
    return result


def availability_report(store):
    with store.read():  # one read connection and snapshot
        return _availability_report(store)


def _availability_report(store):
    rows = store.db.execute("""SELECT s.source,s.source_series_id,s.id,
        arg_min(r.input_validated_at, CAST(r.input_validated_at AS TIMESTAMPTZ)) first_seen_at,
        arg_min(r.available_at, CAST(r.available_at AS TIMESTAMPTZ)) earliest_availability_bound,
        MIN(r.period) observation_start,MAX(r.period) observation_end
        FROM series s JOIN observation_revision_availability r ON r.series_id=s.id
        WHERE s.source IN ('EIA','FRED','JODI') GROUP BY s.source,s.source_series_id,s.id ORDER BY s.id""").fetchall()
    result = []
    for row in rows:
        vintage = store.db.execute(
            """SELECT MIN(availability_date),MAX(availability_date),COUNT(*),
            MIN(CASE WHEN value IS NOT NULL THEN period END), MAX(CASE WHEN value IS NOT NULL THEN period END)
            FROM historical_vintages WHERE series_id=?""",
            (row["id"],),
        ).fetchone()
        check = store.db.execute(
            "SELECT checked_at FROM vintage_checks WHERE series_id=?", (row["id"],)
        ).fetchone()
        result.append(
            dict(
                row,
                verified_vintage_start=vintage[0],
                verified_vintage_end=vintage[1],
                vintage_records=vintage[2],
                historical_backtesting_enabled=False,
                first_verified_observation=vintage[3],
                latest_verified_observation=vintage[4],
                last_successful_upstream_fetch=check[0] if check else None,
                policy="Query each period with energy.pit.as_of; no blanket coverage guarantee",
                publication_date=None,
                revision_date=None,
            )
        )
    return result
