"""Compact per-driver summary for the Drivers table: expectation, trend, reality, status and evidence date.

Three kinds of information are kept apart and never merged:

- ``expectation`` (observed): the primary approved Polymarket market (open, not poor quality, not excluded from
  scenario reference odds, nearest deadline still ahead) with its 7-day and 30-day probability change. Poor-quality and
  excluded markets are never the primary probability; they are counted as contextual. Drivers without an eligible
  market have none.
- ``reality`` (observed): the latest meaningful Hermes development and the driver's physical series, read with the same
  readers Scenarios uses (EIA weekly stocks / production via ``market_context``). Hormuz-linked drivers use the Gulf
  Flows page's own cross-check and quality flags, passed in by the server (``gulf``): Saudi exports reported by JODI
  are shown for the months they cover, and current crude flows stay unknown while only an AIS vessel count is available
  (a near-normal count shows visible shipping activity, not crude volumes).
- ``manual``: what a person entered (registry status / expectation / priced-in, driver_expectations). Shown beside,
  never used to compute the observed status.

The observed ``status`` comes from evidence only (market resolution, developments in the driver's direction,
physical data). WTI price moves are never used for status, and ``priced_in`` is ``unknown`` unless a person set it.
"""

from datetime import datetime, timedelta, timezone

from . import expectations, market_context
from .development_evidence import important

RECENT_DAYS = 30
SEED_STATUS = "expected"  # every driver is seeded with it; it is not an assessment until someone changes it
STATUSES = (
    "expected",
    "developing",
    "partially_realized",
    "realized",
    "failed",
    "unknown",
)
# Physical "level" series: the 4-week change sign that means the driver is playing out.
LEVEL_SIGN = {
    "commercial_inventories": 1,
    "global_supply_glut": 1,
    "us_production": 1,
    "spr_depletion": -1,
}
# Gulf Flows entities whose quality flags qualify Hormuz-linked drivers: the strait itself (AIS undercoverage) and Yanbu.
HORMUZ_ENTITIES = ("chokepoint6", "saudi_red_sea", "gulf_plus_yanbu")


def _day(iso):
    return (iso or "")[:10] or None


def _event_day(dev):
    return _day(dev.get("last_reported_at") or dev.get("occurred_at"))


def _signed(v, digits=1):
    return f"{'+' if v > 0 else ''}{v:.{digits}f}"


def aligned(driver_direction, dev_direction):
    """A development plays the driver out unless both directions are known and opposite."""
    if driver_direction not in ("bullish", "bearish") or dev_direction not in (
        "bullish",
        "bearish",
    ):
        return True
    return driver_direction == dev_direction


# ------------------------------------------------------------------ expectation
def eligible(m):
    """May this approved market serve as a probability (not poor quality, not excluded from scenario reference odds)?"""
    return m.get("quality") != "poor" and not m.get("excluded")


def primary_market(markets, now_iso):
    """Open, eligible, nearest deadline still ahead. Poor-quality or excluded markets never become primary."""
    ahead = [
        m
        for m in markets
        if not m["closed"]
        and m.get("probability") is not None
        and eligible(m)
        and (not m.get("deadline") or m["deadline"] > now_iso)
    ]
    return min(ahead, key=lambda m: m.get("deadline") or "9999") if ahead else None


def contextual_count(markets):
    """Open approved markets shown for context only (poor quality or excluded from scenario reference odds)."""
    return sum(1 for m in markets if not m["closed"] and not eligible(m))


def _expectation(markets, now_iso):
    m = primary_market(markets, now_iso)
    if not m:
        return None
    open_count = sum(1 for x in markets if not x["closed"] and eligible(x))
    return {
        "market_id": m["market_id"],
        "question": m["question"],
        "url": m.get("url"),
        "probability": m["probability"],
        "deadline": m.get("deadline"),
        "change_7d": m.get("change_7d"),
        "change_30d": m.get("change_30d"),
        "quality": m.get("quality"),
        "other_open": max(open_count - 1, 0),
    }


# ------------------------------------------------------------------ physical readings
def _latest_jodi(cross):
    months = [
        m
        for m in (cross or {}).get("months") or []
        if isinstance(m, dict) and isinstance(m.get("jodiPct"), (int, float))
    ]
    return max(months, key=lambda m: m.get("month") or "") if months else None


