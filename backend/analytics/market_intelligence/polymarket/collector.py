"""Polymarket collector for Market Intelligence.

    python -m backend.analytics.market_intelligence.polymarket [--recent-days 30] [--max-history 600] [--classify]

Independent of the collection scheduler: run it by hand or from its own cron/launchd entry.
Writes only to polymarket.duckdb (storage layer, docs/storage.md; schema storage/schema/polymarket/polymarket/) and reads
the driver registry from research.duckdb. Read-only public APIs; no credentials.

Polymarket serves current states only, so what this collector stores is non-recoverable history:

- every write is an urgent storage transaction on polymarket.duckdb, short so API reads are not held up;
- order-book quotes (pm_quotes) and market states (pm_market_states) are keyed on the source identity (token id /
  market id, exactly as Polymarket gives them) plus the capture time (run start): writing the same capture again is
  a no-op, a later capture is a new row;
- price-history points (pm_price_history) are keyed on (token id, t); a later fetch that returns a different p keeps
  the earlier value in pm_price_history_revisions; each token's fetch cursor (latest t, fidelity) is committed with
  ingest.set_checkpoint('polymarket.price_history', scope=<token id>) in the same transaction as its points;
- NULL (no bid, not reported) stays NULL and 0 stays 0.
"""

from datetime import datetime, timedelta, timezone
import json

from backend.storage import ingest

from .. import vocabulary
from . import rules
from .client import Client, PolymarketError

TAGS = (
    "iran",
    "us-iran",
    "israel-x-iran",
    "trump-iran",
    "middle-east",
    "hormuz",
    "oil",
    "crude-oil",
    "opec",
    "sanctions",
    "diplomacy-ceasefire",
    "commodities",
    "geopolitics",
    "energy",
)
SEARCHES = (
    "iran ceasefire",
    "iran peace deal",
    "iran regime",
    "iran strike",
    "iran military",
    "iran nuclear deal",
    "hormuz",
    "iran blockade",
    "iran sanctions",
    "oil sanctions",
    "tanker",
    "oil pipeline",
    "oil infrastructure",
    "refinery",
    "kharg",
    "wti",
    "brent",
    "crude oil",
    "opec",
    "oil production",
    "houthi",
    "red sea",
    "saudi oil",
    "strategic petroleum reserve",
)
PAGE = 100
MAX_PAGES = 10
SEARCH_PAGES = 3
BOOK_BATCH = 40


def _now():
    return datetime.now(timezone.utc)


def _iso(dt):
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_list(value):
    if isinstance(value, list):
        return value
    try:
        parsed = json.loads(value or "[]")
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _num(value):
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _closed_recently(item, cutoff):
    when = rules.parse_ts(item.get("closedTime")) or rules.parse_ts(item.get("endDate"))
    return when is not None and when >= cutoff


# ------------------------------------------------------------------ discovery
def discover(client, recent_days=30, tags=TAGS, searches=SEARCHES, log=print):
    """Return {event_id: event} for active events and events closed within ``recent_days``."""
    cutoff = _now() - timedelta(days=recent_days)
    found, via, errors = {}, {}, []

    def add(event, source):
        eid = str(event["id"])
        if event.get("closed") and not _closed_recently(event, cutoff):
            return
        found.setdefault(eid, event)
        via.setdefault(eid, set()).add(source)

    for tag in tags:
        for closed in (False, True):
            params = {"tag_slug": tag, "closed": str(closed).lower(), "limit": PAGE}
            if closed:
                params.update(order="closedTime", ascending="false")
            for page in range(MAX_PAGES):
                try:
                    rows = client.events(**params, offset=page * PAGE)
                except PolymarketError as e:
                    errors.append(f"tag {tag}: {e}")
                    break
                for event in rows:
                    add(event, f"tag:{tag}")
                if len(rows) < PAGE or (
                    closed and not any(_closed_recently(e, cutoff) for e in rows)
                ):
                    break
    for query in searches:
        for page in range(1, SEARCH_PAGES + 1):
            try:
                data = client.search(query, page=page)
            except PolymarketError as e:
                errors.append(f"search {query}: {e}")
                break
            for event in data.get("events") or []:
                add(event, f"search:{query}")
            if not (data.get("pagination") or {}).get("hasMore"):
                break
    # Search hits can carry abbreviated markets; refetch any event missing full rules.
    partial = [
        eid
        for eid, e in found.items()
        if any("description" not in m for m in e.get("markets") or [])
    ]
    for start in range(0, len(partial), 20):
        try:
            for event in client.events_by_id(partial[start : start + 20]):
                found[str(event["id"])] = event
        except PolymarketError as e:
            errors.append(f"refetch: {e}")
    log(f"discovered {len(found)} events ({len(errors)} errors)")
    return found, {k: sorted(v) for k, v in via.items()}, errors


