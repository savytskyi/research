"""What the energy catalog actually stores, read from fundamentals.duckdb: per-series record counts, coverage,
freshness inputs and ingestion status, independent of any publication.

Source status used to take its series population and record counts from the published catalog
(data/energy/current.json): with no publication, every publication-backed provider reported 0 records and
``no_data`` although its rows were in DuckDB. ``catalog_coverage`` answers from the native tables instead:

* one set-based aggregate over ``observations`` (current revision of every key) joined with
  ``observation_revisions`` for the value: counts, first/last period, first/last numeric period, highest revision;
* the latest run and the latest successful run of every dataset (``sync_runs``), and the warning counts of that
  successful run (``validation_warnings``), exactly as publication attaches them.

The aggregate runs in the heavy memory slot: the catalog's ART indexes alone take ~110-130 MiB of a light
connection's 158 MiB in production (``duckdb_memory()``, 2026-12-08), and the same join under the light limit made
the provider health report fail with OutOfMemory. It takes ~2.5 s for 110k series / 7M observations on the HDD.

The result is cached (``state/energy_coverage.json.gz``), keyed by the catalog's watermarks
(highest observation revision, sync run and vintage id): it is recomputed only after the catalog changed.
Nothing is materialized per observation; one row per series is returned.
"""

from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path

from .publication_snapshot import dataset_runs

COVERAGE_VERSION = 3
CACHE = "state/energy_coverage.json.gz"
# A heavy slot is shared with publication exports and large ingests; never wait longer than this for it.
SLOT_TIMEOUT = float(os.environ.get("SR_ENERGY_COVERAGE_SLOT_TIMEOUT", "300"))

COVERAGE_SQL = """
SELECT o.series_id, count(*) AS observations, min(o.period) AS first_period, max(o.period) AS last_period,
       count(r.value) AS numeric_observations,
       min(o.period) FILTER (WHERE r.value IS NOT NULL) AS first_value_period,
       max(o.period) FILTER (WHERE r.value IS NOT NULL) AS last_value_period,
       max(o.revision_id) AS max_revision_id
FROM observations o JOIN observation_revisions r ON r.id = o.revision_id
GROUP BY o.series_id"""

SERIES_SQL = """
SELECT s.id, s.source, s.source_series_id, d.dataset, s.frequency, s.country, s.commodity, s.product, s.metric, s.unit, s.scope,
       json_extract_string(s.definition, '$.title') AS title,
       TRY_CAST(json_extract_string(s.definition, '$.stale_after_days') AS DOUBLE) AS stale_after_days
FROM series s JOIN dataset_series d ON d.series_id = s.id"""

WARNINGS_SQL = """
SELECT series_id, code, count(*) FROM validation_warnings
WHERE run_id = ANY(?::BIGINT[]) AND series_id IS NOT NULL GROUP BY series_id, code"""


def watermarks(con):
    """Catalog change markers: any ingestion, run record or vintage moves at least one of them.

    ``observation_heads`` holds the latest revision of every key ever recorded, so its maximum is the highest
    revision id (a narrower scan than observation_revisions)."""
    one = lambda sql: con.execute(sql).fetchone()[0]
    return dict(
        revision=one("SELECT COALESCE(MAX(revision_id), 0) FROM observation_heads"),
        sync_run=one("SELECT COALESCE(MAX(id), 0) FROM sync_runs"),
        run_state=one(
            "SELECT bit_xor(hash(id,status,finished_at,upstream_success_at)) FROM sync_runs"
        ),
        vintage=one("SELECT COALESCE(MAX(id), 0) FROM historical_vintages"),
    )


def excluded_sources(root):
    """Sources never presented (as in energy/publish.py): disabled Asian providers."""
    from backend.collectors.asian_oil.sources import SOURCES as ASIAN_SOURCES

    return {cfg["source"] for cfg in ASIAN_SOURCES.values() if not cfg["enabled"]}


def frozen_datasets(root, *, keep_migrated_history=False):
    """Frozen FRED duplicates (lib/spot_prices.py): stored, never presented beside the canonical EIA series."""
    path = Path(root) / "config/fred_series.json"
    config = json.loads(path.read_text()) if path.exists() else {}
    return {
        ("FRED", name)
        for name, cfg in config.items()
        if cfg.get("collect") is False
        and not (
            keep_migrated_history
            and (
                cfg.get("publisher") or cfg.get("superseded_by", "").startswith("sdmx:")
            )
        )
    }


def _read_cache(root, marks, *, any_marks=False):
    try:
        with gzip.open(Path(root) / CACHE, "rt") as handle:
            cached = json.load(handle)
    except (OSError, ValueError, EOFError):
        return None
    if cached.get("version") == COVERAGE_VERSION and (
        any_marks or cached.get("watermarks") == marks
    ):
        return cached
    return None


