"""Read models for the Drivers page: latest evidence, linked Polymarket catalysts, timeline, review queue.

Read-only. Works on a database the importer has not migrated yet (no developments, no review queue).
"""

from datetime import datetime, timedelta, timezone
import json

from .catalysts import market_snapshot
from .prices import WtiBars, price_root
from .development_evidence import _columns, ready, supply_view, important

TIMELINE_LIMIT = 60


def _developments(db, driver_id, limit=None):
    q = "SELECT * FROM driver_events WHERE driver_id = ? ORDER BY occurred_at DESC, id DESC"
    rows = db.execute(
        q + (f" LIMIT {int(limit)}" if limit else ""), (driver_id,)
    ).fetchall()
    return [supply_view(dict(r)) for r in rows]


def _reports(db, dev_id):
    return [
        dict(r)
        for r in db.execute(
            """
        SELECT r.event_id, r.published_at, r.source_name, r.source_type, r.source_url, r.novelty, r.verification_status
        FROM driver_event_reports l JOIN hermes_records r ON r.event_id = l.hermes_event_id
        WHERE l.driver_event_id = ? ORDER BY r.published_at""",
            (dev_id,),
        )
    ]


def _latest_evidence(devs):
    """Most recent meaningful development in the last 14 days of evidence, else the most recent one."""
    if not devs:
        return None
    newest = max(d.get("last_reported_at") or d["occurred_at"] for d in devs)
    recent = [
        d
        for d in devs
        if (d.get("last_reported_at") or d["occurred_at"])[:10]
        >= _days_before(newest, 14)
    ]
    meaningful = [
        d for d in recent if important(d) or d.get("event_type") == "actual_event"
    ]
    return max(
        meaningful or devs, key=lambda d: d.get("last_reported_at") or d["occurred_at"]
    )


def _days_before(iso, days):
    return (
        (datetime.fromisoformat(iso.replace("Z", "+00:00")) - timedelta(days=days))
        .date()
        .isoformat()
    )


def _catalysts(db, driver_id, now_ts, include_closed):
    out = []
    for c in db.execute(
        "SELECT * FROM driver_catalysts WHERE driver_id = ? AND active = 1 ORDER BY deadline IS NULL, deadline, id",
        (driver_id,),
    ).fetchall():
        c = dict(c)
        market = (
            market_snapshot(db, c["market_id"], now_ts) if c.get("market_id") else None
        )
        if market and market["closed"] and not include_closed:
            continue
        c["market"] = market
        out.append(c)
    return out


def _evidence_view(dev, bars):
    view = {
        k: dev.get(k)
        for k in (
            "id",
            "summary",
            "source_url",
            "source_name",
            "occurred_at",
            "last_reported_at",
            "report_count",
            "verification",
            "physical",
            "physical_claimed",
            "direction",
            "event_type",
            "origin",
        )
    }
    view["important"] = important(dev)
    view["wti"] = bars.move(dev["occurred_at"]) if bars and view["important"] else None
    return view


def _bars(root, db):
    first = (
        db.execute(
            "SELECT MIN(occurred_at) FROM driver_events WHERE origin = 'hermes'"
        ).fetchone()[0]
        if ready(db)
        else None
    )
    if not first:
        return None
    return WtiBars.load(price_root(root), since=_days_before(first, 10))


def driver_list(db, root, direction=None, category=None, now=None, gulf=None):
    """``gulf``: the Gulf Flows cross-check and quality flags (passed in by the server), used for Hormuz-linked drivers."""
    from . import driver_summary

    now = now or datetime.now(timezone.utc)
    now_ts = int(now.timestamp())
    q = "SELECT * FROM drivers WHERE 1=1"
    params = []
    if direction:
        q += " AND direction = ?"
        params.append(direction)
    if category:
        q += " AND category = ?"
        params.append(category)
    rows = [dict(r) for r in db.execute(q + " ORDER BY category, name", params)]
    has_dev = ready(db)
    bars = _bars(root, db) if has_dev else None
    ctx = driver_summary.context(root)
    manual_rows = driver_summary.expectation_rows(db)
    out = []
    for d in rows:
        devs = _developments(db, d["id"]) if has_dev else []
        latest = _latest_evidence(devs)
        catalysts = _catalysts(db, d["id"], now_ts, include_closed=False)
        d.update(
            development_count=len(devs),
            event_count=len(devs),
            report_count=sum(x.get("report_count") or 1 for x in devs),
            latest=_evidence_view(latest, bars) if latest else None,
            catalysts=catalysts,
            catalyst_count=len(catalysts),
            markets=[c["market"] for c in catalysts if c["market"]],
            summary=driver_summary.summarize(
                db, d, devs, latest, ctx, gulf, manual_rows, now=now
            ),
        )
        out.append(d)
    return {
        "drivers": out,
        "count": len(out),
        "prices_through": bars.through if bars else None,
        "review_open": review_open_count(db),
        "hermes": last_import(db),
    }