def gulf_flows_reading(h, gulf, mode):
    """Hormuz-linked reality: JODI-reported Saudi export recovery (dated) kept apart from current crude flows, which stay
    unknown: an AIS vessel count, even near normal, shows visible shipping activity, not crude volumes. Reuses the Gulf
    Flows cross-check and quality flags as given; computes none of its own."""
    parts, as_of = [], None
    gulf = gulf if isinstance(gulf, dict) else {}
    jodi = _latest_jodi(gulf.get("crossCheck"))
    if jodi:
        line = f"Saudi crude exports (JODI) {jodi['jodiPct']:.0f}% of pre-disruption normal in {jodi['month']}"
        if isinstance(jodi.get("partnerPct"), (int, float)):
            line += f" (partner-reported imports {jodi['partnerPct']:.0f}%)"
        parts.append(line + "; later months not reported yet")
        as_of = jodi["month"]
    if h.get("error") or h.get("tankers_7d_yoy_pct") is None:
        parts.append("Current flows: unknown (Hormuz transits unavailable)")
        confirmed = None
    else:
        ais = (
            f"PortWatch Hormuz AIS tankers {h['tankers_7d']:.1f}/day vs {h['tankers_7d_prior_year']:.1f} a year earlier "
            f"({_signed(h['tankers_7d_yoy_pct'], 0)}%, {h['date']}; vessel count, not volume)"
        )
        if h.get("state") == "near_normal":
            parts.append(
                f"Current crude flows: unknown. Visible tanker activity near normal (shipping may be recovering): "
                f"{ais}; an AIS count alone cannot confirm crude flow normalization"
            )
        else:
            parts.append(
                f"Current crude flows: unknown. {ais} cannot establish crude flows"
            )
        confirmed = None
        as_of = h["date"]
    flags = [
        f
        for f in gulf.get("flags") or []
        if isinstance(f, dict)
        and f.get("entityId") in HORMUZ_ENTITIES
        and not f.get("inherited")
    ]
    warnings = [f"Gulf Flows: {f.get('detail')}" for f in flags if f.get("detail")]
    if gulf.get("error"):
        warnings.append(f"Gulf Flows unavailable: {gulf['error']}")
    near = h.get("state") == "near_normal" and not h.get("error")
    current = "current crude flows unknown" + (
        " (AIS shipping activity near normal)" if near else ""
    )
    short = parts[-1] if not jodi else f"{parts[0].split(';')[0]}; {current}"
    return {
        "kind": "hormuz",
        "text": ". ".join(parts),
        "short": short,
        "warnings": warnings,
        "confirmed": confirmed,
        "as_of": as_of,
        "saudi_month": jodi["month"] if jodi else None,
    }


def physical(slug, ctx, gulf):
    spec = expectations.PHYSICAL.get(slug or "")
    if not spec:
        return None
    kind, mode = spec
    if kind == "hormuz":
        return gulf_flows_reading(ctx["hormuz"], gulf, mode)
    reading = expectations.physical_reading(kind, mode, ctx)
    s = ctx["inventories"].get(kind) or {}
    reading.update(short=reading["text"], warnings=[], change_4w=s.get("change_4w"))
    return reading


