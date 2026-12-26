"""Manual scenario table: probabilities and WTI price ranges per horizon date, checked and summarized.

Mutually exclusive scenarios (``exclusive = 1``) must sum to 100%; each one with a non-zero probability needs a WTI
range. The probability-weighted WTI price uses range midpoints. It is compared with the CL contract still trading on
the horizon date (latest settlement), giving the expected change and the probability-weighted upside and downside.
Everything here is arithmetic on the user's own inputs: no model, no forecast, no recommendation.
"""

from datetime import date, datetime, timedelta, timezone
import json
import re

from . import market_context, vocabulary
from .store import SEED_SCENARIOS

SUM_TOLERANCE = 0.05
MAX_SCENARIOS = 12
PRICE_MIN, PRICE_MAX = 1.0, 500.0
DIRECTIONS = ("bullish", "bearish", "neutral")

# Registry drivers whose Polymarket markets and evidence are shown as reference beside each seeded scenario.
SCENARIO_DRIVERS = {
    "full_deescalation": (
        "us_iran_peace_agreement",
        "us_iran_ceasefire",
        "hormuz_normalization",
    ),
    "ceasefire_disrupted": (
        "us_iran_ceasefire",
        "hormuz_normalization",
        "oil_infrastructure_damage",
    ),
    "status_quo": ("iran_exports_blockade", "hormuz_normalization"),
    "military_escalation": (
        "us_iran_military_escalation",
        "us_iran_regime_change",
        "tanker_attacks",
    ),
    "regional_disruption": (
        "oil_infrastructure_damage",
        "tanker_attacks",
        "iran_exports_blockade",
    ),
}


class ScenarioError(ValueError):
    pass


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def ready(db):
    return "slug" in _columns(db, "scenarios") and bool(
        _columns(db, "scenario_horizons")
    )


def _number(value, name, low, high):
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ScenarioError(f"{name} must be a number")
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ScenarioError(f"{name} must be a number")
    if n != n or not low <= n <= high:
        raise ScenarioError(f"{name} must be within {low:g}..{high:g}")
    return round(n, 2)


def _text(value, name, limit, required=False):
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ScenarioError(f"{name} is required")
        return None
    if not isinstance(value, str) or len(value) > limit:
        raise ScenarioError(f"{name} must be text of at most {limit} characters")
    return value.strip()


def parse_horizon(value, today=None):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ScenarioError("horizon must be a date (YYYY-MM-DD)")
    try:
        d = date.fromisoformat(value)
    except ValueError:
        raise ScenarioError("horizon must be a valid date")
    today = today or date.today()
    if d <= today:
        raise ScenarioError("horizon must be in the future")
    if d > today + timedelta(days=3 * 366):
        raise ScenarioError("horizon must be within three years")
    return value


def validate(items):
    """Normalize scenario rows; raise ScenarioError listing what is wrong. Returns the cleaned rows."""
    if not isinstance(items, list) or not items:
        raise ScenarioError("items must be a non-empty list")
    if len(items) > MAX_SCENARIOS:
        raise ScenarioError(f"At most {MAX_SCENARIOS} scenarios")
    rows, errors = [], []
    for i, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ScenarioError(f"Row {i} must be an object")
        try:
            row = {
                "id": int(item["id"]) if item.get("id") not in (None, "") else None,
                "slug": _text(item.get("slug"), f"Row {i} slug", 40),
                "title": _text(item.get("title"), f"Row {i} title", 120, required=True),
                "description": _text(
                    item.get("description"), f"Row {i} description", 500
                )
                or "",
                "direction": item.get("direction") or "neutral",
                "exclusive": bool(item.get("exclusive", True)),
                "active": bool(item.get("active", True)),
                "probability_pct": _number(
                    item.get("probability_pct"), f"Row {i} probability", 0, 100
                ),
                "wti_low": _number(
                    item.get("wti_low"), f"Row {i} WTI low", PRICE_MIN, PRICE_MAX
                ),
                "wti_high": _number(
                    item.get("wti_high"), f"Row {i} WTI high", PRICE_MIN, PRICE_MAX
                ),
                "note": _text(item.get("note"), f"Row {i} note", 300),
            }
        except (TypeError, ValueError) as e:
            raise ScenarioError(
                str(e) if isinstance(e, ScenarioError) else f"Row {i} id is invalid"
            )
        if row["direction"] not in DIRECTIONS:
            raise ScenarioError(
                f"Row {i} direction must be one of {', '.join(DIRECTIONS)}"
            )
        rows.append(row)
    for i, row in enumerate(rows, 1):
        if not row["active"]:
            continue
        low, high = row["wti_low"], row["wti_high"]
        if (low is None) != (high is None):
            errors.append(f"{row['title']}: enter both WTI low and high")
        elif low is not None and low > high:
            errors.append(f"{row['title']}: WTI low is above WTI high")
        if row["exclusive"]:
            if row["probability_pct"] is None:
                errors.append(f"{row['title']}: probability is required")
            elif row["probability_pct"] > 0 and low is None:
                errors.append(
                    f"{row['title']}: a WTI range is required when the probability is above 0"
                )
    exclusive = [r for r in rows if r["active"] and r["exclusive"]]
    if len(exclusive) < 2:
        errors.append("At least two mutually exclusive scenarios are needed")
    total = sum(r["probability_pct"] or 0 for r in exclusive)
    if exclusive and abs(total - 100) > SUM_TOLERANCE:
        errors.append(f"Mutually exclusive probabilities sum to {total:g}%, not 100%")
    if errors:
        raise ScenarioError("; ".join(errors))
    return rows


