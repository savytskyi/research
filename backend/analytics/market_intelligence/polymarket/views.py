"""Read models for the Polymarket subsection, plus the mapping approve/reject mutation.

Probabilities are shown per market only. Markets in one group (same question, different
deadline or threshold) are listed side by side and never summed, averaged or chained.
"""

from datetime import datetime, timezone
import json

from . import rules

DAY = 86_400
CATEGORY_ORDER = list(rules.CATEGORY_LABELS)


def _loads(value, default):
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


def _price_at(db, token, t):
    row = db.execute(
        "SELECT p FROM pm_price_history WHERE token_id = ? AND t <= ? ORDER BY t DESC LIMIT 1",
        (token, t),
    ).fetchone()
    return row[0] if row else None


def _changes(db, token, now_ts):
    last = db.execute(
        "SELECT t, p FROM pm_price_history WHERE token_id = ? ORDER BY t DESC LIMIT 1",
        (token,),
    ).fetchone()
    first = db.execute(
        "SELECT MIN(t), COUNT(*) FROM pm_price_history WHERE token_id = ?", (token,)
    ).fetchone()
    out = {
        "history_points": 0,
        "history_from": None,
        "history_to": None,
        "change_1d": None,
        "change_7d": None,
        "change_30d": None,
    }
    if not last:
        return out
    out.update(history_points=first[1], history_from=first[0], history_to=last["t"])
    for label, days in (("1d", 1), ("7d", 7), ("30d", 30)):
        ref_t = last["t"] - days * DAY
        past = _price_at(db, token, ref_t) if first[0] <= ref_t else None
        out[f"change_{label}"] = (
            round(last["p"] - past, 4) if past is not None else None
        )
    return out


def _market_view(db, m, now_ts, drivers):
    tokens = _loads(m["token_ids"], [])
    outcomes = _loads(m["outcomes"], [])
    token = tokens[0] if tokens else None
    quote = None
    if token:
        q = db.execute(
            "SELECT * FROM pm_quotes WHERE token_id = ? ORDER BY observed_at DESC LIMIT 1",
            (token,),
        ).fetchone()
        quote = dict(q) if q else None
    if m["closed"]:
        prices = _loads(m["outcome_prices"], [])
        probability, basis = (float(prices[0]), "final") if prices else (None, None)
    else:
        probability, basis = rules.display_probability(quote, m["last_trade"])
    mappings = [
        {
            "id": r["id"],
            "driver_id": r["driver_id"],
            "driver": drivers.get(r["driver_id"]),
            "source": r["source"],
            "status": r["status"],
            "suggested_catalyst": r["suggested_catalyst"],
            "scenario_reference": bool(r["scenario_reference"])
            if "scenario_reference" in r.keys()
            else True,
        }
        for r in db.execute(
            "SELECT * FROM pm_driver_mappings WHERE market_id = ? ORDER BY id",
            (m["id"],),
        )
    ]
    ai = db.execute(
        "SELECT * FROM pm_classifications WHERE market_id = ? ORDER BY created_at DESC LIMIT 1",
        (m["id"],),
    ).fetchone()
    return {
        "id": m["id"],
        "event_id": m["event_id"],
        "question": m["question"],
        "item": m["group_item_title"],
        "outcome": outcomes[0] if outcomes else None,
        "deadline": m["deadline"],
        "closed": bool(m["closed"]),
        "resolved_outcome": m["resolved_outcome"],
        "probability": probability,
        "probability_basis": basis,
        "bid": quote["bid"] if quote else None,
        "ask": quote["ask"] if quote else None,
        "spread": quote["spread"] if quote else None,
        "quote_at": quote["observed_at"] if quote else None,
        "depth_usd": round(
            (quote["bid_depth_usd"] or 0) + (quote["ask_depth_usd"] or 0)
        )
        if quote
        else None,
        "volume": m["volume"],
        "volume_24h": m["volume_24h"],
        "liquidity": m["liquidity"],
        "quality": m["quality"],
        "quality_flags": _loads(m["quality_flags"], []),
        "category": m["category"],
        "relevance": m["relevance"],
        "url": m["url"],
        "mappings": mappings,
        "ai": dict(ai) if ai else None,
        **_changes(db, token, now_ts),
    }


def _ladder_notes(kind, markets):
    """Flag deadline ladders whose prices fall as the deadline extends (should be non-decreasing)."""
    if kind != "deadline_ladder":
        return []
    live = sorted(
        (m for m in markets if not m["closed"] and m["probability"] is not None),
        key=lambda m: m["deadline"] or "",
    )
    notes = []
    for a, b in zip(live, live[1:]):
        if a["probability"] - b["probability"] > 0.05:
            notes.append(
                f"Later deadline priced lower: {a['item'] or a['deadline'][:10]} {a['probability']:.0%} "
                f"vs {b['item'] or b['deadline'][:10]} {b['probability']:.0%}"
            )
    return notes


