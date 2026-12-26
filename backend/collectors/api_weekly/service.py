"""Recording, event-database adapter and API-vs-EIA comparison for hand-entered API figures.

Entry points:
  record(store, entries, now, method)   validate a batch (all or nothing) and append it
  sync(store, root, now)                events/sync.py adapter: calendar, attach verified values, dataset export
  overview(store, now, limit)           dashboard / CLI view: per week and metric, status, sources, EIA comparison

Release calendar: Tuesday 16:30 ET for the week ending the previous Friday; a federal holiday on Monday (or
Tuesday) moves it to Wednesday 16:30 ET. API's own published schedule for 2026-2027 is stored as
schedule_overrides in config/events.json and agrees with that rule (tests/test_api_weekly.py).
"""

from datetime import date, timedelta
import csv
import io
import math
from pathlib import Path

from backend.common.publisher_calendar import weekly_release
from backend.analytics.events.store import EventError, event_id, iso, parse_time

from . import store as obs
from .parse import ParseError, parse_change, parse_instant, parse_week

EVENT_TYPE = "api_weekly"
KINDS = ("actual", "consensus")
# Seen more than this before the scheduled release: the week or the timestamp is wrong (or the schedule is).
EARLY_TOLERANCE = timedelta(minutes=5)
# A source-stated release time this far from the schedule is shown as an anomaly.
RELEASE_MISMATCH = timedelta(hours=6)
PLACEHOLDER_DAYS = 8
EXPORT = "data/events/api_weekly_releases.csv"
EXPORT_COLUMNS = [
    "period",
    "metric",
    "value",
    "status",
    "sources",
    "scheduled_at",
    "released_at",
    "first_retrieved_at",
]
DIRECTION_FLAT = 1e-9
MIN_CORRELATION_N = 8


def config(store):
    return store.type_config(EVENT_TYPE)


def schedule(cfg, reference):
    return weekly_release(reference, cfg["release"], cfg.get("schedule_overrides"))


def ensure_event(store, cfg, reference, now):
    return store.ensure_event(
        EVENT_TYPE, reference.isoformat(), *schedule(cfg, reference), now
    )


# Recording ---------------------------------------------------------------------------------------
def _entry(store, cfg, raw, now):
    """Validate one entry dict into a list of observation kwargs (one per metric value)."""
    if not isinstance(raw, dict):
        raise ParseError("each entry must be an object")
    week = parse_week(raw.get("week_ending"))
    kind = (raw.get("kind") or "actual").strip().lower()
    if kind not in KINDS:
        raise ParseError(f"kind must be actual or consensus, got {raw.get('kind')!r}")
    source_kind = (raw.get("source_kind") or "secondary").strip().lower()
    if source_kind not in ("primary", "secondary"):
        raise ParseError("source_kind must be primary or secondary")
    retrieved = parse_instant(raw.get("retrieved_at"), "retrieved_at") or now
    released = parse_instant(raw.get("released_at"), "released_at")
    if retrieved > now + EARLY_TOLERANCE:
        raise ParseError(f"retrieved_at {iso(retrieved)} is in the future")
    scheduled, _ = schedule(cfg, week)
    if kind == "actual" and retrieved < scheduled - EARLY_TOLERANCE:
        raise ParseError(
            f"week ending {week} is scheduled for release at {iso(scheduled)}, but retrieved_at is "
            f"{iso(retrieved)}. Check the week: calendars often show the next week with the last value "
            "carried forward. If API really published early, add a schedule override."
        )
    values = raw.get("values")
    if not isinstance(values, dict) or not values:
        raise ParseError("values must be an object {metric: value}")
    rows = []
    for name, value in values.items():
        try:
            metric = store.metric_config(EVENT_TYPE, str(name).strip())
        except EventError as error:
            raise ParseError(str(error)) from None
        if value is None or (isinstance(value, str) and not value.strip()):
            continue  # a missing figure is left out, never stored as zero
        number, precision = parse_change(value, raw.get("units"))
        rows.append(
            dict(
                week=week.isoformat(),
                metric=metric["metric"],
                kind=kind,
                value=number,
                precision=precision,
                raw_input=str(value),
                source=raw.get("source"),
                source_kind=source_kind,
                source_url=raw.get("source_url"),
                released_at=released,
                retrieved_at=retrieved,
                note=raw.get("note"),
            )
        )
    if not rows:
        raise ParseError("no values given (empty cells are skipped, not read as zero)")
    if len({r["metric"] for r in rows}) != len(rows):
        raise ParseError("a metric appears twice in one entry")
    return week, scheduled, rows


