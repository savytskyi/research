"""Read and write legacy dataset paths backed by DuckDB or ordinary files."""

import hashlib
import os
from pathlib import Path, PurePosixPath
import tempfile

from backend.common.common import atomic_write_bytes as write_file_bytes, ensure_parent
from backend.common import testguard as _testguard


def atomic_write_bytes(path, content, *, before_replace=None):
    """Write ``content`` atomically. A tabular dataset path (a ``.csv`` under data/clean, data/derived, ...; see
    atomic_write_csv) is parsed once and stored as typed rows in DuckDB instead; read it back with
    read_dataset_csv / read_data_bytes (canonical rendering) and hash it with data_digest.

    For files, before_replace receives the complete temporary file before it becomes visible.
    """
    found = _dataset(path)
    if found is not None:
        from backend.storage import datasets

        storage, ref = found
        datasets.write_text(
            storage,
            ref.dataset,
            bytes(content).decode("utf-8"),
            legacy_path=path,
            edition=ref.edition,
        )
        return
    write_file_bytes(path, content, before_replace=before_replace)


def _dataset(path):
    """(storage, dataset ref) when ``path`` is a tabular dataset stored in DuckDB (storage.paths), else None."""
    from backend.storage.paths import locate

    return locate(path)


def is_dataset_path(path):
    """True when ``path`` names a tabular dataset (stored in DuckDB; no file exists at that path)."""
    return _dataset(path) is not None


def atomic_write_csv(df, path):
    """Persist a complete tabular dataset snapshot.

    Paths under data/clean, data/derived, data/model, data/asof and data/events are datasets: the frame is stored
    as typed rows in its domain DuckDB database (config/storage.json); only rows that changed are written. No file
    is written at ``path`` (optional CSV exports: SR_STORAGE_EXPORTS=1). Any other path is written as a file,
    atomically, as before.
    """
    found = _dataset(path)
    if found is not None:
        from backend.storage import datasets

        storage, ref = found
        datasets.write(storage, ref.dataset, df, legacy_path=path, edition=ref.edition)
        return
    _testguard.check_write_path(path)  # SR_TEST_MODE=1: never a production file
    path = Path(path)
    ensure_parent(path)
    fd, tmp = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".csv", dir=str(path.parent)
    )
    os.close(fd)
    try:
        df.to_csv(tmp, index=False)
        os.replace(tmp, path)
    finally:
        if Path(tmp).exists():
            Path(tmp).unlink(missing_ok=True)


def read_csv_if_exists(path, **kwargs):
    """A tabular dataset (typed rows from DuckDB, returned as pd.read_csv returned the former file) or a plain CSV
    file; empty DataFrame if absent."""
    found = _dataset(path)
    if found is not None:
        from backend.storage import datasets

        storage, ref = found
        return datasets.read(storage, ref.dataset, ref.edition, **kwargs)
    import pandas as pd

    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return pd.DataFrame()
    kwargs.setdefault("low_memory", False)
    return pd.read_csv(path, **kwargs)


def read_dataset_csv(path, **kwargs):
    """``pd.read_csv(path, **kwargs)`` for a tabular dataset (read from typed DuckDB columns, no CSV parsing) or a
    plain file. Raises FileNotFoundError like a missing file when the dataset was never written."""
    found = _dataset(path)
    if found is None:
        import pandas as pd

        return pd.read_csv(path, **kwargs)
    from backend.storage import datasets

    storage, ref = found
    if not datasets.exists(storage, ref.dataset, ref.edition):
        raise FileNotFoundError(
            f"dataset {ref.dataset}{'@' + ref.edition if ref.edition else ''} ({path}) not stored"
        )
    return datasets.read(storage, ref.dataset, ref.edition, **kwargs)


def read_data_rows(path):
    """Rows as dicts of strings (``csv.DictReader`` semantics: every value text, missing = ''); [] if absent."""
    if not data_exists(path):
        return []
    frame = read_dataset_csv(path, dtype=str, keep_default_na=False)
    return frame.to_dict("records")


def read_data_bytes(path):
    """Bytes of a data file; for a tabular dataset its canonical CSV rendering (deterministic for the stored data,
    SHA-256 = data_digest(path))."""
    found = _dataset(path)
    if found is None:
        return Path(path).read_bytes()
    from backend.storage import datasets

    storage, ref = found
    text = datasets.read_text(storage, ref.dataset, ref.edition)
    if text is None:
        raise FileNotFoundError(f"dataset {ref.dataset} ({path}) not stored")
    return text.encode("utf-8")


def data_digest(path):
    """SHA-256 hex of read_data_bytes(path), without rendering datasets again (cached per revision)."""
    found = _dataset(path)
    if found is None:
        h = hashlib.sha256()
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                h.update(block)
        return h.hexdigest()
    from backend.storage import datasets

    storage, ref = found
    value = datasets.digest(storage, ref.dataset, ref.edition)
    if value is None:
        raise FileNotFoundError(f"dataset {ref.dataset} ({path}) not stored")
    return value


def data_exists(path):
    """``Path(path).exists()`` for data files, answering from DuckDB for tabular datasets."""
    found = _dataset(path)
    if found is None:
        return Path(path).exists()
    from backend.storage import datasets

    storage, ref = found
    return datasets.exists(storage, ref.dataset, ref.edition)


def data_mtime(path):
    """Last-change time (epoch seconds) of a data file, or of a dataset's last changing write; None if absent."""
    found = _dataset(path)
    if found is None:
        try:
            return Path(path).stat().st_mtime
        except FileNotFoundError:
            return None
    from backend.storage import datasets

    storage, ref = found
    info = datasets.stamp(storage, ref.dataset, ref.edition)
    return None if info is None else info["updated_at"].timestamp()


def data_stamp(path):
    """Short change token for cache keys: dataset revision, or file mtime+size; '-' when absent."""
    found = _dataset(path)
    if found is None:
        try:
            st = Path(path).stat()
        except FileNotFoundError:
            return "-"
        return f"{st.st_mtime_ns}:{st.st_size}"
    from backend.storage import datasets

    storage, ref = found
    info = datasets.stamp(storage, ref.dataset, ref.edition)
    return "-" if info is None else info["token"]


def remove_data(path):
    """``Path(path).unlink(missing_ok=True)`` for data files; a tabular dataset is removed from DuckDB."""
    found = _dataset(path)
    if found is None:
        Path(path).unlink(missing_ok=True)
        return
    from backend.storage import datasets

    storage, ref = found
    if ref.edition is not None:
        raise ValueError(f"{path}: dataset editions are immutable")
    datasets.delete(storage, ref.dataset, legacy_path=path)


def storage_root(source):
    """Application root for ``source``: a root directory, or a legacy path such as
    ``<root>/data/options/options.sqlite3`` (the directory above its last ``data`` segment; a path outside any
    ``data`` directory maps to its parent directory). The legacy file is never opened."""
    path = Path(os.path.abspath(os.fspath(source)))
    parts = PurePosixPath(path).parts
    for i in range(len(parts) - 1, 0, -1):
        if parts[i] == "data":
            return Path(*parts[:i])
    return path if path.is_dir() else path.parent
