"""Expectations versus reality per driver, and the WTI-versus-Polymarket history chart.

For each driver three independent dimensions are reported side by side, never merged into a score:

- Expectation: approved Polymarket markets (latest probability, 30-day change) and the user's own assumption.
- Reality: registry status, Hermes developments (actual event, corroborated, physically confirmed), market resolution,
  and the relevant physical series (Hormuz transits, US stocks, production).
- Pricing: observed WTI moves - around the latest important development, and over the same window as a market's
  probability change.

"Priced in" is shown as evidence statements built from those observations (for example "probability +22 pp in 30 d",
"WTI −6.8% over the same window", "physical recovery not yet confirmed"), never as an invented percentage.
"""

from datetime import datetime, timedelta, timezone
import json

from . import market_context
from .catalysts import market_snapshot
from .development_evidence import important, ready as developments_ready, supply_view
from .prices import trade_date

DAY = 86_400

# Physical series that confirms (or not) each driver (by registry slug). "recovery" drivers are confirmed by normal flows,
# "disruption" drivers by abnormal ones.
PHYSICAL = {
    "hormuz_normalization": ("hormuz", "recovery"),
    "us_iran_ceasefire": ("hormuz", "recovery"),
    "us_iran_peace_agreement": ("hormuz", "recovery"),
    "tanker_attacks": ("hormuz", "disruption"),
    "iran_exports_blockade": ("hormuz", "disruption"),
    "us_iran_military_escalation": ("hormuz", "disruption"),
    "commercial_inventories": ("commercial_crude", "level"),
    "global_supply_glut": ("commercial_crude", "level"),
    "spr_depletion": ("spr", "level"),
    "us_production": ("production", "level"),
}
CHART_CATEGORIES = (
    "shipping_chokepoints",
    "ceasefire_peace",
    "military_escalation",
    "oil_infrastructure",
    "sanctions_exports",
    "regime_change",
    "opec_supply",
    "middle_east_other",
)
SUBSTANTIAL_PP = 0.15


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _signed(v, digits=1, suffix=""):
    return f"{'+' if v > 0 else ''}{v:.{digits}f}{suffix}"


def _date_of(ts):
    return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()


def _first_token(db, market_id):
    row = db.execute(
        "SELECT token_ids FROM pm_markets WHERE id = ?", (market_id,)
    ).fetchone()
    tokens = json.loads(row["token_ids"] or "[]") if row else []
    return tokens[0] if tokens else None


def _history_window(db, token, days):
    """(t0, p0, t1, p1) for the last ``days`` of stored history, or None."""
    last = db.execute(
        "SELECT t, p FROM pm_price_history WHERE token_id = ? ORDER BY t DESC LIMIT 1",
        (token,),
    ).fetchone()
    if not last:
        return None
    start = db.execute(
        "SELECT t, p FROM pm_price_history WHERE token_id = ? AND t <= ? ORDER BY t DESC LIMIT 1",
        (token, last["t"] - days * DAY),
    ).fetchone()
    if not start:
        return None
    return start["t"], start["p"], last["t"], last["p"]


# ------------------------------------------------------------------ physical readings
def physical_reading(kind, mode, ctx):
    if kind == "hormuz":
        h = ctx["hormuz"]
        if h.get("error") or h.get("tankers_7d_yoy_pct") is None:
            return {
                "kind": kind,
                "text": "Hormuz transits unavailable",
                "confirmed": None,
            }
        base = (
            f"Hormuz AIS tanker transits {h['tankers_7d']:.1f} vessels/day (7d; vessel count, not crude volume) "
            f"vs {h['tankers_7d_prior_year']:.1f} a year earlier "
            f"({_signed(h['tankers_7d_yoy_pct'], 0, '%')}), {h['date']}{' provisional' if h['provisional'] else ''}"
        )
        # An AIS vessel count never confirms or rules out crude flows on its own: a low count is compatible with
        # AIS-dark transits, and a near-normal count shows visible shipping activity, not crude volumes. Physical crude
        # flow stays unknown until independent volume / export evidence supports it.
        flow = f"physical crude flow {'recovery' if mode == 'recovery' else 'disruption'}: unknown / insufficient evidence"
        if h["state"] == "near_normal":
            text = base + (
                "; visible tanker activity near normal (shipping activity may be recovering), but "
                + flow
                + " (an AIS count alone cannot confirm crude flow normalization)"
            )
        else:
            text = base + f"; {flow} (an AIS count alone cannot establish crude flows)"
        return {"kind": kind, "text": text, "confirmed": None, "as_of": h["date"]}
    s = ctx["inventories"].get(kind) or {}
    if s.get("error") or s.get("value") is None:
        return {
            "kind": kind,
            "text": f"{s.get('label', kind)} unavailable",
            "confirmed": None,
        }
    parts = [
        f"{s['label']} {s['value']:g} {s['unit']} ({s['period']})",
        f"{_signed(s['change_4w'], 1)} in 4 wk",
    ]
    if s.get("vs_5y") is not None:
        parts.append(f"{_signed(s['vs_5y'], 1)} vs 5-yr avg")
    return {
        "kind": kind,
        "text": ", ".join(parts),
        "confirmed": None,
        "as_of": s["period"],
    }