# ------------------------------------------------------------------ storage
def _event_row(event, via, now):
    return {
        "id": str(event["id"]),
        "slug": event.get("slug") or "",
        "title": event.get("title") or "",
        "description": event.get("description") or "",
        "tags": json.dumps(
            sorted(t.get("slug") for t in event.get("tags") or [] if t.get("slug"))
        ),
        "neg_risk": 1 if event.get("negRisk") or event.get("enableNegRisk") else 0,
        "start_date": event.get("startDate"),
        "end_date": event.get("endDate"),
        "active": int(bool(event.get("active"))),
        "closed": int(bool(event.get("closed"))),
        "volume": _num(event.get("volume")),
        "liquidity": _num(event.get("liquidity")),
        "open_interest": _num(event.get("openInterest")),
        "url": f"https://polymarket.com/event/{event.get('slug')}",
        "discovered_via": json.dumps(via),
        "first_seen": now,
        "last_seen": now,
    }


def _market_row(event, market, now):
    outcomes = _json_list(market.get("outcomes"))
    prices = _json_list(market.get("outcomePrices"))
    resolved = None
    if market.get("closed") and prices:
        resolved = next((o for o, p in zip(outcomes, prices) if _num(p) == 1.0), None)
    headline = " ".join(
        filter(
            None,
            [event.get("title"), market.get("question"), market.get("groupItemTitle")],
        )
    )
    score, category, terms = rules.relevance(headline, market.get("description") or "")
    statuses = _json_list(market.get("umaResolutionStatuses"))
    return {
        "id": str(market["id"]),
        "event_id": str(event["id"]),
        "condition_id": market.get("conditionId"),
        "question_id": market.get("questionID"),
        "slug": market.get("slug") or "",
        "question": market.get("question") or "",
        "rules": market.get("description") or "",
        "resolution_source": market.get("resolutionSource") or None,
        "outcomes": json.dumps(outcomes),
        "token_ids": json.dumps(_json_list(market.get("clobTokenIds"))),
        "outcome_prices": json.dumps(prices),
        "group_item_title": market.get("groupItemTitle") or None,
        "deadline": market.get("endDate"),
        "active": int(bool(market.get("active"))),
        "closed": int(bool(market.get("closed"))),
        "accepting_orders": int(bool(market.get("acceptingOrders"))),
        "resolution_status": market.get("umaResolutionStatus")
        or (statuses[-1] if statuses else None),
        "resolved_outcome": resolved,
        "closed_time": market.get("closedTime"),
        "volume": _num(market.get("volumeNum") or market.get("volume")),
        "volume_24h": _num(market.get("volume24hr")),
        "volume_1wk": _num(market.get("volume1wk")),
        "liquidity": _num(market.get("liquidityNum") or market.get("liquidity")),
        "best_bid": _num(market.get("bestBid")),
        "best_ask": _num(market.get("bestAsk")),
        "spread": _num(market.get("spread")),
        "last_trade": _num(market.get("lastTradePrice")),
        "url": f"https://polymarket.com/event/{event.get('slug')}/{market.get('slug')}",
        "category": category,
        "relevance": score,
        "relevance_terms": json.dumps(terms),
        "group_key": rules.group_key(
            event.get("title") or market.get("question") or ""
        ),
        "group_label": event.get("title"),
        "first_seen": now,
        "last_seen": now,
        "raw": json.dumps(market, sort_keys=True),
    }


DATABASE = "polymarket"
HISTORY_DATASET = "polymarket.price_history"


def _write(db):
    """One urgent transaction on polymarket.duckdb; ``.con`` is the raw DuckDB connection for storage.ingest."""
    return db.connect(DATABASE, write=True)


def _keep_first_seen(con, table, rows):
    """Rows whose id is already stored keep their stored first_seen (an upsert would otherwise overwrite it)."""
    if not rows:
        return rows
    ids = [r["id"] for r in rows]
    stored = dict(
        con.execute(
            f"SELECT id, first_seen FROM {table} WHERE id IN (SELECT unnest(?))", [ids]
        ).fetchall()
    )
    return [dict(r, first_seen=stored.get(r["id"], r["first_seen"])) for r in rows]


