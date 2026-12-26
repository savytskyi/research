"""Upcoming and historical release times for every catalyst type.

Confirmation levels, from strongest to weakest:
  confirmed  exchange contract calendar, a manual entry marked confirmed (with its source URL), or a
             schedule override in config/events.json
  rule       the publisher's fixed weekly rule (EIA WPSR, CFTC COT, Baker Hughes)
  tentative  a rule date in a week with a US federal holiday, or a manual entry marked tentative
  estimated  a monthly report's date window from its stored release history; never shown as a time
  unknown    no date can be stated

Every instant is UTC; wall times are converted with zoneinfo, so daylight-saving changes in New York
and Europe (which happen on different dates) are handled per date.
"""

from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import backend.storage as storage
from backend.storage.path_io import read_data_rows

from ..release_calendar import us_federal_holidays

NEW_YORK = ZoneInfo("America/New_York")


def wall(day, hhmm, zone):
    """UTC instant of a wall-clock time on a calendar day in a time zone."""
    return datetime.combine(day, time.fromisoformat(hhmm), ZoneInfo(zone)).astimezone(
        timezone.utc
    )


def iso(moment):
    return (
        None
        if moment is None
        else moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def holidays_between(start, end):
    days = (
        us_federal_holidays(start.year)
        | us_federal_holidays(end.year)
        | us_federal_holidays(end.year + 1)
    )
    return sorted(d for d in days if start <= d <= end)


def _read_csv(path):
    return read_data_rows(path)


def item(cfg, type_name, reference, **fields):
    """A calendar item with the type's descriptive fields filled in."""
    body = dict(
        id=f"{type_name}:{reference}",
        type=type_name,
        title=cfg["title"],
        short=cfg.get("short", cfg["title"]),
        source=cfg["source"],
        category=cfg.get("category"),
        reference_period=reference,
        at=None,
        date=None,
        window=None,
        time_known=False,
        confirmation="unknown",
        schedule_note=None,
        status="upcoming",
        publisher_timezone=cfg.get("publisher_timezone", "UTC"),
        expected_data=cfg.get("expected_data"),
        markets=cfg.get("markets", []),
        source_url=cfg.get("source_url"),
        schedule_url=cfg.get("schedule_url"),
        notes=[],
    )
    body.update(fields)
    return body


def clock_status(at, now, grace_hours):
    if at is None:
        return "unknown"
    if now < at:
        return "upcoming"
    return "awaiting" if now < at + timedelta(hours=grace_hours) else "overdue"


# Weekly publisher rules ------------------------------------------------------------------------------------
def rule_release(cfg, observation):
    """(instant, holidays in the release week) for one observation date under the type's weekly rule."""
    from backend.common.cot import START, scheduled

    if cfg.get("source") == "CFTC" and observation >= START:
        return scheduled(observation).astimezone(timezone.utc), []
    rule = cfg["rule"]
    release_day = observation + timedelta(days=rule["release_offset_days"])
    monday = release_day - timedelta(days=release_day.weekday())
    return wall(release_day, rule["time"], "America/New_York"), holidays_between(
        monday, monday + timedelta(days=4)
    )


def latest_observation(root, type_name):
    """(latest observation date, {date: row}) from the committed clean table behind a rule type."""
    if type_name == "cftc_cot":
        rows = _read_csv(Path(root) / "data/clean/cftc/cl_nymex.csv")
        key = "observation_date"
    elif type_name == "baker_hughes":
        rows = _read_csv(Path(root) / "data/clean/rigs/us_rig_count_weekly.csv")
        key = "observation_date"
    else:
        raise ValueError(type_name)
    by_date = {}
    for row in rows:
        try:
            by_date[date.fromisoformat(row[key][:10])] = row
        except (KeyError, ValueError):
            continue
    return (max(by_date) if by_date else None), by_date


def rule_items(cfg, type_name, latest, now, horizon):
    """Upcoming rule releases after the latest collected observation, up to the horizon."""
    items = []
    if latest is None:
        return [
            item(
                cfg,
                type_name,
                "next",
                schedule_note="No collected observation to derive the next release from.",
            )
        ]
    from backend.common.cot import START, next_position, scheduled

    def advance(d):
        return next_position(d) if type_name == "cftc_cot" else d + timedelta(days=7)

    observation = advance(latest)
    while True:
        at, holidays = rule_release(cfg, observation)
        semi = type_name == "cftc_cot" and observation >= START
        if semi:
            at, holidays = scheduled(observation), []
        if at > horizon:
            break
        status = clock_status(at, now, 72)
        confirmation, note = "rule", f"{cfg['short']} rule: {_rule_text(cfg)}"
        if semi:
            note = "CFTC 15:30 ET, subject to publisher exceptions"
        if holidays:
            confirmation = "tentative"
            note += f"; federal holiday {', '.join(d.isoformat() for d in holidays)} in the release week: the publisher usually shifts the date. Check the schedule."
        items.append(
            item(
                cfg,
                type_name,
                observation.isoformat(),
                at=iso(at),
                time_known=True,
                confirmation=confirmation,
                schedule_note=note,
                status=status,
            )
        )
        observation = advance(observation)
    return items


def _rule_text(cfg):
    rule = cfg["rule"]
    days = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
    release = days[(rule["observation_weekday"] + rule["release_offset_days"]) % 7]
    return f"{release} {rule['time']} ET for the {days[rule['observation_weekday']]} observation"


# Monthly reports from stored release history ---------------------------------------------------------------
def load_index(root, cfg):
    path = Path(root) / cfg["index"]
    if not path.exists():
        return None
    index = json.loads(path.read_text())
    return index if isinstance(index.get("vintages"), list) else None


def releases(index):
    """[(vintage, release date)] for stored reports released in their own month."""
    out = []
    for row in (index or {}).get("vintages", []):
        vintage, released = row.get("vintage"), row.get("released")
        if vintage and released and released[:7] == vintage:
            try:
                out.append((vintage, date.fromisoformat(released[:10])))
            except ValueError:
                continue
    return sorted(out)


def _next_month(vintage):
    year, month = map(int, vintage.split("-"))
    return f"{year + 1}-01" if month == 12 else f"{year}-{month + 1:02d}"


def _clamp_day(vintage, day):
    year, month = map(int, vintage.split("-"))
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day, last))


