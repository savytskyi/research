"""Copies of production data/ and state/ outside this checkout (Claude session scratchpads).

On APFS a `cp -c`/clone copy costs nothing when it is made, but it keeps every block it shares
with production: once production rewrites or deletes a file (catalog.sqlite3 pages, energy
objects removed by the nightly GC) the old blocks stay allocated for the copy. On 2026-11-16 four
such copies held ~110 GB and turned normal production churn into ~11 GB/day of lost free space,
invisible to a report that only measured data/.

find()     copy roots: a directory under /private/tmp/claude-*/<project>/<session>/scratchpad (a few
           levels deep) whose data/ is a real directory holding a real energy/derived/clean/raw dir or a
           real db/ dir (storage databases: *.duckdb + .wal, system.sqlite). Symlinked inputs (the
           recommended read-only setup) are not copies.
           A copy's data/db/<file> is compared with production's storage directory (storage.for_root:
           data/db, or wherever SR_STORAGE_DIR moved it). DuckDB rewrites its file in place, so a copied
           database soon pins all of its blocks.
measure()  per copy: nominal bytes, allocated bytes, APFS private bytes (blocks no other file
           shares) and bytes whose production counterpart is gone or different, i.e. blocks the
           copy alone keeps alive. Time-bounded; a truncated measurement says so.

Nothing here deletes anything.
"""

import ctypes
import ctypes.util
import os
import sys
import time
from pathlib import Path

SCRATCH_ROOT = Path("/private/tmp")
MARKERS = ("data/energy", "data/derived", "data/clean", "data/raw", "data/db")
STORAGE_REL = "data/db"
SUBTREES = ("data", "state")
SEARCH_DEPTH = 4  # levels below a session's scratchpad/
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", "frontend", "dist"}
# A copy above either size is reported as pinning production blocks.
ALERT_ALLOCATED = 10e9
ALERT_NOT_IN_PRODUCTION = 5e9


def _real_dir(path):
    return path.is_dir() and not path.is_symlink()


def find(scratch_root=SCRATCH_ROOT):
    roots = []
    for base in sorted(Path(scratch_root).glob("claude-*")):
        for scratch in sorted(base.glob("*/*/scratchpad")):
            start = len(scratch.parts)
            for dirpath, dirnames, _ in os.walk(scratch):
                here = Path(dirpath)
                if _real_dir(here / "data") and any(
                    _real_dir(here / m) for m in MARKERS
                ):
                    roots.append(here)
                    dirnames[:] = []
                    continue
                if len(here.parts) - start >= SEARCH_DEPTH:
                    dirnames[:] = []
                else:
                    dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
    return roots


def production_storage_dir(production):
    """Production's storage database directory (storage.for_root), data/db when the storage layer is unavailable."""
    try:
        import backend.storage as storage

        return Path(storage.for_root(production).settings.storage_dir)
    except Exception:  # noqa: BLE001
        return Path(production) / STORAGE_REL


def _production_path(production, rel, storage_dir):
    if storage_dir is not None and rel.startswith(STORAGE_REL + os.sep):
        return Path(storage_dir) / rel[len(STORAGE_REL) + 1 :]
    return Path(production) / rel


class _AttrList(ctypes.Structure):
    _fields_ = [
        ("bitmapcount", ctypes.c_ushort),
        ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    ]


_ATTR_CMNEXT_PRIVATESIZE = 0x8
_FSOPT_NOFOLLOW = 0x1
_FSOPT_ATTR_CMN_EXTENDED = 0x20


def _private_size_reader():
    """Callable path -> APFS private (unshared) bytes, or None where unsupported (non-macOS)."""
    if sys.platform != "darwin":
        return None
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    attrs = _AttrList(bitmapcount=5, forkattr=_ATTR_CMNEXT_PRIVATESIZE)
    buf = ctypes.create_string_buffer(
        16
    )  # u_int32_t length, then off_t (packed at offset 4)
    flags = _FSOPT_NOFOLLOW | _FSOPT_ATTR_CMN_EXTENDED

    def read(path):
        if (
            libc.getattrlist(os.fsencode(path), ctypes.byref(attrs), buf, 16, flags)
            != 0
        ):
            return None
        return int.from_bytes(buf.raw[4:12], "little", signed=True)

    return read