STATE_COLUMNS = (
    "outcome_prices",
    "best_bid",
    "best_ask",
    "spread",
    "last_trade",
    "volume",
    "volume_24h",
    "volume_1wk",
    "liquidity",
    "active",
    "closed",
    "accepting_orders",
    "resolution_status",
    "resolved_outcome",
    "closed_time",
    "deadline",
)


def _state_row(market, observed_at):
    return {
        "market_id": market["id"],
        "observed_at": observed_at,
        "event_id": market["event_id"],
        **{c: market[c] for c in STATE_COLUMNS},
    }


def store_events(db, events, via, cutoff, now):
    """Upsert relevant events and their markets, and record each market's state at this capture (``now``).
    Returns the stored relevant market rows."""
    stored = []
    event_rows = []
    for event in events.values():
        markets = []
        for market in event.get("markets") or []:
            if market.get("closed") and not _closed_recently(market, cutoff):
                continue
            row = _market_row(event, market, now)
            # Empty placeholder outcomes in neg-risk events ("Will o be head of state...") carry no information.
            if not row["volume"] and not row["liquidity"]:
                continue
            if row["relevance"] > 0:
                markets.append(row)
        if markets:
            event_rows.append(_event_row(event, via.get(str(event["id"]), []), now))
            stored.extend(markets)
    if not stored:
        return stored
    # Rows are built with no transaction open; the writes are set-based statements in one short transaction.
    with _write(db) as c:
        ingest.upsert(
            c.con,
            "pm_events",
            _keep_first_seen(c.con, "pm_events", event_rows),
            keys=["id"],
        )
        ingest.upsert(
            c.con,
            "pm_markets",
            _keep_first_seen(c.con, "pm_markets", stored),
            keys=["id"],
        )
        ingest.upsert(
            c.con,
            "pm_market_states",
            [_state_row(m, now) for m in stored],
            keys=["market_id", "observed_at"],
        )
    return stored


# ------------------------------------------------------------------ prices
def collect_books(client, db, markets, observed_at, errors):
    live = [
        m for m in markets if m["active"] and not m["closed"] and m["accepting_orders"]
    ]
    token_market = {}
    for m in live:
        for token, outcome in zip(
            _json_list(m["token_ids"]), _json_list(m["outcomes"])
        ):
            token_market[token] = (m["id"], outcome)
    tokens = list(token_market)
    count = 0
    for start in range(0, len(tokens), BOOK_BATCH):
        try:
            books = client.books(tokens[start : start + BOOK_BATCH])
        except PolymarketError as e:
            errors.append(f"books: {e}")
            continue
        rows = []
        for book in books or []:
            token = book.get("asset_id")
            if token not in token_market:
                continue
            s = rules.book_summary(book)
            market_id, outcome = token_market[token]
            rows.append(
                {
                    "token_id": token,
                    "observed_at": observed_at,
                    "market_id": market_id,
                    "outcome": outcome,
                    "bid": s["bid"],
                    "ask": s["ask"],
                    "mid": s["mid"],
                    "spread": s["spread"],
                    "bid_depth_usd": s["bid_depth_usd"],
                    "ask_depth_usd": s["ask_depth_usd"],
                }
            )
        if rows:
            with _write(db) as c:
                ingest.upsert(
                    c.con, "pm_quotes", rows, keys=["token_id", "observed_at"]
                )
            count += len(rows)
    return count


# CLOB caps interval=max at about 30 days when fidelity is below 720 minutes; at 720 it returns the
# market's whole life. New markets get one 12-hourly full-life pull plus an hourly recent pull;
# live markets then refresh only the hourly window.
DEEP_FIDELITY = 720
RECENT_FIDELITY = 60
HISTORY_WRITE_ROWS = 5_000
UPSERT_HISTORY = """INSERT INTO pm_price_history (token_id, t, p) VALUES (?,?,?)
    ON CONFLICT(token_id, t) DO UPDATE SET p = excluded.p
    WHERE pm_price_history.p IS NOT excluded.p"""


def _latest_t(db, tokens):
    if not tokens:
        return {}
    with db.connect(DATABASE) as c:
        return _history_watermarks(c, tokens)


def _history_watermarks(con, tokens):
    return dict(
        con.con.execute(
            "SELECT token_id, MAX(t) FROM pm_price_history WHERE token_id = ANY(?::VARCHAR[]) "
            "GROUP BY token_id",
            [sorted(tokens)],
        ).fetchall()
    )


