"""HTTP API for the event database.

frontend/server/research/events.ts runs ``python -m backend.analytics.events.api <action> '<json params>'`` and relays the one JSON
envelope printed here: {"ok": true, "data": {...}} or {"ok": false, "status": 400 | 404 | 409, "error": "..."}.

  types                                         event types, metrics, units
  upcoming    type? limit?                      unreleased events, soonest first
  historical  type? limit? before? metric?      released events, newest first (metric= -> flat rows)
  event       id                                one event: metrics, consensus log, revisions
  expect      id values{metric: raw} source? note? backfill?   record consensus (before release only)
  study_options  type?                          Event Studies choices, coverage and sample thresholds
  study       type instrument horizon measure metric surprise surprise_min surprise_max z_bucket
              conditions date_from date_to curve inventory min_days_to_expiry timing win limit
                                                aggregate reaction statistics
  reactions   id                                every instrument's reaction for one event
  calendar    days? type? importance?           Events & Catalysts calendar across every source
  catalyst    id                                one catalyst: tracking, distribution, post-release analysis, reactions
  releases    days?                             recent releases with headline values and deviation flags
  api_weekly  limit?                            hand-entered API inventory changes, cross-checks, API vs EIA
  api_observe week_ending values{metric: raw} kind? source source_kind? source_url? released_at? retrieved_at? note?
                                                record one API entry (all values or none)
  api_news_review article_id decision(approve|dismiss) reason?   act on one news candidate (api_weekly/news.py)

Licence-restricted event types (config/events.json "licence": "restricted", e.g. api_weekly) are served only by
their own actions above. Every shared action (upcoming, historical, event, expect, study, reactions, ...) leaves
them out or refuses them, so their figures cannot leak through a general events endpoint.
"""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys

from .store import ROOT, EventError, EventStore, default_path, iso
from .units import parse_expectation
from .presentation import display_status as display_status, serialize

TEXT_LIMITS = {"source": 80, "note": 300}


def _limit(raw, default, maximum):
    value = raw.get("limit", default)
    if not re.fullmatch(r"\d{1,4}", str(value)) or not 1 <= int(value) <= maximum:
        raise EventError(400, f"limit must be 1-{maximum}")
    return int(value)


def restricted_types(store):
    return tuple(
        name
        for name, cfg in store.config["types"].items()
        if cfg.get("licence") == "restricted"
    )


def _guard_type(store, name):
    if name in restricted_types(store):
        raise EventError(
            403,
            f"{name} figures are licence-restricted and served only by their own private endpoint",
        )
    return name


def _guard_event(store, eid):
    _guard_type(store, str(eid).split(":", 1)[0])
    return eid


def _open_types_clause(store):
    hidden = restricted_types(store)
    return (
        (f" AND event_type NOT IN ({','.join('?' * len(hidden))})", hidden)
        if hidden
        else ("", ())
    )


def _type(store, raw):
    name = raw.get("type") or None
    if name is not None:
        store.type_config(name)
        _guard_type(store, name)
    return name


# Actions -------------------------------------------------------------------------------------------
def types(store, raw, now):
    hidden = restricted_types(store)
    return dict(
        types=[
            dict(
                event_type=name,
                title=cfg["title"],
                source=cfg["source"],
                active=bool(cfg.get("adapter")),
                metrics=[
                    {
                        k: m[k]
                        for k in ("metric", "label", "units", "basis", "aliases")
                        if k in m
                    }
                    for m in cfg["metrics"]
                ],
            )
            for name, cfg in store.config["types"].items()
            if name not in hidden
        ]
    )


def upcoming(store, raw, now):
    name, limit = _type(store, raw), _limit(raw, 8, 100)
    clause, hidden = _open_types_clause(store)
    rows = store.db.execute(
        "SELECT * FROM events WHERE status='scheduled' AND (? IS NULL OR event_type=?)"
        + clause
        + " ORDER BY scheduled_at LIMIT ?",
        (name, name, *hidden, limit),
    ).fetchall()
    return dict(now=iso(now), events=[serialize(store, r, now) for r in rows])