def _write_cache(root, value):
    from backend.storage.path_io import atomic_write_bytes

    path = Path(root) / CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(
        path,
        gzip.compress(
            json.dumps(value, separators=(",", ":")).encode(), compresslevel=5, mtime=0
        ),
    )


def _compute(db):
    """One consistent read: coverage aggregate (heavy memory limit), series definitions, runs and warnings."""
    db.storage.database(db.name).release()
    with (
        db.storage._heavy_slot(db.name, timeout=SLOT_TIMEOUT),
        db.read(heavy=True, prefer_snapshot=True) as con,
    ):
        raw = con.con
        marks = watermarks(raw)
        names = (
            "observations",
            "first_period",
            "last_period",
            "numeric_observations",
            "first_value_period",
            "last_value_period",
            "max_revision_id",
        )
        coverage = {
            row[0]: dict(zip(names, row[1:]))
            for row in raw.execute(COVERAGE_SQL).fetchall()
        }
        columns = (
            "id",
            "source",
            "source_series_id",
            "dataset",
            "frequency",
            "country",
            "commodity",
            "product",
            "metric",
            "unit",
            "scope",
            "title",
            "stale_after_days",
        )
        definitions = [
            dict(zip(columns, row)) for row in raw.execute(SERIES_SQL).fetchall()
        ]
        latest = {(r["source"], r["dataset"]): r for r in dataset_runs(raw, 2**63 - 1)}
        success = {
            key: dict(
                id=r["last_success_run_id"],
                finished_at=r["last_success_at"],
                upstream_success_at=r["last_upstream_success_at"],
            )
            for key, r in latest.items()
            if r["last_success_run_id"] is not None
        }
        warning_counts = {}
        for sid, code, count in raw.execute(
            WARNINGS_SQL, [sorted(r["id"] for r in success.values())]
        ).fetchall():
            warning_counts.setdefault(sid, {})[code] = count
    series = []
    for item in definitions:
        stored = coverage.get(item["id"])
        if not stored:
            continue  # no current observation: nothing stored to report (withdrawn or never ingested)
        key = (item["source"], item["dataset"])
        run, ok = latest.get(key, {}), success.get(key, {})
        series.append(
            dict(
                item,
                **stored,
                latest_value_date=stored["last_value_period"],
                sync_status=run.get("status"),
                sync_detail=run.get("detail"),
                last_success_at=ok.get("finished_at"),
                last_upstream_success_at=ok.get("upstream_success_at"),
                warning_counts=warning_counts.get(item["id"], {}),
            )
        )
    series.sort(key=lambda s: s["id"])
    runs = [
        dict(
            source=source,
            dataset=dataset,
            status=run["status"],
            detail=run["detail"],
            finished_at=run["finished_at"],
        )
        for (source, dataset), run in sorted(latest.items())
    ]
    return dict(
        version=COVERAGE_VERSION,
        watermarks=marks,
        computed_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        series=series,
        runs=runs,
    )


def catalog_coverage(root, *, use_cache=True):
    """{'watermarks', 'computed_at', 'series': [per-series stored coverage]} or None without a catalog database.

    Series of disabled Asian providers and frozen FRED duplicates are left out (they are stored, never presented);
    CFTC/ICE take their upstream status from the fetch health, as publication does."""
    from .db import Database

    db = Database(root)
    if not db.exists():
        return None
    with db.read() as con:
        marks = watermarks(con.con)
    value = _read_cache(root, marks) if use_cache else None
    if value is None:
        from backend.storage import LockTimeout

        try:
            value = _compute(db)
        except LockTimeout:
            # The heavy slot stayed busy (a publication export, a large ingest): report the last coverage computed,
            # marked stale, rather than failing the whole provider health report.
            value = _read_cache(root, marks, any_marks=True)
            if value is None:
                raise
            value = dict(value, stale=True)
        else:
            try:
                _write_cache(root, value)
            except OSError:
                pass  # the cache only saves the next report ~3 s
    skip, frozen = excluded_sources(root), frozen_datasets(root)
    from .cot_health import fetch_health

    health = {}
    series = []
    for item in value["series"]:
        if item["source"] in skip or (item["source"], item["dataset"]) in frozen:
            continue
        if item["source"] in ("CFTC", "ICE"):
            fetch = health.setdefault(
                item["source"], fetch_health(root, item["source"])
            )
            item = dict(
                item,
                last_upstream_success_at=fetch.get("last_success_at"),
                sync_status="error"
                if fetch["status"] in ("error", "running")
                else item["sync_status"],
            )
        series.append(item)
    return dict(value, series=series)
