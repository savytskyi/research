"""Test helpers: seed or tamper with tabular datasets the way production stores them (DuckDB + CSV export).

Collectors read clean/derived CSV datasets from DuckDB (storage.datasets), not from the files on disk, which are only
exports. A fixture that represents "data already stored" must therefore be written through the storage layer.
"""

import pandas as pd

from backend.storage import path_io


def seed_csv(path, frame):
    """Store ``frame`` at dataset path ``path`` exactly as a collector would (DuckDB + export)."""
    path_io.atomic_write_csv(
        frame if isinstance(frame, pd.DataFrame) else pd.DataFrame(frame), path
    )


def seed_text(path, text):
    """Store exact CSV ``text`` at dataset path ``path`` (DuckDB + export); for malformed-content fixtures.
    A path outside the dataset areas (e.g. data/raw) is an ordinary file and is written as one."""
    from pathlib import Path
    from backend.storage import datasets
    from backend.storage.paths import locate

    found = locate(path)
    if found is None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text)
        return
    st, ref = found
    # an existing edition is replaced (tamper/corruption fixtures); collectors can never change one
    datasets.write_text(
        st, ref.dataset, text, legacy_path=path, edition=ref.edition, replace=True
    )


def stored_text(path):
    return path_io.read_data_bytes(path).decode("utf-8")
