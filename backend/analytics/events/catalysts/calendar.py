"""Events & Catalysts calendar: every upcoming release the app can state a date for, plus recent releases.
Each source loads independently; a failing one is reported under `errors` and the rest of
the calendar still renders. Nothing is filled in when a source is missing.
"""

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

from ..presentation import display_status
from ..store import ROOT
from . import schedule
from .importance import Evidence, LEVELS
from .prices import Sessions


def load_config(root=ROOT):
    return json.loads((Path(root) / "config/catalysts.json").read_text())


class Context:
    """Shared inputs for one request: configs, event store, sessions and lazily computed evidence."""

    def __init__(self, store, now, root=ROOT, cfg=None):
        self.root, self.store, self.now = Path(root), store, now
        self.cfg = cfg or load_config(root)
        self.types = self.cfg["types"]
        self.sessions = Sessions.load(root, self.cfg.get("prices"))
        self.evidence = Evidence(root, store, self.sessions, self.cfg)
        self.manual = schedule.manual_entries(self.types, self.cfg.get("manual_events"))

    def importance(self, type_name):
        e = self.evidence.for_type(type_name)
        return dict(level=e["level"], basis=e["basis"], reason=e["reason"])


def _parse(text):
    return None if not text else datetime.fromisoformat(text.replace("Z", "+00:00"))


def wpsr_items(ctx, horizon):
    cfg = ctx.types["eia_wpsr"]
    rows = ctx.store.db.execute(
        "SELECT * FROM events WHERE event_type='eia_wpsr' AND status='scheduled' AND scheduled_at<=? "
        "ORDER BY scheduled_at",
        (schedule.iso(horizon),),
    ).fetchall()
    items = []
    for row in rows:
        consensus = ctx.store.db.execute(
            "SELECT COUNT(*) FROM event_metrics WHERE event_id=? AND expected IS NOT NULL",
            (row["id"],),
        ).fetchone()[0]
        basis = row["schedule_basis"]
        note = {
            "rule": "EIA rule: Wednesday 10:30 ET after the week ending Friday.",
            "holiday_rule": "Federal holiday that week: delayed to Thursday 11:00 ET by rule. Verify against the EIA schedule.",
            "override": "Time confirmed by hand from the EIA schedule (config/events.json).",
        }.get(basis, basis)
        items.append(
            schedule.item(
                cfg,
                "eia_wpsr",
                row["reference_period"],
                at=row["scheduled_at"],
                time_known=True,
                confirmation={"override": "confirmed", "holiday_rule": "tentative"}.get(
                    basis, "rule"
                ),
                schedule_note=note,
                status=display_status(ctx.store, row, ctx.now),
                consensus_entered=consensus,
                notes=[]
                if consensus
                else [
                    "No consensus recorded: surprises will be measured against the labelled seasonal baseline only."
                ],
            )
        )
    return items


def upcoming(ctx, days=None):
    """(items, errors) for the calendar horizon."""
    horizon = ctx.now + timedelta(days=days or ctx.cfg.get("horizon_days", 45))
    items, errors = [], []

    def attempt(name, build):
        try:
            items.extend(build())
        except Exception as error:  # one source failing never hides the rest
            errors.append(dict(source=name, error=str(error)))

    attempt("eia_wpsr", lambda: wpsr_items(ctx, horizon))
    for name in ("cftc_cot", "baker_hughes"):
        attempt(
            name,
            lambda name=name: schedule.rule_items(
                ctx.types[name],
                name,
                schedule.latest_observation(ctx.root, name)[0],
                ctx.now,
                horizon,
            ),
        )
    for name in ("eia_steo", "opec_momr"):
        attempt(
            name,
            lambda name=name: schedule.monthly_items(
                ctx.types[name],
                name,
                schedule.load_index(ctx.root, ctx.types[name]),
                ctx.now,
                horizon,
                ctx.manual,
            ),
        )
    attempt(
        "jodi",
        lambda: schedule.jodi_items(
            ctx.types["jodi"], _jodi_latest(ctx.root), ctx.now, horizon
        ),
    )

    def exchange():
        found, problem = schedule.exchange_items(ctx.root, ctx.types, ctx.now, horizon)
        if problem:
            errors.append(dict(source="exchange", error=problem))
        return found

    attempt("exchange", exchange)
    manual_kinds = {
        name for name, cfg in ctx.types.items() if cfg.get("kind") == "manual"
    }
    attempt(
        "manual",
        lambda: schedule.manual_items(ctx.manual, ctx.now, horizon, manual_kinds),
    )
    for name in manual_kinds:
        if not any(i["type"] == name for i in items):
            cfg = ctx.types[name]
            items.append(
                schedule.item(
                    cfg,
                    name,
                    "unscheduled",
                    status="unknown",
                    schedule_note=f"No confirmed or tentative date entered. {cfg['short']} dates are irregular or not collected; "
                    f"add one from {cfg['schedule_url']} to manual_events in config/catalysts.json.",
                )
            )
    for entry in items:
        entry["importance"] = ctx.importance(entry["type"])
        entry["detail_available"] = entry["reference_period"] not in (
            "next",
            "unscheduled",
        )
    return items, errors


def _jodi_latest(root):
    """Latest JODI month with a reported crude production value."""
    rows = schedule._read_csv(Path(root) / "data/clean/jodi/crude_production_kbd.csv")
    periods = [
        r["TIME_PERIOD"][:7]
        for r in rows
        if r.get("OBS_VALUE") and r.get("TIME_PERIOD")
    ]
    return max(periods) if periods else None


def sort_key(entry):
    at = _parse(entry["at"]) if entry["at"] else None
    if at is None and entry.get("date"):
        at = datetime.combine(
            date.fromisoformat(entry["date"]), datetime.min.time(), timezone.utc
        )
    return (at is None, at or datetime.max.replace(tzinfo=timezone.utc), entry["id"])


def calendar(ctx, days=None, type_name=None, importance=None):
    items, errors = upcoming(ctx, days)
    if type_name:
        items = [i for i in items if i["type"] == type_name]
    if importance:
        floor = LEVELS.index(importance)
        items = [i for i in items if LEVELS.index(i["importance"]["level"]) >= floor]
    items.sort(key=sort_key)
    dated = [i for i in items if i["at"] or i["date"]]
    undated = [i for i in items if not (i["at"] or i["date"])]
    types = [
        dict(
            type=name,
            title=cfg["title"],
            short=cfg.get("short"),
            source=cfg["source"],
            category=cfg.get("category"),
            publisher_timezone=cfg.get("publisher_timezone"),
            source_url=cfg.get("source_url"),
            schedule_url=cfg.get("schedule_url"),
            importance=ctx.importance(name),
        )
        for name, cfg in ctx.types.items()
    ]
    return dict(
        now=schedule.iso(ctx.now),
        horizon_days=days or ctx.cfg.get("horizon_days", 45),
        items=dated,
        undated=undated,
        types=types,
        errors=errors,
        caveat="Importance is measured from daily settlement-to-settlement sessions (EIA continuous CL 1983-2024, "
        "IBKR contracts from October 2026). It shows association with larger moves, not causation.",
    )
