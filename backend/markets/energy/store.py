"""Transactional source snapshots, immutable input archives and revision chains.

The catalog lives in fundamentals.duckdb (storage/schema/fundamentals/energy/); raw input archives
(data/energy/raw) and published objects (data/energy/objects, current.json) stay files: they are
content-addressed, immutable publication/archive artifacts read directly by the web server and verified
by checksum, not queried. ``Store`` holds no connection: each operation opens a short one (energy/db.py).
"""

from datetime import datetime
import hashlib
import itertools
from pathlib import Path

import pyarrow as pa

from backend.storage import ingest as storage_ingest
from backend.storage.locks import LockTimeout

from backend.storage.path_io import read_data_bytes
from .countries import countries
from .db import Database
from .models import digest
from .store_ingest import (
    WITHDRAWN_METADATA,
    _INCOMING,
    _memory_exhausted,
    _transaction_cause,
    archive_input as archive_input,
    dump as dump,
    read_raw_archive as read_raw_archive,
    utc_now,
)
from .time import period, shift
from .units import convert
from .vintage_store import timestamp


SERIES_COLUMNS = (
    "id",
    "source",
    "source_series_id",
    "country",
    "region",
    "commodity",
    "product",
    "metric",
    "frequency",
    "unit",
    "origin_country",
    "destination_country",
    "facility",
    "scope",
)
_WITHDRAWALS = pa.schema(
    [
        ("series_ord", pa.int64()),
        ("series_id", pa.string()),
        ("period", pa.string()),
        ("original_value", pa.float64()),
        ("original_unit", pa.string()),
        ("conversion", pa.string()),
        ("content_hash", pa.string()),
        ("supersedes", pa.int64()),
    ]
)
_names = itertools.count()
HEAVY_ROWS = 200_000
INPUT_BATCH_ROWS = 8192


def _irregular_weekly(definition):
    """Rig and futures-position sources label observations by actual report date (holiday shifts included)."""
    return (
        definition.source == "BakerHughes"
        and definition.source_series_id.startswith("us_rig_count_weekly/")
        or definition.source in ("CFTC", "ICE")
        and definition.scope.startswith("market:")
        or definition.source == "CFTC TFF"
        and definition.scope.startswith("cftc:tff:")
    )


