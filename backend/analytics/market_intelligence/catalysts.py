"""Polymarket contracts as driver catalysts, and the market figures shown next to them.

Only mappings a person approved (pm_driver_mappings.status = 'approved') create catalysts. Each approved market is its
own catalyst (dedupe key ``pm:<market id>``): markets in one group differ in deadline or resolution condition, so they
are never merged, summed or averaged. A catalyst is created only while its market is open and its deadline is ahead;
it stays (with its resolution) after the market closes, and is deactivated if the mapping is later rejected or reset.
No probability is stored on the catalyst: it is read from the latest Polymarket quote and price history when shown.
"""

from datetime import datetime, timezone
import json

from .polymarket import rules, views


def _now(now):
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def link_polymarket_catalysts(db, now=None):
    """Create/reactivate/deactivate polymarket-origin driver_catalysts (research.duckdb) from approved mappings
    (polymarket.duckdb). The mappings are read first, then the catalysts change in one research transaction; there is
    no transaction across the two files, and re-running repairs any partial result."""
    stamp = _now(now)
    stats = {"created": 0, "reactivated": 0, "deactivated": 0, "skipped_closed": 0}
    approved = db.execute("""
        SELECT p.driver_id, p.market_id, m.question, m.deadline, m.closed
        FROM pm_driver_mappings p JOIN pm_markets m ON m.id = p.market_id
        WHERE p.status = 'approved' ORDER BY p.id""").fetchall()
    keep = set()
    with db:
        for a in approved:
            key = f"pm:{a['market_id']}"
            keep.add((a["driver_id"], key))
            row = db.execute(
                "SELECT id, active FROM driver_catalysts WHERE driver_id = ? AND dedupe_key = ?",
                (a["driver_id"], key),
            ).fetchone()
            if row:
                if not row["active"]:
                    db.execute(
                        "UPDATE driver_catalysts SET active = 1, updated_at = ? WHERE id = ?",
                        (stamp, row["id"]),
                    )
                    stats["reactivated"] += 1
                continue
            if a["closed"] or (a["deadline"] and a["deadline"] <= stamp):
                stats["skipped_closed"] += 1  # not a future catalyst any more
                continue
            db.execute(
                """INSERT INTO driver_catalysts (driver_id, description, deadline, created_at, updated_at, origin, dedupe_key, market_id)
                          VALUES (?,?,?,?,?, 'polymarket', ?, ?)""",
                (
                    a["driver_id"],
                    a["question"],
                    a["deadline"],
                    stamp,
                    stamp,
                    key,
                    a["market_id"],
                ),
            )
            stats["created"] += 1
        for row in db.execute(
            "SELECT id, driver_id, dedupe_key FROM driver_catalysts WHERE origin = 'polymarket' AND active = 1"
        ).fetchall():
            if (row["driver_id"], row["dedupe_key"]) not in keep:
                db.execute(
                    "UPDATE driver_catalysts SET active = 0, updated_at = ? WHERE id = ?",
                    (stamp, row["id"]),
                )
                stats["deactivated"] += 1
    return stats


def market_snapshot(db, market_id, now_ts=None):
    """Latest probability (YES token), 24 h / 7 d changes from stored history, deadline and resolution condition."""
    m = db.execute("SELECT * FROM pm_markets WHERE id = ?", (market_id,)).fetchone()
    if m is None:
        return None
    tokens = json.loads(m["token_ids"] or "[]")
    outcomes = json.loads(m["outcomes"] or "[]")
    token = tokens[0] if tokens else None
    quote = None
    if token:
        q = db.execute(
            "SELECT * FROM pm_quotes WHERE token_id = ? ORDER BY observed_at DESC LIMIT 1",
            (token,),
        ).fetchone()
        quote = dict(q) if q else None
    if m["closed"]:
        prices = json.loads(m["outcome_prices"] or "[]")
        probability, basis = (float(prices[0]), "final") if prices else (None, None)
    else:
        probability, basis = rules.display_probability(quote, m["last_trade"])
    changes = views._changes(db, token, now_ts) if token else {}
    return {
        "market_id": m["id"],
        "question": m["question"],
        "item": m["group_item_title"],
        "group_label": m["group_label"],
        "outcome": outcomes[0] if outcomes else None,
        "deadline": m["deadline"],
        "closed": bool(m["closed"]),
        "resolved_outcome": m["resolved_outcome"],
        "probability": probability,
        "probability_basis": basis,
        "quote_at": quote["observed_at"] if quote else None,
        "change_1d": changes.get("change_1d"),
        "change_7d": changes.get("change_7d"),
        "history_points": changes.get("history_points", 0),
        "history_to": changes.get("history_to"),
        "quality": m["quality"],
        "quality_flags": json.loads(m["quality_flags"] or "[]"),
        "rules": (m["rules"] or "")[:600],
        "url": m["url"],
    }