# ------------------------------------------------------------------ per driver
def _markets(db, driver_id, now_ts, bars):
    if not _columns(db, "pm_driver_mappings"):
        return []
    out = []
    excluded = (
        "scenario_reference = 0"
        if "scenario_reference" in _columns(db, "pm_driver_mappings")
        else "0"
    )
    for r in db.execute(
        f"""SELECT market_id, {excluded} AS excluded FROM pm_driver_mappings
                            WHERE driver_id = ? AND status = 'approved' ORDER BY id""",
        (driver_id,),
    ):
        snap = market_snapshot(db, r["market_id"], now_ts)
        if not snap:
            continue
        token = _first_token(db, r["market_id"])
        window = _history_window(db, token, 30) if token else None
        snap = {
            k: snap[k]
            for k in (
                "market_id",
                "question",
                "deadline",
                "closed",
                "resolved_outcome",
                "probability",
                "probability_basis",
                "change_1d",
                "change_7d",
                "quality",
                "url",
            )
        }
        snap["change_30d"] = round(window[3] - window[1], 4) if window else None
        # Only an open, not-poor, not-excluded market may be the driver's headline probability.
        snap["excluded"] = bool(r["excluded"])
        snap["headline_ok"] = (
            not snap["closed"] and snap["quality"] != "poor" and not r["excluded"]
        )
        snap["window"] = None
        if window:
            snap["window"] = {
                "from": _date_of(window[0]),
                "to": _date_of(window[2]),
                "wti": market_context.change(
                    bars, _date_of(window[0]), _date_of(window[2])
                ),
            }
        out.append(snap)
    # Poor-quality or excluded markets stay listed but are never the driver's headline probability.
    out.sort(key=lambda m: (m["closed"], not m["headline_ok"], m["deadline"] or "9999"))
    return out


def _developments(db, driver_id, since):
    if not developments_ready(db):
        return []
    return [
        supply_view(dict(r))
        for r in db.execute(
            """SELECT * FROM driver_events WHERE driver_id = ? AND occurred_at >= ?
                                                       ORDER BY occurred_at DESC, id DESC""",
            (driver_id, since),
        )
    ]


def _pp_phrase(d):
    if abs(d) < 0.005:
        return "unchanged in 30 d"
    size = "substantially " if abs(d) >= SUBSTANTIAL_PP else ""
    return f"{size}{'up' if d > 0 else 'down'} {abs(d) * 100:.0f} pp in 30 d"


def _evidence(markets, expectation, latest_event, important_count, physical, wti_move):
    items, windows = [], set()
    for m in markets[:3]:
        q = m["question"]
        if m["closed"]:
            items.append(
                ("reality", f"Market resolved {m['resolved_outcome'] or '?'}: {q}")
            )
            continue
        line = (
            f"{q} {m['probability'] * 100:.0f}%"
            if m["probability"] is not None
            else f"{q} no price"
        )
        d = m.get("change_30d")
        if d is not None:
            line += f", {_pp_phrase(d)}"
        if not m.get("headline_ok", True):
            line += (
                " (poor-quality market, not used as a scenario probability)"
                if m["quality"] == "poor"
                else " (excluded from scenario reference odds)"
            )
        items.append(("expectation", line))
        wti = (m.get("window") or {}).get("wti")
        if wti and d is not None and (wti["from"], wti["to"]) not in windows:
            windows.add((wti["from"], wti["to"]))
            items.append(
                (
                    "pricing",
                    f"WTI {wti['contract']} {_signed(wti['pct'], 1, '%')} ({wti['from_close']:.2f} → "
                    f"{wti['to_close']:.2f}) over the same 30 d, {wti['from']} → {wti['to']}",
                )
            )
    if expectation:
        p = expectation.get("probability_pct")
        bits = [
            f"{p:g}%" if p is not None else None,
            f"by {expectation['horizon_date']}"
            if expectation.get("horizon_date")
            else None,
            expectation.get("assumption"),
        ]
        items.append(
            (
                "expectation",
                f"Your {expectation.get('source') or 'manual'} assumption: "
                + " · ".join(b for b in bits if b),
            )
        )
    if latest_event:
        flags = [
            f
            for f, on in (
                ("corroborated", latest_event.get("verification") == "corroborated"),
                ("physical supply effect confirmed", latest_event.get("physical")),
                (
                    "supply effect claimed by one unverified source, not confirmed",
                    latest_event.get("physical_claimed")
                    and not latest_event.get("physical"),
                ),
                (
                    f"{latest_event.get('report_count')} reports",
                    (latest_event.get("report_count") or 1) > 1,
                ),
            )
            if on
        ]
        items.append(
            (
                "reality",
                f"Event reported {latest_event['occurred_at'][:10]}: {latest_event['summary']}"
                + (f" ({', '.join(flags)})" if flags else ""),
            )
        )
    elif important_count == 0:
        items.append(
            (
                "reality",
                "No corroborated, physical or repeated event reported in the last 90 days",
            )
        )
    if physical:
        items.append(("reality", physical["text"]))
    if wti_move and wti_move.get("1d"):
        w1, w3 = wti_move["1d"], wti_move.get("3d")
        items.append(
            (
                "pricing",
                f"WTI {wti_move['contract']} around that event: {_signed(w1['pct'], 1, '%')} on the session"
                + (
                    f", {_signed(w3['pct'], 1, '%')} over 3 sessions"
                    if w3
                    else " (3-session window pending)"
                ),
            )
        )
    return [{"dimension": d, "text": t} for d, t in items]


