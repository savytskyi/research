"""Consistent catalog export for publication.

Publication itself lives in energy/generation.py: generations are stored in fundamentals.duckdb and no file is
written per series (the former data/energy/objects/<sha256>.json + current.json publication was retired on
2026-12-08; existing files are kept for saved assessments and are no longer written or updated).

A full publication derives every series. Holding a read of fundamentals.duckdb for that
long would block every fundamentals writer (a DuckDB reader holds the file lock), and per-series queries would
each scan the revision table. ``Snapshot`` therefore exports everything publication reads in ONE short read
transaction (a consistent snapshot, set-based) to Parquet in the storage temp directory, releases the database,
and streams series in id order from the export.

The exports are written already ordered (series by ``_ord``, rows by ``_ord, period``) by the heavy-slot export, so
iterating them is a sequential scan in file order with bounded memory: no global sort of millions of wide revision
rows runs under the light per-connection limit (2026-12-07: every energy/sync.py publication died with
``OutOfMemory ... 158.0 MiB`` sorting the full observations export). The local reader takes a light slot, so its
memory counts against the machine-wide budget like every other DuckDB connection.
"""

from contextlib import contextmanager
import os
import shutil
import tempfile

import duckdb


OBSERVATIONS_PER_EXPORT = 125_000


REVISION_COLUMNS = (
    "id",
    "series_id",
    "period",
    "value",
    "original_value",
    "original_unit",
    "conversion",
    "metadata",
    "source_updated_at",
    "recorded_at",
    "content_hash",
    "raw_sha256",
    "run_id",
    "supersedes",
    "is_deleted",
)


def successful_run_id(con, table="sync_runs"):
    """Match the accepted acquisition watermark, including successful no-ops."""
    columns = con.execute(f"SELECT * FROM {table} LIMIT 0").description
    if "input_acquired_at" not in {c[0] for c in columns}:
        return "max(id)"  # pre-acquisition schemas during rollback
    return "first(id ORDER BY TRY_CAST(input_acquired_at AS TIMESTAMPTZ) DESC NULLS LAST, id DESC)"


