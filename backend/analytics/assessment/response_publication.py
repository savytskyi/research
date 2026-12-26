"""Atomic derived dashboard responses and their input fingerprints."""

import json
import os
from functools import partial
from hashlib import sha256
from pathlib import Path

from backend.storage.path_io import atomic_write_bytes

# Bump the relevant version when a persisted calculation or its inputs change.


DASHBOARDS = ("inventory-intel", "supply-demand", "market-structure")


VERSIONS = {
    "oil": 3,
    "gas": 9,
    **dict.fromkeys(DASHBOARDS, 3),
    "supply-demand": 5,
    "market-structure": 4,
}


BASE = Path("state/fundamentals")


def _version(path):
    try:
        info = path.stat()
        return [info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
    except FileNotFoundError:
        return None


def database_inputs(storage, routes):
    paths = []
    for name in sorted({storage.route(route) for route in routes}):
        db = storage.database(name)
        paths.extend((db.commit_marker(), db.path))
    return [_version(path) for path in paths]


def _encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def _memo(previous, used, key, dependencies, compute, *, keep=lambda: True):
    digest = sha256(_encode(dependencies)).hexdigest()
    entry = previous.get(key)
    if entry is not None and entry[0] == digest:
        used[key] = entry
        return entry[1]
    result = compute()
    if keep():
        used[key] = [digest, result]
    return result


def publication_path(root, name):
    return root / BASE / f"{name}-v{VERSIONS.get(name, 1)}.json"


def read_manifest(path):
    try:
        value = json.loads(path.with_suffix(".inputs.json").read_bytes())
    except (FileNotFoundError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def refresh_response(
    root,
    name,
    inputs,
    now,
    build,
    *,
    force=False,
    previous=None,
    probe=None,
    retain_memo=False,
):
    path = publication_path(root, name)
    manifest = path.with_suffix(".inputs.json")
    if previous is None:
        previous = read_manifest(path)
    published = _version(path)
    if (
        not force
        and published is not None
        and published[0] == previous.get("inode")
        and previous.get("inputs") == inputs
        and previous.get("built_at", 0) <= now.timestamp() < previous.get("deadline", 0)
    ):
        if probe != previous.get("probe"):
            atomic_write_bytes(manifest, _encode(dict(previous, probe=probe)))
        os.utime(path, None)
        return False

    cached_memo = previous.get("memo", {})
    used = cached_memo.copy() if retain_memo else {}
    memo = partial(_memo, cached_memo, used)
    result, deadline = build(memo)

    def commit_manifest(staged):
        atomic_write_bytes(
            manifest,
            _encode(
                dict(
                    inputs=inputs,
                    built_at=now.timestamp(),
                    deadline=deadline,
                    memo=used,
                    inode=staged.stat().st_ino,
                    probe=probe,
                )
            ),
        )

    # The response rename commits the publication. If interrupted earlier,
    # readers still have the previous response and the inode mismatch forces repair.
    atomic_write_bytes(path, _encode(result), before_replace=commit_manifest)
    return True
