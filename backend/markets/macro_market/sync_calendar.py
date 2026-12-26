"""Collect publisher schedules and publish the permanent Macro release history."""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo


from backend.common.app_settings import load_environment
from requests import HTTPError
from requests.utils import default_user_agent
from backend.common.file_lock import locked
from backend.common.common import ROOT, atomic_write_json
from backend.common.http import get
from backend.common.redaction import redact_sensitive_text
from backend.common.snapshots import capture
from backend.markets.macro_market import calendar_sources as sources
from backend.markets.macro_market import publisher_vintages, release_vintages

CALENDAR = "data/clean/macro_calendar"

FMP_URL = "https://financialmodelingprep.com/stable/economic-calendar"


def identity(row):
    return f"{row['event']}/{row['date']}"


def passed(row, now):
    if row["scheduled_at"]:
        return datetime.fromisoformat(row["scheduled_at"]) <= now
    zone = ZoneInfo(row["publisher_timezone"] or "UTC")
    return date.fromisoformat(row["date"]) < now.astimezone(zone).date()


def retain(old, new, now):
    # A successful calendar refresh replaces future plans. Saved source payloads
    # retain earlier schedule versions, and elapsed entries remain queryable.
    joined = {identity(row): row for row in old if passed(row, now)}
    for row in new:
        key = identity(row)
        before = joined.get(key)
        if before:
            row = {
                field: value if value is not None else before.get(field)
                for field, value in row.items()
            }
            if before["actual"] is not None:
                row["actual"], row["previous"] = before["actual"], before["previous"]
        joined[key] = row
    return list(joined.values())


def merge_schedules(feeds):
    result = {}
    for name in sorted(
        feeds,
        key=lambda name: (
            name.startswith("published-"),
            name,
        ),
    ):
        if name.startswith("fred-"):
            continue
        for row in feeds[name]:
            result[identity(row)] = row.copy()
    return sorted(
        result.values(),
        key=lambda row: (row["date"], row["scheduled_at"] or "", row["event"]),
    )


