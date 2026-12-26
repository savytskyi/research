"""Observation evidence for sources whose polling and publication clocks differ."""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from backend.common.common import read_json
from backend.storage.path_io import read_data_rows
from backend.common.release_schedule import NEW_YORK
from backend.markets.energy import eia930, gas_monthly
from backend.markets.energy.catalog import Catalog, NotPublished
from backend.markets.energy.db import Database
from backend.storage import for_root

from . import freshness


def monthly_gas(root, now):
    configured = gas_monthly.core(gas_monthly.definitions(root))
    published = {}
    try:
        with Catalog(root).at() as view:
            published = dict(gas_monthly.published(view, configured, now))
    except NotPublished:
        pass
    by_period = gas_monthly.coverage(published, configured)
    latest = max(by_period, default=None)
    complete = max(
        (
            period
            for period, inputs in by_period.items()
            if len(inputs) == len(configured)
        ),
        default=None,
    )
    return dict(
        latest=latest,
        complete_through=complete,
        frequency="monthly",
        missing=(
            [
                cfg["description"]
                for name, cfg in configured.items()
                if name not in by_period[latest]
            ]
            if latest
            else []
        ),
        basis="Latest numeric month in the published EIA national balance series",
    )


def generation(root, now):
    def load():
        try:
            with Catalog(root).at() as view:
                return eia930.published_hours(
                    view, datetime.max.replace(tzinfo=timezone.utc)
                )
        except NotPublished:
            return {}

    db = for_root(root).database_for("energy.catalog")
    hours = freshness._memoized(
        ("eia930_hours", str(db.path)), freshness._stamp_paths(db), load
    )
    hours = {hour: value for hour, value in hours.items() if hour <= now}
    latest = max(
        (hour for hour, value in hours.items() if value is not None), default=None
    )
    daily = list(eia930.daily_points(hours))
    complete = max(
        (day["date"] for day in daily if day["observedHours"] == 24), default=None
    )
    day = (latest - eia930.HOUR).date() if latest else None
    coverage = next(
        (p["observedHours"] for p in reversed(daily) if p["date"] == str(day)), None
    )
    return dict(
        latest=latest.isoformat(timespec="seconds") if latest else None,
        complete_through=complete,
        release_reference=complete
        or ((day - timedelta(days=1)).isoformat() if day else None),
        complete_label="Latest complete UTC day",
        covered_period=str(day) if day else None,
        covered_intervals=coverage,
        expected_intervals=24,
        basis="Latest numeric published hour ending (UTC)",
    )


def original_weekly(root, now, report):
    if report == "wngsr":
        from backend.analytics.asof import wngsr_archive as archive

        sources = [
            f"{archive.SOURCE}{kind}/lower48/level"
            for kind in ("report", "weekly_update", "supplement")
        ]
        code = "wngsr/lower48/level"
    else:
        from backend.analytics.asof import wpsr_archive as archive

        sources, code = list(archive.SOURCES), archive.SERIES
    db = Database(root)
    row = None
    if db.exists():
        row = db.execute(
            """SELECT v.period, v.publication_date
               FROM historical_vintages v JOIN series s ON v.series_id=s.id
               WHERE v.source_dataset = ANY(?) AND v.availability_quality=?
                 AND s.source_series_id=? AND v.value IS NOT NULL AND v.availability_date <= ?
               ORDER BY v.period DESC, v.publication_date ASC LIMIT 1""",
            [
                sources,
                archive.QUALITY,
                code,
                now.astimezone(NEW_YORK).date().isoformat(),
            ],
        ).fetchone()
    return dict(
        latest=row["period"] if row else None,
        edition_date=row["publication_date"] if row else None,
        basis=f"Verified original {report.upper()} observation period",
    )


def bank_participation(root, now):
    by_kind = {}
    cutoff = now.astimezone(NEW_YORK).date().isoformat()
    for kind in ("futures", "gross_options"):
        editions = defaultdict(set)
        path = root / f"data/clean/cftc/bank_participation_{kind}.csv"
        for row in read_data_rows(path):
            period = date.fromisoformat(row["observation_date"]).isoformat()
            if period <= cutoff:
                editions[period, row.get("sha256") or row.get("first_seen_at")].add(
                    (row["market"], row["bank_group"])
                )
        required = {
            (market, group)
            for market in ("GC", "SI")
            for group in ("us", "non_us", "total")
        }
        by_kind[kind] = {
            period for (period, _), groups in editions.items() if required <= groups
        }
    latest = max(by_kind["futures"] | by_kind["gross_options"], default=None)
    return dict(
        latest=latest,
        complete_through=max(
            by_kind["futures"] & by_kind["gross_options"], default=None
        ),
        missing=[
            kind.replace("_", " ")
            for kind, periods in by_kind.items()
            if latest and latest not in periods
        ],
        basis="Positions as of the date printed on the retained COMEX report",
    )


def ownership(root, now):
    db = for_root(root).database_for("equities")
    through = {}
    if db.path.exists():
        with db.read() as con:
            for label, table, column in (
                ("SEC 13F position period", "ownership_13f_reports", "period"),
                ("SEC Form 4 filing", "ownership_form4", "filed"),
                ("SEC Schedules 13D/G filing", "ownership_beneficial", "filed"),
                (
                    "FINRA short-interest settlement",
                    "ownership_short_interest",
                    "settlement",
                ),
            ):
                value = con.execute(
                    f"SELECT max({column}) FROM {table} WHERE {column} <= ?",
                    [now.astimezone(NEW_YORK).date()],
                ).fetchone()[0]
                through[label] = value.isoformat() if value else None
    return dict(
        latest=max((day for day in through.values() if day), default=None),
        through=through,
        basis="Latest retained SEC filing, position period or FINRA settlement",
    )


def company_imports(root, now):
    """Newest month among the imported company-level workbooks ('2026-10') and annual revisions ('2025')."""
    state = read_json(root / "state/eia_company.json", {}) or {}
    months = [
        name if len(name) == 7 else f"{name}-12" for name in state.get("files", {})
    ]
    return dict(
        latest=max(months, default=None),
        frequency="monthly",
        basis="Newest month in the imported company-level workbooks",
    )


PROBES = {
    "company_imports": company_imports,
    "monthly_gas": monthly_gas,
    "generation": generation,
    "wngsr": lambda root, now: original_weekly(root, now, "wngsr"),
    "wpsr": lambda root, now: original_weekly(root, now, "wpsr"),
    "bank_participation": bank_participation,
    "ownership": ownership,
}
