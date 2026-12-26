"""Which data revision the operator last viewed on each chart (the change dots' read state).

    python -m backend.orchestration.chart_reads state '{}'
    python -m backend.orchestration.chart_reads ack '{"reads": [...], "pages": [...]}'

Prints {"ok": true, "data": ...} or {"ok": false, "status": <http status>, "error": "..."}, like recovery.api.
Called only by the dashboard server (frontend/server/charts/chartReads.ts), which lets a browser acknowledge reads and
nothing else (docs/collectors.md, "Read tracking").

Stored in the operational-state database system.sqlite (storage.for_root(root).read/write('system'); formerly
data/recovery/recovery.sqlite3), in three tables of its own:
  chart_reads          chart key -> the source revisions last viewed on it ({"eia_weekly": 7, ...})
  chart_pages          page -> the charts last seen mounted on it, so a section's dot can tell which charts it waits for
  chart_read_baseline  source revisions when read tracking started: every chart counts as read up to them, so
                       deploying it does not light every chart with data older than the feature

A chart is unread while any of its sources has a revision above the one stored for it (or above the baseline when
the chart was never viewed). An acknowledgement never lowers a stored revision and is clamped to the source's
current revision in reports/source_status.json, so a stale page cannot mark a newer revision read.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

import backend.storage as storage
from backend.common.paths import ROOT

DB_PATH = "data/recovery/recovery.sqlite3"  # former location; a path given to connect() selects its root
REPORT = "reports/source_status.json"
MAX_READS = 200
MAX_PAGES = 20
MAX_CHARTS_PER_PAGE = 200
PAGE_RETENTION_DAYS = 60
KEY = re.compile(r"^[\x20-\x7e]{1,300}$")
PAGE = re.compile(r"^/[\x21-\x7e]{0,199}$")
SOURCE = re.compile(r"^\w{1,64}$")

SYSTEM = "system"  # schema: storage/schema/system/chart_reads/0001_chart_reads.sql


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def current_revisions(root):
    """Source id -> data-change revision from the latest status report; None when there is no report, or when the
    report predates revisions (written by a scheduler still running older code): a baseline taken from it would be
    all zeros and light every chart once the first report with revisions appears."""
    path = Path(root) / REPORT
    if not path.exists():
        return None
    report = json.loads(path.read_text(encoding="utf-8"))
    items = [
        item
        for item in report.get("sources") or []
        if "revision" in (item.get("freshness") or {})
    ]
    if not items:
        return None
    return {item["id"]: int(item["freshness"]["revision"] or 0) for item in items}


def connect(root, path=None):
    """The Storage holding the read state (system.sqlite of ``root``). ``path``, a former recovery.sqlite3 location,
    selects its root (``recovery.store.legacy_root``). Holds no connection: each call below opens a short one."""
    if path:
        from backend.recovery.store import legacy_root

        root = legacy_root(path)
    return storage.for_root(root)


def ensure_baseline(db, revisions, now=None):
    """Records the starting revisions the first time a status report with revisions is available, and the revision
    of a source added to the registry later when it first appears (its charts would otherwise all start unread)."""
    if revisions is None:
        return
    with db.read(SYSTEM) as con:
        known = {
            row["source"]
            for row in con.execute("SELECT source FROM chart_read_baseline").fetchall()
        }
    missing = sorted(set(revisions) - known)
    if not missing:
        return
    at = now or utc_now()
    with db.write(SYSTEM) as con:
        con.executemany(
            "INSERT OR IGNORE INTO chart_read_baseline(source, revision, at) VALUES (?,?,?)",
            [(source, revisions[source], at) for source in missing],
        )


def state(db, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(days=PAGE_RETENTION_DAYS)).isoformat(timespec="seconds")
    with db.read(SYSTEM) as con:
        baseline = {
            row["source"]: row["revision"]
            for row in con.execute(
                "SELECT source, revision FROM chart_read_baseline"
            ).fetchall()
        }
        charts = {
            row["chart_key"]: {
                "page": row["page"],
                "seen": json.loads(row["seen"]),
                "read_at": row["read_at"],
            }
            for row in con.execute("SELECT * FROM chart_reads").fetchall()
        }
        pages = {}
        for row in con.execute(
            "SELECT * FROM chart_pages WHERE updated_at >= ? ORDER BY page, chart_key",
            (cutoff,),
        ).fetchall():
            pages.setdefault(row["page"], []).append(
                {"key": row["chart_key"], "sources": json.loads(row["sources"])}
            )
    return {"baseline": baseline, "charts": charts, "pages": pages}


def _text(value, pattern, field):
    if not isinstance(value, str) or not pattern.match(value):
        raise ApiError(400, f"Invalid {field}")
    return value


def _validate(params):
    reads, pages = params.get("reads") or [], params.get("pages") or []
    if (
        not isinstance(reads, list)
        or not isinstance(pages, list)
        or len(reads) > MAX_READS
        or len(pages) > MAX_PAGES
    ):
        raise ApiError(
            400,
            f'Body must be {{"reads": [...], "pages": [...]}} with at most {MAX_READS} reads and {MAX_PAGES} pages',
        )
    clean_reads = []
    for item in reads:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("seen"), dict)
            or not item["seen"]
            or len(item["seen"]) > 64
        ):
            raise ApiError(400, "Each read needs key, page and seen {source: revision}")
        seen = {}
        for source, revision in item["seen"].items():
            if (
                not SOURCE.match(source)
                or not isinstance(revision, int)
                or isinstance(revision, bool)
                or revision < 0
            ):
                raise ApiError(400, f"Invalid revision for {source!r}")
            seen[source] = revision
        clean_reads.append(
            {
                "key": _text(item.get("key"), KEY, "chart key"),
                "page": _text(item.get("page"), PAGE, "page"),
                "seen": seen,
            }
        )
    clean_pages = []
    for item in pages:
        charts = item.get("charts") if isinstance(item, dict) else None
        if not isinstance(charts, list) or len(charts) > MAX_CHARTS_PER_PAGE:
            raise ApiError(400, "Each page needs page and charts [{key, sources}]")
        rows = []
        for chart in charts:
            sources = chart.get("sources") if isinstance(chart, dict) else None
            if (
                not isinstance(sources, list)
                or len(sources) > 64
                or not all(isinstance(s, str) and SOURCE.match(s) for s in sources)
            ):
                raise ApiError(400, "Invalid chart sources")
            rows.append(
                {
                    "key": _text(chart.get("key"), KEY, "chart key"),
                    "sources": sorted(set(sources)),
                }
            )
        clean_pages.append(
            {"page": _text(item.get("page"), PAGE, "page"), "charts": rows}
        )
    return clean_reads, clean_pages


def ack(db, params, revisions, now=None):
    """Merges acknowledged revisions (never lowering one, never above the current revision) and the pages' charts."""
    reads, pages = _validate(params)
    at = now or utc_now()
    current = revisions or {}
    with db.write(SYSTEM) as con:
        for item in reads:
            found = con.execute(
                "SELECT seen FROM chart_reads WHERE chart_key=?", (item["key"],)
            ).fetchall()
            row = found[0] if found else None
            seen = json.loads(row["seen"]) if row else {}
            changed = False
            for source, revision in item["seen"].items():
                revision = min(revision, current.get(source, 0))
                if revision > seen.get(source, 0):
                    seen[source], changed = revision, True
            if changed or not row:
                con.execute(
                    "INSERT INTO chart_reads(chart_key, page, seen, read_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(chart_key) DO UPDATE SET page=excluded.page, seen=excluded.seen, read_at=excluded.read_at",
                    (item["key"], item["page"], json.dumps(seen, sort_keys=True), at),
                )
        for page in pages:
            for chart in page["charts"]:
                con.execute(
                    "INSERT INTO chart_pages(page, chart_key, sources, updated_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(page, chart_key) DO UPDATE SET sources=excluded.sources, updated_at=excluded.updated_at",
                    (page["page"], chart["key"], json.dumps(chart["sources"]), at),
                )


def handle(root, action, params, path=None):
    if action not in ("state", "ack"):
        raise ApiError(404, f"Unknown action: {action}")
    db = connect(root, path)
    revisions = current_revisions(root)
    ensure_baseline(db, revisions)
    if action == "ack":
        ack(db, params, revisions)
    return state(db)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv:
            raise ApiError(
                400,
                "Usage: python -m backend.orchestration.chart_reads <state|ack> [json]",
            )
        params = json.loads(argv[1]) if len(argv) > 1 else {}
        if not isinstance(params, dict):
            raise ApiError(400, "Parameters must be a JSON object")
        print(json.dumps({"ok": True, "data": handle(ROOT, argv[0], params)}))
    except ApiError as error:
        print(json.dumps({"ok": False, "status": error.status, "error": str(error)}))
    except json.JSONDecodeError:
        print(json.dumps({"ok": False, "status": 400, "error": "Invalid JSON"}))


if __name__ == "__main__":
    main()
