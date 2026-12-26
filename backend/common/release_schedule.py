"""Release-calendar freshness: is a newer observation already due from the source?

Mirrors frontend/shared/lib/releaseSchedule.ts. Times are the publishers' scheduled
release times. A grace period separates "awaiting" (release time passed, not yet
collected) from "overdue".

Holiday shifts are not computed here: for the publishers in RULE_SOURCES the expected
instant is taken from that source's `schedule` rule in config/data_sources.json
(also used by the scheduler and the freshness line), so a
Veterans Day COT report is expected on Monday everywhere, not on Friday here.
"""

from datetime import date, datetime, time, timedelta, timezone
import json
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo
from backend.common.paths import ROOT
from backend.common.federal_calendar import is_holiday, next_business_day
from backend.common.publisher_calendar import weekly_instants, wngsr_release

NEW_YORK = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
SCHEDULES = (
    "eia_wpsr",
    "eia_wngsr",
    "eia_ngm",
    "eia_930",
    "cftc_bank_participation",
    "cftc_cot",
    "ice_cot",
    "baker_hughes",
    "fred_daily",
    "fred_h15",
    "fred_sp500",
    "jodi_monthly",
    "gacc_monthly",
    "mysteel_weekly",
)


def _ny(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), NEW_YORK).astimezone(timezone.utc)


def _london(day, hour, minute=0):
    return datetime.combine(day, time(hour, minute), LONDON).astimezone(timezone.utc)


def _utc(day, hours=0):
    return datetime.combine(day, time(0), timezone.utc) + timedelta(hours=hours)


def _add_months(day, months, day_of_month=1):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, day_of_month)


@lru_cache(maxsize=1)
def _bank_release_dates():
    # https://www.cftc.gov/MarketReports/BankParticipationReports/ReleaseSchedule/index.htm
    return json.loads((ROOT / "config/cftc_bank_participation.json").read_text())