def historical(store, raw, now):
    name, limit = _type(store, raw), _limit(raw, 26, 1000)
    before = raw.get("before") or None
    if before is not None and not re.fullmatch(r"\d{4}-\d{2}(-\d{2})?", str(before)):
        raise EventError(400, "before must be a reference period YYYY-MM-DD")
    clause, hidden = _open_types_clause(store)
    rows = store.db.execute(
        "SELECT * FROM events WHERE status='released' AND (? IS NULL OR event_type=?) "
        "AND (? IS NULL OR reference_period<?)"
        + clause
        + " ORDER BY reference_period DESC LIMIT ?",
        (name, name, before, before, *hidden, limit),
    ).fetchall()
    metric = raw.get("metric") or None
    if metric is None:
        return dict(now=iso(now), events=[serialize(store, r, now) for r in rows])
    if name is None:
        raise EventError(400, "metric requires type")
    metric = store.metric_config(name, metric)["metric"]
    flat = []
    for row in rows:
        values = next(m for m in store.metrics(row["id"]) if m["metric"] == metric)
        values.pop("event_id", None)
        flat.append(
            dict(
                event_id=row["id"],
                reference_period=row["reference_period"],
                released_at=row["released_at"],
                scheduled_at=row["scheduled_at"],
                **values,
            )
        )
    return dict(now=iso(now), metric=metric, rows=flat)


def event(store, raw, now):
    eid = raw.get("id")
    if not eid or not isinstance(eid, str):
        raise EventError(400, "id is required")
    return serialize(store, store.event(_guard_event(store, eid)), now, detail=True)


def expect(store, raw, now):
    eid = raw.get("id")
    values = raw.get("values")
    if not eid or not isinstance(eid, str):
        raise EventError(400, "id is required")
    if not isinstance(values, dict) or not values:
        raise EventError(400, "values must be an object {metric: value}")
    row = store.event(_guard_event(store, eid))
    parsed, raw_inputs = {}, {}
    for name, value in values.items():
        metric = store.metric_config(row["event_type"], str(name))
        try:
            parsed[metric["metric"]] = parse_expectation(value, metric["units"])
        except ValueError as error:
            raise EventError(400, f"{metric['label']}: {error}") from None
        raw_inputs[metric["metric"]] = None if value is None else str(value)
    text = {}
    for key, limit in TEXT_LIMITS.items():
        value = raw.get(key)
        value = None if value is None else str(value).strip() or None
        if value and len(value) > limit:
            raise EventError(400, f"{key} is limited to {limit} characters")
        text[key] = value
    store.set_expectations(
        eid,
        parsed,
        now,
        backfill=raw.get("backfill") is True,
        raw_inputs=raw_inputs,
        **text,
    )
    return serialize(store, store.event(eid), now, detail=True)


def _reaction_config():
    from .reactions import load_config

    return load_config(ROOT)


def study_options(store, raw, now):
    from .reactions import study

    return study.options(
        store, _reaction_config(), _type(store, raw) or "eia_wpsr"
    )  # _type refuses restricted


def run_study(store, raw, now):
    from .reactions import study

    _type(store, raw)
    try:
        return study.run_study(store, raw, _reaction_config())
    except study.StudyError as error:
        raise EventError(400, str(error)) from None


def reactions(store, raw, now):
    from .reactions import study

    eid = raw.get("id")
    if not eid or not isinstance(eid, str):
        raise EventError(400, "id is required")
    return study.event_detail(store, _guard_event(store, eid))


def _days(raw, default=None, maximum=400):
    value = raw.get("days")
    if value in (None, ""):
        return default
    if not re.fullmatch(r"\d{1,3}", str(value)) or not 1 <= int(value) <= maximum:
        raise EventError(400, f"days must be 1-{maximum}")
    return int(value)


def _catalyst_context(store, now):
    from .catalysts.calendar import Context
    from .catalysts.schedule import ManualError

    try:
        return Context(store, now, ROOT)
    except ManualError as error:
        raise EventError(400, f"config/catalysts.json: {error}") from None


def catalyst_calendar(store, raw, now):
    from .catalysts.calendar import calendar
    from .catalysts.importance import LEVELS

    ctx = _catalyst_context(store, now)
    type_name = raw.get("type") or None
    if type_name is not None and type_name not in ctx.types:
        raise EventError(404, f"Unknown catalyst type: {type_name}")
    importance = raw.get("importance") or None
    if importance is not None and importance not in LEVELS:
        raise EventError(400, f"importance must be one of {', '.join(LEVELS)}")
    return calendar(ctx, _days(raw), type_name, importance)


def catalyst(store, raw, now):
    from .catalysts.detail import detail

    return detail(_catalyst_context(store, now), raw.get("id"))