def record_forecasts(rows, forecasts, payload, started_at, received_at):
    """Only overlap a reviewed definition and an identical trusted release instant."""
    targets = {
        row["scheduled_at"]: row
        for row in rows
        if row["event"] == "us-unemployment" and row["scheduled_at"]
    }
    for item in payload:
        month = re.fullmatch(
            r"Unemployment Rate \(([A-Za-z]{3})\)", item.get("event") or ""
        )
        if (
            item.get("country") != "US"
            or item.get("unit") != "%"
            or item.get("actual") is not None
            or not month
        ):
            continue
        estimate = item.get("estimate")
        if type(estimate) not in (int, float) or not math.isfinite(estimate):
            continue
        stamp = datetime.strptime(item["date"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc
        )
        release = targets.get(stamp.isoformat())
        if release and started_at <= received_at < stamp:
            forecasts[identity(release)] = dict(
                value=estimate,
                captured_at=received_at.isoformat(),
                scheduled_at=stamp.isoformat(),
                source="FMP",
                reference_month=month[1].title(),
            )


_MONTH_ABBR = (
    "",
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _reference_month_abbr(reference):
    if not isinstance(reference, str) or not reference:
        return None
    try:
        return _MONTH_ABBR[date.fromisoformat(reference).month]
    except ValueError:
        return None


def attach_forecasts(rows, forecasts):
    for row in rows:
        forecast = forecasts.get(identity(row))
        if not forecast or forecast["scheduled_at"] != row["scheduled_at"]:
            continue
        row["forecast"] = forecast
        if (
            row.get("value_unit") == "Percent"
            and row["actual"] is not None
            and _reference_month_abbr(row.get("reference"))
            == forecast["reference_month"]
        ):
            row["surprise"] = round(row["actual"] - forecast["value"], 8)


def _refresh_publisher_schedules(fetch, collect, now):
    year = now.year
    for target in range(year - 2, year + 2):
        name = f"census-{target}"
        url = sources.census_calendar_url(target)
        collect(
            name,
            lambda: sources.census_schedule(fetch(name, url).content, url),
            fallback=lambda: sources.census_fallback(target),
        )
    collect(
        "dol",
        lambda: sources.dol_schedule(fetch("dol", sources.DOL_CALENDAR).content, now),
    )
    collect(
        "bls",
        lambda: sources.bls(fetch("bls", sources.BLS).content),
        fallback=sources.bls_fallback,
    )
    collect("g17", lambda: sources.g17_dates(fetch("g17", sources.G17_DATES).content))
    collect("bea", lambda: sources.bea(fetch("bea", sources.BEA).content, year))
    next_bea = "https://www.bea.gov/news/schedule/next-year"
    collect(
        f"bea-{year + 1}", lambda: sources.bea(fetch("bea", next_bea).content, year + 1)
    )

    def eu_window(start, end):
        zone = ZoneInfo("Europe/Luxembourg")
        params = dict(
            isEuroindicator="true",
            timeZone=zone.key,
            start=datetime.combine(start, datetime.min.time(), zone).isoformat(),
            end=datetime.combine(end, datetime.min.time(), zone).isoformat(),
        )
        return sources.eurostat(
            fetch("eurostat", sources.EU_API, params, public_url=sources.EU).json()
        )

    for offset in (-2, -1, 0, 1, 2):
        anchor = now.date().replace(day=1) + timedelta(days=30 * offset + 14)
        start = anchor.replace(day=1)
        end = (start + timedelta(days=32)).replace(day=1)
        collect(f"eurostat-{start:%Y-%m}", lambda: eu_window(start, end))
    collect(
        "statcan", lambda: sources.statcan(fetch("statcan", sources.STATCAN).json())
    )

    def ons():
        for keyword in (
            "Consumer price inflation",
            "GDP monthly estimate",
            "Labour market overview",
        ):
            for kind in ("type-upcoming", "type-published"):
                yield from sources.ons(
                    fetch(
                        "ons",
                        sources.ONS,
                        dict(q=keyword, limit=50, **{"release-type": kind}),
                    ).content
                )

    collect("ons", ons)
    collect(
        "jp-labour",
        lambda: sources.jp_labour(fetch("jp-labour", sources.JPLAB).content),
    )
    for event, url in sources.ABS.items():
        collect(
            event, lambda: sources.abs_releases(fetch(event, url).content, event, url)
        )

    def china():
        years = dict(sources.nbs_years(fetch("nbs-index", sources.NBS).content))
        if not any(year - 1 <= item <= year + 1 for item in years):
            raise ValueError("China NBS calendar listing is unavailable")
        for item, url in sorted(years.items()):
            if year - 2 <= item <= year + 1:
                yield from sources.nbs(fetch(f"nbs-{item}", url).content, item, url)

    collect("nbs", china)
    for event, parse in zip(
        sources.BANKS,
        (sources.fed, sources.ecb, sources.boe, sources.boc, sources.boj, sources.rba),
    ):
        url = sources.BANKS[event]
        collect(
            event,
            lambda: parse(fetch(event, url).content),
            fallback=sources.boe if event == "gb-boe" else None,
        )


def _refresh_fed_statements(fetch, feeds, status, now):
    """Use actual statement release times for elapsed Fed decisions."""
    statements = {identity(row): row for row in feeds.get("us-fed-statements", [])}
    for release in sorted(
        feeds.get("us-fed", []), key=lambda row: row["date"], reverse=True
    )[:24]:
        url = release["source_url"]
        key = identity(release)
        if (
            release["event"] != "us-fed"
            or statements.get(key, {}).get("released_at")
            or "/pressreleases/" not in url
            or not passed(release, now)
        ):
            continue
        try:
            decision = sources.fed_statement(
                fetch("us-fed-statements", url).content, release
            )
            if decision:
                statements[key] = decision
        except Exception as error:
            status["us-fed-statements"] = {
                "status": "error",
                "detail": redact_sensitive_text(error),
            }
    if statements:
        feeds["us-fed-statements"] = list(statements.values())


def _refresh_bls_history(fetch, feeds, status):
    """Verify BLS release instants against the archived embargo notices."""
    feeds["published-bls-fallback"] = list(sources.bls_published_fallback())
    for slug, events in sources.BLS_EVENTS.items():
        name = f"published-bls-press-{slug}"
        verified = {identity(row): row for row in feeds.get(name, [])}
        try:
            url = f"https://www.bls.gov/bls/news-release/{slug}.htm"
            archive = sources.bls_archive(fetch(name, url).content, slug)
            recent = sorted(set(archive), reverse=True)[:18]
            for day, link in recent:
                if f"{events[0]}/{day}" in verified:
                    continue
                stamp = sources.embargo_time(fetch(name, link).content, day)
                if stamp:
                    for event in events:
                        row = sources.row(
                            event, day, "BLS", link, zone="America/New_York"
                        )
                        row.update(
                            released_at=stamp, release_url=link, scheduled_at=stamp
                        )
                        verified[identity(row)] = row
            status[name] = {"status": "ok"}
        except Exception as error:
            status[name] = {
                "status": "unavailable"
                if isinstance(error, HTTPError) and error.response.status_code == 403
                else "error",
                "detail": redact_sensitive_text(error),
            }
        if verified:
            feeds[name] = list(verified.values())


def _refresh_local_ism(root, collect, feeds):
    def load():
        path = root / "config/ism_calendar.json"
        if not path.is_file():
            return []
        config = json.loads(path.read_text())
        years = config.get("schedule", {})
        schedule = list(sources.ism_schedule(years))
        if not schedule:
            return []
        published = {identity(row): row for row in feeds.get("published-ism", [])}
        published.update(
            (identity(row), row)
            for row in sources.ism_published(config.get("releases", []))
        )
        # One planned event per type/month. Actual release evidence takes precedence.
        slots = {(row["event"], row["date"][:7]): row for row in schedule}
        for row in published.values():
            slots.pop((row["event"], row["date"][:7]), None)
        feeds["published-ism"] = list(published.values())
        feeds["ism"] = [
            row for row in feeds.get("ism", []) if row["date"][:4] not in years
        ]
        return [*slots.values(), *published.values()]

    collect("ism", load)


def _refresh_g17(fetch, feeds, status, now):
    name = "published-g17"
    verified = {identity(row): row for row in feeds.get(name, [])}
    recent = sorted(
        (row for row in feeds.get("g17", []) if passed(row, now)),
        key=lambda row: row["date"],
        reverse=True,
    )[:24]
    for release in recent:
        key = identity(release)
        if key in verified:
            continue
        stamp = release["date"].replace("-", "")
        url = f"https://www.federalreserve.gov/releases/g17/{stamp}/"
        try:
            row = sources.g17_published(fetch(name, url).content, release, url)
            if row:
                verified[key] = row
        except Exception as error:
            status[name] = {"status": "error", "detail": redact_sensitive_text(error)}
    if verified:
        feeds[name] = list(verified.values())


def _refresh_other_release_archives(root, fetch, collect, feeds, status, now):
    """Load operator ISM evidence, refresh ECB releases and verify elapsed BEA releases."""
    year = now.year
    _refresh_local_ism(root, collect, feeds)
    for archive_year in range(2022, year + 1):
        name = f"published-ecb-{archive_year}"
        if archive_year < year and feeds.get(name):
            continue
        url = f"https://www.ecb.europa.eu/press/govcdec/mopo/{archive_year}/html/index_include.en.html"
        collect(name, lambda: sources.ecb_decisions(fetch(name, url).content))

    published_bea = {identity(row): row for row in feeds.get("published-bea", [])}
    for release in sorted(
        feeds.get("bea", []), key=lambda row: row["date"], reverse=True
    )[:30]:
        url = release["source_url"]
        key = identity(release)
        if (
            key in published_bea
            and (
                release["event"] != "us-pce"
                or published_bea[key].get("actual") is not None
            )
            or "/news/20" not in url
            or not passed(release, now)
        ):
            continue
        try:
            published = sources.bea_published(
                fetch("published-bea", url).content, release
            )
            if published:
                published_bea[key] = published
        except Exception as error:
            status["published-bea"] = {
                "status": "error",
                "detail": redact_sensitive_text(error),
            }
    if published_bea:
        feeds["published-bea"] = list(published_bea.values())


def _copy_previous_fed_targets(rows):
    previous_target = None
    for row in rows:
        if row["event"] == "us-fed" and row["actual"] is not None:
            row["previous"] = previous_target
            previous_target = row["actual"]


def _vintage_cutoff(root):
    return publisher_vintages.watermark(
        root, dated_codes=release_vintages.REPORT_CODES.values()
    )


def refresh_vintages(root):
    """Republish calendar actuals from retained editions and saved schedules."""
    root = Path(root)
    base = root / CALENDAR
    with locked(root, "macro_calendar"):
        cutoff = _vintage_cutoff(root)
        if not cutoff:
            return
        path = base / "current.json"
        current = json.loads(path.read_text()) if path.exists() else {}
        if cutoff <= (current.get("vintage_cutoff") or 0):
            return
        state = base / "sources.json"
        saved = json.loads(state.read_text()) if state.exists() else {}
        _publish(
            root,
            merge_schedules(saved.get("feeds", {})),
            saved.get("forecasts", {}),
            current.get("sources", {}),
            cutoff=cutoff,
        )


def _publish(root, rows, forecasts, status, *, schedules_only=False, cutoff=None):
    _copy_previous_fed_targets(rows)
    for row in rows:
        if row["event"] in release_vintages.REPORT_CODES:
            row.update(actual=None, previous=None)
            for key in (
                "actual_basis",
                "value_unit",
                "value_date",
                "surprise",
                "revisions",
            ):
                row.pop(key, None)
        if row["actual"] is not None:
            row.setdefault("actual_basis", "Publisher decision")
    vintage_cutoff = None
    if not schedules_only:
        try:
            vintage_cutoff = _vintage_cutoff(root) if cutoff is None else cutoff
            # Editions can arrive while a schedule fetch is in progress.
            release_vintages.enrich(
                root, rows, now=datetime.now(timezone.utc), max_id=vintage_cutoff
            )
            status["publisher_vintages"] = {"status": "ok"}
        except Exception as error:
            if cutoff is not None:
                raise
            vintage_cutoff = None
            status["publisher_vintages"] = {
                "status": "error",
                "detail": redact_sensitive_text(error),
            }
    attach_forecasts(rows, forecasts)
    events = {
        event: dict(
            zip(
                (
                    "name",
                    "country",
                    "category",
                    "importance",
                    "unit",
                    "dashboard",
                    "indicator",
                ),
                values,
            )
        )
        for event, values in sources.DEFINITIONS.items()
    }
    atomic_write_json(
        dict(
            updated_at=datetime.now(timezone.utc).isoformat(),
            events=events,
            releases=rows,
            sources=status,
            vintage_cutoff=vintage_cutoff,
        ),
        root / CALENDAR / "current.json",
    )
    print(f"Macro calendar: {len(rows):,} retained releases", flush=True)
    return bool(rows)


def sync(root=ROOT, request=get, *, schedules_only=False):
    root = Path(root)
    load_environment(root)
    fmp_key = os.getenv("FMP_API_KEY")
    now = datetime.now(timezone.utc)
    base = root / CALENDAR
    state = base / "sources.json"
    with locked(root, "macro_calendar"):
        saved = json.loads(state.read_text()) if state.exists() else {}
        feeds, forecasts = saved.get("feeds", {}), saved.get("forecasts", {})
        status = {}

        def fetch(name, url, params=None, *, public_url=None):
            options = (
                {"user_agent": default_user_agent()}
                if name in ("au-rba", "ca-boc")
                else {}
            )
            try:
                response = request(url, params=params, timeout=16, retries=1, **options)
            except HTTPError as exc:
                if exc.response.status_code == 403 and params is None:
                    capture(
                        root,
                        "macro_calendar",
                        name + "-http-403",
                        exc.response.content,
                        public_url or url,
                    )
                raise
            capture(root, "macro_calendar", name, response.content, public_url or url)
            return response

        def collect(name, load, *, fallback=None):
            try:
                rows = list(load())
                if not rows:
                    raise ValueError(
                        "No recognized scheduled releases in publisher response"
                    )
                feeds[name] = retain(feeds.get(name, []), rows, now)
                status[name] = {"status": "ok"}
            except Exception as error:
                if fallback and not feeds.get(name):
                    feeds[name] = list(fallback())
                unavailable = isinstance(
                    error, HTTPError
                ) and error.response.status_code in (401, 403, 429, 503)
                status[name] = {
                    "status": "unavailable" if unavailable else "error",
                    "detail": redact_sensitive_text(error, (fmp_key,)),
                }
                print(f"{name}: {status[name]['detail']}", file=sys.stderr, flush=True)

        _refresh_publisher_schedules(fetch, collect, now)
        _refresh_fed_statements(fetch, feeds, status, now)
        _refresh_bls_history(fetch, feeds, status)
        _refresh_other_release_archives(root, fetch, collect, feeds, status, now)
        if not schedules_only:
            _refresh_g17(fetch, feeds, status, now)
        rows = merge_schedules(feeds)
        if os.getenv("MACRO_CALENDAR_FMP") == "1" and fmp_key:
            try:
                started = datetime.now(timezone.utc)
                payload = fetch(
                    "fmp",
                    FMP_URL,
                    {
                        "apikey": fmp_key,
                        "from": str(now.date()),
                        "to": str(now.date() + timedelta(days=14)),
                    },
                ).json()
                record_forecasts(
                    rows, forecasts, payload, started, datetime.now(timezone.utc)
                )
                status["fmp"] = {"status": "ok"}
            except Exception as error:
                status["fmp"] = {
                    "status": "error",
                    "detail": redact_sensitive_text(error, (fmp_key,)),
                }
        atomic_write_json({"feeds": feeds, "forecasts": forecasts}, state)
        return _publish(root, rows, forecasts, status, schedules_only=schedules_only)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--schedules-only",
        action="store_true",
        help="collect schedules without reading the catalog",
    )
    args = parser.parse_args()
    raise SystemExit(not sync(schedules_only=args.schedules_only))