class Store:
    """The energy catalog of one application root.

    ``Store(root)`` keeps its signature; ``store.db`` is a connection-less sqlite3-style facade (energy/db.py):
    every statement or ``with store.db:`` block opens a short-lived connection to fundamentals.duckdb.
    """

    def __init__(self, root, *, write_priority="normal"):
        self.root = Path(root)
        (self.root / "data/energy").mkdir(
            parents=True, exist_ok=True
        )  # raw archives and published objects
        self.db = Database(self.root)
        country_rows = [
            dict(
                iso2=r["iso2"],
                iso3=r["iso3"],
                display_name=r["display_name"],
                region=r["region"],
                metadata=dump(r),
            )
            for r in countries()
        ]
        with self.db.write(priority=write_priority) as con:
            storage_ingest.upsert(con.con, "countries", country_rows, keys=["iso2"])

    def read(self):
        """One read connection (consistent snapshot) for a block of catalog queries."""
        return self.db.read()

    def write(self, **kwargs):
        """One catalog write transaction."""
        return self.db.write(**kwargs)

    def close(self):
        """Nothing is held between operations; kept for callers."""

    # -- snapshot ingest --------------------------------------------------------------------------------------
    def ingest(self, source, dataset, loader, input_path, *, upstream_success_at=None):
        """loader(bytes) yields (Series, observations). Entire dataset replaces atomically.

        Missing file/invalid/conflicting data leaves prior observations untouched.
        Callers must only pass complete authoritative snapshots, never delta responses.

        Parsing and validation run outside the write transaction. Most providers apply the snapshot in one
        transaction. Large Comtrade and ENTSOG snapshots use recoverable batches held behind the publication cutoff.
        """
        if source in ("UN Comtrade", "ENTSOG"):
            from .comtrade_ingest import ingest_snapshot

            return ingest_snapshot(
                self, source, dataset, loader, input_path, upstream_success_at
            )
        started_at = utc_now()
        try:
            with self.db.write() as con:
                run = con.execute(
                    "INSERT INTO sync_runs(source,dataset,started_at,status,upstream_success_at) "
                    "VALUES (?,?,?,?,?) RETURNING id",
                    (source, dataset, started_at, "running", upstream_success_at),
                ).fetchone()[0]
        except LockTimeout as exc:
            # This dataset only (as any other ingest error): a long catalog reader must not end the whole sync.
            print(
                f"{source}/{dataset}: not ingested this run ({exc}); previous data retained"
            )
            return False
        try:
            content = read_data_bytes(
                input_path
            )  # a dataset: its canonical rendering (sha256 = data_digest)
            acquired_at = utc_now()
            raw_hash = hashlib.sha256(content).hexdigest()
            archive = archive_input(self.root, content)
            source_path = str(Path(input_path).relative_to(self.root))
            plan = self._prepare(source, loader(content))
            del content
            if not plan["series"]:
                raise ValueError(
                    "Empty source snapshot; refusing to erase existing data"
                )
            self._apply_snapshot(
                source, dataset, run, raw_hash, archive, source_path, acquired_at, plan
            )
            return True
        except Exception as exc:
            # A failed statement aborts the DuckDB transaction and the cleanup in _apply's finally blocks then raises
            # 'Current transaction is aborted', hiding the cause (2026-12-08 16:05, 8 Eurostat datasets): record it.
            cause = _transaction_cause(exc)
            detail = str(exc) if cause is exc else f"{type(cause).__name__}: {cause}"
            print(f"{source}/{dataset}: {detail[:300]}")
            with self.db.write() as con:
                con.execute(
                    "UPDATE sync_runs SET finished_at=?,status=?,detail=? WHERE id=?",
                    (utc_now(), "error", detail, run),
                )
            return False

    def _apply_snapshot(
        self, source, dataset, run, raw_hash, archive, source_path, acquired_at, plan
    ):
        # A small input can still touch many historical rows and indexes. Retry
        # a failed application once with heavy admission after the light rollback.
        heavy_first = len(plan["incoming"]) > HEAVY_ROWS
        budgets = (True,) if heavy_first else (False, True)
        for heavy in budgets:
            try:
                with self.db.write(heavy=heavy) as con:
                    self._apply(
                        con.con,
                        source,
                        dataset,
                        run,
                        raw_hash,
                        archive,
                        source_path,
                        acquired_at,
                        plan,
                    )
            except Exception as exc:
                if heavy or not _memory_exhausted(exc):
                    raise
                print(
                    f"{source}/{dataset}: light DuckDB memory exhausted; retrying with a heavy slot"
                )
            else:
                return

    @staticmethod
    def _prepare(source, batches):
        """Validate a snapshot in Python: series rows, sorted incoming observations and validation warnings."""
        seen, series_rows, incoming, warnings = set(), [], [], []
        observation_batches = []
        for ordinal, (definition, observations) in enumerate(batches):
            if definition.source != source or definition.id in seen:
                raise ValueError("Wrong source or duplicate series in snapshot")
            sid = definition.id
            seen.add(sid)
            d = definition.definition()
            series_rows.append(
                {**{c: d[c] for c in SERIES_COLUMNS}, "definition": dump(d)}
            )
            note = lambda phase, p, code, detail: warnings.append(
                ((ordinal, phase, len(warnings)), sid, p, code, detail)
            )
            current, withdrawn = {}, set()
            for observation in observations:
                p = period(observation.period, definition.frequency)
                if observation.metadata.get("withdrawn") is True:
                    if observation.value is not None or p in current:
                        raise ValueError(f"Conflicting withdrawal at {sid}/{p}")
                    withdrawn.add(p)
                    continue
                if p in withdrawn:
                    raise ValueError(f"Conflicting withdrawal at {sid}/{p}")
                # Recompute from the retained conversion contract; reject mismatched adapter output.
                c = observation.conversion
                check = convert(
                    observation.original_value,
                    observation.original_unit,
                    definition.unit,
                    source=source,
                    **c,
                )
                if check.value != observation.value:
                    raise ValueError(f"Conversion mismatch at {sid}/{p}")
                if observation.source_updated_at:
                    timestamp = datetime.fromisoformat(
                        observation.source_updated_at.replace("Z", "+00:00")
                    )
                    if timestamp.tzinfo is None and not (
                        source in ("GIE AGSI", "GIE ALSI")
                        and observation.metadata.get("source_updated_at_timezone")
                        == "unspecified"
                    ):
                        raise ValueError("Source update timestamps require timezone")
                record = dict(vars(observation), period=p)
                record["conversion"] = dict(parameters=c, **check.metadata())
                hashed = digest(record)
                if p in current:
                    if current[p][1] != hashed:
                        raise ValueError(f"Conflicting duplicate at {sid}/{p}")
                    note(0, p, "duplicate", "Identical duplicate collapsed")
                current[p] = (record, hashed)
            if not current and not withdrawn:
                raise ValueError("Empty series snapshot")
            for p, (record, hashed) in sorted(current.items()):
                incoming.append(
                    dict(
                        series_ord=ordinal,
                        series_id=sid,
                        period=p,
                        value=record["value"],
                        original_value=record["original_value"],
                        original_unit=record["original_unit"],
                        conversion=dump(record["conversion"]),
                        metadata=dump(record["metadata"]),
                        source_updated_at=record["source_updated_at"],
                        content_hash=hashed,
                    )
                )
                if len(incoming) >= INPUT_BATCH_ROWS:
                    observation_batches.append(
                        pa.RecordBatch.from_pylist(incoming, schema=_INCOMING)
                    )
                    incoming.clear()
            missing = sorted(p for p, (r, _) in current.items() if r["value"] is None)
            if missing:
                note(
                    2,
                    missing[0],
                    "missing_value",
                    f"{len(missing)} explicitly missing source values from {missing[0]} to {missing[-1]}; retained as null",
                )
            dates = sorted(current)
            for a, b in zip(dates, dates[1:]):
                if (
                    definition.source in ("CFTC", "CFTC TFF", "ICE")
                    and b >= "2026-12-14"
                    and definition.frequency == "weekly"
                ):
                    from backend.common.cot import next_position

                    expected = next_position(
                        datetime.fromisoformat(a).date(), definition.source == "ICE"
                    ).isoformat()
                    if b > expected:
                        note(
                            3,
                            expected,
                            "missing_periods",
                            f"Expected COT report {expected} before {b}, not filled",
                        )
                    if b < expected:
                        note(
                            3,
                            b,
                            "irregular_report_date",
                            f"Unexpected COT report {b}, retained",
                        )
                    continue
                expected = shift(a, definition.frequency)
                # Rig and futures-position sources label observations by actual report
                # date (including holiday shifts). Keep source dates auditable.
                if (
                    _irregular_weekly(definition)
                    and definition.frequency == "weekly"
                    and expected != b
                ):
                    note(
                        3,
                        b,
                        "irregular_report_date",
                        f"Source report dates {a} to {b}; dates retained without resampling",
                    )
                    if (
                        datetime.fromisoformat(b) - datetime.fromisoformat(a)
                    ).days > 10:
                        note(
                            3,
                            b,
                            "missing_periods",
                            f"Report interval exceeds 10 days: {a} to {b}; not filled",
                        )
                    continue
                if definition.frequency in ("hourly", "daily", "weekly"):
                    interval = {"hourly": 3600, "daily": 86400, "weekly": 604800}[
                        definition.frequency
                    ]
                    if (
                        datetime.fromisoformat(b) - datetime.fromisoformat(a)
                    ).total_seconds() % interval:
                        raise ValueError(
                            f"Irregular {definition.frequency} period alignment: {a}, {b}"
                        )
                if expected < b:
                    note(
                        3,
                        expected,
                        "missing_periods",
                        f"No observations from {expected} until {b}; not filled",
                    )
                elif expected != b:
                    raise ValueError(
                        f"Irregular {definition.frequency} period spacing: {a}, {b}"
                    )
        if incoming:
            observation_batches.append(
                pa.RecordBatch.from_pylist(incoming, schema=_INCOMING)
            )
        observations = pa.Table.from_batches(observation_batches, schema=_INCOMING)
        return dict(series=series_rows, incoming=observations, warnings=warnings)

    def _apply(
        self,
        con,
        source,
        dataset,
        run,
        raw_hash,
        archive,
        source_path,
        acquired_at,
        plan,
    ):
        """Apply a validated snapshot set-based inside the caller's write transaction."""
        tag = next(_names)
        snap_series, snap_obs = f"_energy_series_{tag}", f"_energy_obs_{tag}"
        heads, changed, rev = (
            f"_energy_heads_{tag}",
            f"_energy_changed_{tag}",
            f"_energy_rev_{tag}",
        )
        temps = (heads, changed, rev)
        con.execute("INSERT OR IGNORE INTO sources(id) VALUES (?)", [source])
        con.execute(
            "INSERT OR IGNORE INTO raw_inputs VALUES (?,?,?,?)",
            [raw_hash, archive, source_path, acquired_at],
        )
        # Compare whole snapshots before touching definitions, ownership or heads.
        # Successful no-op runs also advance this watermark. Legacy runs lack
        # per-run acquisition evidence and are left as the baseline.
        newer = con.execute(
            """SELECT id, CAST(input_acquired_at AS TIMESTAMPTZ) = ?::TIMESTAMPTZ AS tied
               FROM sync_runs
               WHERE source=? AND dataset=? AND status='ok'
                 AND CAST(input_acquired_at AS TIMESTAMPTZ) >= ?::TIMESTAMPTZ
               ORDER BY CAST(input_acquired_at AS TIMESTAMPTZ) DESC, id LIMIT 1""",
            [acquired_at, source, dataset, acquired_at],
        ).fetchone()
        if newer:
            winner, tied = newer
            reason = "Acquisition time also recorded by" if tied else "Superseded by"
            validated_at = max(acquired_at, utc_now(), key=timestamp)
            con.execute(
                """UPDATE sync_runs SET finished_at=?,status='superseded',input_sha256=?,
                   input_acquired_at=?,input_validated_at=?,detail=? WHERE id=?""",
                [
                    validated_at,
                    raw_hash,
                    acquired_at,
                    validated_at,
                    f"{reason} run {winner}",
                    run,
                ],
            )
            return
        series_frame = pa.Table.from_pylist(
            [{"series_ord": i, **r} for i, r in enumerate(plan["series"])]
        )
        storage_ingest.upsert(
            con,
            "series",
            series_frame.drop_columns(["series_ord"]),
            keys=["id"],
            compare=["definition"],
        )
        con.register(snap_series, series_frame.select(["series_ord", "id"]))
        con.register(snap_obs, plan["incoming"])
        try:
            con.execute(
                f"INSERT OR IGNORE INTO dataset_series SELECT ?, ?, id FROM {snap_series}",
                [source, dataset],
            )
            foreign = con.execute(
                f"SELECT count(*) FROM dataset_series d JOIN {snap_series} s ON s.id=d.series_id "
                "WHERE d.source<>? OR d.dataset<>?",
                [source, dataset],
            ).fetchall()[0][0]
            if foreign:
                raise ValueError("A series must have exactly one snapshot owner")
            # Every key this dataset ever recorded (its series, including ones absent from this snapshot).
            con.execute(
                f"CREATE TEMP TABLE {heads} AS SELECT h.* FROM observation_heads h WHERE h.series_id IN "
                "(SELECT series_id FROM dataset_series WHERE source=? AND dataset=?)",
                [source, dataset],
            )
            # New or changed values; a key whose head is a withdrawal is restored and links back to it.
            con.execute(f"""CREATE TEMP TABLE {changed} AS
                SELECT i.*, h.revision_id AS supersedes, (h.series_id IS NULL OR h.is_deleted=1) AS is_insert
                FROM {snap_obs} i LEFT JOIN {heads} h ON h.series_id=i.series_id AND h.period=i.period
                WHERE h.series_id IS NULL OR h.is_deleted=1 OR h.content_hash<>i.content_hash""")
            # Current keys absent from the complete snapshot (whole series included) become withdrawals.
            gone = con.execute(f"""SELECT h.series_id, h.period, h.revision_id, s.series_ord FROM {heads} h
                LEFT JOIN {snap_series} s ON s.id=h.series_id
                WHERE h.is_deleted=0 AND NOT EXISTS
                    (SELECT 1 FROM {snap_obs} i WHERE i.series_id=h.series_id AND i.period=h.period)""").fetchall()
            if gone and source in ("CFTC", "ICE", "CFTC TFF"):
                from backend.collectors.cftc.coverage import (
                    catalog_withdrawals,
                    require_coverage,
                )

                scopes = (
                    dict(
                        con.execute(
                            "SELECT id, scope FROM series WHERE id = ANY(?::VARCHAR[])",
                            [list({row[0] for row in gone})],
                        ).fetchall()
                    )
                    if source == "CFTC TFF"
                    else {}
                )
                approved = catalog_withdrawals(self.root, source, dataset, gone, scopes)
                require_coverage(
                    f"{source}/{dataset}",
                    {(sid, date) for sid, date, *_ in gone},
                    set(),
                    approved,
                )
            withdrawals, warnings = [], list(plan["warnings"])
            if gone:
                old = {
                    r[0]: r[1:]
                    for r in con.execute(
                        "SELECT id, original_value, original_unit, conversion FROM observation_revisions "
                        "WHERE id = ANY(?::BIGINT[])",
                        [[g[2] for g in gone]],
                    ).fetchall()
                }
                absent = sorted({g[0] for g in gone if g[3] is None})
                order = {sid: len(plan["series"]) + i for i, sid in enumerate(absent)}
                for ordinal, sid, p, old_id in sorted(
                    (order[g[0]] if g[3] is None else g[3], g[0], g[1], g[2])
                    for g in gone
                ):
                    value, unit, conversion = old[old_id]
                    withdrawals.append(
                        dict(
                            series_ord=ordinal,
                            series_id=sid,
                            period=p,
                            original_value=value,
                            original_unit=unit,
                            conversion=conversion,
                            content_hash=digest(["withdrawn", old_id]),
                            supersedes=old_id,
                        )
                    )
                    warnings.append(
                        (
                            (ordinal, 1, p),
                            sid,
                            p,
                            "withdrawn",
                            "Absent from complete replacement snapshot",
                        )
                    )
            withdrawn = f"_energy_withdrawn_{tag}"
            con.register(
                withdrawn, pa.Table.from_pylist(withdrawals, schema=_WITHDRAWALS)
            )
            try:
                base = con.execute(
                    "SELECT COALESCE(MAX(id), 0) FROM observation_revisions"
                ).fetchall()[0][0]
                con.execute(
                    f"""CREATE TEMP TABLE {rev} AS
                    SELECT ? + row_number() OVER (ORDER BY series_ord, phase, period) AS id, * FROM (
                        SELECT series_ord, 0 AS phase, period, series_id, value, original_value, original_unit, conversion,
                               metadata, source_updated_at, content_hash, supersedes, 0 AS is_deleted, is_insert
                        FROM {changed}
                        UNION ALL
                        SELECT series_ord, 1, period, series_id, NULL, original_value, original_unit, conversion,
                               ?, NULL, content_hash, supersedes, 1, FALSE FROM {withdrawn})""",
                    [base, WITHDRAWN_METADATA],
                )
            finally:
                con.unregister(withdrawn)
            available_at = max(acquired_at, utc_now(), key=timestamp)
            self._write_revisions(con, rev, available_at, raw_hash, run)
            inserted, total = con.execute(
                f"SELECT count(*) FILTER (WHERE is_insert), count(*) FROM {rev}"
            ).fetchall()[0]
            self._warn_many(con, run, warnings)
            con.execute(
                "UPDATE sync_runs SET finished_at=?,status='ok',input_sha256=?,"
                "input_acquired_at=?,input_validated_at=?,inserted=?,revised=? WHERE id=?",
                [
                    max(available_at, utc_now(), key=timestamp),
                    raw_hash,
                    acquired_at,
                    available_at,
                    int(inserted),
                    int(total - inserted),
                    run,
                ],
            )
        finally:
            con.unregister(snap_series)
            con.unregister(snap_obs)
            for name in temps:
                con.execute(f"DROP TABLE IF EXISTS {name}")

    @staticmethod
    def _write_revisions(
        con, rev, available_at, raw_hash, run, *, base=0, withdrawals=True
    ):
        """Append revisions and advance the two current indexes in the same transaction."""
        con.execute(
            f"""INSERT INTO observation_revisions (id, series_id, period, value, original_value, original_unit,
                conversion, metadata, source_updated_at, recorded_at, content_hash, raw_sha256, run_id, supersedes,
                is_deleted)
            SELECT {base} + id, series_id, period, value, original_value, original_unit, conversion, metadata,
                   source_updated_at, ?, content_hash, ?, ?, supersedes, is_deleted FROM {rev} ORDER BY id""",
            [available_at, raw_hash, run],
        )
        if withdrawals:
            con.execute(
                f"DELETE FROM observations o USING {rev} x "
                "WHERE x.is_deleted=1 AND o.series_id=x.series_id AND o.period=x.period"
            )
        con.execute(
            f"INSERT INTO observations SELECT series_id, period, {base} + id FROM {rev} WHERE is_deleted=0 "
            "ON CONFLICT (series_id, period) DO UPDATE SET revision_id=excluded.revision_id"
        )
        con.execute(
            f"INSERT INTO observation_heads SELECT series_id, period, {base} + id, content_hash, is_deleted FROM {rev} "
            "ON CONFLICT (series_id, period) DO UPDATE SET revision_id=excluded.revision_id, "
            "content_hash=excluded.content_hash, is_deleted=excluded.is_deleted"
        )

    @staticmethod
    def _warn_many(con, run, warnings):
        if not warnings:
            return
        base = con.execute(
            "SELECT COALESCE(MAX(id), 0) FROM validation_warnings"
        ).fetchall()[0][0]
        rows = [
            dict(
                id=base + i + 1,
                run_id=run,
                series_id=sid,
                period=p,
                code=code,
                detail=detail,
            )
            for i, (_, sid, p, code, detail) in enumerate(
                sorted(warnings, key=lambda w: w[0])
            )
        ]
        frame = pa.Table.from_pylist(
            rows,
            schema=pa.schema(
                [
                    ("id", pa.int64()),
                    ("run_id", pa.int64()),
                    ("series_id", pa.string()),
                    ("period", pa.string()),
                    ("code", pa.string()),
                    ("detail", pa.string()),
                ]
            ),
        )
        name = f"_energy_warnings_{next(_names)}"
        con.register(name, frame)
        try:
            con.execute(
                f"INSERT INTO validation_warnings SELECT id, run_id, series_id, period, code, detail FROM {name}"
            )
        finally:
            con.unregister(name)

    # -- run bookkeeping --------------------------------------------------------------------------------------
    def record_failure(self, source, dataset, detail):
        now = utc_now()
        with self.db.write() as con:
            con.execute(
                "INSERT INTO sync_runs(source,dataset,started_at,finished_at,status,detail) VALUES (?,?,?,?,?,?)",
                (source, dataset, now, now, "error", detail),
            )

    def record_source_success(self, source, *, status="ok", detail=None):
        """Clear collection health after a successful bounded source pipeline."""
        now = utc_now()
        with self.db.write() as con:
            con.execute(
                "INSERT INTO sync_runs(source,dataset,started_at,finished_at,status,detail) VALUES (?,?,?,?,?,?)",
                (
                    source,
                    "collection",
                    now,
                    now,
                    status,
                    detail
                    or "Bounded source pipeline completed; historical coverage may remain partial",
                ),
            )

    def warn(self, run, sid, p, code, detail):
        with self.db.write() as con:
            self._warn_many(con.con, run, [((0,), sid, p, code, detail)])


def current_rows(con, series_id, columns="*"):
    """Current revisions of one series ordered by period.

    Two index lookups on series_id (observations, then observation_revisions): DuckDB answers a join of the two
    tables with a scan of every revision, which is the whole 30+ GB catalog."""
    ids = [
        r[0]
        for r in con.execute(
            "SELECT revision_id FROM observations WHERE series_id=?", (series_id,)
        ).fetchall()
    ]
    if not ids:
        return []
    return con.execute(
        f"SELECT {columns} FROM observation_revisions WHERE series_id=? AND id = ANY(?::BIGINT[]) "
        "ORDER BY period",
        (series_id, ids),
    ).fetchall()
