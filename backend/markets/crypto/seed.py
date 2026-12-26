"""Install checkpointed qualification databases at unused storage destinations."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import tempfile

import duckdb

import backend.storage as storage
from backend.storage import migrations
from .model import EXCHANGES


def sha256(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def install_seed(st, seed):
    if st.settings.readonly:
        raise storage.ReadOnlyStorage(
            "A production read-only worktree cannot install a seed"
        )
    manifest = json.loads((seed / "coverage.json").read_text())["exchanges"]
    verified = []
    for exchange in EXCHANGES:
        db = st.database_for(exchange)
        source = seed / "data" / "db" / f"{exchange}.duckdb"
        digest = manifest[exchange]["sha256"]
        if source.with_suffix(".duckdb.wal").exists() or sha256(source) != digest:
            raise ValueError(f"{exchange}: seed must match its checkpointed manifest")
        with duckdb.connect(str(source), read_only=True) as con:
            applied = migrations.applied(con)
            steps = db.steps()
            if migrations.check(steps, applied) or migrations.pending(steps, applied):
                raise ValueError(
                    f"{exchange}: seed schema does not match this revision"
                )
        db._prepare_dir()  # Check the managed volume marker before staging a copy.
        verified.append((db, source, digest))

    # Hold the same locks as the collector. Reject every occupied destination before publishing any file.
    from contextlib import ExitStack

    with ExitStack() as locks:
        for db, _, _ in verified:
            locks.enter_context(db.lock.exclusive(st.settings.lock_timeout))
        for db, _, digest in verified:
            if db.path.with_suffix(".duckdb.wal").exists() or (
                db.path.exists() and sha256(db.path) != digest
            ):
                raise FileExistsError(
                    f"{db.path}: existing observations preserved; seed install requires an unused destination"
                )
        for db, source, digest in verified:
            if db.path.exists():  # An exact prior install is a successful replay.
                continue
            with tempfile.NamedTemporaryFile(
                dir=db.path.parent, prefix=f".{db.name}-seed-", delete=False
            ) as handle:
                temporary = Path(handle.name)
                try:
                    with source.open("rb") as original:
                        shutil.copyfileobj(original, handle, length=1024 * 1024)
                    handle.flush()
                    os.fsync(handle.fileno())
                    if sha256(temporary) != digest:
                        raise ValueError(f"{db.name}: copied seed checksum differs")
                    os.rename(temporary, db.path)
                finally:
                    temporary.unlink(missing_ok=True)
    return [db.path for db, _, _ in verified]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=Path)
    args = parser.parse_args()
    for path in install_seed(storage.for_root(), args.seed):
        print(path)


if __name__ == "__main__":
    main()