def record(store, entries, now, method):
    """Validate every entry first; write all of them or none. Returns {results, errors, consensus}."""
    cfg = config(store)
    prepared, errors = [], []
    for index, raw in enumerate(entries):
        try:
            prepared.append(_entry(store, cfg, raw, now))
            for row in prepared[-1][2]:
                obs._clean(row["source"], obs.SOURCE_LIMIT, "source", required=True)
                if row["source_url"] and not str(row["source_url"]).startswith(
                    ("https://", "http://")
                ):
                    raise ParseError("source_url must be an http(s) URL")
                obs._clean(row["note"], obs.NOTE_LIMIT, "note")
        except ValueError as error:
            errors.append(dict(entry=index + 1, error=str(error)))
    if errors:
        raise EventError(
            400,
            "nothing was saved: "
            + "; ".join(f"entry {e['entry']}: {e['error']}" for e in errors),
        )
    results, consensus = [], []
    with store.db:
        for week, scheduled, rows in prepared:
            eid = ensure_event(store, cfg, week, now)
            for row in rows:
                outcome, row_id = obs.add(
                    store.db, entered_at=now, entry_method=method, **row
                )
                results.append(
                    dict(
                        id=row_id,
                        event_id=eid,
                        metric=row["metric"],
                        kind=row["kind"],
                        value=row["value"],
                        source=row["source"],
                        outcome=outcome,
                    )
                )
                if row["kind"] == "consensus" and outcome != "duplicate":
                    consensus.append(
                        _consensus_to_event(store, eid, row, scheduled, now)
                    )
    return dict(results=results, consensus=[c for c in consensus if c])


def _consensus_to_event(store, eid, row, scheduled, now):
    """Feed a consensus entry into the event's expectation log under the event database's own rules."""
    label = f"{row['source']} (entered {iso(now)})"
    try:
        if not store.is_locked(store.event(eid), now):
            store.set_expectations(
                eid,
                {row["metric"]: row["value"]},
                now,
                source=row["source"][:80],
                raw_inputs={row["metric"]: row["raw_input"]},
            )
            return dict(metric=row["metric"], outcome="pre_release")
        if row["retrieved_at"] < scheduled:
            store.set_expectations(
                eid,
                {row["metric"]: row["value"]},
                now,
                source=row["source"][:80],
                backfill=True,
                note=f"read {iso(row['retrieved_at'])}, before the release",
                raw_inputs={row["metric"]: row["raw_input"]},
            )
            return dict(metric=row["metric"], outcome="backfilled")
        return dict(
            metric=row["metric"],
            outcome="stored_only",
            reason="read after the release; not a consensus",
        )
    except EventError as error:
        return dict(
            metric=row["metric"], outcome="stored_only", reason=str(error), source=label
        )


def reject(store, row_id, reason, now):
    with store.db:
        try:
            obs.reject(store.db, int(row_id), reason, now)
        except LookupError as error:
            raise EventError(404, str(error)) from None
        except ValueError as error:
            raise EventError(400, str(error)) from None


# Event-database adapter ---------------------------------------------------------------------------
def _week_state(store, cfg, week, rows):
    grouped = obs.by_week_metric(rows)
    state = {}
    for metric in cfg["metrics"]:
        items = grouped.get((week, metric["metric"]), [])
        state[metric["metric"]] = dict(
            actual=obs.reconcile(items, "actual"),
            consensus=obs.reconcile(items, "consensus"),
        )
    return state


