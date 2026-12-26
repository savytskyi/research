"""EIA weekly petroleum and natural gas report adapter.

Reads the committed clean tables written by eia/_sync.py (data/clean/eia/<dataset>.csv; one row per
week ending Friday, latest vintage, first_seen_at = first collection, revision_first_seen_at = first
collection of the current value). Nothing is fetched here.

Matching: the WPSR for the week ending Friday F is the event eia_wpsr:F. Any other weekday is not a
WPSR reference period and is reported as an anomaly instead of being attached.
"""

from datetime import date, timedelta
from pathlib import Path

from backend.storage.path_io import data_exists, read_dataset_csv

from . import stats
from .release_calendar import weekly_release
from .store import event_id, parse_time
from .units import convert
from backend.common.common import finite_float

EVENT_TYPE = "eia_wpsr"


def match_reference(period):
    """Week-ending date of a WPSR observation, or ValueError when it cannot be one."""
    try:
        day = date.fromisoformat(str(period)[:10])
    except ValueError:
        raise ValueError(f"not a date: {period!r}") from None
    if day.weekday() != 4:
        raise ValueError(f"{day} is a {day:%A}; WPSR weeks end on Friday")
    return day


def schedule(cfg, reference):
    return weekly_release(reference, cfg["release"], cfg.get("schedule_overrides"))


def _text(value):
    return (
        value.strip()
        if isinstance(value, str) and value.strip() and value.strip().lower() != "nan"
        else None
    )


def weekly_records(rows, metric):
    """Compute each weekly value and the receipt time of the inputs it uses.

    Rows are (period, source value, first_seen_at[, revision_first_seen_at])
    in any order. The last duplicate wins. A change requires consecutive weeks
    and its availability includes both levels' revision receipts.
    """
    latest = {
        str(period)[:10]: (value, seen, revision)
        for period, value, seen, *revision in rows
    }
    records = []
    for period in sorted(latest):
        value, seen, revision = latest[period]
        level = convert(finite_float(value), metric["source_unit"], metric["units"])
        records.append(
            dict(
                period=period,
                level=None if level is None else round(level, 9),
                first_seen_at=_text(seen),
                available_at=parse_time(_text(revision[0])) if revision else None,
            )
        )
    level_receipts = [record["available_at"] for record in records]
    for i, record in enumerate(records):
        before = records[i - 1] if i else None
        consecutive = (
            before is not None
            and (
                date.fromisoformat(record["period"])
                - date.fromisoformat(before["period"])
            ).days
            == 7
        )
        if metric["basis"] == "change":
            record["value"] = (
                round(record["level"] - before["level"], 9)
                if consecutive
                and record["level"] is not None
                and before["level"] is not None
                else None
            )
        else:
            record["value"] = record["level"]
        record["prior"] = before["value"] if consecutive else None
        if metric["basis"] == "change":
            receipts = level_receipts[i - 1 : i + 1] if consecutive else ()
            record["available_at"] = (
                max(receipts) if receipts and all(receipts) else None
            )
    return records


def load_metric(root, metric):
    """Weekly records for one configured metric from its committed clean EIA table."""
    path = Path(root) / "data/clean/eia" / f"{metric['dataset']}.csv"
    if not data_exists(path):
        raise FileNotFoundError(
            f"{path.relative_to(root)} missing; run eia/90_sync_all_eia.py"
        )
    raw = read_dataset_csv(path, dtype=str, keep_default_na=False)
    units = {u for u in raw.get("units", []) if u}
    if units and units != {metric["source_unit"]}:
        raise ValueError(
            f"{metric['dataset']}: units {sorted(units)} != expected {metric['source_unit']}"
        )
    seen, revision_seen = (
        raw[column] if column in raw.columns else [None] * len(raw)
        for column in ("first_seen_at", "revision_first_seen_at")
    )
    return weekly_records(zip(raw["period"], raw["value"], seen, revision_seen), metric)


def move_inputs(records, periods, window, min_history):
    """(z, percentile, n) of each period's value against the prior `window` weeks of the same metric."""
    position = {r["period"]: i for i, r in enumerate(records)}
    result = {}
    for period in periods:
        i = position.get(period)
        if i is None or records[i]["value"] is None:
            continue
        start = (date.fromisoformat(period) - timedelta(weeks=window)).isoformat()
        prior = [
            r["value"]
            for r in records[max(0, i - window) : i]
            if r["period"] >= start and r["value"] is not None
        ]
        result[period] = stats.move_stats(records[i]["value"], prior, min_history)
    return result


