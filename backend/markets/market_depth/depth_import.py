"""Verify and register user-supplied Depth Archives."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

import backend.storage as storage
from backend.storage import ingest

from backend.common.data_providers import require
from backend.common.file_lock import locked
from .archive_paths import CatalogError as CatalogError
from .archive_paths import archive_file, archive_path, open_archive_file

DATABASE = "market_depth"
DATASET = "depth_archive.recordings"
CONTRACT = "depth.archive"
CONTRACT_VERSION = 1
CATALOG = "depth-catalog.json"
MIRROR = "market-depth-mirror"
USABLE = ("complete", "partial")
HASH_CHUNK = 8 << 20
EVENTS = "depth_events"
GENERATIONS = "depth_generations"
INSTRUMENTS = "depth_instruments"
PUBLICATIONS = "depth_publications"
RECORDINGS = "depth_recordings"
STAGED_RECORDINGS = "depth_staged_recordings"
STAGED_EVENTS = "depth_staged_events"


class NotConfigured(RuntimeError):
    """No Depth Archive DATA_ROOT is configured on this host."""


@dataclass(frozen=True)
class Config:
    data_root: Path
    check_only: bool = False

    @property
    def catalog_path(self):
        """The standard catalog, or the one a producer publishes as ``<producer>-catalog.json``."""
        path = archive_path(self.data_root, CATALOG)
        if path.exists():
            return path
        names = [
            found.name
            for found in self.data_root.glob("*-catalog.json")
            if not found.name.startswith(".")
        ]
        if len(names) > 1:
            raise CatalogError(f"Several Depth Archive catalogs: {sorted(names)}")
        return archive_path(self.data_root, names[0]) if names else path


def host_config(root):
    """Prefer the environment, then a completed mirror, then the local archive.

    The saved locations are those of the computer that wrote them. After a move the mirror is found in the archive folder."""
    local = Path(root) / "state" / "market_depth_viewer.json"
    try:
        values = json.loads(local.read_text())
    except FileNotFoundError:
        values = {}
    except (OSError, ValueError) as exc:
        raise CatalogError("Cannot read Market Depth configuration") from exc
    if not isinstance(values, dict) or any(
        not isinstance(values.get(key, ""), str) for key in ("data_root", "mirror_root")
    ):
        raise CatalogError("Invalid Market Depth configuration")
    if archive := os.environ.get("SR_DEPTH_ARCHIVE_ROOT"):
        return Config(Path(archive).expanduser())
    if mirror := values.get("mirror_root"):
        config = Config(Path(mirror).expanduser(), check_only=True)
        if config.catalog_path.is_file():
            return config
    local_archive = values.get("data_root")
    if not (local_archive and Path(local_archive).expanduser().is_dir()):
        archive_root = storage.for_root(root).settings.archive_root
        for folder in (archive_root / MIRROR, *sorted(archive_root.glob("*-mirror"))):
            config = Config(folder, check_only=True)
            if config.catalog_path.is_file():
                return config
    if archive := local_archive:
        return Config(Path(archive).expanduser(), check_only=True)
    raise NotConfigured("Configure SR_DEPTH_ARCHIVE_ROOT or a local Depth Archive")


def utc_now():
    return datetime.now(timezone.utc)


def dumps(value):
    """Deterministic JSON text, so an unchanged catalog compares equal and re-registration is a no-op."""
    return (
        None
        if value is None
        else json.dumps(value, sort_keys=True, separators=(",", ":"))
    )


def unavailable(config):
    if not config.data_root.is_dir():
        return ["Depth Archive directory unavailable (drive not mounted?)"]
    if not config.catalog_path.is_file():
        return ["No completed Depth Archive catalog in the configured directory"]
    return []


def load_catalog(config):
    try:
        path = config.catalog_path
        with open_archive_file(path) as stream:
            document = json.load(stream)
    except (OSError, ValueError) as exc:
        raise CatalogError("Cannot read the Depth Archive catalog") from exc
    return validate_catalog(document)


def schema_version(raw):
    """The event schema version, recorded as ``depth.schema_version`` or under the producer's own prefix."""
    metadata = raw.schema_arrow.metadata or {}
    versions = [v for k, v in metadata.items() if k.endswith(b".schema_version")]
    return metadata.get(
        b"depth.schema_version", versions[0] if len(versions) == 1 else b""
    ).decode()


def validate_catalog(document, *, native=False):
    contract = document.get("contract") if isinstance(document, dict) else None
    if contract != CONTRACT and not (
        isinstance(contract, str)
        and re.fullmatch(r"[a-z][a-z0-9_-]*\.catalog", contract)
    ):
        raise CatalogError("not a depth.archive document")
    if (
        type(document.get("version")) is not int
        or document["version"] != CONTRACT_VERSION
    ):
        raise CatalogError(
            f"unsupported depth.archive version {document.get('version')!r}; "
            f"this dashboard reads version {CONTRACT_VERSION}"
        )
    if not isinstance(document.get("recordings"), list):
        raise CatalogError("catalog has no recordings list")
    sources = set()
    for recording in document["recordings"]:
        validate_recording(recording, native=native)
        source = recording["source"]
        if source in sources:
            raise CatalogError(f"Duplicate recording source: {source!r}")
        sources.add(source)
    generations = document.get("generations")
    if generations is not None:
        if not isinstance(generations, list):
            raise CatalogError("Invalid Depth Archive generations")
        for generation in generations:
            validate_recording(generation, historical=True)
    publication = document.get("publication")
    if publication is not None:
        validate_publication(publication, native=native)
    return document


def is_int64(value):
    return type(value) is int and -(2**63) <= value < 2**63