def _group_kind(db, rows):
    events = {r["event_id"] for r in rows}
    if len(rows) <= 1:
        return "single"
    title = rows[-1]["group_label"] or rows[-1]["question"]
    if len(events) == 1:
        neg = db.execute(
            "SELECT neg_risk FROM pm_events WHERE id = ?", (rows[0]["event_id"],)
        ).fetchone()[0]
        return rules.group_kind(neg, [r["group_item_title"] or "" for r in rows], title)
    items = [r["group_item_title"] or (r["deadline"] or "")[:10] for r in rows]
    return rules.group_kind(False, items, title)


VIEWS = ("approved", "all", "review")
_REVIEW = "id IN (SELECT market_id FROM pm_driver_mappings WHERE status = 'suggested')"


def view_counts(db):
    """Market counts behind the Approved / All / To review filter (active relevant markets; approved incl. resolved)."""
    return {
        "approved": db.execute(
            "SELECT COUNT(DISTINCT market_id) FROM pm_driver_mappings WHERE status = 'approved'"
        ).fetchone()[0],
        "all": db.execute(
            "SELECT COUNT(*) FROM pm_markets WHERE relevance > 0 AND closed = 0"
        ).fetchone()[0],
        "review": db.execute(
            f"SELECT COUNT(*) FROM pm_markets WHERE relevance > 0 AND closed = 0 AND {_REVIEW}"
        ).fetchone()[0],
    }


def watchlist(db, now=None):
    """Approved markets (the watchlist), grouped by driver. A market approved for two drivers is listed under each."""
    now = now or datetime.now(timezone.utc)
    now_ts = int(now.timestamp())
    drivers = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM drivers")}
    rows = db.execute("""SELECT p.driver_id, m.* FROM pm_driver_mappings p JOIN pm_markets m ON m.id = p.market_id
                         WHERE p.status = 'approved' ORDER BY p.driver_id, m.closed, m.deadline, m.id""").fetchall()
    views, groups = {}, {}
    for r in rows:
        if r["id"] not in views:
            views[r["id"]] = _market_view(db, r, now_ts, drivers)
        groups.setdefault(r["driver_id"], []).append(views[r["id"]])
    out = [
        {"driver_id": d, "driver": drivers.get(d) or f"Driver {d}", "markets": ms}
        for d, ms in groups.items()
    ]
    out.sort(key=lambda g: g["driver"])
    return {
        "drivers": out,
        "market_count": len(views),
        "counts": view_counts(db),
        "coverage": coverage(db),
        "last_run": last_run(db),
        "last_success_at": last_success_at(db),
    }


def polymarket_overview(
    db, category=None, include_closed=False, quality=None, now=None, review=False
):
    now = now or datetime.now(timezone.utc)
    now_ts = int(now.timestamp())
    drivers = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM drivers")}
    where, params = ["relevance > 0"], []
    if review:
        where.append(_REVIEW)
    if category:
        where.append("category = ?")
        params.append(category)
    if not include_closed:
        where.append("closed = 0")
    if quality:
        where.append("quality = ?")
        params.append(quality)
    rows = db.execute(
        f"SELECT * FROM pm_markets WHERE {' AND '.join(where)} ORDER BY group_key, deadline, id",
        params,
    ).fetchall()
    grouped = {}
    for r in rows:
        grouped.setdefault(r["group_key"], []).append(r)
    groups = []
    for key, members in grouped.items():
        markets = [_market_view(db, m, now_ts, drivers) for m in members]
        kind = _group_kind(db, members)
        cats = [m["category"] for m in markets]
        groups.append(
            {
                "key": key,
                "label": members[-1]["group_label"] or members[-1]["question"],
                "category": max(set(cats), key=cats.count),
                "kind": kind,
                "volume": sum(m["volume"] or 0 for m in markets),
                "markets": markets,
                "notes": _ladder_notes(kind, markets),
            }
        )
    groups.sort(
        key=lambda g: (
            CATEGORY_ORDER.index(g["category"])
            if g["category"] in CATEGORY_ORDER
            else 99,
            -g["volume"],
        )
    )
    return {
        "groups": groups,
        "group_count": len(groups),
        "market_count": len(rows),
        "categories": [{"id": k, "label": v} for k, v in rules.CATEGORY_LABELS.items()],
        "coverage": coverage(db),
        "last_run": last_run(db),
        "last_success_at": last_success_at(db),
        "counts": view_counts(db),
    }


