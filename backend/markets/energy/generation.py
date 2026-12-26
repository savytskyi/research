"""Publish an energy catalog generation into fundamentals.duckdb.

Replaces the file publication (one immutable JSON object per series under data/energy/objects and the
data/energy/current.json pointer: 110,321 files, 4.4 GB duplicating the observations already in this database, and a
6.5-hour publication on the external HDD). A generation stores only derived information:

* ``energy_series_derived``: one row per series whose derived information changed (energy/derive.py), typed columns
  plus JSON for nested structures; unchanged series keep their row (``superseded_at`` versioning, see the migration);
* ``energy_overview_groups``: Global Overview cohorts (members, observation periods);
* ``energy_source_health``: collector health shown with the generation;
* ``energy_publication_sources``: the revision cutoff per source; ``energy_publications``: the generation itself.

Observations are never copied: readers (energy/catalog.py) query ``observation_revisions`` at the cutoffs.

Atomic visibility. The publication runs under state/energy.lock (held by every catalog writer). Its rows are written
in bounded batches (``SR_ENERGY_PUBLISH_BATCH`` rows per transaction) while its ``energy_publications`` row is
'building'; readers use only 'published' generations. One short final transaction re-checks that the catalog did not
change since the export (watermarks), records cutoffs and health and marks the generation 'published'. A failure marks
it 'failed'; the next publication deletes its rows and undoes its ``superseded_at`` marks. No lock is held while
Python derives: the snapshot is exported first (one read, heavy slot), then the database is free between batches.
"""

from collections import defaultdict
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pyarrow as pa

from backend.storage.path_io import atomic_write_bytes
from backend.common.common import atomic_write_json, utc_now
from .derive import DERIVATION_VERSION, Context, comparable, derive, stored_item
from .overview import COHORT_FIELDS, METRICS
from .prepared import VIEWS, comparison_key, matches, page_matches
from .publication_snapshot import Snapshot, watermarks
from .quality import RULESET_VERSION
from .store import dump

BATCH_ROWS = max(100, int(os.environ.get("SR_ENERGY_PUBLISH_BATCH", "5000")))
# A spill directory of a dead process older than this is removed when a publication starts (seconds).
STALE_TEMP_SECONDS = int(os.environ.get("SR_ENERGY_STALE_TEMP_SECONDS", "3600"))


def ruleset():
    return f"derive {DERIVATION_VERSION}; quality {RULESET_VERSION}"