# ------------------------------------------------------------------ observed status
def observed_status(driver, markets, devs, phys, now):
    """(status, basis) from evidence only. WTI moves are never an input."""
    since = (now - timedelta(days=RECENT_DAYS)).date().isoformat()
    direction = driver["direction"]
    # Excluded (contextual) markets never decide the status; a resolution is a fact, so quality does not matter there.
    markets = [m for m in markets if not m.get("excluded")]
    resolved = [m for m in markets if m["closed"] and m.get("resolved_outcome")]
    yes = [m for m in resolved if str(m["resolved_outcome"]).lower() == "yes"]
    if yes:
        return "realized", f"Polymarket resolved Yes: {yes[0]['question']}"
    if resolved and len(resolved) == len(markets):
        last = max(resolved, key=lambda m: m.get("deadline") or "")
        return (
            "failed",
            f"Every mapped market resolved; latest deadline resolved {last['resolved_outcome']}: {last['question']}",
        )
    if phys and phys.get("confirmed") is True:
        return "partially_realized", f"Physical data confirms it: {phys.get('short')}"
    recent = [
        d
        for d in devs
        if (_event_day(d) or "") >= since
        and d.get("event_type") == "actual_event"
        and important(d)
    ]
    with_ = [d for d in recent if aligned(direction, d.get("direction"))]
    against = len(recent) - len(with_)
    # ``physical`` is set only for a corroborated development (drivers_view.supply_view); a single unverified claim of a
    # supply effect (e.g. one report of a tanker attack) keeps the driver at developing, not partially realized.
    if any(d.get("physical") for d in with_):
        return (
            "partially_realized",
            f"{len(with_)} corroborated/repeated event(s) in {RECENT_DAYS} d, physical supply effect confirmed by corroborated reports",
        )
    if with_:
        return (
            "developing",
            f"{len(with_)} corroborated/repeated event(s) in the driver's direction in {RECENT_DAYS} d",
        )
    sign = LEVEL_SIGN.get(driver.get("slug") or "")
    change = (phys or {}).get("change_4w")
    if sign and isinstance(change, (int, float)) and change * sign > 0:
        return "developing", f"{phys['short']}: 4-week change in the driver's direction"
    tail = f"; {against} recent event(s) ran against it" if against else ""
    if any(not m["closed"] and eligible(m) for m in markets):
        return (
            "expected",
            f"Open Polymarket market, no confirming event in {RECENT_DAYS} d{tail}",
        )
    if sign and isinstance(change, (int, float)):
        return (
            "unknown",
            f"{phys['short']}: 4-week change not in the driver's direction{tail}",
        )
    if phys and phys.get("as_of"):
        return "unknown", f"Physical data does not confirm or rule out the driver{tail}"
    return "unknown", f"No market, physical series or confirming event{tail}"


# ------------------------------------------------------------------ manual
def manual(driver, expectation_row):
    out = {}
    if driver.get("status") and driver["status"] != SEED_STATUS:
        out["status"] = driver["status"]
    if driver.get("expectation") not in (None, "", "unknown"):
        out["expectation"] = driver["expectation"]
    if driver.get("priced_in") not in (None, "", "unknown"):
        out["priced_in"] = driver["priced_in"]
    if driver.get("priced_in_note"):
        out["priced_in_note"] = driver["priced_in_note"]
    if driver.get("latest_evidence"):
        out["note"] = driver["latest_evidence"]
    if expectation_row:
        out["estimate"] = {
            k: expectation_row.get(k)
            for k in (
                "probability_pct",
                "horizon_date",
                "assumption",
                "source",
                "updated_at",
            )
        }
    return out or None


# ------------------------------------------------------------------ bundle
def context(root):
    return {
        "hormuz": market_context.hormuz(root),
        "inventories": market_context.inventories(root),
    }


def expectation_rows(db):
    cols = {r[1] for r in db.execute("PRAGMA table_info(driver_expectations)")}
    return (
        {
            r["driver_id"]: dict(r)
            for r in db.execute("SELECT * FROM driver_expectations")
        }
        if cols
        else {}
    )


def summarize(db, driver, devs, latest, ctx, gulf, manual_rows, now=None):
    now = now or datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    markets = expectations._markets(db, driver["id"], int(now.timestamp()), None)
    phys = physical(driver.get("slug"), ctx, gulf)
    status, basis = observed_status(driver, markets, devs, phys, now)
    expectation = _expectation(markets, now_iso)
    event = None
    if latest:
        event = {
            "id": latest["id"],
            "summary": latest["summary"],
            "date": _event_day(latest),
            "direction": latest.get("direction"),
            "origin": latest.get("origin"),
            "against": not aligned(driver["direction"], latest.get("direction")),
            "verification": latest.get("verification"),
            "physical": bool(latest.get("physical")),
            "physical_claimed": bool(latest.get("physical_claimed")),
        }
    m = manual(driver, manual_rows.get(driver["id"]))
    dates = {
        "event": event["date"] if event else None,
        "physical": (phys or {}).get("as_of"),
        "expectation": None,
    }
    if expectation:
        snap = next(
            (x for x in markets if x["market_id"] == expectation["market_id"]), {}
        )
        dates["expectation"] = (snap.get("window") or {}).get("to")
    known = [v for v in (dates["event"], dates["physical"]) if v]
    return {
        "expectation": expectation,
        "contextual_markets": contextual_count(markets),
        "reality": {"event": event, "physical": phys},
        "status": status,
        "status_basis": basis,
        "priced_in": (m or {}).get("priced_in", "unknown"),
        "priced_in_source": "manual" if (m or {}).get("priced_in") else None,
        "manual": m,
        "as_of": max(known) if known else dates["expectation"],
        "dates": dates,
    }