def driver_detail(db, root, driver_id, now=None):
    row = db.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,)).fetchone()
    if row is None:
        return None
    now_ts = int((now or datetime.now(timezone.utc)).timestamp())
    d = dict(row)
    has_dev = ready(db)
    devs = _developments(db, driver_id, TIMELINE_LIMIT + 1)
    bars = _bars(root, db) if has_dev else None
    timeline = []
    for dev in devs[:TIMELINE_LIMIT]:
        item = _evidence_view(dev, bars)
        item["reports"] = _reports(db, dev["id"]) if has_dev else []
        timeline.append(item)
    timeline.reverse()  # chronological, oldest first
    d.update(
        catalysts=_catalysts(db, driver_id, now_ts, include_closed=True),
        timeline=timeline,
        timeline_truncated=len(devs) > TIMELINE_LIMIT,
        prices_through=bars.through if bars else None,
    )
    return d


# ------------------------------------------------------------------ review queue and import status
REVIEW_KINDS = ("unmatched_event",)
REVIEW_DECISIONS = {"dismiss": "dismissed", "reopen": "open"}


def _has(db, table):
    return bool(_columns(db, table))


def review_open_count(db):
    if not _has(db, "mi_review_queue"):
        return 0
    return db.execute(
        "SELECT COUNT(DISTINCT kind || '|' || item_key) FROM mi_review_queue WHERE status = 'open'"
    ).fetchone()[0]


def review_queue(db, include_dismissed=False, limit=50):
    if not _has(db, "mi_review_queue"):
        return {"groups": [], "rejects": [], "hermes": None}
    where = "" if include_dismissed else "WHERE q.status = 'open'"
    groups = []
    for g in db.execute(
        f"""
            SELECT q.kind, q.item_key, q.status, COUNT(*) AS events, MAX(r.published_at) AS latest_at, MIN(r.published_at) AS first_at
            FROM mi_review_queue q JOIN hermes_records r ON r.event_id = q.hermes_event_id {where}
            GROUP BY q.kind, q.item_key, q.status ORDER BY latest_at DESC LIMIT ?""",
        (limit,),
    ).fetchall():
        examples = [
            dict(e)
            for e in db.execute(
                """
            SELECT r.event_id, r.published_at, r.summary, r.source_name, r.source_url, r.wti_direction
            FROM mi_review_queue q JOIN hermes_records r ON r.event_id = q.hermes_event_id
            WHERE q.kind = ? AND q.item_key = ? AND q.status = ? ORDER BY r.published_at DESC LIMIT 3""",
                (g["kind"], g["item_key"], g["status"]),
            )
        ]
        proposals = [
            r[0]
            for r in db.execute(
                """
            SELECT DISTINCT detail FROM mi_review_queue WHERE kind = ? AND item_key = ? AND status = ? AND detail IS NOT NULL
            LIMIT 5""",
                (g["kind"], g["item_key"], g["status"]),
            )
        ]
        groups.append({**dict(g), "examples": examples, "proposed_drivers": proposals})
    rejects = [
        {**dict(r), "errors": json.loads(r["errors"])}
        for r in db.execute(
            "SELECT file_name, errors, first_seen, last_seen FROM hermes_rejects ORDER BY last_seen DESC LIMIT 20"
        )
    ]
    return {"groups": groups, "rejects": rejects, "hermes": last_import(db)}


def decide_review(db, kind, key, decision):
    if kind not in REVIEW_KINDS or decision not in REVIEW_DECISIONS:
        raise ValueError("invalid review decision")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db:
        n = db.execute(
            "UPDATE mi_review_queue SET status = ?, decided_at = ? WHERE kind = ? AND item_key = ?",
            (
                REVIEW_DECISIONS[decision],
                None if decision == "reopen" else now,
                kind,
                key,
            ),
        ).rowcount
    return n


def last_import(db):
    if not _has(db, "hermes_runs"):
        return None
    run = db.execute("SELECT * FROM hermes_runs ORDER BY id DESC LIMIT 1").fetchone()
    counts = db.execute("""SELECT COUNT(*) AS records, SUM(link_status = 'linked') AS linked, MAX(published_at) AS latest_published
                           FROM hermes_records""").fetchone()
    success = db.execute(
        "SELECT finished_at FROM hermes_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {
        "last_run_at": run["finished_at"] or run["started_at"] if run else None,
        "last_success_at": success["finished_at"] if success else None,
        "last_run": json.loads(run["stats"]) if run else None,
        "records": counts["records"],
        "linked": counts["linked"] or 0,
        "latest_published": counts["latest_published"],
        "rejected_files": db.execute(
            "SELECT COUNT(DISTINCT file_name) FROM hermes_rejects"
        ).fetchone()[0],
    }