def monthly_estimate(history, latest, n=12):
    """{vintage, median, window: (first, last)} for the report after `latest`, from the last n release days."""
    days = sorted(d.day for _, d in history[-n:])
    if len(days) < 3 or not latest:
        return None
    vintage = _next_month(latest)
    return dict(
        vintage=vintage,
        samples=len(days),
        median=_clamp_day(vintage, days[len(days) // 2]),
        window=(_clamp_day(vintage, days[0]), _clamp_day(vintage, days[-1])),
    )


def monthly_items(cfg, type_name, index, now, horizon, manual):
    history = releases(index)
    latest = (index or {}).get("latest")
    estimate = monthly_estimate(history, latest)
    if estimate is None:
        return [
            item(
                cfg,
                type_name,
                "next",
                schedule_note="Not enough stored releases to estimate the next date.",
            )
        ]
    vintage = estimate["vintage"]
    confirmed = manual.get((type_name, vintage))
    if confirmed:
        return [confirmed]
    start, end = estimate["window"]
    today = now.astimezone(ZoneInfo(cfg.get("publisher_timezone", "UTC"))).date()
    status = (
        "upcoming"
        if today < estimate["median"]
        else "awaiting"
        if today <= end + timedelta(days=3)
        else "overdue"
    )
    note = (
        f"Estimated: release days {start.day}-{end.day} over the last {estimate['samples']} stored reports (median "
        f"{estimate['median'].day}). The publisher's calendar is not collected; add a confirmed date to config/catalysts.json."
    )
    notes = (
        []
        if status == "upcoming"
        else [
            f"{vintage} not collected yet. It may already be published; check the source."
        ]
    )
    items = [
        item(
            cfg,
            type_name,
            vintage,
            date=estimate["median"].isoformat(),
            window=[start.isoformat(), end.isoformat()],
            confirmation="estimated",
            schedule_note=note,
            status=status,
            notes=notes,
        )
    ]
    # The month after, only when it is inside the horizon and the current one is not already late.
    following = _next_month(vintage)
    if status == "upcoming" and (type_name, following) not in manual:
        nxt = dict(
            estimate,
            vintage=following,
            median=_clamp_day(following, estimate["median"].day),
            window=(_clamp_day(following, start.day), _clamp_day(following, end.day)),
        )
        if wall(nxt["window"][0], "00:00", "UTC") <= horizon:
            items.append(
                item(
                    cfg,
                    type_name,
                    following,
                    date=nxt["median"].isoformat(),
                    window=[nxt["window"][0].isoformat(), nxt["window"][1].isoformat()],
                    confirmation="estimated",
                    schedule_note=note,
                    status="upcoming",
                )
            )
    elif (type_name, following) in manual:
        items.append(manual[(type_name, following)])
    return items


def monthly_history_instants(cfg, index):
    """Historical release instants (approximate time of day, labelled) for evidence."""
    zone = cfg.get("history_timezone", "America/New_York")
    return [
        (vintage, wall(day, cfg.get("history_time", "12:00"), zone))
        for vintage, day in releases(index)
    ]


# JODI (approximate monthly rule) ------------------------------------------------------------------------------
def jodi_items(cfg, latest_period, now, horizon):
    if not latest_period:
        return [
            item(cfg, "jodi", "next", schedule_note="No collected JODI observation.")
        ]
    year, month = map(int, latest_period[:7].split("-"))
    nxt = f"{year + month // 12}-{month % 12 + 1:02d}"
    y, m = map(int, nxt.split("-"))
    publish = date(y + (m + 1) // 12, (m + 1) % 12 + 1, 20)
    status = (
        "upcoming"
        if now.date() < publish
        else "awaiting"
        if now.date() < publish + timedelta(days=20)
        else "overdue"
    )
    return [
        item(
            cfg,
            "jodi",
            nxt,
            date=publish.isoformat(),
            window=[
                (publish - timedelta(days=5)).isoformat(),
                (publish + timedelta(days=10)).isoformat(),
            ],
            confirmation="estimated",
            status=status,
            schedule_note=f"Approximate: month {nxt} usually first appears in the ~20th-of-month update two months later.",
        )
    ]


# Exchange calendar ----------------------------------------------------------------------------------------------
def exchange_items(root, cfgs, now, horizon, per_type=2):
    """CL futures last trading days and LO monthly option expiries from the IBKR contract catalog.

    The time is the CME rule (14:30 New York), not IBKR's wall time: IBKR reports it in the account's
    time zone, which drifts by an hour in the weeks when US and European DST differ.
    """
    st = storage.for_root(root)
    if not st.database("options").path.exists():
        return (
            [],
            "options catalog missing (options.duckdb; formerly data/options/options.sqlite3)",
        )
    today = now.astimezone(NEW_YORK).date().strftime("%Y%m%d")
    with st.read("options") as db:
        futures = db.execute(
            "SELECT local_symbol, contract_month, last_trade_date, last_seen_at FROM futures_contracts "
            "WHERE symbol='CL' AND trading_class='CL' AND last_trade_date>=? ORDER BY last_trade_date LIMIT ?",
            (today, per_type),
        ).fetchall()
        options = db.execute(
            "SELECT e.expiry, f.local_symbol, e.last_seen_at FROM option_expiries e JOIN futures_contracts f "
            "ON f.con_id=e.underlying_con_id WHERE e.trading_class='LO' AND e.expiry>=? ORDER BY e.expiry LIMIT ?",
            (today, per_type),
        ).fetchall()
    items = []
    for kind, rows in (
        ("cl_expiry", [(r[2], r[0], r[3]) for r in futures]),
        ("lo_expiry", [(r[0], r[1], r[2]) for r in options]),
    ):
        cfg = cfgs[kind]
        for day_text, contract, seen in rows:
            day = date(int(day_text[:4]), int(day_text[4:6]), int(day_text[6:8]))
            at = wall(day, cfg["time"], cfg["time_timezone"])
            if at > horizon:
                continue
            title = (
                f"{contract} last trading day"
                if kind == "cl_expiry"
                else f"LO options on {contract} expire"
            )
            items.append(
                item(
                    cfg,
                    kind,
                    contract,
                    title=title,
                    at=iso(at),
                    time_known=True,
                    confirmation="confirmed",
                    status="upcoming" if now < at else "released",
                    schedule_note=f"Date from the exchange contract details (IBKR catalog, last seen {seen[:10]}); time is the CME 14:30 ET close.",
                )
            )
    return items, None


# Manual entries (irregular events) -----------------------------------------------------------------------------
class ManualError(ValueError):
    pass


def manual_entries(cfgs, entries):
    """{(type, reference): item} from config manual_events. Confirmed entries need a source URL."""
    out = {}
    for raw in entries or []:
        type_name = raw.get("type")
        if type_name not in cfgs:
            raise ManualError(f"manual event has unknown type {type_name!r}")
        status = raw.get("status")
        if status not in ("confirmed", "tentative"):
            raise ManualError(
                f"manual event {type_name} needs status confirmed or tentative"
            )
        if status == "confirmed" and not raw.get("source_url"):
            raise ManualError(
                f"confirmed manual event {type_name} needs the source_url it was confirmed from"
            )
        cfg = cfgs[type_name]
        reference = (
            raw.get("reference") or raw.get("date") or (raw.get("at") or "")[:10]
        )
        fields = dict(
            confirmation=status,
            schedule_note=raw.get("note")
            or (
                "Confirmed by the publisher"
                if status == "confirmed"
                else "Tentative: not confirmed by the publisher"
            ),
            source_url=raw.get("source_url") or cfg.get("source_url"),
        )
        if raw.get("title"):
            fields["title"] = raw["title"]
        if raw.get("at"):
            at = datetime.fromisoformat(raw["at"])
            if at.tzinfo is None:
                at = at.replace(
                    tzinfo=ZoneInfo(
                        raw.get("timezone") or cfg.get("publisher_timezone", "UTC")
                    )
                )
            fields.update(at=iso(at), time_known=True)
        elif raw.get("date"):
            date.fromisoformat(raw["date"])
            fields.update(date=raw["date"])
        else:
            raise ManualError(f"manual event {type_name} {reference} needs at or date")
        out[(type_name, reference)] = item(cfg, type_name, reference, **fields)
    return out


def manual_items(manual, now, horizon, kinds):
    items = []
    for (type_name, _), body in manual.items():
        if type_name not in kinds:
            continue
        at = (
            datetime.fromisoformat(body["at"].replace("Z", "+00:00"))
            if body["at"]
            else wall(date.fromisoformat(body["date"]), "00:00", "UTC")
        )
        if at > horizon or (now - at) > timedelta(days=7):
            continue
        # Outcomes of manual events are not collected: once the date passes the event is only 'past'.
        body = dict(body, status="upcoming" if now < at else "past")
        items.append(body)
    return items