def summarize(rows, reference_price=None):
    """Probability-weighted WTI and its distance from the reference futures price. None when inputs are incomplete."""
    exclusive = [r for r in rows if r.get("active", True) and r.get("exclusive", True)]
    if not exclusive or any(r.get("probability_pct") is None for r in exclusive):
        return None
    total = sum(r["probability_pct"] for r in exclusive)
    if abs(total - 100) > SUM_TOLERANCE:
        return None
    weighted = [r for r in exclusive if r["probability_pct"] > 0]
    if any(r.get("wti_low") is None or r.get("wti_high") is None for r in weighted):
        return None
    w = lambda r: r["probability_pct"] / total
    mid = lambda r: (r["wti_low"] + r["wti_high"]) / 2
    out = {
        "probability_total": round(total, 2),
        "weighted_price": round(sum(w(r) * mid(r) for r in weighted), 2),
        "weighted_low": round(sum(w(r) * r["wti_low"] for r in weighted), 2),
        "weighted_high": round(sum(w(r) * r["wti_high"] for r in weighted), 2),
        "range_low": min(r["wti_low"] for r in weighted),
        "range_high": max(r["wti_high"] for r in weighted),
        "reference_price": reference_price,
    }
    if reference_price:
        ref = reference_price
        out.update(
            expected_change=round(out["weighted_price"] - ref, 2),
            expected_change_pct=round((out["weighted_price"] / ref - 1) * 100, 2),
            weighted_upside=round(
                sum(w(r) * max(mid(r) - ref, 0) for r in weighted), 2
            ),
            weighted_downside=round(
                sum(w(r) * min(mid(r) - ref, 0) for r in weighted), 2
            ),
            probability_above=round(
                sum(r["probability_pct"] for r in weighted if mid(r) > ref), 2
            ),
            probability_below=round(
                sum(r["probability_pct"] for r in weighted if mid(r) < ref), 2
            ),
            max_upside=round(out["range_high"] - ref, 2),
            max_downside=round(out["range_low"] - ref, 2),
        )
    return out


# ------------------------------------------------------------------ read model
def _seed_rows():
    return [
        {
            "id": None,
            "slug": slug,
            "title": title,
            "description": description,
            "direction": direction,
            "exclusive": True,
            "active": True,
            "sort_order": order,
        }
        for order, (slug, title, direction, description) in enumerate(SEED_SCENARIOS, 1)
    ]


def _definitions(db):
    if not ready(db):
        return _seed_rows()
    rows = db.execute("""SELECT id, slug, title, description, direction, exclusive, active, sort_order FROM scenarios
                         WHERE active = 1 AND (slug IS NOT NULL OR sort_order > 0) ORDER BY sort_order, id""").fetchall()
    return [
        {**dict(r), "exclusive": bool(r["exclusive"]), "active": bool(r["active"])}
        for r in rows
    ] or _seed_rows()


def horizons(db):
    if not ready(db):
        return []
    return [
        dict(r)
        for r in db.execute("""
        SELECT h.id, h.horizon_date, h.note, h.updated_at,
               (SELECT COUNT(*) FROM scenario_revisions v WHERE v.horizon_id = h.id) AS revisions
        FROM scenario_horizons h ORDER BY h.horizon_date""")
    ]