def validate_fields(item, *, strings=(), integers=()):
    for key in strings:
        if item.get(key) is not None and not isinstance(item[key], str):
            raise CatalogError(f"Invalid Depth Archive field {key!r}")
    for key in integers:
        if item.get(key) is not None and not is_int64(item[key]):
            raise CatalogError(f"Invalid Depth Archive field {key!r}")


def validate_recording(item, *, historical=False, native=False):
    if (
        not isinstance(item, dict)
        or not isinstance(item.get("source"), str)
        or not item["source"]
    ):
        raise CatalogError("Invalid Depth Archive recording source")
    validate_fields(
        item,
        strings=(
            "artifact",
            "status",
            "schema_version",
            "raw_sha256",
            "output_sha256",
            "file_sha256",
            "raw_published_at",
            "failure_kind",
            "error",
            "published_at",
            "source_fingerprint",
        ),
        integers=("rows",),
    )
    if historical:
        if not item.get("artifact"):
            raise CatalogError("Historical generation has no artifact")
        return
    status = item.get("status", None if native else "complete")
    if status not in (*USABLE, "failed"):
        raise CatalogError(f"Invalid status for recording {item['source']!r}")
    rows = item.get("rows")
    if status in USABLE and (
        (native and rows is None) or (rows is not None and rows < 0)
    ):
        raise CatalogError(f"Invalid row count for recording {item['source']!r}")
    coverage = item.get("coverage")
    if coverage is None:
        return
    if not isinstance(coverage, dict):
        raise CatalogError("Invalid recording coverage")
    validate_fields(coverage, integers=("min_timestamp_ns", "max_timestamp_ns"))
    instruments = coverage.get("instruments")
    if instruments is None:
        return
    if not isinstance(instruments, list) or not all(
        isinstance(row, dict) for row in instruments
    ):
        raise CatalogError("Invalid recording instruments")
    identity_fields = ("alias", "symbol", "exchange", "instrument_type")
    identities = set()
    for row in instruments:
        validate_fields(
            row,
            strings=identity_fields,
            integers=("rows", "min_timestamp_ns", "max_timestamp_ns"),
        )
        identity = tuple(row.get(field) or "" for field in identity_fields)
        if identity in identities:
            raise CatalogError("Duplicate recording instrument")
        identities.add(identity)


def validate_publication(publication, *, native):
    if (
        not isinstance(publication, dict)
        or (native and not isinstance(publication.get("dataset_version"), str))
        or ((native or "id" in publication) and not is_int64(publication.get("id")))
        or (
            (native or "sources" in publication)
            and not isinstance(publication.get("sources"), dict)
        )
    ):
        raise CatalogError("Invalid Depth Archive publication")
    validate_fields(
        publication,
        strings=(
            "dataset_version",
            "published_at",
            "canonical_key",
            "liquidity",
            "liquidity_identity",
        ),
    )
    if publication.get("liquidity_identity") is not None and not publication.get(
        "liquidity"
    ):
        raise CatalogError("Liquidity identity has no publication directory")
    for source, selection in publication.get("sources", {}).items():
        if not isinstance(source, str) or not isinstance(selection, dict):
            raise CatalogError("Invalid publication source selection")
        spans, withheld = selection.get("spans"), selection.get("withheld")
        if not isinstance(spans, list) or not isinstance(withheld, list):
            raise CatalogError(f"Invalid canonical selection for {source!r}")
        stop = 0
        for span in spans:
            if (
                not isinstance(span, list)
                or len(span) != 2
                or not all(is_int64(n) for n in span)
                or not stop <= span[0] < span[1]
            ):
                raise CatalogError(f"Invalid canonical span for {source!r}")
            stop = span[1]
        for window in withheld:
            if (
                not isinstance(window, dict)
                or not isinstance(window.get("alias"), str)
                or any(
                    not is_int64(window.get(key))
                    for key in ("start_sequence", "stop_sequence", "start_ns", "end_ns")
                )
            ):
                raise CatalogError(f"Invalid withheld window for {source!r}")


def liquidity_artifacts(root, publication):
    """Resolve the publication directory and its declared files before inspecting them."""
    run = archive_path(root, publication["liquidity"])
    encoded = publication.get("liquidity_identity")
    try:
        entries = json.loads(encoded) if encoded is not None else []
        if not isinstance(entries, list):
            raise ValueError
        paths = []
        for reference, (identity, digest) in entries:
            size = json.loads(identity)[2]
            if not is_int64(size) or size < 0 or not isinstance(digest, str):
                raise ValueError
            paths.append((reference, size, digest))
    except (TypeError, ValueError, IndexError, KeyError) as exc:
        raise CatalogError("Invalid Depth Archive liquidity identity") from exc
    return run, paths


# -- verification -----------------------------------------------------------------------------------------------
def file_sha256(stream):
    stream.seek(0)
    return hashlib.file_digest(stream, "sha256", _bufsize=HASH_CHUNK).hexdigest()


