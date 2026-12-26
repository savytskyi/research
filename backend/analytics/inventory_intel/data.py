"""Read-only inputs for Inventory Intelligence.

* EIA weekly series from the energy catalog (fundamentals.duckdb; formerly data/energy/catalog.sqlite3).
* OECD commercial stocks from the archived STEO releases (data/derived/steo), as reported history only.
* WPSR first-release actuals, release times and recorded consensus from the event tables (fundamentals.duckdb;
  EVENTS_DB, a former events.sqlite3 path, selects another root).

Point in time: with ``as_of``, an observation is used only once its scheduled release time has passed, with the
value in force at that moment when the catalog's revision chain records one. Periods captured only later (the
initial import) keep their earliest stored value and are counted as ``later_vintage``.
"""

import json
import os
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.analytics.supply_demand.data import (
    InputError,
    historical_points,
    read_steo_release,
    steo_cache_key,
    cached_steo_rows,
    cache_steo_rows,
    steo_index,
)
from backend.collectors.steo.publication import available_at
from backend.markets.energy.db import (
    Database,
    catalog_database,
    root_from_legacy_path,
)
from backend.markets.energy.db import catalog_snapshot as catalog_snapshot
from backend.markets.energy.store import current_rows
from backend.markets.energy.units import convert

EVENTS_DB = "data/events/events.sqlite3"  # former SQLite path; EVENTS_DB may point at another root's copy

NEW_YORK = ZoneInfo("America/New_York")
STEO_DIR = "data/derived/steo"
CACHE_DIR = "data/derived/inventory_intel"
EIA_HISTORY_URL = (
    "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={sid}&f={f}"
)


@dataclass(frozen=True)
class Obs:
    period: str  # YYYY-MM-DD: week ending, or the first day of the month
    value: float
    released_at: str | None  # scheduled publication instant (UTC ISO)


@dataclass
class SeriesData:
    key: str
    title: str
    source: str
    source_series_id: str
    frequency: str
    unit: str
    points: list = field(default_factory=list)
    breaks: list = field(
        default_factory=list
    )  # [{period, reason}]: history before a break is not comparable
    vintage: dict = field(default_factory=dict)  # how the values were selected
    source_url: str | None = None
    catalog_id: str | None = None
    dataset: str | None = None


def inventory_series(cfg, *, include_cover=True):
    return sorted(
        {
            (row["source"], row["source_series_id"])
            for row in cfg["metrics"]
            if row["source"] != "STEO" and (include_cover or row["group"] != "cover")
        }
        | {("EIA", row["source_series_id"]) for row in cfg["flows"]}
        | {("EIA", cfg["crude_balance"]["total_stocks_series_id"])}
    )


def weekly_series(data, target):
    """Normalize weekly operands before any comparisons or stock arithmetic."""
    if data is None or data.frequency != "weekly":
        return None
    if data.unit == target:
        return data
    try:
        points = [
            replace(p, value=convert(p.value, data.unit, target).value)
            for p in data.points
        ]
    except (ValueError, TypeError):
        return None
    return replace(data, unit=target, points=points)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def wpsr_rule_release(period):
    """WPSR rule: Wednesday 10:30 ET after the week ending Friday (lib/release_schedule.py)."""
    d = date.fromisoformat(period[:10])
    return _iso(datetime.combine(d + timedelta(days=5), time(10, 30), NEW_YORK))