def catalyst_releases(store, raw, now):
    from .catalysts.detail import recent_releases

    return recent_releases(_catalyst_context(store, now), _days(raw, maximum=90))


def api_weekly_overview(store, raw, now):
    from backend.collectors.api_weekly import service

    return service.overview(store, now, _limit(raw, 12, 260))


API_OBSERVE_FIELDS = {
    "week_ending",
    "values",
    "kind",
    "units",
    "source",
    "source_kind",
    "source_url",
    "released_at",
    "retrieved_at",
    "note",
}


def _export_root(store):
    """Root whose data/events/ receives the api_weekly freshness export: the repository for the production database,
    otherwise the database's own folder, so a test or scratch database never writes figures into the live checkout."""
    if str(store.path) == ":memory:":
        return None
    path = Path(store.path).resolve()
    return ROOT if path == default_path(ROOT).resolve() else path.parent


def api_weekly_observe(store, raw, now):
    from backend.collectors.api_weekly import service

    unknown = set(raw) - API_OBSERVE_FIELDS
    if unknown:
        raise EventError(400, f"unknown field: {', '.join(sorted(unknown))}")
    result = service.record(store, [raw], now, "dashboard")
    service.sync(
        store, _export_root(store), now
    )  # attach verified values and refresh the freshness probe at once
    return dict(result, overview=service.overview(store, now))


def api_weekly_news_review(store, raw, now):
    from backend.collectors.api_weekly import service

    unknown = set(raw) - {"article_id", "decision", "reason"}
    if unknown:
        raise EventError(400, f"unknown field: {', '.join(sorted(unknown))}")
    item = service.news_review(
        store, raw.get("article_id"), raw.get("decision"), now, reason=raw.get("reason")
    )
    service.sync(store, _export_root(store), now)
    return dict(candidate=item, overview=service.overview(store, now))


ACTIONS = {
    "types": types,
    "upcoming": upcoming,
    "historical": historical,
    "event": event,
    "expect": expect,
    "study_options": study_options,
    "study": run_study,
    "reactions": reactions,
    "calendar": catalyst_calendar,
    "catalyst": catalyst,
    "releases": catalyst_releases,
    "api_weekly": api_weekly_overview,
    "api_observe": api_weekly_observe,
    "api_news_review": api_weekly_news_review,
}


def run(action, raw, db_path=None, now=None, config=None):
    if action not in ACTIONS:
        raise EventError(404, f"Unknown events action: {action}")
    if not isinstance(raw, dict):
        raise EventError(400, "parameters must be an object")
    now = now or datetime.now(timezone.utc)
    if action in ("study", "study_options"):
        from .reactions import macro, study

        if raw.get("type") in macro.TYPES:
            root = (
                Path(db_path).parent if db_path and str(db_path) != ":memory:" else ROOT
            )
            dataset = macro.MacroDataset(root, raw["type"], now, raw.get("horizon"))
            cfg = _reaction_config()
            if action == "study_options":
                oil_types = [
                    dict(
                        event_type="eia_wpsr",
                        title="EIA Weekly Petroleum Status Report",
                        enabled=True,
                    )
                ]
                return dataset.options(cfg, oil_types)
            try:
                return study.run_study(dataset, raw, cfg, dataset=dataset)
            except study.StudyError as error:
                raise EventError(400, str(error)) from None
    store = EventStore(
        db_path or os.environ.get("EVENTS_DB") or default_path(ROOT), config
    )
    try:
        return ACTIONS[action](store, raw, now)
    finally:
        store.close()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv:
            raise EventError(
                400,
                "usage: python -m backend.analytics.events.api <action> [json params]",
            )
        try:
            params = json.loads(argv[1]) if len(argv) > 1 else {}
        except json.JSONDecodeError:
            raise EventError(400, "parameters must be JSON") from None
        if argv[0] == "study" and isinstance(params, dict):
            from .reactions.macro import TYPES

            if params.get("type") in TYPES:
                # The HTTP worker times out after 60s. Allow a partial study when a store is busy.
                os.environ.setdefault("SR_STORAGE_LOCK_TIMEOUT", "5")
        envelope = dict(ok=True, data=run(argv[0], params))
    except EventError as error:
        envelope = dict(ok=False, status=error.status, error=str(error))
    sys.stdout.write(json.dumps(envelope, separators=(",", ":"), default=str))


if __name__ == "__main__":
    main()