def verify(data_root, recording, previous=None, *, rehash=False, hash_file=True):
    """Check one catalog recording against its raw Parquet; return the verification columns.

    Native imports reuse verification only when the file identity and producer metadata match.
    Mirror checks can skip hashing unless explicitly requested."""
    try:
        artifact = recording.get("artifact")
        if recording.get("status", "complete") not in USABLE:
            if artifact is not None:
                archive_path(data_root, artifact)
            return dict(
                verification="failed", verification_error=recording.get("error")
            )
        path = archive_file(data_root, artifact)
        stat = path.stat()
    except FileNotFoundError:
        return dict(
            verification="missing",
            verification_error=f"raw Parquet missing: {artifact}",
        )
    except (CatalogError, OSError) as exc:
        return dict(verification="mismatch", verification_error=str(exc))
    if (
        not rehash
        and previous is not None
        and previous["verification"] == "verified"
        and previous.get("verified_file_identity") == file_identity(stat)
        and previous["schema_version"] == recording.get("schema_version")
        and previous["output_sha256"] == recording.get("output_sha256")
        and previous["verified_rows"] == recording.get("rows")
    ):
        return {
            name: previous[name]
            for name in (
                "verification",
                "verification_error",
                "verified_sha256",
                "verified_rows",
                "verified_size",
                "verified_mtime_ns",
                "verified_at",
                "verified_file_identity",
            )
        }
    result = dict(
        verified_size=stat.st_size,
        verified_mtime_ns=stat.st_mtime_ns,
        verified_at=utc_now(),
        verified_sha256=None,
        verified_rows=None,
        verified_file_identity=file_identity(stat),
    )
    problems = []
    try:
        with open_archive_file(path) as stream:
            if (
                file_identity(os.fstat(stream.fileno()))
                != result["verified_file_identity"]
            ):
                raise CatalogError("file changed before verification")
            with pq.ParquetFile(stream) as raw:
                result["verified_rows"] = raw.metadata.num_rows
                version = schema_version(raw)
            if hash_file:
                result["verified_sha256"] = file_sha256(stream)
            unchanged = file_identity(path.stat()) == result["verified_file_identity"]
    except (CatalogError, OSError, UnicodeError, pa.ArrowException) as exc:
        return dict(
            result,
            verification="mismatch",
            verification_error=f"unreadable Parquet: {exc}",
        )
    if result["verified_rows"] != recording.get("rows"):
        problems.append(
            f"footer rows {result['verified_rows']} != catalog rows {recording.get('rows')}"
        )
    if version != (recording.get("schema_version") or ""):
        problems.append(
            f"Parquet schema version {version!r} != catalog {recording.get('schema_version')!r}"
        )
    if (
        hash_file
        and recording.get("output_sha256")
        and result["verified_sha256"] != recording["output_sha256"]
    ):
        problems.append("file SHA-256 differs from the producer digest")
    if not unchanged:
        problems.append("file changed while it was verified")
    return dict(
        result,
        verification="mismatch" if problems else "verified",
        verification_error="; ".join(problems) or None,
    )


# -- registration -------------------------------------------------------------------------------------------------
RECORDING_SCHEMA = pa.schema(
    [
        ("source", pa.string()),
        ("artifact", pa.string()),
        ("status", pa.string()),
        ("rows", pa.int64()),
        ("schema_version", pa.string()),
        ("raw_sha256", pa.string()),
        ("output_sha256", pa.string()),
        ("file_sha256", pa.string()),
        ("raw_published_at", pa.string()),
        ("failure_kind", pa.string()),
        ("error", pa.string()),
        ("coverage", pa.string()),
        ("recovery", pa.string()),
        ("min_timestamp_ns", pa.int64()),
        ("max_timestamp_ns", pa.int64()),
        ("publication_id", pa.int64()),
        ("canonical_spans", pa.string()),
        ("withheld", pa.string()),
        ("current", pa.bool_()),
        ("verification", pa.string()),
        ("verification_error", pa.string()),
        ("verified_sha256", pa.string()),
        ("verified_rows", pa.int64()),
        ("verified_size", pa.int64()),
        ("verified_mtime_ns", pa.int64()),
        ("verified_at", pa.timestamp("us", tz="UTC")),
        ("verified_file_identity", pa.string()),
        ("first_seen_at", pa.timestamp("us", tz="UTC")),
        ("retired_at", pa.timestamp("us", tz="UTC")),
    ]
)
INSTRUMENT_SCHEMA = pa.schema(
    [
        ("source", pa.string()),
        ("artifact", pa.string()),
        ("alias", pa.string()),
        ("symbol", pa.string()),
        ("exchange", pa.string()),
        ("instrument_type", pa.string()),
        ("rows", pa.int64()),
        ("min_timestamp_ns", pa.int64()),
        ("max_timestamp_ns", pa.int64()),
        ("trading_dates", pa.string()),
    ]
)
GENERATION_SCHEMA = pa.schema(
    [
        ("source", pa.string()),
        ("artifact", pa.string()),
        ("published_at", pa.string()),
        ("status", pa.string()),
        ("schema_version", pa.string()),
        ("rows", pa.int64()),
        ("raw_sha256", pa.string()),
        ("output_sha256", pa.string()),
        ("file_sha256", pa.string()),
        ("source_fingerprint", pa.string()),
        ("recovery", pa.string()),
        ("first_seen_at", pa.timestamp("us", tz="UTC")),
    ]
)
# Columns whose change is a real revision (verification timestamps follow the content, not the other way round).
COMPARED = [
    name
    for name in RECORDING_SCHEMA.names
    if name not in ("source", "artifact", "first_seen_at", "verified_at")
]