def sync(store, root, now, cfg=None):
    """Calendar, attach verified values, score against consensus, export. Never fetches."""
    cfg = cfg or config(store)
    report = dict(
        event_type=EVENT_TYPE,
        attached=0,
        revisions=[],
        anomalies=[],
        errors=[],
        upcoming=[],
    )
    rows = obs.observations(store.db)
    weeks = sorted({r["reference_period"] for r in rows})
    export = []
    with store.db:
        for week in weeks:
            eid = ensure_event(store, cfg, date.fromisoformat(week), now)
            state = _week_state(
                store, cfg, week, [r for r in rows if r["reference_period"] == week]
            )
            event = store.event(eid)
            attach, seen, stated = {}, [], []
            for metric, parts in state.items():
                actual = parts["actual"]
                if actual["status"] == "conflict":
                    report["anomalies"].append(
                        dict(
                            event_id=eid,
                            metric=metric,
                            issue="sources disagree: "
                            + ", ".join(
                                f"{r['source']} {r['value']:+.3f}"
                                for r in actual["current"]
                            ),
                        )
                    )
                if actual["status"] in ("verified", "unverified", "conflict"):
                    export.append(
                        dict(
                            period=week,
                            metric=metric,
                            value=""
                            if actual["value"] is None
                            else f"{actual['value']:.6f}",
                            status=actual["status"],
                            sources="; ".join(actual["sources"]),
                            scheduled_at=event["scheduled_at"],
                            released_at="",
                            first_retrieved_at=min(
                                r["retrieved_at"] for r in actual["current"]
                            ),
                        )
                    )
                if actual["status"] != "verified":
                    continue
                attach[metric] = dict(actual=actual["value"], quality="first_release")
                seen += [r["retrieved_at"] for r in actual["current"]]
                stated += [
                    r["released_at"] for r in actual["current"] if r["released_at"]
                ]
            if attach:
                before = event["status"]
                revisions = store.attach_release(
                    eid,
                    attach,
                    now,
                    first_seen_at=min(seen, key=parse_time),
                    grace_hours=cfg["release"].get("grace_hours", 30),
                )
                report["attached"] += before == "scheduled"
                report["revisions"] += [
                    dict(event_id=eid, metric=m, old=o, new=n) for m, o, n in revisions
                ]
                after = store.event(eid)
                if after["released_at"] is None and stated:
                    # Entered after the grace period: the source's own timestamp is the better evidence.
                    store.db.execute(
                        "UPDATE events SET released_at=?, released_basis='source_stated' WHERE id=?",
                        (min(stated, key=parse_time), eid),
                    )
            scheduled = parse_time(store.event(eid)["scheduled_at"])
            for stamp in sorted(
                set(
                    r["released_at"]
                    for r in rows
                    if r["reference_period"] == week and r["released_at"]
                )
            ):
                if abs(parse_time(stamp) - scheduled) > RELEASE_MISMATCH:
                    report["anomalies"].append(
                        dict(
                            event_id=eid,
                            issue=f"a source states release at {stamp}; "
                            f"schedule says {iso(scheduled)}",
                        )
                    )
            released = store.event(eid)["released_at"] or ""
            for item in export:
                if item["period"] == week:
                    item["released_at"] = released

        # Calendar: every week whose release falls between PLACEHOLDER_DAYS ago and the horizon.
        horizon = now + timedelta(days=cfg.get("horizon_days", 35))
        local = now.date()
        reference = (
            local - timedelta(days=(local.weekday() - 4) % 7) - timedelta(days=7)
        )
        while True:
            scheduled, basis = schedule(cfg, reference)
            if scheduled > horizon:
                break
            if scheduled >= now - timedelta(days=PLACEHOLDER_DAYS):
                eid = store.ensure_event(
                    EVENT_TYPE, reference.isoformat(), scheduled, basis, now
                )
                if store.event(eid)["status"] == "scheduled" and scheduled > now:
                    report["upcoming"].append(eid)
            reference += timedelta(days=7)
        # A calendar placeholder nobody entered anything for is dropped once the next release has passed,
        # so old unentered weeks do not sit in every upcoming list as 'overdue'. Weeks with data stay.
        cutoff = iso(now - timedelta(days=PLACEHOLDER_DAYS))
        store.db.execute(
            "DELETE FROM events WHERE event_type=? AND status='scheduled' AND scheduled_at<? "
            "AND id NOT IN (SELECT event_id FROM expectation_entries) "
            "AND reference_period NOT IN (SELECT reference_period FROM api_observations)",
            (EVENT_TYPE, cutoff),
        )
        store.recompute_statistics(EVENT_TYPE)
    write_export(root, export)
    report["events"] = store.db.execute(
        "SELECT COUNT(*) FROM events WHERE event_type=?", (EVENT_TYPE,)
    ).fetchone()[0]
    return report


def write_export(root, rows):
    """data/events/api_weekly_releases.csv: the dataset the scheduler's csv freshness probe reads, and an audit copy.
    root None (an in-memory database) writes nothing."""
    if root is None:
        return
    path = Path(root) / EXPORT
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in sorted(rows, key=lambda r: (r["period"], r["metric"])):
        writer.writerow(row)
    content = buffer.getvalue()
    # A data/events dataset: stored as typed rows in DuckDB (an identical export is a no-op there), no file is
    # written; the csv probe reads it through backend.common.common (read_data_rows / data_stamp).
    from backend.storage.path_io import atomic_write_bytes

    atomic_write_bytes(path, content.encode("utf-8"))


