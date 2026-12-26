"""Local availability and operator reminders for Data Sources → Manual."""

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.analytics.events.catalysts import schedule
from backend.collectors.opec.schedule import GRACE_DAYS
from backend.common.common import read_json
from backend.common.data_providers import disabled_sources, enabled
from backend.common.federal_calendar import is_holiday
from backend.common.publisher_calendar import weekly_instants
from backend.markets.macro_market.calendar_sources import ISM, ism_schedule
from backend.storage.path_io import read_csv_if_exists

NEW_YORK = ZoneInfo("America/New_York")


def _status(latest, due, overdue):
    return {
        "status": (
            "never_imported"
            if not latest
            else "overdue"
            if overdue
            else "update_due"
            if due
            else "up_to_date"
        ),
        "attention": due or overdue,
    }


def _week(day):
    return day - timedelta(days=day.weekday())


def rigs(root, source, now):
    latest, rows = schedule.latest_observation(root, "baker_hughes")
    rule = source["schedule"]
    zone = ZoneInfo(rule["timezone"])
    today = now.astimezone(zone).date()
    current_week = _week(today)
    if not latest:
        start = current_week - timedelta(weeks=1)
    else:
        start = max(_week(min(rows)), current_week - timedelta(weeks=52))
    covered = {_week(day) for day in rows}
    missing, due, upcoming = [], [], None
    weekday = rule["weekday"]
    for offset in range(0, (current_week - start).days + 15, 7):
        week = start + timedelta(days=offset)
        nominal = week + timedelta(days=weekday)
        (release,) = weekly_instants(rule, [nominal], zone)
        if week in covered:
            continue
        if release > now:
            upcoming = {"at": schedule.iso(release)}
            break
        # The publisher can move a holiday release. With no verified override,
        # allow the full holiday week and the next business day.
        local = release.astimezone(zone)
        deadline = local.date() + timedelta(days=1)
        uncertain_holiday = local.date() == nominal and bool(
            schedule.holidays_between(week, nominal)
        )
        if uncertain_holiday:
            deadline = max(deadline, nominal + timedelta(days=3))
        while deadline.weekday() >= 5 or is_holiday(deadline):
            deadline += timedelta(days=1)
        reference = local.date().isoformat()
        if now >= datetime.combine(deadline, time(17), zone):
            missing.append(reference)
        elif not uncertain_holiday:
            due.append(reference)
    return {
        "latest": latest.isoformat() if latest else None,
        "next_publication": upcoming,
        "missing": sorted(set(missing + due)),
        **_status(latest, bool(due), bool(missing)),
    }


def momr(root, now, catalysts):
    kind = "opec_momr"
    cfg = catalysts["types"][kind]
    index = schedule.load_index(root, cfg)
    latest = (index or {}).get("latest")
    stored = {row["vintage"] for row in (index or {}).get("vintages", [])}
    history = schedule.releases(index)
    manual = schedule.manual_entries(
        catalysts["types"], catalysts.get("manual_events", [])
    )
    zone = ZoneInfo(cfg["publisher_timezone"])
    today = now.astimezone(zone).date()
    month = today.isoformat()[:7]
    # Check gaps within retained coverage and continue through the next release.
    first = min(stored, default=month)
    vintage = first
    missing, due, upcoming = [], [], None
    while vintage <= schedule._next_month(month):
        if vintage not in stored:
            confirmed = manual.get((kind, vintage))
            if confirmed and confirmed["confirmation"] == "confirmed":
                at = (
                    datetime.fromisoformat(confirmed["at"]) if confirmed["at"] else None
                )
                day = (
                    at.astimezone(zone).date()
                    if at
                    else date.fromisoformat(confirmed["date"])
                )
                end = day
                next_slot = (
                    {"at": schedule.iso(at)} if at else {"date": day.isoformat()}
                )
                published = now >= at if at else today > day
            else:
                estimate = schedule.monthly_estimate(history, previous_month(vintage))
                if not estimate:
                    vintage = schedule._next_month(vintage)
                    continue
                start, end = estimate["window"]
                while end.weekday() >= 5:
                    end += timedelta(days=1)
                next_slot = {"window": [start.isoformat(), end.isoformat()]}
                # A local estimate cannot confirm a report has appeared.
                published = today > end + timedelta(days=GRACE_DAYS)
            if today > end + timedelta(days=GRACE_DAYS):
                missing.append(vintage)
            elif published:
                due.append(vintage)
            elif upcoming is None and today <= end:
                upcoming = next_slot
        vintage = schedule._next_month(vintage)
    return {
        "latest": latest,
        "next_publication": upcoming,
        "missing": sorted(set(missing + due)),
        **_status(latest, bool(due), bool(missing)),
    }