def _rule(schedule, observation):
    if schedule == "eia_930":
        nxt = observation + timedelta(days=1)
        return (
            nxt,
            _ny(nxt + timedelta(days=1), 11),
            _ny(nxt + timedelta(days=2), 11),
            "EIA-930: prior operating day typically published by 11:00 ET, with one day allowed for the daily poll",
        )
    if schedule == "cftc_bank_participation":
        month = _add_months(observation, 1)
        nxt = month + timedelta(days=(1 - month.weekday()) % 7)
        if is_holiday(nxt):
            nxt += timedelta(days=7)
        listed = _bank_release_dates().get(nxt.isoformat())
        release = date.fromisoformat(listed) if listed else nxt + timedelta(days=3)
        return (
            nxt,
            _ny(release, 15, 30),
            _ny(release + timedelta(days=2), 15, 30),
            "CFTC Bank Participation: monthly Tuesday positions, ordinarily released the following Friday after 15:30 ET",
        )
    if schedule == "eia_wpsr":
        nxt = observation + timedelta(days=7)
        return (
            nxt,
            _ny(nxt + timedelta(days=5), 10, 30),
            _ny(nxt + timedelta(days=6), 13),
            "EIA WPSR: Wednesday 10:30 ET after the week ending Friday (holiday: Thursday)",
        )
    if schedule == "eia_wngsr":
        nxt = observation + timedelta(days=7)
        return (
            nxt,
            _ny(nxt + timedelta(days=6), 10, 30),
            _ny(nxt + timedelta(days=7), 13),
            "EIA Weekly Natural Gas Storage Report: Thursday 10:30 ET after the week ending Friday (holiday weeks follow EIA's schedule)",
        )
    if schedule == "eia_ngm":
        nxt = _add_months(observation, 1)
        release = _add_months(nxt, 3) - timedelta(days=1)
        while release.weekday() >= 5 or is_holiday(release):
            release -= timedelta(days=1)
        # EIA specifies a release day. Use the end of that day and allow
        # the daily collector two more days to see the new reference month.
        return (
            nxt,
            _ny(release + timedelta(days=1), 0),
            _ny(release + timedelta(days=3), 0),
            "EIA Natural Gas Monthly: last business day, about two months after the reference month",
        )
    if schedule in ("cftc_cot", "ice_cot"):
        from backend.common.cot import START, next_position, scheduled

        ice = schedule == "ice_cot"
        nxt = next_position(observation, ice)
        expected = scheduled(nxt, ice).astimezone(timezone.utc)
        if nxt >= START:
            return (
                nxt,
                expected,
                expected + timedelta(hours=24),
                (
                    "ICE Friday 18:30 London for Tuesday positions, subject to exceptions"
                    if ice
                    else "CFTC Wednesday and Friday 15:30 ET for Monday and Wednesday positions, subject to exceptions"
                ),
            )
        return (
            nxt,
            _london(nxt + timedelta(days=3), 18, 30)
            if ice
            else _ny(nxt + timedelta(days=3), 15, 30),
            _ny(nxt + timedelta(days=6), 17),
            (
                "ICE Friday 18:30 London"
                if ice
                else "CFTC Friday 15:30 ET (holiday: Monday)"
            ),
        )
    if schedule == "baker_hughes":
        # Holiday reports can be dated earlier in the week than the nominal Friday.
        nxt = observation + timedelta(days=11 - observation.weekday())
        return (
            nxt,
            _ny(nxt, 13),
            _ny(nxt + timedelta(days=3), 17),
            "Baker Hughes: Friday 13:00 ET, with published holiday exceptions",
        )
    if schedule == "fred_h15":
        nxt = next_business_day(observation)
        release = next_business_day(nxt)
        return (
            nxt,
            _ny(release, 16, 15),
            _ny(release + timedelta(days=1), 0),
            "Board H.15: one business day after observation, 16:15 ET",
        )
    if schedule == "fred_sp500":
        from backend.common.us_equity_calendar import us_equity_hours

        nxt = observation + timedelta(days=1)
        while not (hours := us_equity_hours(nxt)):
            nxt += timedelta(days=1)
        return (
            nxt,
            hours[1],
            _ny(nxt + timedelta(days=1), 0),
            "S&P 500: exchange session close, with time for the distributor's evening update",
        )
    if schedule == "fred_daily":
        nxt = observation + timedelta(days={4: 3, 5: 2}.get(observation.weekday(), 1))
        return (
            nxt,
            _utc(nxt + timedelta(days=3)),
            _utc(nxt + timedelta(days=8)),
            "Daily spot schedule is approximate. Updates typically follow the observation by several days.",
        )
    if schedule == "jodi_monthly":
        nxt = _add_months(observation, 1)
        return (
            nxt,
            _utc(_add_months(nxt, 2, 20)),
            _utc(_add_months(nxt, 3, 10)),
            "JODI: month M usually first appears in the ~20th-of-month update two months later",
        )
    if schedule == "gacc_monthly":
        nxt = _add_months(observation, 1)
        if nxt.month == 1:
            nxt = _add_months(nxt, 1)
        return (
            nxt,
            _utc(_add_months(nxt, 1, 25)),
            _utc(_add_months(nxt, 2, 10)),
            "GACC: monthly tables late in the following month; January is combined with February",
        )
    if schedule == "mysteel_weekly":
        nxt = observation + timedelta(days=7)
        return (
            nxt,
            _utc(nxt, 12),
            _utc(nxt + timedelta(days=3)),
            "Mysteel / Longzhong: weekly survey article on the survey date (Beijing time)",
        )
    raise ValueError(f"Unknown release schedule: {schedule}")


# Release schedules whose publisher rule (with holiday_delay) is configured on a source; the
# frontend aligns to the same instants via the source's freshness `publication` block.
RULE_SOURCES = {
    "eia_wpsr": "eia_weekly",
    "cftc_cot": "cftc_cot",
    "ice_cot": "ice_cot",
    "baker_hughes": "baker_hughes",
}
# A configured release belongs to the same nominal week. Baker Hughes may publish early
# before a holiday. The other weekly rules normally delay the release.
ALIGN_BEFORE = timedelta(hours=12)
ALIGN_AFTER = timedelta(days=4)
CONFIG = ROOT / "config/data_sources.json"
_rules = {}
_aligned = {}


def _configured_rule(schedule, config=None):
    """The `schedule` rule of the source behind ``schedule``; None when unavailable."""
    source = RULE_SOURCES.get(schedule)
    if not source:
        return None
    path = Path(config or CONFIG)
    try:
        stamp = path.stat().st_mtime_ns
        if _rules.get(path, (None,))[0] != stamp:
            data = json.loads(path.read_text(encoding="utf-8"))
            _rules[path] = (
                stamp,
                {item["id"]: item.get("schedule") for item in data.get("sources", [])},
            )
        return _rules[path][1].get(source)
    except (OSError, ValueError, KeyError):
        return None