def store_history(con, token, points, captured_at, fidelity):
    """Write one /prices-history response (``points``: [(t, p)]) for ``token`` in the caller's polymarket transaction.

    New (token, t) points are inserted; a point whose p differs from the stored one is updated and the stored value
    is kept in pm_price_history_revisions; identical points change nothing (captured_at keeps the first capture).
    The token's checkpoint (latest stored t, fidelity and capture time of the last change) advances in the same
    transaction; an identical re-capture writes nothing at all. Returns the ingest Result."""
    by_t = {}
    for t, p in points:
        t = int(t)
        if t <= 0 or not 0 <= p <= 1:
            raise ValueError(
                "Invalid Polymarket price history timestamp or probability"
            )
        by_t[t] = p  # a repeated t within one response: the last one wins
    if not by_t:
        return ingest.Result()
    rows = [
        {"token_id": token, "t": t, "p": p, "captured_at": captured_at}
        for t, p in sorted(by_t.items())
    ]
    con.execute(
        "INSERT INTO pm_price_history_revisions (token_id, t, p, captured_at, superseded_at) "
        "SELECT h.token_id, h.t, h.p, h.captured_at, ? FROM pm_price_history h "
        "JOIN (SELECT unnest(?) AS t, unnest(?) AS p) b ON h.t = b.t "
        "WHERE h.token_id = ? AND h.p IS DISTINCT FROM b.p ON CONFLICT DO NOTHING",
        [captured_at, list(by_t), list(by_t.values()), token],
    )
    result = ingest.upsert(
        con, "pm_price_history", rows, keys=["token_id", "t"], compare=["p"]
    )
    changed = result.inserted + result.updated
    previous = ingest.get_checkpoint(con, HISTORY_DATASET, scope=token)
    if changed or previous is None:  # an identical re-capture writes nothing
        latest = (
            max(by_t)
            if previous is None
            else max(max(by_t), previous.cursor.get("t", 0))
        )
        ingest.set_checkpoint(
            con,
            HISTORY_DATASET,
            {"t": latest, "fidelity": fidelity, "captured_at": captured_at},
            scope=token,
            rows=changed,
        )
    return result


def collect_history(client, db, markets, max_requests, errors, captured_at=None):
    """Fetch /prices-history for each market's first outcome token, within ``max_requests``.
    Closed markets are fetched once (their history is final). Returns the points received and stored."""
    captured_at = captured_at or _iso(_now())
    first_tokens = {
        m["id"]: _json_list(m["token_ids"])[0]
        for m in markets
        if _json_list(m["token_ids"])
    }
    latest = _latest_t(db, set(first_tokens.values()))
    pending = []
    for m in markets:
        token = first_tokens.get(m["id"])
        if token is None:
            continue
        have = latest.get(token)
        if m["closed"]:
            closed_at = rules.parse_ts(m["closed_time"])
            if have and closed_at and have >= closed_at.timestamp() - 86_400:
                continue
        live = m["active"] and not m["closed"]
        # Never-fetched markets first (so a backlog drains across runs), live before resolved and by
        # volume; then refresh live markets whose stored history is oldest.
        if not have:
            pending.append(
                (
                    (0, 0 if live else 1, -(m["volume"] or 0)),
                    token,
                    (DEEP_FIDELITY, RECENT_FIDELITY),
                )
            )
        else:
            pending.append(((1, have, 0), token, (RECENT_FIDELITY,)))
    pending.sort(key=lambda item: item[0])
    points = used = done = 0
    for _, token, fidelities in pending:
        if used + len(fidelities) > max_requests:
            break
        done += 1
        for fidelity in fidelities:
            used += 1
            try:
                history = client.price_history(token, fidelity=fidelity)
            except PolymarketError as e:
                errors.append(f"history {token[:12]} fidelity {fidelity}: {e}")
                continue
            try:
                fetched = [
                    (int(h["t"]), float(h["p"]))
                    for h in history
                    if "t" in h and "p" in h
                ]
                if fetched:
                    with _write(db) as c:
                        store_history(c.con, token, fetched, captured_at, fidelity)
            except (TypeError, ValueError) as exc:
                errors.append(f"history {token[:12]} fidelity {fidelity}: {exc}")
                continue
            points += len(fetched)
    if done < len(pending):
        errors.append(
            f"history budget reached; {len(pending) - done} markets deferred to the next run"
        )
    return points