def coverage(db):
    c = db.execute("""
        SELECT COUNT(*) AS markets, SUM(closed = 0) AS active, SUM(closed = 1) AS resolved,
               COUNT(DISTINCT event_id) AS events,
               SUM(quality = 'good') AS good, SUM(quality = 'fair') AS fair, SUM(quality = 'poor') AS poor
        FROM pm_markets WHERE relevance > 0""").fetchone()
    h = db.execute("""
        SELECT COUNT(DISTINCT token_id) AS tokens, COUNT(*) AS points, MIN(t) AS first_t, MAX(t) AS last_t
        FROM pm_price_history""").fetchone()
    mappings = {
        r["status"]: r["n"]
        for r in db.execute(
            "SELECT status, COUNT(*) AS n FROM pm_driver_mappings GROUP BY status"
        )
    }
    return {
        **{k: c[k] or 0 for k in c.keys()},
        "history_tokens": h["tokens"],
        "history_points": h["points"],
        "history_from": h["first_t"],
        "history_to": h["last_t"],
        "mappings": mappings,
        "classified": db.execute(
            "SELECT COUNT(DISTINCT market_id) FROM pm_classifications"
        ).fetchone()[0],
    }


def last_run(db):
    row = db.execute("SELECT * FROM pm_runs ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        return None
    out = dict(row)
    out["errors"] = _loads(out["errors"], [])[:10]
    return out


def last_success_at(db):
    """Finish time of the latest run that stored data (ok, or partial: some requests failed)."""
    row = db.execute(
        "SELECT finished_at FROM pm_runs WHERE status IN ('ok', 'partial') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row["finished_at"] if row else None


def market_detail(db, market_id, max_points=500):
    m = db.execute("SELECT * FROM pm_markets WHERE id = ?", (market_id,)).fetchone()
    if m is None:
        return None
    drivers = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM drivers")}
    view = _market_view(db, m, int(datetime.now(timezone.utc).timestamp()), drivers)
    event = dict(
        db.execute("SELECT * FROM pm_events WHERE id = ?", (m["event_id"],)).fetchone()
    )
    tokens = _loads(m["token_ids"], [])
    history = []
    if tokens:
        history = [
            [r[0], r[1]]
            for r in db.execute(
                "SELECT t, p FROM pm_price_history WHERE token_id = ? ORDER BY t",
                (tokens[0],),
            )
        ]
        if len(history) > max_points:
            step = len(history) / max_points
            history = [history[int(i * step)] for i in range(max_points)] + [
                history[-1]
            ]
    return {
        **view,
        "rules": m["rules"],
        "resolution_source": m["resolution_source"],
        "outcomes": _loads(m["outcomes"], []),
        "token_ids": tokens,
        "condition_id": m["condition_id"],
        "resolution_status": m["resolution_status"],
        "relevance_terms": _loads(m["relevance_terms"], []),
        "event": {
            "id": event["id"],
            "title": event["title"],
            "url": event["url"],
            "neg_risk": bool(event["neg_risk"]),
            "tags": _loads(event["tags"], []),
            "discovered_via": _loads(event["discovered_via"], []),
        },
        "history": history,
        "first_seen": m["first_seen"],
        "last_seen": m["last_seen"],
    }


DECISIONS = {"approve": "approved", "reject": "rejected", "reset": "suggested"}
# Whether an approved market may serve as scenario reference odds / an expectation headline. Status is unchanged.
REFERENCE_DECISIONS = {"exclude_reference": 0, "include_reference": 1}


def decide_mapping(db, mapping_id, decision, note=None):
    if decision not in DECISIONS and decision not in REFERENCE_DECISIONS:
        raise ValueError(
            f"decision must be one of {', '.join([*DECISIONS, *REFERENCE_DECISIONS])}"
        )
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db:
        if decision in REFERENCE_DECISIONS:
            cur = db.execute(
                "UPDATE pm_driver_mappings SET scenario_reference = ?, note = COALESCE(?, note) WHERE id = ?",
                (REFERENCE_DECISIONS[decision], note, mapping_id),
            )
        else:
            cur = db.execute(
                "UPDATE pm_driver_mappings SET status = ?, note = COALESCE(?, note), decided_at = ? WHERE id = ?",
                (
                    DECISIONS[decision],
                    note,
                    None if decision == "reset" else now,
                    mapping_id,
                ),
            )
    if cur.rowcount == 0:
        return None
    return dict(
        db.execute(
            "SELECT * FROM pm_driver_mappings WHERE id = ?", (mapping_id,)
        ).fetchone()
    )
