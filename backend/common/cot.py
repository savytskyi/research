"""COT schedules are expectations, never evidence of publication."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import json
from pathlib import Path

from backend.common.federal_calendar import is_holiday, next_business_day

CALENDAR = json.loads(
    (Path(__file__).parents[2] / "config/cot_calendar.json").read_text()
)
START = date.fromisoformat(CALENDAR["cftcStart"])
DAY = timedelta(days=1)
SKIPPED = set(map(date.fromisoformat, CALENDAR["cftcSkippedPositions"]))
DELAYED = set(map(date.fromisoformat, CALENDAR["cftcDelayedPositions"]))
ICE_NOON = set(map(date.fromisoformat, CALENDAR["iceMondayNoonPositions"]))

# CFTC reports published late because of US government shutdowns. Reports observed inside ``observed`` are treated as
# available only from ``available`` (conservative: the end of the catch-up schedule), never from the Friday rule.
CFTC_DELAYS = [
    dict(
        observed=("2013-10-01", "2013-11-05"),
        available="2013-11-08",
        note="October 2013 shutdown; catch-up to early November",
    ),
    dict(
        observed=("2018-12-25", "2019-03-05"),
        available="2019-03-08",
        note="December 2018 – January 2019 shutdown; catch-up completed in March 2019",
    ),
    dict(
        observed=("2025-09-30", "2026-01-20"),
        available="2026-01-23",
        note="October – November 2025 shutdown; conservative catch-up date (not verified)",
    ),
]


def week(day):
    d = date.fromisoformat(day) if isinstance(day, str) else day
    return d - DAY * d.weekday()


def final(day, ice=False):
    d = date.fromisoformat(day) if isinstance(day, str) else day
    if ice or d < START:
        return True
    wed = week(d) + 2 * DAY
    return d == (week(d) if wed in SKIPPED else wed)


def next_position(d, ice=False, weekly=False):
    for offset in range(1, 10):
        candidate = d + DAY * offset
        if ice or candidate < START:
            if candidate.weekday() == 1:
                return candidate
        elif candidate.weekday() in (0, 2) and candidate not in SKIPPED:
            if not weekly or final(candidate):
                return candidate
    raise ValueError(d)


def scheduled(d, ice=False):
    if ice:
        at = (6, time(12)) if d in ICE_NOON else (3, time(18, 30))
        return datetime.combine(d + DAY * at[0], at[1], ZoneInfo("Europe/London"))
    if d < START:
        release = week(d) + 4 * DAY
        if any(is_holiday(week(d) + i * DAY) for i in range(5)):
            release = next_business_day(release)
    else:
        release = d + (5 if d in DELAYED else 2) * DAY
    return datetime.combine(release, time(15, 30), ZoneInfo("America/New_York"))


def overdue_at(day):
    return (
        scheduled(next_position(date.fromisoformat(day))).astimezone(timezone.utc) + DAY
    )


def position_due(cycle, ice=False):
    """Match the scheduler's release to its position date, including delayed cycles."""
    d = cycle.date() - DAY * 10
    while d < cycle.date():
        d = next_position(d, ice)
        if scheduled(d, ice) == cycle:
            return d
    raise ValueError(f"No COT position date for {cycle}")


def instants(days, ice):
    for nominal in days:
        if nominal.weekday() == 4:
            d = nominal - (3 if ice or nominal < START else 2) * DAY
        elif nominal.weekday() == 2 and nominal >= START and not ice:
            d = nominal - 2 * DAY
        else:
            continue
        if ice or d not in SKIPPED:
            yield scheduled(d, ice).astimezone(timezone.utc)


def weekly_rows(rows, live=False):
    return [
        r
        for i, r in enumerate(rows)
        if final(r["date"]) or (live and i == len(rows) - 1)
    ]


def evidence_day(row):
    """Date-level models trade after this UTC day. Preserve legacy reconstruction
    for originals, but never backdate a known correction or a new-regime row."""
    seen = row.get("revision_first_seen_at")
    first = row.get("downloaded_at")
    day = row.get("observation_date") or row["date"]
    if day >= START.isoformat() or (seen and seen != first):
        stamps = [
            datetime.fromisoformat(t).astimezone(timezone.utc).date().isoformat()
            for t in (first, seen)
            if t and datetime.fromisoformat(t).tzinfo is not None
        ]
        return max(stamps, default="9999-12-31")
    return ""


def adjacent(a, b, n=1):
    return final(a) and final(b) and (week(b) - week(a)).days == 7 * n


def weekly_stats(out, ice):
    """Use each native value once against the previous 155 completed slots."""
    from collections import deque
    import numpy as np

    history = deque()
    changes = []
    scores = []
    for d, net in zip(out["observation_date"], out["managed_money_net"], strict=True):
        monday = week(d)
        while history and (monday - history[0][0]).days >= 156 * 7:
            history.popleft()
        complete = final(d, ice)
        changes.append(
            net - history[-1][1]
            if complete and history and (monday - history[-1][0]).days == 7
            else np.nan
        )
        sample = np.array([v for _, v in history] + [net], dtype=float)
        sample = sample[np.isfinite(sample)]
        sd = sample.std(ddof=1) if len(sample) >= 52 else None
        scores.append((net - sample.mean()) / sd if sd else np.nan)
        if complete:
            history.append((monday, net))
    out["managed_money_net_wow_change"] = changes
    out["managed_money_net_z3y"] = scores


def missing_positions(dates, ice=False):
    """Interior gaps only. The publication clock handles the trailing edge."""
    valid = sorted(
        {
            str(d)[:10]
            for d in dates
            if str(d)[:10] >= "2026-12-08" and len(str(d)) >= 10
        }
    )
    if not valid:
        return []
    missing = []
    day = next_position(date.fromisoformat(valid[0]), ice)
    present = set(valid)
    while day.isoformat() < valid[-1]:
        if day.isoformat() not in present:
            missing.append(day.isoformat())
        day = next_position(day, ice)
    return missing