def driver_rows(db, root, now=None, bars=None, ctx=None):
    now = now or datetime.now(timezone.utc)
    now_ts = int(now.timestamp())
    bars = bars if bars is not None else market_context.load_bars(root)
    ctx = ctx or {
        "hormuz": market_context.hormuz(root),
        "inventories": market_context.inventories(root),
    }
    since = (now - timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expectations = (
        {
            r["driver_id"]: dict(r)
            for r in db.execute("SELECT * FROM driver_expectations")
        }
        if _columns(db, "driver_expectations")
        else {}
    )
    rows = []
    for d in db.execute("SELECT * FROM drivers ORDER BY category, name"):
        d = dict(d)
        markets = _markets(db, d["id"], now_ts, bars)
        devs = _developments(db, d["id"], since)
        imp = [x for x in devs if important(x)]
        actual = [
            x for x in devs if x.get("event_type") == "actual_event" and important(x)
        ]
        latest_event = actual[0] if actual else None
        kind = PHYSICAL.get(d.get("slug") or "")
        physical = physical_reading(kind[0], kind[1], ctx) if kind else None
        wti_move = (
            bars.move(latest_event["occurred_at"]) if bars and latest_event else None
        )
        expectation = expectations.get(d["id"])
        rows.append(
            {
                "id": d["id"],
                "name": d["name"],
                "category": d["category"],
                "direction": d["direction"],
                "status": d["status"],
                "expectation": {"markets": markets, "manual": expectation},
                "reality": {
                    "status": d["status"],
                    "developments_90d": len(devs),
                    "important_90d": len(imp),
                    "latest_event": {
                        k: latest_event.get(k)
                        for k in (
                            "id",
                            "summary",
                            "occurred_at",
                            "verification",
                            "physical",
                            "physical_claimed",
                            "report_count",
                            "direction",
                            "source_url",
                        )
                    }
                    if latest_event
                    else None,
                    "physical_hermes": any(x.get("physical") for x in devs),
                    "physical": physical,
                },
                "pricing": {"event_move": wti_move},
                "evidence": _evidence(
                    markets, expectation, latest_event, len(imp), physical, wti_move
                ),
                "has_evidence": bool(markets or devs or expectation),
            }
        )
    rows.sort(key=lambda r: (not r["has_evidence"], r["category"], r["name"]))
    return rows


def overview(db, root, now=None):
    bars = market_context.load_bars(root)
    ctx = {
        "hormuz": market_context.hormuz(root),
        "inventories": market_context.inventories(root),
    }
    curve = market_context.wti_curve(bars)
    return {
        "drivers": driver_rows(db, root, now=now, bars=bars, ctx=ctx),
        "wti": curve,
        "hormuz": ctx["hormuz"],
        "prices_through": bars.through if bars else None,
        "note": "Evidence only: observed odds, events, physical data and price moves. Not a priced-in percentage.",
    }


# ------------------------------------------------------------------ chart
def chart_markets(db, limit=40):
    """Markets offered for the WTI comparison chart: approved driver links first, then the most traded relevant ones."""
    if not _columns(db, "pm_markets"):
        return []
    approved = set()
    if _columns(db, "pm_driver_mappings"):
        approved = {
            r[0]
            for r in db.execute(
                "SELECT market_id FROM pm_driver_mappings WHERE status = 'approved'"
            )
        }
    marks = ",".join("?" * len(CHART_CATEGORIES))
    rows = db.execute(
        f"""SELECT id, question, deadline, closed, category, volume, token_ids FROM pm_markets
                          WHERE relevance > 0 AND (category IN ({marks}) OR id IN (SELECT market_id FROM pm_driver_mappings
                                                                                WHERE status = 'approved'))
                          ORDER BY volume DESC""",
        CHART_CATEGORIES,
    ).fetchall()
    out = []
    for r in rows:
        tokens = json.loads(r["token_ids"] or "[]")
        if (
            not tokens
            or not db.execute(
                "SELECT 1 FROM pm_price_history WHERE token_id = ? LIMIT 1 OFFSET 9",
                (tokens[0],),
            ).fetchone()
        ):
            continue
        out.append(
            {
                "id": r["id"],
                "question": r["question"],
                "deadline": r["deadline"],
                "closed": bool(r["closed"]),
                "category": r["category"],
                "volume": r["volume"],
                "approved": r["id"] in approved,
            }
        )
    out.sort(key=lambda m: (not m["approved"], m["closed"], -(m["volume"] or 0)))
    return out[:limit]


def _downsample(points, limit):
    if len(points) <= limit:
        return points
    t0, t1 = points[0][0], points[-1][0]
    step = (t1 - t0) / limit or 1
    out = {}
    for t, p in points:
        out[int((t - t0) // step)] = (t, p)  # last point in each bucket
    return list(out.values())


def chart(db, root, market_id, days=90, max_markers=12, now=None):
    m = db.execute(
        "SELECT id, question, deadline, closed, resolved_outcome, outcomes, url FROM pm_markets WHERE id = ?",
        (market_id,),
    ).fetchone()
    if m is None:
        return None
    token = _first_token(db, market_id)
    last = (
        db.execute(
            "SELECT MAX(t) FROM pm_price_history WHERE token_id = ?", (token,)
        ).fetchone()[0]
        if token
        else None
    )
    end_ts = int((now or datetime.now(timezone.utc)).timestamp())
    end_ts = min(end_ts, last) if last and m["closed"] else end_ts
    start_ts = end_ts - days * DAY
    points = (
        [
            (r[0], r[1])
            for r in db.execute(
                "SELECT t, p FROM pm_price_history WHERE token_id = ? AND t >= ? AND t <= ? ORDER BY t",
                (token, start_ts, end_ts),
            )
        ]
        if token
        else []
    )
    start_day, end_day = _date_of(start_ts), _date_of(end_ts)
    bars = market_context.load_bars(root, days=days + 30)
    wti = [
        w for w in market_context.front_series(bars, start_day) if w["date"] <= end_day
    ]

    linked = set()
    if _columns(db, "pm_driver_mappings"):
        linked = {
            r[0]
            for r in db.execute(
                "SELECT driver_id FROM pm_driver_mappings WHERE market_id = ? AND status != 'rejected'",
                (market_id,),
            )
        }
    markers = []
    if developments_ready(db):
        devs = [
            supply_view(dict(r))
            for r in db.execute(
                """SELECT e.*, d.name AS driver FROM driver_events e JOIN drivers d ON d.id = e.driver_id
                                               WHERE e.origin = 'hermes' AND e.occurred_at >= ? AND e.occurred_at <= ?""",
                (start_day, end_day + "T23:59:59Z"),
            )
        ]
        devs = [x for x in devs if important(x)]
        devs.sort(
            key=lambda x: (
                x["driver_id"] in linked,
                bool(x.get("physical")),
                x.get("verification") == "corroborated",
                x.get("report_count") or 1,
            ),
            reverse=True,
        )
        chosen = sorted(devs[:max_markers], key=lambda x: x["occurred_at"])
        for i, x in enumerate(chosen, 1):
            markers.append(
                {
                    "n": i,
                    "at": x["occurred_at"],
                    "session": trade_date(x["occurred_at"]),
                    "summary": x["summary"],
                    "driver": x["driver"],
                    "direction": x.get("direction"),
                    "linked": x["driver_id"] in linked,
                    "physical": bool(x.get("physical")),
                    "corroborated": x.get("verification") == "corroborated",
                    "reports": x.get("report_count") or 1,
                    "source_url": x.get("source_url"),
                }
            )
        total_important = len(devs)
    else:
        total_important = 0
    outcomes = json.loads(m["outcomes"] or "[]")
    return {
        "market": {
            "id": m["id"],
            "question": m["question"],
            "deadline": m["deadline"],
            "closed": bool(m["closed"]),
            "resolved_outcome": m["resolved_outcome"],
            "outcome": outcomes[0] if outcomes else None,
            "url": m["url"],
        },
        "from": start_day,
        "to": end_day,
        "days": days,
        "probability": [
            {"t": t, "p": round(p, 4)} for t, p in _downsample(points, 400)
        ],
        "wti": wti,
        "markers": markers,
        "markers_total": total_important,
    }