def parse_instant(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class CatalogUnavailable(RuntimeError):
    """The energy catalog database does not exist under this root."""


def events_database(root):
    legacy = os.environ.get("EVENTS_DB") or Path(root) / EVENTS_DB
    return Database(root_from_legacy_path(legacy, EVENTS_DB), "events")


def wpsr_events_stamp(db):
    if not db.exists():
        return None
    with db.storage.database(db.name).read(heavy=True, prefer_snapshot=True) as con:
        events = con.execute(
            """SELECT count(*), bit_xor(hash(id, reference_period, scheduled_at, released_at, first_seen_at))
               FROM events WHERE event_type='eia_wpsr'"""
        ).fetchone()
        metrics = con.execute(
            """SELECT count(*), bit_xor(hash(m))
               FROM event_metrics m JOIN events e ON e.id=m.event_id
               WHERE e.event_type='eia_wpsr'"""
        ).fetchone()
    return [events, metrics]


class Events:
    """WPSR rows from the events database: release times, first-release actuals and recorded consensus."""

    def __init__(self, root):
        db = events_database(root)
        db = db if db.exists() else None
        self.release = {}
        self.metrics = {}
        if db is None:
            self.available = False
            return
        self.available = True
        with db.read() as con:
            for row in con.execute(
                """SELECT reference_period, scheduled_at, released_at FROM events WHERE event_type='eia_wpsr' """
            ):
                self.release[row["reference_period"][:10]] = (
                    row["released_at"] or row["scheduled_at"]
                )
            for row in con.execute("""SELECT e.reference_period, e.first_seen_at, m.* EXCLUDE (position) FROM event_metrics m JOIN events e ON e.id=m.event_id
                                      WHERE e.event_type='eia_wpsr' """):
                self.metrics[(row["reference_period"][:10], row["metric"])] = dict(row)

    def released_at(self, period):
        value = self.release.get(period[:10])
        return _iso(parse_instant(value)) if value else wpsr_rule_release(period)

    def metric(self, period, metric):
        return self.metrics.get((period[:10], metric))


class Catalog:
    """Energy-catalog reads. Each call opens one short read connection (joining an open read of the request, see
    inventory_intel.api.handle, so a whole request reads one committed snapshot)."""

    def __init__(self, root, *, provenance="reconstructed"):
        self.provenance = provenance
        self.db = catalog_database(root)
        if self.db is None:
            raise CatalogUnavailable("energy catalog database missing")

    def close(self):
        """Nothing is held between calls."""

    def series(
        self, source, source_series_id, events, as_of=None, release_from_metadata=False
    ):
        """`release_from_metadata`: for non-EIA sources, read each observation's release time from its native
        `published_at` (Mysteel stores it) instead of leaving it unknown. Off by default so other callers are unchanged."""
        with self.db.read() as con:
            # Every series has exactly one dataset_series row (energy/store.py writes both together); rowid order =
            # insertion order, the order the former SQLite scan returned (the first matching series wins).
            row = con.execute(
                """SELECT s.id, s.frequency, s.unit, s.definition, ds.dataset FROM dataset_series ds
                JOIN series s ON s.id=ds.series_id WHERE ds.source=? AND s.source=? AND s.source_series_id=? ORDER BY s.rowid""",
                (source, source, source_series_id),
            ).fetchone()
            if row is None:
                return None
            definition = json.loads(row["definition"])

            def publication(period, metadata):
                if source == "EIA" and row["frequency"] == "weekly":
                    return events.released_at(period)
                if release_from_metadata and source != "EIA":
                    native = json.loads(metadata or "{}").get("native", {})
                    return native.get("published_at") or None
                return None

            if as_of is None:
                rows = current_rows(con, row["id"], "period, value, metadata")
                chosen, later, excluded, editions = (
                    [(r["period"], r["value"], r["metadata"]) for r in rows],
                    0,
                    0,
                    {},
                )
            else:
                editions = {}
                from backend.analytics.asof.wpsr_archive import STOCKS, levels

                if (
                    source == "EIA"
                    and source_series_id in STOCKS
                    and row["unit"] == "kb"
                ):
                    # A publication day supplies day precision. Wait until it is over in New York.
                    editions = {
                        v["period"]: (v["value"] * 1000, v["publication_date"])
                        for v in levels(con, source_series_id)
                        if v["publication_date"]
                        < as_of.astimezone(NEW_YORK).date().isoformat()
                    }
                chosen, later, excluded = self._as_of(
                    con, row["id"], as_of, publication, editions, self.provenance
                )
        points, previous_native, breaks = [], None, []
        for period, value, metadata in chosen:
            if value is None:
                continue
            native = json.loads(metadata or "{}").get("native", {})
            released = publication(period, metadata)
            if period in editions:
                day = date.fromisoformat(editions[period][1]) + timedelta(days=1)
                released = _iso(datetime.combine(day, time.min, NEW_YORK))
            if as_of is not None and (
                released is None or parse_instant(released) > as_of
            ):
                continue
            signature = (native.get("units"), native.get("series-description"))
            if previous_native and all(signature) and signature != previous_native:
                breaks.append(
                    dict(
                        period=period[:10],
                        reason=f"source definition changed: {previous_native[1]} ({previous_native[0]}) "
                        f"-> {signature[1]} ({signature[0]})",
                    )
                )
            if all(signature):
                previous_native = signature
            points.append(Obs(period[:10], float(value), released))
        frequency = row["frequency"]
        return SeriesData(
            key=f"catalog:{row['id']}",
            title=definition.get("title") or source_series_id,
            source=source,
            source_series_id=source_series_id,
            frequency=frequency,
            unit=row["unit"],
            points=points,
            breaks=breaks,
            vintage=dict(
                basis="current" if as_of is None else self.provenance,
                available=len(points),
                excluded=excluded,
                later_vintage=later,
                publisher_editions=len(editions),
            ),
            source_url=EIA_HISTORY_URL.format(
                sid=source_series_id,
                f={"weekly": "W", "monthly": "M"}.get(frequency, "W"),
            )
            if source == "EIA"
            else (definition.get("metadata") or {}).get("source_url"),
            catalog_id=row["id"],
            dataset=row["dataset"],
        )

    def jodi_stocks(self, codes):
        """Current JODI CLOSTLV/KBBL observations per country for each product code, null values included.

        Observations are read per series id: a join filtered on series columns makes SQLite scan every observation."""
        out = []
        with self.db.read() as con:
            for code in codes:
                for s in con.execute(
                    """SELECT s.id, s.country, s.unit FROM dataset_series ds JOIN series s ON s.id=ds.series_id
                        WHERE ds.source='JODI' AND s.source='JODI' AND s.source_series_id=? ORDER BY s.rowid""",  # see series()
                    (f"{code}/CLOSTLV/KBBL",),
                ).fetchall():
                    rows = current_rows(con, s["id"], "period, value, metadata")
                    out.append(
                        dict(
                            code=code,
                            country=s["country"],
                            unit=s["unit"],
                            observations=[
                                (
                                    r["period"][:7],
                                    r["value"],
                                    json.loads(r["metadata"] or "{}").get("native", {}),
                                )
                                for r in rows
                            ],
                        )
                    )
        return out

    @staticmethod
    def _as_of(con, sid, as_of, publication, editions, provenance):
        """Value in force at as_of from the revision chain; the earliest stored value when captured later."""
        rows = con.execute(
            """SELECT period, value, metadata, available_at, is_deleted FROM observation_revision_availability
            WHERE series_id=? ORDER BY period, id""",
            (sid,),
        ).fetchall()
        out, later, excluded = [], 0, 0
        recovered = dict(editions)
        editions.clear()
        for period, revisions in groupby(rows, key=lambda row: row["period"]):
            # In revision order, keep the last known value, including deletions.
            # ISO text does not sort chronologically across fractional seconds.
            group = list(revisions)
            known = [
                r
                for r in group
                if r["available_at"] is not None
                and parse_instant(r["available_at"]) <= as_of
            ]
            edition = recovered.pop(period, None)
            if not known and edition is not None:
                editions[period] = edition
                out.append((period, edition[0], "{}"))
                continue
            if known and provenance == "strict":
                newest = max(parse_instant(r["available_at"]) for r in known)
                known = [r for r in known if parse_instant(r["available_at"]) == newest]
                if (
                    len({(r["is_deleted"], r["value"], r["metadata"]) for r in known})
                    != 1
                ):
                    excluded += 1
                    continue
            pick = known[-1] if known else group[0]
            if pick["is_deleted"]:
                continue
            if not known:
                released = publication(period, pick["metadata"])
                if released is None or parse_instant(released) > as_of:
                    continue
                if provenance == "strict":
                    excluded += 1
                    continue
                later += 1
            out.append((period, pick["value"], pick["metadata"]))
        for period, edition in recovered.items():
            editions[period] = edition
            out.append((period, edition[0], "{}"))
        return sorted(out), later, excluded


# STEO ------------------------------------------------------------------------------------------------------
def steo_compatible(meta):
    """Same measured quantity: an end-of-period stock level in million barrels.

    From 2015-08 to 2018-01 the archived code held net inventory withdrawals in mb/d, a different quantity; those
    releases are excluded rather than mixed into a level series."""
    context = (meta.get("context") or "").lower()
    return (
        meta.get("unit") == "million bbl"
        and "withdrawal" not in context
        and "inventor" in context
    )


def steo_vintages(root, code, as_of=None):
    """[(vintage, released, meta, [(period, value)])] for releases holding code, cached per archive index."""
    try:
        items, digest = steo_index(root, as_of, all_editions=True)
    except (InputError, OSError, ValueError) as error:
        return [], str(error)
    key = steo_cache_key(root, items, digest)
    cache = Path(root) / CACHE_DIR / f"steo_{code}.json"
    key["code"] = code
    cached = cached_steo_rows(cache, key, "vintages")
    if cached is not None:
        return cached, None
    out = []
    for item in items:
        try:
            release = read_steo_release(root, item)
        except (InputError, OSError, ValueError) as error:
            return [], str(error)
        meta = release.get("series", {}).get(code)
        if not meta:
            continue
        history = [
            [p["period"], p["value"]]
            for p in historical_points(release.get("curves", {}).get(code, []))
        ]
        out.append(
            dict(
                vintage=item["vintage"],
                released=item["released"],
                publication=item["publication"],
                file=item["file"],
                sha256=item.get("sha256"),
                source=release.get("source"),
                meta={
                    k: meta.get(k)
                    for k in (
                        "label",
                        "unit",
                        "context",
                        "definition",
                        "table",
                        "frequency",
                    )
                },
                history=history,
            )
        )
    cache_steo_rows(root, items, cache, key, "vintages", out)
    return out, None


def steo_series(root, code, as_of=None):
    """Each month's value from the newest compatible release (released by as_of) that reports it as history."""
    usable, problem = steo_vintages(root, code, as_of)
    if problem:
        return None, problem
    if not usable:
        return (
            None,
            "no STEO release holding this series was published by the requested date",
        )
    newest = next((v for v in reversed(usable) if steo_compatible(v["meta"])), None)
    if newest is None:
        return None, "no compatible historical STEO inventory level"
    values, origin, excluded = {}, {}, []
    for v in reversed(usable):
        if not steo_compatible(v["meta"]):
            excluded.append(v["vintage"])
            continue
        for period, value in v["history"]:
            key = f"{period}-01" if len(period) == 7 else period[:10]
            if key not in values:
                values[key], origin[key] = float(value), v
    points = [Obs(p, values[p], _iso(available_at(origin[p]))) for p in sorted(values)]
    meta = newest["meta"]
    data = SeriesData(
        key=f"steo:{code}",
        title=f"{meta.get('label')}: {meta.get('context')}",
        source="EIA STEO",
        source_series_id=code,
        frequency="monthly",
        unit=meta.get("unit") or "",
        points=points,
        vintage=dict(
            basis="stitched_steo_history",
            newest_release=newest["vintage"],
            newest_released=newest["released"],
            releases_used=len({origin[p]["vintage"] for p in values}),
            excluded_releases=sorted(excluded),
            note="Each month comes from the newest compatible release that still reported it as history; "
            "older months therefore carry older vintages. Releases where this code held net withdrawals "
            "(mb/d) are excluded.",
        ),
        source_url=newest.get("source"),
    )
    return data, None