def recording_row(recording, publication, verified, first_seen):
    coverage = recording.get("coverage") or {}
    selected = (publication or {}).get("sources", {}).get(recording["source"])
    return dict(
        source=recording["source"],
        artifact=recording.get("artifact") or "",
        status=recording["status"],
        rows=recording.get("rows"),
        schema_version=recording.get("schema_version"),
        raw_sha256=recording.get("raw_sha256"),
        output_sha256=recording.get("output_sha256"),
        file_sha256=recording.get("file_sha256"),
        raw_published_at=recording.get("raw_published_at"),
        failure_kind=recording.get("failure_kind"),
        error=recording.get("error"),
        coverage=dumps(recording.get("coverage")),
        recovery=dumps(recording.get("recovery")),
        min_timestamp_ns=coverage.get("min_timestamp_ns"),
        max_timestamp_ns=coverage.get("max_timestamp_ns"),
        publication_id=publication["id"] if selected else None,
        canonical_spans=dumps(selected["spans"]) if selected else None,
        withheld=dumps(selected["withheld"]) if selected else None,
        current=True,
        first_seen_at=first_seen,
        retired_at=None,
        verification=verified["verification"],
        verification_error=verified.get("verification_error"),
        verified_sha256=verified.get("verified_sha256"),
        verified_rows=verified.get("verified_rows"),
        verified_size=verified.get("verified_size"),
        verified_mtime_ns=verified.get("verified_mtime_ns"),
        verified_at=verified.get("verified_at"),
        verified_file_identity=verified.get("verified_file_identity"),
    )


def instrument_rows(recording):
    rows = []
    for item in (recording.get("coverage") or {}).get("instruments") or ():
        rows.append(
            dict(
                source=recording["source"],
                artifact=recording.get("artifact") or "",
                alias=item.get("alias") or "",
                symbol=item.get("symbol") or "",
                exchange=item.get("exchange") or "",
                instrument_type=item.get("instrument_type") or "",
                rows=item.get("rows"),
                min_timestamp_ns=item.get("min_timestamp_ns"),
                max_timestamp_ns=item.get("max_timestamp_ns"),
                trading_dates=dumps(item.get("trading_dates")),
            )
        )
    return rows


def normal(value):
    """Compare stored and new values: JSON text by content, timestamps by instant."""
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc)
    return value


def table(rows, schema):
    return pa.Table.from_pylist(rows, schema=schema)


def existing_rows(con, target=RECORDINGS):
    cursor = con.execute(f"SELECT * FROM {target}")
    names = [column[0] for column in cursor.description]
    return {(row[0], row[1]): dict(zip(names, row)) for row in cursor.fetchall()}


def current_publication(con):
    """Use the committed checkpoint, including a catalog with no publication."""
    row = con.execute(
        "SELECT cursor FROM _ingest_checkpoints WHERE dataset = ? AND scope = '' AND complete",
        [DATASET],
    ).fetchone()
    if row:
        return con.execute(
            f"SELECT * FROM {PUBLICATIONS} WHERE publication_id = ?",
            [json.loads(row[0])["publication_id"]],
        )
    # Compatibility with an installation whose last pre-staging run was interrupted.
    return con.execute(
        f"SELECT * FROM {PUBLICATIONS} ORDER BY publication_id DESC LIMIT 1"
    )


@dataclass
class Report:
    recordings: int = 0
    rows: int = 0
    verified: int = 0
    hashed: int = 0
    problems: int = 0
    inserted: int = 0
    revised: int = 0
    retired: int = 0
    publication_id: int | None = None
    new_publication: bool = False
    imported: int = 0
    imported_rows: int = 0
    errors: list = field(default_factory=list)

    def as_dict(self):
        return dict(self.__dict__)


def matches_import(recording, previous, verified=None):
    """Match staged or current native rows to the recording's verified content."""
    return (
        previous is not None
        and previous["current"]
        and previous["imported_rows"] == recording.get("rows")
        and previous["imported_output_sha256"] == recording.get("output_sha256")
        and (
            verified is None
            or previous["verified_sha256"] == verified["verified_sha256"]
        )
    )