def measure(
    copy, production, deadline=None, private_size=None, seen=None, storage_dir=None
):
    """Sizes of copy/{data,state}. seen ({(rel, size, mtime): bytes}) collects not-in-production files
    across copies: clones of the same file version share blocks, so the total counts them once.
    storage_dir: production's database directory, compared with the copy's data/db (default production/data/db)."""
    copy, production = Path(copy), Path(production)
    out = dict(
        path=str(copy),
        files=0,
        nominal_bytes=0,
        allocated_bytes=0,
        private_bytes=0 if private_size else None,
        not_in_production_bytes=0,
        newest_mtime=0,
        truncated=False,
    )
    for sub in SUBTREES:
        top = copy / sub
        if not _real_dir(top):
            continue
        for dirpath, _, files in os.walk(top):
            if deadline and time.monotonic() > deadline:
                out["truncated"] = True
                return out
            for name in files:
                path = os.path.join(dirpath, name)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if not (
                    st.st_mode & 0o170000 == 0o100000
                ):  # regular files only; links cost nothing
                    continue
                allocated = st.st_blocks * 512
                out["files"] += 1
                out["nominal_bytes"] += st.st_size
                out["allocated_bytes"] += allocated
                out["newest_mtime"] = max(out["newest_mtime"], int(st.st_mtime))
                if private_size:
                    out["private_bytes"] += private_size(path) or 0
                rel = os.path.relpath(path, copy)
                try:
                    prod = os.stat(_production_path(production, rel, storage_dir))
                    shared = prod.st_size == st.st_size and int(prod.st_mtime) == int(
                        st.st_mtime
                    )
                except OSError:
                    shared = False
                if not shared:
                    out["not_in_production_bytes"] += allocated
                    if seen is not None:
                        seen[(rel, st.st_size, int(st.st_mtime))] = allocated
    return out


def scan(
    production, scratch_root=SCRATCH_ROOT, budget_seconds=900, per_copy_seconds=300
):
    """All copies with measurements, the deduplicated not-in-production total and alerts."""
    started = time.monotonic()
    reader = _private_size_reader()
    seen, copies = {}, []
    storage_dir = None
    for root in find(scratch_root):
        if storage_dir is None:
            storage_dir = production_storage_dir(production)
        remaining = budget_seconds - (time.monotonic() - started)
        if remaining <= 0:
            copies.append(
                dict(path=str(root), truncated=True, skipped="time budget exhausted")
            )
            continue
        item = measure(
            root,
            production,
            time.monotonic() + min(per_copy_seconds, remaining),
            reader,
            seen,
            storage_dir,
        )
        item["pins_production"] = (
            item["allocated_bytes"] >= ALERT_ALLOCATED
            or item["not_in_production_bytes"] >= ALERT_NOT_IN_PRODUCTION
        )
        copies.append(item)
    copies.sort(key=lambda c: -c.get("allocated_bytes", 0))
    alerts = [
        f"scratchpad copy pins production blocks: {c['path']} ({c['allocated_bytes'] / 1e9:.1f} GB allocated, "
        f"{c['not_in_production_bytes'] / 1e9:.1f} GB no longer in production"
        + (", measurement truncated" if c["truncated"] else "")
        + ")"
        for c in copies
        if c.get("pins_production")
    ]
    return dict(
        scanned_at_seconds=round(time.monotonic() - started),
        copies=copies,
        allocated_bytes=sum(c.get("allocated_bytes", 0) for c in copies),
        not_in_production_bytes=sum(seen.values()),
        alerts=alerts,
    )
