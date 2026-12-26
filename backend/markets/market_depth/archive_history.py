"""Read canonical recorded Depth Archive events without importing the archive."""

from datetime import datetime
from pathlib import Path

from .api import _projection, _withheld_sql
from .archive_queries import event_db, records
from .coverage import SUPPLIED_ELSEWHERE, withheld_rows
from .depth_archive import DepthArchive
from .depth_import import host_config
from .history import SECOND
from .session_replay import COLUMNS
from .session_snapshot import book_at

EVENT_COLUMNS = (*COLUMNS, "type", "symbol", "exchange", "instrument_type")


def archive_at(root, cutoff_ns):
    archive = DepthArchive(host_config(root), state=Path(root) / "state")
    published = archive.publication.get("published_at")
    if type(cutoff_ns) is not int or not published:
        raise ValueError(
            "A research cutoff and a dated Depth Archive publication are required"
        )
    if datetime.fromisoformat(published).timestamp() > cutoff_ns / SECOND:
        raise LookupError(
            "Depth Archive publication was unavailable at the research cutoff"
        )
    return archive


def capture_listing(archive, source, alias):
    recording = archive.recordings.get(source)
    selection = archive.publication["sources"].get(source)
    if not recording or recording["status"] != "complete" or not selection:
        raise LookupError("No verified Depth Archive recording in this publication")
    listing = next(
        (
            row
            for row in (recording.get("coverage") or {}).get("instruments", ())
            if row["alias"] == alias
        ),
        None,
    )
    if not listing:
        raise LookupError("Alias was absent from the selected recording")
    return recording, selection, listing


def catalog(root, request):
    archive = archive_at(root, request.get("cutoff_ns"))
    alias = request.get("alias")
    return {
        "publication": archive.revision,
        "published_at": archive.publication["published_at"],
        "listings": [
            {"source": source, **listing}
            for source, recording in archive.recordings.items()
            if recording["status"] == "complete"
            and archive.publication["sources"].get(source, {}).get("spans")
            for listing in (recording.get("coverage") or {}).get("instruments", ())
            if alias is None or alias == listing["alias"]
        ],
    }


def event_page(root, request):
    source, alias = (request.get(key) for key in ("source", "alias"))
    start, stop, cutoff = (
        request.get(key) for key in ("start_ns", "stop_ns", "cutoff_ns")
    )
    after, limit = request.get("after_sequence", -1), request.get("limit", 5_000)
    if (
        not isinstance(source, str)
        or not isinstance(alias, str)
        or any(type(value) is not int for value in (start, stop, cutoff, after, limit))
        or not 0 <= start < stop <= cutoff
        or stop - start > 3600 * SECOND
        or after < -1
        or not 1 <= limit <= 10_000
    ):
        raise ValueError("Invalid Depth Archive event page")
    archive = archive_at(root, cutoff)
    recording, selection, listing = capture_listing(archive, source, alias)
    spans = selection.get("spans", [])
    withheld = [
        window
        for window in selection.get("withheld", [])
        if window["alias"] == alias
        and window["start_ns"] < stop
        and window["end_ns"] > start
    ]
    rows = []
    if (
        spans
        and start <= listing["max_timestamp_ns"]
        and stop > listing["min_timestamp_ns"]
    ):
        path = archive.raw_path(recording)
        span_filter = " OR ".join(
            f"(sequence >= {int(first)} AND sequence < {int(last)})"
            for first, last in spans
        )
        with event_db(threads=1) as db:
            rows = records(
                db,
                f"""SELECT {_projection(EVENT_COLUMNS, False)} FROM read_parquet(?)
                    WHERE alias = ? AND timestamp_ns >= ? AND timestamp_ns < ?
                      AND sequence > ? AND ({span_filter}) AND NOT {_withheld_sql(withheld)}
                    ORDER BY sequence LIMIT ?""",
                [str(path), alias, start, stop, after, limit + 1],
            )
    return {
        "publication": archive.revision,
        "published_at": archive.publication["published_at"],
        "source": source,
        "artifact_fingerprint": recording["output_sha256"],
        "listing": listing,
        "canonical_spans": spans,
        "withheld": withheld,
        "rows": rows[:limit],
        "next_sequence": rows[limit - 1]["sequence"] if len(rows) > limit else None,
    }


def snapshot(root, request):
    source, alias = (request.get(key) for key in ("source", "alias"))
    stamp, cutoff = (request.get(key) for key in ("at_ns", "cutoff_ns"))
    levels = request.get("levels", 20)
    if (
        not isinstance(source, str)
        or not isinstance(alias, str)
        or any(type(value) is not int for value in (stamp, cutoff, levels))
        or not 0 <= stamp <= cutoff
        or not 1 <= levels <= 100
    ):
        raise ValueError("Invalid Depth Archive book query")
    archive = archive_at(root, cutoff)
    recording, selection, listing = capture_listing(archive, source, alias)
    if not listing["min_timestamp_ns"] <= stamp <= listing["max_timestamp_ns"]:
        raise LookupError("The chosen recording does not cover that instant")
    withheld = [
        window for window in selection.get("withheld", []) if window["alias"] == alias
    ]
    if any(
        window["start_ns"] <= stamp < window["end_ns"]
        and window.get("reason") in SUPPLIED_ELSEWHERE
        for window in withheld
    ):
        raise LookupError("Another recording supplies the book at that instant")
    if selection.get("spans") != [[0, recording["rows"]]] or any(
        window["start_ns"] <= stamp and window.get("reason") not in SUPPLIED_ELSEWHERE
        for window in withheld
    ):
        raise LookupError("The requested book requires replay across publication cuts")
    with archive.catalog() as db:
        gaps = records(
            db,
            """SELECT * FROM coverage_gaps WHERE source = ? AND alias = ?
               ORDER BY start_ns, end_ns""",
            [source, alias],
        )
    result = book_at(
        archive.raw_path(recording),
        alias,
        stamp,
        levels,
        gaps + withheld_rows(withheld),
    )
    return {
        "publication": archive.revision,
        "published_at": archive.publication["published_at"],
        "source": source,
        "artifact_fingerprint": recording["output_sha256"],
        "listing": listing,
        **result,
    }