def _code_version(root):
    try:
        return (
            subprocess.run(
                ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
            or None
        )
    except (OSError, subprocess.SubprocessError):
        return None


# ---------------------------------------------------------------------------------------------------- rows
SERIES_SCHEMA = pa.schema(
    [
        ("series_id", pa.string()),
        ("generation", pa.int64()),
        ("retired", pa.bool_()),
        ("source", pa.string()),
        ("row_sha256", pa.string()),
        ("history_sha256", pa.string()),
        ("values_sha256", pa.string()),
        ("dataset", pa.string()),
        ("source_series_id", pa.string()),
        ("country", pa.string()),
        ("region", pa.string()),
        ("commodity", pa.string()),
        ("product", pa.string()),
        ("metric", pa.string()),
        ("frequency", pa.string()),
        ("unit", pa.string()),
        ("scope", pa.string()),
        ("origin_country", pa.string()),
        ("destination_country", pa.string()),
        ("facility", pa.string()),
        ("title", pa.string()),
        ("priority", pa.int32()),
        ("first_date", pa.string()),
        ("last_period", pa.string()),
        ("observations", pa.int64()),
        ("numeric_observations", pa.int64()),
        ("latest_date", pa.string()),
        ("latest_value", pa.float64()),
        ("max_revision_id", pa.int64()),
        ("quality_status", pa.string()),
        ("has_data", pa.bool_()),
        ("public", pa.bool_()),
        ("views", pa.list_(pa.string())),
        ("sections", pa.list_(pa.string())),
        ("country_codes", pa.list_(pa.string())),
        ("comparison_key", pa.string()),
        ("comparable_key", pa.string()),
        ("overview_key", pa.string()),
        ("item_json", pa.string()),
        ("warnings_json", pa.string()),
        ("extras_json", pa.string()),
    ]
)
SERIES_COLUMNS = [f.name for f in SERIES_SCHEMA]
GROUP_SCHEMA = pa.schema(
    [
        ("key", pa.string()),
        ("generation", pa.int64()),
        ("retired", pa.bool_()),
        ("source", pa.string()),
        ("row_sha256", pa.string()),
        ("metric", pa.string()),
        ("commodity", pa.string()),
        ("product", pa.string()),
        ("frequency", pa.string()),
        ("unit", pa.string()),
        ("scope", pa.string()),
        ("count", pa.int64()),
        ("periods", pa.list_(pa.string())),
        ("members_json", pa.string()),
    ]
)
GROUP_COLUMNS = [f.name for f in GROUP_SCHEMA]
OVERVIEW_MEMBER_FIELDS = (
    "id",
    "title",
    "country",
    "region",
    "source",
    "source_series_id",
    "metric",
    "commodity",
    "product",
    "frequency",
    "unit",
    "scope",
    "priority",
)


def is_public(item):
    """In the general catalog: everything but bilateral Comtrade pairs (served by country trade pages)."""
    return item["source"] != "UN Comtrade" or item["scope"] == "national"


def overview_cohort(meta):
    """Global Overview cohort key of a series definition, or None (energy/overview.py prepare_overview rules)."""
    if not meta.get("country"):
        return None
    if (
        meta.get("facility")
        or meta.get("origin_country")
        or meta.get("destination_country")
        or (meta.get("metadata") or {}).get("partner_kind")
    ):
        return None
    if meta["metric"] not in METRICS or (
        meta["commodity"] != "oil" and meta["metric"] != "rig_count"
    ):
        return None
    return hashlib.sha256(
        dump([meta.get(k) for k in COHORT_FIELDS]).encode()
    ).hexdigest()[:32]


def series_row(generation, derived):
    item = derived["item"]
    stored = dump(stored_item(item))
    warnings = dump(derived["warnings"])
    extras = dump(derived["extras"]) if derived["extras"] else None
    summary = item.get("summary") or {}
    public = is_public(item)
    data = summary.get("latest_value") is not None
    listed = data and public
    codes = {item.get("country")}
    if item["source"] == "ENTSOG":
        codes.update((item.get("origin_country"), item.get("destination_country")))
    row = dict(
        series_id=item["id"],
        generation=generation,
        retired=False,
        source=item["source"],
        history_sha256=derived["history_sha256"],
        values_sha256=derived["values_sha256"],
        dataset=item["dataset"],
        source_series_id=item.get("source_series_id"),
        country=item.get("country"),
        region=item.get("region"),
        commodity=item.get("commodity"),
        product=item.get("product"),
        metric=item.get("metric"),
        frequency=item.get("frequency"),
        unit=item.get("unit"),
        scope=item.get("scope"),
        origin_country=item.get("origin_country"),
        destination_country=item.get("destination_country"),
        facility=item.get("facility"),
        title=item.get("title"),
        priority=item.get("priority"),
        first_date=item.get("first_date"),
        last_period=item.get("last_period"),
        observations=item["observations"],
        numeric_observations=sum(p["value"] is not None for p in derived["points"]),
        latest_date=summary.get("latest_date"),
        latest_value=summary.get("latest_value"),
        max_revision_id=derived["max_revision_id"],
        quality_status=(item.get("quality") or {}).get("status"),
        has_data=data,
        public=public,
        views=[v for v in VIEWS if page_matches(item, v)] if listed else [],
        sections=[v for v in VIEWS if v != "data-sources" and matches(item, v)]
        if listed
        else [],
        country_codes=sorted(codes - {None}) if listed else [],
        comparison_key=comparison_key(item) if listed and item.get("country") else None,
        comparable_key=comparable(item),
        overview_key=overview_cohort(item),
        item_json=stored,
        warnings_json=warnings,
        extras_json=extras,
    )
    row["row_sha256"] = hashlib.sha256(
        "\n".join(
            (
                stored,
                warnings,
                extras or "",
                derived["history_sha256"],
                dump(row["views"]),
                dump(row["sections"]),
            )
        ).encode()
    ).hexdigest()
    return row


def retired_row(generation, series_id, source):
    row = dict.fromkeys(SERIES_COLUMNS)
    row.update(
        series_id=series_id,
        generation=generation,
        retired=True,
        source=source,
        views=[],
        sections=[],
        country_codes=[],
    )
    return row


# ---------------------------------------------------------------------------------------------------- health
def catalog_source_health(root, runs):
    """Collector health published with the catalog (as energy/publish.py built it for current.json)."""
    from .cot_health import fetch_health

    root = Path(root)
    read = lambda name: (
        json.loads((root / name).read_text()) if (root / name).exists() else None
    )
    health = {}
    if (value := read("state/comtrade_sync.json")) is not None:
        health["UN Comtrade"] = value
    for source in ("CFTC", "ICE"):
        health[source] = fetch_health(root, source)
    if (value := read("state/gie_sync.json")) is not None:
        health["GIE"] = {k: v for k, v in value.items() if k != "files"}
    if (value := read("state/entsog_sync.json")) is not None:
        health["ENTSOG"] = value
    if (value := read("state/energy_institute_primary_health.json")) is not None:
        health["Energy Institute historical primary energy"] = value
    if (value := read("state/energy_institute_health.json")) is not None:
        health["Energy Institute"] = value
    if value := read("state/aviation_activity.json"):
        health["Aviation activity"] = value
    health = {
        k: {f: v for f, v in value.items() if f != "availability"}
        for k, value in health.items()
    }
    for run in runs:
        if (
            run["source"] in ("UN Comtrade", "ENTSOG")
            and run["dataset"] == "collection"
            and run["status"] == "error"
        ):
            health.setdefault(run["source"], {}).update(
                status="error", detail=run["detail"]
            )
    return health


def health_rows(generation, root, runs):
    from .source_health import external_health

    rows = []
    for kind, values in (
        ("catalog", catalog_source_health(root, runs)),
        ("external", external_health(root)),
    ):
        for source, value in sorted(values.items()):
            rows.append(
                [
                    generation,
                    kind,
                    source,
                    value.get("status") or value.get("poll_status"),
                    value.get("detail")
                    if isinstance(value.get("detail"), str)
                    else None,
                    json.dumps(value, sort_keys=True, default=str),
                ]
            )
    return rows


# ---------------------------------------------------------------------------------------------------- temp files
def _pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _open_paths():
    """Absolute paths of files open in any process (lsof), or None when lsof is unavailable."""
    try:
        out = subprocess.run(
            ["lsof", "-F", "n", "+c", "0"], capture_output=True, text=True, timeout=60
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {line[1:] for line in out.splitlines() if line.startswith("n/")}


def clean_stale_temp(temp_dir, *, now=None, min_age=None):
    """Remove spill directories of energy publications that no longer run; returns [(path, bytes)].

    New directories are named ``energy_publish_<pid>_<random>``: removed when that process is gone. Older
    ``energy_publish_<random>`` names carry no owner: removed only when older than ``min_age`` and no process has a
    file open in them (lsof); without lsof they are kept. A directory of a live process is never touched."""
    temp_dir = Path(temp_dir)
    now = now or time.time()
    min_age = STALE_TEMP_SECONDS if min_age is None else min_age
    removed, open_paths = [], None
    for path in sorted(temp_dir.glob("energy_publish_*")):
        if not path.is_dir():
            continue
        match = re.fullmatch(r"energy_publish_(\d+)_.+", path.name)
        if match:
            if _pid_alive(int(match.group(1))):
                continue
        else:
            try:
                age = now - path.stat().st_mtime
            except FileNotFoundError:
                continue
            if age < min_age:
                continue
            open_paths = _open_paths() if open_paths is None else open_paths
            if open_paths is None or any(
                p.startswith(str(path) + "/") for p in open_paths
            ):
                continue
        size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        shutil.rmtree(path, ignore_errors=True)
        removed.append((str(path), size))
    return removed


# ---------------------------------------------------------------------------------------------------- publication
def _insert(con, table, schema, rows):
    if not rows:
        return
    name = f"_energy_insert_{table}"
    frame = pa.Table.from_pylist(rows, schema=schema)
    con.register(name, frame)
    try:
        columns = ", ".join(schema.names)
        con.execute(f"INSERT INTO {table} ({columns}) SELECT {columns} FROM {name}")
    finally:
        con.unregister(name)


def _supersede(con, table, key, generation, keys):
    """Mark the current rows of ``keys`` as replaced by ``generation`` (set-based, inside the batch transaction)."""
    if keys:
        con.execute(
            f"UPDATE {table} SET superseded_at = ? WHERE {key} = ANY(?::VARCHAR[]) "
            "AND superseded_at IS NULL AND generation < ?",
            [generation, sorted(keys), generation],
        )


def recover(db):
    """Undo generations that never published (a killed or failed publication): mark interrupted 'building' rows
    failed, delete their derived rows and reset the superseded_at marks they set. Caller holds state/energy.lock."""
    with db.write() as con:
        raw = con.con
        raw.execute(
            "UPDATE energy_publications SET status = 'failed', "
            "detail = COALESCE(detail, 'interrupted before publication') WHERE status = 'building'"
        )
        failed = [
            r[0]
            for r in raw.execute(
                "SELECT generation FROM energy_publications WHERE status = 'failed'"
            ).fetchall()
        ]
        if not failed:
            return []
        counts = {}
        for table in ("energy_series_derived", "energy_overview_groups"):
            raw.execute(
                f"UPDATE {table} SET superseded_at = NULL WHERE superseded_at = ANY(?::BIGINT[])",
                [failed],
            )
            counts[table] = raw.execute(
                f"DELETE FROM {table} WHERE generation = ANY(?::BIGINT[])", [failed]
            ).fetchall()[0][0]
        raw.execute(
            "DELETE FROM energy_source_health WHERE generation = ANY(?::BIGINT[])",
            [failed],
        )
        raw.execute(
            "DELETE FROM energy_publication_sources WHERE generation = ANY(?::BIGINT[])",
            [failed],
        )
        return [dict(generations=failed, **counts)] if any(counts.values()) else []


def _current_keys(con, table, key, sources):
    """{key: (row_sha256, source)} of the current (not retired, not superseded) rows of ``sources`` (None = all)."""
    where, params = (
        ("AND source = ANY(?::VARCHAR[])", [sorted(sources)]) if sources else ("", [])
    )
    return {
        r[0]: (r[1], r[2])
        for r in con.execute(
            f"SELECT {key}, row_sha256, source FROM {table} WHERE superseded_at IS NULL AND NOT retired {where}",
            params,
        ).fetchall()
    }


def latest_generation(con):
    row = con.execute(
        "SELECT generation FROM energy_publications WHERE status = 'published' "
        "ORDER BY generation DESC LIMIT 1"
    ).fetchone()
    return row[0] if row else None


def publish(store, *, sources=None, today=None, log=print):
    """Derive and publish one generation (all sources, or ``sources`` only); returns its summary dict.

    Must run under state/energy.lock. Raises when the catalog changed during publication or on any error; the
    generation is then 'failed' and invisible, and the previous one stays current."""
    root, db = store.root, store.db
    started, started_at = time.time(), utc_now()
    settings = db.storage.settings
    removed = clean_stale_temp(settings.temp_dir)
    if removed:
        log(
            f"Energy publication: removed {len(removed)} stale spill directories "
            f"({sum(size for _, size in removed) / 2**20:.0f} MiB): {', '.join(p for p, _ in removed)}"
        )
    recovered = recover(db)
    if recovered:
        log(f"Energy publication: discarded unpublished generations {recovered}")
    from .comtrade_ingest import APPLYING

    with db.read() as con:
        previous = latest_generation(con.con)
        scope = set(sources) if sources and previous is not None else None
        pending = con.execute(
            "SELECT source, dataset FROM sync_runs WHERE status=? ORDER BY source, dataset",
            [APPLYING],
        ).fetchall()
        for source in sorted({source for source, _ in pending}):
            if scope is not None and source not in scope:
                continue
            datasets = ", ".join(
                dataset for owner, dataset in pending if owner == source
            )
            label = "Comtrade" if source == "UN Comtrade" else source
            if previous is None:
                raise ValueError(f"{label} normalization incomplete: {datasets}")
            if scope is None:
                scope = {r[0] for r in con.execute("SELECT id FROM sources").fetchall()}
            scope.discard(source)
            if not scope:
                raise ValueError(f"{label} normalization incomplete: {datasets}")
            log(f"Keeping the published {label} cutoff while recovering {datasets}")
    snapshot = Snapshot(store, scope, overview=False)
    generation = None
    try:
        marks = snapshot.marks
        with db.write() as con:
            generation = con.con.execute(
                "INSERT INTO energy_publications (generation, status, scope, sources, started_at, revision_cutoff, "
                "vintage_cutoff, sync_run_cutoff, ruleset, code_version) VALUES (nextval('energy_publication_seq'), "
                "'building', ?, ?, ?, ?, ?, ?, ?, ?) RETURNING generation",
                [
                    "sources" if scope else "full",
                    sorted(scope) if scope else None,
                    started_at,
                    marks["revision"],
                    marks["vintage"],
                    marks["sync_run"],
                    ruleset(),
                    _code_version(root),
                ],
            ).fetchone()[0]
        with db.read() as con:
            current = _current_keys(
                con.con, "energy_series_derived", "series_id", scope
            )
            current_groups = _current_keys(
                con.con, "energy_overview_groups", "key", scope
            )
        from backend.collectors.asian_oil.sources import SOURCES as ASIAN_SOURCES
        from .coverage import frozen_datasets

        disabled = {
            cfg["source"] for cfg in ASIAN_SOURCES.values() if not cfg["enabled"]
        }
        frozen = frozen_datasets(root, keep_migrated_history=True)
        context = Context(root, snapshot.runs, snapshot.vintages, today=today)
        seen, pending, counts = set(), [], defaultdict(int)
        groups = {}
        per_source = defaultdict(int)

        def flush(rows):
            # The export reader keeps a light slot while it yields series.
            # Comtrade's long publication must coexist with other light readers.
            with db.write(heavy=bool(scope and "UN Comtrade" in scope)) as con:
                _supersede(
                    con.con,
                    "energy_series_derived",
                    "series_id",
                    generation,
                    {r["series_id"] for r in rows},
                )
                _insert(con.con, "energy_series_derived", SERIES_SCHEMA, rows)
            counts["written"] += len(rows)

        for record, rows, warning_rows in snapshot.series():
            if (
                record["source"] in disabled
                or (scope and record["source"] not in scope)
                or (record["source"], record["dataset"]) in frozen
            ):
                continue
            derived = derive(record, rows, warning_rows, context)
            if derived is None:
                continue
            counts["derived"] += 1
            per_source[record["source"]] += 1
            row = series_row(generation, derived)
            seen.add(row["series_id"])
            if row["overview_key"]:
                meta = json.loads(record["definition"])
                group = groups.setdefault(
                    row["overview_key"],
                    dict(
                        key=row["overview_key"],
                        source=meta["source"],
                        metric=meta["metric"],
                        commodity=meta["commodity"],
                        product=meta["product"],
                        frequency=meta["frequency"],
                        unit=meta["unit"],
                        scope=meta["scope"],
                        members=[],
                        periods=set(),
                    ),
                )
                if any(m["country"] == meta["country"] for m in group["members"]):
                    raise ValueError(
                        f"Duplicate country in ranking cohort: {row['overview_key']}/{meta['country']}"
                    )
                group["members"].append(
                    {k: meta.get(k) for k in OVERVIEW_MEMBER_FIELDS}
                )
                group["periods"].update(p["date"] for p in derived["points"])
            if current.get(row["series_id"], (None,))[0] != row["row_sha256"]:
                pending.append(row)
                if len(pending) >= BATCH_ROWS:
                    flush(pending)
                    pending = []
        gone = [
            (sid, source) for sid, (_, source) in current.items() if sid not in seen
        ]
        pending.extend(retired_row(generation, sid, source) for sid, source in gone)
        if pending:
            flush(pending)
        group_rows = []
        for key, group in sorted(groups.items()):
            members = sorted(group["members"], key=lambda m: m["id"])
            row = {
                k: group[k]
                for k in (
                    "key",
                    "source",
                    "metric",
                    "commodity",
                    "product",
                    "frequency",
                    "unit",
                    "scope",
                )
            }
            row.update(
                generation=generation,
                retired=False,
                count=len(members),
                periods=sorted(group["periods"], reverse=True),
                members_json=dump(members),
            )
            row["row_sha256"] = hashlib.sha256(
                dump({k: v for k, v in row.items() if k != "generation"}).encode()
            ).hexdigest()
            if current_groups.get(key, (None,))[0] != row["row_sha256"]:
                group_rows.append(row)
        for key, (_, source) in current_groups.items():
            if key not in groups:
                group_rows.append(
                    dict(
                        dict.fromkeys(GROUP_COLUMNS),
                        key=key,
                        generation=generation,
                        retired=True,
                        source=source,
                        periods=[],
                    )
                )
        health = health_rows(generation, root, snapshot.runs)
        with db.write() as con:
            raw = con.con
            if watermarks(con) != marks:
                raise RuntimeError(
                    "Energy catalog changed during publication; generation not published"
                )
            _supersede(
                raw,
                "energy_overview_groups",
                "key",
                generation,
                {r["key"] for r in group_rows},
            )
            _insert(raw, "energy_overview_groups", GROUP_SCHEMA, group_rows)
            carried = {}
            if scope and previous is not None:
                carried = {
                    r[0]: r[1:]
                    for r in raw.execute(
                        "SELECT source, revision_cutoff, vintage_cutoff, derived_generation FROM energy_publication_sources "
                        "WHERE generation = ?",
                        [previous],
                    ).fetchall()
                }
            present = {
                r[0]: r[1]
                for r in raw.execute(
                    "SELECT source, count(*) FROM energy_series_derived WHERE generation <= ? AND NOT retired "
                    "AND superseded_at IS NULL GROUP BY source",
                    [generation],
                ).fetchall()
            }
            source_rows = []
            for source, count in sorted(present.items()):
                if scope is None or source in scope:
                    source_rows.append(
                        [
                            generation,
                            source,
                            marks["revision"],
                            marks["vintage"],
                            generation,
                            count,
                        ]
                    )
                elif source in carried:
                    source_rows.append([generation, source, *carried[source], count])
                else:  # derived before cutoffs were recorded per source: never happens after the first generation
                    source_rows.append(
                        [
                            generation,
                            source,
                            marks["revision"],
                            marks["vintage"],
                            generation,
                            count,
                        ]
                    )
            if source_rows:
                raw.executemany(
                    "INSERT INTO energy_publication_sources VALUES (?, ?, ?, ?, ?, ?)",
                    source_rows,
                )
            if health:
                raw.executemany(
                    "INSERT INTO energy_source_health VALUES (?, ?, ?, ?, ?, ?)", health
                )
            duration = round(time.time() - started, 1)
            summary = dict(
                generation=generation,
                scope="sources" if scope else "full",
                sources=sorted(scope) if scope else None,
                derived=counts["derived"],
                changed=counts["written"] - len(gone),
                retired=len(gone),
                groups_changed=len(group_rows),
                revision_cutoff=marks["revision"],
                duration_s=duration,
                files_written=0,
            )
            raw.execute(
                "UPDATE energy_publications SET status = 'published', published_at = ?, derived_series = ?, "
                "changed_series = ?, retired_series = ?, duration_s = ?, detail = ? WHERE generation = ?",
                [
                    utc_now(),
                    counts["derived"],
                    counts["written"] - len(gone),
                    len(gone),
                    duration,
                    json.dumps(summary),
                    generation,
                ],
            )
    except BaseException as error:
        if generation is not None:
            try:
                with db.write() as con:
                    con.con.execute(
                        "UPDATE energy_publications SET status = 'failed', detail = ?, duration_s = ? "
                        "WHERE generation = ? AND status = 'building'",
                        [
                            f"{type(error).__name__}: {error}"[:2000],
                            round(time.time() - started, 1),
                            generation,
                        ],
                    )
            except Exception:
                pass  # the next publication's recover() marks it failed
        raise
    finally:
        snapshot.close()
    log(
        f"Energy generation {generation} published: {summary['derived']} series derived, {summary['changed']} changed, "
        f"{summary['retired']} retired, {summary['groups_changed']} overview cohorts changed, 0 files, "
        f"{summary['duration_s']} s"
    )
    _structured(summary)
    try:
        write_inventory_reports(store, generation)
    except Exception as error:  # reports are display-only; the generation is published
        log(f"Inventory coverage reports not written: {error}")
    return summary


def _structured(summary):
    try:
        from backend.common import obs

        obs.event("events", "energy.publication", level="info", **summary)
    except Exception:
        pass


def write_inventory_reports(store, generation):
    """reports/inventory_coverage.{csv,json}, from the published generation (formerly written with the objects)."""
    from .catalog import Catalog
    from .inventories import ACCESS

    with Catalog(store.root).at(generation) as catalog:
        view = catalog.inventory_view()
    import csv
    import io

    fields = (
        "source",
        "country",
        "product",
        "metric",
        "title",
        "frequency",
        "unit",
        "scope",
        "ownership",
        "measure",
        "acquisition",
        "first_numeric_date",
        "latest_numeric_date",
        "numeric_observations",
        "sync_status",
        "last_upstream_success_at",
    )
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for s in view["series"]:
        writer.writerow(
            {
                **{k: s.get(k) for k in fields if k != "latest_numeric_date"},
                "latest_numeric_date": s["summary"]["latest_date"],
            }
        )
    root = Path(store.root)
    atomic_write_bytes(
        root / "reports/inventory_coverage.csv", output.getvalue().encode()
    )
    coverage = []
    for source in sorted({s["source"] for s in view["series"]}):
        rows = [s for s in view["series"] if s["source"] == source]
        first = [
            s.get("first_numeric_date") for s in rows if s.get("first_numeric_date")
        ]
        coverage.append(
            dict(
                source=source,
                numeric_series=len(rows),
                countries=sorted({s["country"] for s in rows if s["country"]}),
                stock_level_countries=sorted(
                    {
                        s["country"]
                        for s in rows
                        if s["country"] and s["metric"] == "stocks"
                    }
                ),
                stock_change_countries=sorted(
                    {
                        s["country"]
                        for s in rows
                        if s["country"] and s["metric"] == "stock_change"
                    }
                ),
                cover_countries=sorted(
                    {s["country"] for s in rows if s["country"] and s["unit"] == "days"}
                ),
                cover_series=sum(s["unit"] == "days" for s in rows),
                stock_adjustment_series=sum(
                    s["metric"] == "stock_adjustment" for s in rows
                ),
                acquisition_modes=sorted(
                    {s["acquisition"] for s in rows if s.get("acquisition")}
                ),
                products=sorted({s["product"] for s in rows}),
                frequencies=sorted({s["frequency"] for s in rows}),
                first_numeric_date=min(first) if first else None,
                latest_numeric_date=max(s["summary"]["latest_date"] for s in rows),
                note="Bounds across separate series; individual country/product histories and gaps differ.",
            )
        )
    atomic_write_json(
        dict(
            published_at=view["published_at"],
            generation=generation,
            sources=coverage,
            regions=view["regions"],
            access=ACCESS,
            terms=view["source_terms"],
        ),
        root / "reports/inventory_coverage.json",
    )
