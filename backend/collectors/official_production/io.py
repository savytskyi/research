"""Small IO boundary for standalone production collectors: local-file checks, atomic writes and the run lock."""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import stat

from backend.common import file_lock, testguard


def ensure_local(path):
    path = Path(path)
    if getattr(path.stat(), "st_flags", 0) & getattr(stat, "SF_DATALESS", 0x40000000):
        raise OSError(
            f"iCloud file is not materialized: {path}; restore a local copy before syncing"
        )
    return path


def read_bytes(path):
    return ensure_local(path).read_bytes()


def read_text(path):
    return read_bytes(path).decode("utf-8")


def sha(content):
    return hashlib.sha256(content).hexdigest()


def atomic_write_bytes(path, content):
    path = Path(path)
    testguard.check_write_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def atomic_write_json(value, path):
    atomic_write_bytes(
        path,
        json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode(),
    )


def locked(root):
    path = Path(root) / "state" / "official_production.lock"
    testguard.check_write_path(path, "lock")
    return file_lock.exclusive(path)