# Overview ----------------------------------------------------------------------------------------
def _direction(value):
    return (
        0 if value is None or abs(value) <= DIRECTION_FLAT else (1 if value > 0 else -1)
    )


def _public(row):
    keep = (
        "id",
        "value",
        "precision_mb",
        "raw_input",
        "source",
        "source_kind",
        "source_url",
        "released_at",
        "retrieved_at",
        "entered_at",
        "entry_method",
        "note",
        "rejected_at",
        "rejected_reason",
    )
    return {k: row[k] for k in keep}


def _correlation(xs, ys):
    n = len(xs)
    if n < MIN_CORRELATION_N:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx == 0 or sy == 0:
        return None
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy), 4)


def _week_status(store, event, now, metrics):
    """The event's clock status, except that a week with entries short of verification says so."""
    from backend.analytics.events.presentation import display_status

    status = display_status(store, event, now) if event else "unknown"
    if status in ("awaiting", "overdue", "released"):
        states = {m["status"] for m in metrics}
        if "conflict" in states:
            return "conflict"
        if status != "released" and "unverified" in states:
            return "unverified"
    return status


def overview(store, now, limit=12):
    """Newest weeks first: API status/value/sources, consensus, EIA counterpart and the difference."""
    from backend.analytics.events.presentation import display_status

    cfg = config(store)
    counterpart = cfg.get("eia_counterpart", "eia_wpsr")
    rows = obs.observations(store.db)
    event_rows = {
        r["reference_period"]: r
        for r in store.db.execute(
            "SELECT * FROM events WHERE event_type=?", (EVENT_TYPE,)
        )
    }
    observed_weeks = {r["reference_period"] for r in rows}
    # Weeks with data, plus calendar weeks already due (so a missing entry shows as missing).
    due = {
        w
        for w, r in event_rows.items()
        if parse_time(r["scheduled_at"]) and parse_time(r["scheduled_at"]) <= now
    }
    all_weeks = sorted(observed_weeks | due, reverse=True)
    shown = all_weeks[:limit]
    summary_weeks = all_weeks
    weeks_out, pairs = [], {m["metric"]: [] for m in cfg["metrics"]}
    conflicts = {
        m["metric"]: 0 for m in cfg["metrics"]
    }  # unresolved: no value, so never in the statistics
    for week in summary_weeks:
        state = _week_state(
            store, cfg, week, [r for r in rows if r["reference_period"] == week]
        )
        event = event_rows.get(week)
        eia_event = store.db.execute(
            "SELECT * FROM events WHERE id=?", (event_id(counterpart, week),)
        ).fetchone()
        eia_metrics = (
            {m["metric"]: m for m in store.metrics(eia_event["id"])}
            if eia_event
            else {}
        )
        api_metrics = (
            {m["metric"]: m for m in store.metrics(event["id"])} if event else {}
        )
        out_metrics = []
        for metric in cfg["metrics"]:
            parts = state[metric["metric"]]
            actual, consensus = parts["actual"], parts["consensus"]
            eia = eia_metrics.get(metric.get("eia_metric"))
            eia_actual = eia["actual"] if eia else None
            difference = direction_match = None
            if actual["value"] is not None and eia_actual is not None:
                difference = round(eia_actual - actual["value"], 6)
                direction_match = _direction(eia_actual) == _direction(actual["value"])
                pairs[metric["metric"]].append(
                    (actual["value"], eia_actual, actual["status"])
                )
            elif actual["status"] == "conflict" and eia_actual is not None:
                conflicts[metric["metric"]] += 1
            event_metric = api_metrics.get(metric["metric"], {})
            out_metrics.append(
                dict(
                    metric=metric["metric"],
                    label=metric["label"],
                    status=actual["status"],
                    value=actual["value"],
                    precision=actual["precision"],
                    sources=actual["sources"],
                    revised=actual["revised"],
                    observations=[
                        dict(_public(r), state="current") for r in actual["current"]
                    ]
                    + [
                        dict(_public(r), state="superseded")
                        for r in actual["superseded"]
                    ]
                    + [dict(_public(r), state="rejected") for r in actual["rejected"]],
                    consensus=dict(
                        status=consensus["status"],
                        value=consensus["value"],
                        sources=consensus["sources"],
                        observations=[_public(r) for r in consensus["current"]],
                    ),
                    expected=event_metric.get("expected"),
                    expected_source=event_metric.get("expected_source"),
                    expected_quality=event_metric.get("expected_quality"),
                    surprise=event_metric.get("surprise_abs"),
                    eia_actual=eia_actual,
                    eia_latest=eia["actual_latest"] if eia else None,
                    difference=difference,
                    direction_match=direction_match,
                )
            )
        if week in shown:
            weeks_out.append(
                dict(
                    reference_period=week,
                    event_id=event["id"] if event else event_id(EVENT_TYPE, week),
                    scheduled_at=event["scheduled_at"] if event else None,
                    schedule_basis=event["schedule_basis"] if event else None,
                    released_at=event["released_at"] if event else None,
                    released_basis=event["released_basis"] if event else None,
                    display_status=_week_status(store, event, now, out_metrics),
                    eia=dict(
                        event_id=eia_event["id"],
                        status=display_status(store, eia_event, now),
                        scheduled_at=eia_event["scheduled_at"],
                        released_at=eia_event["released_at"],
                    )
                    if eia_event
                    else None,
                    metrics=out_metrics,
                )
            )
    summary = []
    for metric in cfg["metrics"]:
        data = pairs[metric["metric"]]
        diffs = [e - a for a, e, _ in data]
        matches = sum(_direction(a) == _direction(e) for a, e, _ in data)
        summary.append(
            dict(
                metric=metric["metric"],
                label=metric["label"],
                n=len(data),
                n_verified=sum(s == "verified" for _, _, s in data),
                n_reported=sum(s == "unverified" for _, _, s in data),
                n_conflict_excluded=conflicts[metric["metric"]],
                direction_matches=matches,
                direction_rate=round(matches / len(data), 4) if data else None,
                mean_abs_difference=round(sum(abs(d) for d in diffs) / len(diffs), 4)
                if diffs
                else None,
                mean_difference=round(sum(diffs) / len(diffs), 4) if diffs else None,
                correlation=_correlation(
                    [a for a, _, _ in data], [e for _, e, _ in data]
                ),
            )
        )
    upcoming = store.db.execute(
        "SELECT * FROM events WHERE event_type=? AND status='scheduled' AND scheduled_at>? "
        "ORDER BY scheduled_at LIMIT 1",
        (EVENT_TYPE, iso(now)),
    ).fetchone()
    return dict(
        now=iso(now),
        collection=dict(
            automated=False,
            method="manual entry (CLI, CSV import, dashboard form)",
            reason="No free source permits automated collection of API Weekly Statistical Bulletin figures; "
            "API sells them through LSEG and ICE.",
            schedule="Tuesday 16:30 ET for the week ending the previous Friday; Wednesday after a Monday federal holiday",
            schedule_source=cfg.get("schedule_source"),
        ),
        metrics=[
            dict(
                metric=m["metric"],
                label=m["label"],
                eia_metric=m.get("eia_metric"),
                aliases=m.get("aliases", []),
            )
            for m in cfg["metrics"]
        ],
        next_release=None
        if upcoming is None
        else dict(
            event_id=upcoming["id"],
            reference_period=upcoming["reference_period"],
            scheduled_at=upcoming["scheduled_at"],
            schedule_basis=upcoming["schedule_basis"],
        ),
        weeks=weeks_out,
        summary=summary,
        weeks_total=len(all_weeks),
        news=news_overview(store, now, cfg),
    )


# News candidates (api_weekly/news.py) ---------------------------------------------------------------
NEWS_SHOWN = 12


def news_overview(store, now, cfg=None, limit=NEWS_SHOWN):
    """Pending candidates first, then recent decisions; never fails the panel."""
    from . import news

    try:
        body = news.candidates(store, cfg or config(store), schedule, now)
    except Exception as error:  # noqa: BLE001 - Hermes is optional; the panel must still load
        return dict(
            available=False,
            problem=f"{type(error).__name__}: {error}",
            candidates=[],
            sources=[],
            excluded=[],
        )
    items = body["candidates"]
    body["pending"] = sum(c["review"] == "pending" for c in items)
    body["candidates"] = (
        [c for c in items if c["review"] == "pending"]
        + [c for c in items if c["review"] != "pending"]
    )[:limit]
    return body


def news_review(store, article_id, decision, now, reason=None, path=None):
    from . import news

    cfg = config(store)
    return news.review(
        store,
        cfg,
        schedule,
        lambda entries: record(store, entries, now, "news_review"),
        article_id,
        decision,
        now,
        reason=reason,
        path=path,
    )
