"""Coverage of the futures market depth archive."""

from datetime import date, datetime, timedelta, timezone

from backend.research_ai.statistics import days_between
from backend.research_ai.reads.base import Unavailable, plain


def depth_archive(root=None, contract=None, start=None, end=None):
    from backend.markets.market_depth.depth_archive import DepthArchive
    from backend.markets.market_depth.depth_import import CatalogError, NotConfigured

    try:
        archive = DepthArchive()
    except (NotConfigured, CatalogError) as error:
        raise Unavailable(str(error)) from error
    hours = lambda ns: round((ns or 0) / 3.6e12, 1)  # noqa: E731
    if contract:
        last = date.fromisoformat(end) if end else datetime.now(timezone.utc).date()
        first = date.fromisoformat(start) if start else last - timedelta(days=60)
        found = archive.calendar(contract, first, last)
        return dict(
            contract=contract,
            session_rule=found["session_rule"],
            earliest=plain(_ns(found["earliest_ns"])),
            latest=plain(_ns(found["latest_ns"])),
            closed_dates=[str(d) for d in found["closed_dates"]],
            sessions=[
                dict(
                    date=str(d["session_date"]),
                    status=d["session_status"],
                    coverage_percent=d["coverage_pct"],
                    observed_hours=hours(d["observed_ns"]),
                    usable_hours=hours(d["usable_ns"]),
                    missing_hours=hours(d["missing_ns"]),
                    outages=d["outage_count"],
                )
                for d in found["days"]
            ],
        )
    inventory = archive.inventory(selection=True)
    with archive.catalog() as db:
        recorded = db.execute(
            """SELECT exchange, symbol, list(DISTINCT session_date ORDER BY session_date)
               FROM coverage_daily WHERE first_recorded_ns IS NOT NULL GROUP BY 1, 2"""
        ).fetchall()
    dates = {f"{e}:{s}": [str(d) for d in days] for e, s, days in recorded}
    contracts, unique = [], set()
    for item in inventory["contracts"]:
        if root and str(item["root"]).upper() != root.upper():
            continue
        history = item["history"]
        days = dates.get(item["id"], [])
        unique.update(days)
        contracts.append(
            dict(
                contract=item["id"],
                root=item["root"],
                exchange=item["exchange"],
                first_date=days[0] if days else None,
                last_date=days[-1] if days else None,
                recorded_dates=history["recorded_dates"],
                complete_dates=history["complete_dates"],
                partial_dates=history["partial_dates"],
                quarantined_dates=history["quarantined_dates"],
                observed_hours=hours(history["observed_ns"]),
                usable_hours=hours(history["usable_ns"]),
                missing_hours=hours(history["missing_ns"]),
            )
        )
    days = sorted(unique)
    return dict(
        publication=archive.publication.get("dataset_version"),
        recordings_in_archive=len(archive.recordings),
        events_in_archive=sum(r.get("rows") or 0 for r in archive.recordings.values()),
        root=root,
        unique_recorded_dates=len(days),
        first_date=days[0] if days else None,
        last_date=days[-1] if days else None,
        calendar_span_days=days_between(days[0], days[-1]) if days else 0,
        contracts=contracts,
        roots=sorted({str(c["root"]) for c in inventory["contracts"]}),
        definitions=dict(
            recorded_dates="Exchange session dates with any recorded order book data for that contract",
            unique_recorded_dates="Session dates recorded for at least one listed contract. Contracts overlap, so do not add them up",
            observed_hours="Session time with recorded events",
            usable_hours="Recorded time with a verified order book, added up over the recordings. It can exceed observed_hours, which counts no time for some sessions that were recorded but not accepted",
            record_type="Order book and trade events, not periodic snapshots",
        ),
    )


def _ns(value):
    return datetime.fromtimestamp(value / 1e9, timezone.utc) if value else None