def dataset_runs(con, cutoff):
    """Keep the latest attempt status, attaching the actual winning success."""
    winner = successful_run_id(con)
    cursor = con.execute(
        f"""
        WITH ids AS (
            SELECT source, dataset, max(id) AS attempt,
                   {winner} FILTER (WHERE status='ok') AS success
            FROM sync_runs WHERE id <= ? AND status <> 'superseded'
            GROUP BY source, dataset
        )
        SELECT r.*, ok.id AS last_success_run_id, ok.finished_at AS last_success_at,
               ok.upstream_success_at AS last_upstream_success_at
        FROM ids JOIN sync_runs a ON a.id=ids.attempt
        JOIN sync_runs r ON r.id=CASE WHEN a.status='ok' THEN ids.success ELSE ids.attempt END
        LEFT JOIN sync_runs ok ON ok.id=ids.success
        ORDER BY r.source, r.dataset
    """,
        [cutoff],
    )
    names = [c[0] for c in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def watermarks(db):
    """Highest committed revision/vintage/sync-run ids: the catalog's database publication marker."""
    one = lambda sql: db.execute(sql).fetchone()[0]
    return dict(
        revision=one("SELECT COALESCE(MAX(id),0) FROM observation_revisions"),
        vintage=one("SELECT COALESCE(MAX(id),0) FROM historical_vintages"),
        sync_run=one("SELECT COALESCE(MAX(id),0) FROM sync_runs"),
    )


# Small row groups: _local() reads the exports under the light memory limit, and one row group of all 106k series
# made a single 118 MB definition column chunk (a 128 MiB buffer: OutOfMemory, 2026-12-07).
_PARQUET = "(FORMAT parquet, ROW_GROUP_SIZE 10000)"


def _quoted(path):
    return "'" + str(path).replace("'", "''") + "'"


def _dicts(result, size=20000):
    names = [d[0] for d in result.description]
    while True:
        rows = result.fetchmany(size)
        if not rows:
            return
        for row in rows:
            yield dict(zip(names, row))


def _grouped(rows, key):
    """(key, [rows]) pairs from rows already ordered by key."""
    current, group = None, []
    for row in rows:
        if group and row[key] != current:
            yield current, group
            group = []
        current = row[key]
        group.append(row)
    if group:
        yield current, group


def _check_order(records, what):
    """The exports are written in _ord order; refuse (never mis-group) if a reader ever sees them otherwise."""
    previous = None
    for record in records:
        if previous is not None and record["_ord"] <= previous:
            raise RuntimeError(
                f"energy publication: {what} is not in _ord order ({record['_ord']} after {previous})"
            )
        previous = record["_ord"]


def _ordered(rows, what):
    """Pass rows through, raising if _ord ever decreases (rows of one series must be contiguous)."""
    previous = None
    for row in rows:
        if previous is not None and row["_ord"] < previous:
            raise RuntimeError(
                f"energy publication: {what} is not in _ord order ({row['_ord']} after {previous})"
            )
        previous = row["_ord"]
        yield row


def _merge(records, groups):
    """Pair records (ordered by _ord) with their row groups (ordered by _ord); records without rows get []."""
    pending = next(groups, None)
    for record in records:
        while pending is not None and pending[0] < record["_ord"]:
            pending = next(groups, None)
        if pending is not None and pending[0] == record["_ord"]:
            yield record, pending[1]
            pending = next(groups, None)
        else:
            yield record, []


class Snapshot:
    """Everything publication reads, exported in one read transaction; iterate with ``series()``/``overview()``.

    ``sources`` restricts the full revision export (history objects); the overview export always covers every
    country series, as the Global Overview rankings span all sources.
    """

    def __init__(self, store, sources=None, overview=True):
        """``store``: an energy Store or an energy.db.Database of the catalog. ``overview=False`` skips the
        overview export (energy/generation.py collects cohort periods while deriving).

        The spill directory is named ``energy_publish_<pid>_<random>`` so a later publication can tell a dead
        process's leftovers (a run killed by its timeout) from a live one's (energy/generation.py clean_stale_temp)."""
        catalog = getattr(store, "db", store)
        settings = catalog.storage.settings
        settings.temp_dir.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.mkdtemp(
            prefix=f"energy_publish_{os.getpid()}_", dir=settings.temp_dir
        )
        self.memory_limit, self.temp_dir = settings.light_memory, settings.temp_dir
        self.slots, self.lock_timeout = (
            catalog.storage.light_slots,
            settings.lock_timeout,
        )
        self.files = files = {
            name: f"{self.directory}/{name}.parquet"
            for name in ("series", "warnings", "overview")
        }
        try:
            # Release the ingestion process's idle writer before the export.
            # The storage layer admits this read directly through the heavy slot,
            # including any WAL replay, without taking a light reader slot.
            # Where supported, a copy-on-write snapshot releases the database
            # lock before exporting so scheduled writes can continue.
            catalog.storage.database(catalog.name).release()
            with catalog.read(heavy=True, prefer_snapshot=True) as db:
                con = db.con
                self.marks = watermarks(db)
                self.runs = dataset_runs(con, self.marks["sync_run"])
                self.vintages = dict(
                    db.execute(
                        "SELECT series_id, COUNT(*) FROM historical_vintages GROUP BY series_id"
                    ).fetchall()
                )
                chosen, params = (
                    ("WHERE s.source = ANY(?::VARCHAR[])", [sorted(sources)])
                    if sources
                    else ("", [])
                )
                # _ord: the series' position in id order (dataset_series.series_id is UNIQUE: one row per series).
                # Every export is written in _ord (then period) order here, in the heavy slot where the sort may use
                # the heavy limit and spill; the readers below only scan the files sequentially.
                order = (
                    "WITH po AS (SELECT row_number() OVER (ORDER BY s.id) AS _ord, s.id FROM series s "
                    "JOIN dataset_series ds ON ds.series_id=s.id) "
                )
                con.execute(
                    f"COPY ({order}SELECT po._ord, s.*, ds.dataset FROM series s JOIN dataset_series ds "
                    "ON ds.series_id=s.id JOIN po ON po.id=s.id ORDER BY po._ord) "
                    f"TO {_quoted(files['series'])} {_PARQUET}"
                )
                self.observation_files = self._export_observations(
                    con, order, chosen, params
                )
                if overview:
                    con.execute(
                        f"COPY ({order}SELECT po._ord, o.series_id, o.period, r.value, r.id AS revision_id "
                        "FROM observations o JOIN observation_revisions r ON r.id=o.revision_id "
                        "JOIN po ON po.id=o.series_id "
                        "WHERE o.series_id IN (SELECT id FROM series WHERE country IS NOT NULL) "
                        "ORDER BY po._ord, o.period) "
                        f"TO {_quoted(files['overview'])} {_PARQUET}"
                    )
                last_success = sorted(
                    {
                        r["last_success_run_id"]
                        for r in self.runs
                        if r["last_success_run_id"]
                    }
                )
                con.execute(
                    "COPY (SELECT id, run_id, series_id, period, code, detail FROM validation_warnings "
                    "WHERE run_id = ANY(?::BIGINT[]) AND series_id IS NOT NULL) "
                    f"TO {_quoted(files['warnings'])} {_PARQUET}",
                    [last_success],
                )
        except BaseException:
            self.close()
            raise

    def _export_observations(self, con, order, chosen, params):
        # Size the ordered exports by actual rows, not by series count. A source
        # can contain millions of revisions with wide native metadata.
        counts = con.execute(
            "SELECT o.series_id, COUNT(*) FROM observations o JOIN "
            f"(SELECT s.id FROM series s {chosen}) selected ON selected.id=o.series_id "
            "GROUP BY o.series_id ORDER BY o.series_id",
            params,
        ).fetchall()
        limits = []
        first, size = None, 0
        for series_id, count in counts:
            if size and size + count > OBSERVATIONS_PER_EXPORT:
                limits.append((first, series_id))
                first, size = series_id, 0
            elif first is None:
                first = series_id
            size += count
        if first is not None:
            limits.append((first, None))

        columns = ", ".join(f"r.{c}" for c in REVISION_COLUMNS)
        files = []
        for n, (first, end) in enumerate(limits):
            path = f"{self.directory}/observations-{n:05d}.parquet"
            range_sql = "o.series_id >= ?" + (" AND o.series_id < ?" if end else "")
            batch_params = [first, end] if end else [first]
            con.execute(
                f"COPY ({order}, batch AS MATERIALIZED ("
                "SELECT o.series_id, o.revision_id, r.supersedes FROM observations o "
                "JOIN observation_revisions r ON r.id=o.revision_id "
                f"WHERE {range_sql} AND o.series_id IN (SELECT s.id FROM series s {chosen})"
                f") SELECT po._ord, {columns}, p.value AS _superseded_value, "
                "p.is_deleted AS _superseded_deleted "
                "FROM batch b JOIN observation_revisions r ON r.id=b.revision_id "
                "JOIN po ON po.id=b.series_id "
                "LEFT JOIN (SELECT id, value, is_deleted FROM observation_revisions "
                "WHERE id IN (SELECT supersedes FROM batch)) p ON p.id=b.supersedes "
                "ORDER BY po._ord, r.period) "
                f"TO {_quoted(path)} {_PARQUET}",
                batch_params + params,
            )
            files.append(path)
        return files

    @contextmanager
    def _local(self):
        """An in-memory DuckDB reading the exports, under a light slot (counts against the aggregate budget)."""
        with self.slots.acquire(self.lock_timeout):
            con = duckdb.connect(
                ":memory:", config={"temp_directory": str(self.temp_dir)}
            )
            try:
                con.execute(
                    f"SET memory_limit = '{max(64, self.memory_limit // 2**20)}MiB'"
                )
                con.execute("SET threads = 2")
                con.execute(
                    "SET preserve_insertion_order = true"
                )  # file order == _ord order (no ORDER BY)
                yield con
            finally:
                con.close()

    def _records(self, con, where=""):
        result = con.execute(
            f"SELECT * FROM read_parquet({_quoted(self.files['series'])}) {where}"
        )
        names = [d[0] for d in result.description]
        records = [dict(zip(names, r)) for r in result.fetchall()]
        _check_order(records, "series export")
        return records

    def series(self):
        """(series record, current revision rows, warning rows) in series-id order, from the export."""
        with self._local() as con:
            records = self._records(con)
            warnings = {}
            for row in _dicts(
                con.execute(
                    f"SELECT * FROM read_parquet({_quoted(self.files['warnings'])}) ORDER BY id"
                )
            ):
                warnings.setdefault(row["series_id"], []).append(row)

            def observations():
                for path in self.observation_files:
                    yield from _dicts(
                        con.execute(f"SELECT * FROM read_parquet({_quoted(path)})")
                    )

            groups = _grouped(_ordered(observations(), "observations export"), "_ord")
            for record, rows in _merge(records, groups):
                yield record, rows, warnings.get(record["id"], [])

    def overview(self):
        """(series record, [period, value, revision_id rows]) for every country series, in series-id order."""
        with self._local() as con:
            records = self._records(con, "WHERE country IS NOT NULL")
            groups = _grouped(
                _ordered(
                    _dicts(
                        con.execute(
                            f"SELECT _ord, period, value, revision_id FROM read_parquet({_quoted(self.files['overview'])})"
                        )
                    ),
                    "overview export",
                ),
                "_ord",
            )
            yield from _merge(records, groups)

    def close(self):
        shutil.rmtree(self.directory, ignore_errors=True)