def sync(store, root, now, cfg=None, *, event_type=EVENT_TYPE):
    """Create scheduled events, attach released data, log revisions and score. Returns a report."""
    cfg = cfg or store.type_config(event_type)
    settings = store.config.get("statistics", {})
    since = cfg.get("backfill_since", "2010-01-01")
    report = dict(
        event_type=event_type,
        attached=0,
        revisions=[],
        anomalies=[],
        errors=[],
        upcoming=[],
    )
    frames = {}
    for metric in cfg["metrics"]:
        try:
            frames[metric["metric"]] = load_metric(root, metric)
        except (OSError, ValueError, KeyError) as error:
            report["errors"].append(dict(metric=metric["metric"], error=str(error)))
    if not frames:
        raise RuntimeError(
            "No EIA weekly dataset could be read: "
            + "; ".join(e["error"] for e in report["errors"])
        )

    by_period = {
        name: {r["period"]: r for r in records} for name, records in frames.items()
    }
    periods = {}
    for name, records in frames.items():
        for period in (r["period"] for r in records):
            if period < since:
                continue
            try:
                match_reference(period)
            except ValueError as error:
                report["anomalies"].append(
                    dict(metric=name, period=period, issue=str(error))
                )
                continue
            periods.setdefault(period, []).append(name)

    with store.db:
        for period in sorted(periods):
            reference = date.fromisoformat(period)
            scheduled, schedule_basis = schedule(cfg, reference)
            eid = store.ensure_event(event_type, period, scheduled, schedule_basis, now)
            observations, seen = {}, []
            for name in periods[period]:
                row = by_period[name][period]
                captured = parse_time(row["first_seen_at"])
                first_release = (
                    period == frames[name][-1]["period"]
                    and captured is not None
                    and row["available_at"] is not None
                    and row["available_at"] <= captured
                    and scheduled
                    <= captured
                    <= scheduled
                    + timedelta(hours=cfg["release"].get("grace_hours", 30))
                )
                observations[name] = dict(
                    actual=row["value"],
                    level=row["level"],
                    prior=row["prior"],
                    quality="first_release" if first_release else "current_vintage",
                )
                if row["first_seen_at"]:
                    seen.append(row["first_seen_at"])
            first_seen = min(seen, key=parse_time) if seen else None
            before = store.event(eid)["status"]
            revisions = store.attach_release(
                eid,
                observations,
                now,
                first_seen_at=first_seen,
                grace_hours=cfg["release"].get("grace_hours", 30),
            )
            report["attached"] += before == "scheduled"
            report["revisions"] += [
                dict(event_id=eid, metric=m, old=o, new=n) for m, o, n in revisions
            ]
            after = store.event(eid)
            if after["released_basis"] == "seen_before_schedule":
                report["anomalies"].append(
                    dict(
                        event_id=eid,
                        issue=f"data first seen {first_seen} before the scheduled "
                        f"{after['scheduled_at']}; check the calendar",
                    )
                )

        # Upcoming: every week after the newest reference whose release falls inside the horizon.
        latest = date.fromisoformat(max(periods)) if periods else None
        if latest is not None:
            horizon = now + timedelta(days=cfg.get("horizon_days", 35))
            reference = latest + timedelta(days=7)
            while True:
                scheduled, basis = schedule(cfg, reference)
                if scheduled > horizon:
                    break
                report["upcoming"].append(
                    store.ensure_event(
                        event_type, reference.isoformat(), scheduled, basis, now
                    )
                )
                reference += timedelta(days=7)

        window = settings.get("move_window_weeks", 156)
        minimum = settings.get("move_min_history", 26)
        moves = {}
        for name, records in frames.items():
            for period, values in move_inputs(
                records, [p for p in periods if name in periods[p]], window, minimum
            ).items():
                moves.setdefault(event_id(event_type, period), {})[name] = values
        store.recompute_statistics(event_type, moves)
    report["events"] = store.db.execute(
        "SELECT COUNT(*) FROM events WHERE event_type=?", (event_type,)
    ).fetchone()[0]
    return report