def default_horizon(db, today=None):
    """The nearest saved future horizon, else the end of the month about 30 days ahead."""
    today = today or date.today()
    future = [
        h["horizon_date"] for h in horizons(db) if h["horizon_date"] > today.isoformat()
    ]
    if future:
        return future[0]
    d = today + timedelta(days=30)
    next_month = date(d.year + d.month // 12, d.month % 12 + 1, 1)
    return (next_month - timedelta(days=1)).isoformat()


def _reference_markets(db, now_ts):
    """Approved Polymarket markets per driver slug (display only; never combined into scenario probabilities)."""
    from .catalysts import market_snapshot

    if not _columns(db, "pm_driver_mappings"):
        return {}
    out = {}
    excluded = (
        "p.scenario_reference = 0"
        if "scenario_reference" in _columns(db, "pm_driver_mappings")
        else "0"
    )
    for r in db.execute(f"""SELECT d.slug, p.market_id, {excluded} AS excluded FROM pm_driver_mappings p
                            JOIN drivers d ON d.id = p.driver_id WHERE p.status = 'approved' ORDER BY p.id"""):
        if r["excluded"]:
            continue  # a person excluded this market from scenario reference odds (it stays on Drivers / Polymarket)
        snap = market_snapshot(db, r["market_id"], now_ts)
        # Poor-quality (illiquid, stale, wide-spread) markets are not shown as scenario reference odds; they stay on the
        # Drivers and Polymarket pages.
        if snap and not snap["closed"] and snap["quality"] != "poor":
            out.setdefault(r["slug"], []).append(
                {
                    k: snap[k]
                    for k in (
                        "market_id",
                        "question",
                        "deadline",
                        "probability",
                        "change_7d",
                        "quality",
                        "url",
                    )
                }
            )
    return out


def view(db, root, horizon=None, today=None, now=None):
    horizon = horizon or default_horizon(db, today)
    defs = _definitions(db)
    h = None
    if ready(db):
        h = db.execute(
            "SELECT * FROM scenario_horizons WHERE horizon_date = ?", (horizon,)
        ).fetchone()
    estimates = {}
    if h:
        estimates = {
            r["scenario_id"]: dict(r)
            for r in db.execute(
                "SELECT * FROM scenario_estimates WHERE horizon_id = ?", (h["id"],)
            )
        }
    now_ts = int((now or datetime.now(timezone.utc)).timestamp())
    markets = _reference_markets(db, now_ts)
    rows = []
    for d in defs:
        e = estimates.get(d["id"], {})
        drivers = SCENARIO_DRIVERS.get(d.get("slug") or "", ())
        rows.append(
            {
                **d,
                "probability_pct": e.get("probability_pct"),
                "wti_low": e.get("wti_low"),
                "wti_high": e.get("wti_high"),
                "note": e.get("note"),
                "drivers": [vocabulary.NAMES[s] for s in drivers],
                "markets": list(
                    {
                        m["market_id"]: m
                        for name in drivers
                        for m in markets.get(name, [])
                    }.values()
                )[:2],
            }
        )
    ctx = market_context.context(root, horizon)
    ref = ctx.get("reference")
    summary = summarize(rows, ref["close"] if ref else None)
    revisions = []
    if h:
        revisions = [
            {**dict(r), "estimates": None}
            for r in db.execute(
                """SELECT id, saved_at, reference_contract, reference_session, reference_price, weighted_price
               FROM scenario_revisions WHERE horizon_id = ? ORDER BY saved_at DESC LIMIT 10""",
                (h["id"],),
            )
        ]
    today_iso = (today or date.today()).isoformat()
    return {
        "horizon": horizon,
        "horizon_saved": bool(h),
        "horizon_past": horizon <= today_iso,
        "horizon_note": h["note"] if h else None,
        "saved_at": h["updated_at"] if h else None,
        "horizons": horizons(db),
        "scenarios": rows,
        "summary": summary,
        "context": ctx,
        "revisions": revisions,
        "count": len(rows),
    }


# ------------------------------------------------------------------ write
def save(db, root, horizon, items, note=None, today=None):
    """Replace the estimates for one horizon (the DB must be opened writable, i.e. migrated and seeded)."""
    horizon = parse_horizon(horizon, today)
    note = _text(note, "note", 300)
    rows = validate(items)
    now = _now()
    seeded = {
        r["slug"]: r["id"]
        for r in db.execute("SELECT id, slug FROM scenarios WHERE slug IS NOT NULL")
    }
    known = {r["id"] for r in db.execute("SELECT id FROM scenarios")}
    ref = market_context.reference_contract(
        market_context.wti_curve(market_context.load_bars(root)), horizon
    )
    with db:
        h = db.execute(
            "SELECT id FROM scenario_horizons WHERE horizon_date = ?", (horizon,)
        ).fetchone()
        if h:
            horizon_id = h["id"]
            db.execute(
                "UPDATE scenario_horizons SET note = ?, updated_at = ? WHERE id = ?",
                (note, now, horizon_id),
            )
        else:
            horizon_id = db.execute(
                "INSERT INTO scenario_horizons (horizon_date, note, created_at, updated_at) VALUES (?,?,?,?) RETURNING id",
                (horizon, note, now, now),
            ).fetchone()[0]
        saved = []
        for order, row in enumerate(rows, 1):
            if row["id"] is not None and row["id"] not in known:
                raise ScenarioError(f"Scenario not found: {row['id']}")
            sid = (
                row["id"]
                if row["id"] is not None
                else seeded.get(row["slug"])
                if row["slug"]
                else None
            )
            if sid is None:
                sid = db.execute(
                    """INSERT INTO scenarios (title, description, horizon, direction, created_at, updated_at, active,
                                    sort_order, exclusive) VALUES (?,?, 'swing', ?,?,?,?,?,?) RETURNING id""",
                    (
                        row["title"],
                        row["description"],
                        row["direction"],
                        now,
                        now,
                        int(row["active"]),
                        order,
                        int(row["exclusive"]),
                    ),
                ).fetchone()[0]
            else:
                db.execute(
                    """UPDATE scenarios SET title = ?, description = ?, direction = ?, active = ?, sort_order = ?,
                              exclusive = ?, updated_at = ? WHERE id = ?""",
                    (
                        row["title"],
                        row["description"],
                        row["direction"],
                        int(row["active"]),
                        order,
                        int(row["exclusive"]),
                        now,
                        sid,
                    ),
                )
            if row["active"]:
                db.execute(
                    """INSERT INTO scenario_estimates (horizon_id, scenario_id, probability_pct, wti_low, wti_high, note, updated_at)
                              VALUES (?,?,?,?,?,?,?) ON CONFLICT (horizon_id, scenario_id) DO UPDATE SET
                              probability_pct = excluded.probability_pct, wti_low = excluded.wti_low,
                              wti_high = excluded.wti_high, note = excluded.note, updated_at = excluded.updated_at""",
                    (
                        horizon_id,
                        sid,
                        row["probability_pct"],
                        row["wti_low"],
                        row["wti_high"],
                        row["note"],
                        now,
                    ),
                )
            else:
                db.execute(
                    "DELETE FROM scenario_estimates WHERE horizon_id = ? AND scenario_id = ?",
                    (horizon_id, sid),
                )
            saved.append({**row, "id": sid})
        summary = summarize(
            [r for r in saved if r["active"]], ref["close"] if ref else None
        )
        db.execute(
            """INSERT INTO scenario_revisions (horizon_id, saved_at, reference_contract, reference_session,
                      reference_price, weighted_price, estimates) VALUES (?,?,?,?,?,?,?)""",
            (
                horizon_id,
                now,
                ref and ref["contract"],
                ref and ref["session"],
                ref and ref["close"],
                summary and summary["weighted_price"],
                json.dumps(saved),
            ),
        )
    return {"horizon": horizon, "saved_at": now, "summary": summary}


def save_driver_expectation(
    db,
    driver_id,
    probability_pct=None,
    horizon_date=None,
    assumption=None,
    source="manual",
    today=None,
):
    """Set (or clear, when every field is empty) the manual expectation for one driver."""
    if (
        db.execute("SELECT 1 FROM drivers WHERE id = ?", (driver_id,)).fetchone()
        is None
    ):
        return None
    probability = _number(probability_pct, "probability", 0, 100)
    text = _text(assumption, "assumption", 500)
    if source not in ("manual", "forecast"):
        raise ScenarioError("source must be manual or forecast")
    if horizon_date not in (None, ""):
        if not isinstance(horizon_date, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}", horizon_date
        ):
            raise ScenarioError("horizon_date must be YYYY-MM-DD")
        date.fromisoformat(horizon_date)
    else:
        horizon_date = None
    with db:
        if probability is None and text is None:
            db.execute(
                "DELETE FROM driver_expectations WHERE driver_id = ?", (driver_id,)
            )
            return {"driver_id": driver_id, "cleared": True}
        db.execute(
            """INSERT INTO driver_expectations (driver_id, probability_pct, horizon_date, assumption, source, updated_at)
                      VALUES (?,?,?,?,?,?) ON CONFLICT (driver_id) DO UPDATE SET probability_pct = excluded.probability_pct,
                      horizon_date = excluded.horizon_date, assumption = excluded.assumption, source = excluded.source,
                      updated_at = excluded.updated_at""",
            (driver_id, probability, horizon_date, text, source, _now()),
        )
    return {
        "driver_id": driver_id,
        "probability_pct": probability,
        "horizon_date": horizon_date,
        "assumption": text,
        "source": source,
    }