def configured_release(schedule, expected, config=None):
    """The configured (holiday-shifted) release instant for the plain-rule ``expected``, or None."""
    if schedule in ("ice_cot", "cftc_cot"):
        from backend.common.cot import START

        if expected.date() >= START:
            return expected
    rule = _configured_rule(schedule, config)
    if not rule or rule.get("kind") != "weekly":
        return None
    key = (json.dumps(rule, sort_keys=True), expected)
    if key not in _aligned:
        zone = ZoneInfo(rule.get("timezone", "UTC"))
        local = expected.astimezone(zone).date()
        days = (local + timedelta(days=offset) for offset in range(-100, 101))
        before = timedelta(days=3) if schedule == "baker_hughes" else ALIGN_BEFORE
        _aligned[key] = next(
            (
                instant
                for instant in sorted(weekly_instants(rule, days, zone))
                if expected - before <= instant <= expected + ALIGN_AFTER
            ),
            None,
        )
    return _aligned[key]


def release_status(schedule, observation_date, now=None, config=None):
    """Return state current|awaiting|overdue for the latest observation date."""
    observation = observation_date if isinstance(observation_date, date) else None
    if isinstance(observation_date, datetime):
        observation = observation_date.date()
    if observation is None:
        observation = date.fromisoformat(str(observation_date)[:10])
    now = now or datetime.now(timezone.utc)
    nxt, expected, overdue, text = _rule(schedule, observation)
    basis = "rule"
    if schedule == "eia_wngsr":
        root = Path(config).parent.parent if config else ROOT
        instant, release_basis = wngsr_release(nxt, root)
        actual = instant if release_basis == "override" or instant != expected else None
    else:
        try:
            actual = configured_release(schedule, expected, config)
        except (ImportError, ValueError, KeyError):
            actual = None
    if actual is not None:
        # The grace period moves with the release: a holiday-delayed report is not overdue a day early.
        overdue, expected, basis = overdue + (actual - expected), actual, "calendar"
        if schedule == "baker_hughes":
            nxt = actual.astimezone(NEW_YORK).date()
    state = (
        "overdue" if now >= overdue else "awaiting" if now >= expected else "current"
    )
    return dict(
        state=state,
        next_observation=nxt.isoformat(),
        expected_at=expected.isoformat(),
        overdue_at=overdue.isoformat(),
        rule=text,
        basis=basis,
    )


# Mirrors scheduleForEnergySource in frontend/shared/lib/releaseSchedule.ts.
ENERGY_SCHEDULES = {
    ("EIA", "weekly"): "eia_wpsr",
    ("CFTC TFF", "weekly"): "cftc_cot",
    ("CFTC", "weekly"): "cftc_cot",
    ("ICE", "weekly"): "ice_cot",
    ("BakerHughes", "weekly"): "baker_hughes",
    ("FRED", "daily"): "fred_daily",
    ("JODI", "monthly"): "jodi_monthly",
    ("GACC", "monthly"): "gacc_monthly",
    ("Mysteel", "weekly"): "mysteel_weekly",
}


# H.10 publishes daily observations weekly. Use series age instead of
# the daily FRED rule until a dedicated H.10 release schedule is available.
FRED_H10 = frozenset(
    (
        "DTWEXBGS",
        "DTWEXAFEGS",
        "DTWEXEMEGS",
        "DEXUSEU",
        "DEXJPUS",
        "DEXUSUK",
        "DEXCAUS",
        "DEXSZUS",
        "DEXUSAL",
        "DEXCHUS",
        "DEXINUS",
        "DEXBZUS",
        "DEXMXUS",
        "DEXKOUS",
        "DEXSFUS",
        "DEXTAUS",
        "DEXSIUS",
        "DEXMAUS",
        "DEXTHUS",
        "DEXSDUS",
        "DEXNOUS",
        "DEXUSNZ",
    )
)


def schedule_for_energy_source(source, frequency, source_series_id=None):
    if (
        source == "EIA"
        and frequency == "weekly"
        and (source_series_id or "").startswith("NW2_EPG0_SWO_")
    ):
        return "eia_wngsr"
    if source == "FRED" and frequency == "daily":
        if source_series_id == "SP500":
            return "fred_sp500"
        if source_series_id == "DGS10":
            return "fred_h15"
        if source_series_id in FRED_H10:
            return None
    return ENERGY_SCHEDULES.get((source, frequency))