def previous_month(vintage):
    first = date.fromisoformat(vintage + "-01")
    return (first - timedelta(days=1)).isoformat()[:7]


def ism(root, now):
    config = read_json(root / "config/ism_calendar.json", {}) or {}
    years = config.get("schedule", {})
    rows = list(ism_schedule(years))
    current = now.astimezone(NEW_YORK).date()
    at = schedule.iso(now)
    latest = max(
        (row["date"] for row in rows if row["scheduled_at"] <= at), default=None
    )
    upcoming = min(
        (row["scheduled_at"] for row in rows if row["scheduled_at"] > at), default=None
    )
    maintained = max(map(int, years), default=None)
    review_year = max(current.year, (maintained or current.year - 1) + 1)
    review_date = date(review_year - 1, 11, 1)
    overdue = not maintained or maintained < current.year
    due = current >= review_date
    return {
        "source": "ism",
        "name": "ISM — Release Calendar",
        "mode": "review",
        "official_url": ISM,
        "file_types": [],
        "maintained_year": maintained,
        "review_year": review_year,
        "review_date": review_date.isoformat(),
        "latest": latest,
        "next_publication": {"at": upcoming} if upcoming else None,
        "missing": [str(current.year)] if str(current.year) not in years else [],
        **_status(maintained, due, overdue),
    }


def stored_latest(root, source):
    """Latest stored observation of a source whose files can also be imported."""
    probe = (source or {}).get("probe") or {}
    if probe.get("kind") != "csv":
        return None
    frame = read_csv_if_exists(root / probe["path"])
    return None if frame.empty else str(frame[probe["column"]].max())[:10]


def build(root, config, store, now=None):
    from backend.orchestration.source_status import load_sources

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    disabled = disabled_sources(root)
    sources = {row["id"]: row for row in load_sources(root)}
    catalysts = read_json(root / "config/catalysts.json", {}) or {}
    reports = []
    for spec in config["reports"]:
        if not spec.get("manual_only") or not spec.get("adapter"):
            continue
        source = spec["source"]
        row = {
            key: spec[key]
            for key in ("source", "report", "name", "official_url", "file_types")
        }
        row["mode"] = "import"
        row["max_upload_bytes"] = config["max_upload_bytes"]
        if source == "baker_hughes":
            row.update(rigs(root, sources[spec["scheduler_source"]], now))
        elif source == "opec" and "opec_momr" in catalysts.get("types", {}):
            row.update(momr(root, now, catalysts))
        else:
            latest = stored_latest(root, sources.get(source))
            row.update(
                latest=latest,
                next_publication=None,
                missing=[],
                **_status(latest, False, False),
            )
        if spec.get("scheduler_source") in disabled:
            row.update(status="disabled", attention=False)
        if store is not None:
            row["last_upload"] = store.latest_report_upload(source, spec["report"])
            successful = store.latest_report_upload(
                source, spec["report"], published_only=True
            )
            row["last_import"] = successful["finished_at"] if successful else None
        reports.append(row)

    calendar = ism(root, now)
    if not enabled("ism", root):
        calendar.update(status="disabled", attention=False)
    reports.append(calendar)
    return {"sources": reports, "attention": sum(row["attention"] for row in reports)}