def file_identity(stat):
    return dumps(
        (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    )


def import_events(con, data_root, recording):
    """Stage a recording from a single literal Parquet file, streaming through Arrow."""
    source = recording["source"]
    path = archive_file(data_root, recording["artifact"])
    con.execute(f"DELETE FROM {STAGED_EVENTS} WHERE source = ?", [source])
    with open_archive_file(path) as stream:
        identity = recording["verified_file_identity"]
        if file_identity(os.fstat(stream.fileno())) != identity:
            raise CatalogError(f"{source}: file changed before import")
        with pq.ParquetFile(stream) as raw:
            batches = pa.RecordBatchReader.from_batches(
                raw.schema_arrow, raw.iter_batches()
            )
            con.register("archive_batches", batches)
            try:
                rows = con.execute(
                    f"INSERT INTO {STAGED_EVENTS} BY NAME SELECT ? AS source, * FROM archive_batches",
                    [source],
                ).fetchone()[0]
            finally:
                con.unregister("archive_batches")
        if file_identity(os.fstat(stream.fileno())) != identity:
            raise CatalogError(f"{source}: file changed during import")
    if rows != recording["rows"]:
        raise CatalogError(
            f"{source}: imported {rows} rows, catalog has {recording['rows']}"
        )
    return rows


def register(
    root, document, data_root, *, rehash=False, run_id=None, log=print, progress=None
):
    """Stage each recording durably, then activate the complete catalog in one transaction."""
    validate_catalog(document, native=True)
    with locked(root, "market_depth_register"):
        return _register(root, document, data_root, rehash, run_id, log, progress)


def _problem(report, source, error, log):
    report.errors.append(dict(item=source, error=str(error)))
    report.problems += 1
    log(f"{source}: {error}")


def _register(root, document, data_root, rehash, run_id, log, progress):
    st = storage.for_root(root)
    publication = document.get("publication") or {}
    selections = publication.get("sources", {})
    recordings = document["recordings"]
    report = Report(publication_id=publication.get("id"), recordings=len(recordings))
    with st.read(DATABASE) as con:
        known = existing_rows(con)
        staged = existing_rows(con, STAGED_RECORDINGS)
        current = current_publication(con).fetchone()
    if current and publication and publication["id"] < current[0]:
        raise CatalogError("Depth Archive publication predates the active publication")
    for item in document.get("generations") or ():
        archive_path(data_root, item["artifact"])
    if publication.get("liquidity"):
        try:
            check_liquidity(data_root, publication, rehash=rehash, require_catalog=True)
        except (CatalogError, OSError) as exc:
            _problem(report, "liquidity", exc, log)
    available = {r["source"] for r in recordings if r["status"] in USABLE}
    for source in sorted(selections.keys() - available):
        _problem(
            report, source, "Publication has no usable recording for this source", log
        )

    rows_total = sum(
        r["rows"]
        for r in recordings
        if r["status"] in USABLE
        and not any(
            matches_import(r, cache.get((r["source"], r.get("artifact") or "")))
            for cache in (staged, known)
        )
    )
    candidate = []
    promotions = []
    for done, recording in enumerate(recordings):
        if progress:
            progress(done, report.recordings, report.imported_rows, rows_total)
        key = (recording["source"], recording.get("artifact") or "")
        previous = known.get(key)
        cache = staged.get(key) or previous
        verified = verify(data_root, recording, cache, rehash=rehash)
        if verified.get("verified_at") is not None and (
            cache is None or verified["verified_at"] != cache["verified_at"]
        ):
            report.hashed += 1
        row = recording_row(
            recording,
            publication,
            verified,
            previous["first_seen_at"] if previous else utc_now(),
        )
        if recording["status"] in USABLE:
            report.rows += recording["rows"]
        if verified["verification"] == "verified":
            report.verified += 1
            if matches_import(recording, previous, verified):
                imported_at = previous["imported_at"]
            else:
                pending = staged.get(key)
                if matches_import(recording, pending, verified):
                    imported_at = pending["imported_at"]
                else:
                    try:
                        imported_at = _stage_recording(
                            st, data_root, row, report, run_id
                        )
                    except (
                        CatalogError,
                        OSError,
                        duckdb.Error,
                        pa.ArrowException,
                    ) as exc:
                        _problem(report, key[0], f"import failed: {exc}", log)
                        continue
                    log(f"{key[0]}: staged {row['rows']} events")
                promotions.append(key[0])
            row.update(
                imported_output_sha256=recording.get("output_sha256"),
                imported_rows=row["rows"],
                imported_at=imported_at,
            )
        elif verified["verification"] != "failed":
            _problem(report, key[0], verified["verification_error"], log)
        candidate.append((row, previous, instrument_rows(recording)))

    if not report.problems:
        try:
            _publish(st, document, known, candidate, promotions, report, run_id)
        except duckdb.Error as exc:
            raise CatalogError(
                f"Depth Archive publication transaction failed: {exc}"
            ) from exc
    if progress:
        progress(report.recordings, report.recordings, report.imported_rows, rows_total)
    return report


def _stage_recording(st, data_root, row, report, run_id):
    source, artifact = row["source"], row["artifact"]
    now = utc_now()
    with st.write(DATABASE, priority="bulk", heavy=True) as con:
        imported = import_events(con, data_root, row)
        con.execute(f"DELETE FROM {STAGED_RECORDINGS} WHERE source = ?", [source])
        _store_recording(
            con, row, STAGED_RECORDINGS, row["output_sha256"], imported, now
        )
        ingest.set_checkpoint(
            con,
            DATASET,
            {
                "source": source,
                "artifact": artifact,
                "publication_id": report.publication_id,
            },
            scope="staging",
            rows=imported,
            run_id=run_id,
        )
    report.imported += 1
    report.imported_rows += imported
    return now


def _store_recording(con, row, target, digest, rows, imported_at):
    result = ingest.upsert(
        con,
        target,
        table([row], RECORDING_SCHEMA),
        ["source", "artifact"],
        compare=COMPARED,
    )
    con.execute(
        f"UPDATE {target} SET imported_output_sha256 = ?, imported_rows = ?, imported_at = ? "
        "WHERE source = ? AND artifact = ?",
        [digest, rows, imported_at, row["source"], row["artifact"]],
    )
    return result


def _publish(st, document, known, candidate, promotions, report, run_id):
    now = utc_now()
    seen = {(row["source"], row["artifact"]) for row, _, _ in candidate}
    stale = [key for key, row in known.items() if row["current"] and key not in seen]
    with st.write(DATABASE, priority="bulk", heavy=bool(promotions)) as con:
        if promotions:
            con.execute(
                f"DELETE FROM {EVENTS} WHERE source IN (SELECT unnest(?))", [promotions]
            )
            con.execute(
                f"INSERT INTO {EVENTS} BY NAME SELECT * FROM {STAGED_EVENTS} WHERE source IN (SELECT unnest(?))",
                [promotions],
            )
        for row, previous, instruments in candidate:
            if (
                previous is not None
                and row["source"] not in promotions
                and all(
                    normal(row[name]) == normal(previous[name]) for name in COMPARED
                )
            ):
                continue
            result = _store_recording(
                con,
                row,
                RECORDINGS,
                row.get("imported_output_sha256"),
                row.get("imported_rows"),
                row.get("imported_at"),
            )
            report.inserted += result.inserted
            report.revised += result.updated
            con.execute(
                f"DELETE FROM {INSTRUMENTS} WHERE source = ? AND artifact = ?",
                [row["source"], row["artifact"]],
            )
            if instruments:
                ingest.upsert(
                    con,
                    INSTRUMENTS,
                    table(instruments, INSTRUMENT_SCHEMA),
                    INSTRUMENT_SCHEMA.names[:6],
                    strict=True,
                )
        for source, artifact in stale:
            con.execute(
                f"UPDATE {RECORDINGS} SET current = FALSE, retired_at = ? WHERE source = ? AND artifact = ?",
                [now, source, artifact],
            )
        report.retired = len(stale)
        _record_publication(con, document, report, now)
        con.execute(f"DELETE FROM {STAGED_EVENTS}")
        con.execute(f"DELETE FROM {STAGED_RECORDINGS}")
        con.execute(
            "DELETE FROM _ingest_checkpoints WHERE dataset = ? AND scope = 'staging'",
            [DATASET],
        )
        ingest.set_checkpoint(
            con,
            DATASET,
            {
                "publication_id": report.publication_id,
                "recordings": report.recordings,
                "rows": report.rows,
            },
            complete=True,
            run_id=run_id,
        )


def _record_publication(con, document, report, now):
    generations = [
        {**item, "recovery": dumps(item.get("recovery")), "first_seen_at": now}
        for item in document.get("generations") or ()
    ]
    if generations:
        ingest.insert_new(
            con,
            GENERATIONS,
            table(generations, GENERATION_SCHEMA),
            ["source", "artifact"],
        )
    publication = document.get("publication")
    if publication:
        values = [
            publication["id"],
            publication["dataset_version"],
            publication.get("published_at"),
            publication.get("canonical_key"),
            publication.get("liquidity"),
            publication.get("liquidity_identity"),
            dumps(publication.get("algorithms")),
            dumps(publication.get("exclusions")),
            dumps(publication["sources"]),
        ]
        previous = con.execute(
            f"SELECT * EXCLUDE (imported_at) FROM {PUBLICATIONS} WHERE publication_id = ?",
            [publication["id"]],
        ).fetchone()
        if previous is None or [normal(value) for value in previous] != [
            normal(value) for value in values
        ]:
            con.execute(
                f"INSERT OR REPLACE INTO {PUBLICATIONS} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [*values, now],
            )
        report.new_publication = previous is None


def sync(root, config=None, *, rehash=False, run_id=None, log=print, progress=None):
    """Check a publication or explicitly import its events into the local database."""
    require("depth_archive", root)
    config = config or host_config(root)
    if not config.data_root.is_dir():
        raise CatalogError(
            f"Depth Archive DATA_ROOT is not available: {config.data_root}"
        )
    if config.check_only:
        result = check_archive(config, rehash=rehash)
        counts = result["counts"]
        return Report(
            recordings=counts["recordings"],
            rows=counts["raw_events"],
            verified=counts["verified_recordings"],
            problems=len(result["errors"]),
            publication_id=counts["publication"],
        )
    return register(
        root,
        load_catalog(config),
        config.data_root,
        rehash=rehash,
        run_id=run_id,
        log=log,
        progress=progress,
    )


# -- summary for the Data Sources page ------------------------------------------------------------------------------
SUMMARY = "state/market_depth_archive.json"


def iso_ns(value):
    if value is None:
        return None
    return (
        datetime.fromtimestamp(value / 1e9, timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def summary(
    root,
    config=None,
    *,
    status="ok",
    error=None,
    progress=None,
    live=None,
    missing=None,
):
    """What the Data Sources page shows for Depth Archive (source ``summary`` in config/data_sources.json): historical
    coverage, recordings and events, storage, import progress and ETA, live state and per-recording errors."""
    st = storage.for_root(root)
    out = dict(
        status=status,
        generated_at=utc_now().isoformat().replace("+00:00", "Z"),
        records=None,
        records_label="Canonical events",
        first=None,
        last=None,
        counts={},
        storage_bytes={},
        errors=[],
    )
    out["import"] = progress
    if missing:
        out["missing"] = list(
            missing
        )  # shown as the source's "Missing" configuration (not an error)
    db = st.database(DATABASE).path
    out["storage_bytes"][f"{DATABASE}.duckdb"] = sum(
        p.stat().st_size for p in (db, Path(f"{db}.wal")) if p.exists()
    )
    try:
        with st.read(DATABASE) as con:
            row = con.execute(f"""SELECT count(*), count(*) FILTER (verification = 'verified'),
                                         sum(rows) FILTER (status IN ('complete', 'partial')),
                                         min(min_timestamp_ns), max(max_timestamp_ns),
                                         sum(json_array_length(withheld))
                                  FROM {RECORDINGS} WHERE current""").fetchone()
            spans = con.execute(
                f"SELECT canonical_spans FROM {RECORDINGS} WHERE current AND "
                "canonical_spans IS NOT NULL"
            ).fetchall()
            problems = con.execute(f"""SELECT source, coalesce(verification_error, error, verification)
                                      FROM {RECORDINGS} WHERE current AND (verification <> 'verified'
                                      OR status NOT IN ('complete', 'partial')) ORDER BY source""").fetchall()
            artifacts = con.execute(
                f"SELECT artifact FROM {RECORDINGS} WHERE current AND artifact <> ''"
            ).fetchall()
            imported = con.execute(
                f"SELECT count(*), sum(imported_rows) FROM {RECORDINGS} "
                "WHERE current AND imported_rows IS NOT NULL"
            ).fetchone()
            aliases = con.execute(
                f"SELECT count(DISTINCT alias) FROM {INSTRUMENTS} i JOIN {RECORDINGS} r "
                "USING (source, artifact) WHERE r.current"
            ).fetchone()[0]
            published = current_publication(con).fetchone()
    except Exception as exc:  # noqa: BLE001 - before the first sync the tables may not exist yet
        out["errors"].append(dict(item="catalog", error=f"{type(exc).__name__}: {exc}"))
        row, spans, problems, artifacts, aliases, published = (
            (0, 0, None, None, None, None),
            [],
            [],
            [],
            None,
            None,
        )
        imported = (0, None)
    canonical = sum(
        stop - start for (value,) in spans for start, stop in json.loads(value)
    )
    out.update(
        records=canonical if spans else imported[1],
        first=iso_ns(row[3]),
        last=iso_ns(row[4]),
    )
    if not spans:
        out["records_label"] = "Imported events (no canonical selection published yet)"
    out["counts"] = dict(
        recordings=row[0],
        verified_recordings=row[1],
        raw_events=row[2],
        imported_recordings=imported[0],
        imported_events=imported[1],
        instruments=aliases,
        withheld_windows=row[5],
        publication=published[0] if published else None,
    )
    out["errors"].extend(
        dict(item=source, error=str(problem)) for source, problem in problems
    )
    if error:
        out["errors"].insert(0, dict(item="sync", error=str(error)))
    if config is not None:
        raw = 0
        for (artifact,) in artifacts:
            try:
                raw += archive_file(config.data_root, artifact).stat().st_size
            except (CatalogError, OSError):
                pass
        out["storage_bytes"]["archive raw Parquet"] = raw
    if live is not None:
        out["live"] = live
    return out


def check_liquidity(root, publication, *, rehash=False, require_catalog=False):
    run, entries = liquidity_artifacts(root, publication)
    for artifact in ("build.json", "liquidity.duckdb"):
        archive_path(run, artifact)
        if require_catalog:
            archive_file(run, artifact)
    for artifact, size, digest in entries:
        path = archive_file(run, artifact)
        if path.stat().st_size != size:
            raise CatalogError(
                f"Liquidity file differs from the publication: {artifact!r}"
            )
        if rehash:
            with open_archive_file(path) as stream:
                if file_sha256(stream) != digest:
                    raise CatalogError(
                        f"Liquidity file differs from the publication: {artifact!r}"
                    )


def check_archive(config, *, rehash=False):
    """Check that the activated publication is locally readable without importing any events."""
    document = load_catalog(config)
    publication = document.get("publication") or {}
    if not publication.get("liquidity"):
        raise CatalogError("No published Depth Archive liquidity catalog is available")
    if "id" not in publication or "sources" not in publication:
        raise CatalogError(
            "Published Depth Archive liquidity catalog has no source selection"
        )
    recordings = [
        row for row in document["recordings"] if row["source"] in publication["sources"]
    ]
    root = config.data_root.resolve()
    out = dict(
        status="ok",
        generated_at=utc_now().isoformat(),
        records=0,
        records_label="Canonical events",
        first=None,
        last=None,
        counts={},
        storage_bytes={},
        errors=[],
    )
    missing = publication["sources"].keys() - {row["source"] for row in recordings}
    out["errors"].extend(
        dict(item=source, error="Published raw generation is missing from the catalog")
        for source in sorted(missing)
    )
    bytes_raw = 0
    verified = 0
    bounds = []
    for row in recordings:
        source = row["source"]
        selection = publication["sources"][source]
        out["records"] += sum(stop - start for start, stop in selection["spans"])
        coverage = row.get("coverage") or {}
        if (
            coverage.get("min_timestamp_ns") is not None
            and coverage.get("max_timestamp_ns") is not None
        ):
            bounds.append((coverage["min_timestamp_ns"], coverage["max_timestamp_ns"]))
        checked = verify(root, row, rehash=rehash, hash_file=rehash)
        bytes_raw += checked.get("verified_size", 0)
        if checked["verification"] == "verified":
            verified += 1
        else:
            out["errors"].append(dict(item=source, error=checked["verification_error"]))
    try:
        check_liquidity(root, publication, rehash=rehash)
    except (CatalogError, OSError) as exc:
        out["errors"].append(dict(item="liquidity", error=str(exc)))
    if bounds:
        out.update(
            first=iso_ns(min(first for first, _ in bounds)),
            last=iso_ns(max(last for _, last in bounds)),
        )
    out["counts"] = dict(
        recordings=len(recordings),
        verified_recordings=verified,
        raw_events=sum(row.get("rows") or 0 for row in recordings),
        withheld_windows=sum(
            len(item["withheld"]) for item in publication["sources"].values()
        ),
        publication=publication["id"],
    )
    out["storage_bytes"]["published raw Parquet"] = bytes_raw
    if out["errors"]:
        out["status"] = "partial"
    return out


def write_summary(root, value):
    from backend.common.common import atomic_write_json

    atomic_write_json(json.loads(json.dumps(value, default=str)), Path(root) / SUMMARY)


class Progress:
    """register()'s progress callback: keeps an import-progress record with a rate and ETA, rewritten at most every
    ``every`` seconds (and at the end) into the summary file."""

    def __init__(self, root, config, every=10.0, clock=None):
        import time

        self.root, self.config, self.every = root, config, every
        self.clock = clock or time.monotonic
        self.started, self.written = self.clock(), None
        self.started_at = utc_now().isoformat().replace("+00:00", "Z")
        self.state = None

    def __call__(self, done, total, rows_done, rows_total):
        elapsed = self.clock() - self.started
        eta = rate = None
        if done < total and elapsed > 0:
            # Imports dominate: estimate from rows imported so far when there are rows to import.
            if rows_total and rows_done:
                remaining = elapsed / rows_done * (rows_total - rows_done)
                rate = f"{rows_done / elapsed:,.0f} events/s"
            elif done:
                remaining = elapsed / done * (total - done)
                rate = f"{done / elapsed * 60:.1f} recordings/min"
            else:
                remaining = None
            if remaining is not None:
                eta = (
                    (utc_now() + timedelta(seconds=remaining))
                    .isoformat()
                    .replace("+00:00", "Z")
                )
        self.state = dict(
            pending=done < total,
            state="running" if done < total else "finished",
            done=done,
            total=total,
            rows_done=rows_done,
            rows_total=rows_total,
            started_at=self.started_at,
            eta=eta,
            rate=rate,
        )
        now = self.clock()
        if done >= total or self.written is None or now - self.written >= self.every:
            self.written = now
            write_summary(
                self.root,
                summary(self.root, self.config, status="running", progress=self.state),
            )


# -- reconciliation -----------------------------------------------------------------------------------------------
def reconcile(root, config=None, *, deep=False, document=None):
    """Compare the producer's catalog, its raw Parquet, the registered catalog and the imported events, writing
    nothing.

    Checks every current recording's footer rows and file SHA-256, and that events holds exactly the catalog's
    rows of the current generation; ``deep`` also recomputes the SHA-256 of all raw record bytes (the producer's
    ``raw_sha256``) from the Parquet and from the imported copy, which reads every event twice. Returns totals and
    per-recording differences."""
    config = config or host_config(root)
    document = validate_catalog(
        document if document is not None else load_catalog(config), native=True
    )
    st = storage.for_root(root)
    with st.read(DATABASE) as con:
        registered = existing_rows(con)
        native = dict(
            con.execute(f"SELECT source, count(*) FROM {EVENTS} GROUP BY 1").fetchall()
        )
    totals = dict(
        recordings=0,
        complete=0,
        partial=0,
        failed=0,
        rows=0,
        canonical_rows=0,
        withheld_windows=0,
        verified=0,
        registered=sum(1 for row in registered.values() if row["current"]),
        imported=0,
        native_rows=sum(native.values()),
    )
    differences = []
    publication = document.get("publication") or {}
    for recording in document["recordings"]:
        totals["recordings"] += 1
        totals[recording["status"]] = totals.get(recording["status"], 0) + 1
        key = (recording["source"], recording.get("artifact") or "")
        if key not in registered:
            differences.append(
                dict(source=key[0], artifact=key[1], problem="not registered")
            )
        if recording["status"] not in USABLE:
            continue
        totals["rows"] += recording.get("rows") or 0
        selected = publication.get("sources", {}).get(recording["source"])
        if selected:
            totals["canonical_rows"] += sum(
                stop - start for start, stop in selected["spans"]
            )
            totals["withheld_windows"] += len(selected["withheld"])
        row = registered.get(key) or {}
        if row.get("imported_output_sha256") != recording.get(
            "output_sha256"
        ) or native.get(key[0]) != recording.get("rows"):
            differences.append(
                dict(
                    source=key[0],
                    artifact=key[1],
                    problem=(
                        f"imported {native.get(key[0], 0)} rows of generation {row.get('imported_output_sha256')}, catalog "
                        f"has {recording.get('rows')} of {recording.get('output_sha256')}"
                    ),
                )
            )
        else:
            totals["imported"] += 1
            if (
                deep
                and recording.get("raw_sha256")
                and native_records_sha256(st, key[0]) != recording["raw_sha256"]
            ):
                differences.append(
                    dict(
                        source=key[0],
                        artifact=key[1],
                        problem="imported raw record SHA-256 differs",
                    )
                )
        checked = verify(config.data_root, recording, rehash=True)
        if checked["verification"] != "verified":
            differences.append(
                dict(
                    source=key[0],
                    artifact=key[1],
                    problem=checked["verification_error"],
                )
            )
            continue
        if deep and recording.get("raw_sha256"):
            digest = raw_records_sha256(
                archive_file(config.data_root, recording["artifact"])
            )
            if digest != recording["raw_sha256"]:
                differences.append(
                    dict(
                        source=key[0],
                        artifact=key[1],
                        problem="raw record SHA-256 differs",
                    )
                )
                continue
        totals["verified"] += 1
    return dict(
        totals=totals,
        differences=differences,
        publication_id=publication.get("id"),
        deep=deep,
    )


def _hash_binary(digest, chunk):
    """Feed the concatenated values of a binary or large_binary Arrow array to ``digest``."""
    offsets = chunk.buffers()[1]
    if offsets is None or len(chunk) == 0:
        return
    width = 8 if pa.types.is_large_binary(chunk.type) else 4
    values = np.frombuffer(
        offsets,
        dtype=np.int64 if width == 8 else np.int32,
        count=len(chunk) + 1,
        offset=width * chunk.offset,
    )
    start, stop = int(values[0]), int(values[-1])
    digest.update(memoryview(chunk.buffers()[2])[start:stop])


def raw_records_sha256(path):
    """SHA-256 of every raw record's bytes in file order (the producer's raw_sha256)."""
    digest = hashlib.sha256()
    with open_archive_file(path) as stream, pq.ParquetFile(stream) as raw:
        for batch in raw.iter_batches(columns=["raw_record"], batch_size=65_536):
            column = batch.column("raw_record")
            for chunk in column.chunks if hasattr(column, "chunks") else [column]:
                _hash_binary(digest, chunk)
    return digest.hexdigest()


def native_records_sha256(st, source):
    """The same digest over the imported copy in events, in sequence order."""
    digest = hashlib.sha256()
    with st.read(DATABASE) as con:
        reader = con.sql(
            f"SELECT raw_record FROM {EVENTS} WHERE source = ? ORDER BY sequence",
            params=[source],
        ).to_arrow_reader(65_536)
        for batch in reader:
            _hash_binary(digest, batch.column(0))
    return digest.hexdigest()
