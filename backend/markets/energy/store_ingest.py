"""Archive, schema, and error handling shared by energy snapshot writers."""

from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path

import duckdb
import pyarrow as pa

from backend.storage.path_io import atomic_write_bytes


def utc_now():
    # Keep subsecond precision so the stamp cannot precede a byte read in the same second.
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def dump(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def read_raw_archive(root, archive_path):
    """Exact archived input bytes for a raw_inputs.archive_path: plain `.bin` or gzip `.bin.gz`."""
    data = (Path(root) / archive_path).read_bytes()
    return gzip.decompress(data) if str(archive_path).endswith(".gz") else data


def _archive_sha256(path):
    """SHA-256 of the archived input bytes (decompressed for .gz, streamed), or None if unreadable."""
    digest_ = hashlib.sha256()
    try:
        with (
            gzip.open(path, "rb") if path.name.endswith(".gz") else path.open("rb")
        ) as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest_.update(chunk)
    except (OSError, EOFError, gzip.BadGzipFile):
        return None
    return digest_.hexdigest()


def archive_input(root, content):
    """Archive normalization input bytes under data/energy/raw, named by the SHA-256 of the bytes.

    New archives are gzip (`<sha>.bin.gz`, 24-31x smaller on production JSON): every changed Comtrade
    country file or ENTSOG flows.json used to add a full uncompressed copy (up to 864 MB each). An
    existing `<sha>.bin` is kept (repaired in place if corrupt) so raw_inputs rows stay valid.
    Returns the archive path relative to root.
    """
    root = Path(root)
    raw_hash = hashlib.sha256(content).hexdigest()
    plain = f"data/energy/raw/{raw_hash}.bin"
    if (root / plain).exists():
        if _archive_sha256(root / plain) != raw_hash:
            atomic_write_bytes(root / plain, content)
        return plain
    packed = plain + ".gz"
    if _archive_sha256(root / packed) != raw_hash:
        atomic_write_bytes(
            root / packed, gzip.compress(content, compresslevel=6, mtime=0)
        )
    return packed


WITHDRAWN_METADATA = dump({"withdrawn": True})
_INCOMING = pa.schema(
    [
        ("series_ord", pa.int64()),
        ("series_id", pa.string()),
        ("period", pa.string()),
        ("value", pa.float64()),
        ("original_value", pa.float64()),
        ("original_unit", pa.string()),
        ("conversion", pa.string()),
        ("metadata", pa.string()),
        ("source_updated_at", pa.string()),
        ("content_hash", pa.string()),
    ]
)


def _transaction_cause(error):
    while "transaction is aborted" in str(error) and error.__context__ is not None:
        error = error.__context__
    return error


def _memory_exhausted(error):
    """DuckDB ran out of memory in a statement or during COMMIT (reported as a transaction or fatal error)."""
    cause = _transaction_cause(error)
    return isinstance(cause, duckdb.OutOfMemoryException) or (
        isinstance(cause, duckdb.Error)
        and any(
            text in str(cause)
            for text in (
                "Out of Memory",
                "could not allocate block",
                "failed to pin block",
            )
        )
    )