# ------------------------------------------------------------------ derived fields
def refresh_quality(db, market_ids, now=None):
    if not market_ids:
        return
    now = now or _now()
    with db.connect(DATABASE) as c:
        markets = [
            dict(row)
            for row in c.execute(
                "SELECT id, token_ids, closed, deadline, resolution_status, volume_1wk, "
                "liquidity, volume, rules, quality, quality_flags "
                "FROM pm_markets WHERE id = ANY(?::VARCHAR[])",
                [list(market_ids)],
            )
        ]
        tokens_by_market = {
            market["id"]: str(tokens[0]) if tokens and tokens[0] is not None else None
            for market in markets
            if (tokens := _json_list(market["token_ids"]))
        }
        tokens = set(tokens_by_market.values()) - {None}
        quotes = {
            row["token_id"]: dict(row)
            for row in c.execute(
                "SELECT token_id, bid, ask, mid, bid_depth_usd, ask_depth_usd FROM pm_quotes "
                "WHERE token_id = ANY(?::VARCHAR[]) "
                "QUALIFY row_number() OVER (PARTITION BY token_id ORDER BY observed_at DESC) = 1",
                [sorted(tokens)],
            )
        }
        history = _history_watermarks(c, tokens)

    updates = []
    for market in markets:
        token = tokens_by_market.get(market["id"])
        grade, flags = rules.quality(market, quotes.get(token), history.get(token), now)
        flags = json.dumps(flags)
        if (grade, flags) != (market["quality"], market["quality_flags"]):
            updates.append(
                {"id": market["id"], "quality": grade, "quality_flags": flags}
            )
    if updates:
        with _write(db) as c:
            ingest.upsert(c.con, "pm_markets", updates, keys=["id"])


def suggest_mappings(db, markets, now):
    """Rule-based market -> driver suggestions. Drivers are read from research.duckdb; the suggestions are written to
    polymarket.duckdb and store the research driver id (there is no cross-file foreign key)."""
    drivers = vocabulary.driver_ids(db)
    pairs = []
    for m in markets:
        headline = f"{m['group_label'] or ''} {m['question']}"
        for slug in rules.suggest_drivers(headline, m["category"]):
            if slug in drivers:
                pairs.append((m["id"], drivers[slug]))
    added = 0
    if pairs:
        with _write(db) as c:
            for market_id, driver_id in pairs:
                added += c.execute(
                    "INSERT OR IGNORE INTO pm_driver_mappings (market_id, driver_id, source, created_at) "
                    "VALUES (?,?,'rules',?)",
                    (market_id, driver_id, now),
                ).rowcount
    return added


# ------------------------------------------------------------------ run
def run(
    store,
    client=None,
    recent_days=30,
    max_history=600,
    classify=False,
    log=print,
    tags=TAGS,
    searches=SEARCHES,
):
    client = client or Client()
    db = store.db
    started = _now()
    now = _iso(
        started
    )  # capture time of every quote, market state and history point of this run
    with _write(db) as c:
        run_id = c.execute(
            "INSERT INTO pm_runs (started_at) VALUES (?) RETURNING id", (now,)
        ).fetchone()[0]
    errors = []
    summary = {"run_id": run_id}
    status = "failed"
    try:
        events, via, discovery_errors = discover(
            client, recent_days, tags=tags, searches=searches, log=log
        )
        errors += discovery_errors
        markets = store_events(
            db, events, via, started - timedelta(days=recent_days), now
        )
        log(
            f"stored {len(markets)} relevant markets from {len({m['event_id'] for m in markets})} events"
        )
        quotes = collect_books(client, db, markets, now, errors)
        log(f"stored {quotes} order-book snapshots")
        points = collect_history(
            client, db, markets, max_history, errors, captured_at=now
        )
        log(f"stored {points} price-history points")
        refresh_quality(db, [m["id"] for m in markets], started)
        suggested = suggest_mappings(db, markets, now)
        summary.update(
            events_seen=len(events),
            markets_relevant=len(markets),
            quotes=quotes,
            history_points=points,
            mappings_suggested=suggested,
        )
        if classify:
            from .classify import classify_markets

            summary["classified"] = classify_markets(
                db, [m["id"] for m in markets], log=log, errors=errors
            )
        status = "partial" if errors else "ok"
    except Exception as e:  # record the failure, then re-raise
        errors.append(f"{type(e).__name__}: {e}")
        status = "failed"
        raise
    finally:
        with _write(db) as c:
            c.execute(
                "UPDATE pm_runs SET finished_at = ?, status = ?, requests = ?, events_seen = ?, markets_relevant = ?, "
                "quotes = ?, history_points = ?, errors = ? WHERE id = ?",
                (
                    _iso(_now()),
                    status,
                    client.requests,
                    summary.get("events_seen", 0),
                    summary.get("markets_relevant", 0),
                    summary.get("quotes", 0),
                    summary.get("history_points", 0),
                    json.dumps(errors[:200]),
                    run_id,
                ),
            )
    summary.update(status=status, requests=client.requests, errors=errors)
    return summary
