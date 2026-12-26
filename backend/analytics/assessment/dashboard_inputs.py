"""Fingerprint the committed catalog rows used by the current dashboards."""

from hashlib import sha256

from backend.analytics.assessment.response_publication import (
    _encode,
    _version,
    database_inputs,
)
from backend.analytics.inventory_intel.data import (
    events_database,
    wpsr_events_stamp,
    inventory_series,
)
from backend.markets.energy.db import catalog_database
from backend.storage import for_root

STEO_INDEX = "data/derived/steo/index.json"
OPEC_INDEX = "data/derived/opec/index.json"
PRICING_INDEX = "data/derived/pricing/index.json"


def market_series(cfg):
    return sorted(
        {
            ("EIA", sid)
            for comparison in cfg["comparisons"]
            if (sid := comparison["fundamental"].get("series"))
        }
    )


def _catalog_stamp(db, series, producers):
    if db is None:
        return None
    if producers is None:
        sources, codes = map(list, zip(*series)) if series else ([], [])
        where = """(s.source, s.source_series_id) IN
                   (SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]))"""
        params = [sources, codes]
    else:
        where = """s.frequency='monthly' AND
                 ((s.source='EIA International' AND s.metric='production'
                   AND s.product IN ('total_liquids', 'crude_and_condensate'))
                  OR (s.source='JODI' AND s.metric IN ('production', 'exports')
                      AND s.product='crude' AND s.country = ANY(?::VARCHAR[])))"""
        params = [producers]
    with db.storage.database(db.name).read(heavy=True, prefer_snapshot=True) as con:
        rows = con.execute(
            f"""SELECT s.id, hash(s, ds.dataset) FROM series s
                JOIN dataset_series ds ON s.id=ds.series_id AND s.source=ds.source
                WHERE {where} ORDER BY s.rowid""",
            params,
        ).fetchall()
        counts = con.execute(
            """SELECT count(*), bit_xor(hash(series_id, period, revision_id))
               FROM observations WHERE series_id = ANY(?::VARCHAR[])""",
            [[row[0] for row in rows]],
        ).fetchone()
    return [rows, counts]


def _backing_files(storage, route):
    path = storage.database(storage.route(route)).path
    # The WAL can change if a process commits and exits before touching its marker.
    return [
        _version(path.with_suffix(path.suffix + ".wal")),
        *database_inputs(storage, (route,)),
    ]


def scoped_inputs(root, name, cfg, config_version, previous):
    """Reuse the scoped signature while the backing files have not changed."""
    storage = for_root(root)
    catalog = catalog_database(root)
    events = None if name == "supply-demand" else events_database(root)
    probe = [
        _backing_files(storage, "energy.catalog"),
        [str(config_version[0]), config_version[1]],
        [str(events.root), _backing_files(events.storage, "events")]
        if events
        else None,
    ]
    cached = previous.get("probe") or {}
    if probe == cached.get("files"):
        return cached, False
    if name == "supply-demand":
        series = None
        producers = [row["iso2"] for row in cfg["steo"]["producers"]]
    else:
        series = (
            inventory_series(cfg) if name == "inventory-intel" else market_series(cfg)
        )
        producers = None
    try:
        # Share the batch snapshot only when the two routes use the same database.
        if (
            catalog is not None
            and events is not None
            and catalog.storage is events.storage
            and catalog.name == events.name
        ):
            with catalog.storage.database(catalog.name).read(
                heavy=True, prefer_snapshot=True
            ):
                stamps = [
                    _catalog_stamp(catalog, series, producers),
                    wpsr_events_stamp(events),
                ]
        else:
            stamps = [
                _catalog_stamp(catalog, series, producers),
                wpsr_events_stamp(events) if events else None,
            ]
    finally:
        storage.release()
        if events:
            events.storage.release()
    # Include file identity for a restored/replaced database whose revision IDs
    # may coincide with the previous database.
    identities = [
        detail[0] if detail else None
        for detail in (probe[0][-1], probe[2][1][-1] if events else None)
    ]
    return dict(
        files=probe, database=sha256(_encode([identities, stamps])).hexdigest()
    ), True
