"""Contents of a retired plugin data directory, read without changing it.

    python -m backend.portability.plugin_copies DIRECTORY

Prints {"files": {path: [bytes, sha256]}, "problems": [...]}. frontend/server/plugins/copies.ts keeps ``files`` as the
copy's manifest and accepts a copy only without problems: every entry is a readable regular file, every SQLite database
passes quick_check and every DuckDB database opens with its catalog, replaying its WAL in memory."""

from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory

from backend.storage.engine import connect_duckdb

from .snapshot import engine, sha256

MANIFEST = ".recovery-copy.json"


def _quick_check(uri):
    with closing(sqlite3.connect(uri, uri=True)) as con:
        found = [row[0] for row in con.execute("PRAGMA quick_check")]
    if found != ["ok"]:
        raise ValueError("quick_check failed")


def _check_sqlite(path):
    journals = [Path(f"{path}{suffix}") for suffix in ("-wal", "-journal")]
    journals = [p for p in journals if p.exists() and p.stat().st_size]
    if not journals:
        # Any other read-only mode may create -shm and -wal files beside the database.
        return _quick_check(f"{path.as_uri()}?immutable=1")
    with TemporaryDirectory(prefix="sr-plugin-copy-") as folder:
        for source in (path, *journals):
            shutil.copyfile(source, Path(folder, source.name))
        _quick_check(Path(folder, path.name).as_uri())


def _check_duckdb(path):
    with closing(connect_duckdb(path, read_only=True)) as con:
        con.execute("SELECT count(*) FROM duckdb_columns()").fetchall()


def describe(directory):
    directory = Path(directory).resolve(strict=True)
    files, problems = {}, []

    def unreadable(error):
        problems.append(f"{Path(error.filename).name}: {error.strerror}")

    for folder, names, found in os.walk(directory, onerror=unreadable):
        for name in sorted(names + found):
            path = Path(folder, name)
            relative = path.relative_to(directory).as_posix()
            if path.is_symlink() or not (path.is_file() or path.is_dir()):
                problems.append(f"{relative}: not a regular file")
                continue
            if path.is_dir() or relative in (MANIFEST, f"{MANIFEST}.tmp"):
                continue
            try:
                files[relative] = [path.stat().st_size, sha256(path)]
                kind = engine(path)
                if kind:
                    (_check_sqlite if kind == "sqlite" else _check_duckdb)(path)
            except Exception as error:
                problems.append(f"{relative}: {type(error).__name__}")
    return dict(files=files, problems=problems)


if __name__ == "__main__":
    json.dump(describe(sys.argv[1]), sys.stdout)
