"""Consistent copies of files that another process may be writing."""

import hashlib
import os
from pathlib import Path
import sqlite3
import time

import duckdb

from backend.storage.engine import clone_file, connect_duckdb

from . import PortabilityError

ATTEMPTS = 5


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while block := handle.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def engine(path):
    """'sqlite', 'duckdb' or None, from the file's own header."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(16)
    except OSError:
        return None
    if head.startswith(b"SQLite format 3\0"):
        return "sqlite"
    return "duckdb" if head[8:12] == b"DUCK" else None


def _stamp(path):
    info = os.stat(path)
    return info.st_ino, info.st_size, info.st_mtime_ns


def _header(path):
    # DuckDB's two database headers change on every checkpoint, before the WAL is truncated.
    with open(path, "rb") as handle:
        return handle.read(3 * 4096)


def _copy(source, target):
    try:
        clone_file(source, target)
        return
    except OSError:
        pass
    with open(source, "rb") as reader, open(target, "xb") as writer:
        while block := reader.read(1 << 22):
            writer.write(block)
        writer.flush()
        os.fsync(writer.fileno())


def copy_sqlite(source, target):
    """SQLite's online backup: one transaction snapshot including the WAL."""
    reader = sqlite3.connect(
        f"{Path(source).absolute().as_uri()}?mode=ro", uri=True, timeout=30
    )
    try:
        writer = sqlite3.connect(target)
        try:
            reader.backup(writer)
            problems = [row[0] for row in writer.execute("PRAGMA quick_check")]
        finally:
            writer.close()
    finally:
        reader.close()
    if problems != ["ok"]:
        raise PortabilityError(
            f"{Path(source).name}: SQLite check failed: {problems[:3]}"
        )


def _still(source, target, near):
    """Clone ``source`` into ``near`` when both are on one copy-on-write volume, else copy it to ``target``."""
    if near is not None:
        clone = Path(near) / f"{target.name}.{os.getpid()}.clone"
        clone.unlink(missing_ok=True)
        try:
            clone_file(source, clone)
            return clone
        except OSError:
            pass
    _copy(source, target)
    return target


def copy_duckdb(source, target, near=None):
    """A DuckDB file owned by a running process.

    The owner's lock prevents opening it here. Between checkpoints the database file does not change and commits only
    append to the WAL, so a file that is unchanged around the copy of its WAL gives the state after a complete
    prefix of commits. A checkpoint during the copy changes the header and the copy is repeated. The result is then
    opened, which replays the WAL, and checkpointed into a single file. ``near`` is a directory on the source's volume:
    a clone there takes milliseconds, so a busy large database does not change while a slow disk is written."""
    source, target = Path(source), Path(target)
    wal = Path(f"{source}.wal")
    problem = "it kept changing"
    for attempt in range(ATTEMPTS):
        if attempt:
            time.sleep(attempt)
        # A checkpoint in progress keeps additional files beside the WAL.
        if any(p.name != wal.name for p in source.parent.glob(f"{source.name}.wal*")):
            problem = "a checkpoint was running"
            continue
        target.unlink(missing_ok=True)
        before = _stamp(source), _header(source)
        copied = _still(source, target, near)
        copied_wal = Path(f"{copied}.wal")
        try:
            copied_wal.unlink(missing_ok=True)
            try:
                _copy(wal, copied_wal)
            except FileNotFoundError:
                pass
            if (_stamp(source), _header(source)) != before:
                continue
            con = connect_duckdb(copied)
            try:
                con.execute("CHECKPOINT")
            finally:
                con.close()
            if copied != target:
                _copy(copied, target)
            return
        except duckdb.Error as error:
            problem = f"the copy did not open ({type(error).__name__})"
        finally:
            copied_wal.unlink(missing_ok=True)
            if copied != target:
                copied.unlink(missing_ok=True)
    target.unlink(missing_ok=True)
    raise PortabilityError(
        f"{source.name}: no consistent copy after {ATTEMPTS} attempts: {problem}"
    )


def copy_file(source, target):
    """An ordinary file, repeated until it did not change while it was read."""
    for attempt in range(ATTEMPTS):
        Path(target).unlink(missing_ok=True)
        before = _stamp(source)
        _copy(source, target)
        if _stamp(source) == before:
            return
        time.sleep(0.2 * attempt)
    raise PortabilityError(f"{Path(source).name} kept changing while it was copied")


def is_sidecar(path):
    """WAL and journal files are folded into the copy of their database."""
    name = str(path)
    for suffix in ("-wal", "-shm", "-journal", ".wal"):
        if name.endswith(suffix) and engine(name.removesuffix(suffix)):
            return True
    return False


def copy(source, target, near=None):
    kind = engine(source)
    if kind == "duckdb":
        copy_duckdb(source, target, near)
    else:
        (copy_sqlite if kind == "sqlite" else copy_file)(source, target)
    return kind
